"""Reader NGU CANH feature-only cho DL v2 (PLAN-LOCK r1 §1): MOT diem mo dataset (`_open_dataset`, test spy/poison monkeypatch), moi lan doc ghi AUDIT, cutoff o predicate Arrow THEO GIAI DOAN.

Anchor (hang + nhan) KHONG doc o day: di qua `reg_v4.data.LazyHorizonData` (allowlist cot, SplitAccess). Module nay chi doc NGU CANH de dung cua so chuoi:
- cot: khoa 4 + `current_price, rooms_left, discount_percent, lead_time` + `split` (chi de audit, khong vao model). KHONG co cot `y_*`/`has_label_*`/`label_*`/`hotel_seen_*`.
- predicate: `vn_observation_date <= cutoff` VA (tru giai doan `test`) `split IS NULL OR split != 'test'`. Gom hang `split IS NULL` (vung purge: feature qua khu, khong nhan).
- giai doan: `train` (moi stage) / `validation` (tu `tune_locked`) / `test` (CHI `test_locked`, tuc SAU `test_lock.json`). Sai giai doan => loi, khong doc.
Moi ham tra frame voi cot ngay chuan hoa ISO (chuoi).
"""
from __future__ import annotations

import datetime as _dt
from pathlib import Path
from typing import Sequence

import pandas as pd
import pyarrow as pa
import pyarrow.dataset as ds

from .common import DLFailed, DLInvalid, iso_dates

KEY_COLUMNS = ("hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date")
DATE_COLUMNS = ("checkin_date", "vn_observation_date")
CONTEXT_VALUE_COLUMNS = ("current_price", "rooms_left", "discount_percent", "lead_time")
CONTEXT_PROJECTION = KEY_COLUMNS + CONTEXT_VALUE_COLUMNS + ("split",)
LABEL_PREFIXES = ("y_", "has_label_", "label_", "hotel_seen_")
FORBIDDEN_SPLIT = "test"
KIND_STAGES = {"train": ("train", "tune_locked", "eval_locked", "test_locked"), "validation": ("tune_locked", "eval_locked", "test_locked"), "test": ("test_locked",)}

AUDIT: list[dict] = []


def _open_dataset(path: Path | str):
    """Diem mo dataset DUY NHAT (test spy/poison monkeypatch ham nay)."""
    return ds.dataset(str(path), format="parquet")


def _assert_context_columns(columns: Sequence[str]) -> None:
    bad = [c for c in columns if str(c).startswith(LABEL_PREFIXES)]
    if bad:
        raise DLInvalid(f"context-feature reader: cot nhan/co nhan bi cam: {bad}")


def _date_scalar(dataset, column: str, iso: str):
    typ = dataset.schema.field(column).type
    day = _dt.date.fromisoformat(iso)
    if pa.types.is_date32(typ):
        return pa.scalar(day, type=pa.date32())
    if pa.types.is_timestamp(typ):
        return pa.scalar(_dt.datetime(day.year, day.month, day.day), type=typ)
    if pa.types.is_string(typ) or pa.types.is_large_string(typ):
        return pa.scalar(iso, type=typ)
    raise DLInvalid(f"cot ngay {column} co kieu khong ho tro: {typ}")


def read_context_frame(path: Path | str, cutoff_iso: str, *, kind: str, stage: str) -> pd.DataFrame:
    """Ngu canh feature-only <= `cutoff_iso` cho giai doan `kind` ('train'|'validation'|'test'). `stage` = `SplitAccess.stage` luc goi (kiem hop le; khong the doc ngu canh test truoc `test_locked`)."""
    if kind not in KIND_STAGES:
        raise DLInvalid(f"kind ngu canh khong biet: {kind!r}")
    if stage not in KIND_STAGES[kind]:
        raise DLFailed(f"ngu canh {kind!r} khong duoc doc o stage {stage!r} (chi {KIND_STAGES[kind]})")
    cols = list(CONTEXT_PROJECTION)
    _assert_context_columns(cols)
    dataset = _open_dataset(path)
    predicate = ds.field("vn_observation_date") <= _date_scalar(dataset, "vn_observation_date", cutoff_iso)
    if kind != "test":
        predicate = predicate & (ds.field("split").is_null() | (ds.field("split") != FORBIDDEN_SPLIT))
    frame = dataset.to_table(columns=cols, filter=predicate).to_pandas()
    for column in DATE_COLUMNS:
        frame[column] = iso_dates(frame[column].to_numpy())
    if kind != "test" and len(frame) and (frame["split"].astype(str) == FORBIDDEN_SPLIT).any():
        raise DLFailed("context reader: hang test lot vao ngu canh truoc test_lock")
    splits = sorted(frame["split"].dropna().astype(str).unique().tolist()) if len(frame) else []
    AUDIT.append({"kind": kind, "stage": stage, "path": str(path), "cutoff": cutoff_iso, "columns": cols, "rows": int(len(frame)), "splits_observed": splits,
                  "null_split_rows": int(frame["split"].isna().sum()) if len(frame) else 0, "test_rows_materialized": int((frame["split"].astype(str) == FORBIDDEN_SPLIT).sum()) if len(frame) else 0})
    return frame
