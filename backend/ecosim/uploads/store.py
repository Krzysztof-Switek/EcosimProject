"""Upload records: one folder per upload under ``<data root>/.incoming/``.

``upload.json`` holds the record; ``data`` holds the bytes received so far.
The size of ``data`` -- not a number in the record -- is how much has
arrived, so a crash between writing bytes and writing the record never
makes a resumed upload skip or repeat anything.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from ecosim.core import auth, folders

INCOMING = ".incoming"
# Free space always left on the data disk: an upload or an unpacking stops
# before it would fill the disk the indexed data and the system share.
RESERVE_BYTES = 5 * 1024**3
_DEFAULT_MAX_GB = 150
# Unfinished uploads nobody resumed are removed after this long.
STALE_SECONDS = 14 * 24 * 3600

ARCHIVE_SUFFIXES = (".tar.gz", ".tar.xz", ".tar.bz2", ".tgz", ".zip", ".tar")


class UploadError(ValueError):
    """Shown to the user as is."""


@dataclass
class Upload:
    id: str
    owner: str | None
    source: str  # "file" (browser upload) | "link" (the server downloads it)
    filename: str
    name: str  # the data folder's name once unpacked
    size: int | None  # None: a link whose size isn't known yet
    status: str  # uploading | downloading | paused | queued | extracting | done | failed
    created_at: str
    updated_at: str
    url: str | None = None
    dest: str = ""  # the folder it's unpacked into (decided when it starts, by its account)
    error: str | None = None
    folder: str | None = None  # the unpacked data, when done
    extracted_bytes: int = 0
    extract_total: int | None = None
    warnings: list[str] = field(default_factory=list)

    def received(self) -> int:
        try:
            return data_path(self.id).stat().st_size
        except OSError:
            return 0

    def public(self) -> dict:
        out = asdict(self)
        out["received"] = self.received() if self.status not in ("done",) else (self.size or 0)
        return out


_lock = threading.RLock()


def max_bytes() -> int:
    try:
        gb = float(os.environ.get("ECOSIM_UPLOAD_MAX_GB", _DEFAULT_MAX_GB))
    except ValueError:
        gb = _DEFAULT_MAX_GB
    return int(gb * 1024**3)


def enabled() -> bool:
    """Only on a server (ECOSIM_BROWSE_ROOT): on a personal computer the
    data is already on the disk the app reads."""
    return folders.data_root() is not None


def incoming_dir() -> Path:
    root = folders.data_root()
    if root is None:
        raise UploadError("Uploading is only available on a server.")
    return root / INCOMING


def upload_dir(upload_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{16}", upload_id):
        raise UploadError("No such upload.")
    return incoming_dir() / upload_id


def data_path(upload_id: str) -> Path:
    return upload_dir(upload_id) / "data"


def destination_root() -> Path:
    """Where this account's uploads are unpacked: the shared folder for an
    administrator, the account's own folder for everyone else (the same
    folders it can browse and add data from, core/folders.py)."""
    root = folders.data_root()
    if root is None:
        raise UploadError("Uploading is only available on a server.")
    account = auth.current()
    if account is None or account.role == "admin":
        return root / folders.SHARED_FOLDER
    return folders.user_folder(root, account.username)


def free_bytes(path: Path) -> int:
    return shutil.disk_usage(path).free


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def folder_name(text: str, filename: str) -> str:
    """A safe folder name: what the user typed, else the archive's name
    without its extension."""
    base = text.strip()
    if not base:
        base = filename
        for suffix in ARCHIVE_SUFFIXES:
            if base.lower().endswith(suffix):
                base = base[: -len(suffix)]
                break
    base = re.sub(r"[^A-Za-z0-9 ._()\-]+", "_", base).strip(" ._")[:100]
    return base or "upload"


def _retrying(action, attempts: int = 20):
    """Windows refuses to replace a file another thread has open for reading
    (the list being read while an unpacking saves its progress): a moment
    later it works. On Linux the first attempt always does."""
    for attempt in range(attempts):
        try:
            return action()
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.02)


def _save(upload: Upload) -> None:
    upload.updated_at = _now()
    folder = upload_dir(upload.id)
    tmp = folder / "upload.json.tmp"
    tmp.write_text(json.dumps(asdict(upload), indent=2), encoding="utf-8")
    _retrying(lambda: os.replace(tmp, folder / "upload.json"))


def save(upload: Upload) -> None:
    with _lock:
        _save(upload)


def create(*, source: str, filename: str, name: str, size: int | None, url: str | None = None) -> Upload:
    account = auth.current()
    dest = destination_root()
    if not dest.is_dir():
        raise UploadError("Your data folder on the server isn't set up yet -- ask the administrator.")
    if size is not None:
        if size <= 0:
            raise UploadError("The file is empty.")
        if size > max_bytes():
            raise UploadError(
                f"The file is larger than the {max_bytes() / 1024**3:.0f} GB allowed for one upload: "
                "split the data into several archives."
            )
        incoming_dir().mkdir(exist_ok=True)
        if size + RESERVE_BYTES > free_bytes(incoming_dir()):
            raise UploadError("There isn't enough free space on the server for this file -- ask the administrator.")
    now = _now()
    upload = Upload(
        id=uuid.uuid4().hex[:16],
        owner=account.username if account else None,
        source=source,
        filename=filename,
        name=folder_name(name, filename),
        size=size,
        status="uploading" if source == "file" else "downloading",
        created_at=now,
        updated_at=now,
        url=url,
        dest=str(dest),
    )
    with _lock:
        incoming_dir().mkdir(exist_ok=True)
        upload_dir(upload.id).mkdir()
        data_path(upload.id).touch()
        _save(upload)
    return upload


def _load(folder: Path) -> Upload | None:
    try:
        text = _retrying(lambda: (folder / "upload.json").read_text(encoding="utf-8"))
        return Upload(**json.loads(text))
    except (OSError, ValueError, TypeError):
        return None


def get(upload_id: str) -> Upload | None:
    """The upload, if this account may see it (its own; an administrator: any)."""
    try:
        folder = upload_dir(upload_id)
    except UploadError:
        return None
    upload = _load(folder)
    if upload is None:
        return None
    account = auth.current()
    if account is not None and account.role != "admin" and upload.owner != account.username:
        return None
    return upload


def list_uploads() -> list[Upload]:
    try:
        root = incoming_dir()
    except UploadError:
        return []
    if not root.is_dir():
        return []
    account = auth.current()
    out = []
    for folder in root.iterdir():
        upload = _load(folder) if folder.is_dir() else None
        if upload is None:
            continue
        if account is not None and account.role != "admin" and upload.owner != account.username:
            continue
        out.append(upload)
    return sorted(out, key=lambda u: u.created_at, reverse=True)


def remove(upload: Upload) -> None:
    """The record and any bytes received -- never the unpacked data folder."""
    with _lock:
        shutil.rmtree(upload_dir(upload.id), ignore_errors=True)


def recover_after_restart() -> None:
    """What was running when the service stopped can't still be running:
    a download is paused (resumable), an unpacking failed (can be retried
    -- the archive is still there). Unfinished uploads left alone for two
    weeks are removed."""
    for upload in list_all():
        if upload.status == "downloading":
            upload.status, upload.error = "paused", "Interrupted by a server restart: resume it."
            save(upload)
        elif upload.status in ("queued", "extracting"):
            upload.status, upload.error = "failed", "Interrupted by a server restart: unpack it again."
            save(upload)
        elif upload.status in ("uploading", "paused", "failed"):
            try:
                age = time.time() - data_path(upload.id).stat().st_mtime
            except OSError:
                age = STALE_SECONDS + 1
            if age > STALE_SECONDS:
                remove(upload)


def list_all() -> list[Upload]:
    """Every account's uploads (startup housekeeping only)."""
    try:
        root = incoming_dir()
    except UploadError:
        return []
    if not root.is_dir():
        return []
    return [u for f in root.iterdir() if f.is_dir() and (u := _load(f)) is not None]
