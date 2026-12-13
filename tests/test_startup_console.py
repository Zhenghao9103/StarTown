import importlib
import importlib.util
import json
import os
from pathlib import Path
from queue import Queue
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from fake_comfyui import VERSION, serve_comfyui


CONTROLLER = Path(os.environ.get("H3_CONTROLLER_DIR", Path(__file__).resolve().parents[1] / "controller"))


class LauncherTests(unittest.TestCase):
    def test_windows_launcher_forwards_command_line_options(self):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", "launch-3d.cmd", "--help"], cwd=root,
            text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=8,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--controller-dir", result.stdout)
        self.assertIn("--no-browser", result.stdout)


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec("startup_console"), "本机状态栏服务尚未实现")
        console = importlib.import_module("startup_console")
        ctl = console.load_controller(CONTROLLER)
        self.ctl = ctl
        directory = self.enterContext(TemporaryDirectory())
        self.store = ctl.StateStore(Path(directory) / "h3-active-session.json")
        self.calls = Queue()
        self.release = Event()

        def run(args, api, store, *, cancel_event):
            self.calls.put((vars(args), store.path))
            self.release.wait(4)
            return 1, {"error": "测试控制器结束"}

        self.console = console.StartupConsole(ctl, self.store, run=run)
        self.server = self.enterContext(console.make_server(self.console))
        worker = Thread(target=self.server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.release.set)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"

    def request(self, route, body=None, *, origin=None):
        headers = {}
        if body is not None:
            headers = {"Origin": self.origin if origin is None else origin, "Content-Type": "application/json"}
        request = Request(self.origin + route, None if body is None else json.dumps(body).encode(), headers)
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def start(self, **overrides):
        payload = {
            "key": "auto",
            "config": {"preset": "official", "unlimited": False, "minutes": 13, "interval": 15},
        }
        payload.update(overrides)
        return self.request("/api/action", payload)

    def test_page_load_does_not_start_controller(self):
        with urlopen(self.origin, timeout=5) as response:
            self.assertIn(b'id="stage"', response.read())
        status, state = self.request("/api/state")
        self.assertEqual(status, 200)
        self.assertFalse(state["busy"])
        self.assertTrue(self.calls.empty())

    def test_valid_start_delegates_existing_controller_options(self):
        self.assertEqual(self.start()[0], 202)
        args, shared_path = self.calls.get(timeout=3)
        self.assertEqual(args, {
            "command": "start", "gpu": "auto", "preset": "official", "wait_minutes": 13,
            "until_stopped": False, "retry_interval": 15, "port": 18188, "no_open_browser": True,
        })
        self.assertEqual(shared_path, self.store.path)

    def test_a100_uses_controller_mode_and_unlimited_wait(self):
        self.assertEqual(self.start(key="a100", config={
            "preset": "official", "unlimited": True, "minutes": 20, "interval": 5,
        })[0], 202)
        args, _ = self.calls.get(timeout=3)
        self.assertEqual(args["gpu"], "a100")
        self.assertTrue(args["until_stopped"])
        self.assertEqual(args["preset"], "official")

    def test_invalid_or_foreign_requests_return_actionable_errors(self):
        config = {"preset": "official", "unlimited": False, "minutes": 0, "interval": 5}
        for data in (
            {"key": "release", "config": config},
            {"key": "a100", "config": {**config, "shape": "SHAPE_HIGHMEM"}},
            {"key": "a100", "config": {**config, "interval": 4}},
            {"key": "l4", "config": {**config, "minutes": True}},
            {"key": "l4", "config": {**config, "preset": "v12"}},
            {"key": "l4", "config": {**config, "preset": "custom"}},
            [],
        ):
            with self.subTest(data=data):
                status, result = self.request("/api/action", data)
                self.assertEqual(status, 400)
                self.assertTrue(result["error"])
        status, result = self.request("/api/action", {"key": "l4", "config": config}, origin="http://localhost")
        self.assertEqual(status, 403)
        self.assertTrue(result["error"])
        self.assertTrue(self.calls.empty())

    def wait_for_state(self, predicate):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            _, state = self.request("/api/state")
            if predicate(state):
                return state
            time.sleep(0.03)
        self.fail(f"State did not settle: {state}")

    def test_duplicate_post_during_start_runs_controller_once(self):
        self.assertEqual(self.start()[0], 202)
        self.calls.get(timeout=3)
        self.assertEqual(self.start(key="l4")[0], 409)
        self.assertTrue(self.request("/api/state")[1]["busy"])
        self.release.set()
        self.wait_for_state(lambda state: not state["busy"])
        self.assertTrue(self.calls.empty())

    def test_shared_controller_lock_blocks_start_without_write_access_to_cancel(self):
        with self.store.lock():
            status, state = self.request("/api/state")
            self.assertEqual(status, 200)
            self.assertTrue(state["busy"])
            self.assertFalse(state["view"]["buttons"]["cancel"])
            self.assertEqual(self.start()[0], 409)
            self.assertEqual(self.request("/api/cancel", {})[0], 409)
        self.assertTrue(self.calls.empty())
        self.assertFalse(self.store.cancel_path.exists())

    def test_controller_failure_without_snapshot_remains_visible(self):
        self.assertEqual(self.start()[0], 202)
        self.calls.get(timeout=3)
        self.release.set()
        state = self.wait_for_state(lambda current: not current["busy"])
        self.assertEqual(state["view"]["state"], "异常")
        self.assertIn("测试控制器结束", state["view"]["notice"])

    def test_cancel_wait_preserves_pending_result_and_shared_record(self):
        ctl = self.ctl
        pending = ctl.Session.new("l4", {
            "variant": "VARIANT_GPU", "accelerator": "L4", "shape": ctl.STANDARD,
        })

        def run(args, api, store, *, cancel_event):
            with store.lock():
                progress = ctl.Progress(args, store.progress_path, None)
                store.write(pending)
                progress.stage(2, runtime_id=pending.runtime_id, gpu=pending.gpu)
                if cancel_event.wait(4):
                    progress.update("原请求已保留。", status="cancelled", last_reason="PENDING")
                    return 130, progress.data
                return 1, {"error": "未收到取消事件"}

        self.console.run = run
        self.assertEqual(self.start()[0], 202)
        state = self.wait_for_state(lambda state: state["view"].get("stage") == 2)
        self.assertTrue(state["grabbing"])
        self.assertEqual(self.request("/api/cancel", {})[0], 202)
        state = self.wait_for_state(lambda state: not state["busy"])
        self.assertEqual(state["view"]["state"], "已取消")
        self.assertIn("原申请仍未决", state["view"]["telemetry"])
        self.assertIn("原请求已保留。", state["logs"][-1])
        self.assertEqual(self.store.read(), pending)
        self.assertFalse(self.store.cancel_path.exists())

    def ready_fixture(self, *, snapshot_id=None):
        ctl = self.ctl
        ui = serve_comfyui(self)
        owner = ctl.Session("h3-l4-isolated", "l4", local_port=ui.server_port, ssh_pid=123,
                            ssh_creation_time=456, preset="official")
        self.store.write(owner)
        url = f"http://127.0.0.1:{ui.server_port}/"
        args = ctl.parser().parse_args(["start", "--gpu", "l4"])
        progress = ctl.Progress(args, self.store.progress_path, None)
        progress.stage(5, runtime_id=snapshot_id or owner.runtime_id)
        progress.update(status="ready", progress_pct=100, comfyui_url=url, comfyui_version=VERSION)

        class ReadOnlyAPI:
            live = True

            def runtimes(self):
                if not self.live:
                    return [{"name": "runtimes/unowned", "runtimeSpec": {"accelerator": "L4"}}]
                return [{"name": owner.name, "runtimeSpec": {"accelerator": "L4"}}]

        def verify(port, gpu, preset):
            self.assertEqual((port, gpu, preset), (ui.server_port, "l4", "official"))
            return ctl.verify_comfyui_identity(gpu, lambda path: ctl.local_http(port, path, timeout=1))

        remote = ReadOnlyAPI()
        self.console.read_api = remote
        self.enterContext(patch.object(ctl, "ssh_process", side_effect=lambda pid, *, expected_creation:
                               expected_creation if pid == 123 and expected_creation == 456 else None))
        self.enterContext(patch.object(ctl, "verify_comfyui", side_effect=verify))
        return ui, owner, url, remote

    def test_verified_owned_runtime_opens_current_loopback(self):
        _, _, url, _ = self.ready_fixture()
        state = self.wait_for_state(lambda state: state["view"]["buttons"]["open"])
        self.assertEqual(state["view"]["progress"], 100)
        self.assertEqual(self.request("/api/open", {}), (200, {"url": url}))

    def test_ready_snapshot_without_matching_ownership_does_not_enable_open(self):
        self.ready_fixture(snapshot_id="h3-l4-history")
        _, state = self.request("/api/state")
        self.assertEqual(state["view"]["state"], "入口不可用")
        self.assertFalse(state["view"]["buttons"]["open"])
        self.assertEqual(self.request("/api/open", {})[0], 409)

    def test_open_rechecks_remote_ownership_and_the_tunnel(self):
        ui, _, _, remote = self.ready_fixture()
        self.wait_for_state(lambda state: state["view"]["buttons"]["open"])
        remote.live = False
        self.assertEqual(self.request("/api/open", {})[0], 409)
        _, state = self.request("/api/state")
        self.assertFalse(state["view"]["buttons"]["open"])
        remote.live = True
        self.wait_for_state(lambda state: state["view"]["buttons"]["open"])
        ui.shutdown()
        ui.server_close()
        _, state = self.request("/api/state")
        self.assertEqual(state["view"]["state"], "入口不可用")
        self.assertFalse(state["view"]["buttons"]["open"])
        self.assertEqual(self.request("/api/open", {})[0], 409)

    def test_open_uses_its_fresh_result_when_the_previous_verification_ages_out(self):
        _, _, url, remote = self.ready_fixture()
        clock = SimpleNamespace(monotonic=lambda: 100)
        self.enterContext(patch("startup_console.time", clock))
        self.wait_for_state(lambda state: state["view"]["buttons"]["open"])
        report = remote.runtimes()

        def runtimes():
            clock.monotonic = lambda: 150
            return report

        remote.runtimes = runtimes
        self.assertEqual(self.request("/api/open", {}), (200, {"url": url}))
