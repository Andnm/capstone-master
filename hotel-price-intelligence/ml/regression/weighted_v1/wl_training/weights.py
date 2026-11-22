"""Trong so su kien (protocol WL-PROTO-v4 muc 2).

E = strict_changed(y_fit, cur_fit, 0.02) (helper EXACT cua v3_contract; +-2,0% dung bien la stable); w_raw = 1 + (alpha-1)*E; w = w_raw / mean(w_raw tren cac hang FIT).
Ham CHI nhan mang cua phan fit: khong co duong nao de nhan nhan cua tap cham di vao day (T25). Fit-adapter canonicalize vector hang so -> None (moi alpha).
"""
from __future__ import annotations

from typing import Any

import numpy as np

from . import common  # noqa: F401  (them sys.path cho `training`)
from .common import WLInvalidInput
from training.v3_contract import strict_changed


def _check_pair(y: np.ndarray, cur: np.ndarray, what: str) -> tuple[np.ndarray, np.ndarray]:
    y, cur = np.asarray(y, float), np.asarray(cur, float)
    if y.ndim != 1 or y.shape != cur.shape:
        raise WLInvalidInput(f"{what}: shape y {y.shape} / current {cur.shape} khong hop le (can hai vector 1 chieu cung do dai)")
    if y.size == 0:
        raise WLInvalidInput(f"{what}: rong")
    if not (np.isfinite(y).all() and np.isfinite(cur).all() and (y > 0).all() and (cur > 0).all()):
        raise WLInvalidInput(f"{what}: y/current phai huu han va > 0 (hang khong hop le KHONG duoc coi la stable)")
    return y, cur


def event_mask(y: np.ndarray, cur: np.ndarray, threshold: float = 0.02) -> np.ndarray:
    """Nhan su kien/doi gia that: strict_changed (so hoc chinh xac). Invalid => WLInvalidInput truoc helper."""
    y, cur = _check_pair(y, cur, "event_mask")
    return strict_changed(y, cur, threshold)


def compute_event_weights(y_fit: np.ndarray, cur_fit: np.ndarray, alpha: float, threshold: float = 0.02) -> tuple[np.ndarray, dict[str, Any]]:
    """(w, info). `w` float64 huu han > 0, chuan hoa theo trung binh trong so tho CUA PHAN FIT. alpha >= 1."""
    alpha = float(alpha)
    if not np.isfinite(alpha) or alpha < 1.0:
        raise WLInvalidInput(f"alpha phai huu han va >= 1, nhan {alpha!r}")
    y, cur = _check_pair(y_fit, cur_fit, "compute_event_weights")
    events = strict_changed(y, cur, threshold)
    w_raw = 1.0 + (alpha - 1.0) * events.astype(float)
    mean_raw = float(w_raw.mean())
    w = w_raw / mean_raw
    if not (np.isfinite(w).all() and (w > 0).all()):
        raise WLInvalidInput("trong so khong huu han hoac khong duong sau chuan hoa")
    info = {"alpha": alpha, "n_fit": int(len(w)), "n_event": int(events.sum()), "event_share": float(events.mean()), "mean_raw": mean_raw,
            "constant": bool(w.min() == w.max()), "w_min": float(w.min()), "w_max": float(w.max())}
    return w, info


def canonical_sample_weight(w: np.ndarray | None) -> np.ndarray | None:
    """Fit-adapter: vector hang so (toan stable, toan event, hoac alpha=1) -> None; nguoc lai tra vector float64. Quyet dinh chi tu phan fit."""
    if w is None:
        return None
    w = np.asarray(w, float)
    if w.ndim != 1 or w.size == 0:
        raise WLInvalidInput(f"sample_weight khong hop le: shape {w.shape}")
    if not (np.isfinite(w).all() and (w > 0).all()):
        raise WLInvalidInput("sample_weight phai huu han va > 0")
    if w.min() == w.max():
        return None
    return w
