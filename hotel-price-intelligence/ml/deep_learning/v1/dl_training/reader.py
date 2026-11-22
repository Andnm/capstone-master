"""Doc dataset CO KIEM SOAT I/O (protocol muc 3): ba cong rieng, MOT diem mo dataset duy nhat (`_open_dataset`), moi lan doc ghi AUDIT.

1. `read_anchor_frame`  : predicate Arrow `split in {train, validation}` + chieu CHI cot cua horizon (feature + khoa + co/nhan CUA HORIZON NAY); khong bao gio `test`.
2. `read_context_frame` : chieu CHI cot ngu canh (khoa + current_price/rooms_left/discount_percent/lead_time + split de audit); KHONG co cot y_*/has_label_*/label_*; loc ngay <= cutoff;
                          GOM hang `split IS NULL` (vung purge); o che do cuc bo loai hang `test` NGAY O PREDICATE (khong chi sau khi doc).
3. `read_test_*`        : chi voi `VerifiedLock` (EVAL_LOCK doc noi dung, khong chi exists()).
Moi ham tra frame voi cot ngay da chuan hoa ISO (chuoi); khong tra cot nhan ngoai cong (1)/(3).
"""
from __future__ import annotations

import datetime as _dt
from pathlib import Path
from typing import Sequence

import pandas as pd
import pyarrow as pa
import pyarrow.dataset as ds
import pyarrow.parquet as pq

from .common import DLFailed, DLInvalid, iso_dates
from .evallock import VerifiedLock

KEY_COLUMNS = ("hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date")
DATE_COLUMNS = ("checkin_date", "vn_observation_date")
CONTEXT_VALUE_COLUMNS = ("current_price", "rooms_left", "discount_percent", "lead_time")
CONTEXT_PROJECTION = KEY_COLUMNS + CONTEXT_VALUE_COLUMNS + ("split",)
LABEL_PREFIXES = ("y_", "has_label_", "label_")
ALLOWED_LABEL_SPLITS = ("train", "validation")
FORBIDDEN_SPLIT = "test"

AUDIT: list[dict] = []


def _open_dataset(path: Path | str):
    """Diem mo dataset DUY NHAT (test spy/poison monkeypatch ham nay)."""
    return ds.dataset(str(path), format="parquet")


def footer_info(path: Path | str) -> dict:
    """Chi doc footer (so hang, ten cot, kieu): khong giai ma du lieu."""
    pf = pq.ParquetFile(str(path))
    return {"num_rows": int(pf.metadata.num_rows), "columns": list(pf.schema_arrow.names), "types": {f.name: str(f.type) for f in pf.schema_arrow}}


def _horizon_label_columns(horizon: int, with_target: bool) -> list[str]:
    cols = [f"label_usable_h{horizon}", f"hotel_seen_in_train_h{horizon}"]
    if with_target:
        cols.append(f"y_price_h{horizon}")
    return cols


def _assert_context_columns(columns: Sequence[str]) -> None:
    bad = [c for c in columns if c.startswith(LABEL_PREFIXES)]
    if bad:
        raise DLInvalid(f"context-feature reader: cot nhan bi cam: {bad}")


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


def _normalize_dates(frame: pd.DataFrame) -> pd.DataFrame:
    for column in DATE_COLUMNS:
        if column in frame.columns:
            frame[column] = iso_dates(frame[column].to_numpy())
    return frame


def _record(label: str, path, predicate: str, columns, frame: pd.DataFrame) -> None:
    splits = sorted(frame["split"].dropna().astype(str).unique().tolist()) if "split" in frame.columns and len(frame) else []
    AUDIT.append({"label": label, "path": str(path), "predicate": predicate, "columns": list(columns), "rows": int(len(frame)), "splits_observed": splits,
                  "null_split_rows": int(frame["split"].isna().sum()) if "split" in frame.columns and len(frame) else 0,
                  "test_rows_materialized": int((frame["split"].astype(str) == FORBIDDEN_SPLIT).sum()) if "split" in frame.columns and len(frame) else 0,
                  "label_columns_materialized": [c for c in columns if str(c).startswith(LABEL_PREFIXES) or str(c).startswith(("label_usable", "hotel_seen"))]})


def read_anchor_frame(path: Path | str, horizon: int, feature_columns: Sequence[str], *, splits: Sequence[str] = ALLOWED_LABEL_SPLITS) -> pd.DataFrame:
    """Anchor + nhan cua horizon, chi `train`/`validation` (cong 1)."""
    splits = tuple(splits)
    if FORBIDDEN_SPLIT in splits or not set(splits) <= set(ALLOWED_LABEL_SPLITS) or not splits:
        raise DLFailed(f"anchor reader: tap split {splits} ngoai whitelist {ALLOWED_LABEL_SPLITS} (nhan test khong bao gio vao RAM o cong nay)")
    cols = list(dict.fromkeys(list(feature_columns) + list(KEY_COLUMNS) + ["split"] + _horizon_label_columns(horizon, True)))
    dataset = _open_dataset(path)
    predicate = ds.field("split").isin(list(splits))
    frame = _normalize_dates(dataset.to_table(columns=cols, filter=predicate).to_pandas())
    observed = set(frame["split"].astype(str)) if len(frame) else set()
    if not observed <= set(splits):
        raise DLFailed(f"anchor reader: gap split ngoai whitelist: {sorted(observed)}")
    _record("anchor", path, f"split in {list(splits)}", cols, frame)
    return frame


def read_context_frame(path: Path | str, cutoff_iso: str, *, lock: VerifiedLock | None = None, horizon: int | None = None) -> pd.DataFrame:
    """Ngu canh (cong 2). Khong co `lock` => predicate loai moi hang `split='test'`; co `lock` hop le (Colab, sau EVAL_LOCK) => cho phep hang test (CHI cot feature)."""
    cols = list(CONTEXT_PROJECTION)
    _assert_context_columns(cols)
    dataset = _open_dataset(path)
    predicate = ds.field("vn_observation_date") <= _date_scalar(dataset, "vn_observation_date", cutoff_iso)
    if lock is None:
        predicate = predicate & (ds.field("split").is_null() | (ds.field("split") != FORBIDDEN_SPLIT))
        label = "context"
    else:
        if not isinstance(lock, VerifiedLock) or (horizon is not None and lock.horizon != int(horizon)):
            raise DLFailed("context reader (co test): can VerifiedLock dung horizon")
        label = "context_with_test_features"
    frame = _normalize_dates(dataset.to_table(columns=cols, filter=predicate).to_pandas())
    if lock is None and len(frame) and (frame["split"].astype(str) == FORBIDDEN_SPLIT).any():
        raise DLFailed("context reader: hang test lot vao ngu canh cuc bo")
    _record(label, path, f"vn_observation_date <= {cutoff_iso}" + ("" if lock is not None else " AND split is not test"), cols, frame)
    return frame


def _require_lock(lock: VerifiedLock | None, horizon: int) -> VerifiedLock:
    if not isinstance(lock, VerifiedLock):
        raise DLFailed("cong test: can VerifiedLock (EVAL_LOCK da xac minh)")
    if lock.horizon != int(horizon):
        raise DLFailed("cong test: VerifiedLock khac horizon")
    return lock


def read_test_anchor_features(path: Path | str, horizon: int, feature_columns: Sequence[str], lock: VerifiedLock | None) -> pd.DataFrame:
    """Hang test: feature + khoa + co `label_usable`/`hotel_seen` (KHONG gia tri nhan) - chi sau EVAL_LOCK."""
    _require_lock(lock, horizon)
    cols = list(dict.fromkeys(list(feature_columns) + list(KEY_COLUMNS) + ["split"] + _horizon_label_columns(horizon, False)))
    dataset = _open_dataset(path)
    frame = _normalize_dates(dataset.to_table(columns=cols, filter=ds.field("split") == FORBIDDEN_SPLIT).to_pandas())
    _record("test_anchor_features", path, "split == test (features + flags only)", cols, frame)
    return frame


def read_test_targets(path: Path | str, horizon: int, lock: VerifiedLock | None) -> pd.DataFrame:
    """Nhan test (cong 3): `y_price_hK` cua hang test - chi sau EVAL_LOCK, mot lan."""
    _require_lock(lock, horizon)
    cols = list(KEY_COLUMNS) + ["split"] + _horizon_label_columns(horizon, True)
    dataset = _open_dataset(path)
    frame = _normalize_dates(dataset.to_table(columns=cols, filter=ds.field("split") == FORBIDDEN_SPLIT).to_pandas())
    _record("test_targets", path, "split == test (targets)", cols, frame)
    return frame
