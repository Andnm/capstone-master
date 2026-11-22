"""Metric thuan (protocol muc 5-8). Moi so tinh tren thang GIA (VND); nhom stable/changed theo NHAN THAT bang `strict_changed` (exact); co du bao dung cung helper.

`stable` = ~strict_changed(y, cur) (gom exact-unchanged va doi nho |p|<=2%); `changed` = strict_changed(y, cur).
"""
from __future__ import annotations

from typing import Any

import numpy as np

from . import common  # noqa: F401
from .common import WLFailed, WLInvalidInput
from training.v3_contract import InvalidPredictionError, price_from_z, strict_changed


def to_price(cur: np.ndarray, z: np.ndarray, *, label: str) -> np.ndarray:
    """price = cur*exp(z) qua helper cua v3 (kiem huu han, >0); sai => WLFailed (khong clip)."""
    try:
        return price_from_z(np.asarray(cur, float), np.asarray(z, float), label=label)
    except InvalidPredictionError as exc:
        raise WLFailed(f"{label}: {exc}") from exc


def _mean(total: float, n: int) -> float | None:
    return float(total / n) if n else None


def partition_sums(ae: np.ndarray, changed: np.ndarray) -> dict[str, Any]:
    ae, changed = np.asarray(ae, float), np.asarray(changed, bool)
    if ae.shape != changed.shape or ae.ndim != 1:
        raise WLInvalidInput(f"partition_sums: shape ae {ae.shape} / changed {changed.shape}")
    n, n_c = int(len(ae)), int(changed.sum())
    n_s = n - n_c
    s_all, s_c = float(ae.sum()), float(ae[changed].sum())
    s_s = float(ae[~changed].sum())
    return {"n": n, "n_stable": n_s, "n_changed": n_c, "sum_all": s_all, "sum_stable": s_s, "sum_changed": s_c,
            "mae_all": _mean(s_all, n), "mae_stable": _mean(s_s, n_s), "mae_changed": _mean(s_c, n_c)}


def flag_stats(price: np.ndarray, cur: np.ndarray, y: np.ndarray, changed: np.ndarray, threshold: float = 0.02) -> dict[str, Any]:
    """Co du bao 'doi' = strict_changed(price_pred, cur). k_flag_stable: so hang STABLE bi bao doi (so nguyen); flag precision: bao doi that su doi CUNG HUONG."""
    flags = strict_changed(price, cur, threshold)
    stable = ~np.asarray(changed, bool)
    changed = np.asarray(changed, bool)
    same_dir = np.sign(price - cur) == np.sign(y - cur)
    n_flagged = int(flags.sum())
    true_flag = flags & changed & same_dir
    return {"k_flag_stable": int((flags & stable).sum()), "n_stable": int(stable.sum()),
            "fcr": _mean(float((flags & stable).sum()), int(stable.sum())),
            "n_flagged": n_flagged, "flagged_share": _mean(float(n_flagged), int(len(flags))),
            "flag_precision": _mean(float(true_flag.sum()), n_flagged),
            "changed_flagged_share": _mean(float((flags & changed).sum()), int(changed.sum()))}


def direction_labels(y: np.ndarray, cur: np.ndarray, threshold: float = 0.02) -> np.ndarray:
    """Nhan huong 3 lop co dinh theo strict_changed (exact): +1 = up (changed va y>cur), -1 = down (changed va y<cur), 0 = stable (gom exact-unchanged va |p|<=2%)."""
    y, cur = np.asarray(y, float), np.asarray(cur, float)
    ch = strict_changed(y, cur, threshold)
    return np.where(~ch, 0, np.where(y > cur, 1, -1)).astype(np.int64)


def macro_f1_fixed3(true_labels: np.ndarray, pred_labels: np.ndarray) -> dict[str, Any]:
    """Macro-F1 tren BA lop co dinh {-1, 0, +1}; zero_division = 0 (precision/recall/F1 khong xac dinh => 0); lop vang mat trong ca hai ben van duoc tinh (F1 = 0)."""
    t, p = np.asarray(true_labels), np.asarray(pred_labels)
    if t.shape != p.shape or t.ndim != 1:
        raise WLInvalidInput(f"macro_f1_fixed3: shape {t.shape} / {p.shape}")
    per_class: dict[str, Any] = {}
    f1s = []
    for lab, name in ((-1, "down"), (0, "stable"), (1, "up")):
        tp = int(((t == lab) & (p == lab)).sum())
        fp = int(((t != lab) & (p == lab)).sum())
        fn = int(((t == lab) & (p != lab)).sum())
        prec = tp / (tp + fp) if (tp + fp) else 0.0
        rec = tp / (tp + fn) if (tp + fn) else 0.0
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
        per_class[name] = {"tp": tp, "fp": fp, "fn": fn, "precision": prec, "recall": rec, "f1": f1}
        f1s.append(f1)
    return {"macro_f1": float(np.mean(f1s)), "per_class": per_class, "labels": ["down", "stable", "up"], "zero_division": 0}


def accuracy_at(price: np.ndarray, y: np.ndarray, tol: float = 0.20) -> float:
    return float(np.mean(np.abs(price - y) / y <= tol))


def macro_hotel_mae(hotel_ids: np.ndarray, ae: np.ndarray) -> float | None:
    ids = np.asarray(hotel_ids).astype(str)
    if len(ids) == 0:
        return None
    uniq, inv = np.unique(ids, return_inverse=True)
    sums = np.bincount(inv, weights=np.asarray(ae, float))
    cnt = np.bincount(inv).astype(float)
    return float(np.mean(sums / cnt))


def arm_summary(y: np.ndarray, cur: np.ndarray, price: np.ndarray, changed: np.ndarray, *, hotel_ids: np.ndarray | None = None, accuracy_tol: float = 0.20,
                threshold: float = 0.02, z_pred: np.ndarray | None = None) -> dict[str, Any]:
    """Tom tat mot nhanh tren mot tap: MAE theo nhom, FCR/co, Acc@20% (LUON kem persistence), lift so voi persistence, macro-hotel."""
    y, cur, price = np.asarray(y, float), np.asarray(cur, float), np.asarray(price, float)
    ae = np.abs(price - y)
    out = partition_sums(ae, changed)
    ae_p = np.abs(cur - y)
    out["persistence_mae_all"] = float(ae_p.mean()) if len(ae_p) else None
    out["lift_vs_persistence"] = float(1.0 - ae.sum() / ae_p.sum()) if ae_p.sum() > 0 else None
    out["acc20"] = accuracy_at(price, y, accuracy_tol) if len(y) else None
    out["persistence_acc20"] = accuracy_at(cur, y, accuracy_tol) if len(y) else None
    out.update(flag_stats(price, cur, y, changed, threshold))
    if hotel_ids is not None:
        out["macro_hotel_mae"] = macro_hotel_mae(hotel_ids, ae)
    z_true = np.log(y / cur)
    zp = np.log(price / cur) if z_pred is None else np.asarray(z_pred, float)
    out["mae_log_ratio"] = float(np.abs(zp - z_true).mean()) if len(y) else None
    out["persistence_mae_log_ratio"] = float(np.abs(z_true).mean()) if len(y) else None
    true_dir = direction_labels(y, cur, threshold)
    pred_dir = np.where(~strict_changed(price, cur, threshold), 0, np.where(price > cur, 1, -1)).astype(np.int64)
    out["direction_macro_f1"] = macro_f1_fixed3(true_dir, pred_dir)
    return out
