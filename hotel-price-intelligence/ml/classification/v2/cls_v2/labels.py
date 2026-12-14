# Direction label contract: strict +/-2% thresholds and class encoding
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

LABELS = ("down", "stable", "up")
CLASS_INDEX = {name: i for i, name in enumerate(LABELS)}
THRESHOLD = 0.02


class LabelContractError(ValueError):
    pass


def pct_change(y: Any, current: Any) -> np.ndarray:
    y_arr, c_arr = np.asarray(y, dtype=float), np.asarray(current, dtype=float)
    return (y_arr - c_arr) / c_arr


def direction_from_pct(pct: Any, *, nan_policy: str = "raise") -> np.ndarray:
    arr = np.atleast_1d(np.asarray(pct, dtype=float))
    bad = ~np.isfinite(arr)
    if bad.any():
        if nan_policy == "stable":
            arr = np.where(bad, 0.0, arr)
        else:
            raise LabelContractError(f"{int(bad.sum())} gia tri khong huu han khi tinh huong (nan_policy={nan_policy!r})")
    return np.where(arr > THRESHOLD, "up", np.where(arr < -THRESHOLD, "down", "stable")).astype(object)


def class_index(labels: Any) -> np.ndarray:
    values = pd.Series(labels).astype(object)
    mapped = values.map(CLASS_INDEX)
    if mapped.isna().any():
        unknown = sorted({repr(v) for v in values[mapped.isna()].unique()})[:5]
        raise LabelContractError(f"nhan khong thuoc {list(LABELS)}: {unknown}")
    return mapped.to_numpy(dtype=np.int8)


def assert_all_classes(index_array: np.ndarray, *, where: str) -> None:
    present = set(np.unique(index_array).tolist())
    if present != {0, 1, 2}:
        raise LabelContractError(f"{where}: thieu lop (co {sorted(present)}, can [0, 1, 2])")
