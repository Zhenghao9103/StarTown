"""Serve the H3 ComfyUI startup town on Windows loopback."""

import argparse
from dataclasses import dataclass, field
import importlib
import json
import os
from pathlib import Path
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Lock, Thread
import time
from urllib.parse import urlsplit

from console_launcher import (DEFAULT_CONTROLLER, GPU_MODE, PRESET, RETRY_INTERVAL,
                              controller_busy, publish_result, startup_report)


WEB_ROOT = Path(__file__).resolve().with_name("web")
LOOPBACK = "127.0.0.1"
READINESS_AGE = 30
READINESS_RETRY = 2


def load_controller(directory):
    source = directory.resolve() / "h3_comfyui_ctl.py"
    if not source.is_file():
        raise FileNotFoundError(f"找不到 H3 控制器：{source}")
    if str(source.parent) not in sys.path:
        sys.path.insert(0, str(source.parent))
    controller = importlib.import_module("h3_comfyui_ctl")
    if Path(controller.__file__).resolve() != source:
        raise RuntimeError("Python 已载入另一目录中的 H3 控制器。")
    return controller


class Rejected(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


@dataclass
class StartOperation:
    previous_run: str | None
    cancel: Event = field(default_factory=Event)
    finished: Event = field(default_factory=Event)
    code: int = 1
    result: dict = field(default_factory=dict)


@dataclass
class Readiness:
    owner: object
    checked_at: float
    version: str | None = None
    error: str = ""


def read_progress(path):
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(snapshot, dict):
            return snapshot
    except FileNotFoundError:
        return {}
    except (ValueError, OSError):
        pass
    return {"status": "error", "error": "无法读取控制器进度快照。"}


def duration(seconds):
    minutes, seconds = divmod(max(0, seconds or 0), 60)
    return f"{minutes:02d}:{seconds:02d}"


def status_text(snapshot):
    status, action = snapshot.get("status"), snapshot.get("action")
    if status == "running":
        if action == "upload-outputs":
            return "上传中"
        if action == "start" and snapshot.get("stage_index", 1) <= 2:
            return "抢卡中"
        return "部署中"
    return {"ready": "运行中", "cancelled": "已取消", "error": "异常",
            "checking": "核验中", "unavailable": "入口不可用"}.get(status, "待机")


def telemetry(snapshot):
    status, stage = snapshot.get("status"), snapshot.get("stage_index")
    gpu = (snapshot.get("gpu") or "").upper()
    if status == "ready":
        return f"{gpu} · ComfyUI {snapshot.get('comfyui_version') or ''}".strip()
    if status in ("checking", "unavailable"):
        return "正在核验当前 ComfyUI 入口…" if status == "checking" else "当前 ComfyUI 入口不可用。"
    if status == "cancelled":
        return {
            "PENDING": "已取消。原申请仍未决，记录已保留。",
            "GPU_ALLOCATED": f"已取消。{gpu} 已分配，归属记录已保留。",
        }.get(snapshot.get("last_reason"), "等待已取消。")
    if status == "error":
        return f"{snapshot.get('stage_label') or '操作'}异常 · {snapshot.get('last_reason') or '请查看日志'}"
    if status != "running":
        return "选择 GPU 开始。"
    if stage == 2 and snapshot.get("action") == "start":
        parts = []
        if snapshot.get("gpu_mode") == "auto":
            parts.append(f"先 L4 后标准 A100{' · 当前 ' + gpu if gpu else ''}")
        wait = "不限时" if snapshot.get("unlimited") else f"剩余 {duration(snapshot.get('wait_remaining_sec'))}"
        parts.extend([f"第 {snapshot.get('attempt') or 0} 次", duration(snapshot.get("elapsed_sec")), wait])
        if snapshot.get("next_retry_in_sec"):
            parts.append(f"距下次申请 {snapshot['next_retry_in_sec']}s")
        if snapshot.get("last_reason"):
            parts.append(snapshot["last_reason"])
        return " · ".join(parts)
    if stage == 4:
        weight = f"权重 {snapshot.get('weights_done', 0)}/{snapshot.get('weights_total', 0)}"
        partial = snapshot.get("partial_gb")
        return weight if partial is None else f"{weight} · 当前已下载 {partial:.2f} GB"
    return snapshot.get("stage_label") or "正在查询资格和运行状态…"


class StartupConsole:
    def __init__(self, controller, store, *, run=None, port=None):
        self.ctl = controller
        self.store = store
        self.run = run or controller.run_command
        self.read_api = controller.ColabAPI()
        self.port = controller.DEFAULT_PORT if port is None else port
        self.mutex = Lock()
        self.operation = None
        self.last_start = None
        self.readiness = None
        self.verifying = False

    def _shared_busy(self):
        return controller_busy(self.ctl, self.store)

    def _start_args(self, body):
        key, config = body.get("key"), body.get("config")
        if set(body) != {"key", "config"} or key not in self.ctl.START_GPUS:
            raise Rejected(400, "请选择自动、L4 或标准内存 A100。")
        if not isinstance(config, dict) or set(config) != {"preset", "unlimited", "minutes", "interval"}:
            raise Rejected(400, "请提供预设、等待上限和重试间隔。")
        preset, unlimited = config["preset"], config["unlimited"]
        minutes, interval = config["minutes"], config["interval"]
        if preset != PRESET or preset not in self.ctl.PRESETS:
            raise Rejected(400, "请选择已有的 H3 预设。")
        if type(unlimited) is not bool or type(minutes) is not int or type(interval) is not int:
            raise Rejected(400, "等待上限和重试间隔必须为整数。")
        try:
            self.ctl.nonnegative_integer(str(minutes))
            self.ctl.retry_seconds(str(interval))
        except argparse.ArgumentTypeError as exc:
            raise Rejected(400, f"等待须为非负整数分钟，重试间隔须至少 {self.ctl.MIN_RETRY_INTERVAL} 秒。") from exc
        argv = ["start", "--gpu", key, "--preset", preset, "--port", str(self.port),
                "--no-open-browser", "--retry-interval", str(interval)]
        argv.extend(["--until-stopped"] if unlimited else ["--wait-minutes", str(minutes)])
        return self.ctl.parser().parse_args(argv)

    def start(self, body):
        self._start(body)
        return {"accepted": True}

    def start_automatic(self):
        return self._start({"key": GPU_MODE, "config": {
            "preset": PRESET, "unlimited": True, "minutes": 20, "interval": RETRY_INTERVAL,
        }})

    def run_automatic(self, open_browser, *, console_url=None):
        rejected = None
        try:
            operation = self.start_automatic()
        except Rejected as exc:
            rejected = {"status": "busy" if exc.status == 409 else "failure", "reason": str(exc)}
        if console_url:
            try:
                open_browser(console_url)
            except OSError:
                pass  # The status URL remains available in the report.
        if rejected:
            return rejected
        operation.finished.wait()
        result = startup_report(operation.code, operation.result, self.ctl, self.store)
        if result["status"] == "success":
            try:
                url = self.open_url(expected_run=operation.result["run_id"])["url"]
                if not open_browser(url):
                    result.update(status="failure", reason="Windows 未能自动打开 ComfyUI。")
                result["comfyui_url"] = url
            except (Rejected, OSError, KeyError) as exc:
                result.update(status="failure", reason=str(exc))
        return result

    def _start(self, body):
        args = self._start_args(body)
        with self.mutex:
            if self.operation is not None:
                raise Rejected(409, "启动已在进行中。")
            if self._shared_busy():
                raise Rejected(409, "另一条 H3 命令正在操作此运行时。")
            disk = read_progress(self.store.progress_path)
            operation = self.operation = StartOperation(disk.get("run_id"))
            Thread(target=self._run_start, args=(args, operation)).start()
        return operation

    def _run_start(self, args, operation):
        try:
            code, result = self.run(args, self.ctl.ColabAPI(), self.store, cancel_event=operation.cancel)
        except Exception as exc:
            code, result = 1, {"error": self.ctl.command_error(exc)}
        if code == 1:
            result = {"action": "start", **result, "status": "error"}
        with self.mutex:
            self.last_start = (operation.previous_run, result)
            self.operation = None
            operation.code, operation.result = code, result
            operation.finished.set()

    def _snapshot(self):
        disk = read_progress(self.store.progress_path)
        operation = self.operation
        if operation is not None:
            if (disk.get("run_id") != operation.previous_run and disk.get("pid") == os.getpid()
                    and disk.get("action") == "start"):
                return disk, True, ""
            return {"status": "running", "action": "start", "stage_index": 1,
                    "stage_label": "正在准备启动…"}, True, ""
        if self._shared_busy():
            active = disk if disk.get("status") == "running" else {}
            return active, True, "另一条 H3 命令正在操作此运行时。"
        if self.last_start is not None:
            previous_run, result = self.last_start
            if disk.get("run_id") in (previous_run, result.get("run_id")):
                return result, False, ""
        if disk.get("status") == "running":
            disk = {**disk, "status": "error", "error": "控制器操作已中断，当前没有启动在执行。"}
        return disk, False, ""

    def _grabbing(self, snapshot):
        return (self.operation is not None and snapshot.get("status") == "running"
                and snapshot.get("stage_index", 1) <= 2)

    def cancel(self):
        with self.mutex:
            snapshot, _, _ = self._snapshot()
            if not self._grabbing(snapshot):
                raise Rejected(409, "当前没有本状态栏可停止的 GPU 等待。")
            self.operation.cancel.set()
        return {"accepted": True}

    @staticmethod
    def _url(owner):
        return f"http://{LOOPBACK}:{owner.local_port}/"

    def _candidate(self, snapshot, owner):
        if snapshot.get("status", "idle") not in ("idle", "ready"):
            return False
        if not (owner and not owner.request_id and not owner.awaiting_visibility
                and owner.local_port and owner.ssh_pid and owner.ssh_creation_time):
            return False
        if snapshot.get("status") != "ready":
            return True
        return (snapshot.get("runtime_id") == owner.runtime_id and snapshot.get("gpu") == owner.gpu
                and snapshot.get("preset", owner.preset) == owner.preset
                and snapshot.get("comfyui_url") == self._url(owner))

    def _require_tunnel(self, owner):
        ctl = self.ctl
        if not (ctl.ssh_process(owner.ssh_pid, expected_creation=owner.ssh_creation_time)
                and ctl.port_reachable(owner.local_port)):
            raise ctl.ControlError("归属记录中的 SSH 隧道或回环端口已断开。")

    def _require_live_owner(self, owner):
        ctl = self.ctl
        remote = ctl.find_owned(owner, self.read_api.runtimes())
        if remote is None:
            raise ctl.ControlError("Colab 未列出归属记录中的运行时。")
        ctl.verify_gpu(owner, remote)

    def _verified(self, owner, version):
        safe_version = version if isinstance(version, str) and self.ctl.VERSION.fullmatch(version) else None
        return Readiness(owner, time.monotonic(), safe_version)

    def _verify_in_background(self, owner, *, refresh):
        ctl = self.ctl
        try:
            self._require_live_owner(owner)
            if refresh:
                version = ctl.verify_comfyui_identity(
                    owner.gpu, lambda path: ctl.local_http(owner.local_port, path, timeout=2))
            else:
                version = ctl.verify_comfyui(owner.local_port, owner.gpu, preset=owner.preset)
            self._require_tunnel(owner)
            result = self._verified(owner, version)
        except Exception as exc:
            result = Readiness(owner, time.monotonic(), error=ctl.command_error(exc))
        with self.mutex:
            self.readiness = result
            self.verifying = False

    def _readiness_view(self, snapshot, owner):
        if not self._candidate(snapshot, owner):
            self.readiness = None
            if snapshot.get("status") == "ready":
                return "unavailable", "就绪快照与当前归属或 SSH 隧道记录无法匹配。"
            return None, ""
        try:
            self._require_tunnel(owner)
        except (self.ctl.ControlError, OSError) as exc:
            self.readiness = None
            return "unavailable", self.ctl.command_error(exc)
        result = self.readiness
        same_owner = result is not None and result.owner == owner
        if same_owner:
            age = time.monotonic() - result.checked_at
            if not result.error and age < READINESS_AGE:
                return "ready", ""
            if result.error and age < READINESS_RETRY:
                return "unavailable", result.error
        if not self.verifying:
            self.verifying = True
            Thread(target=self._verify_in_background, args=(owner,),
                   kwargs={"refresh": same_owner and not result.error}, daemon=True).start()
        if same_owner and result.error:
            return "unavailable", result.error
        return "checking", ""

    def open_url(self, *, expected_run=None):
        ctl = self.ctl
        while True:
            with self.mutex:
                snapshot, owner = self._open_candidate(expected_run)
                status, notice = self._readiness_view(snapshot, owner)
            if status == "ready":
                break
            if expected_run is None or status != "checking":
                raise Rejected(409, notice or "当前 ComfyUI 入口尚未通过核验。")
            time.sleep(0.2)
        try:
            self._require_live_owner(owner)
            version = ctl.verify_comfyui_identity(
                owner.gpu, lambda path: ctl.local_http(owner.local_port, path, timeout=2))
            self._require_tunnel(owner)
        except Exception as exc:
            error = ctl.command_error(exc)
            with self.mutex:
                self.readiness = Readiness(owner, time.monotonic(), error=error)
            raise Rejected(409, error) from None
        with self.mutex:
            _, current_owner = self._open_candidate(expected_run)
            if current_owner != owner:
                raise Rejected(409, "运行时归属或入口已变更，请重试。")
            self.readiness = self._verified(owner, version)
            return {"url": self._url(owner)}

    def _open_candidate(self, expected_run=None):
        snapshot, busy, _ = self._snapshot()
        if busy:
            raise Rejected(409, "控制器正在操作此运行时。")
        if expected_run is not None and snapshot.get("run_id") != expected_run:
            raise Rejected(409, "本轮启动的就绪快照已更换。")
        try:
            owner = self.store.read()
        except (self.ctl.ControlError, OSError) as exc:
            raise Rejected(409, self.ctl.command_error(exc)) from None
        if not self._candidate(snapshot, owner):
            raise Rejected(409, "当前 ComfyUI 入口与可用归属记录无法匹配。")
        return snapshot, owner

    def state(self):
        with self.mutex:
            snapshot, busy, notice = self._snapshot()
            grabbing = self._grabbing(snapshot)
            cancelling = grabbing and self.operation.cancel.is_set()
            if cancelling:
                notice = "正在停止等待并核对本次申请结果…"
            readiness = None
            owner = None
            try:
                owner = self.store.read()
                if not busy:
                    readiness, detail = self._readiness_view(snapshot, owner)
                    notice = detail or notice
            except (self.ctl.ControlError, OSError) as exc:
                notice = notice or self.ctl.command_error(exc)
                if not busy and snapshot.get("status") == "ready":
                    readiness = "unavailable"
            if readiness == "ready":
                snapshot = {**snapshot, "status": readiness, "stage_index": 5, "progress_pct": 100,
                            "gpu": owner.gpu, "comfyui_version": self.readiness.version}
            elif readiness is not None:
                snapshot = {**snapshot, "status": readiness, "stage_index": 5, "progress_pct": 93}
        buttons = {key: not busy for key in self.ctl.START_GPUS}
        buttons.update(cancel=grabbing and not cancelling, open=readiness == "ready")
        qualification = "L4 / A100 资格由控制器查询"
        if owner is not None:
            label = "申请待确认" if owner.request_id else "已有归属"
            qualification = f"{owner.gpu.upper()} {label}"
        return {
            "view": {
                "state": status_text(snapshot), "stage": snapshot.get("stage_index", 0),
                "progress": snapshot.get("progress_pct", 0), "telemetry": telemetry(snapshot),
                "notice": notice or snapshot.get("error", ""), "buttons": buttons,
                "qualifications": qualification,
                "weights_total": snapshot.get("weights_total", 0), "weights_done": snapshot.get("weights_done", 0),
            },
            "logs": snapshot.get("recent_logs", []), "busy": busy, "grabbing": grabbing,
        }


class ConsoleHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB_ROOT), **kwargs)

    def handle(self):
        try:
            super().handle()
        except ConnectionError:
            # A reload or offline browser can close a polling request in flight.
            pass

    def log_request(self, code="-", size="-"):
        pass

    def list_directory(self, path):
        self.send_error(404)
        return None

    @property
    def authority(self):
        return f"{LOOPBACK}:{self.server.server_port}"

    def _require_host(self):
        if self.headers.get_all("Host") != [self.authority]:
            raise Rejected(403, "请通过本机状态栏地址访问。")

    def _json(self, status, data):
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def _request_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError
        except (ValueError, TimeoutError):
            raise Rejected(400, "请求内容须为有效的 JSON 对象。") from None
        if self.headers.get_all("Origin") != [f"http://{self.authority}"]:
            raise Rejected(403, "操作必须从本机同源状态栏发起。")
        if self.headers.get_content_type() != "application/json":
            raise Rejected(415, "请求必须使用 JSON。")
        try:
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            raise Rejected(400, "请求内容须为有效的 JSON 对象。") from None
        return body

    def send_head(self):
        try:
            self._require_host()
        except Rejected as exc:
            self._json(exc.status, {"error": str(exc)})
            return None
        path = urlsplit(self.path).path
        if path == "/api/state":
            self._json(200, self.server.console.state())
            return None
        if path.startswith("/api/") or not Path(self.translate_path(path)).resolve().is_relative_to(WEB_ROOT):
            self._json(404, {"error": "找不到此入口。"})
            return None
        return super().send_head()

    def do_POST(self):
        try:
            self._require_host()
            self.connection.settimeout(5)
            body = self._request_body()
            if self.path == "/api/action":
                result = self.server.console.start(body)
            elif self.path == "/api/cancel" and not body:
                result = self.server.console.cancel()
            elif self.path == "/api/open" and not body:
                self._json(200, self.server.console.open_url())
                return
            else:
                raise Rejected(404, "找不到此操作。")
            self._json(202, result)
        except Rejected as exc:
            self._json(exc.status, {"error": str(exc)})


def make_server(console, port=0):
    server = ThreadingHTTPServer((LOOPBACK, port), ConsoleHandler)
    server.console = console
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--controller-dir", type=Path,
                        default=os.environ.get("H3_CONTROLLER_DIR", DEFAULT_CONTROLLER))
    parser.add_argument("--listen-port", type=int, default=0)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--auto-start-result", type=Path,
                        help="按 Orca 卡片参数自动启动，将本轮结果写入指定 JSON 文件")
    args = parser.parse_args(argv)
    if args.auto_start_result and args.no_browser:
        parser.error("--auto-start-result needs automatic browser opening")
    sys.dont_write_bytecode = True
    try:
        ctl = load_controller(args.controller_dir)
        with make_server(StartupConsole(ctl, ctl.StateStore()), args.listen_port) as server:
            url = f"http://{LOOPBACK}:{server.server_port}/"
            print(f"H3 ComfyUI 3D · {url}", flush=True)
            if args.auto_start_result:
                from webbrowser import open as open_browser

                def start_and_report():
                    result = server.console.run_automatic(open_browser, console_url=url)
                    publish_result(args.auto_start_result, {"console_url": url, **result})

                Thread(target=start_and_report, daemon=True).start()
            elif not args.no_browser:
                import webbrowser

                Thread(target=webbrowser.open, args=(url,), daemon=True).start()
            server.serve_forever()
    except KeyboardInterrupt:
        return 0
    except (OSError, RuntimeError) as exc:
        if args.auto_start_result:
            publish_result(args.auto_start_result, {"status": "failure", "reason": f"无法启动 3D 状态栏：{exc}"})
        print(f"无法启动 H3 ComfyUI 3D：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
