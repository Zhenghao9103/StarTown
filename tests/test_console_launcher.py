import importlib.util
from queue import Queue
from threading import Thread
import tkinter as tk
from tkinter import ttk
import unittest


class ChoiceTests(unittest.TestCase):
    def check_choice(self, label, expected):
        self.assertIsNotNone(importlib.util.find_spec("console_launcher"), "Windows 状态栏选择框尚未实现")
        from console_launcher import choose_and_launch

        root = tk.Tk()
        self.addCleanup(root.destroy)
        calls = []

        def select():
            self.assertEqual(calls, [])
            buttons = {child.cget("text"): child for child in root.winfo_children()
                       if isinstance(child, ttk.Button)}
            self.assertEqual(set(buttons), {"2D 原版小窗", "3D 小镇"})
            if label is None:
                root.tk.call(root.protocol("WM_DELETE_WINDOW"))
            else:
                buttons[label].invoke()
                buttons[label].invoke()

        root.after_idle(select)
        choose_and_launch(root, lambda: calls.append("2d"), lambda: calls.append("3d"))
        self.assertEqual(calls, expected)

    def test_close_dispatches_nothing(self):
        self.check_choice(None, [])

    def test_2d_dispatches_once(self):
        self.check_choice("2D 原版小窗", ["2d"])

    def test_3d_dispatches_once(self):
        self.check_choice("3D 小镇", ["3d"])


class StartupProfileTests(unittest.TestCase):
    def test_original_desktop_entry_receives_card_parameters(self):
        import console_launcher

        self.assertTrue(hasattr(console_launcher, "DESKTOP_ARGS"), "2D 卡片参数尚未接通")
        from startup_console import DEFAULT_CONTROLLER, load_controller

        load_controller(DEFAULT_CONTROLLER)
        import h3_comfyui_ui as desktop

        args = desktop.parser().parse_args(console_launcher.DESKTOP_ARGS)
        self.assertEqual((args.auto_start, args.preset, args.until_stopped, args.retry_interval),
                         ("auto", "official", True, 5))
        self.assertFalse(args.no_open_browser)

    def test_3d_mode_submits_the_same_parameters_to_the_controller(self):
        import test_startup_console

        harness = test_startup_console.ConsoleTests()
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        self.assertTrue(hasattr(harness.console, "start_automatic"), "3D 自动入口尚未接通")
        harness.console.start_automatic()
        args, store = harness.calls.get(timeout=3)
        self.assertEqual(args, {
            "command": "start", "gpu": "auto", "preset": "official", "wait_minutes": 20,
            "until_stopped": True, "retry_interval": 5, "port": 18188, "no_open_browser": True,
        })


class AutomaticResultTests(unittest.TestCase):
    def setUp(self):
        import test_startup_console

        self.harness = test_startup_console.ConsoleTests()
        self.harness.setUp()
        self.addCleanup(self.harness.doCleanups)
        self.console = self.harness.console
        self.opened = []

    def automatic_result(self):
        self.assertTrue(hasattr(self.console, "run_automatic"), "3D 自动启动结果尚未接通")
        return self.console.run_automatic(lambda url: self.opened.append(url) or True)

    def test_busy_does_not_submit_or_open_a_historical_result(self):
        with self.harness.store.lock():
            result = self.automatic_result()
        self.assertEqual(result["status"], "busy")
        self.assertTrue(self.harness.calls.empty())
        self.assertEqual(self.opened, [])

    def test_failure_reports_current_controller_reason(self):
        self.harness.release.set()
        result = self.automatic_result()
        self.assertEqual(result["status"], "failure")
        self.assertEqual(result["reason"], "测试控制器结束")
        self.assertEqual(self.opened, [])

    def test_stop_from_town_reports_pending_application(self):
        def run(args, api, store, *, cancel_event):
            with store.lock():
                progress = self.harness.ctl.Progress(args, store.progress_path, None)
                progress.stage(2, runtime_id="h3-l4-pending", gpu="l4")
                if cancel_event.wait(4):
                    progress.update(status="cancelled", last_reason="PENDING")
                    return 130, progress.data
                return 1, {"error": "停止等待事件未送达"}

        self.assertTrue(hasattr(self.console, "run_automatic"), "3D 自动启动结果尚未接通")
        self.console.run = run
        results = Queue()
        worker = Thread(target=lambda: results.put(self.automatic_result()))
        worker.start()
        self.addCleanup(worker.join, 5)
        self.harness.wait_for_state(lambda state: state["view"].get("stage") == 2)
        self.assertEqual(self.harness.request("/api/cancel", {})[0], 202)
        result = results.get(timeout=5)
        self.assertEqual(result["status"], "cancelled")
        self.assertIn("仍未决", result["reason"])
        self.assertEqual(result["runtime_id"], "h3-l4-pending")
        self.assertEqual(self.opened, [])

    def test_ready_opens_current_verified_url_once(self):
        _, owner, url, _ = self.harness.ready_fixture()
        ctl = self.harness.ctl

        def run(args, api, store, *, cancel_event):
            with store.lock():
                progress = ctl.Progress(args, store.progress_path, None)
                progress.update(status="ready", gpu=owner.gpu, runtime_id=owner.runtime_id,
                                comfyui_url=url, comfyui_version="0.47.0")
                return 0, progress.data

        self.console.run = run
        result = self.automatic_result()
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["comfyui_url"], url)
        self.assertEqual(self.opened, [url])
        self.assertEqual(self.harness.request("/api/state")[0], 200)

    def test_ready_without_live_owner_reports_failure_without_opening(self):
        _, owner, url, remote = self.harness.ready_fixture()
        remote.live = False
        ctl = self.harness.ctl

        def run(args, api, store, *, cancel_event):
            progress = ctl.Progress(args, store.progress_path, None)
            progress.update(status="ready", gpu=owner.gpu, runtime_id=owner.runtime_id, comfyui_url=url)
            return 0, progress.data

        self.console.run = run
        result = self.automatic_result()
        self.assertEqual(result["status"], "failure")
        self.assertIn("未列出", result["reason"])
        self.assertEqual(self.opened, [])
