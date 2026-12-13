"""Manage one locally owned MiniMax H3 ComfyUI runtime on Windows."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
import base64
from collections import deque
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime
import gzip
import hashlib
import shutil
from http.client import HTTPException
from importlib.util import find_spec
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID, uuid4


ROOT = Path(__file__).resolve().parent
PROJECT = os.environ.get("COLAB_PROJECT", "").strip()
HOME = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "StarTown"
SDK_CONFIG = Path(os.environ.get("CLOUDSDK_CONFIG") or Path(os.environ.get("APPDATA", Path.home())) / "gcloud")
ADC = Path(os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") or SDK_CONFIG / "application_default_credentials.json")


def executable(variable, name, *locations):
    configured = os.environ.get(variable)
    if configured:
        return Path(configured)
    found = shutil.which(name)
    if found:
        return Path(found)
    return next((path for path in locations if path.is_file()), ROOT / "missing-tools" / name)


GCLOUD = executable("GCLOUD_CMD", "gcloud.cmd", *(
    Path(os.environ[base]) / "Google/Cloud SDK/google-cloud-sdk/bin/gcloud.cmd"
    for base in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)") if base in os.environ))
NODE = executable("STARTOWN_NODE", "node.exe", Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "nodejs/node.exe")
PLUGIN_ENTRY = Path(os.environ.get("STARTOWN_PLUGIN_DIR") or HOME / "agy-colab-train") / "tools/colab-mcp-server.mjs"
WORKFLOW_DIR = Path(os.environ.get("STARTOWN_WORKFLOWS") or HOME / "workflows")
MCP_ENTRY = ROOT / "scripts/start-mcp.mjs"


def profile_key():
    # Do not persist credentials. A changed ADC identity must not inherit another session.
    try:
        config = json.loads(ADC.read_text(encoding="utf-8"))
        identity = config.get("client_email") or config.get("refresh_token") or config.get("client_id")
    except (OSError, ValueError, AttributeError):
        identity = None
    profile = [PROJECT, str(ADC.resolve()).casefold(), identity]
    return hashlib.sha256(json.dumps(profile).encode()).hexdigest()[:24]


PROFILE = profile_key()
STATE_DIR = HOME / "profiles" / PROFILE
STATE_PATH = STATE_DIR / "automation/h3-active-session.json"
DRIVE_AUTH_DIR = STATE_DIR / "automation/h3-drive-auth"
DRIVE_ROOT_FOLDER = "H3-ComfyUI-Outputs"
DRIVE_FOLDER_ID = re.compile(r"[A-Za-z0-9_-]{10,128}")
DRIVE_AUTH_HINT = (
    f"Set CLOUDSDK_CONFIG to '{DRIVE_AUTH_DIR}' and run "
    f"& '{GCLOUD}' auth application-default login --scopes "
    "'https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/drive.file' "
    f"then & '{GCLOUD}' auth application-default set-quota-project {PROJECT}."
)
SCRIPTS = ROOT / "scripts"
OPENSSH = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/OpenSSH"
SSH = OPENSSH / "ssh.exe"
SSH_KEYGEN = OPENSSH / "ssh-keygen.exe"
API_ORIGIN = "https://colaboratory.googleapis.com"
HIGHMEM = "SHAPE_HIGHMEM"
STANDARD = "SHAPE_STANDARD"
GPUS = ("l4", "a100")
AUTO_GPU = "auto"
AUTO_ORDER = ("l4", "a100")
START_GPUS = (*GPUS, AUTO_GPU)
PRESETS = ("official",)
DEFAULT_PRESET = "official"
DEFAULT_PORT = 18188
DEFAULT_RETRY_INTERVAL = 5
MIN_RETRY_INTERVAL = 5
STAGES = ("查资格", "抢卡", "装环境", "权重", "开界面")
STAGE_PERCENT = (5, 15, 38, 55, 93)
VERSION = re.compile(r"v?[0-9]{1,5}(?:\.[0-9]{1,5}){1,3}(?:[.-]?(?:dev|rc|a|b|post)[0-9]{1,5})?")
SPEC_ENUM = re.compile(r"[A-Z][A-Z0-9_]{0,39}")
AUTH_HINT = (
    f"Run & '{GCLOUD}' auth application-default login --client-id-file '<Colab OAuth client.json>' "
    "--scopes 'https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/colaboratory' "
    f"and then & '{GCLOUD}' auth application-default set-quota-project {PROJECT}. "
    "For HTTP 403, also check the Colab API and project permissions."
)
RUNTIME_ID = re.compile(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
OPERATION_NAME = re.compile(r"operations/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*")
ACCOUNT_ERROR = re.compile(
    r"quota|balance|compute.un|permission|billing|too.many|rate.limit|"
    r"unauthenticated|invalid.grant|access.token.scope|insufficient.credit",
    re.I,
)
CAPACITY_ERROR = re.compile(
    r"\bno.runtimes\b|\bcapacity\b|\bout.of.stock\b|\bresource.pool.exhausted\b", re.I
)


class ControlError(RuntimeError):
    """An operator-facing error that contains no credentials."""

    reason = "OPERATION_ERROR"

    def __init__(self, message, *, reason=None):
        super().__init__(message)
        if reason is not None:
            self.reason = reason


class ReadinessError(ControlError):
    reason = "UI_HEALTH_FAILED"


class HttpReadTimeout(ReadinessError):
    reason = "HTTP_TIMEOUT"


class SocketReadTimeout(ReadinessError):
    reason = "WS_TIMEOUT"


class ModelReadinessError(ReadinessError):
    """Model verification failed after core ComfyUI checks passed."""


class TransientError(ControlError):
    """An API result whose remote outcome could be uncertain."""


class MCPConnectionError(ControlError):
    reason = "MCP_DISCONNECTED"


class MCPTimeout(MCPConnectionError):
    reason = "MCP_TIMEOUT"


class MCPSessionError(MCPConnectionError):
    reason = "MCP_SESSION_FAILED"


class AllocationCancelled(ControlError):
    def __init__(self, state=None):
        self.state = state
        if state is None:
            message = "已取消等待，当前申请无残留运行时。"
        elif state.request_id:
            message = f"已取消等待。申请 {state.runtime_id} 的结果仍未确认，原请求已保留。"
        else:
            message = f"已取消等待。{state.gpu.upper()} 已分配（{state.runtime_id}），可继续部署或手动释放。"
        super().__init__(message)


class APIError(ControlError):
    def __init__(self, http_status, payload):
        self.http_status = http_status
        payload = payload if isinstance(payload, dict) else {}
        details = payload.get("details")
        reasons = [item.get("reason", "") for item in details if isinstance(item, dict)] if isinstance(
            details, list) else []
        signal = " ".join(map(str, [payload.get("status", ""), payload.get("message", ""), *reasons]))
        code = payload.get("code")
        if type(code) is not int:
            code = None
        prefix = f"Colab HTTP {http_status}" if http_status else f"Colab operation error {code}"
        self.auth = http_status in (401, 403) or code in (7, 16) or bool(
            re.search(r"invalid.grant|unauthenticated|permission.denied|access.token.scope", signal, re.I)
        )
        self.account = http_status in (402, 429) or bool(ACCOUNT_ERROR.search(signal))
        self.capacity = not (self.auth or self.account) and bool(CAPACITY_ERROR.search(signal))
        self.reason = (
            "HTTP_429" if http_status == 429 else "AUTH" if self.auth else "ACCOUNT_LIMIT" if self.account
            else "NO_RUNTIMES" if re.search(r"\bno.runtimes\b", signal, re.I) else "CAPACITY" if self.capacity
            else "COLAB_ERROR"
        )
        if self.auth:
            description = f"{prefix}. {AUTH_HINT}"
        elif self.account:
            match = ACCOUNT_ERROR.search(signal)
            category = match.group().lower().replace("_", " ") if match else "request limit"
            description = f"{prefix}. Account or service limit ({category})."
        elif self.capacity:
            description = f"{prefix}. No capacity for the requested Colab GPU."
        else:
            description = f"{prefix}. The request failed."
        super().__init__(description)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def transient_adc_stderr(stderr):
    if not isinstance(stderr, str) or re.search(
        r"invalid_grant|invalid_client|reauth|unauthenticated|permission.denied|"
        r"access[._ ]token[._ ]scope|\b(?:401|403|407)\b", stderr, re.I
    ):
        return False
    return bool(re.search(
        r"timeout|timed out|SSLEOFError|UNEXPECTED_EOF|ConnectionResetError|ECONNRESET|"
        r"ECONNREFUSED|EAI_AGAIN|Max retries exceeded|Temporary failure|reset by peer|\b(?:502|503|504)\b",
        stderr, re.I,
    ))


def run_adc_token_command(**kwargs):
    """Retry gcloud token refresh only for recognized transient failures."""
    delays = (1, 2)
    for attempt in range(3):
        try:
            result = subprocess.run(
                [str(GCLOUD), "auth", "application-default", "print-access-token"],
                capture_output=True, text=True, encoding="utf-8",
                creationflags=subprocess.CREATE_NO_WINDOW, **kwargs,
            )
        except subprocess.TimeoutExpired:
            if attempt == len(delays):
                raise
        except subprocess.CalledProcessError as exc:
            if attempt == len(delays) or not transient_adc_stderr(exc.stderr):
                raise
        else:
            if attempt == len(delays) or not result.returncode or not transient_adc_stderr(result.stderr):
                return result
        bounded_sleep(None, delays[attempt])


class ColabAPI:
    def __init__(self):
        self.opener = build_opener(NoRedirect())
        self.token = None
        self.token_time = 0

    def access_token(self):
        require_project()
        if self.token and time.monotonic() - self.token_time < 2400:
            return self.token
        try:
            result = run_adc_token_command(
                errors="replace", timeout=35,
                env={**os.environ, "CLOUDSDK_CORE_DISABLE_FILE_LOGGING": "true"},
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ControlError(f"Could not obtain Google ADC credentials. {AUTH_HINT}") from None
        token = result.stdout.strip()
        if result.returncode or not token or any(char.isspace() for char in token):
            reason = " (invalid_grant)" if "invalid_grant" in result.stderr.lower() else ""
            raise ControlError(f"Google ADC credential retrieval failed{reason}. {AUTH_HINT}")
        self.token, self.token_time = token, time.monotonic()
        return token

    def request(self, method, path, *, query=None, payload=None):
        url = API_ORIGIN + path
        if query:
            url += "?" + urlencode(query)
        request = Request(url, method=method, headers={
            "Authorization": "Bearer " + self.access_token(),
            "x-goog-user-project": PROJECT,
            "Content-Type": "application/json",
        }, data=json.dumps(payload).encode() if payload is not None else None)
        try:
            with self.opener.open(request, timeout=20) as response:
                result = json.loads(response.read() or b"{}")
        except HTTPError as exc:
            with exc:
                try:
                    body = json.loads(exc.read())
                    error = body.get("error", {}) if isinstance(body, dict) else {}
                except (ValueError, OSError, HTTPException):
                    error = {}
            failure = APIError(exc.code, error if isinstance(error, dict) else {})
            if not (failure.auth or failure.account or failure.capacity) and (
                exc.code == 408 or exc.code >= 500
            ):
                raise TransientError(f"Colab HTTP {exc.code} has an uncertain outcome.") from None
            raise failure from None
        except (OSError, HTTPException, ValueError):
            raise TransientError("Colab returned an unreadable or interrupted response.") from None
        if not isinstance(result, dict):
            raise TransientError("Colab returned an unexpected response.")
        return result

    def specs(self):
        return self.request("GET", "/v1beta/runtimespecs").get("runtimeSpecs", [])

    def runtimes(self):
        runtimes, seen = [], set()
        query = None
        while True:
            result = self.request("GET", "/v1beta/runtimes", query=query)
            page = result.get("runtimes", [])
            if not isinstance(page, list) or any(
                not isinstance(item, dict) or not isinstance(item.get("name"), str)
                or not item["name"].startswith("runtimes/") or not RUNTIME_ID.fullmatch(item["name"][9:])
                for item in page
            ):
                raise ControlError("Colab returned an invalid runtime list.")
            runtimes.extend(page)
            next_page = result.get("nextPageToken")
            if not next_page:
                return runtimes
            if not isinstance(next_page, str) or next_page in seen:
                raise ControlError("Colab repeated a runtime list page.")
            seen.add(next_page)
            query = {"pageToken": next_page}

    def create(self, state):
        spec = state.runtime_spec or {}
        if (state.gpu == "a100" or spec.get("accelerator") == "A100") and spec.get("shape") != STANDARD:
            raise ControlError("A100 allocation requires the standard Colab specification.")
        return self.request("POST", "/v1beta/runtimes", query={
            "runtimeId": state.runtime_id, "requestId": state.request_id,
        }, payload={"runtimeSpec": state.runtime_spec})

    def operation(self, name):
        if not isinstance(name, str) or not OPERATION_NAME.fullmatch(name):
            raise ControlError("Colab returned an invalid operation name.")
        return self.request("GET", "/v1/" + name)

    def get(self, runtime_id):
        return self.request("GET", "/v1beta/" + runtime_name(runtime_id))

    def delete(self, runtime_id):
        return self.request("DELETE", "/v1beta/" + runtime_name(runtime_id), query={"allowMissing": "true"})


def runtime_name(runtime_id):
    if not isinstance(runtime_id, str) or not RUNTIME_ID.fullmatch(runtime_id):
        raise ControlError("Invalid Colab runtime ID.")
    return "runtimes/" + runtime_id


@dataclass(frozen=True)
class Session:
    runtime_id: str
    gpu: str
    runtime_spec: dict | None = None
    request_id: str | None = None
    operation: str | None = None
    ssh_pid: int | None = None
    local_port: int | None = None
    ssh_creation_time: int | None = None
    awaiting_visibility: bool = False
    preset: str = "official"

    @classmethod
    def new(cls, gpu, selected):
        return cls(f"h3-{gpu}-{uuid4().hex[:14]}", gpu, selected, str(uuid4()))

    @property
    def name(self):
        return runtime_name(self.runtime_id)

    def owned(self, *, awaiting_visibility=False):
        return replace(self, request_id=None, operation=None, awaiting_visibility=awaiting_visibility)


class StateStore:
    def __init__(self, path=STATE_PATH):
        self.path = path

    @property
    def cancel_path(self):
        return self.path.with_name("h3-cancel.flag")

    @property
    def progress_path(self):
        return self.path.with_name("h3-progress.json")

    def read(self):
        try:
            record = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise ControlError("Cannot read the local runtime ownership record.") from None
        try:
            state = Session(**record)
            runtime_name(state.runtime_id)
            if state.gpu not in GPUS or state.preset not in PRESETS:
                raise ValueError
            if state.runtime_spec is not None:
                spec = state.runtime_spec
                if set(spec) != {"variant", "accelerator", "shape"} or (
                    spec["variant"] != "VARIANT_GPU" or spec["accelerator"] != state.gpu.upper()
                    or spec["shape"] not in (STANDARD, HIGHMEM)
                ):
                    raise ValueError
            if state.request_id is not None:
                if UUID(state.request_id).version != 4 or not state.runtime_spec:
                    raise ValueError
            if state.operation is not None and (
                not state.request_id or not OPERATION_NAME.fullmatch(state.operation)
            ):
                raise ValueError
            if type(state.awaiting_visibility) is not bool or (state.awaiting_visibility and state.request_id):
                raise ValueError
            for value in (state.ssh_pid, state.ssh_creation_time):
                if value is not None and (type(value) is not int or value <= 0):
                    raise ValueError
            if state.local_port is not None and (
                type(state.local_port) is not int or not 1 <= state.local_port <= 65535
            ):
                raise ValueError
        except (AttributeError, TypeError, ValueError, ControlError):
            raise ControlError("Invalid local runtime ownership record. It has been retained for inspection.") from None
        return state

    def write(self, state):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                         prefix=".h3-active-", delete=False) as stream:
            temp = Path(stream.name)
            try:
                json.dump(asdict(state), stream, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                os.replace(temp, self.path)
            finally:
                stream.close()
                temp.unlink(missing_ok=True)

    def clear(self):
        self.path.unlink(missing_ok=True)

    @contextmanager
    def lock(self):
        import msvcrt

        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.with_suffix(".lock").open("a+b") as lockfile:
            lockfile.seek(0)
            try:
                msvcrt.locking(lockfile.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise ControlError("Another H3 command is already changing this runtime.") from None
            try:
                yield
            finally:
                lockfile.seek(0)
                msvcrt.locking(lockfile.fileno(), msvcrt.LK_UNLCK, 1)


class Progress:
    """Publish fixed messages and validated fields, never free-form remote output."""

    def __init__(self, args, path, output):
        self.path = path
        self.output = output
        self.started = time.monotonic()
        self.allocation_started = None
        self.logs = deque(maxlen=12)
        self.write_failed = False
        start = args.command == "start"
        unlimited = start and args.until_stopped
        budget = args.wait_minutes * 60 if start and not unlimited else None
        gpu_mode = getattr(args, "gpu", None)
        preset = getattr(args, "preset", None)
        self.data = {
            "status": "running", "action": args.command, "preset": preset,
            "gpu": None if gpu_mode == AUTO_GPU else gpu_mode, "gpu_mode": gpu_mode,
            "stage_index": 1, "stage_total": len(STAGES), "stage_label": STAGES[0], "progress_pct": 0,
            "attempt": 0, "unlimited": unlimited, "elapsed_sec": 0, "wait_budget_sec": budget,
            "wait_remaining_sec": budget, "retry_interval_sec": args.retry_interval if start else None,
            "next_retry_in_sec": 0, "last_reason": None, "weights_done": 0,
            "weights_total": 5,
            "current_weight": None, "partial_gb": None, "runtime_id": None, "comfyui_version": None,
            "comfyui_url": None, "pid": os.getpid(), "run_id": uuid4().hex,
        }

    def update(self, message=None, **fields):
        now = datetime.now().astimezone()
        if message:
            line = f"[{now:%H:%M:%S}] {message}"
            self.logs.append(line)
            if self.output is not None:
                self.output(line)
        clock = time.monotonic()
        self.data.update(fields, elapsed_sec=int(clock - self.started),
                         recent_logs=list(self.logs), updated_at=now.isoformat(timespec="seconds"))
        if self.data["wait_budget_sec"] is not None and self.allocation_started is not None:
            self.data["wait_remaining_sec"] = max(0, self.data["wait_budget_sec"] -
                                                  int(clock - self.allocation_started))
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                             prefix=".h3-progress-", delete=False) as stream:
                temp = Path(stream.name)
                try:
                    json.dump(self.data, stream, ensure_ascii=False, allow_nan=False)
                    stream.close()
                    for attempt in range(4):
                        try:
                            os.replace(temp, self.path)
                            break
                        except PermissionError:
                            if attempt == 3:
                                raise
                            time.sleep(0.02)
                finally:
                    stream.close()
                    temp.unlink(missing_ok=True)
        except OSError:
            if self.output is not None and not self.write_failed:
                self.output(f"[{now:%H:%M:%S}] 暂时无法写入本地进度。")
            self.write_failed = True
        else:
            self.write_failed = False

    def stage(self, index, **fields):
        if index == 2:
            self.allocation_started = time.monotonic()
        self.update(f"阶段 {index}/{len(STAGES)} · {STAGES[index - 1]}。", stage_index=index,
                    stage_label=STAGES[index - 1], progress_pct=STAGE_PERCENT[index - 1], **fields)


def public_spec(profile):
    if not isinstance(profile, dict):
        return None
    fields = {}
    for key in ("variant", "accelerator", "shape"):
        value = profile.get(key)
        if isinstance(value, str) and SPEC_ENUM.fullmatch(value):
            fields[key] = value
    return fields


def eligible_specs(specs):
    return [public_spec(entry.get("key")) for entry in specs
            if isinstance(entry, dict) and entry.get("eligible") is True and isinstance(entry.get("key"), dict)]


def select_spec(specs, gpu):
    keys = eligible_specs(specs)
    shapes = (STANDARD,) if gpu == "a100" else (HIGHMEM, STANDARD)
    for shape in shapes:
        wanted = {"variant": "VARIANT_GPU", "accelerator": gpu.upper(), "shape": shape}
        if wanted in keys:
            return wanted
    if gpu == "a100":
        raise ControlError("A100 has no eligible Colab standard specification.")
    raise ControlError(f"{gpu.upper()} has no eligible Colab standard or high-memory specification.")


def auto_specs(specs):
    candidates = {}
    for gpu in AUTO_ORDER:
        try:
            candidates[gpu] = select_spec(specs, gpu)
        except ControlError:
            continue
    if not candidates:
        raise ControlError("Neither L4 nor standard A100 has an eligible Colab specification.")
    return candidates


def port_reachable(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def check(api, store):
    specs = eligible_specs(retry_transient(api.specs))
    live = retry_transient(api.runtimes)
    state = store.read()
    names = {item["name"] for item in live}
    return {
        "quota_project": PROJECT,
        "gpu_eligibility": {
            gpu.upper(): {
                label: {"variant": "VARIANT_GPU", "accelerator": gpu.upper(), "shape": shape}
                in specs
                for label, shape in (("standard", STANDARD), ("highmem", HIGHMEM))
            }
            for gpu in GPUS
        },
        "eligible_specs": specs,
        "live_runtime_count": len(live),
        "live_runtimes": [
            {"name": item["name"], "runtime_spec": public_spec(item.get("runtimeSpec"))} for item in live
        ],
        "owned_session": {
            "runtime_id": state.runtime_id, "gpu": state.gpu,
            "live": state.name in names, "allocation_pending": state.request_id is not None,
            "ssh_pid": state.ssh_pid, "local_port": state.local_port,
        } if state else None,
        "local_port": {"port": DEFAULT_PORT, "reachable": port_reachable(DEFAULT_PORT)},
    }


def find_owned(state, live):
    return next((entry for entry in live if entry.get("name") == state.name), None)


def verify_gpu(state, entry):
    spec = entry.get("runtimeSpec")
    gpu = spec.get("accelerator") if isinstance(spec, dict) else None
    if not isinstance(gpu, str) or gpu.lower() != state.gpu:
        raise ControlError(f"Colab GPU does not match the {state.gpu.upper()} ownership record.")


def bounded_sleep(deadline, seconds):
    if deadline is not None and deadline - time.monotonic() <= seconds:
        return False
    time.sleep(seconds)
    return True


def retry_transient(fn, *, attempts=3, delays=(1, 2), deadline=None, stopped=None):
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except TransientError:
            if (attempt >= attempts or (stopped is not None and stopped())
                    or not bounded_sleep(deadline, delays[min(attempt - 1, len(delays) - 1)])):
                raise


def is_highmem_a100(state, remote=None):
    reported_spec = remote.get("runtimeSpec") if remote else None
    return state.gpu == "a100" and (
        (state.runtime_spec or {}).get("shape") == HIGHMEM
        or (isinstance(reported_spec, dict) and reported_spec.get("shape") == HIGHMEM)
    )


def pending_error(state):
    if is_highmem_a100(state) and not state.operation:
        return ControlError(
            f"High-memory A100 allocation for {state.runtime_id} is still unconfirmed. "
            "The request was kept without resubmitting it. Check the runtime status."
        )
    return ControlError(
        f"Allocation for {state.runtime_id} is still pending or unconfirmed. "
        f"The original request is saved. Run start --gpu {state.gpu} to resolve it."
    )


def clear_session(store, state):
    stop_ssh(state)
    cleanup_ssh(store, state.runtime_id)
    store.clear()


def claim_runtime(store, state, remote, *, awaiting_visibility=False):
    verify_gpu(state, remote)
    owned = state.owned(awaiting_visibility=awaiting_visibility)
    if owned != state:
        store.write(owned)
    return owned


def startable_runtime(state, remote, progress):
    if is_highmem_a100(state, remote):
        if progress:
            message = "已保留高内存 A100。"
            message += "会话可见后可显式重连或释放。" if state.awaiting_visibility else "可显式重连或释放。"
            progress.update(message, runtime_id=state.runtime_id)
        visibility = " once it is listed" if state.awaiting_visibility else ""
        raise ControlError(
            f"Owned high-memory A100 runtime {state.runtime_id} was kept. "
            f"Use reconnect or stop explicitly{visibility}."
        )
    return state


def terminal_failure(operation):
    return operation.get("done") is True and "error" in operation


def reconcile_cancellation(api, store, state, operation=None):
    """After cancelling, settle only outcomes Colab can confirm without a new request."""
    operation = operation or {}
    if operation.get("done") is not True and "capacity_error" not in operation and state.operation:
        try:
            operation = api.operation(state.operation)
        except ControlError:
            operation = {}
    try:
        remote = find_owned(state, api.runtimes())
    except ControlError:
        remote = None
        live_confirmed = False
    else:
        live_confirmed = True
    listed = bool(remote)
    if not remote and operation.get("done") is True and "error" not in operation:
        response = operation.get("response")
        if isinstance(response, dict) and response.get("name") == state.name:
            remote = response
    if remote:
        try:
            state = claim_runtime(store, state, remote, awaiting_visibility=not listed)
        except ControlError:
            # Keep the original transaction if the provider reports a mismatched GPU.
            pass
    elif live_confirmed and (terminal_failure(operation) or "capacity_error" in operation):
        clear_session(store, state)
        state = None
    raise AllocationCancelled(state)


def settle_allocation(api, store, state, deadline, *, fresh, stopped, initial=None):
    """Return a definitive operation and its saved state, or retain the pending transaction."""
    while True:
        if stopped():
            if fresh:
                clear_session(store, state)
                raise AllocationCancelled()
            reconcile_cancellation(api, store, state, initial)
        creating = state.operation is None
        operation = None
        try:
            if initial is not None:
                operation, initial = initial, None
            elif state.operation:
                operation = api.operation(state.operation)
            else:
                if is_highmem_a100(state):
                    raise pending_error(state)
                operation = api.create(state)

            name = operation.get("name")
            valid_name = isinstance(name, str) and OPERATION_NAME.fullmatch(name)
            if valid_name and name != state.operation:
                state = replace(state, operation=name)
                store.write(state)
            if operation.get("done") is not True and not (valid_name or state.operation):
                raise TransientError("Colab did not return a pollable operation.")
        except KeyboardInterrupt:
            reconcile_cancellation(api, store, state, operation)
        except TransientError:
            pass
        except APIError as exc:
            if exc.capacity:
                if creating:
                    operation = {"capacity_error": exc}
                # A capacity error reading an operation is not that operation's result.
            else:
                if fresh and creating and (
                    exc.auth or exc.account or exc.http_status in {400, 404}
                ):
                    store.clear()
                raise
        if stopped():
            reconcile_cancellation(api, store, state, operation)
        if operation and (operation.get("done") is True or "capacity_error" in operation):
            return state, operation
        fresh = False
        try:
            for _ in range(2):
                if not bounded_sleep(deadline, 1):
                    raise pending_error(state)
                if stopped():
                    break
        except KeyboardInterrupt:
            reconcile_cancellation(api, store, state)


def ensure_runtime(api, store, gpu, wait_seconds, retry_interval, *, cancel_event=None,
                   cancel_callback=None, progress=None):
    def stopped():
        return (store.cancel_path.exists() or (cancel_event is not None and cancel_event.is_set())
                or (cancel_callback is not None and cancel_callback()))

    specs, live = retry_transient(api.specs), retry_transient(api.runtimes)
    current = store.read()
    initial = None
    auto = gpu == AUTO_GPU
    if progress:
        progress.stage(2)
    if current:
        remote = find_owned(current, live)
        if not remote and current.request_id and current.operation:
            if stopped():
                reconcile_cancellation(api, store, current)
            try:
                initial = api.operation(current.operation)
            except KeyboardInterrupt:
                reconcile_cancellation(api, store, current)
            except (TransientError, APIError) as exc:
                if isinstance(exc, APIError) and (exc.auth or exc.account):
                    raise
                raise pending_error(current) from None
            if terminal_failure(initial) and not auto:
                remote = find_owned(current, retry_transient(api.runtimes))
                if not remote:
                    clear_session(store, current)
                    if progress:
                        progress.update(f"已清理确认失败的申请 {current.runtime_id}。")
                    current = initial = None
        if stopped():
            if current and remote:
                raise AllocationCancelled(claim_runtime(store, current, remote))
            if current and current.request_id:
                reconcile_cancellation(api, store, current, initial)
            raise AllocationCancelled()
    if current:
        if not remote and current.awaiting_visibility:
            raise ControlError(f"Colab allocated {current.runtime_id}, but it is not yet listed. "
                               "Wait for it to appear or release the recorded runtime explicitly.")
        if remote or current.request_id:
            if not auto and current.gpu != gpu:
                status = "live" if remote else "pending"
                raise ControlError(
                    f"Owned {current.gpu.upper()} runtime {current.runtime_id} is {status}. "
                    f"Resolve or stop it before starting {gpu.upper()}."
                )
            if remote:
                if auto and progress:
                    progress.update(gpu=current.gpu, runtime_id=current.runtime_id)
                return startable_runtime(claim_runtime(store, current, remote), remote, progress)
        else:
            clear_session(store, current)
            current = None

    deadline = None if wait_seconds is None else time.monotonic() + wait_seconds
    attempt = 0
    candidates = None
    next_auto_gpu = None
    while True:
        if stopped():
            if current:
                reconcile_cancellation(api, store, current, initial)
            raise AllocationCancelled()
        attempt += 1
        if current:
            state = current
        elif auto:
            if candidates is None:
                candidates = auto_specs(specs)
            target_gpu = next_auto_gpu or next(iter(candidates))
            state = Session.new(target_gpu, candidates[target_gpu])
        else:
            state = Session.new(gpu, select_spec(specs, gpu))
        target_gpu = state.gpu
        if not current:
            store.write(state)
        if progress:
            action = "核对原申请" if current else "申请"
            progress.update(f"第 {attempt} 次{action} {target_gpu.upper()}。", attempt=attempt,
                            gpu=target_gpu, gpu_mode=gpu, runtime_id=state.runtime_id, next_retry_in_sec=0)
        state, operation = settle_allocation(api, store, state, deadline, fresh=current is None,
                                             stopped=stopped, initial=initial)
        initial = None
        if "error" in operation or "capacity_error" in operation:
            error = operation.get("capacity_error") or APIError(None, operation["error"])
            try:
                remote = find_owned(state, retry_transient(api.runtimes, deadline=deadline, stopped=stopped))
            except KeyboardInterrupt:
                reconcile_cancellation(api, store, state, operation)
            except TransientError:
                if stopped():
                    reconcile_cancellation(api, store, state, operation)
                raise
            if remote:
                owned = claim_runtime(store, state, remote)
                if stopped():
                    raise AllocationCancelled(owned)
                startable_runtime(owned, remote, progress)
                if not error.capacity:
                    raise error
                return owned
            clear_session(store, state)
            if stopped():
                raise AllocationCancelled()
            if not error.capacity:
                raise error
            current = None
            timeout = f"{target_gpu.upper()} capacity remained unavailable within the wait window."
            next_auto_gpu = None
            if auto:
                if candidates is None:
                    candidates = auto_specs(specs)
                if target_gpu == "l4" and "a100" in candidates:
                    if wait_seconds != 0 and deadline is not None and time.monotonic() >= deadline:
                        raise ControlError(timeout)
                    if progress:
                        progress.update(f"L4 暂无可用容量（{error.reason}），切换尝试标准 A100。",
                                        last_reason=error.reason, runtime_id=None)
                    next_auto_gpu = "a100"
                    continue
            if progress:
                progress.update(f"{target_gpu.upper()} 暂无可用容量（{error.reason}）。", last_reason=error.reason,
                                runtime_id=None)
            try:
                for seconds in range(retry_interval, 0, -1):
                    if stopped():
                        raise AllocationCancelled()
                    if deadline is not None and deadline - time.monotonic() <= seconds:
                        raise ControlError(timeout)
                    if progress:
                        progress.update(next_retry_in_sec=seconds)
                    time.sleep(1)
            except KeyboardInterrupt:
                raise AllocationCancelled() from None
            if deadline is not None and time.monotonic() >= deadline:
                raise ControlError(timeout)
            continue

        remote = operation.get("response", {})
        if not isinstance(remote, dict) or remote.get("name") != state.name:
            raise pending_error(state)
        owned = claim_runtime(store, state, remote, awaiting_visibility=True)
        if stopped():
            raise AllocationCancelled(owned)
        return startable_runtime(owned, remote, progress)


def live_until(api, deadline):
    while True:
        try:
            return api.runtimes()
        except TransientError:
            if not bounded_sleep(deadline, 2):
                raise ControlError("Could not confirm the live Colab runtime list.") from None


def stop_runtime(api, store, runtime_id):
    state = store.read()
    if not state:
        if runtime_id is not None:
            raise ControlError("No owned runtime matches that ID.")
        return len(retry_transient(api.runtimes))
    if runtime_id is not None and state.runtime_id != runtime_id:
        raise ControlError("The requested runtime ID does not match the owned runtime.")

    deadline = time.monotonic() + 90
    remote = find_owned(state, live_until(api, deadline))
    if state.request_id and not remote:
        if not state.operation:
            raise pending_error(state)
        while True:
            try:
                operation = api.operation(state.operation)
            except (TransientError, APIError) as exc:
                if isinstance(exc, APIError) and exc.http_status != 404:
                    raise
                operation = {}
            if operation.get("done") is True:
                if "error" in operation:
                    remote = find_owned(state, live_until(api, deadline))
                else:
                    remote = operation.get("response", {})
                    if remote.get("name") != state.name:
                        raise pending_error(state)
                break
            if not bounded_sleep(deadline, 2):
                raise pending_error(state)

    if remote:
        verify_gpu(state, remote)
    stop_ssh(state)
    if remote or not state.request_id:
        while True:
            try:
                api.delete(state.runtime_id)
                break
            except TransientError:
                live = live_until(api, deadline)
                if not find_owned(state, live):
                    break
                if not bounded_sleep(deadline, 2):
                    raise ControlError(f"Could not confirm release of {state.runtime_id}.")
    while True:
        live = live_until(api, deadline)
        if not find_owned(state, live):
            cleanup_ssh(store, state.runtime_id)
            store.clear()
            return len(live)
        if not bounded_sleep(deadline, 2):
            raise ControlError(f"Colab still lists {state.runtime_id}. Ownership has been retained.")


def ssh_paths(store, runtime_id):
    runtime_name(runtime_id)
    folder = store.path.parent / "ssh"
    return tuple(folder / f"{runtime_id}{suffix}" for suffix in ("", ".pub", ".known_hosts"))


def cleanup_ssh(store, runtime_id):
    for path in ssh_paths(store, runtime_id):
        path.unlink(missing_ok=True)


def spawn_detached(argv, *, env=None):
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    options = {"env": env, "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
               "stderr": subprocess.DEVNULL, "close_fds": True}
    try:
        return subprocess.Popen(argv, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options), True
    except OSError as exc:
        if getattr(exc, "winerror", None) != 5:
            raise
    return subprocess.Popen(argv, creationflags=flags, **options), False


def ssh_process(pid, *, expected_creation=None, terminate=False):
    """Use one Windows process handle for image/creation verification and termination."""
    import ctypes as ct
    from ctypes import wintypes as wt

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wt.DWORD, wt.BOOL, wt.DWORD)
    kernel.OpenProcess.restype = wt.HANDLE
    kernel.CloseHandle.argtypes = (wt.HANDLE,)
    kernel.QueryFullProcessImageNameW.argtypes = (wt.HANDLE, wt.DWORD, wt.LPWSTR, ct.POINTER(wt.DWORD))
    kernel.GetProcessTimes.argtypes = (wt.HANDLE, *(ct.POINTER(wt.FILETIME),) * 4)
    kernel.TerminateProcess.argtypes = (wt.HANDLE, wt.UINT)
    kernel.WaitForSingleObject.argtypes = (wt.HANDLE, wt.DWORD)
    kernel.WaitForSingleObject.restype = wt.DWORD
    # PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, plus PROCESS_TERMINATE when needed.
    access = 0x1000 | 0x100000 | (0x0001 if terminate else 0)
    handle = kernel.OpenProcess(access, False, pid)
    if not handle:
        if ct.get_last_error() == 87:  # ERROR_INVALID_PARAMETER: PID no longer exists.
            return None
        raise ControlError(f"Windows could not inspect recorded SSH PID {pid} (error {ct.get_last_error()}).")
    try:
        if kernel.WaitForSingleObject(handle, 0) == 0:
            return None
        image = ct.create_unicode_buffer(32768)
        length = wt.DWORD(len(image))
        if not kernel.QueryFullProcessImageNameW(handle, 0, image, ct.byref(length)):
            if kernel.WaitForSingleObject(handle, 0) == 0:
                return None
            raise ControlError(f"Windows could not verify the executable for recorded PID {pid}.")
        if Path(image.value) != SSH:
            return None
        timestamps = [wt.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ct.byref(stamp) for stamp in timestamps)):
            raise ControlError(f"Windows could not verify the creation time for SSH PID {pid}.")
        stamp = timestamps[0]
        created = (stamp.dwHighDateTime << 32) | stamp.dwLowDateTime
        if expected_creation is not None and created != expected_creation:
            return None
        if terminate and kernel.WaitForSingleObject(handle, 0) != 0:
            if not kernel.TerminateProcess(handle, 1) and kernel.WaitForSingleObject(handle, 0) != 0:
                raise ControlError(f"Windows could not stop the recorded SSH PID {pid}.")
            if kernel.WaitForSingleObject(handle, 5000) != 0:
                raise ControlError(f"The recorded SSH PID {pid} did not stop.")
        return created
    finally:
        kernel.CloseHandle(handle)


def stop_ssh(state):
    if state.ssh_pid and state.ssh_creation_time:
        ssh_process(state.ssh_pid, expected_creation=state.ssh_creation_time, terminate=True)


ED25519 = re.compile(r"ssh-ed25519 [A-Za-z0-9+/]{68}")


def ed25519_key(value):
    if not isinstance(value, str):
        raise ControlError("Expected an SSH ed25519 public key.")
    key = " ".join(value.split()[:2])
    if not ED25519.fullmatch(key):
        raise ControlError("Expected an SSH ed25519 public key.")
    wire = base64.b64decode(key.split()[1], validate=True)
    if wire[:19] != b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20":
        raise ControlError("Invalid SSH ed25519 public key.")
    return key


def run_keygen(arguments):
    try:
        result = subprocess.run(
            [str(SSH_KEYGEN), *arguments], stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding="ascii", errors="replace", timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise ControlError("Windows ssh-keygen could not prepare the per-runtime ed25519 identity.") from None
    return result.stdout


def ssh_key_files(store, runtime_id, host_key):
    host_key = ed25519_key(host_key)
    identity, public_path, known_hosts = ssh_paths(store, runtime_id)
    identity.parent.mkdir(parents=True, exist_ok=True)
    if not identity.is_file():
        if public_path.exists():
            raise ControlError("Per-runtime SSH public key exists without its private identity.")
        run_keygen(["-q", "-t", "ed25519", "-N", "", "-C", runtime_id, "-f", str(identity)])
    public_key = ed25519_key(run_keygen(["-y", "-f", str(identity)]))
    if not public_path.is_file():
        public_path.write_text(public_key + "\n", encoding="ascii")
    known_hosts.write_text(f"{runtime_id} {host_key}\n", encoding="ascii")
    return identity, known_hosts, public_key


def ssh_forward_port(browser_port):
    if os.environ.get("H3_RAW_COMFYUI") == "1" or find_spec("aiohttp") is None:
        return browser_port
    # The SSH forward and the browser-facing listener must have different addresses.
    with socket.socket() as public, socket.socket() as backend:
        public.bind(("127.0.0.1", browser_port))
        backend.bind(("127.0.0.1", 0))
        return backend.getsockname()[1]


def open_tunnel(api, store, state, port, host_key):
    stop_ssh(state)
    if state.ssh_pid or state.local_port:
        state = replace(state, ssh_pid=None, local_port=None, ssh_creation_time=None)
        store.write(state)
    if port_reachable(port):
        raise ControlError(f"Loopback port {port} is already in use. Choose another --port.")
    forward_port = ssh_forward_port(port)

    identity, known_hosts, public_key = ssh_key_files(store, state.runtime_id, host_key)
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":
        # SSH's proxy must expose binary stdin and stdout even when Tk uses pythonw.
        python = python.with_name("python.exe")
    proxy_command = subprocess.list2cmdline([
        python.as_posix(), (SCRIPTS / "local_ssh_bridge.py").as_posix(),
    ])
    argv = [
        str(SSH), "-F", "nul", "-n", "-N", "-T", "-i", str(identity),
        "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
        "-o", "HostKeyAlgorithms=ssh-ed25519", "-o", "StrictHostKeyChecking=yes",
        "-o", f"UserKnownHostsFile=\"{known_hosts.as_posix()}\"",
        "-o", "GlobalKnownHostsFile=nul", "-o", f"HostKeyAlias={state.runtime_id}",
        "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=3", "-o", "ConnectTimeout=15", "-o", "NumberOfPasswordPrompts=0",
        "-o", f"ProxyCommand={proxy_command}",
        "-L", f"127.0.0.1:{forward_port}:127.0.0.1:8188", "root@colab-runtime",
    ]

    for attempt in range(2):
        if attempt and (port_reachable(port) or (forward_port != port and port_reachable(forward_port))):
            raise ControlError(f"Loopback port {port} is already in use. Choose another --port.")
        try:
            return start_ssh_forward(api, store, state, port, forward_port, public_key, argv)
        except TunnelStartupError:
            if attempt:
                raise
            bounded_sleep(None, 2)


class TunnelStartupError(ControlError):
    """The detached SSH process failed to make the loopback forward ready."""


def start_ssh_forward(api, store, state, port, forward_port, public_key, argv):
    remote = retry_transient(lambda: api.get(state.runtime_id))
    if remote.get("name") != state.name:
        raise ControlError("Colab did not return connection information for the owned runtime.")
    verify_gpu(state, remote)
    connection = remote.get("connectionInfo", {})
    if not isinstance(connection, dict) or not all(
        isinstance(connection.get(field), str) and connection[field] for field in ("url", "token")
    ):
        raise ControlError("Colab did not supply fresh connection information for the owned runtime.")
    env = {
        **os.environ,
        "H3_COLAB_PROXY_URL": connection["url"],
        "H3_COLAB_PROXY_TOKEN": connection["token"],
        "H3_COLAB_SSH_PUBLIC_KEY": public_key,
    }
    for key in ("H3_LOCAL_ENTRY_PORT", "H3_SSH_FORWARD_PORT"):
        env.pop(key, None)
    if forward_port != port:
        env.update(H3_LOCAL_ENTRY_PORT=str(port), H3_SSH_FORWARD_PORT=str(forward_port))
    process, breakaway = spawn_detached(argv, env=env)
    try:
        creation_time = ssh_process(process.pid)
        if creation_time is None:
            if process.poll() is None:
                raise ControlError("Could not verify the detached Windows OpenSSH process.")
            raise TunnelStartupError("The detached Windows OpenSSH process exited before the tunnel started.")
        tunnel = replace(state, ssh_pid=process.pid, ssh_creation_time=creation_time, local_port=port,
                         awaiting_visibility=False)
        store.write(tunnel)
        deadline = time.monotonic() + 30
        while True:
            if process.poll() is not None:
                raise TunnelStartupError("OpenSSH exited before the tunnel was ready. Try reconnect.")
            if port_reachable(forward_port) and (forward_port == port or port_reachable(port)):
                break
            if not bounded_sleep(deadline, 1):
                raise TunnelStartupError(f"The SSH forward on loopback port {port} did not become ready.")
        return tunnel, breakaway
    except BaseException:
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
        finally:
            store.write(state)
        raise


def local_http(port, path, *, timeout=5):
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        with opener.open(f"http://127.0.0.1:{port}{path}", timeout=timeout) as response:
            return response.status, json.load(response) if path != "/" else None
    except HTTPError as exc:
        with exc:
            return exc.code, None
    except (OSError, ValueError, HTTPException) as exc:
        if isinstance(exc, TimeoutError) or (isinstance(exc, URLError) and isinstance(exc.reason, TimeoutError)):
            raise HttpReadTimeout(f"ComfyUI response timed out for {path}.") from None
        raise ReadinessError(f"ComfyUI did not return a readable response for {path}.") from None


def verify_comfyui_identity(gpu, get):
    status, _ = get("/")
    if status != 200:
        raise ReadinessError(f"ComfyUI / must return HTTP 200 (got {status}).")
    status, stats = get("/system_stats")
    if status != 200 or not isinstance(stats, dict):
        raise ReadinessError("ComfyUI /system_stats did not return HTTP 200 and JSON.")
    system = stats.get("system")
    version = system.get("comfyui_version") if isinstance(system, dict) else None
    if not isinstance(version, str) or not version:
        raise ReadinessError("ComfyUI did not report its version.")
    devices = stats.get("devices")
    if not isinstance(devices, list) or not any(
        isinstance(device, dict) and gpu.upper() in str(device.get("name", "")).upper()
        for device in devices
    ):
        raise ReadinessError(f"ComfyUI did not report the requested {gpu.upper()} GPU.")
    return version


def verify_comfyui_socket(port, *, timeout=5):
    import websocket

    timeout_types = (TimeoutError,)
    ws_timeout = getattr(websocket, "WebSocketTimeoutException", None)
    if isinstance(ws_timeout, type) and issubclass(ws_timeout, BaseException):
        timeout_types += (ws_timeout,)

    try:
        connection = websocket.create_connection(
            f"ws://127.0.0.1:{port}/ws", timeout=timeout, http_no_proxy=["127.0.0.1"], redirect_limit=0,
        )
    except timeout_types:
        raise SocketReadTimeout("ComfyUI WebSocket timed out.") from None
    except (OSError, websocket.WebSocketException):
        raise ReadinessError("ComfyUI WebSocket 101 handshake failed.") from None
    try:
        if connection.getstatus() != 101:
            raise ReadinessError("ComfyUI WebSocket 101 handshake failed.")
        try:
            event = json.loads(connection.recv())
        except timeout_types:
            raise SocketReadTimeout("ComfyUI WebSocket timed out.") from None
        except (OSError, TypeError, ValueError, websocket.WebSocketException):
            raise ReadinessError("ComfyUI WebSocket did not send an initial JSON message.") from None
        if not isinstance(event, dict):
            raise ReadinessError("ComfyUI WebSocket did not send an initial JSON object.")
    finally:
        connection.close()


@contextmanager
def stage_timer(timings, name):
    start = time.monotonic()
    try:
        yield
    finally:
        if timings is not None:
            timings[name] = round((time.monotonic() - start) * 1000)


@contextmanager
def parallel_checks(items, check):
    # Read futures in declaration order. Never let background reads outlive the tunnel.
    pool = ThreadPoolExecutor(max_workers=4)
    try:
        yield {key: pool.submit(check, key) for key in dict.fromkeys(items)}
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def verify_comfyui(port, gpu, preset="official", *, timings=None):
    from scripts.remote_stage_weights import preset_weights

    retry_deadline = None
    deadline_lock = Lock()

    def retry_timeout():
        nonlocal retry_deadline
        with deadline_lock:
            if retry_deadline is None:
                retry_deadline = time.monotonic() + 30
        if not bounded_sleep(retry_deadline, 1):
            return 0
        return min(15, retry_deadline - time.monotonic())

    def get(path):
        try:
            return local_http(port, path)
        except HttpReadTimeout:
            timeout = retry_timeout()
            if timeout <= 0:
                raise
            return local_http(port, path, timeout=timeout)

    with stage_timer(timings, "identity"):
        version = verify_comfyui_identity(gpu, get)
    nodes = ("MiniMaxH3ImageToVideo",)

    def check_node(node):
        status, data = get(f"/object_info/{quote(node, safe='')}")
        if status != 200 or not isinstance(data, dict) or not isinstance(data.get(node), dict):
            raise ReadinessError(f"ComfyUI did not register {node}.")

    with stage_timer(timings, "nodes"), parallel_checks(nodes, check_node) as checks:
        for check in checks.values():
            check.result()
    with stage_timer(timings, "websocket"):
        try:
            verify_comfyui_socket(port)
        except SocketReadTimeout:
            timeout = retry_timeout()
            if timeout <= 0:
                raise
            verify_comfyui_socket(port, timeout=timeout)

    def model_names(category):
        path = f"/models/{category}"
        try:
            status, names = get(path)
        except HttpReadTimeout:
            raise ModelReadinessError(
                f"ComfyUI model list timed out for {path}. Try reconnect again.",
                reason="MODEL_LIST_TIMEOUT",
            ) from None
        if status != 200 or not isinstance(names, list) or not all(isinstance(row, str) for row in names):
            raise ReadinessError(f"ComfyUI {path} did not return HTTP 200 and a model list (got {status}).")
        return names

    weights = [relative.split("/", 1) for relative, *_ in preset_weights(preset)]
    categories = (category for category, _ in weights)
    with stage_timer(timings, "models"), parallel_checks(categories, model_names) as lists:
        for category, name in weights:
            if name not in lists[category].result():
                raise ModelReadinessError(
                    f"ComfyUI did not recognize all {preset} weights. Missing {category}/{name}. "
                    "Run start with the same preset on the owned runtime to resume staging.",
                    reason="MODEL_MISSING",
                )
    return version


def pack_bytes(data):
    return base64.b64encode(gzip.compress(data, mtime=0)).decode("ascii")


def workflow_payload():
    from scripts.remote_setup import WORKFLOWS

    contents = {}
    for index, name in enumerate(WORKFLOWS):
        source = WORKFLOW_DIR / name
        if index == 3 and not source.exists():
            continue
        try:
            data = source.read_bytes()
            document = json.loads(data)
            nodes = document.get("nodes") if isinstance(document, dict) else None
            if not isinstance(nodes, list) or not nodes or not all(isinstance(n, dict) and n.get("type") for n in nodes):
                raise ValueError
        except (OSError, ValueError):
            raise ControlError(f"请检查 STARTOWN_WORKFLOWS 中的 ComfyUI 工作流 {source.name}，需要包含 nodes 的 JSON。") from None
        contents[name] = base64.b64encode(data).decode("ascii")
    return pack_bytes(json.dumps(contents, separators=(",", ":")).encode())


class ColabMCP:
    """Speak line-delimited MCP JSON-RPC to the installed stdio server."""
    def __init__(self):
        from queue import Queue

        self.responses = Queue()
        self.process = None
        self.sequence = 0

    def __enter__(self):
        from threading import Thread

        env = {**os.environ, "COLAB_PROJECT": PROJECT, "GCLOUD_CMD": str(GCLOUD),
               "STARTOWN_MCP_ENTRY": str(PLUGIN_ENTRY.resolve()),
               "COLAB_STATE_DIR": str(STATE_DIR / "mcp"), "CLOUDSDK_CORE_DISABLE_FILE_LOGGING": "true"}
        for name in ("H3_COLAB_PROXY_URL", "H3_COLAB_PROXY_TOKEN", "H3_COLAB_SSH_PUBLIC_KEY",
                     "H3_DRIVE_ACCESS_TOKEN"):
            env.pop(name, None)
        try:
            self.process = subprocess.Popen(
                [str(NODE), str(MCP_ENTRY)], env=env, cwd=ROOT,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except OSError:
            raise ControlError("Could not launch the installed Colab MCP server.") from None
        Thread(target=self.read_responses, daemon=True).start()
        try:
            answer = self.exchange("initialize", {
                "protocolVersion": "2024-11-05", "capabilities": {},
                "clientInfo": {"name": "h3-comfyui-ctl", "version": "1"},
            }, timeout=15)
            if "result" not in answer:
                raise ControlError("Colab MCP rejected initialization.")
            self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *_):
        process = self.process
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=8)
        if process:
            process.stdin.close()
            process.stdout.close()

    def read_responses(self):
        try:
            for line in self.process.stdout:
                message = json.loads(line)
                if isinstance(message, dict):
                    self.responses.put(message)
        except (OSError, ValueError):
            pass
        finally:
            self.responses.put(None)

    def send(self, message):
        try:
            self.process.stdin.write(json.dumps(message) + "\n")
            self.process.stdin.flush()
        except OSError:
            raise MCPConnectionError("Colab MCP disconnected.") from None

    def exchange(self, method, params, *, timeout):
        from queue import Empty

        self.sequence += 1
        self.send({"jsonrpc": "2.0", "id": self.sequence, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while True:
            try:
                message = self.responses.get(timeout=max(0, deadline - time.monotonic()))
            except Empty:
                raise MCPTimeout(f"Colab MCP {method} timed out after {timeout} seconds.") from None
            if message is None:
                raise MCPConnectionError("Colab MCP closed its output before returning a response.")
            if message.get("id") == self.sequence:
                return message

    def run(self, script, name, *, timeout, env=None):
        if not isinstance(name, str) or not name.startswith("runtimes/") or name != runtime_name(name[9:]):
            raise ControlError("Colab MCP requires the exact owned runtime name.")
        arguments = {"path": str(SCRIPTS / script), "runtime": name, "keep": True, "maxReattach": 6}
        if env:
            arguments["env"] = env
        reply = self.exchange("tools/call", {"name": "colab_run_script", "arguments": arguments}, timeout=timeout)
        result = reply.get("result", {})
        output = result.get("structuredContent")
        if not isinstance(output, dict):
            output = {}
        if reply.get("error") or result.get("isError") or output.get("ok") is not True or output.get("runtime") != name:
            if output.get("runtime") is not None and output["runtime"] != name:
                raise ControlError(f"Colab MCP returned output for an unexpected runtime while running {script}.")
            # MCP diagnostics can contain connection credentials. Report only recognized conditions.
            reason = " ".join(str(output.get(key, "")) for key in ("error", "detail", "stderr", "stdout"))
            if result.get("isError") and not output:
                reason += " " + str(result.get("content", ""))
            if reply.get("error"):
                reason += " " + str(reply["error"])
            if "invalid_grant" in reason.lower():
                raise ControlError(f"Colab MCP authentication failed (invalid_grant). {AUTH_HINT}", reason="AUTH")
            if "INT8 requires compute capability" in reason:
                raise ControlError("MiniMax H3 INT8 requires compute capability 8.0+ and NVIDIA driver 580+.")
            transport_or_session = (
                (result.get("isError") and not output)
                or bool(reply.get("error"))
                or output.get("stage") == "create_session"
                or (output.get("ok") is False and output.get("error") is None and not output.get("driveError"))
            )
            if transport_or_session:
                if re.search(
                    r"\b(?:UNAUTHENTICATED|PERMISSION_DENIED|no ADC token|access[._ ]token[._ ]scope)\b"
                    r"|\bHTTP\s*(?:401|403|407)\b", reason, re.I
                ):
                    raise ControlError(f"Colab MCP authentication failed. {AUTH_HINT}", reason="AUTH")
                if re.search(r"\b(?:timed out|timeout|ETIMEDOUT|DEADLINE_EXCEEDED)\b", reason, re.I):
                    raise MCPTimeout("Colab MCP reported a connection timeout.")
                if re.search(
                    r"\b(?:disconnect(?:ed|ion)?|ECONNRESET|ECONNREFUSED|EAI_AGAIN|ENOTFOUND|EPIPE|"
                    r"ENETUNREACH|EHOSTUNREACH|ERR_SOCKET_CLOSED|socket hang up|terminated|"
                    r"closed prematurely|incomplete response|response aborted|truncated response|"
                    r"SSLEOFError|UNEXPECTED_EOF|ConnectionResetError|UNAVAILABLE|INTERNAL|ABORTED|"
                    r"HTTP\s*(?:408|500|502|503|504))\b"
                    r"|Proxy CONNECT failed(?:\s+with\s+HTTP\s*(?:408|5\d\d))?"
                    r"(?!\s+with\s+HTTP\s*407)", reason, re.I,
                ):
                    raise MCPConnectionError("Colab MCP reported a dropped connection.")
                if output.get("stage") == "create_session":
                    raise MCPSessionError(f"Colab MCP could not open a Jupyter session on {name}.")
            raise ControlError(f"Colab MCP failed to run {script} on {name}. The runtime is still tracked.")
        if not isinstance(output.get("stdout"), str):
            raise ControlError(f"Colab MCP returned no readable output from {script}.")
        return output["stdout"]


def remote_report(stdout, marker):
    for line in reversed(stdout.splitlines()):
        if line.startswith(marker + " "):
            try:
                result = json.loads(line[len(marker) + 1:])
            except ValueError:
                break
            if isinstance(result, dict):
                return result
            break
    raise ControlError(f"Colab script did not return a valid {marker} report.")


@contextmanager
def colab_script_runner():
    with ExitStack() as connections:
        mcp = None

        def run(*args, **kwargs):
            nonlocal mcp
            try:
                if mcp is None:
                    mcp = connections.enter_context(ColabMCP())
                return mcp.run(*args, **kwargs)
            except MCPConnectionError:
                connections.close()
                mcp = None
                raise

        yield run


def run_mcp_with_retry(run, script, name, *, timeout, env=None, attempts=3, delays=(2, 4),
                       retry_long_timeout=True, progress=None, label=None):
    for attempt in range(1, attempts + 1):
        started = time.monotonic()
        try:
            return run(script, name, timeout=timeout, env=env)
        except MCPConnectionError as exc:
            if attempt >= attempts or (
                not retry_long_timeout and isinstance(exc, MCPTimeout)
                and time.monotonic() - started >= timeout * 0.5
            ):
                raise
            if progress and label:
                progress.update(f"{label}暂未连通（{exc.reason}），正在自动重试（{attempt}/{attempts}）。")
            bounded_sleep(None, delays[min(attempt - 1, len(delays) - 1)])


def stage_weights(run, state, progress=None, preset="official"):
    from scripts.remote_stage_weights import preset_weights

    filename = "remote_stage_weights.py"
    env = {"H3_PRESET": preset, "H3_STAGE_MODE": "start",
           "H3_WEIGHT_WORKER_PAYLOAD": pack_bytes((SCRIPTS / filename).read_bytes())}
    stdout = run_mcp_with_retry(run, filename, state.name, timeout=120, env=env,
                                progress=progress, label="权重启动")
    report = remote_report(stdout, "H3_WEIGHT_STATUS")
    deadline = time.monotonic() + 45 * 60
    expected = {name: size for name, size, *_ in preset_weights(preset)}
    previous = None
    consecutive_errors = 0
    while True:
        if report.get("preset", "official") != preset:
            raise ControlError("A different preset is staging weights. Run start again after it finishes.")
        status = report.get("state")
        reported = report.get("verified")
        verified = {name for name in reported if isinstance(name, str) and name in expected} if isinstance(
            reported, list) else set()
        complete = status == "complete" and verified == expected.keys()
        current = report.get("path")
        if not isinstance(current, str) or current not in expected:
            current = None
        partial = report.get("partial_gb")
        if not current or type(partial) not in (int, float) or not 0 <= partial <= expected[current] / 1e9 + 0.01:
            partial = None
        if not complete and status not in ("starting", "checking"):
            detail = f" for {current}" if current else ""
            integrity = " File size or SHA256 did not match the preset." if report.get(
                "error_reason") == "INTEGRITY_MISMATCH" else ""
            if progress:
                progress.update(weights_done=len(verified), weights_total=len(expected), current_weight=current,
                                partial_gb=partial)
            raise ControlError(
                f"{preset} staging failed{detail}.{integrity} See /content/minimax-h3-colab/h3-ctl-weights.log.",
                reason="WEIGHT_STAGING_FAILED",
            )
        weight_status = (current, len(verified), partial)
        if progress and previous != weight_status:
            if complete:
                message = "五个 FL2VA 权重均已校验。"
            elif current:
                downloaded = f"，当前已下载 {partial:.2f} GB" if partial is not None else ""
                message = f"校验权重 {len(verified)}/{len(expected)} · {Path(current).name}{downloaded}。"
            else:
                message = f"等待权重校验 · {len(verified)}/{len(expected)}。"
            fraction = partial * 1e9 / expected[current] if partial is not None else 0
            progress.update(message, weights_done=len(verified), weights_total=len(expected),
                            current_weight=current, partial_gb=partial,
                            progress_pct=min(92, 55 + int(37 * (len(verified) + fraction) / len(expected))))
        elif not progress and current and current != (previous or (None,))[0]:
            print(f"Verifying/staging {current}", flush=True)
        previous = weight_status
        if complete:
            return
        while bounded_sleep(deadline, 15):
            try:
                report = remote_report(run(filename, state.name, timeout=120,
                                           env={"H3_STAGE_MODE": "status", "H3_PRESET": preset}),
                                       "H3_WEIGHT_STATUS")
            except MCPConnectionError as exc:
                consecutive_errors += 1
                if consecutive_errors >= 3:
                    raise
                if progress:
                    progress.update(
                        f"权重状态轮询暂未连通（{exc.reason}），15 秒后自动重试（{consecutive_errors}/3）。"
                    )
            else:
                consecutive_errors = 0
                break
        else:
            raise ControlError(f"{preset} staging is still running. Run start again to reattach to the owned runtime.")


def required_workflows(preset="official"):
    from scripts.remote_setup import WORKFLOWS

    workflows = [name for index, name in enumerate(WORKFLOWS)
                 if index < 3 or (WORKFLOW_DIR / name).is_file()]
    return workflows


def prepare_remote(state, payload=None, progress=None, *, preset="official"):
    with colab_script_runner() as run:
        if payload is not None:
            if progress:
                progress.stage(3, gpu=state.gpu, runtime_id=state.runtime_id)
            env = {"H3_WORKFLOW_PAYLOAD": payload, "H3_PRESET": preset}
            stdout = run_mcp_with_retry(
                run, "remote_setup.py", state.name, timeout=570, env=env, delays=(3, 6),
                retry_long_timeout=False, progress=progress, label="环境安装",
            )
            setup = remote_report(stdout, "H3_SETUP_RESULT")
            for label, key in (("内存", "ram_gib"), ("可用磁盘", "disk_free_gib")):
                value = setup.get(key)
                if progress and type(value) in (int, float) and 0 <= value < 1_000_000:
                    progress.update(f"{label} {value:.1f} GiB。")
            if progress:
                progress.stage(4)
            stage_weights(run, state, progress, preset=preset)
        if progress:
            progress.stage(5, gpu=state.gpu, runtime_id=state.runtime_id)
        env = {"H3_CTL_REMOTE": "launch", "H3_PRESET": preset}
        timings = {} if progress else None
        if progress:
            progress.update(startup_ms=timings)
        with stage_timer(timings, "remote_start"):
            stdout = run_mcp_with_retry(run, "remote_launch_comfyui.py", state.name, timeout=140, env=env,
                                        progress=progress, label="启动 ComfyUI")
            return remote_report(stdout, "H3_LAUNCH_RESULT")


def connect_comfyui(api, store, state, port, no_browser, *, payload=None, progress=None,
                   preset="official"):
    from scripts.remote_stage_weights import preset_weights

    report = prepare_remote(state, payload, progress, preset=preset)
    if report.get("h3_node") is not True:
        raise ControlError("Remote ComfyUI did not register MiniMaxH3ImageToVideo.")
    workflows = report.get("workflows", [])
    expected = required_workflows(preset)
    if not isinstance(workflows, list) or not all(name in workflows for name in expected):
        raise ControlError("Remote ComfyUI is missing one or more required H3 workflows. Rerun start.")
    try:
        timings = progress.data.get("startup_ms") if isinstance(progress, Progress) else None
        with stage_timer(timings, "tunnel"):
            tunnel, breakaway = open_tunnel(api, store, state, port, report.get("host_key"))
    except ControlError as exc:
        if exc.reason != "OPERATION_ERROR":
            raise
        raise ControlError(str(exc), reason="SSH_HEALTH_FAILED") from None
    try:
        try:
            if timings is None:
                version = verify_comfyui(port, state.gpu, preset=preset)
            else:
                version = verify_comfyui(port, state.gpu, preset=preset, timings=timings)
        except ModelReadinessError:
            if not ssh_process(tunnel.ssh_pid, expected_creation=tunnel.ssh_creation_time):
                raise ControlError("The owned SSH forward is no longer available.", reason="SSH_HEALTH_FAILED") from None
            verify_comfyui_identity(state.gpu, lambda path: local_http(port, path))
            verify_comfyui_socket(port)
            raise
    except ModelReadinessError:
        # The verification error is actionable even though the transport is still usable.
        raise
    except ControlError:
        stop_ssh(tunnel)
        store.write(replace(tunnel, ssh_pid=None, local_port=None, ssh_creation_time=None))
        raise
    url = f"http://127.0.0.1:{port}/"
    safe_version = version if isinstance(version, str) and VERSION.fullmatch(version) else None
    if not breakaway:
        warning = "SSH 未脱离 Windows 作业。若启动进程组退出导致断线，可重连隧道。"
        if progress:
            progress.update(warning)
        else:
            print(warning, flush=True)
    if not no_browser:
        try:
            os.startfile(url)
        except OSError:
            raise ControlError(f"The tunnel is working at {url}. Windows could not open the browser.") from None
    if progress:
        count = len(preset_weights(preset))
        progress.update(f"{state.gpu.upper()} · ComfyUI {safe_version or '版本未知'} · {url}",
                        status="ready", progress_pct=100, preset=preset, weights_done=count, weights_total=count,
                        current_weight=None,
                        partial_gb=None, next_retry_in_sec=0, last_reason=None,
                        comfyui_version=safe_version, comfyui_url=url)
    else:
        print(f"{state.gpu.upper()} {state.runtime_id} | ComfyUI {safe_version} | {url} | SSH PID {tunnel.ssh_pid}",
              flush=True)


def reconnect_runtime(api, store, port, no_browser, progress=None):
    state = store.read()
    if not state:
        raise ControlError("No owned runtime is recorded.")
    remote = find_owned(state, retry_transient(api.runtimes))
    if not remote:
        if state.request_id:
            raise pending_error(state)
        if state.awaiting_visibility:
            raise ControlError(f"Colab allocated {state.runtime_id}, but it is not yet listed. Refresh its status.")
        stop_ssh(state)
        if state.ssh_pid:
            store.write(replace(state, ssh_pid=None, local_port=None, ssh_creation_time=None))
        raise ControlError(f"Owned runtime {state.runtime_id} is no longer live.")
    state = claim_runtime(store, state, remote)
    if progress:
        from scripts.remote_stage_weights import preset_weights

        progress.update(preset=state.preset, weights_total=len(preset_weights(state.preset)))
    connect_comfyui(api, store, state, port, no_browser, progress=progress, preset=state.preset)


def require_project():
    if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]|[0-9]{6,20}", PROJECT):
        raise ControlError("请设置 COLAB_PROJECT 为你的 Google Cloud 项目 ID。")
    if profile_key() != PROFILE:
        raise ControlError("Google 授权已变化，请重新打开 StarTown 并核对账号。")


def require_plugin():
    require_project()
    if not PLUGIN_ENTRY.is_file() or not PLUGIN_ENTRY.with_name("colab_client.mjs").is_file():
        raise ControlError("请将 STARTOWN_PLUGIN_DIR 指向 agy-colab-train 根目录。")
    for variable, tool in (("GCLOUD_CMD", GCLOUD), ("STARTOWN_NODE", NODE)):
        if not tool.is_file():
            raise ControlError(f"缺少 {tool.name}，请配置 PATH 或 {variable}。")
    if not ADC.is_file():
        raise ControlError(f"请先配置 Google Colab 授权。{AUTH_HINT}")


def check_plugin_protocol():
    with ColabMCP() as mcp:
        result = mcp.exchange("tools/list", {}, timeout=15).get("result") or {}
        tools = result.get("tools", []) if isinstance(result, dict) else []
        for tool in tools if isinstance(tools, list) else ():
            if isinstance(tool, dict) and tool.get("name") == "colab_run_script":
                schema = tool.get("inputSchema")
                fields = schema.get("properties") if isinstance(schema, dict) else None
                required = {"path", "runtime", "env", "keep", "maxReattach"}
                if isinstance(fields, dict) and required.issubset(fields):
                    return
    raise ControlError("agy-colab-train 不兼容，请检查 STARTOWN_PLUGIN_DIR 和插件版本。")


def preflight_local(preset=DEFAULT_PRESET):
    require_plugin()
    from scripts.remote_stage_weights import preset_weights

    try:
        preset_weights(preset)
    except ValueError as exc:
        raise ControlError(str(exc)) from None
    paths = (GCLOUD, NODE, MCP_ENTRY, SSH, SSH_KEYGEN, SCRIPTS / "local_ssh_bridge.py",
             SCRIPTS / "remote_setup.py", SCRIPTS / "remote_stage_weights.py",
             SCRIPTS / "remote_launch_comfyui.py")
    for path in paths:
        if not path.is_file():
            raise ControlError(f"Required local file is missing: {path}")
    try:
        import websocket  # noqa: F401
    except ImportError:
        raise ControlError("Install websocket-client for this Python 3.13 installation.") from None


def preflight_upload(auth_dir=DRIVE_AUTH_DIR):
    require_plugin()
    if not (auth_dir / "application_default_credentials.json").is_file():
        raise ControlError(f"Isolated Google Drive authorization is missing. {DRIVE_AUTH_HINT}")
    for path in (GCLOUD, NODE, MCP_ENTRY, SCRIPTS / "remote_upload_outputs.py"):
        if not path.is_file():
            raise ControlError(f"Required upload dependency is missing: {path.name}.")


def drive_access_token(auth_dir=DRIVE_AUTH_DIR):
    if not (auth_dir / "application_default_credentials.json").is_file():
        raise ControlError(f"Isolated Google Drive authorization is missing. {DRIVE_AUTH_HINT}")
    env = {**os.environ, "CLOUDSDK_CONFIG": str(auth_dir), "CLOUDSDK_CORE_DISABLE_FILE_LOGGING": "true"}
    for name in ("H3_DRIVE_ACCESS_TOKEN", "GOOGLE_APPLICATION_CREDENTIALS", "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE"):
        env.pop(name, None)
    try:
        completed = run_adc_token_command(env=env, errors="replace", timeout=45, check=True)
        completed.check_returncode()
        token = completed.stdout.strip()
        if token and token.isascii() and token.isprintable() and not any(char.isspace() for char in token):
            return token
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    raise ControlError(f"Could not refresh isolated Google Drive authorization. {DRIVE_AUTH_HINT}") from None


def validate_drive_folder_url(folder_id):
    if not isinstance(folder_id, str) or not DRIVE_FOLDER_ID.fullmatch(folder_id):
        raise ControlError("Colab returned an invalid Google Drive folder ID.")
    return f"https://drive.google.com/drive/folders/{folder_id}"


def upload_totals(report, key):
    entries = report.get(key)
    if not isinstance(entries, list) or any(
        not isinstance(item, dict) or type(item.get("size")) is not int
        or not 0 < item["size"] < 2**63 for item in entries
    ):
        raise ControlError("Colab returned invalid Google Drive upload totals.")
    return len(entries), sum(item["size"] for item in entries)


def upload_outputs(api, store, *, folder=None, upload_all=False, no_browser=False,
                   progress=None, auth_dir=DRIVE_AUTH_DIR):
    state = store.read()
    if not state or state.request_id or not find_owned(state, retry_transient(api.runtimes)):
        raise ControlError("需要有一个在线且已确认归属的 Colab 运行时才能上传成品。")
    session_folder = f"{datetime.now().astimezone():%Y-%m-%d}_{state.runtime_id}" if folder is None else folder.strip()
    if not session_folder or (folder is not None and re.search(r"[/\\\x00-\x1f\x7f-\x9f]", folder)):
        raise ControlError("Drive 子文件夹名称不能为空，也不能含路径分隔符或控制字符。")
    token = drive_access_token(auth_dir)
    if token in session_folder or token in state.runtime_id:
        raise ControlError("Drive 上传信息无法安全报告。")
    env = {"H3_DRIVE_ACCESS_TOKEN": token, "H3_DRIVE_PROJECT": PROJECT, "H3_DRIVE_UPLOAD": "1",
           "H3_DRIVE_ROOT_FOLDER": DRIVE_ROOT_FOLDER, "H3_DRIVE_SESSION_FOLDER": session_folder}
    if upload_all:
        env["H3_UPLOAD_ALL"] = "1"
    try:
        with colab_script_runner() as run:
            stdout = run_mcp_with_retry(
                run, "remote_upload_outputs.py", state.name, timeout=300, env=env, retry_long_timeout=False,
            )
    except (ControlError, OSError, subprocess.SubprocessError):
        raise ControlError("Colab 成品上传未完成。请检查运行时和 Drive 授权后重试。") from None
    report = remote_report(stdout, "H3_UPLOAD_RESULT")
    if report.get("ok") is not True:
        raise ControlError("Google Drive 成品上传未完成。请检查 Drive 授权和可用空间后重试。")
    folder_id = report.get("folder_id")
    if isinstance(folder_id, str) and token in folder_id:
        raise ControlError("Drive 上传信息无法安全报告。")
    folder_url = None if folder_id is None else validate_drive_folder_url(folder_id)
    uploaded_count, uploaded_bytes = upload_totals(report, "uploaded")
    skipped_count, skipped_bytes = upload_totals(report, "skipped")
    had_files = uploaded_count + skipped_count > 0
    if had_files and not folder_url:
        raise ControlError("Colab 返回的上传结果缺少 Drive 文件夹。")
    message = "云端 output 目录暂无成品文件。"
    if had_files:
        message = (f"已同步成品到 Google Drive：上传 {uploaded_count} 个，跳过 {skipped_count} 个"
                   f"（{uploaded_bytes / 1_000_000:.1f} MB），现可释放 GPU。")
        if not no_browser:
            try:
                os.startfile(folder_url)
            except OSError:
                message += " Windows 未能打开 Drive 文件夹。"
    if progress:
        progress.update(message, status="idle", progress_pct=100, runtime_id=state.runtime_id, gpu=state.gpu)
    return {"runtime_id": state.runtime_id, "session_folder": session_folder, "folder_id": folder_id,
            "folder_url": folder_url, "uploaded_count": uploaded_count, "skipped_count": skipped_count,
            "uploaded_bytes": uploaded_bytes, "total_bytes": uploaded_bytes + skipped_bytes}


def nonnegative_integer(text):
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("must be nonnegative")
    return value


def retry_seconds(text):
    value = int(text)
    if value < MIN_RETRY_INTERVAL:
        raise argparse.ArgumentTypeError(f"must be at least {MIN_RETRY_INTERVAL} seconds")
    return value


def local_port(text):
    value = int(text)
    if not 1 <= value <= 65535:
        raise argparse.ArgumentTypeError("must be from 1 to 65535")
    return value


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    read = commands.add_parser("check", help="read live eligibility, runtimes and loopback status")
    read.add_argument("--json", action="store_true", help="print JSON")
    start = commands.add_parser("start", help="reuse or allocate one owned runtime and launch ComfyUI")
    start.add_argument("--gpu", choices=START_GPUS, required=True)
    start.add_argument("--preset", choices=PRESETS, default=DEFAULT_PRESET)
    start.add_argument("--wait-minutes", type=nonnegative_integer, default=20,
                       help="maximum time to retry allocation (default 20)")
    start.add_argument("--until-stopped", action="store_true", help="retry capacity failures until cancelled")
    start.add_argument("--retry-interval", type=retry_seconds, default=DEFAULT_RETRY_INTERVAL,
                       help="seconds between confirmed capacity failures (default 5, minimum 5)")
    reconnect = commands.add_parser("reconnect", help="rebuild the tunnel to the owned live runtime")
    for command in start, reconnect:
        command.add_argument("--port", type=local_port, default=DEFAULT_PORT, help="local port (default 18188)")
        command.add_argument("--no-open-browser", action="store_true")
    stop = commands.add_parser("stop", help="release only the owned runtime and confirm it is gone")
    stop.add_argument("--runtime-id", help="require this exact owned runtime ID")
    upload = commands.add_parser("upload-outputs", help="upload remote ComfyUI outputs to Google Drive")
    upload.add_argument("--folder", help="Drive session subfolder name under H3-ComfyUI-Outputs")
    upload.add_argument("--all", action="store_true", help="also include non-media outputs")
    upload.add_argument("--no-open-browser", action="store_true")
    upload.add_argument("--json", action="store_true", help="print a sanitized JSON summary")
    return root


def command_error(exc):
    return str(exc) if isinstance(exc, ControlError) else f"Local operation failed ({type(exc).__name__})."


def read_status(args, api, store, output):
    json_only = args.json
    progress = Progress(args, store.progress_path, None if json_only else output)
    try:
        result = check(api, store)
    except (ControlError, OSError, subprocess.SubprocessError) as exc:
        result = {"error": command_error(exc)}
        reason = exc.reason if isinstance(exc, APIError) else "CHECK_ERROR"
        fields = dict(status="error", last_reason=reason)
        message = f"资格和运行状态查询失败（{reason}）。"
    else:
        owned = result["owned_session"] or {}
        fields = dict(status="idle", gpu=owned.get("gpu"), runtime_id=owned.get("runtime_id"))
        message = f"查询完成。账号下运行时 {result['live_runtime_count']} 个。"
    try:
        with store.lock():
            progress.stage(1)
            progress.update(message, **fields)
    except (ControlError, OSError):
        # A concurrent mutation owns the status file. The live check still succeeded independently.
        pass
    if output is not None:
        if json_only:
            output(json.dumps(result, indent=2))
        elif "error" not in result:
            output(f"Colab quota project {PROJECT}")
            for gpu, shapes in result["gpu_eligibility"].items():
                output(f"{gpu}  standard {'eligible' if shapes['standard'] else 'unavailable'}"
                       f"  highmem {'eligible' if shapes['highmem'] else 'unavailable'}")
            output("Eligible specs")
            for key in result["eligible_specs"]:
                output(f"  {key.get('accelerator')} {key.get('shape')} ({key.get('variant')})")
            output(f"Live runtimes {result['live_runtime_count']}")
            for item in result["live_runtimes"]:
                output(f"  {item['name']} {json.dumps(item['runtime_spec'])}")
            output(f"Owned session {json.dumps(result['owned_session'])}")
            output(f"127.0.0.1:{DEFAULT_PORT} "
                   f"{'reachable' if result['local_port']['reachable'] else 'unreachable'}")
    return int("error" in result), result


def run_command(args, api, store, *, cancel_event=None, output=None):
    if args.command == "check":
        return read_status(args, api, store, output)
    try:
        with store.lock():
            json_only = args.command == "upload-outputs" and args.json
            progress = Progress(args, store.progress_path, None if json_only else output)
            try:
                if args.command == "start":
                    store.cancel_path.unlink(missing_ok=True)
                    progress.stage(1)
                    preflight_local(args.preset)
                    payload = workflow_payload()
                    check_plugin_protocol()
                    state = ensure_runtime(api, store, args.gpu, progress.data["wait_budget_sec"],
                                           args.retry_interval, cancel_event=cancel_event, progress=progress)
                    if store.cancel_path.exists() or (cancel_event is not None and cancel_event.is_set()):
                        raise AllocationCancelled(state)
                    state = replace(state, preset=args.preset)
                    store.write(state)
                    connect_comfyui(api, store, state, args.port, args.no_open_browser, payload=payload,
                                    progress=progress, preset=args.preset)
                elif args.command == "reconnect":
                    progress.stage(1)
                    preflight_local("official")
                    reconnect_runtime(api, store, args.port, args.no_open_browser, progress)
                elif args.command == "upload-outputs":
                    progress.update("正在同步成品到 Google Drive…", stage_label="上传成品")
                    preflight_upload()
                    result = upload_outputs(api, store, folder=args.folder, upload_all=args.all,
                                            no_browser=args.no_open_browser, progress=progress)
                    return 0, result
                else:
                    progress.update("核对归属并确认释放结果。", stage_label="释放 GPU")
                    state = store.read()
                    left = stop_runtime(api, store, args.runtime_id)
                    if state:
                        progress.update(f"已确认 {state.runtime_id} 无残留运行时。")
                    else:
                        progress.update("本地没有记录的运行时。")
                    progress.update(f"账号下运行时 {left} 个。", status="idle", progress_pct=100)
                return 0, progress.data
            except (AllocationCancelled, KeyboardInterrupt) as exc:
                if isinstance(exc, KeyboardInterrupt):
                    try:
                        state = store.read()
                    except ControlError:
                        state = None
                    message = "操作已中断，请查询本地记录和 Colab 状态。"
                else:
                    state = exc.state
                    message = str(exc)
                reason = ("PENDING" if state.request_id else "GPU_ALLOCATED") if state else "CANCELLED"
                progress.update(message, status="cancelled", next_retry_in_sec=0, last_reason=reason,
                                runtime_id=state.runtime_id if state else None,
                                gpu=state.gpu if state else progress.data["gpu"])
                return 130, progress.data
            except (ControlError, OSError, subprocess.SubprocessError) as exc:
                reason = exc.reason if isinstance(exc, ControlError) else "OPERATION_ERROR"
                detail = command_error(exc)
                progress.update(f"{progress.data['stage_label']}阶段异常（{reason}）。{detail}", status="error",
                                next_retry_in_sec=0, last_reason=reason)
                return 1, {**progress.data, "error": detail}
    except (ControlError, OSError, subprocess.SubprocessError) as exc:
        return 1, {"error": command_error(exc)}


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        code, result = run_command(args, ColabAPI(), StateStore(), output=lambda line: print(line, flush=True))
    except KeyboardInterrupt:
        print("Interrupted. Run check to inspect the recorded runtime.", file=sys.stderr)
        return 130
    if args.command == "upload-outputs":
        if args.json:
            print(json.dumps({"error": result["error"]} if code == 1 else result), flush=True)
            return code
        if code == 0 and result["folder_url"]:
            print(result["folder_url"], flush=True)
    if code == 1 and not (args.command == "check" and args.json):
        print(result["error"], file=sys.stderr, flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
