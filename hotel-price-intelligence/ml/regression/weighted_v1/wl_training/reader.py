"""Doc dataset CO KIEM SOAT I/O (protocol WL-PROTO-v4 muc 3): nhan test KHONG BAO GIO vao RAM.

- `pyarrow.dataset` + predicate WHITELIST `split in {'train','validation'}` + chieu CHI cac cot can cho horizon dang chay, truoc khi materialize (khong `pd.read_parquet` toan tep).
- Duoc phep: bam BYTES cua tep (`common.file_sha256`), doc footer (`num_rows`, ten cot). Tep du bao dong bang doc voi predicate `split == 'validation'`.
- Moi lan doc ghi vao `AUDIT` (duong dan, predicate, cot, so hang, tap split quan sat, so hang test = 0) de dua vao exposure snapshot.
- `_open_dataset` la diem duy nhat mo dataset (test spy/poison monkeypatch no).
"""
from __future__ import annotations

from pathlib import Path
from typing import Sequence

import numpy as np
import pandas as pd
import pyarrow.dataset as ds
import pyarrow.parquet as pq

from . import common  # noqa: F401
from .common import WLFailed, WLInvalidInput
from training.v3_contract import STABLE_SORT, stable_sort

ALLOWED_SPLITS = ("train", "validation")
FROZEN_SPLITS = ("validation",)
FORBIDDEN_SPLIT = "test"

AUDIT: list[dict] = []


def _open_dataset(path: Path | str):
    return ds.dataset(str(path), format="parquet")


def footer_info(path: Path | str) -> dict:
    """Chi doc footer: so hang va ten cot (khong giai ma du lieu)."""
    pf = pq.ParquetFile(str(path))
    return {"num_rows": int(pf.metadata.num_rows), "columns": list(pf.schema_arrow.names)}


def _read(path: Path | str, columns: Sequence[str], splits: Sequence[str], allowed: Sequence[str], label: str) -> pd.DataFrame:
    splits = tuple(splits)
    if FORBIDDEN_SPLIT in splits or not set(splits) <= set(allowed):
        raise WLFailed(f"reader: tap split {splits} ngoai whitelist {tuple(allowed)} (nhan test khong bao gio duoc doc)")
    cols = list(dict.fromkeys(list(columns) + ["split"]))
    dataset = _open_dataset(path)
    predicate = ds.field("split").isin(list(splits))
    table = dataset.to_table(columns=cols, filter=predicate)
    frame = table.to_pandas()
    observed = sorted(set(frame["split"].astype(str))) if len(frame) else []
    if not set(observed) <= set(splits):
        raise WLFailed(f"reader: gap split ngoai whitelist trong du lieu da doc: {observed}")
    AUDIT.append({"label": label, "path": str(path), "predicate": f"split in {list(splits)}", "columns": cols, "rows": int(len(frame)), "splits_observed": observed,
                  "test_rows_materialized": int((frame["split"].astype(str) == FORBIDDEN_SPLIT).sum()) if len(frame) else 0})
    return frame


def read_samples(path: Path | str, columns: Sequence[str]) -> pd.DataFrame:
    """samples.parquet: chi train + validation."""
    return _read(path, columns, ALLOWED_SPLITS, ALLOWED_SPLITS, "samples")


def read_frozen_validation(path: Path | str, columns: Sequence[str]) -> pd.DataFrame:
    """Du bao dong bang (co ca hang test): chi `split == 'validation'`."""
    return _read(path, columns, FROZEN_SPLITS, FROZEN_SPLITS, "frozen_predictions")


def projection_columns(features: Sequence[str], horizon: int) -> list[str]:
    """Cot can cho horizon: feature + khoa sap xep + dinh danh + cot cham/strata. KHONG co nhan cua horizon khac."""
    h = int(horizon)
    cols = list(features) + list(STABLE_SORT) + ["split", "inference_mode", "city", "lead_time_bucket", "current_price", f"label_usable_h{h}", f"y_price_h{h}"]
    return list(dict.fromkeys(cols))


def assert_no_foreign_labels(columns: Sequence[str], horizon: int) -> None:
    foreign = [c for c in columns if c.startswith("y_") and not c.endswith(f"_h{int(horizon)}") and c.rsplit("_h", 1)[-1].isdigit()]
    if foreign:
        raise WLFailed(f"projection chua nhan cua horizon khac: {foreign}")


def prepare_horizon_frames(raw: pd.DataFrame, horizon: int) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """(train, validation_primary, info) da stable_sort. Loc 'dung duoc' dung nhu `horizon_frames` cua v3; quan the cham validation = primary
    (hotel co >= 1 hang train dung duoc). Hang dung duoc nhung khong huu han => WLInvalidInput (khong thanh stable gia)."""
    h = int(horizon)
    label_usable = raw[f"label_usable_h{h}"].fillna(False).astype(bool)
    y_col = raw[f"y_price_h{h}"]
    mask = label_usable & y_col.notna() & (raw["current_price"] > 0) & (y_col > 0)
    usable = raw[mask].copy()
    usable["y_true"] = usable[f"y_price_h{h}"].astype(float)
    if not (np.isfinite(usable["y_true"].to_numpy(float)).all() and np.isfinite(usable["current_price"].to_numpy(float)).all()):
        raise WLInvalidInput("hang dung duoc co y/current khong huu han")
    train_all = usable[usable["split"] == "train"]
    val_all = usable[usable["split"] == "validation"]
    train = stable_sort(train_all)
    val_sorted = stable_sort(val_all)
    train_hotels = set(train["hotel_id"])
    val = val_sorted[val_sorted["hotel_id"].isin(train_hotels)].reset_index(drop=True)
    info = {"raw_rows": int(len(raw)), "label_usable_rows": int(mask.sum()), "train_rows": int(len(train)), "validation_all_rows": int(len(val_sorted)),
            "validation_primary_rows": int(len(val)), "train_hotels": len(train_hotels),
            "validation_excluded_unseen_hotel_rows": int(len(val_sorted) - len(val))}
    return train, val, info
