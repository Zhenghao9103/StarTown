"""Sync completed ComfyUI output files to Google Drive from an owned Colab runtime."""

from datetime import datetime, timezone
import hashlib
from http.client import HTTPException
import json
import mimetypes
import os
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


ROOT = Path("/content/minimax-h3-colab")
OUTPUT_DIR = ROOT / "ComfyUI/output"
DRIVE_API = "https://www.googleapis.com/drive/v3"
DRIVE_UPLOAD_API = "https://www.googleapis.com/upload/drive/v3/files"
CHUNK_SIZE = 8 * 1024 * 1024
MEDIA_EXTENSIONS = frozenset({
    ".mp4", ".webm", ".mov", ".mkv", ".gif", ".png", ".jpg", ".jpeg",
    ".webp", ".wav", ".flac", ".mp3",
})
FOLDER_ID_RE = re.compile(r"[A-Za-z0-9_-]{10,128}")
FOLDER_TYPE = "application/vnd.google-apps.folder"


def collect_output_files(output_dir, *, upload_all=False):
    root = output_dir.resolve()
    files = []
    for directory, children, filenames in os.walk(root, followlinks=False):
        parent = Path(directory)
        children[:] = [
            name for name in children if not name.startswith(".") and not (parent / name).is_symlink()
        ]
        for name in filenames:
            path = parent / name
            if (name.startswith(".") or path.is_symlink()
                    or (not upload_all and path.suffix.lower() not in MEDIA_EXTENSIONS)):
                continue
            resolved = path.resolve()
            if resolved.is_relative_to(root) and path.is_file() and path.stat().st_size > 0:
                files.append((path.relative_to(root).parts, path))
    return sorted(files)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def query_literal(value):
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def valid_id(value):
    return isinstance(value, str) and FOLDER_ID_RE.fullmatch(value) is not None


def matching_contents(entry, size, md5):
    try:
        checksum = entry.get("md5Checksum")
        return int(entry["size"]) == size and isinstance(checksum, str) and checksum.lower() == md5
    except (KeyError, TypeError, ValueError):
        return False


class DriveClient:
    def __init__(self, token, project):
        self.headers = {"Authorization": f"Bearer {token}", "x-goog-user-project": project}
        self.opener = build_opener(NoRedirect())

    def request(self, url, *, method="GET", headers=None, data=None, allow_308=False):
        try:
            request = Request(url, method=method, headers={**self.headers, **(headers or {})}, data=data)
            with self.opener.open(request, timeout=60) as response:
                return response.status, response.headers, response.read()
        except HTTPError as exc:
            with exc:
                if allow_308 and exc.code == 308:
                    return exc.code, exc.headers, b""
                raise RuntimeError(f"Google Drive returned HTTP {exc.code}.") from None
        except (OSError, HTTPException, ValueError):
            raise RuntimeError("Google Drive request could not be completed.") from None

    @staticmethod
    def decode(body):
        try:
            result = json.loads(body)
        except ValueError:
            raise RuntimeError("Google Drive returned invalid JSON.") from None
        if not isinstance(result, dict):
            raise RuntimeError("Google Drive returned an invalid response.")
        return result

    def list_files(self, query, fields):
        params = {"q": query, "fields": f"nextPageToken,files({fields})", "pageSize": 1000}
        seen = set()
        while True:
            _, _, body = self.request(f"{DRIVE_API}/files?{urlencode(params)}")
            page = self.decode(body)
            entries = page.get("files", [])
            if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
                raise RuntimeError("Google Drive returned an invalid file list.")
            yield from entries
            token = page.get("nextPageToken")
            if not token:
                return
            if not isinstance(token, str) or token in seen:
                raise RuntimeError("Google Drive returned an invalid page token.")
            seen.add(token)
            params["pageToken"] = token

    def ensure_folder(self, parent_id, name):
        query = (f"mimeType = '{FOLDER_TYPE}' and name = {query_literal(name)} and trashed = false"
                 f" and {query_literal(parent_id or 'root')} in parents")
        folder = next(self.list_files(query, "id,name"), None)
        if folder is None:
            metadata = {"name": name, "mimeType": FOLDER_TYPE}
            if parent_id:
                metadata["parents"] = [parent_id]
            _, _, body = self.request(
                f"{DRIVE_API}/files?fields=id,name", method="POST",
                headers={"Content-Type": "application/json"}, data=json.dumps(metadata).encode(),
            )
            folder = self.decode(body)
        folder_id = folder.get("id")
        if not valid_id(folder_id):
            raise RuntimeError("Google Drive returned an invalid folder ID.")
        return folder_id

    def list_folder_files(self, folder_id):
        query = f"{query_literal(folder_id)} in parents and trashed = false and mimeType != '{FOLDER_TYPE}'"
        by_name = {}
        for entry in self.list_files(query, "id,name,size,md5Checksum"):
            name = entry.get("name")
            if isinstance(name, str):
                by_name.setdefault(name, []).append(entry)
        return by_name

    def upload_file_resumable(self, parent_id, path, content_type, *, size=None, md5=None):
        if size is None:
            size = path.stat().st_size
        if md5 is None:
            with path.open("rb") as stream:
                md5 = hashlib.file_digest(stream, "md5").hexdigest()
        _, headers, _ = self.request(
            f"{DRIVE_UPLOAD_API}?uploadType=resumable&fields=id,name,size,md5Checksum",
            method="POST", data=json.dumps({"name": path.name, "parents": [parent_id]}).encode(),
            headers={"Content-Type": "application/json", "X-Upload-Content-Type": content_type,
                     "X-Upload-Content-Length": str(size)},
        )
        location = headers.get("Location", "")
        try:
            url = urlsplit(location)
            trusted = (url.scheme == "https" and (url.hostname or "").endswith(".googleapis.com")
                       and url.netloc.lower() in {url.hostname, f"{url.hostname}:443"})
        except ValueError:
            trusted = False
        if not trusted:
            raise RuntimeError("Google Drive returned an invalid resumable upload location.")

        offset = 0
        with path.open("rb") as stream:
            while offset < size:
                stream.seek(offset)
                chunk = stream.read(min(CHUNK_SIZE, size - offset))
                if not chunk:
                    break
                end = offset + len(chunk) - 1
                status, headers, body = self.request(
                    location, method="PUT", data=chunk, allow_308=True,
                    headers={"Content-Type": content_type, "Content-Length": str(len(chunk)),
                             "Content-Range": f"bytes {offset}-{end}/{size}"},
                )
                if status == 308:
                    received = headers.get("Range")
                    match = re.fullmatch(r"bytes=0-([0-9]{1,20})", received or "")
                    next_offset = int(match[1]) + 1 if match else end + 1
                    if (received is not None and not match) or not offset < next_offset <= end + 1:
                        raise RuntimeError("Google Drive returned an invalid upload range.")
                    offset = next_offset
                elif status in (200, 201):
                    result = self.decode(body)
                    if valid_id(result.get("id")) and matching_contents(result, size, md5):
                        return result
                    raise RuntimeError("Google Drive could not verify the uploaded file.")
                else:
                    raise RuntimeError(f"Google Drive returned HTTP {status}.")
        raise RuntimeError("Google Drive did not confirm a complete upload.")


def sync_outputs(files, drive, root_name, session_name, result):
    root_id = drive.ensure_folder(None, root_name)
    session_id = drive.ensure_folder(root_id, session_name)
    result.update(folder_id=session_id, folder_url=f"https://drive.google.com/drive/folders/{session_id}")
    folders = {(): session_id}
    listings = {}
    for parts, path in files:
        parent = ()
        for directory in parts[:-1]:
            child = (*parent, directory)
            if child not in folders:
                folders[child] = drive.ensure_folder(folders[parent], directory)
            parent = child
        folder_id = folders[parent]
        if folder_id not in listings:
            listings[folder_id] = drive.list_folder_files(folder_id)
        with path.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            if not size:
                continue
            md5 = hashlib.file_digest(stream, "md5").hexdigest()
        record = {"path": "/".join(parts), "size": size}
        result["total_bytes"] += size
        if any(matching_contents(entry, size, md5) for entry in listings[folder_id].get(path.name, [])):
            result["skipped"].append(record)
            continue
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        drive.upload_file_resumable(folder_id, path, content_type, size=size, md5=md5)
        result["uploaded"].append(record)
        result["uploaded_bytes"] += size


def main():
    token = os.environ.pop("H3_DRIVE_ACCESS_TOKEN", "").strip()
    project = os.environ["H3_DRIVE_PROJECT"]
    root_name = os.environ.get("H3_DRIVE_ROOT_FOLDER", "H3-ComfyUI-Outputs")
    session_name = os.environ.get("H3_DRIVE_SESSION_FOLDER", "").strip()
    session_name = session_name or f"{datetime.now(timezone.utc):%Y-%m-%d}_outputs"
    upload_all = os.environ.get("H3_UPLOAD_ALL") == "1"
    result = {"ok": True, "folder_id": None, "folder_url": None, "session_folder": session_name,
              "uploaded": [], "skipped": [], "total_bytes": 0, "uploaded_bytes": 0}
    try:
        if not token:
            raise RuntimeError("Drive authorization is missing.")
        files = collect_output_files(OUTPUT_DIR, upload_all=upload_all)
        if files:
            sync_outputs(files, DriveClient(token, project), root_name, session_name, result)
    except RuntimeError as exc:
        result.update(ok=False, error=str(exc))
    except (OSError, ValueError):
        result.update(ok=False, error="ComfyUI output files could not be read.")
    serialized = json.dumps(result)
    if token and (token in serialized or token in json.dumps(result, ensure_ascii=False)):
        serialized = '{"ok":false,"error":"Drive result could not be safely reported."}'
    print(f"H3_UPLOAD_RESULT {serialized}")


if __name__ == "__main__" or os.environ.get("H3_DRIVE_UPLOAD") == "1":
    main()
