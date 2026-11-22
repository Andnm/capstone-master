"""Quy tac chon U giai doan 1 (OOF) va guard giai doan 2 (validation) - protocol muc 5-6.

`compare_to_baseline(arm vs alpha=1)` tinh D_all, D_stable, D_changed, delta_flag_count / delta_fcr / delta_fcr_pp (BA truong, khong dung chung ten) va bon guard:
  D_changed < -tau_changed  ^  D_stable <= tau_stable  ^  k_flag(arm) <= k_flag(base) (so nguyen, KHONG dung sai)  ^  D_all < -tau_all.
Dung sai so hoc (khong phai margin nghiep vu): tau_all = tol_rel*P (P = MAE persistence tren cung tap), tau_g = tol_rel*MAE_g(base) (=0 neu MAE_g(base)=0).
Nhom rong / metric khong xac dinh => guard khong danh gia duoc => KHONG dat. P=0 => khong ung vien dat dieu kien.
"""
from __future__ import annotations

from typing import Any, Mapping

import numpy as np

from . import common  # noqa: F401
from .common import WLFailed
from .metrics import flag_stats, partition_sums


def compare_to_baseline(y: np.ndarray, cur: np.ndarray, price_base: np.ndarray, price_arm: np.ndarray, changed: np.ndarray, *, tol_rel: float = 1e-12,
                        threshold: float = 0.02) -> dict[str, Any]:
    y, cur = np.asarray(y, float), np.asarray(cur, float)
    changed = np.asarray(changed, bool)
    ae_b, ae_a = np.abs(np.asarray(price_base, float) - y), np.abs(np.asarray(price_arm, float) - y)
    b, a = partition_sums(ae_b, changed), partition_sums(ae_a, changed)
    pers = float(np.abs(cur - y).mean()) if len(y) else 0.0
    fb, fa = flag_stats(price_base, cur, y, changed, threshold), flag_stats(price_arm, cur, y, changed, threshold)
    n_s, n_c = b["n_stable"], b["n_changed"]

    def delta(key: str) -> float | None:
        return None if (b[key] is None or a[key] is None) else float(a[key] - b[key])

    d_all, d_s, d_c = delta("mae_all"), delta("mae_stable"), delta("mae_changed")
    tau_all = float(tol_rel * pers)
    tau_s = float(tol_rel * b["mae_stable"]) if b["mae_stable"] else 0.0
    tau_c = float(tol_rel * b["mae_changed"]) if b["mae_changed"] else 0.0
    delta_count = int(fa["k_flag_stable"] - fb["k_flag_stable"])
    delta_fcr = (delta_count / n_s) if n_s else None
    # bat bien phan tang: SUM_all(a)-SUM_all(b) == (SUM_stable(a)-SUM_stable(b)) + (SUM_changed(a)-SUM_changed(b))
    lhs = a["sum_all"] - b["sum_all"]
    rhs = (a["sum_stable"] - b["sum_stable"]) + (a["sum_changed"] - b["sum_changed"])
    scale = max(1.0, abs(a["sum_all"]), abs(b["sum_all"]))
    if abs(lhs - rhs) > 1e-9 * scale:
        raise WLFailed(f"bat bien phan tang vi pham: {lhs} != {rhs}")
    reasons: list[str] = []
    g_all = g_s = g_c = g_flag = False
    if pers <= 0.0:
        reasons.append("persistence_mae_zero")
    elif d_all is None:
        reasons.append("all_not_evaluable")
    else:
        g_all = d_all < -tau_all
    if d_c is None or n_c == 0:
        reasons.append("changed_group_empty")
    else:
        g_c = d_c < -tau_c
    if d_s is None or n_s == 0:
        reasons.append("stable_group_empty")
    else:
        g_s = d_s <= tau_s
        g_flag = fa["k_flag_stable"] <= fb["k_flag_stable"]
    for name, ok in (("D_all", g_all), ("D_changed", g_c), ("D_stable", g_s), ("flag_count", g_flag)):
        if not ok:
            reasons.append(f"guard_failed:{name}")
    eligible = bool(g_all and g_c and g_s and g_flag)
    return {"n": b["n"], "n_stable": n_s, "n_changed": n_c, "persistence_mae": pers,
            "mae_base": {k: b[k] for k in ("mae_all", "mae_stable", "mae_changed")}, "mae_arm": {k: a[k] for k in ("mae_all", "mae_stable", "mae_changed")},
            "sum_ae_base": {k: b[k] for k in ("sum_all", "sum_stable", "sum_changed")}, "sum_ae_arm": {k: a[k] for k in ("sum_all", "sum_stable", "sum_changed")},
            "D_all": d_all, "D_stable": d_s, "D_changed": d_c, "tau_all": tau_all, "tau_stable": tau_s, "tau_changed": tau_c,
            "k_flag_base": fb["k_flag_stable"], "k_flag_arm": fa["k_flag_stable"], "delta_flag_count": delta_count,
            "delta_fcr": delta_fcr, "delta_fcr_pp": (100.0 * delta_fcr) if delta_fcr is not None else None,
            "tradeoff_sum_stable": a["sum_stable"] - b["sum_stable"], "tradeoff_sum_changed": a["sum_changed"] - b["sum_changed"],
            "guards": {"D_all": bool(g_all), "D_changed": bool(g_c), "D_stable": bool(g_s), "flag_count": bool(g_flag)},
            "reasons": reasons, "eligible": eligible}


def lift(price: np.ndarray, cur: np.ndarray, y: np.ndarray) -> float | None:
    ep = float(np.abs(np.asarray(cur, float) - np.asarray(y, float)).sum())
    return float(1.0 - np.abs(np.asarray(price, float) - np.asarray(y, float)).sum() / ep) if ep > 0 else None


def alpha_key(a: float) -> str:
    """Khoa JSON on dinh cho alpha: 2 -> '2', 2.5 -> '2.5'."""
    a = float(a)
    return str(int(a)) if a.is_integer() else str(a)


def stage1_select(y: np.ndarray, cur: np.ndarray, prices: Mapping[float, np.ndarray], alphas: list[float], changed: np.ndarray, *, tol_rel: float = 1e-12,
                  tie_atol: float = 1e-12, threshold: float = 0.02) -> dict[str, Any]:
    """Chon winner tren OOF eligible (policy-applied). Khong ung vien dat dieu kien => winner = alpha 1 (lop C0-OOF), khong refit."""
    alphas_f = [float(a) for a in alphas]
    prices_f = {float(k): v for k, v in prices.items()}
    if 1.0 not in alphas_f or 1.0 not in prices_f:
        raise WLFailed("luoi alpha phai co alpha=1 (doi chung)")
    base = prices_f[1.0]
    per_alpha: dict[float, dict[str, Any]] = {}
    for a in alphas_f:
        if a == 1.0:
            continue
        if a not in prices_f:
            raise WLFailed(f"thieu du bao OOF cho alpha={a}")
        cmp_ = compare_to_baseline(y, cur, base, prices_f[a], changed, tol_rel=tol_rel, threshold=threshold)
        cmp_["lift"] = lift(prices_f[a], cur, y)
        per_alpha[a] = cmp_
    base_lift = lift(base, cur, y)
    out_per_alpha = {alpha_key(a): v for a, v in per_alpha.items()}
    eligible = [a for a in alphas_f if a != 1.0 and per_alpha[a]["eligible"]]
    if not eligible:
        return {"winner": 1.0, "stage1_class": "C0-OOF", "eligible_alphas": [], "base_lift": base_lift, "per_alpha": out_per_alpha,
                "reason": "no_alpha_meets_conditions" if per_alpha else "no_candidates"}
    lifts = {a: per_alpha[a]["lift"] for a in eligible}
    best = max(lifts.values())
    tied = [a for a in eligible if lifts[a] >= best - tie_atol]
    return {"winner": float(min(tied)), "stage1_class": None, "eligible_alphas": eligible, "base_lift": base_lift, "per_alpha": out_per_alpha,
            "reason": "winner_selected", "tie_group": sorted(tied)}
