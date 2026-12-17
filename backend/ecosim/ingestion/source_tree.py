"""Read-only look inside a data source's folder, one level at a time -- for
checking what is really on the server before running an analysis.

Thousands of files in one EwE folder follow a handful of name patterns
(``EcospaceMapBiomass-<group>-<step>.asc`` x 1,995 ...), so files are grouped
by pattern, with how many names and which steps each group holds. Where the
app's handling of a group is certain (a map it indexes, a known duplicate it
skips) that is said too; otherwise nothing is claimed.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from ecosim.ingestion.parsers.asc_grid import parse_output_filename

# "biodiv_ind_<indicator>-<step>.asc": the indicator itself may hold " - ".
_ECOIND_RE = re.compile(r"^(biodiv_ind_)(.+)-(\d+)\.(\w+)$", re.IGNORECASE)
# "<Prefix>-<name>-<step>.<ext>", e.g. EcospaceMapBiomass-Grey seal-00013.asc
_PREFIX_NAME_STEP_RE = re.compile(r"^([A-Za-z]+)-(.+)-(\d+)\.(\w+)$")
# "<stem><number>.<ext>", e.g. biodiv_ind_Ecospace120.csv
_TRAILING_NUMBER_RE = re.compile(r"^(.*?)(\d+)\.(\w+)$")
_ECOIND_TABLE_RE = re.compile(r"^biodiv_ind_Ecospace\d+\.csv$", re.IGNORECASE)

MAX_GROUPS = 500


class TreePathError(ValueError):
    """The asked path is not a folder inside the source."""


@dataclass
class _Group:
    pattern: str
    count: int = 0
    size: int = 0
    names: set[str] = field(default_factory=set)
    steps: set[int] = field(default_factory=set)
    example: str = ""


def _group_key(name: str) -> tuple[str, str | None, int | None]:
    """(pattern, varying name, step) of one file name."""
    m = _ECOIND_RE.match(name)
    if m:
        return f"{m.group(1)}<indicator>-<step>.{m.group(4)}", m.group(2), int(m.group(3))
    m = _PREFIX_NAME_STEP_RE.match(name)
    if m:
        return f"{m.group(1)}-<name>-<step>.{m.group(4)}", m.group(2), int(m.group(3))
    m = _TRAILING_NUMBER_RE.match(name)
    if m and m.group(1):
        return f"{m.group(1)}<n>.{m.group(3)}", None, int(m.group(2))
    return name, None, None


def _in_app(pattern: str, example: str, folder: str) -> str | None:
    """How the app treats files like ``example``, where that is certain."""
    low = example.lower()
    if low.endswith(".asc"):
        if parse_output_filename(example, start_year=2000) is not None:
            return "Map: indexed (Spatial)"
        return "Map: name not recognised, not loaded"
    if _ECOIND_TABLE_RE.match(example):
        return "Skipped: same data as the ECOIND .asc maps"
    if folder.lower() == "csv" and low.startswith("ecospacemap") and low.endswith(".csv"):
        return "Skipped: same data as the .asc maps"
    if low.endswith(".prj"):
        return "Projection file, not used"
    if example == "Ecospace RunInfo.txt":
        return "Run info: model, scenario, start year, CRS"
    return None


def list_folder(root: Path, rel: str = "") -> dict:
    """One folder of a source: its subfolders (with direct file/folder counts)
    and its files grouped by name pattern. ``rel`` is relative to ``root``."""
    root = root.resolve()
    target = (root / rel).resolve() if rel else root
    try:
        rel_path = target.relative_to(root)
    except ValueError:
        raise TreePathError("That folder is outside this data source.") from None
    if not target.is_dir():
        raise TreePathError("Not a folder in this data source.")

    folders: list[dict] = []
    groups: dict[str, _Group] = {}
    n_files = 0
    size = 0
    with os.scandir(target) as it:
        entries = sorted(it, key=lambda e: e.name.lower())
    for entry in entries:
        if entry.name.startswith("."):
            continue
        if entry.is_dir(follow_symlinks=False):
            sub_files = sub_dirs = 0
            try:
                with os.scandir(entry.path) as sub:
                    for s in sub:
                        if s.name.startswith("."):
                            continue
                        if s.is_dir(follow_symlinks=False):
                            sub_dirs += 1
                        else:
                            sub_files += 1
            except OSError:
                pass
            folders.append({"name": entry.name, "files": sub_files, "folders": sub_dirs})
        elif entry.is_file(follow_symlinks=False):
            n_files += 1
            try:
                fsize = entry.stat(follow_symlinks=False).st_size
            except OSError:
                fsize = 0
            size += fsize
            pattern, name, step = _group_key(entry.name)
            g = groups.get(pattern)
            if g is None:
                g = groups[pattern] = _Group(pattern=pattern, example=entry.name)
            g.count += 1
            g.size += fsize
            if name is not None:
                g.names.add(name)
            if step is not None:
                g.steps.add(step)

    out_groups = []
    for g in sorted(groups.values(), key=lambda g: g.pattern.lower())[:MAX_GROUPS]:
        out_groups.append({
            "pattern": g.pattern if g.count > 1 else g.example,
            "count": g.count,
            "size": g.size,
            "names": len(g.names),
            "name_examples": sorted(g.names)[:5],
            "steps": len(g.steps),
            "step_min": min(g.steps) if g.steps else None,
            "step_max": max(g.steps) if g.steps else None,
            "example": g.example,
            "in_app": _in_app(g.pattern, g.example, target.name),
        })
    rel_str = "" if str(rel_path) == "." else rel_path.as_posix()
    parent = None if not rel_str else ("" if "/" not in rel_str else rel_str.rsplit("/", 1)[0])
    return {
        "path": rel_str,
        "parent": parent,
        "folders": folders,
        "groups": out_groups,
        "groups_truncated": len(groups) > MAX_GROUPS,
        "files": n_files,
        "size": size,
    }
