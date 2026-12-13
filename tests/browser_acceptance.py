"""Run the 3D console scenarios in local Microsoft Edge using Playwright."""

import json
import os
from pathlib import Path
from queue import Queue
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest

from playwright.sync_api import expect, sync_playwright

from fake_comfyui import VERSION
import test_launcher_windows as launcher_tests
import test_startup_console as api_tests


DISABLED = re.compile(r"\bdisabled\b")
expect.set_options(timeout=15000)
EDGE_ARGS = ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]


def action(page, name):
    return page.locator(".sign--action").get_by_text(name, exact=True)


class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = cls.enterClassContext(sync_playwright())

    def setUp(self):
        # Reuse the HTTP fixture without running its unit-test cases here.
        harness = api_tests.ConsoleTests()
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        self.harness = harness
        browser = self.playwright.chromium.launch(channel="msedge", headless=True, args=EDGE_ARGS)
        self.addCleanup(browser.close)
        self.context = browser.new_context(viewport={"width": 960, "height": 700})
        self.addCleanup(self.context.close)
        self.context.set_default_timeout(30000)
        self.page = self.context.new_page()
        self.browser_errors = []
        self.page.on("pageerror", lambda error: self.browser_errors.append(str(error)))
        self.page.on("requestfailed", lambda request: self.browser_errors.append(f"{request.url}: {request.failure}"))
        self.stage_4 = Event()
        self.finish = Event()
        self.finish_cancel = Event()
        self.finish_cancel.set()
        self.addCleanup(self.stage_4.set)
        self.addCleanup(self.finish.set)
        self.addCleanup(self.finish_cancel.set)
        self.started = Queue()
        self.harness.console.run = self.run_controller
        self.addCleanup(self.cancel_fake_wait)

    def cancel_fake_wait(self):
        if operation := self.harness.console.operation:
            operation.cancel.set()

    def run_controller(self, args, api, store, *, cancel_event):
        ctl = self.harness.ctl
        with store.lock():
            self.started.put((args.gpu, args.preset, args.wait_minutes, args.retry_interval, args.until_stopped))
            progress = ctl.Progress(args, store.progress_path, None)
            progress.stage(1)
            progress.stage(2, gpu="l4" if args.gpu == "auto" else args.gpu)
            if args.gpu == "auto":
                pending = ctl.Session.new("l4", {
                    "variant": "VARIANT_GPU", "accelerator": "L4", "shape": ctl.STANDARD,
                })
                store.write(pending)
                progress.update("正在核对原申请。", runtime_id=pending.runtime_id)
                if not cancel_event.wait(45):
                    return 1, {"error": "测试未收到取消"}
                self.finish_cancel.wait(45)
                progress.update("已取消等待，原请求已保留。", status="cancelled", last_reason="PENDING")
                return 130, progress.data
            progress.stage(3)
            if args.gpu == "a100":
                message = "测试故障：安装环境失败"
                progress.update(message, status="error", last_reason="TEST_SETUP_FAILED")
                return 1, {**progress.data, "error": message}
            self.stage_4.wait(90)
            progress.stage(4, weights_done=3, partial_gb=1.25)
            self.finish.wait(90)
            progress.stage(5, runtime_id=self.owner.runtime_id)
            store.write(self.owner)
            progress.update("假控制器已核验 ComfyUI。", status="ready", progress_pct=100, weights_done=5,
                            comfyui_url=self.url, comfyui_version=VERSION)
            return 0, progress.data

    def test_three_views(self):
        page = self.page
        page.goto(self.harness.origin + "/?mock=1")
        page.wait_for_timeout(300)
        self.assertTrue(page.locator("#classic").is_visible())
        self.assertFalse(page.evaluate("performance.getEntriesByType('resource').some(r=>/scene.js|pixel.js|three.module/.test(r.name))"))
        page.locator("#cfg-interval").select_option("15")
        page.locator('#classic-actions [data-action="l4"]').click()
        page.locator('[data-view="pixel"]').click()
        expect(page.locator(".lot")).to_have_count(9)
        expect(page.locator("#log")).to_contain_text("阶段")
        page.locator('[data-view="3d"]').click()
        expect(page.locator("#stage canvas")).to_have_count(1)
        page.locator('[data-view="pixel"]').click()
        expect(page.locator(".lot")).to_have_count(9)
        self.assertEqual(page.locator("#cfg-interval").input_value(), "15")
        other = api_tests.ConsoleTests()
        other.setUp()
        self.addCleanup(other.doCleanups)
        self.assertNotEqual(other.origin, self.harness.origin)
        page.goto(other.origin + "/?mock=1")
        expect(page.locator(".valley")).to_be_visible()
        page.set_viewport_size({"width":390,"height":840})
        page.locator('[data-view="2d"]').click()
        self.assertTrue(page.locator("#classic").evaluate("el=>el.scrollWidth<=el.clientWidth"))
        page.locator('[data-view="pixel"]').click()
        expect(page.locator(".valley")).to_be_visible()
        page.goto(self.harness.origin + "/")
        expect(page.locator("#classic")).to_be_visible()
        page.route("**/scene.js*", lambda route: route.abort())
        page.locator('[data-view="3d"]').click()
        expect(page.locator("#toast")).to_contain_text("3D")
        expect(page.locator("#classic")).to_be_visible()

    def visit(self, suffix="/"):
        self.page.goto(self.harness.origin + suffix, wait_until="domcontentloaded")
        self.page.locator('[data-view="3d"]').click()
        try:
            expect(self.page.locator("#stage canvas")).to_have_count(1)
        except AssertionError as exc:
            self.fail(f"{exc}\nBrowser errors: {self.browser_errors}")

    def test_first_real_visit_starts_with_unlimited_wait(self):
        self.page.add_init_script("""localStorage.setItem('h3-console-config', JSON.stringify({preset:'v12'}))""")
        self.visit()
        expect(self.page.locator("#cfg-preset option")).to_have_count(1)
        expect(self.page.locator("#cfg-preset")).to_have_value("official")
        page = self.page
        start = action(page, "抢 A100")
        expect(start).not_to_have_class(DISABLED)
        page.locator(".sign--config").first.click(force=True)
        checked = page.locator("#cfg-unlimited").is_checked()
        minutes_disabled = page.locator("#cfg-minutes").is_disabled()
        page.locator("#cfg-close").click()
        start.click(force=True)
        gpu, preset, _, interval, until_stopped = self.started.get(timeout=5)
        self.assertEqual((checked, minutes_disabled, until_stopped), (True, True, True))
        self.assertEqual((gpu, preset, interval), ("a100", "official", 5))

    def test_classic_layout_shows_live_stage_and_shared_log_without_leaving_page(self):
        _, self.owner, self.url, _ = self.harness.ready_fixture()
        self.harness.store.clear()
        self.harness.store.progress_path.unlink()
        self.visit()
        page = self.page
        classic = page.get_by_role("main", name="2D 状态栏")
        button_2d = page.get_by_role("button", name="2D", exact=True)
        button_3d = page.get_by_role("button", name="3D", exact=True)
        expect(button_3d).to_have_attribute("aria-pressed", "true")
        expect(classic).to_be_hidden()
        posts = []
        page.on("request", lambda request: posts.append(request.url) if request.method == "POST" else None)
        start = action(page, "抢 L4")
        expect(start).not_to_have_class(DISABLED)
        start.click(force=True)
        self.assertEqual(self.started.get(timeout=5)[0], "l4")
        expect(page.locator("#pill")).to_have_text("部署中")
        self.stage_4.set()
        expect(page.locator(".ribbon .tele")).to_contain_text("权重 3/5")
        log = page.locator("#log").element_handle()
        for _ in range(2):
            button_2d.click()
            expect(button_2d).to_have_attribute("aria-pressed", "true")
            expect(page.locator("#stage canvas")).to_be_hidden()
            expect(classic.locator('[aria-current="step"]')).to_contain_text("权重")
            expect(classic.get_by_role("progressbar")).to_be_visible()
            expect(classic).to_contain_text("权重 3/5")
            expect(classic.locator("#log")).to_contain_text("阶段 4/5")
            self.assertTrue(log.evaluate("node => node === document.getElementById('log')"))
            expect(classic.get_by_label("预设")).to_have_value("official")
            expect(classic.get_by_role("button", name="抢 L4", exact=True)).to_be_disabled()
            expect(classic.get_by_role("button", name="停止等待", exact=True)).to_be_disabled()
            button_3d.click()
            expect(classic).to_be_hidden()
            expect(page.locator("#stage canvas")).to_be_visible()
            expect(page.locator(".ribbon .tele")).to_contain_text("权重 3/5")
            self.assertEqual(page.url, self.harness.origin + "/")
        self.assertTrue(self.started.empty())
        self.assertEqual(posts, [self.harness.origin + "/api/action"])
        button_2d.click()
        self.finish.set()
        expect(classic.locator("#pill")).to_have_text("运行中")
        open_button = classic.get_by_role("button", name="打开界面", exact=True)
        expect(open_button).to_be_enabled()
        with self.context.expect_page() as opened:
            open_button.click()
        opened.value.wait_for_url(self.url)
        expect(opened.value).to_have_title("Isolated ComfyUI test page")

    def test_start_reload_duplicates_and_open_in_edge(self):
        _, self.owner, self.url, _ = self.harness.ready_fixture()
        self.harness.store.clear()
        self.harness.store.progress_path.unlink()
        self.visit()
        page = self.page
        start = action(page, "抢 L4")
        expect(start).not_to_have_class(DISABLED)
        self.assertTrue(self.started.empty())
        page.locator(".sign--config").first.click(force=True)
        page.locator("#cfg-unlimited").set_checked(False)
        expect(page.locator("#cfg-minutes")).to_be_enabled()
        page.locator("#cfg-close").click()
        start.click(force=True)
        self.assertEqual(self.started.get(timeout=5), ("l4", "official", 20, 5, False))
        expect(page.locator("#pill")).to_have_text("部署中")
        second = self.context.new_page()
        second.goto(self.harness.origin, wait_until="domcontentloaded")
        expect(action(second, "抢 A100")).to_have_class(DISABLED)
        expect(action(second, "传成品到Drive")).to_have_class(DISABLED)
        second.close()
        self.assertEqual(self.harness.start(key="l4")[0], 409)
        self.stage_4.set()
        expect(page.locator(".ribbon .tele")).to_contain_text("权重 3/5")
        page.reload(wait_until="domcontentloaded")
        expect(page.locator(".sign--station.current")).to_contain_text("权重")
        expect(page.locator(".ribbon .tele")).to_contain_text("权重 3/5")
        expect(page.locator("#log")).to_contain_text("阶段 4/5")
        page.locator(".sign--config").first.click(force=True)
        expect(page.locator("#cfg-unlimited")).not_to_be_checked()
        expect(page.locator("#cfg-minutes")).to_have_value("20")
        page.locator("#cfg-close").click()
        expect(action(page, "停止等待")).to_have_class(DISABLED)
        self.assertTrue(self.started.empty())
        self.finish.set()
        expect(page.locator("#pill")).to_have_text("运行中")
        with self.context.expect_page() as opened:
            action(page, "打开界面").click(force=True)
        tab = opened.value
        tab.wait_for_url(self.url)
        expect(tab).to_have_title("Isolated ComfyUI test page")

    def test_failure_and_pending_cancellation_remain_visible(self):
        self.visit()
        page = self.page
        ready_to_start = action(page, "抢 A100")
        expect(ready_to_start).not_to_have_class(DISABLED)
        ready_to_start.click(force=True)
        self.assertEqual(self.started.get(timeout=5)[0], "a100")
        expect(page.locator("#pill")).to_have_text("异常")
        expect(page.locator(".ribbon .note")).to_contain_text("测试故障：安装环境失败")
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("#log")).to_contain_text("测试故障：安装环境失败")
        classic = page.get_by_role("main", name="2D 状态栏")
        button_2d = page.get_by_role("button", name="2D", exact=True)
        button_3d = page.get_by_role("button", name="3D", exact=True)
        button_2d.click()
        expect(classic.locator("#pill")).to_have_text("异常")
        expect(classic).to_contain_text("测试故障：安装环境失败")
        self.finish_cancel.clear()
        posts = []
        page.on("request", lambda request: posts.append(request.url) if request.method == "POST" else None)
        classic.get_by_role("button", name="先L4后A100", exact=True).click()
        self.assertEqual(self.started.get(timeout=5)[0], "auto")
        for _ in range(2):
            expect(classic.locator("#pill")).to_have_text("抢卡中")
            expect(classic.locator('[aria-current="step"]')).to_have_text("抢卡")
            expect(classic.get_by_role("button", name="抢 L4", exact=True)).to_be_disabled()
            button_3d.click()
            expect(page.locator(".sign--station.current")).to_contain_text("抢卡")
            expect(action(page, "停止等待")).not_to_have_class(DISABLED)
            button_2d.click()
        cancel = classic.get_by_role("button", name="停止等待", exact=True)
        cancel.click()
        expect(cancel).to_be_disabled()
        expect(classic).to_contain_text("正在停止等待并核对本次申请结果")
        button_3d.click()
        expect(page.locator(".ribbon .note")).to_contain_text("正在停止等待并核对本次申请结果")
        expect(action(page, "停止等待")).to_have_class(DISABLED)
        self.finish_cancel.set()
        expect(page.locator("#pill")).to_have_text("已取消")
        expect(page.locator(".ribbon .tele")).to_contain_text("原申请仍未决")
        expect(action(page, "停止等待")).to_have_class(DISABLED)
        button_2d.click()
        expect(classic.locator("#pill")).to_have_text("已取消")
        expect(classic).to_contain_text("原申请仍未决")
        expect(cancel).to_be_disabled()
        self.assertTrue(self.started.empty())
        self.assertEqual(posts, [self.harness.origin + path for path in ("/api/action", "/api/cancel")])
        self.assertIsNotNone(self.harness.store.read().request_id)

    def test_offline_recovers_real_snapshot_and_demo_is_explicit(self):
        self.visit()
        page = self.page
        expect(page.locator("#pill")).to_have_text("待机")
        self.context.set_offline(True)
        expect(page.locator("#pill")).to_have_text("离线")
        expect(action(page, "抢 L4")).to_have_class(DISABLED)
        self.assertEqual(self.harness.start(key="a100")[0], 202)
        self.harness.wait_for_state(lambda state: state["view"]["state"] == "异常")
        self.context.set_offline(False)
        expect(page.locator("#pill")).to_have_text("异常")
        expect(page.locator("#log")).to_contain_text("测试故障")
        api_requests = []
        page.on("request", lambda request: api_requests.append(request.url) if "/api/" in request.url else None)
        self.visit("/?dev=1&demo=抢卡中")
        expect(page.locator("#pill")).to_have_text("抢卡中")
        expect(page.locator("#dev")).to_be_visible()
        self.assertEqual(api_requests, [])


class LauncherBrowserTests(unittest.TestCase):
    def test_direct_card_opens_switchable_status_page_before_request_is_cancelled(self):
        harness = launcher_tests.WindowsLauncherTests()
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="msedge", headless=True, args=EDGE_ARGS)
            page = browser.new_page(viewport={"width": 960, "height": 700})
            process = harness.launch_direct("cancel")

            def status_url():
                if opened := harness.events("browser"):
                    return opened[0]["url"]
                if process.poll() is not None:
                    harness.result(process, direct=True)

            url = harness.wait_for(status_url)
            page.goto(url, wait_until="domcontentloaded")
            expect(page.locator("#pill")).to_have_text("抢卡中")
            button_2d = page.get_by_role("button", name="2D", exact=True)
            button_3d = page.get_by_role("button", name="3D", exact=True)
            expect(button_2d).to_have_attribute("aria-pressed", "true")
            classic = page.get_by_role("main", name="2D 状态栏")
            for _ in range(2):
                button_2d.click()
                expect(classic.locator('[aria-current="step"]')).to_have_text("抢卡")
                expect(classic.locator("#log")).to_contain_text("阶段 2/5")
                button_3d.click()
                expect(page.locator(".sign--station.current")).to_contain_text("抢卡")
                self.assertEqual(page.url, url)
            button_2d.click()
            classic.get_by_role("button", name="停止等待", exact=True).click()
            expect(classic.locator("#pill")).to_have_text("已取消")
            expect(classic).to_contain_text("原申请仍未决")
            result = harness.result(process, direct=True)
            self.assertEqual(result["status"], "cancelled", result)
            self.assertEqual(result["console_url"], url)
            harness.assert_single_start()
            self.assertEqual([event["url"] for event in harness.events("browser")], [url])

    def test_windows_launcher_opens_the_isolated_town_in_edge(self):
        launch_root = Path(self.enterContext(TemporaryDirectory())).resolve()
        ctl_path = launch_root / "h3_comfyui_ctl.py"
        shutil.copyfile(api_tests.CONTROLLER / ctl_path.name, ctl_path)
        evidence = launch_root / "edge-page.json"
        browser = f'"{sys.executable}" -B "{Path(__file__).resolve()}" "{evidence}" %s'
        log_path = launch_root / "launcher.log"
        with log_path.open("wb") as log:
            process = subprocess.Popen(
                ["cmd.exe", "/d", "/c", "launch-3d.cmd", "--controller-dir", str(launch_root)],
                cwd=Path(__file__).resolve().parents[1],
                env={**os.environ, "BROWSER": browser}, stdout=log, stderr=subprocess.STDOUT,
            )

        def stop():
            if process.poll() is None:
                subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                               capture_output=True, timeout=10)
                process.wait(timeout=10)

        self.addCleanup(stop)
        deadline = time.monotonic() + 45
        while not evidence.is_file() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertTrue(evidence.is_file(), log_path.read_text(encoding="utf-8", errors="replace"))
        opened = json.loads(evidence.read_text(encoding="utf-8"))
        self.assertRegex(opened["url"], r"^http://127\.0\.0\.1:\d+/$")
        self.assertEqual(opened["title"], "MiniMax H3 · Colab ComfyUI 3D 状态栏")
        self.assertFalse(opened["busy"])
        self.assertFalse((launch_root / "state").exists())


if __name__ == "__main__":
    # The launcher's BROWSER override uses Edge with a disposable test profile.
    evidence, url = Path(sys.argv[1]), sys.argv[2]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True, args=EDGE_ARGS)
        page = browser.new_page(viewport={"width": 960, "height": 700})
        page.goto(url, wait_until="domcontentloaded")
        expect(page.locator("#classic-telemetry")).to_have_text("选择 GPU 开始。")
        state = page.request.get(url + "api/state").json()
        result = {"url": page.url, "title": page.title(), "busy": state["busy"]}
        browser.close()
    temporary = evidence.with_suffix(".tmp")
    temporary.write_text(json.dumps(result), encoding="utf-8")
    temporary.replace(evidence)
