"""Refit tu TRAIN bang dung tham so da khoa, so voi du doan validation da niem phong cua luot official (cong replay), do thoi gian refit."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pandas as pd

from reg_v4.locks import KEY_COLUMNS, aligned_to
from training.v3_contract import price_from_z
from training.v3_models import build_estimator, xgb_actual_device

from . import pins


class ReplayDataError(RuntimeError):
    """Du lieu doc duoc khong dung quan the cua luot official (loi chay, khong phai ket qua cua cong)."""


def build(info: Mapping[str, Any], seed: int):
    return build_estimator(info["spec"], info["params"], seed=int(seed), device=pins.DEVICE)


def fit(info: Mapping[str, Any], seed: int, X: np.ndarray, z: np.ndarray) -> tuple[Any, float]:
    est = build(info, seed)
    started = time.perf_counter()
    est.fit(X, z)
    seconds = time.perf_counter() - started
    if info["kind"] == "xgb":
        actual = xgb_actual_device(est)
        if actual not in (None, pins.DEVICE):
            raise ReplayDataError(f"XGBoost chay tren {actual!r}, giao thuc yeu cau {pins.DEVICE!r}")
    return est, seconds


def predict_price(est: Any, X: np.ndarray, current: np.ndarray, label: str) -> np.ndarray:
    return price_from_z(current, np.asarray(est.predict(X), float), label=label)


def relative_diff(new: np.ndarray, reference: np.ndarray, rtol: float) -> dict[str, Any]:
    new, reference = np.asarray(new, float), np.asarray(reference, float)
    if new.shape != reference.shape or new.ndim != 1 or len(new) == 0:
        raise ReplayDataError(f"so sanh du doan: shape {new.shape} / {reference.shape}")
    if not (np.isfinite(new).all() and np.isfinite(reference).all() and (reference > 0).all()):
        raise ReplayDataError("so sanh du doan: gia khong huu han/khong duong")
    rel = np.abs(new - reference) / reference
    over = int((rel > rtol).sum())
    return {"n": int(len(rel)), "rtol": float(rtol), "max_rel_diff": float(rel.max()), "n_over": over, "pass": over == 0}


def sealed_price(path: Path, keys: pd.DataFrame) -> np.ndarray:
    """Gia trong tep du doan niem phong, sap theo thu tu khoa `keys` (doi chieu 1-1, khong thieu hang)."""
    frame = pd.read_parquet(path)
    if len(frame) != len(keys) or frame[[c for c in KEY_COLUMNS if c in frame.columns]].duplicated().any():
        raise ReplayDataError(f"{path.name}: so hang/khoa khong khop ({len(frame)} / {len(keys)})")
    price = aligned_to(frame, keys)["pred_price"].to_numpy(float)
    if not np.isfinite(price).all():
        raise ReplayDataError(f"{path.name}: thieu du doan cho mot so khoa")
    return price
