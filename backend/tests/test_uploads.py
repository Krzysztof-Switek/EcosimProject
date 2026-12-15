"""Getting data onto the server (ecosim/uploads/, api/routers/uploads.py):
resumable tus uploads, imports from a link, safe unpacking."""

from __future__ import annotations

import base64
import io
import tarfile
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from ecosim.core import auth, folders
from ecosim.uploads import fetch, store
from ecosim.uploads.store import UploadError

PW = "0123456789ab"
TUS = {"Tus-Resumable": "1.0.0"}


@pytest.fixture
def server(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv("ECOSIM_BROWSE_ROOT", str(root))
    for name, role in [("admin", "admin"), ("sweden", "tester")]:
        auth.set_user(name, PW, role)
    folders.ensure_folders(list(auth.load_config().accounts))
    from ecosim.api.app import create_app

    with TestClient(create_app()) as client:
        yield client, root
    auth.clear_failures("testclient")


def _as(client, user):
    assert client.post("/auth/login", json={"username": user, "password": PW}).status_code == 200


def _zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _meta(**kv: str) -> str:
    return ",".join(f"{k} {base64.b64encode(v.encode()).decode()}" for k, v in kv.items())


def _wait(client, upload_id, statuses=("done", "failed")):
    for _ in range(200):
        (u,) = [u for u in client.get("/uploads").json()["uploads"] if u["id"] == upload_id]
        if u["status"] in statuses:
            return u
        time.sleep(0.05)
    raise AssertionError(f"still {u['status']}")


def _create(client, body: bytes, filename="run.zip", name=""):
    resp = client.post("/uploads/tus/", headers={**TUS, "Upload-Length": str(len(body)),
                                                 "Upload-Metadata": _meta(filename=filename, name=name)})
    assert resp.status_code == 201, resp.text
    return resp.headers["Location"]


def _patch(client, upload_id, offset, chunk):
    return client.patch(f"/uploads/tus/{upload_id}", content=chunk, headers={
        **TUS, "Upload-Offset": str(offset), "Content-Type": "application/offset+octet-stream"})


def test_resumable_upload_lands_in_the_testers_folder(server):
    client, root = server
    _as(client, "sweden")
    body = _zip({"JRC_model_output/Sample_1/biomass_annual.csv": b"x" * 5000, "JRC_model_output/RunInfo.txt": b"run"})
    upload_id = _create(client, body)
    assert _patch(client, upload_id, 0, body[:1000]).headers["Upload-Offset"] == "1000"
    # the connection dropped: the client asks where to go on
    head = client.head(f"/uploads/tus/{upload_id}", headers=TUS)
    assert head.headers["Upload-Offset"] == "1000" and head.headers["Upload-Length"] == str(len(body))
    assert _patch(client, upload_id, 0, body).status_code == 409  # wrong offset: refused, nothing written
    assert _patch(client, upload_id, 1000, body[1000:]).status_code == 204
    u = _wait(client, upload_id)
    assert u["status"] == "done", u["error"]
    # the archive's single folder became the data folder (no folder in a folder)
    target = root / "users" / "sweden" / "run"
    assert u["folder"] == str(target)
    assert (target / "Sample_1" / "biomass_annual.csv").stat().st_size == 5000
    assert not store.data_path(upload_id).exists()  # the archive is gone, the record stays
    # and it can be chosen as a data source right away
    assert client.get("/admin/browse", params={"path": str(target)}).status_code == 200


def test_unsafe_or_foreign_archives_fail_and_leave_nothing(server):
    client, root = server
    _as(client, "sweden")
    bad = _zip({"ok.csv": b"1", "../../evil.csv": b"2"})
    _patch(client, uid := _create(client, bad), 0, bad)
    u = _wait(client, uid)
    assert u["status"] == "failed" and "unsafe path" in u["error"]
    assert not (root / "evil.csv").exists() and not (root / "users" / "evil.csv").exists()
    assert list((root / "users" / "sweden").iterdir()) == []  # no half-unpacked folder either
    seven = b"7z\xbc\xaf\x27\x1c" + b"0" * 100
    _patch(client, uid := _create(client, seven, "run.7z"), 0, seven)
    assert "in 7-Zip choose the zip format" in _wait(client, uid)["error"]


def test_tar_gz_and_folder_name(server):
    client, root = server
    _as(client, "admin")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name in ("a/x.csv", "b/y.csv"):
            info = tarfile.TarInfo(name)
            info.size = 3
            tf.addfile(info, io.BytesIO(b"abc"))
    body = buf.getvalue()
    _patch(client, uid := _create(client, body, "whatever.tar.gz", name="FuMa SSP1 / input"), 0, body)
    u = _wait(client, uid)
    assert u["status"] == "done", u["error"]
    target = root / "shared" / "FuMa SSP1 _ input"  # an administrator's go to the shared folder
    assert (target / "a" / "x.csv").read_bytes() == b"abc" and (target / "b" / "y.csv").exists()


def test_each_account_sees_only_its_own_uploads(server):
    client, _ = server
    _as(client, "admin")
    uid = _create(client, b"12345")
    _as(client, "sweden")
    assert client.get("/uploads").json()["uploads"] == []
    assert client.head(f"/uploads/tus/{uid}", headers=TUS).status_code == 404
    assert client.delete(f"/uploads/{uid}").status_code == 404
    _as(client, "admin")
    assert client.delete(f"/uploads/{uid}").status_code == 200


def test_too_large_is_refused_up_front(server, monkeypatch):
    client, _ = server
    _as(client, "sweden")
    monkeypatch.setenv("ECOSIM_UPLOAD_MAX_GB", "0.000001")
    resp = client.post("/uploads/tus/", headers={**TUS, "Upload-Length": "5000"})
    assert resp.status_code == 413 and "split the data" in resp.json()["detail"]


# -- links ---------------------------------------------------------------

def test_share_links_become_download_links():
    assert fetch.direct_link("https://www.dropbox.com/scl/fi/abc/run.zip?rlkey=k&dl=0").endswith("rlkey=k&dl=1")
    assert fetch.direct_link("https://drive.google.com/file/d/1AbC-x_y/view?usp=sharing") == (
        "https://drive.usercontent.google.com/download?id=1AbC-x_y&export=download&confirm=t")
    assert "download=1" in fetch.direct_link("https://slu-my.sharepoint.com/:u:/g/personal/x/EaBc?e=1")
    assert fetch.direct_link("https://filesender.sunet.se/download.php?token=t") == "https://filesender.sunet.se/download.php?token=t"
    for bad in ("file:///etc/passwd", "ftp://x/y.zip", "https://example.org:8443/x.zip"):
        with pytest.raises(UploadError):
            fetch.direct_link(bad)


def test_internal_addresses_are_refused(monkeypatch):
    for ip in ("127.0.0.1", "10.1.2.3", "192.168.0.5", "169.254.169.254", "::1", "fd00::1"):
        with pytest.raises(UploadError, match="inside the institute"):
            fetch.check_address(ip)
    fetch.check_address("162.125.72.18")
    monkeypatch.setenv("ECOSIM_LINK_DENY_NETS", "153.19.105.0/24")
    with pytest.raises(UploadError):
        fetch.check_address("153.19.105.85")


def test_link_to_the_server_itself_is_refused(server):
    client, _ = server
    _as(client, "sweden")
    resp = client.post("/uploads/link", json={"url": "http://localhost/x.zip"})
    assert resp.status_code == 422 and "inside the institute" in resp.json()["detail"]


class _Flaky(BaseHTTPRequestHandler):
    """Serves one file with Range support; the first response is cut off."""

    body = b""
    calls: list[str | None] = []

    def do_GET(self):  # noqa: N802
        rng = self.headers.get("Range")
        type(self).calls.append(rng)
        start = int(rng.split("=")[1].rstrip("-")) if rng else 0
        part = self.body[start:]
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Length", str(len(part)))
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{len(self.body) - 1}/{len(self.body)}")
        self.send_header("Content-Disposition", 'attachment; filename="JRC_output.zip"')
        self.end_headers()
        if len(type(self).calls) == 1:
            self.wfile.write(part[: len(part) // 2])  # ...and the connection drops
            self.wfile.flush()
            self.connection.close()
            return
        self.wfile.write(part)

    def log_message(self, *args):
        pass


def test_link_download_resumes_after_a_dropped_connection(server, monkeypatch):
    client, root = server
    _as(client, "sweden")
    _Flaky.body = _zip({f"out/f{i}.csv": bytes([i]) * 20000 for i in range(5)})
    _Flaky.calls = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Flaky)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setattr(fetch, "check_address", lambda ip: None)  # the test server is local
    monkeypatch.setattr(fetch, "_RETRY_DELAYS", (0,))
    try:
        resp = client.post("/uploads/link", json={"url": f"http://127.0.0.1:{httpd.server_port}/x"})
        # non-standard port refused...
        assert resp.status_code == 422
        monkeypatch.setattr(fetch, "direct_link", lambda url: url)
        resp = client.post("/uploads/link", json={"url": f"http://127.0.0.1:{httpd.server_port}/x"})
        assert resp.status_code == 200, resp.text
        u = _wait(client, resp.json()["id"])
    finally:
        httpd.shutdown()
    assert u["status"] == "done", u["error"]
    assert _Flaky.calls[0] is None and _Flaky.calls[1].startswith("bytes=")  # went on from where it stopped
    assert u["filename"] == "JRC_output.zip"
    target = root / "users" / "sweden" / "x"
    assert sorted(p.name for p in target.iterdir()) == [f"f{i}.csv" for i in range(5)]
    assert (target / "f3.csv").read_bytes() == bytes([3]) * 20000
