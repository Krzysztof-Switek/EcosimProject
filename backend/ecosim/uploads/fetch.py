"""The server downloads an archive from a link (a share link from Dropbox,
Google Drive, OneDrive/SharePoint, SUNET FileSender... or any direct
download link): server to server, so the user needn't keep a browser open.

Resumable: a dropped connection is retried from the last byte received
(HTTP Range), and a download paused by the user or a server restart
continues from there too. A server that ignores Range starts over.

The server sits inside the institute's network, so a link must never reach
it (SSRF): only http(s) on the standard ports, and after *every*
connection -- redirects included -- the address actually connected to is
checked: never a private, loopback or link-local one, nor one in
``ECOSIM_LINK_DENY_NETS`` (comma-separated CIDRs: the institute's own
public addresses, deploy/ecosim.env.example).
"""

from __future__ import annotations

import http.client
import ipaddress
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from ecosim.uploads import extract, store
from ecosim.uploads.store import RESERVE_BYTES, Upload, UploadError

_CHUNK = 1024 * 1024
_TIMEOUT = 60  # seconds without a byte before the connection counts as dropped
_RETRY_DELAYS = (5, 15, 30, 60, 120, 300)  # then every 5 min while there's no progress...
_MAX_FAILURES = 12  # ...until this many failures in a row (~1 h) pause it
_USER_AGENT = "ecosim-data-import/1.0"

_cancel: dict[str, threading.Event] = {}


# -- links ---------------------------------------------------------------

def direct_link(url: str) -> str:
    """A share link turned into the link that downloads the file itself."""
    parts = urllib.parse.urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise UploadError("Give a link starting with https://")
    if parts.port not in (None, 80, 443):
        raise UploadError("Links to non-standard ports aren't allowed.")
    host = parts.hostname.lower()
    query = urllib.parse.parse_qs(parts.query, keep_blank_values=True)

    def with_query(**extra: str) -> str:
        q = {k: v[-1] for k, v in query.items()}
        q.update(extra)
        return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(q)))

    if host == "dropbox.com" or host.endswith(".dropbox.com"):
        return with_query(dl="1")
    if host in ("drive.google.com", "docs.google.com"):
        m = re.search(r"/file/d/([\w-]+)", parts.path)
        file_id = m.group(1) if m else (query.get("id") or [None])[-1]
        if not file_id:
            raise UploadError("This Google Drive link doesn't point to a single file: share the archive itself.")
        return f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t"
    if host.endswith("sharepoint.com") or host.endswith("onedrive.live.com"):
        return with_query(download="1")
    return url.strip()


# -- the SSRF guard ------------------------------------------------------

def _denied_nets() -> list[ipaddress._BaseNetwork]:
    nets = []
    for text in os.environ.get("ECOSIM_LINK_DENY_NETS", "").split(","):
        if text.strip():
            nets.append(ipaddress.ip_network(text.strip(), strict=False))
    return nets


def check_address(ip: str) -> None:
    addr = ipaddress.ip_address(ip.split("%")[0])
    if not addr.is_global or any(addr in net for net in _denied_nets()):
        raise UploadError("Links to addresses inside the institute's network aren't allowed.")


def _checked(conn: http.client.HTTPConnection) -> None:
    check_address(conn.sock.getpeername()[0])


class _GuardedHTTP(http.client.HTTPConnection):
    def connect(self):
        super().connect()
        _checked(self)


class _GuardedHTTPS(http.client.HTTPSConnection):
    def connect(self):
        super().connect()  # TCP + TLS; the address is checked before a byte of the request is sent
        _checked(self)


class _HTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_GuardedHTTP, req)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_GuardedHTTPS, req, context=self._context)


class _Redirects(urllib.request.HTTPRedirectHandler):
    max_redirections = 10

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urllib.parse.urlsplit(newurl)
        if parts.scheme not in ("http", "https") or parts.port not in (None, 80, 443):
            raise UploadError("The link redirects somewhere that isn't allowed.")
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and req.has_header("Range"):
            new.add_header("Range", req.get_header("Range"))  # urllib drops it on a redirect
        return new


def _opener() -> urllib.request.OpenerDirector:
    opener = urllib.request.OpenerDirector()
    # No proxy, ftp or file handlers: only the guarded http(s) ones.
    for handler in (_HTTPHandler(), _HTTPSHandler(), _Redirects(), urllib.request.HTTPDefaultErrorHandler(),
                    urllib.request.HTTPErrorProcessor(), urllib.request.UnknownHandler()):
        opener.add_handler(handler)
    return opener


# -- downloading ---------------------------------------------------------

def _total_from(resp, offset: int) -> int | None:
    content_range = resp.headers.get("Content-Range", "")
    m = re.match(r"bytes \d+-\d+/(\d+)", content_range)
    if m:
        return int(m.group(1))
    length = resp.headers.get("Content-Length")
    return offset + int(length) if length and length.isdigit() else None


def _filename_from(resp) -> str | None:
    disposition = resp.headers.get("Content-Disposition", "")
    m = re.search(r"filename\*=UTF-8''([^;]+)", disposition) or re.search(r'filename="?([^";]+)"?', disposition)
    return urllib.parse.unquote(m.group(1)).strip() if m else None


def _download_once(upload: Upload, cancel: threading.Event) -> bool:
    """One connection; True when the whole file is here."""
    path = store.data_path(upload.id)
    offset = path.stat().st_size
    if upload.size is not None and offset >= upload.size:
        return True
    req = urllib.request.Request(direct_link(upload.url or ""), headers={"User-Agent": _USER_AGENT})
    if offset:
        req.add_header("Range", f"bytes={offset}-")
    try:
        resp = _opener().open(req, timeout=_TIMEOUT)
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and upload.size is not None and offset >= upload.size:
            return True
        if exc.code in (401, 403, 404, 410):
            raise UploadError(
                f"The link answered {exc.code}: it has expired, or it isn't shared publicly "
                "(anyone with the link must be able to download it)."
            ) from exc
        raise
    with resp:
        if "text/html" in resp.headers.get("Content-Type", ""):
            raise UploadError(
                "The link opens a web page, not the file: share the archive itself, with "
                "\"anyone with the link\" access, or give its direct download link."
            )
        if offset and resp.status != 206:
            offset = 0  # the server can't resume: start over
            path.write_bytes(b"")
        total = _total_from(resp, offset)
        if total is not None:
            if total > store.max_bytes():
                raise UploadError(f"The file is larger than the {store.max_bytes() / 1024**3:.0f} GB allowed for one upload.")
            if upload.size != total:
                upload.size = total
                if total - offset + RESERVE_BYTES > store.free_bytes(path.parent):
                    raise UploadError("There isn't enough free space on the server for this file -- ask the administrator.")
                store.save(upload)
        if not offset and (name := _filename_from(resp)) and upload.filename != name:
            upload.filename = name
            store.save(upload)
        last_save = time.monotonic()
        with open(path, "ab") as out:
            while chunk := resp.read(_CHUNK):
                if cancel.is_set():
                    return False
                out.write(chunk)
                if time.monotonic() - last_save > 5:
                    last_save = time.monotonic()
                    out.flush()
                    if store.free_bytes(path.parent) < RESERVE_BYTES:
                        raise UploadError("The server ran out of free space -- ask the administrator.")
                    store.save(upload)  # its updated_at shows the download is alive
    received = path.stat().st_size
    if upload.size is None:
        upload.size = received  # no length given: the end of the stream is the end of the file
        return True
    return received >= upload.size


def run(upload: Upload) -> None:
    cancel = _cancel.setdefault(upload.id, threading.Event())
    cancel.clear()
    upload.status, upload.error = "downloading", None
    store.save(upload)
    failures = 0
    try:
        while True:
            before = store.data_path(upload.id).stat().st_size
            try:
                if _download_once(upload, cancel):
                    break
                if cancel.is_set():
                    upload.status, upload.error = "paused", None
                    store.save(upload)
                    return
            except UploadError:
                raise
            except (OSError, http.client.HTTPException, urllib.error.URLError) as exc:
                progressed = store.data_path(upload.id).stat().st_size > before
                failures = 0 if progressed else failures + 1
                if failures >= _MAX_FAILURES:
                    upload.status = "paused"
                    upload.error = f"The connection kept failing ({exc}): resume it when the link works again."
                    store.save(upload)
                    return
                upload.error = f"Connection dropped ({exc}), retrying…"
                store.save(upload)
                if cancel.wait(_RETRY_DELAYS[min(failures, len(_RETRY_DELAYS) - 1)]):
                    upload.status, upload.error = "paused", None
                    store.save(upload)
                    return
    except UploadError as exc:
        upload.status, upload.error = "failed", str(exc)
        store.save(upload)
        return
    except Exception as exc:  # noqa: BLE001 -- reported on the upload, never lost in a thread
        upload.status, upload.error = "failed", f"Download failed: {exc}"
        store.save(upload)
        return
    finally:
        _cancel.pop(upload.id, None)
    extract.extract(upload)


def start(upload: Upload) -> None:
    threading.Thread(target=run, args=(upload,), daemon=True, name=f"download-{upload.id}").start()


def pause(upload_id: str) -> bool:
    event = _cancel.get(upload_id)
    if event is None:
        return False
    event.set()
    return True


def is_running(upload_id: str) -> bool:
    return upload_id in _cancel


def resolve_check(url: str) -> None:
    """Early, friendly refusal of a link to an internal host (the real check
    is on every connection, see _checked)."""
    host = urllib.parse.urlsplit(direct_link(url)).hostname or ""
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise UploadError(f"The link's server ({host}) can't be found.") from exc
    for info in infos:
        check_address(info[4][0])
