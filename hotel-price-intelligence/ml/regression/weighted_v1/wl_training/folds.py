"""Fold CV co purge + quan the OOF eligible (protocol muc 3).

Fold tu `PurgedExpandingWindowSplit(n_splits, gap_days=h, min_train_days=14)` tren `vn_observation_date` cua train da stable_sort.
ELIGIBLE = hang cham cua fold co khach san CO TRONG PHAN FIT CUA CHINH FOLD; tap eligible tinh TRUOC moi fit va chung cho moi nhanh (khong giao hau nghiem).
"""
from __future__ import annotations

from typing import Any, Sequence

import numpy as np
import pandas as pd

from . import common  # noqa: F401
from training.cv import PurgedExpandingWindowSplit


def make_folds(train_sorted: pd.DataFrame, horizon: int, cfg: dict[str, Any]) -> list[tuple[np.ndarray, np.ndarray]]:
    n_splits = int(cfg["cv"]["n_splits"][str(int(horizon))])
    splitter = PurgedExpandingWindowSplit(n_splits, gap_days=int(horizon), min_train_days=int(cfg["cv"]["min_train_days"]))
    return [(np.asarray(fit), np.asarray(score)) for fit, score in splitter.split(train_sorted["vn_observation_date"])]


def eligible_masks(train_sorted: pd.DataFrame, folds: Sequence[tuple[np.ndarray, np.ndarray]]) -> list[np.ndarray]:
    """Mot mang bool theo tung fold (do dai = so hang cham cua fold): khach san co trong phan fit cua fold."""
    hotels = train_sorted["hotel_id"].to_numpy()
    out = []
    for fit_idx, score_idx in folds:
        fit_hotels = set(hotels[fit_idx].tolist())
        out.append(np.fromiter((h in fit_hotels for h in hotels[score_idx].tolist()), dtype=bool, count=len(score_idx)))
    return out


def fold_table(train_sorted: pd.DataFrame, folds: Sequence[tuple[np.ndarray, np.ndarray]], masks: Sequence[np.ndarray]) -> list[dict[str, Any]]:
    dates = train_sorted["vn_observation_date"].astype(str).to_numpy()
    rows = []
    for k, ((fit_idx, score_idx), mask) in enumerate(zip(folds, masks)):
        days = sorted(set(dates[score_idx].tolist()))
        rows.append({"fold": k, "n_fit": int(len(fit_idx)), "n_score_all": int(len(score_idx)), "n_score_eligible": int(mask.sum()),
                     "score_days": [days[0], days[-1], len(days)]})
    return rows


def pooled_eligible_mask(n_train: int, folds: Sequence[tuple[np.ndarray, np.ndarray]], masks: Sequence[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """(mask_eligible, fold_id) tren toan train: mask[i] = hang i la hang cham eligible cua mot fold; fold_id[i] = chi so fold (-1 neu khong)."""
    elig = np.zeros(n_train, dtype=bool)
    fold_id = np.full(n_train, -1, dtype=np.int64)
    for k, ((_, score_idx), mask) in enumerate(zip(folds, masks)):
        if np.any(fold_id[score_idx] != -1):
            raise ValueError("khoi cham cua cac fold chong nhau")
        fold_id[score_idx] = k
        elig[score_idx] = mask
    return elig, fold_id
