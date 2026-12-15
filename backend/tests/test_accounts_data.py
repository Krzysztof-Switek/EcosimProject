"""Per-account data (core/workspace.py profiles, core/folders.py, the sources
API's shared/own rules): the administrators' data is shared, everyone else
works in a profile of their own."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from ecosim.core import auth, folders
from ecosim.core.workspace import SHARED_PROFILE_ID, get_workspace_registry, use_profile
from ecosim.ingestion.activation import remove_source_and_rebuild

PW = "0123456789ab"


@pytest.fixture
def server(tmp_path, monkeypatch):
    """Signing in on, a data root with its folders, three accounts, one shared source."""
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv("ECOSIM_BROWSE_ROOT", str(root))
    for name, role in [("admin", "admin"), ("Maciek", "superuser"), ("sweden", "tester")]:
        auth.set_user(name, PW, role)
    folders.ensure_folders(list(auth.load_config().accounts))
    (root / "shared" / "model").mkdir()
    with use_profile(SHARED_PROFILE_ID):
        shared = get_workspace_registry().add_source("Baltic", root / "shared" / "model", "output")
    from ecosim.api.app import create_app

    with TestClient(create_app()) as client:
        yield client, root, shared
    auth.clear_failures("testclient")


def _as(client, user):
    assert client.post("/auth/login", json={"username": user, "password": PW}).status_code == 200


def test_folders_for_every_account_but_admins(server):
    _, root, _ = server
    assert (root / "shared").is_dir() and (root / "users" / "sweden").is_dir()
    assert (root / "users" / "Maciek").is_dir() and not (root / "users" / "admin").exists()
    assert folders.ensure_folders(list(auth.load_config().accounts)) == []  # again: nothing to do


def test_user_names_are_folder_names():
    for bad in ["Maciek Kowalski", "../x", "Łukasz", ""]:
        with pytest.raises(ValueError, match="User name"):
            auth.set_user(bad, PW, "admin")


def test_shared_data_seen_by_all_changed_by_admins_only(server):
    client, _, shared = server
    _as(client, "sweden")
    (row,) = client.get("/admin/sources").json()
    assert row["id"] == shared.id and row["shared"] is True
    assert client.delete(f"/admin/sources/{shared.id}").status_code == 403
    assert client.put(f"/admin/sources/{shared.id}/map-crs", json={"map_crs": None}).status_code == 403
    assert client.post(f"/admin/sources/{shared.id}/rescan").status_code == 403
    assert client.delete("/regions/packs/x").status_code == 403
    _as(client, "admin")
    (row,) = client.get("/admin/sources").json()
    assert row["shared"] is False  # the admin's own
    assert client.put(f"/admin/sources/{shared.id}/map-crs", json={"map_crs": None}).status_code == 200


def test_a_tester_browses_and_adds_from_its_own_folder_only(server):
    client, root, _ = server
    _as(client, "sweden")
    out = client.get("/admin/browse").json()
    assert out["path"] == str(root / "users" / "sweden") and out["parent"] is None
    assert client.get("/admin/browse", params={"path": str(root)}).status_code == 403
    body = {"name": "x", "path": str(root / "shared" / "model"), "kind": "output"}
    assert client.post("/admin/sources", json=body).status_code == 403
    own = {"name": "x", "path": str(root / "users" / "sweden"), "kind": "output"}
    assert client.post("/admin/sources", json=own).status_code == 422  # allowed; just not model data


def test_a_superuser_browses_every_folder(server):
    client, root, _ = server
    _as(client, "Maciek")
    names = [e["name"] for e in client.get("/admin/browse").json()["entries"]]
    assert names == ["shared", "users"]
    assert client.get("/admin/browse", params={"path": str(root / "users" / "sweden")}).status_code == 200


def test_saved_areas_are_per_account(server):
    client, _, _ = server
    area = {"id": "a", "name": "Mine", "area": {"groups": []}}
    _as(client, "sweden")
    assert client.put("/areas", json={"areas": [area], "selected": []}).status_code == 200
    _as(client, "Maciek")
    assert client.get("/areas").json()["areas"] == []
    _as(client, "sweden")
    assert [a["name"] for a in client.get("/areas").json()["areas"]] == ["Mine"]


def test_removing_shared_data_lets_go_of_it_everywhere(server):
    _, _, shared = server
    with use_profile("user-sweden"):
        mine = get_workspace_registry()
        mine.set_active(shared.id)
        assert mine.active("output").shared and mine.active_ids() == {shared.id}
    with use_profile(SHARED_PROFILE_ID):
        remove_source_and_rebuild(get_workspace_registry(), shared.id)
    with use_profile("user-sweden"):
        assert get_workspace_registry().active_ids() == set()


def test_containers_and_local_paths_are_refused_with_a_reason(server, monkeypatch):
    """What a tester did on the server: typed a path on their own computer,
    then registered the top data folder (everyone's data at once)."""
    client, root, _ = server
    monkeypatch.setattr(folders, "_SERVER_ON_WINDOWS", False)
    _as(client, "admin")
    local = r"C:\SLU_MTT\Output\JRC_model_output"
    for resp in (
        client.get("/admin/browse", params={"path": local}),
        client.post("/admin/sources", json={"name": "x", "path": local, "kind": "output"}),
        client.post("/regions/packs", json={"path": local}),
    ):
        assert resp.status_code == 422 and "can't read folders on your computer" in resp.json()["detail"]
    monkeypatch.setattr(folders, "_SERVER_ON_WINDOWS", True)  # this test's data root is on C:\\ itself
    for top in (root, root / "shared", root / "users"):
        resp = client.post("/admin/sources", json={"name": local, "path": str(top), "kind": "output"})
        assert resp.status_code == 422 and "only holds other folders" in resp.json()["detail"]
        assert client.post("/regions/packs", json={"path": str(top)}).status_code == 422
