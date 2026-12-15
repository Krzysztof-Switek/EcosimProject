"""Unpacking an uploaded archive safely, into the account's data folder.

Accepted: .zip (what Windows and 7-Zip make) and .tar, optionally
compressed (.tar.gz/.tgz, .tar.xz, .tar.bz2) -- recognised by their first
bytes, not their name. Refused, the whole archive: a member whose path
leaves the folder (absolute, ``..``, a drive letter). Skipped: links,
devices, macOS ``__MACOSX`` folders. The free space is checked before
(when the archive says how big it is) and while unpacking, so a zip bomb
or a full disk stops it with the disk still usable.

It's unpacked into a hidden folder next to the destination and renamed at
the end: a failed or interrupted unpacking never leaves half a data folder
that could be chosen as a data source. An archive holding one folder (the
usual "zip the folder" result) becomes that folder's contents, not a
folder inside a folder.
"""

from __future__ import annotations

import shutil
import stat
import tarfile
import threading
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from ecosim.uploads import store
from ecosim.uploads.store import RESERVE_BYTES, Upload, UploadError

_CHUNK = 1024 * 1024
# One unpacking at a time: it's disk-bound, two at once only slow both.
_one_at_a_time = threading.Semaphore(1)


def archive_kind(path: Path) -> str:
    with open(path, "rb") as f:
        head = f.read(512)
    if head[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
        return "zip"
    if head[:6] == b"7z\xbc\xaf\x27\x1c":
        raise UploadError("7z archives aren't supported: in 7-Zip choose the zip format (Add to archive -> Archive format: zip).")
    if head[:4] == b"Rar!":
        raise UploadError("RAR archives aren't supported: pack the data as a .zip.")
    if head[:2] == b"\x1f\x8b" or head[:6] == b"\xfd7zXZ\x00" or head[:3] == b"BZh" or head[257:262] == b"ustar":
        return "tar"
    if head.lstrip()[:1] == b"<":
        raise UploadError("This is a web page, not an archive: the link must download the file itself.")
    raise UploadError("This isn't a .zip or .tar archive.")


def _safe_parts(name: str) -> tuple[str, ...] | None:
    """The member's path inside the destination, or None to skip it.
    Raises for a path that would leave the destination."""
    clean = name.replace("\\", "/")
    if clean.startswith("/") or (len(clean) > 1 and clean[1] == ":"):
        raise UploadError(f"The archive holds an unsafe path ({name}): nothing was unpacked.")
    parts = tuple(p for p in PurePosixPath(clean).parts if p not in ("", "."))
    if ".." in parts:
        raise UploadError(f"The archive holds an unsafe path ({name}): nothing was unpacked.")
    if not parts or parts[0] == "__MACOSX" or parts[-1] in (".DS_Store", "Thumbs.db"):
        return None
    return parts


def _zip_members(path: Path) -> tuple[int | None, Iterator[tuple[tuple[str, ...], Callable[[], BinaryIO]]]]:
    zf = zipfile.ZipFile(path)
    infos = []
    for info in zf.infolist():
        if info.is_dir():
            continue
        mode = info.external_attr >> 16
        if stat.S_IFMT(mode) and not stat.S_ISREG(mode):  # a link (or device), made on Unix
            continue
        parts = _safe_parts(info.filename)
        if parts is not None:
            infos.append((parts, info))
    total = sum(info.file_size for _, info in infos)

    def members():
        with zf:
            for parts, info in infos:
                yield parts, (lambda info=info: zf.open(info))

    return total, members()


def _tar_members(path: Path) -> tuple[int | None, Iterator[tuple[tuple[str, ...], Callable[[], BinaryIO]]]]:
    def members():
        with tarfile.open(path, mode="r|*") as tf:  # streamed: a .tar.gz isn't read twice
            for member in tf:
                if not member.isfile():
                    continue
                parts = _safe_parts(member.name)
                if parts is None:
                    continue
                f = tf.extractfile(member)
                if f is not None:
                    yield parts, (lambda f=f: f)

    return None, members()


def _single_folder(staging: Path) -> Path:
    entries = [p for p in staging.iterdir()]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return staging


def _unique(dest_root: Path, name: str) -> Path:
    target = dest_root / name
    n = 2
    while target.exists():
        target = dest_root / f"{name} ({n})"
        n += 1
    return target


def extract(upload: Upload) -> None:
    """Unpack (the caller runs this in a background thread); the record
    says how it went."""
    archive = store.data_path(upload.id)
    dest_root = Path(upload.dest)
    staging = dest_root / f".{upload.id}.unpacking"
    upload.status, upload.error, upload.extracted_bytes = "queued", None, 0
    store.save(upload)
    with _one_at_a_time:
        upload.status = "extracting"
        store.save(upload)
        try:
            kind = archive_kind(archive)
            try:
                total, members = _zip_members(archive) if kind == "zip" else _tar_members(archive)
            except zipfile.BadZipFile as exc:
                raise UploadError("The .zip file is damaged or incomplete.") from exc
            upload.extract_total = total
            if total is not None and total + RESERVE_BYTES > store.free_bytes(dest_root):
                raise UploadError(
                    f"Unpacked, this archive needs {total / 1024**3:.1f} GB and the server hasn't that much "
                    "free space -- ask the administrator."
                )
            store.save(upload)
            shutil.rmtree(staging, ignore_errors=True)
            staging.mkdir()
            files = 0
            last_save = 0
            try:
                for parts, open_member in members:
                    target = staging.joinpath(*parts)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with open_member() as src, open(target, "wb") as dst:
                        while chunk := src.read(_CHUNK):
                            dst.write(chunk)
                            upload.extracted_bytes += len(chunk)
                            if upload.extracted_bytes - last_save > 256 * _CHUNK:
                                last_save = upload.extracted_bytes
                                if store.free_bytes(dest_root) < RESERVE_BYTES:
                                    raise UploadError("The server ran out of free space while unpacking -- ask the administrator.")
                                store.save(upload)
                    files += 1
            except (tarfile.TarError, zipfile.BadZipFile, EOFError, OSError) as exc:
                if isinstance(exc, OSError) and exc.errno == 28:  # ENOSPC
                    raise UploadError("The server ran out of free space while unpacking -- ask the administrator.") from exc
                raise UploadError(f"The archive is damaged or incomplete ({exc}).") from exc
            if files == 0:
                raise UploadError("The archive holds no files.")
            final = _unique(dest_root, upload.name)
            _single_folder(staging).rename(final)
            shutil.rmtree(staging, ignore_errors=True)
        except UploadError as exc:
            shutil.rmtree(staging, ignore_errors=True)
            upload.status, upload.error = "failed", str(exc)
            store.save(upload)
            return
        except Exception as exc:  # noqa: BLE001 -- reported on the upload, never lost in a thread
            shutil.rmtree(staging, ignore_errors=True)
            upload.status, upload.error = "failed", f"Unpacking failed: {exc}"
            store.save(upload)
            return
    upload.status, upload.folder = "done", str(final)
    upload.size = upload.size or upload.extracted_bytes
    store.save(upload)
    archive.unlink(missing_ok=True)  # the record stays, so the user sees where the data went


def start_extract(upload: Upload) -> None:
    threading.Thread(target=extract, args=(upload,), daemon=True, name=f"unpack-{upload.id}").start()
