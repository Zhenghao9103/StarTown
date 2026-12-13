"""Desktop-only adapter. Reuse the controller and loopback HTTP handler."""
import os
from pathlib import Path
import subprocess
import webbrowser
from threading import Thread

from startup_console import (DEFAULT_CONTROLLER, Rejected, StartupConsole,
                             load_controller, make_server, read_progress)


class DesktopConsole(StartupConsole):
    actions = {"check": "check", "release": "stop", "upload": "upload-outputs",
               "reconnect": "reconnect"}
    labels = {"check": "正在刷新状态", "stop": "正在释放 GPU",
              "upload-outputs": "正在上传成品", "reconnect": "正在重连隧道"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.extra = None
        self.qualification = None

    def _start_args(self, body):
        key = body.get("key")
        if not isinstance(key, str) or key not in self.actions:
            return super()._start_args(body)
        fields = {"key", "confirmed", "runtime_id"} if key == "release" else {"key"}
        if set(body) != fields:
            raise Rejected(400, "操作参数不完整。")
        argv = [self.actions[key]]
        if key != "check":
            try:
                owner = self.store.read()
            except (OSError, self.ctl.ControlError) as exc:
                raise Rejected(409, self.ctl.command_error(exc)) from None
            if not owner:
                raise Rejected(409, "没有当前归属的运行时。")
            if key == "release":
                if body["confirmed"] is not True or body["runtime_id"] != owner.runtime_id:
                    raise Rejected(409, "未确认或运行时已变更，请重新确认。")
                argv.extend(["--runtime-id", owner.runtime_id])
            else:
                if key == "upload" and owner.request_id:
                    raise Rejected(409, "申请尚未确认，不能上传。")
                argv.append("--no-open-browser")
                if key == "reconnect":
                    argv.extend(["--port", str(self.port)])
        return self.ctl.parser().parse_args(argv)

    def open_url(self, *, expected_run=None):
        result = super().open_url(expected_run=expected_run)
        if not webbrowser.open(result["url"]):
            raise Rejected(503, "无法打开默认浏览器。")
        return {**result, "opened": True}

    def _run_start(self, args, operation):
        if args.command == "start":
            return super()._run_start(args, operation)
        with self.mutex:
            self.extra = args.command
            self.readiness = None
        eligibility = None
        try:
            code, result = self.run(args, self.ctl.ColabAPI(), self.store, cancel_event=operation.cancel)
            disk = read_progress(self.store.progress_path)
            # check and upload return reports, not UI snapshots. Never expose raw reports.
            snapshot = disk if disk.get("run_id") != operation.previous_run else {}
            if code:
                snapshot = {**snapshot, "status": "error", "error": result.get("error") or "操作未完成"}
            elif args.command == "check":
                shapes = result.get("gpu_eligibility", {})
                if shapes:
                    eligibility = " · ".join(gpu + (" 标准可用" if shapes.get(gpu, {}).get("standard") else " 标准不可用")
                                             for gpu in ("L4", "A100"))
        except Exception as exc:
            code, snapshot = 1, {"status":"error", "error":self.ctl.command_error(exc)}
        with self.mutex:
            if eligibility:
                self.qualification = eligibility
            self.last_start = (operation.previous_run, snapshot)
            self.extra = self.operation = None
            operation.code, operation.result = code, snapshot
            operation.finished.set()

    def _snapshot(self):
        if self.extra:
            disk = read_progress(self.store.progress_path)
            if disk.get("run_id") != self.operation.previous_run and disk.get("action") == self.extra:
                return disk, True, ""
            return {"action":self.extra, "status":"running", "stage_label":self.labels[self.extra]}, True, ""
        return super()._snapshot()

    def _grabbing(self, snapshot):
        return not self.extra and super()._grabbing(snapshot)

    def state(self):
        data = super().state()
        view = data["view"]
        view["desktop"] = True
        try:
            owner = self.store.read()
        except (OSError, self.ctl.ControlError):
            owner = None
        idle = not data["busy"]
        owned = idle and owner is not None
        view["buttons"].update(check=idle, reconnect=owned, release=owned,
                               upload=owned and not owner.request_id)
        if owned:
            view["releaseTarget"] = owner.runtime_id
            view["releaseGPU"] = owner.gpu.upper()
        if self.qualification and not owner:
            view["qualifications"] = self.qualification
        if data["busy"] and self.extra:
            view["state"] = self.labels[self.extra]
            view["telemetry"] = self.labels[self.extra] + "…"
        return data


def launch(console):
    binary = Path(__file__).resolve().parent / "desktop-preview/live/Town.exe"
    if not binary.is_file():
        raise FileNotFoundError("请先运行 python desktop-preview/build.py --live")
    with make_server(console) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            return subprocess.call([binary, str(server.server_port)])
        finally:
            server.shutdown()
            with console.mutex:
                pending = console.operation
            if pending:
                pending.finished.wait()


if __name__ == "__main__":
    controller = load_controller(Path(os.environ.get("H3_CONTROLLER_DIR", DEFAULT_CONTROLLER)))
    raise SystemExit(launch(DesktopConsole(controller, controller.StateStore())))
