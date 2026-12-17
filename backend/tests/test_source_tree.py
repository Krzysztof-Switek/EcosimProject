"""Read-only folder listing of a data source (ingestion/source_tree.py)."""

from __future__ import annotations

import pytest

from ecosim.ingestion.source_tree import TreePathError, list_folder


def _touch(p, text="x"):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def test_groups_files_by_pattern_and_says_how_the_app_treats_them(tmp_path):
    space = tmp_path / "Sample_00001" / "SSP1_A002"
    for g in ("Grey seal", "AdCod_3"):
        for step in ("00001", "00013"):
            _touch(space / "asc" / f"EcospaceMapBiomass-{g}-{step}.asc")
    for ind in ("Total B", "Demersal - Pelagic B"):
        for step in ("0012", "0024"):
            _touch(space / f"biodiv_ind_{ind}-{step}.asc")
    _touch(space / "biodiv_ind_Ecospace12.csv")
    _touch(space / "biodiv_ind_Ecospace24.csv")
    _touch(space / "csv" / "EcospaceMapBiomass-Grey seal.csv")

    top = list_folder(tmp_path)
    assert top["path"] == "" and top["parent"] is None
    assert top["folders"] == [{"name": "Sample_00001", "files": 0, "folders": 1}]

    run = list_folder(tmp_path, "Sample_00001/SSP1_A002")
    assert run["parent"] == "Sample_00001"
    assert {f["name"] for f in run["folders"]} == {"asc", "csv"}
    g = {x["pattern"]: x for x in run["groups"]}
    eco = g["biodiv_ind_<indicator>-<step>.asc"]
    assert (eco["count"], eco["names"], eco["step_min"], eco["step_max"]) == (4, 2, 12, 24)
    assert eco["in_app"] == "Map: indexed (Spatial)"
    assert g["biodiv_ind_Ecospace<n>.csv"]["in_app"].startswith("Skipped")

    maps = {x["pattern"]: x for x in list_folder(tmp_path, "Sample_00001/SSP1_A002/asc")["groups"]}
    bio = maps["EcospaceMapBiomass-<name>-<step>.asc"]
    assert (bio["count"], bio["names"], bio["steps"]) == (4, 2, 2)
    dup = list_folder(tmp_path, "Sample_00001/SSP1_A002/csv")["groups"][0]
    assert dup["pattern"] == "EcospaceMapBiomass-Grey seal.csv" and dup["in_app"].startswith("Skipped")


def test_never_leaves_the_source_folder(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "secret").mkdir()
    with pytest.raises(TreePathError):
        list_folder(tmp_path / "src", "../secret")
    with pytest.raises(TreePathError):
        list_folder(tmp_path / "src", "missing")
