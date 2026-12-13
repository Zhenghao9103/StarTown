"""Offline distribution checks. Never contact Colab."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from startup_console import DEFAULT_CONTROLLER, load_controller

ROOT = Path(__file__).resolve().parents[1]


class PortableH3(unittest.TestCase):
    def setUp(self):
        self.assertEqual(DEFAULT_CONTROLLER, ROOT / "controller")
        self.ctl = load_controller(DEFAULT_CONTROLLER)
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())) / "小镇 测试"
        self.tmp.mkdir()

    def test_default_and_explicit_paths(self):
        self.assertEqual(self.ctl.parser().parse_args(["start", "--gpu", "auto"]).preset, "official")
        with self.assertRaises(FileNotFoundError):
            load_controller(self.tmp)

    def test_official_workflows(self):
        from scripts.remote_setup import WORKFLOWS

        ctl = self.ctl
        with patch.object(ctl, "WORKFLOW_DIR", self.tmp):
            with self.assertRaisesRegex(ctl.ControlError, "H3_T2V"):
                ctl.workflow_payload()
            for name in WORKFLOWS[:3]:
                (self.tmp / name).write_text('{"nodes":[{"type":"fixture"}]}')
            self.assertTrue(ctl.workflow_payload())
            (self.tmp / WORKFLOWS[0]).write_text("bad")
            with self.assertRaises(ctl.ControlError):
                ctl.workflow_payload()

    def test_no_project_never_allocates(self):
        ctl = self.ctl
        api = Mock()
        args = ctl.parser().parse_args(["start", "--gpu", "auto"])
        with patch.object(ctl, "PROJECT", ""):
            code, data = ctl.run_command(args, api, ctl.StateStore(self.tmp / "session.json"))
        self.assertEqual(code, 1)
        self.assertIn("COLAB_PROJECT", data["error"])
        self.assertEqual(api.mock_calls, [])

    def test_variable_paths_and_isolation(self):
        ctrl = self.tmp / "controller"
        shutil.copytree(
            DEFAULT_CONTROLLER, ctrl, ignore=shutil.ignore_patterns("__pycache__", ".h3-frontend-cache")
        )
        env = dict(
            os.environ,
            LOCALAPPDATA=str(self.tmp),
            CLOUDSDK_CONFIG=str(self.tmp / "auth"),
            COLAB_PROJECT="first-project",
            STARTOWN_PLUGIN_DIR=str(self.tmp / "plugin"),
            STARTOWN_WORKFLOWS=str(self.tmp / "flows"),
        )

        def probe():
            cmd = "import h3_comfyui_ctl as c;print(c.STATE_PATH);print(c.PLUGIN_ENTRY);print(c.WORKFLOW_DIR)"
            return subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", "-c", cmd], env=env, cwd=ctrl, encoding="utf8"
            ).splitlines()

        first, entry, flows = probe()
        self.assertEqual(Path(entry), self.tmp / "plugin/tools/colab-mcp-server.mjs")
        self.assertEqual(Path(flows), self.tmp / "flows")
        self.assertEqual(first, probe()[0])
        self.assertFalse(Path(first).is_relative_to(ctrl))
        env["COLAB_PROJECT"] = "second-project"
        self.assertNotEqual(first, probe()[0])
        env["COLAB_PROJECT"] = "first-project"
        env["CLOUDSDK_CONFIG"] = str(self.tmp / "other")
        self.assertNotEqual(first, probe()[0])

    def test_only_official(self):
        ctl = self.ctl
        self.assertEqual(ctl.PRESETS, ("official",))
        from scripts.remote_stage_weights import preset_weights

        self.assertEqual(len(preset_weights("official")), 5)
        with self.assertRaises(ValueError):
            preset_weights("v12")
        self.assertNotIn("v12", (ROOT / "web/app.js").read_text(encoding="utf8"))

    def test_plugin_required_before_creation(self):
        ctl = self.ctl
        with (
            patch.object(ctl, "PROJECT", "star-test"),
            patch.object(ctl, "profile_key", return_value=ctl.PROFILE),
            patch.object(ctl, "PLUGIN_ENTRY", self.tmp / "missing.mjs"),
        ):
            with self.assertRaisesRegex(ctl.ControlError, "STARTOWN_PLUGIN_DIR"):
                ctl.preflight_local()

    def test_mcp_must_use_owned_runtime(self):
        ctl = self.ctl
        mcp = ctl.ColabMCP()
        mcp.exchange = Mock(
            return_value={
                "result": {"structuredContent": {"ok": True, "runtime": "runtimes/other", "stdout": "secret"}}
            }
        )
        with self.assertRaisesRegex(ctl.ControlError, "unexpected runtime"):
            mcp.run("remote_setup.py", "runtimes/h3-l4-isolated", timeout=3)
        sent = mcp.exchange.call_args.args[1]["arguments"]
        self.assertEqual(sent["runtime"], "runtimes/h3-l4-isolated")
        self.assertTrue(sent["keep"])
        self.assertEqual(sent["maxReattach"], 6)
        self.assertTrue(Path(sent["path"]).is_absolute())

    def test_owned_lifecycle(self):
        ctl = self.ctl
        store = ctl.StateStore(self.tmp / "active.json")
        owner = ctl.Session.new(
            "l4", {"variant": "VARIANT_GPU", "accelerator": "L4", "shape": ctl.STANDARD}
        ).owned()
        store.write(owner)
        api = Mock()
        remote = {"name": owner.name, "runtimeSpec": owner.runtime_spec}
        api.runtimes.return_value = [remote]
        with patch.object(ctl, "connect_comfyui") as connect:
            ctl.reconnect_runtime(api, store, 18200, True)
            self.assertEqual(connect.call_args.args[2].name, owner.name)
        with (
            patch.object(ctl, "drive_access_token", return_value="dummy-token"),
            patch.object(ctl, "colab_script_runner") as runner,
        ):
            run = runner.return_value.__enter__.return_value
            run.return_value = 'H3_UPLOAD_RESULT {"ok":true,"uploaded":[],"skipped":[]}'
            result = ctl.upload_outputs(api, store, no_browser=True)
            self.assertEqual(result["uploaded_count"], 0)
            self.assertEqual(run.call_args.args[1], owner.name)
        with self.assertRaises(ctl.ControlError):
            ctl.stop_runtime(api, store, "unrelated")
        api.delete.assert_not_called()
        api.runtimes.side_effect = [[remote], []]
        ctl.stop_runtime(api, store, owner.runtime_id)
        api.delete.assert_called_once_with(owner.runtime_id)
        self.assertIsNone(store.read())

    def test_incompatible_plugin(self):
        ctl = self.ctl
        with patch.object(ctl, "ColabMCP") as mcp:
            call = mcp.return_value.__enter__.return_value.exchange
            call.return_value = {"result": {"tools": [{"name": "colab_run_script", "inputSchema": None}]}}
            with self.assertRaisesRegex(ctl.ControlError, "STARTOWN_PLUGIN_DIR"):
                ctl.check_plugin_protocol()

    def test_empty_workflow_is_not_valid(self):
        from scripts.remote_setup import WORKFLOWS

        for name in WORKFLOWS[:3]:
            (self.tmp / name).write_text("{}")
        with (
            patch.object(self.ctl, "WORKFLOW_DIR", self.tmp),
            self.assertRaisesRegex(self.ctl.ControlError, "H3_T2V"),
        ):
            self.ctl.workflow_payload()

    def test_failed_auth_blocks_allocation(self):
        ctl = self.ctl
        args = ctl.parser().parse_args(["start", "--gpu", "auto"])
        api = ctl.ColabAPI()
        with (
            patch.object(ctl, "preflight_local"),
            patch.object(ctl, "workflow_payload", return_value="fixture"),
            patch.object(ctl, "check_plugin_protocol"),
            patch.object(api, "access_token", side_effect=ctl.ControlError("auth failure")),
            patch.object(api, "create") as create,
        ):
            code, result = ctl.run_command(args, api, ctl.StateStore(self.tmp / "active.json"))
            self.assertEqual(code, 1)
            self.assertIn("auth failure", result["error"])
            create.assert_not_called()

    def test_account_rotation_cannot_take_over_old_state(self):
        ctl = self.ctl
        adc = self.tmp / "application_default_credentials.json"
        with patch.object(ctl, "ADC", adc), patch.object(ctl, "PROJECT", "test-project"):
            adc.write_text(json.dumps({"refresh_token": "dummy-one"}))
            profile = ctl.profile_key()
            with patch.object(ctl, "PROFILE", profile):
                ctl.require_project()
                adc.write_text(json.dumps({"refresh_token": "dummy-two"}))
                self.assertNotEqual(profile, ctl.profile_key())
                with self.assertRaises(ctl.ControlError):
                    ctl.require_project()

    def test_tools_missing_or_wrong_workflow_stop_before_allocation(self):
        ctl = self.ctl
        args = ctl.parser().parse_args(["start", "--gpu", "auto"])
        api = Mock()
        server = self.tmp / "colab-mcp-server.mjs"
        server.touch()
        (self.tmp / "colab_client.mjs").touch()
        with (
            patch.object(ctl, "require_project"),
            patch.object(ctl, "PLUGIN_ENTRY", server),
            patch.object(ctl, "GCLOUD", server),
            patch.object(ctl, "NODE", self.tmp / "missing.exe"),
        ):
            code, res = ctl.run_command(args, api, ctl.StateStore(self.tmp / "active.json"))
            self.assertEqual(code, 1)
            self.assertIn("STARTOWN_NODE", res["error"])
        with patch.object(ctl, "preflight_local"), patch.object(ctl, "WORKFLOW_DIR", self.tmp):
            code, res = ctl.run_command(args, api, ctl.StateStore(self.tmp / "active.json"))
            self.assertEqual(code, 1)
            self.assertIn("STARTOWN_WORKFLOWS", res["error"])
        self.assertEqual(api.mock_calls, [])

    def test_current_profile_lock_and_session_shared_across_processes(self):
        ctl = self.ctl
        path = self.tmp / "shared.json"
        store = ctl.StateStore(path)
        store.write(ctl.Session("h3-l4-isolated", "l4"))
        code = """import h3_comfyui_ctl as c,sys
store=c.StateStore(c.Path(sys.argv[1]))
assert store.read().runtime_id=='h3-l4-isolated'
try:
 with store.lock():print('acquired')
except c.ControlError:print('busy')
"""

        def probe():
            return subprocess.check_output(
                [sys.executable, "-B", "-c", code, str(path)], cwd=DEFAULT_CONTROLLER, text=True
            ).strip()

        with store.lock():
            self.assertEqual(probe(), "busy")
        self.assertEqual(probe(), "acquired")
