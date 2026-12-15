"""Reference areas: region packs in the profile, their layers on the active
data's grid, and areas (region combinations / drawn polygons) as cells."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from ecosim.core import folders
from ecosim.regions import store
from ecosim.regions.datagrid import scenario_grid
from ecosim.regions.masks import AreaError, area_summary
from ecosim.uploads.store import folder_name

router = APIRouter(prefix="/regions", tags=["regions"])

_LAYER_FIELDS = ("id", "pack_id", "key", "kind", "title", "category", "grid", "crs", "classes", "details")


def _public(layer: dict) -> dict:
    return {k: layer.get(k) for k in _LAYER_FIELDS}


def _pack_out(pack: dict) -> dict:
    return {
        "id": pack["id"],
        "name": pack["name"],
        "source_path": pack["source_path"],
        "imported_at": pack["imported_at"],
        "warnings": pack.get("warnings", []),
        "layers": [_public(layer) for layer in pack["layers"]],
    }


@router.get("/packs")
def packs() -> list[dict]:
    return [_pack_out(p) for p in store.list_packs()]


class PackIn(BaseModel):
    path: str
    name: str | None = None


@router.post("/packs")
def import_pack(body: PackIn) -> dict:
    """Copy a folder or .zip of region maps into the profile (replaces an
    earlier import of the same path). Takes a few seconds: every map is read
    and its outlines traced."""
    if folders.looks_like_local_path(body.path):
        raise HTTPException(status_code=422, detail=folders.LOCAL_PATH_MESSAGE)
    path = Path(body.path).resolve()
    if folders.is_container(path):
        raise HTTPException(
            status_code=422,
            detail="This folder holds all the data on the server: choose the folder or .zip with the region maps.",
        )
    root = os.environ.get("ECOSIM_BROWSE_ROOT")  # same limit as GET /admin/browse
    if root:
        try:
            path.relative_to(Path(root).resolve())
        except ValueError:
            raise HTTPException(status_code=403, detail="Path is outside the allowed browse root") from None
    try:
        return _pack_out(store.import_pack(path, body.name))
    except store.RegionPackError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


# Region packs are small (the ICES and management ones: under 1 MB).
_MAX_UPLOAD = 100 * 1024 * 1024


@router.post("/packs/upload")
async def upload_pack(request: Request, name: str = "", filename: str = "areas.zip") -> dict:
    """A pack from the user's own computer: the browser sends one .zip (loose
    .asc/.prj/.csv files are zipped by the browser first). It's kept -- on a
    server in the shared data folder, else in the profile -- so "Reload"
    works and sending it again under the same name replaces the pack."""
    label = folder_name(name, filename)
    target = store.uploaded_pack_path(label)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".part")
    size = 0
    with open(tmp, "wb") as out:
        async for chunk in request.stream():
            size += len(chunk)
            if size > _MAX_UPLOAD:
                out.close()
                tmp.unlink(missing_ok=True)
                raise HTTPException(413, "Region maps are larger than 100 MB: that isn't a region pack.")
            out.write(chunk)
    if size == 0:
        tmp.unlink(missing_ok=True)
        raise HTTPException(422, "The file is empty.")
    previous = target.with_name(target.name + ".previous")
    had_previous = target.exists()
    if had_previous:
        os.replace(target, previous)
    os.replace(tmp, target)
    try:
        pack = await run_in_threadpool(store.import_pack, target, name.strip() or label)
    except store.RegionPackError as exc:
        # Keep what worked before: a bad file never replaces a good pack.
        target.unlink(missing_ok=True)
        if had_previous:
            os.replace(previous, target)
        raise HTTPException(422, str(exc)) from exc
    previous.unlink(missing_ok=True)
    return _pack_out(pack)


@router.delete("/packs/{pack_id}")
def remove_pack(pack_id: str) -> dict:
    if not store.remove_pack(pack_id):
        raise HTTPException(status_code=404, detail="No such region pack.")
    return {"removed": pack_id}


@router.get("/layers")
def layers(scenario: str | None = None, domain: str = "output") -> dict:
    """Without ``scenario``: every layer. With it: the layers on that
    scenario's grid, plus how the grid was matched (``grid.status``)."""
    if scenario is None:
        return {"grid": None, "layers": [_public(layer) for layer in store.list_layers()]}
    data_grid = scenario_grid(scenario, domain)
    return {"grid": data_grid.to_dict(), "layers": [_public(layer) for layer in data_grid.layers]}


@router.get("/layers/{layer_id}/outlines")
def outlines(layer_id: str) -> dict:
    layer = store.get_layer(layer_id)
    if layer is None:
        raise HTTPException(status_code=404, detail="No such region layer.")
    return store.layer_outlines(layer)


class AreaIn(BaseModel):
    scenario: str
    domain: str = "output"
    area: dict
    # Also return the area's cells as lon/lat polygons (to draw / clip a map).
    outline: bool = False


@router.post("/area/summary")
def summary(body: AreaIn) -> dict:
    """How many cells (and km²) an area covers on the scenario's grid."""
    data_grid = scenario_grid(body.scenario, body.domain)
    ctx = data_grid.context()
    if ctx is None:
        raise HTTPException(status_code=422, detail=data_grid.message or "The model's grid is unknown.")
    try:
        return {**area_summary(body.area, ctx, outline=body.outline), "grid": data_grid.to_dict()}
    except AreaError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
