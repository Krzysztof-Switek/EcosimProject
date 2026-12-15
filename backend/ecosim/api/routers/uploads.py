"""Getting data onto the server (ecosim/uploads/).

``/uploads/tus/`` speaks the tus resumable-upload protocol 1.0.0 (core +
creation + termination, https://tus.io/protocols/resumable-upload) -- what
the browser's tus-js-client sends: the file goes in chunks, each PATCH
appends at the offset the server reports, so after a dropped connection,
a closed browser or a restart of either end, the upload continues from
the last byte stored (HEAD tells where). The rest: the list, imports from
a link, pausing/resuming those, unpacking again, removing a record.
"""

from __future__ import annotations

import base64
import binascii
import threading

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel
from starlette.requests import ClientDisconnect

from ecosim.uploads import extract, fetch, store
from ecosim.uploads.store import UploadError

router = APIRouter(prefix="/uploads", tags=["uploads"])

TUS_VERSION = "1.0.0"
_TUS = {"Tus-Resumable": TUS_VERSION}
_write_locks: dict[str, threading.Lock] = {}


def _need_enabled() -> None:
    if not store.enabled():
        raise HTTPException(404, "Uploading is only available on a server.")


def _own(upload_id: str) -> store.Upload:
    _need_enabled()
    upload = store.get(upload_id)
    if upload is None:
        raise HTTPException(404, "No such upload.", headers=_TUS)
    return upload


@router.get("")
def list_uploads() -> dict:
    return {
        "enabled": store.enabled(),
        "max_bytes": store.max_bytes() if store.enabled() else 0,
        "destination": str(store.destination_root()) if store.enabled() else None,
        "uploads": [u.public() for u in store.list_uploads()],
    }


# -- tus -----------------------------------------------------------------

def _metadata(header: str | None) -> dict[str, str]:
    out = {}
    for pair in (header or "").split(","):
        if not pair.strip():
            continue
        key, _, value = pair.strip().partition(" ")
        try:
            out[key] = base64.b64decode(value).decode("utf-8") if value else ""
        except (binascii.Error, UnicodeDecodeError):
            raise HTTPException(400, "Bad Upload-Metadata.", headers=_TUS) from None
    return out


@router.options("/tus/")
def tus_options() -> Response:
    return Response(status_code=204, headers={
        **_TUS, "Tus-Version": TUS_VERSION, "Tus-Extension": "creation,termination",
        "Tus-Max-Size": str(store.max_bytes()),
    })


@router.post("/tus/")
def tus_create(request: Request) -> Response:
    _need_enabled()
    length = request.headers.get("Upload-Length", "")
    if not length.isdigit():
        raise HTTPException(400, "Upload-Length is required.", headers=_TUS)
    meta = _metadata(request.headers.get("Upload-Metadata"))
    filename = meta.get("filename", "").strip() or "upload.zip"
    try:
        upload = store.create(source="file", filename=filename, name=meta.get("name", ""), size=int(length))
    except UploadError as exc:
        status = 413 if "larger than" in str(exc) else 507 if "free space" in str(exc) else 422
        raise HTTPException(status, str(exc), headers=_TUS) from exc
    # Relative to the endpoint the client posted to (".../uploads/tus/"), so
    # it works behind the /api prefix nginx strips.
    return Response(status_code=201, headers={**_TUS, "Location": upload.id})


@router.head("/tus/{upload_id}")
def tus_offset(upload_id: str) -> Response:
    upload = _own(upload_id)
    if upload.source != "file":
        raise HTTPException(404, headers=_TUS)
    return Response(status_code=200, headers={
        **_TUS, "Upload-Offset": str(upload.received()), "Upload-Length": str(upload.size),
        "Cache-Control": "no-store",
    })


@router.patch("/tus/{upload_id}")
async def tus_append(upload_id: str, request: Request) -> Response:
    upload = _own(upload_id)
    if upload.source != "file" or upload.status != "uploading":
        raise HTTPException(409, "This upload is already complete.", headers=_TUS)
    if request.headers.get("Content-Type") != "application/offset+octet-stream":
        raise HTTPException(415, "Content-Type must be application/offset+octet-stream.", headers=_TUS)
    lock = _write_locks.setdefault(upload_id, threading.Lock())
    if not lock.acquire(blocking=False):
        raise HTTPException(409, "This upload is being sent from somewhere else right now.", headers=_TUS)
    try:
        path = store.data_path(upload_id)
        offset = path.stat().st_size
        if request.headers.get("Upload-Offset") != str(offset):
            raise HTTPException(409, "Upload-Offset doesn't match.", headers={**_TUS, "Upload-Offset": str(offset)})
        size = upload.size or 0
        checked = 0
        with open(path, "ab") as out:
            try:
                async for chunk in request.stream():
                    if offset + len(chunk) > size:
                        raise HTTPException(413, "More data than the upload's length.", headers=_TUS)
                    out.write(chunk)
                    offset += len(chunk)
                    checked += len(chunk)
                    if checked > 256 * 1024 * 1024:
                        checked = 0
                        if store.free_bytes(path.parent) < store.RESERVE_BYTES:
                            raise HTTPException(507, "The server ran out of free space -- ask the administrator.", headers=_TUS)
            except ClientDisconnect:
                pass  # what arrived is kept; the client asks HEAD where to go on
        if offset >= size:
            upload.status = "queued"
            store.save(upload)
            extract.start_extract(upload)
        else:
            store.save(upload)  # updated_at: still alive
        return Response(status_code=204, headers={**_TUS, "Upload-Offset": str(offset)})
    finally:
        lock.release()


@router.delete("/tus/{upload_id}")
def tus_terminate(upload_id: str) -> Response:
    upload = _own(upload_id)
    if upload.status in ("queued", "extracting"):
        raise HTTPException(409, "It's being unpacked: wait for it to finish.", headers=_TUS)
    store.remove(upload)
    _write_locks.pop(upload_id, None)
    return Response(status_code=204, headers=_TUS)


# -- links and the rest --------------------------------------------------

class LinkIn(BaseModel):
    url: str
    name: str = ""


@router.post("/link")
def import_link(body: LinkIn) -> dict:
    _need_enabled()
    try:
        fetch.resolve_check(body.url)
        url = body.url.strip()
        filename = url.rstrip("/").rsplit("/", 1)[-1].split("?")[0] or "download"
        upload = store.create(source="link", filename=filename, name=body.name, size=None, url=url)
    except UploadError as exc:
        raise HTTPException(422, str(exc)) from exc
    fetch.start(upload)
    return upload.public()


@router.post("/{upload_id}/pause")
def pause(upload_id: str) -> dict:
    upload = _own(upload_id)
    if not fetch.pause(upload_id):
        raise HTTPException(409, "It isn't downloading.")
    return upload.public()


@router.post("/{upload_id}/resume")
def resume(upload_id: str) -> dict:
    """A paused or failed download from a link: on from the last byte. An
    upload whose unpacking failed: unpack again (e.g. after space was freed)."""
    upload = _own(upload_id)
    complete = upload.size is not None and upload.received() >= upload.size
    if upload.status in ("downloading", "queued", "extracting") or fetch.is_running(upload_id):
        raise HTTPException(409, "It's already running.")
    if upload.status == "done":
        raise HTTPException(409, "It's already done.")
    if complete:
        extract.start_extract(upload)
    elif upload.source == "link":
        fetch.start(upload)
    else:
        raise HTTPException(409, "Choose the same file again to continue sending it.")
    return upload.public()


@router.delete("/{upload_id}")
def remove(upload_id: str) -> dict:
    """The record and any partial file. The unpacked data folder stays: it's
    removed like any other data on the server."""
    upload = _own(upload_id)
    if upload.status in ("queued", "extracting") or fetch.is_running(upload_id):
        raise HTTPException(409, "It's still running: pause it first, or wait for the unpacking to finish.")
    store.remove(upload)
    return {"removed": upload_id}
