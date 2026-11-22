"""Bootstrap theo cum (protocol muc 6): CI paired cua  delta = MAE(alpha=1) - MAE(winner)  POOLED THEO RECORD (khong phai mean-MAE theo cum).

- Cum sap tang dan (hotel_id theo chuoi; ngay theo ISO). Moi draw: `rng.integers(0, H, size=H)` voi `rng = default_rng(seed)`; CUNG draw cho hai nhanh; cong sum|AE| va n cua cac cum duoc lay (co lap).
- Percentile `np.percentile(..., method='linear')`, 2000 draw, seed 20261008. <2 cum => undefined (co ly do). Hotel-CI quyet dinh C1/C2; day-CI (IID theo ngay) CHI chan doan.
"""
from __future__ import annotations

from typing import Any, Sequence

import numpy as np

from . import common  # noqa: F401
from .common import WLFailed, WLInvalidInput


def _prep(cluster_ids: Sequence, ae_base: np.ndarray, ae_arm: np.ndarray):
    ids = np.asarray(cluster_ids).astype(str)
    ae_base, ae_arm = np.asarray(ae_base, float), np.asarray(ae_arm, float)
    if not (len(ids) == len(ae_base) == len(ae_arm)) or ids.ndim != 1 or len(ids) == 0:
        raise WLInvalidInput("bootstrap: do dai cum/AE khong khop hoac rong")
    if not (np.isfinite(ae_base).all() and np.isfinite(ae_arm).all()):
        raise WLInvalidInput("bootstrap: AE khong huu han")
    uniq, inv = np.unique(ids, return_inverse=True)
    n_c = np.bincount(inv).astype(float)
    sb = np.bincount(inv, weights=ae_base)
    sa = np.bincount(inv, weights=ae_arm)
    return uniq, n_c, sb, sa


def cluster_bootstrap_delta(cluster_ids: Sequence, ae_base: np.ndarray, ae_arm: np.ndarray, *, n_draws: int = 2000, seed: int = 20261008,
                            percentiles: Sequence[float] = (2.5, 97.5)) -> dict[str, Any]:
    uniq, n_c, sb, sa = _prep(cluster_ids, ae_base, ae_arm)
    h = len(uniq)
    diff = sb - sa
    point = float(diff.sum() / n_c.sum())
    out: dict[str, Any] = {"n_clusters": int(h), "n_rows": int(n_c.sum()), "delta_point": point, "n_draws": int(n_draws), "seed": int(seed), "percentiles": list(percentiles),
                           "method": "pooled_record_cluster_bootstrap_percentile_linear"}
    if h < 2:
        out.update(status="undefined", reason="fewer_than_2_clusters", ci_lower=None, ci_upper=None)
        return out
    rng = np.random.default_rng(int(seed))
    deltas = np.empty(int(n_draws))
    for b in range(int(n_draws)):
        idx = rng.integers(0, h, size=h)
        counts = np.bincount(idx, minlength=h).astype(float)
        deltas[b] = float(counts @ diff) / float(counts @ n_c)
    if not np.isfinite(deltas).all():
        raise WLFailed("bootstrap: co draw khong huu han (loi ky thuat, khong chuyen thanh C1)")
    lo, hi = np.percentile(deltas, list(percentiles), method="linear")
    out.update(status="ok", reason=None, ci_lower=float(lo), ci_upper=float(hi), draw_mean=float(deltas.mean()))
    return out


def per_cluster_delta(cluster_ids: Sequence, ae_base: np.ndarray, ae_arm: np.ndarray) -> list[dict[str, Any]]:
    """Delta pooled theo tung cum va delta khi BO cum do (leave-one-out). Chi mo ta."""
    uniq, n_c, sb, sa = _prep(cluster_ids, ae_base, ae_arm)
    diff = sb - sa
    total, total_n = float(diff.sum()), float(n_c.sum())
    rows = []
    for i, name in enumerate(uniq.tolist()):
        loo = (total - diff[i]) / (total_n - n_c[i]) if total_n - n_c[i] > 0 else None
        rows.append({"cluster": name, "n": int(n_c[i]), "delta": float(diff[i] / n_c[i]), "delta_leave_one_out": (float(loo) if loo is not None else None)})
    return rows


def concentration(hotel_ids: Sequence, ae_base: np.ndarray, ae_arm: np.ndarray) -> dict[str, Any]:
    """Tap trung theo khach san: net error reduction = sum(ae_base - ae_arm). top1_share = max_h / tong; tong <= 0 => share = null + giai thich (khong chia)."""
    uniq, n_c, sb, sa = _prep(hotel_ids, ae_base, ae_arm)
    net = sb - sa
    total = float(net.sum())
    top = int(np.argmax(net))
    out: dict[str, Any] = {"n_hotels": int(len(uniq)), "net_error_reduction_total": total, "top_hotel": str(uniq[top]), "top_hotel_net": float(net[top])}
    if total > 0:
        out["top1_share"] = float(net[top] / total)
        out["note"] = None
    else:
        out["top1_share"] = None
        out["note"] = "tong net error reduction <= 0: ty le dong gop khong co nghia"
    rest_n = float(n_c.sum() - n_c[top])
    out["delta_leave_top_hotel_out"] = float((total - net[top]) / rest_n) if rest_n > 0 else None
    return out


def validate_ci(ci: dict[str, Any] | None) -> None:
    """CI 'ok' phai huu han va lower <= upper; sai => WLFailed (loi ky thuat), khong de status ok + NaN thanh lop C."""
    if ci is None or ci.get("status") != "ok":
        return
    lo, hi = ci.get("ci_lower"), ci.get("ci_upper")
    if lo is None or hi is None or not (np.isfinite(lo) and np.isfinite(hi)) or float(lo) > float(hi):
        raise WLFailed(f"CI khong hop le: lower={lo!r}, upper={hi!r}")
    for key in ("delta_point",):
        if ci.get(key) is None or not np.isfinite(ci[key]):
            raise WLFailed(f"CI: {key} khong huu han")
