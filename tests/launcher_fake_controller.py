"""Run the real controller's local state and parser with network operations replaced."""

import os
from pathlib import Path


source = Path(os.environ["H3_TEST_CONTROLLER_SOURCE"])
exec(compile(source.read_bytes(), str(source), "exec"))

from launcher_windows_hooks import record


class StateStore(StateStore):
    def __init__(self, path=Path(__file__).parent / "state/automation/h3-active-session.json"):
        super().__init__(path)


class ColabAPI:
    def runtimes(self):
        owner = StateStore().read()
        return [{"name": owner.name, "runtimeSpec": owner.runtime_spec}] if owner else []


def ssh_process(pid, *, expected_creation):
    return (pid, expected_creation) == (123, 456)


def verify_comfyui(port, gpu, *, preset):
    return verify_comfyui_identity(gpu, lambda path: local_http(port, path, timeout=2))


def run_command(args, api, store, *, cancel_event=None):
    if args.command == "check":
        record("check")
        return 0, {"gpu_eligibility": {
            gpu: {"standard": True, "highmem": False} for gpu in ("L4", "A100")
        }, "owned_session": None}
    if args.command != "start":
        raise AssertionError(f"Unexpected fake command: {args.command}")
    with store.lock():
        record("start", args=vars(args))
        progress = Progress(args, store.progress_path, None)
        progress.stage(2, gpu="l4", attempt=1)
        scenario = os.environ["H3_TEST_SCENARIO"]
        if scenario == "failure":
            progress.update(status="error", last_reason="FAKE_ERROR")
            return 1, {**progress.data, "error": "隔离控制器模拟失败"}
        if scenario == "cancel":
            pending = Session.new("l4", {"variant": "VARIANT_GPU", "accelerator": "L4", "shape": STANDARD})
            store.write(pending)
            if not cancel_event.wait(120):
                return 1, {"error": "没有收到隔离取消请求"}
            progress.update(status="cancelled", runtime_id=pending.runtime_id, last_reason="PENDING")
            return 130, progress.data
        if scenario != "ready":
            raise AssertionError(f"Unexpected fake scenario: {scenario}")
        port = int(os.environ["H3_TEST_COMFY_PORT"])
        owner = Session("h3-l4-launcher-test", "l4",
                        {"variant": "VARIANT_GPU", "accelerator": "L4", "shape": STANDARD},
                        ssh_pid=123, ssh_creation_time=456, local_port=port, preset=args.preset)
        store.write(owner)
        version = verify_comfyui(port, owner.gpu, preset=owner.preset)
        progress.stage(5, runtime_id=owner.runtime_id)
        progress.update(status="ready", comfyui_url=f"http://127.0.0.1:{port}/", comfyui_version=version)
        return 0, progress.data
