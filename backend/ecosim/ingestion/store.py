"""Write canonical tidy frames to the partitioned Parquet store.

Layout: ``timeseries/scenario=<s>/domain=<d>/variable=<v>/freq=<f>/part.parquet``.
Each dataset is one file so re-ingesting a scenario only rewrites its slices
(and queries open few files: thousands of small ones made each query ~30x
slower). A scenario too big to hold in memory at once (Monte Carlo) is
appended to its files in row groups instead (``DatasetWriters``).
"""

from __future__ import annotations

import os
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from ecosim.core.schema import TIMESERIES_ARROW_SCHEMA, TIMESERIES_COLUMNS


def _coerce(df: pd.DataFrame) -> pd.DataFrame:
    df = df.reindex(columns=TIMESERIES_COLUMNS).copy()
    for col in ("year", "month", "group_id", "fleet_id", "partner_id"):
        df[col] = df[col].astype("Int32")
    df["value"] = pd.to_numeric(df["value"], errors="coerce").astype("float64")
    for col in ("model", "model_name", "scenario", "domain", "variable", "freq", "date",
                "group_name", "fleet_name", "partner_name", "unit", "run_id"):
        df[col] = df[col].astype("string")
    return df


def _slice_dir(df: pd.DataFrame, timeseries_dir: Path) -> Path:
    row = df.iloc[0]
    return (
        timeseries_dir
        / f"scenario={row['scenario']}" / f"domain={row['domain']}"
        / f"variable={row['variable']}" / f"freq={row['freq']}"
    )


def _drop_stale_parts(out_dir: Path) -> None:
    # part-0001.parquet...: written by a 2026-12-12 build that split big datasets into files
    for stale in out_dir.glob("part-*.parquet"):
        stale.unlink()


def write_dataset(df: pd.DataFrame, timeseries_dir: Path) -> Path:
    """Write a single (scenario, domain, variable, freq) slice; return its path."""
    if df.empty:
        raise ValueError("Refusing to write an empty dataset")
    df = _coerce(df)
    out_dir = _slice_dir(df, timeseries_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pandas(df, schema=TIMESERIES_ARROW_SCHEMA, preserve_index=False)
    _drop_stale_parts(out_dir)
    out_path = out_dir / "part.parquet"
    pq.write_table(table, out_path)
    return out_path


class DatasetWriters:
    """One scenario's slices written in several goes: each slice's file stays
    open and every go appends a row group to it, so a scenario never has to
    be in memory whole. ``close()`` puts the files in place; ``abort()``
    drops them (a failed scan leaves the previous files alone)."""

    def __init__(self, timeseries_dir: Path) -> None:
        self._dir = timeseries_dir
        self._open: dict[Path, pq.ParquetWriter] = {}

    def write(self, df: pd.DataFrame) -> bool:
        """Append ``df`` (one slice) to its file; True if the slice is new."""
        if df.empty:
            raise ValueError("Refusing to write an empty dataset")
        df = _coerce(df)
        out_dir = _slice_dir(df, self._dir)
        writer = self._open.get(out_dir)
        new = writer is None
        if new:
            out_dir.mkdir(parents=True, exist_ok=True)
            writer = pq.ParquetWriter(out_dir / "part.parquet.tmp", TIMESERIES_ARROW_SCHEMA)
            self._open[out_dir] = writer
        writer.write_table(pa.Table.from_pandas(df, schema=TIMESERIES_ARROW_SCHEMA, preserve_index=False))
        return new

    def close(self) -> None:
        for out_dir, writer in self._open.items():
            writer.close()
            _drop_stale_parts(out_dir)
            os.replace(out_dir / "part.parquet.tmp", out_dir / "part.parquet")
        self._open.clear()

    def abort(self) -> None:
        for out_dir, writer in self._open.items():
            writer.close()
            (out_dir / "part.parquet.tmp").unlink(missing_ok=True)
        self._open.clear()
