"""Provision the pinned ComfyUI software and install missing workflows."""
import base64
import gzip
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


ROOT = Path("/content/minimax-h3-colab")
COMFY = ROOT / "ComfyUI"
LIST_HELPER = COMFY / "custom_nodes/ComfyUI-ListHelper"
COMFY_REVISION = "46cae1dcdc9aa948ab48af9a894005fb48956f70"
LIST_HELPER_REVISION = "ad233e83989a223a2a5bc49e02126dc0d42217fc"
WORKFLOWS = ("H3_T2V.json", "H3_I2V.json", "H3_FLF2V.json", "H3_R2V_3_Characters.json")


def checkout(repo, revision, target, child_env):
    if not (target / ".git").is_dir():
        if target.exists() and any(target.iterdir()):
            raise RuntimeError(f"Cannot initialize over existing files at {target}.")
        target.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", str(target)], check=True, env=child_env)
    git = ["git", "-C", str(target)]
    current = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True, env=child_env)
    if current.stdout.strip() != revision:
        subprocess.run(git + ["fetch", "--depth=1", repo, revision], check=True, env=child_env)
        subprocess.run(git + ["checkout", "--detach", "FETCH_HEAD"], check=True, env=child_env)


def install_workflows(directory, payload):
    packed = json.loads(gzip.decompress(base64.b64decode(payload, validate=True)))
    if not set(WORKFLOWS[:3]).issubset(packed) or not set(packed).issubset(WORKFLOWS):
        raise ValueError("Unexpected H3 workflow set.")
    contents = {name: base64.b64decode(data, validate=True) for name, data in packed.items()}
    return install_workflow_files(directory, contents)


def install_workflow_files(directory, contents):
    for data in contents.values():
        if not isinstance(json.loads(data), dict):
            raise ValueError("Invalid ComfyUI workflow JSON.")
    directory.mkdir(exist_ok=True, parents=True)
    for name, data in contents.items():
        path = directory / name
        if path.is_file():
            continue
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".h3-workflow-", delete=False) as stream:
            temp = Path(stream.name)
            try:
                stream.write(data)
                stream.close()
                try:
                    os.link(temp, path)
                except FileExistsError:
                    if not path.is_file():
                        raise
            finally:
                stream.close()
                temp.unlink(missing_ok=True)
    return sorted(contents)


def main():
    payload = os.environ.pop("H3_WORKFLOW_PAYLOAD")
    child_env = os.environ.copy()
    ROOT.mkdir(exist_ok=True)
    try:
        gpu_info = subprocess.check_output([
            "nvidia-smi", "--query-gpu=name,memory.total,driver_version,compute_cap",
            "--format=csv,noheader",
        ], text=True, timeout=15, env=child_env).strip().splitlines()[0]
        name, vram, driver, capability = (field.strip() for field in gpu_info.split(","))
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        raise RuntimeError("Could not read Colab GPU capability and driver via nvidia-smi.") from None
    print(f"GPU {name}, VRAM {vram}, driver {driver}, compute capability {capability}", flush=True)
    if float(capability) < 8 or int(driver.split(".")[0]) < 580:
        raise RuntimeError("MiniMax H3 INT8 requires compute capability 8.0+ and NVIDIA driver 580+.")
    ram = next(line for line in Path("/proc/meminfo").read_text().splitlines() if line.startswith("MemTotal:"))
    print(f"RAM {int(ram.split()[1]) / 2**20:.1f} GiB, free disk {shutil.disk_usage(ROOT).free / 2**30:.1f} GiB")
    checkout("https://github.com/Comfy-Org/ComfyUI.git", COMFY_REVISION, COMFY, child_env)
    checkout("https://github.com/dseditor/ComfyUI-ListHelper.git", LIST_HELPER_REVISION, LIST_HELPER, child_env)

    pip = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-cache-dir"]
    cuda_check = [sys.executable, "-c",
                  "import torch; assert torch.version.cuda and torch.version.cuda.startswith('13.0') "
                  "and torch.cuda.is_available(); print(torch.__version__, torch.version.cuda)"]
    if subprocess.run(cuda_check, capture_output=True, env=child_env).returncode:
        subprocess.run(pip + [
            "--upgrade", "--force-reinstall", "torch", "torchvision", "torchaudio",
            "--index-url", "https://download.pytorch.org/whl/cu130",
        ], check=True, env=child_env)
    subprocess.run(pip + [
        "-r", str(COMFY / "requirements.txt"),
        "-r", str(COMFY / "manager_requirements.txt"),
        "-r", str(LIST_HELPER / "requirements.txt"),
        "huggingface_hub", "hf_xet",
    ], check=True, env=child_env)
    subprocess.run(cuda_check, check=True, env=child_env)

    directory = COMFY / "user/default/workflows"
    workflows = install_workflows(directory, payload)
    print("H3_SETUP_RESULT " + json.dumps({
        "gpu": name, "ram_gib": round(int(ram.split()[1]) / 2**20, 1),
        "disk_free_gib": round(shutil.disk_usage(ROOT).free / 2**30, 1), "workflows": workflows,
    }), flush=True)


if __name__ == "__main__" or "H3_WORKFLOW_PAYLOAD" in os.environ:
    main()
