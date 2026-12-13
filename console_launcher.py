"""Start H3 ComfyUI with a Windows status console."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time


DEFAULT_CONTROLLER = Path(__file__).resolve().parent / "controller"
GPU_MODE = "auto"
PRESET = "official"
RETRY_INTERVAL = 5
DESKTOP_ARGS = ("--auto-start", GPU_MODE, "--preset", PRESET, "--until-stopped",
                "--retry-interval", str(RETRY_INTERVAL))
SHARED_BUSY_ERROR = "Another H3 command is already changing this runtime."


def controller_busy(ctl, store):
    if not store.path.with_suffix(".lock").exists():
        return False
    try:
        with store.lock():
            return False
    except (ctl.ControlError, OSError):
        return True


def startup_report(code, snapshot, ctl, store):
    reason = snapshot.get("error") or snapshot.get("last_reason")
    if code == 0 and snapshot.get("status") == "ready":
        status = "success"
    elif code == 130:
        status = "cancelled"
        reason = {
            "PENDING": "已停止等待，原申请仍未决，归属记录已保留。",
            "GPU_ALLOCATED": "已停止等待，GPU 已分配，归属记录已保留。",
        }.get(reason, "已停止等待。")
    elif reason == SHARED_BUSY_ERROR:
        status, reason = "busy", "另一条 H3 命令正在操作此运行时。"
    else:
        status, reason = "failure", reason or "控制器未返回就绪结果。"
    report = {"status": status, "preset": snapshot.get("preset") or PRESET}
    if reason:
        report["reason"] = reason.splitlines()[0]
    for field in ("gpu", "runtime_id", "comfyui_version"):
        if snapshot.get(field):
            report[field] = snapshot[field]
    if snapshot.get("runtime_id"):
        try:
            owner = store.read()
        except (ctl.ControlError, OSError):
            owner = None
        if owner and owner.runtime_id == snapshot["runtime_id"]:
            shape = (owner.runtime_spec or {}).get("shape")
            if shape in (ctl.STANDARD, ctl.HIGHMEM):
                report["gpu_shape"] = shape
    return report


def publish_result(path, result):
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(result), encoding="utf-8")
    pending.replace(path)


def choose_and_launch(root, launch_2d, launch_3d):
    from tkinter import ttk

    root.title("H3 ComfyUI 状态栏")
    root.resizable(False, False)
    root.attributes("-topmost", True)
    selected = None
    settled = False

    def select(launch):
        nonlocal selected, settled
        if not settled:
            selected = launch
            settled = True
            root.quit()

    root.protocol("WM_DELETE_WINDOW", lambda: select(None))
    root.bind("<Escape>", lambda event: select(None))
    ttk.Button(root, text="2D 原版小窗", command=lambda: select(launch_2d)).grid(
        row=0, column=0, padx=(16, 6), pady=16, ipadx=10, ipady=6)
    ttk.Button(root, text="3D 小镇", command=lambda: select(launch_3d)).grid(
        row=0, column=1, padx=(6, 16), pady=16, ipadx=10, ipady=6)
    root.mainloop()
    root.withdraw()
    if selected is not None:
        return selected()


def run_desktop(controller_dir, result_path):
    from startup_console import load_controller

    ctl = load_controller(controller_dir)
    import h3_comfyui_ui as desktop

    store = ctl.StateStore()
    desktop_guard = ctl.StateStore(store.path.with_name("h3-desktop.json"))
    if controller_busy(ctl, desktop_guard) or controller_busy(ctl, store):
        publish_result(result_path, {
            "status": "busy", "reason": "原版状态栏已打开，或另一条 H3 命令正在操作此运行时。",
        })
        return

    pending = True

    # Keep the original entry point and observe its initial automatic operation.
    class ReportingWindow(desktop.StatusWindow):
        def finish(self, action, code, result):
            nonlocal pending
            super().finish(action, code, result)
            if pending and (action == "start" or (action == "check" and code)):
                pending = False
                report = startup_report(code, result, ctl, store)
                if report["status"] == "success":
                    if self.closing or self.notice:
                        report.update(status="failure", reason=self.notice or "窗口已关闭，未自动打开 ComfyUI。")
                    else:
                        report["comfyui_url"] = desktop.loopback_url(result.get("comfyui_url"))
                publish_result(result_path, report)

    desktop.StatusWindow = ReportingWindow
    code = desktop.main(DESKTOP_ARGS)
    if pending:
        report = ({"status": "busy", "reason": "原版状态栏无法获得窗口锁。"} if code
                  else {"status": "cancelled", "reason": "原版状态栏已关闭。"})
        publish_result(result_path, report)


def _job_allows_inheritance():
    """Only inherit a job that forbids breakaway and does not kill children on close."""
    import ctypes as c
    from ctypes import wintypes as w

    class BasicLimits(c.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", c.c_longlong), ("PerJobUserTimeLimit", c.c_longlong),
            ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", c.c_size_t),
            ("MaximumWorkingSetSize", c.c_size_t), ("ActiveProcessLimit", w.DWORD),
            ("Affinity", c.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD),
        ]

    kernel = c.WinDLL("kernel32")
    kernel.GetCurrentProcess.restype = w.HANDLE
    kernel.IsProcessInJob.argtypes = (w.HANDLE, w.HANDLE, c.POINTER(w.BOOL))
    kernel.QueryInformationJobObject.argtypes = (w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.POINTER(w.DWORD))
    member = w.BOOL()
    if not kernel.IsProcessInJob(kernel.GetCurrentProcess(), None, c.byref(member)) or not member.value:
        return False
    limits = BasicLimits()
    size = w.DWORD()
    # JobObjectBasicLimitInformation for the current job.
    if not kernel.QueryInformationJobObject(None, 2, c.byref(limits), c.sizeof(limits), c.byref(size)):
        return False
    breakaway_ok, silent_breakaway_ok, kill_on_close = 0x800, 0x1000, 0x2000
    return size.value == c.sizeof(limits) and not limits.LimitFlags & (
        breakaway_ok | silent_breakaway_ok | kill_on_close
    )


def _spawn_console(command):
    def spawn(flags):
        return subprocess.Popen(command, creationflags=flags, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    hint = f"请在桌面双击 {Path(__file__).with_name('启动星轨小镇.pyw')} 手动启动。"
    try:
        return spawn(subprocess.DETACHED_PROCESS | subprocess.CREATE_BREAKAWAY_FROM_JOB)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 5:
            raise
        if not _job_allows_inheritance():
            raise OSError(f"{exc}，无法确认状态页能在卡片退出后保留。{hint}") from exc
    try:
        return spawn(subprocess.DETACHED_PROCESS)
    except OSError as exc:
        raise OSError(f"兼容启动失败：{exc}。{hint}") from exc


def launch_console(choice, controller_dir):
    with TemporaryDirectory(prefix="h3-console-") as directory:
        result_path = Path(directory) / "result.json"
        script = Path(__file__).resolve()
        if choice == "3d":
            script = script.with_name("startup_console.py")
        result_option = "--desktop-result" if choice == "2d" else "--auto-start-result"
        process = _spawn_console([sys.executable, "-B", str(script), "--controller-dir", str(controller_dir),
                                  result_option, str(result_path)])
        while True:
            try:
                result = json.loads(result_path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                if process.poll() is None:
                    time.sleep(0.2)
                    continue
                if result_path.exists():
                    continue
                result = {"status": "failure", "reason": f"状态栏进程退出，退出码 {process.returncode}。"}
            return {"console": choice, **result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--controller-dir", type=Path, default=os.environ.get("H3_CONTROLLER_DIR", DEFAULT_CONTROLLER))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--status-page", action="store_true", help="直接打开状态页并自动启动 H3 ComfyUI")
    mode.add_argument("--desktop-result", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.desktop_result:
        try:
            run_desktop(args.controller_dir, args.desktop_result)
        except (OSError, RuntimeError) as exc:
            publish_result(args.desktop_result, {"status": "failure", "reason": f"无法启动原版状态栏：{exc}"})
        return
    if args.status_page:
        try:
            report = launch_console("3d", args.controller_dir)
        except OSError as exc:
            report = {"status": "failure", "reason": f"无法打开本机状态栏：{exc}"}
        print(json.dumps(report), flush=True)
        return

    import tkinter as tk

    try:
        root = tk.Tk()
        try:
            report = choose_and_launch(root, lambda: launch_console("2d", args.controller_dir),
                                       lambda: launch_console("3d", args.controller_dir))
        finally:
            root.destroy()
    except (OSError, tk.TclError) as exc:
        report = {"status": "failure", "reason": f"无法打开本机状态栏：{exc}"}
    print(json.dumps(report or {"status": "cancelled", "reason": "已取消选择。"}), flush=True)


if __name__ == "__main__":
    main()
