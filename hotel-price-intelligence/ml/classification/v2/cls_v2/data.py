"""Doc du lieu cho classification v2 (D-C2, GPT 44/48): lop con cua `reg_v4.data.LazyHorizonData` (v4 KHONG doi) them DUNG `y_direction_h{h}` cua horizon do cho muc dich
`train`/`validation`/`test_outcomes` (de giu cong v1: nhan luu == `(y-c)/c` strict tren 100% hang usable, fail-closed). Nhan huan luyen/cham luon TINH LAI tu `y_price`/`current_price`.
Khong doc nhan horizon khac, `label_source_record_id_*`, `has_label_*`; `test_keys`/`test_features` khong bao gio doc cot nhan; cot huong khong bao gio vao ma tran feature.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from reg_v4.data import LazyHorizonData, ReaderViolation
from reg_v4.locks import is_outcome_column
from training.runner import SPLITS

from .labels import LABELS, LabelContractError, class_index, direction_from_pct, pct_change


class ClsLazyHorizonData(LazyHorizonData):
    def __init__(self, samples_path, horizon, cfg):
        super().__init__(samples_path, horizon, cfg)
        d = f"y_direction_h{self.h}"
        self._dir_col = d if d in self._names else None
        if self._dir_col is None:
            raise ReaderViolation(f"dataset khong co cot {d} (can de doi chieu nhan luu)")
        self._own = list(self._own) + [d]                                                   # chi di vao muc dich co quyen doc nhan (xem `_read`)

    def _read(self, purpose: str, split: str, columns: list[str]) -> pd.DataFrame:
        if split not in SPLITS:
            raise ValueError(f"split khong biet: {split!r}")
        allowed = {f"y_price_h{self.h}", f"y_direction_h{self.h}"} if purpose in ("train", "validation", "test_outcomes") else set()
        for c in columns:
            if c.startswith("y_") and c not in allowed:
                raise ReaderViolation(f"muc dich {purpose!r} khong duoc doc cot nhan {c!r} (horizon {self.h})")
            if c.startswith(("label_source_record_id", "has_label")) or (c.startswith("label_") and c not in (f"label_usable_h{self.h}",)):
                raise ReaderViolation(f"muc dich {purpose!r} khong duoc doc cot {c!r}")
        filters = [("split", "==", split)]
        self.reads.append({"purpose": purpose, "split": split, "columns": tuple(columns), "filters": tuple(filters)})
        frame = pd.read_parquet(self.path, columns=columns, filters=filters)
        if "split" in frame.columns and not (frame["split"] == split).all():
            raise ReaderViolation(f"filter split={split!r} khong ap dung dung (muc dich {purpose!r})")
        return frame


def check_and_encode_labels(frame: pd.DataFrame, horizon: int, *, where: str) -> np.ndarray:
    """Nhan lop (0/1/2) TINH LAI `(y-c)/c` strict +-0.02 va doi chieu voi `y_direction_h{h}` luu (100% hang): lech => LabelContractError (khong sua/cat im lang)."""
    h = int(horizon)
    y = frame[f"y_price_h{h}"].to_numpy(float)
    cur = frame["current_price"].to_numpy(float)
    if not (np.isfinite(y).all() and np.isfinite(cur).all() and (y > 0).all() and (cur > 0).all()):
        raise LabelContractError(f"{where}: y_price/current_price khong huu han hoac <= 0")
    recomputed = direction_from_pct(pct_change(y, cur))
    stored = frame[f"y_direction_h{h}"]
    bad_stored = ~stored.isin(LABELS)
    if bad_stored.any():
        raise LabelContractError(f"{where}: {int(bad_stored.sum())} nhan luu ngoai {list(LABELS)} (null/la)")
    mismatch = recomputed != stored.to_numpy(dtype=object)
    if mismatch.any():
        raise LabelContractError(f"{where}: {int(mismatch.sum())}/{len(frame)} nhan luu khac phep tinh (y-c)/c strict +-0.02")
    return class_index(recomputed)


def feature_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """Khung chi gom cot khong-nhan (cot huong/y_* khong bao gio vao encoder du nguon loi)."""
    return frame[[c for c in frame.columns if not is_outcome_column(str(c)) and c != "y_true"]]
