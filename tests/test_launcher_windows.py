"""Exercise the status selector through its Windows command with isolated dependencies."""

import ctypes
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen

from fake_comfyui import serve_comfyui
from test_startup_console import CONTROLLER


ROOT = Path(__file__).resolve().parents[1]


class CreationPolicyTests(unittest.TestCase):
    def test_unknown_policy_or_unrelated_error_does_not_retry(self):
        import console_launcher as launcher
        for code in (5, 2):
            with self.subTest(code=code), patch.object(launcher, "_job_allows_inheritance", return_value=False) as policy, \
                    patch.object(subprocess, "Popen", side_effect=ctypes.WinError(code)) as spawn:
                with self.assertRaises(OSError) as error:
                    launcher.launch_console("3d", ROOT)
                self.assertEqual(spawn.call_count, 1)
                self.assertEqual(policy.call_count, int(code == 5))
                if code == 5:
                    self.assertIn("启动星轨小镇.pyw", str(error.exception))
                else:
                    self.assertEqual(error.exception.winerror, code)

    def test_retry_is_limited_to_creation(self):
        import console_launcher as launcher
        with patch.object(launcher, "_job_allows_inheritance", return_value=True), \
                patch.object(subprocess, "Popen", side_effect=[ctypes.WinError(5), ctypes.WinError(2)]) as spawn:
            with self.assertRaisesRegex(OSError, "启动星轨小镇.pyw"):
                launcher.launch_console("2d", ROOT)
            self.assertEqual(spawn.call_count, 2)
            first, second = spawn.call_args_list
            self.assertEqual(first.args, second.args)
            self.assertEqual(second.kwargs["creationflags"], subprocess.DETACHED_PROCESS)

    def test_result_read_error_never_relaunches(self):
        import console_launcher as launcher
        with patch.object(subprocess, "Popen") as spawn, patch.object(Path, "read_text", side_effect=ctypes.WinError(5)):
            with self.assertRaises(OSError):
                launcher.launch_console("3d", ROOT)
            self.assertEqual(spawn.call_count, 1)


class WindowsLauncherTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory(prefix="h3-launcher-test-")))
        self.addCleanup(self.stop_fake_children)
        self.events_file = self.directory / "events.jsonl"
        for source, target in (
            (Path(__file__).with_name("launcher_fake_controller.py"), "h3_comfyui_ctl.py"),
            (CONTROLLER / "h3_comfyui_ui.py", "h3_comfyui_ui.py"),
            (Path(__file__).with_name("launcher_windows_hooks.py"), "launcher_windows_hooks.py"),
        ):
            shutil.copyfile(source, self.directory / target)
        (self.directory / "sitecustomize.py").write_text(
            "from launcher_windows_hooks import install\ninstall()\n", encoding="utf-8")
        self.env = {
            **{key: value for key, value in os.environ.items() if key != "BROWSER"},
            "PYTHONPATH": str(self.directory),
            "H3_TEST_CONTROLLER_SOURCE": str(CONTROLLER.resolve() / "h3_comfyui_ctl.py"),
            "H3_TEST_EVENTS": str(self.events_file),
        }

    def events(self, event):
        if not self.events_file.exists():
            return []
        data = self.events_file.read_text(encoding="utf-8").splitlines()
        return [item for line in data if (item := json.loads(line))["event"] == event]

    def stop_fake_children(self):
        for item in self.events("child"):
            subprocess.run(["taskkill.exe", "/F", "/PID", str(item["pid"])],
                           capture_output=True, timeout=5)

    def launch(self, choice, scenario, *, card_command=False):
        # With no fake controller parameter only close is allowed, even if the fixture is steered.
        if card_command:
            self.assertEqual(choice, "close")
        env = dict(self.env, H3_TEST_CHOICE=choice, H3_TEST_SCENARIO=scenario)
        command = [sys.executable, "-B", str(ROOT / "console_launcher.py")]
        if not card_command:
            command += ["--controller-dir", str(self.directory)]
        return self.spawn(command, env)

    def launch_in_job(self, kill_on_close):
        # The launcher owns the last job handle. Its exit exercises the actual lifetime policy.
        wrapper = """
import ctypes as c, runpy, sys
from pathlib import Path
k = c.WinDLL('kernel32', use_last_error=True)
k.CreateJobObjectW.restype = k.GetCurrentProcess.restype = c.c_void_p
job = c.c_void_p(k.CreateJobObjectW(None, None))
if not job:
    raise c.WinError(c.get_last_error())
if int(sys.argv[1]):
    info = c.create_string_buffer(144 if c.sizeof(c.c_void_p) == 8 else 112)
    size = c.c_ulong()
    if not k.QueryInformationJobObject(job, 9, info, len(info), c.byref(size)):
        raise c.WinError(c.get_last_error())
    # ExtendedLimitInformation starts with two LARGE_INTEGER values, then LimitFlags.
    c.c_ulong.from_buffer(info, 16).value |= 0x2000
    if not k.SetInformationJobObject(job, 9, info, size.value):
        raise c.WinError(c.get_last_error())
if not k.AssignProcessToJobObject(job, c.c_void_p(k.GetCurrentProcess())):
    raise c.WinError(c.get_last_error())
sys.argv = sys.argv[2:]
sys.path.insert(0, str(Path(sys.argv[0]).parent))
runpy.run_path(sys.argv[0], run_name='__main__')
"""
        command = [sys.executable, "-B", "-c", wrapper, str(int(kill_on_close)),
                   str(ROOT / "console_launcher.py"), "--status-page", "--controller-dir", str(self.directory)]
        return self.spawn(command, dict(self.env, H3_TEST_CHOICE="close", H3_TEST_SCENARIO="ready"))

    def test_restricted_job_keeps_single_console_alive(self):
        self.env["H3_TEST_COMFY_PORT"] = str(serve_comfyui(self).server_port)
        result = self.result(self.launch_in_job(False), direct=True)
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(len(self.events("child")), 1)
        self.assert_single_start()
        with urlopen(result["console_url"], timeout=5) as response:
            self.assertIn(b'id="stage"', response.read())
        with urlopen(result["console_url"] + "api/state", timeout=5) as response:
            self.assertTrue(json.load(response)["view"]["buttons"]["open"])

    def test_restricted_job_kill_on_close_never_starts(self):
        result = self.result(self.launch_in_job(True), direct=True)
        self.assertEqual(result["status"], "failure")
        self.assertIn("启动星轨小镇.pyw", result["reason"])
        self.assertEqual(self.events("child"), [])
        self.assertEqual(self.events("start"), [])

    def launch_direct(self, scenario):
        entry = ROOT / "console_launcher.py"
        command = ["python", "-B", entry.as_posix(), "--status-page"]
        if prompt_file := os.environ.get("H3_TEST_CARD_PROMPT_FILE"):
            lines = Path(prompt_file).read_text(encoding="utf-8").splitlines()
            saved_commands = [shlex.split(line) for line in lines if line.startswith("python ")]
            self.assertEqual(saved_commands, [command])
            command = saved_commands[0]
        command[0] = sys.executable
        command += ["--controller-dir", str(self.directory)]
        return self.spawn(command, dict(self.env, H3_TEST_CHOICE="close", H3_TEST_SCENARIO=scenario))

    def spawn(self, command, env):
        process = subprocess.Popen(command, cwd=self.directory, env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(process.wait, 5)
        self.addCleanup(process.kill)
        return process

    def result(self, process, *, direct=False):
        stdout, stderr = process.communicate(timeout=20)
        self.assertEqual(process.returncode, 0, stderr)
        if direct:
            self.assertEqual(self.events("chooser"), [])
        else:
            self.assertEqual(len(self.events("chooser")), 1)
            self.assertEqual(self.events("chooser")[0]["buttons"], ["2D 原版小窗", "3D 小镇"])
        return json.loads(stdout)

    def wait_for(self, condition):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if value := condition():
                return value
            time.sleep(0.05)
        self.fail("未出现预期的本机状态")

    def assert_single_start(self):
        starts = self.events("start")
        self.assertEqual(len(starts), 1)
        args = starts[0]["args"]
        self.assertEqual((args["gpu"], args["preset"], args["until_stopped"], args["retry_interval"]),
                         ("auto", "official", True, 5))

    def test_card_command_displays_two_choices_and_close_is_safe(self):
        result = self.result(self.launch("close", "closed", card_command=True))
        self.assertEqual(result["status"], "cancelled")
        for event in ("child", "check", "start", "browser"):
            self.assertEqual(self.events(event), [], event)

    def test_2d_original_window_reports_once_without_waiting_for_the_window_to_close(self):
        self.env["H3_TEST_COMFY_PORT"] = str(serve_comfyui(self).server_port)
        result = self.result(self.launch("2D 原版小窗", "ready"))
        self.assertEqual((result["console"], result["status"]), ("2d", "success"), result)
        self.assertEqual(result["gpu_shape"], "SHAPE_STANDARD")
        self.assert_single_start()
        self.assertEqual([item["url"] for item in self.events("browser")], [result["comfyui_url"]])
        pid = self.events("child")[0]["pid"]
        listed = subprocess.check_output(["tasklist.exe", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"])
        self.assertIn(f'"{pid}"'.encode(), listed)

    def test_3d_reports_after_one_verified_open_and_page_survives_the_card_command(self):
        self.env["H3_TEST_COMFY_PORT"] = str(serve_comfyui(self).server_port)
        result = self.result(self.launch("3D 小镇", "ready"))
        self.assertEqual((result["console"], result["status"]), ("3d", "success"), result)
        self.assert_single_start()
        self.assertEqual([item["url"] for item in self.events("browser")],
                         [result["console_url"], result["comfyui_url"]])
        with urlopen(result["console_url"], timeout=5) as response:
            self.assertIn(b'id="stage"', response.read())
        with urlopen(result["console_url"] + "api/state", timeout=5) as response:
            self.assertTrue(json.load(response)["view"]["buttons"]["open"])
        with urlopen(result["comfyui_url"], timeout=5) as response:
            self.assertIn(b"Isolated ComfyUI", response.read())

    def test_existing_operation_stays_busy_and_untouched(self):
        from startup_console import load_controller

        ctl = load_controller(CONTROLLER)
        store = ctl.StateStore(self.directory / "state" / "automation" / "h3-active-session.json")
        with store.lock():
            result = self.result(self.launch("3D 小镇", "busy"))
            self.assertEqual(result["status"], "busy")
            with urlopen(result["console_url"] + "api/state", timeout=5) as response:
                state = json.load(response)
            self.assertTrue(state["busy"])
            self.assertFalse(state["view"]["buttons"]["cancel"])
        self.assertEqual(self.events("start"), [])
        self.assertFalse(store.cancel_path.exists())

    def test_direct_card_starts_once_without_user_input_and_opens_verified_comfyui(self):
        self.env["H3_TEST_COMFY_PORT"] = str(serve_comfyui(self).server_port)
        result = self.result(self.launch_direct("ready"), direct=True)
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["gpu_shape"], "SHAPE_STANDARD")
        self.assert_single_start()
        self.assertEqual([item["url"] for item in self.events("browser")],
                         [result["console_url"], result["comfyui_url"]])
        with urlopen(result["console_url"] + "api/state", timeout=5) as response:
            self.assertTrue(json.load(response)["view"]["buttons"]["open"])
        with urlopen(result["comfyui_url"], timeout=5) as response:
            self.assertIn(b"Isolated ComfyUI", response.read())

    def test_direct_card_opens_the_status_page_when_the_controller_is_busy(self):
        from startup_console import load_controller

        ctl = load_controller(CONTROLLER)
        store = ctl.StateStore(self.directory / "state" / "automation" / "h3-active-session.json")
        with store.lock():
            result = self.result(self.launch_direct("busy"), direct=True)
            self.assertEqual(result["status"], "busy", result)
            with urlopen(result["console_url"] + "api/state", timeout=5) as response:
                state = json.load(response)
            self.assertTrue(state["busy"])
            self.assertIn("另一条 H3 命令", state["view"]["notice"])
        self.assertEqual([item["url"] for item in self.events("browser")], [result["console_url"]])
        self.assertEqual(self.events("start"), [])
        self.assertFalse(store.cancel_path.exists())

    def test_direct_card_reports_current_failure_and_keeps_the_status_page(self):
        result = self.result(self.launch_direct("failure"), direct=True)
        self.assertEqual(result["status"], "failure", result)
        self.assertEqual(result["reason"], "隔离控制器模拟失败")
        self.assert_single_start()
        self.assertEqual([item["url"] for item in self.events("browser")], [result["console_url"]])
        with urlopen(result["console_url"] + "api/state", timeout=5) as response:
            state = json.load(response)
        self.assertEqual(state["view"]["notice"], result["reason"])
        self.assertFalse(state["view"]["buttons"]["open"])

    def test_3d_stop_waiting_reports_pending_and_retains_the_record(self):
        process = self.launch("3D 小镇", "cancel")
        url = self.wait_for(lambda: next((event["url"] for event in self.events("browser")), None))

        def grabbing():
            with urlopen(url + "api/state", timeout=5) as response:
                state = json.load(response)
            return state["view"]["buttons"]["cancel"] and state["view"]["stage"] == 2

        self.wait_for(grabbing)
        request = Request(url + "api/cancel", b"{}", {
            "Origin": url.rstrip("/"), "Content-Type": "application/json",
        })
        with urlopen(request, timeout=5) as response:
            self.assertEqual(response.status, 202)
        result = self.result(process)
        self.assertEqual(result["status"], "cancelled")
        self.assertIn("仍未决", result["reason"])
        self.assert_single_start()
        self.assertEqual([item["url"] for item in self.events("browser")], [url])
        owner_path = self.directory / "state" / "automation" / "h3-active-session.json"
        owner = json.loads(owner_path.read_text(encoding="utf-8"))
        self.assertEqual(owner["runtime_id"], result["runtime_id"])
        self.assertTrue(owner["request_id"])

    def test_current_failure_is_returned_without_opening_comfyui(self):
        result = self.result(self.launch("3D 小镇", "failure"))
        self.assertEqual(result["status"], "failure")
        self.assertEqual(result["reason"], "隔离控制器模拟失败")
        self.assert_single_start()
        self.assertEqual([item["url"] for item in self.events("browser")], [result["console_url"]])
