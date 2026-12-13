"""Start or inspect the loopback ComfyUI server and report its SSH host key."""
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener


ROOT = Path("/content/minimax-h3-colab")
COMFY = ROOT / "ComfyUI"
DRIVE = Path("/content/drive")
CACHE = DRIVE / "MyDrive/H3_models/FL2VA"
HOST_KEY = Path("/etc/ssh/ssh_host_ed25519_key.pub")
PROC = Path("/proc")
ORIGIN = "http://127.0.0.1:8188"
NODE = "MiniMaxH3ImageToVideo"
OPENER = build_opener(ProxyHandler({}))


def get(path, timeout):
    with OPENER.open(ORIGIN + path, timeout=timeout) as response:
        return json.load(response)


def probe(timeout):
    try:
        data = get("/system_stats", timeout)
        return data if data.get("system", {}).get("comfyui_version") else None
    except (URLError, TimeoutError, ValueError):
        return None


def stop_comfyui():
    address = "0100007F:1FFC"  # 127.0.0.1:8188 in /proc/net/tcp
    listeners = set()
    for row in (PROC / "net/tcp").read_text().splitlines()[1:]:
        fields = row.split()
        if fields[1] == address and fields[3] == "0A":
            listeners.add(f"socket:[{fields[9]}]")
    for entry in PROC.iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            if (entry / "cwd").resolve(strict=True) != COMFY.resolve():
                continue
            pidfd = os.pidfd_open(int(entry.name))
        except OSError:
            continue
        try:
            try:
                argv = (entry / "cmdline").read_bytes().split(b"\0")
                if not any(arg in (b"main.py", b"./main.py", os.fsencode(COMFY / "main.py")) for arg in argv):
                    continue
                if (b"--port", b"8188") not in zip(argv, argv[1:]):
                    continue
                if not any(socket_link(fd) in listeners for fd in (entry / "fd").iterdir()):
                    continue
            except OSError:
                continue
            poller = select.poll()
            poller.register(pidfd, select.POLLIN)
            signal.pidfd_send_signal(pidfd, signal.SIGTERM)
            if not poller.poll(10_000):
                signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                if not poller.poll(2_000):
                    raise RuntimeError("ComfyUI did not exit after SIGKILL.")
            return
        except ProcessLookupError:
            return
        finally:
            os.close(pidfd)
    if listeners or probe(2) is not None:
        raise RuntimeError("Could not identify the ComfyUI process listening on 127.0.0.1:8188.")


def socket_link(fd):
    try:
        return os.readlink(fd)
    except OSError:
        return None


def launch():
    config = ROOT / "drive-models.yaml"
    if DRIVE.is_mount() and CACHE.is_dir():
        config.write_text(
            f"h3_drive:\n    base_path: {CACHE}\n"
            "    diffusion_models: diffusion_models\n    text_encoders: text_encoders\n"
            "    vae: vae\n    loras: loras\n",
            encoding="utf-8",
        )
    else:
        config.write_text("{}\n", encoding="utf-8")
    log_path = ROOT / "h3-ctl-comfyui.log"
    deadline = time.monotonic() + 90
    with log_path.open("ab") as log:
        process = subprocess.Popen(
            [sys.executable, "-u", "main.py", "--listen", "127.0.0.1", "--port", "8188",
             "--enable-compress-response-body", "--extra-model-paths-config", str(config)],
            cwd=COMFY, start_new_session=True, stdin=subprocess.DEVNULL,
            stdout=log, stderr=subprocess.STDOUT,
        )
    while (remaining := deadline - time.monotonic()) > 0:
        stats = probe(min(2, remaining))
        if stats:
            return stats
        if process.poll() is not None:
            raise RuntimeError("ComfyUI exited before startup. See the h3-ctl-comfyui.log on Colab.")
        time.sleep(min(1, max(0, deadline - time.monotonic())))
    raise RuntimeError("ComfyUI startup exceeded 90 seconds. See the h3-ctl-comfyui.log on Colab.")


def main():
    preset = os.environ.get("H3_PRESET", "official")
    force_restart = os.environ.pop("H3_FORCE_RESTART", None) == "1"
    stats = probe(2)
    if force_restart and stats is not None:
        stop_comfyui()
        stats = None
    reused = stats is not None
    if not reused:
        stats = launch()
    key = HOST_KEY.read_text(encoding="ascii").split()
    if len(key) < 2 or key[0] != "ssh-ed25519":
        raise RuntimeError("Colab is missing its SSH ed25519 host public key.")
    result = {
        "reused": reused,
        "preset": preset,
        "version": stats["system"]["comfyui_version"],
        "gpus": [device["name"] for device in stats.get("devices", []) if "name" in device],
        "h3_node": NODE in get(f"/object_info/{NODE}", 10),
        "workflows": sorted(path.name for path in (COMFY / "user/default/workflows").glob("*.json")),
        "host_key": " ".join(key[:2]),
    }
    print("H3_LAUNCH_RESULT " + json.dumps(result), flush=True)


if __name__ == "__main__" or os.environ.get("H3_CTL_REMOTE") == "launch":
    main()
