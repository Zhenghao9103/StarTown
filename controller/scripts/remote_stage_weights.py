"""Stage pinned models for an H3 preset in a detached Colab worker."""
import base64
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time


ROOT = Path("/content/minimax-h3-colab")
MODELS = ROOT / "ComfyUI/models"
DRIVE_MOUNT = Path("/content/drive")
DRIVE_MODELS = DRIVE_MOUNT / "MyDrive/H3_models/FL2VA"
LOCK_PATH = ROOT / "h3-ctl-weights.lock"
STATUS_PATH = ROOT / "h3-ctl-weights.json"
REPO = "Comfy-Org/MiniMax-H3"
REVISION = "4b53a35191437de05370da548e59aeabe2a5a09a"
WEIGHTS = (
    ("diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors", 20970379616,
     "e889202c41dafb67b10d67b97f0d8541508036a6090af23425a5c2615d03c47a"),
    ("text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", 15687142551,
     "35a88d51044231fe332301d7a62aa81e3f2cba62febeb446e2c1e3e0ef76f2c6"),
    ("vae/minimax_h3_video_vae_int8_convrot.safetensors", 2811065184,
     "52a2c8c73583c86e4f41cdcce3a6ad0ea562987bc0bf3d60a0cef5f5c8e60c0e"),
    ("vae/minimax_h3_audio_vae_fp32.safetensors", 605254808,
     "8e505d95dd1561d47abd43d4238fd40d9bb1ae9e147ed0a4cba778d76ae4db48"),
    ("loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors", 1956193000,
     "2339acdf19bfe123f46b971ea35d367a84adb85de43627e1eceafa5a5b2b111e"),
)

PRESETS = ("official",)
DEFAULT_PRESET = "official"


class WeightIntegrityError(RuntimeError):
    pass


def preset_weights(preset):
    if preset == "official":
        weights = tuple((name, size, digest, REPO, REVISION, name) for name, size, digest in WEIGHTS)
    else:
        raise ValueError(f"Unknown H3 weight preset: {preset}")
    for name, _, digest, *_ in weights:
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError(f"Invalid SHA256 in the {preset} weight manifest for {name}.")
    return weights


def hf_local_dir(repo_id):
    return ROOT / "hf" if repo_id == REPO else ROOT / "hf" / repo_id.replace("/", "--")


def atomic_write(target, content):
    staging = target.with_suffix(".tmp")
    staging.write_bytes(content)
    staging.replace(target)


def set_status(state, preset="official", **fields):
    atomic_write(STATUS_PATH, json.dumps({"state": state, "preset": preset, **fields}).encode())


def matches(path, size, digest):
    if not path.is_file() or path.stat().st_size != size:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == digest


def download_hf(name, repo_id=REPO, revision=REVISION):
    from huggingface_hub import hf_hub_download

    return Path(hf_hub_download(repo_id, name, revision=revision, token=False, local_dir=hf_local_dir(repo_id)))


def mounted_drive_source(name):
    source = DRIVE_MODELS / name
    return source if DRIVE_MOUNT.is_mount() and source.is_file() else None


def stage_file(target, name, size, digest, repo_id=REPO, revision=REVISION, repo_filename=None):
    if matches(target, size, digest):
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    repo_filename = name if repo_filename is None else repo_filename
    try:
        candidate = download_hf(repo_filename, repo_id, revision)
        if not matches(candidate, size, digest):
            candidate.unlink(missing_ok=True)
            raise WeightIntegrityError(f"Hugging Face size or SHA256 mismatch for {name}.")
        # Both paths are under /content/minimax-h3-colab on the same filesystem.
        candidate.replace(target)
    except Exception as hf_error:
        source = mounted_drive_source(name) or mounted_drive_source(repo_filename)
        if source is None:
            if isinstance(hf_error, WeightIntegrityError):
                raise
            raise RuntimeError(f"Hugging Face transfer failed for {name} ({type(hf_error).__name__}).") from None
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".h3-drive-", delete=False) as stream:
            candidate = Path(stream.name)
        try:
            shutil.copyfile(source, candidate)
            if not matches(candidate, size, digest):
                raise WeightIntegrityError(f"Drive size or SHA256 mismatch for {name}.")
            candidate.replace(target)
        finally:
            candidate.unlink(missing_ok=True)
    return True


def work(preset="official"):
    verified = []
    active_file = None
    try:
        for name, size, digest, repo_id, revision, filename in sorted(preset_weights(preset), key=lambda entry: entry[1]):
            active_file = name
            set_status("checking", preset, path=name, verified=verified, started_at=time.time())
            stage_file(MODELS / name, name, size, digest, repo_id, revision, filename)
            verified.append(name)
        set_status("complete", preset, verified=verified)
    except Exception as exc:
        reason = "INTEGRITY_MISMATCH" if isinstance(exc, WeightIntegrityError) else "STAGING_FAILED"
        set_status("failed", preset, path=active_file, error_type=type(exc).__name__,
                   error_reason=reason, verified=verified)
        raise


def weight_progress(state):
    report = {**state, "verified_count": len(state.get("verified", []))}
    name = state.get("path")
    spec = next((entry for entry in preset_weights(state.get("preset", "official")) if entry[0] == name), None)
    if state.get("state") != "checking" or spec is None:
        return report

    _, size, _, repo_id, _, filename = spec
    relative = Path(filename)
    cache = hf_local_dir(repo_id) / ".cache/huggingface/download" / relative.parent
    copies = (MODELS / Path(name).parent).glob(".h3-drive-*")
    newest = None
    for path in cache.glob(relative.name + ".*.incomplete"):
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        if newest is None or stat.st_mtime > newest.st_mtime:
            newest = stat
    for path in copies:
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        if stat.st_mtime >= state.get("started_at", float("inf")) and (
            newest is None or stat.st_mtime > newest.st_mtime
        ):
            newest = stat
    if newest is not None:
        report["partial_gb"] = round(min(newest.st_size, size) / 1_000_000_000, 2)
    return report


def status():
    import fcntl

    try:
        state = json.loads(STATUS_PATH.read_text())
    except FileNotFoundError:
        return {"state": "missing", "verified_count": 0}
    if state["state"] in {"starting", "checking"}:
        with LOCK_PATH.open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return weight_progress(state)
            latest = json.loads(STATUS_PATH.read_text())
            if latest["state"] in {"starting", "checking"}:
                return weight_progress({**latest, "state": "failed", "error_type": "WorkerExited"})
            return weight_progress(latest)
    return weight_progress(state)


def start(preset="official"):
    import fcntl

    preset_weights(preset)
    ROOT.mkdir(exist_ok=True)
    with LOCK_PATH.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return status()

        worker = ROOT / "h3-ctl-weight-worker.py"
        encoded = os.environ.get("H3_WEIGHT_WORKER_PAYLOAD")
        source = gzip.decompress(base64.b64decode(encoded, validate=True)) if encoded else Path(__file__).read_bytes()
        atomic_write(worker, source)
        set_status("starting", preset, verified=[])
        env = os.environ.copy()
        env.pop("H3_STAGE_MODE", None)
        env.pop("H3_WEIGHT_WORKER_PAYLOAD", None)
        with (ROOT / "h3-ctl-weights.log").open("wb") as log:
            try:
                subprocess.Popen(
                    [sys.executable, "-u", str(worker), "--worker", "--preset", preset], cwd=ROOT,
                    env=env, pass_fds=(lock.fileno(),), start_new_session=True,
                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                )
            except OSError:
                set_status("failed", preset, error_type="WorkerLaunchFailed")
                raise
    return status()


if __name__ == "__main__" or "H3_STAGE_MODE" in os.environ:
    preset = os.environ.get("H3_PRESET", "official")
    if "--preset" in sys.argv and "--worker" in sys.argv:
        preset = sys.argv[sys.argv.index("--preset") + 1]
    preset_weights(preset)
    if "--worker" in sys.argv:
        work(preset)
    else:
        state = status() if os.environ.get("H3_STAGE_MODE") == "status" else start(preset)
        print("H3_WEIGHT_STATUS " + json.dumps(state), flush=True)
