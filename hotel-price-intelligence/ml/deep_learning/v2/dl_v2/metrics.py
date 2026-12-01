"""Metric + bootstrap cum theo hotel (protocol muc 8). Bootstrap CO DINH: hotel ID sap tang, H cum co hoan lai, cong TONG sai so va dem (pooled-record), percentile `linear`, cung draw cho moi nhanh paired,
H < 2 => khong xac dinh. Cong claim dung DELTA MAE (khong mau so lift); lift CI chi bao cao, kem so draw mau so 0 (khong bo draw am tham).
"""
from __future__ import annotations

from typing import Any

import numpy as np

from .common import DLInvalid
from training.v3_contract import strata_masks, strict_changed


def _finite(*arrays: np.ndarray, label: str = "metrics") -> None:
    for a in arrays:
        if not np.isfinite(np.asarray(a, dtype=float)).all():
            raise DLInvalid(f"{label}: gia tri NaN/inf")


def mae(pred: np.ndarray, y: np.ndarray) -> float:
    pred, y = np.asarray(pred, float), np.asarray(y, float)
    if pred.shape != y.shape or pred.size == 0:
        raise DLInvalid("mae: shape khong khop hoac rong")
    _finite(pred, y, label="mae")
    return float(np.abs(pred - y).sum() / pred.size)


def mae_log(pred: np.ndarray, y: np.ndarray) -> float:
    pred, y = np.asarray(pred, float), np.asarray(y, float)
    if not ((pred > 0).all() and (y > 0).all()):
        raise DLInvalid("mae_log: gia khong duong")
    return float(np.abs(np.log(pred) - np.log(y)).sum() / pred.size)


def acc_within(pred: np.ndarray, y: np.ndarray, tol: float) -> float:
    pred, y = np.asarray(pred, float), np.asarray(y, float)
    return float((np.abs(pred - y) <= tol * np.abs(y)).mean())


def lift(mae_model: float, mae_persistence: float) -> float | None:
    """1 - MAE_model/MAE_persistence; MAE_persistence <= 0 => None (khong xac dinh, khong chia 0)."""
    if not (mae_persistence > 0) or not np.isfinite(mae_persistence):
        return None
    return float(1.0 - mae_model / mae_persistence)


def _codes(clusters: np.ndarray) -> tuple[np.ndarray, int]:
    uniq = np.array(sorted(set(map(str, clusters))))
    index = {v: i for i, v in enumerate(uniq)}
    return np.array([index[str(c)] for c in clusters], dtype=np.int64), len(uniq)


def make_draws(n_clusters: int, draws: int, seed: int) -> np.ndarray:
    """Chi so cum cua moi draw: (draws, H) so nguyen [0,H). Cung (H, draws, seed) => cung draw cho moi nhanh paired."""
    rng = np.random.default_rng(int(seed))
    return rng.integers(0, n_clusters, size=(int(draws), int(n_clusters)))


def paired_delta_ci(err_ref: np.ndarray, err_cand: np.ndarray, clusters: np.ndarray, *, draws: int, seed: int, level: float = 0.95, percentile_method: str = "linear") -> dict[str, Any]:
    """Delta MAE = MAE_ref - MAE_cand (duong = cand tot hon). `err_*` = |sai so| tung hang. Tra {observed, ci_lower, ci_upper, n_clusters, undefined}."""
    a, b = np.asarray(err_ref, float), np.asarray(err_cand, float)
    if a.shape != b.shape or a.ndim != 1 or a.size == 0 or len(clusters) != a.size:
        raise DLInvalid("paired_delta_ci: shape khong khop")
    _finite(a, b, label="paired_delta_ci")
    codes, h = _codes(np.asarray(clusters))
    observed = float(a.mean() - b.mean())
    if h < 2:
        return {"observed": observed, "ci_lower": None, "ci_upper": None, "n_clusters": h, "undefined": True, "reason": "n_clusters<2", "draws": int(draws)}
    counts = np.bincount(codes, minlength=h).astype(float)
    sa, sb = np.bincount(codes, weights=a, minlength=h), np.bincount(codes, weights=b, minlength=h)
    idx = make_draws(h, draws, seed)
    c = counts[idx].sum(axis=1)
    delta = sa[idx].sum(axis=1) / c - sb[idx].sum(axis=1) / c
    alpha = (1.0 - level) / 2.0
    lo, hi = np.percentile(delta, [100 * alpha, 100 * (1 - alpha)], method=percentile_method)
    return {"observed": observed, "ci_lower": float(lo), "ci_upper": float(hi), "n_clusters": h, "undefined": False, "draws": int(draws), "seed": int(seed), "percentile_method": percentile_method}


def lift_ci(err_pers: np.ndarray, err_model: np.ndarray, clusters: np.ndarray, *, draws: int, seed: int, level: float = 0.95, percentile_method: str = "linear") -> dict[str, Any]:
    """CI cua lift (chi BAO CAO): draw co MAE_persistence = 0 duoc DEM (khong bo am tham)."""
    a, b = np.asarray(err_pers, float), np.asarray(err_model, float)
    if a.shape != b.shape or a.ndim != 1 or a.size == 0 or len(clusters) != a.size:
        raise DLInvalid("lift_ci: shape khong khop")
    _finite(a, b, label="lift_ci")
    codes, h = _codes(np.asarray(clusters))
    observed = lift(float(b.mean()), float(a.mean()))
    if h < 2:
        return {"observed": observed, "ci_lower": None, "ci_upper": None, "n_clusters": h, "undefined": True, "undefined_bootstrap_denominators": 0}
    counts = np.bincount(codes, minlength=h).astype(float)
    sa, sb = np.bincount(codes, weights=a, minlength=h), np.bincount(codes, weights=b, minlength=h)
    idx = make_draws(h, draws, seed)
    c = counts[idx].sum(axis=1)
    mp, mm = sa[idx].sum(axis=1) / c, sb[idx].sum(axis=1) / c
    good = mp > 0
    vals = 1.0 - mm[good] / mp[good]
    out = {"observed": observed, "n_clusters": h, "undefined_bootstrap_denominators": int((~good).sum()), "draws": int(draws), "seed": int(seed)}
    if good.sum() == 0:
        out.update({"ci_lower": None, "ci_upper": None, "undefined": True})
        return out
    alpha = (1.0 - level) / 2.0
    lo, hi = np.percentile(vals, [100 * alpha, 100 * (1 - alpha)], method=percentile_method)
    out.update({"ci_lower": float(lo), "ci_upper": float(hi), "undefined": False})
    return out


def concentration(err_pers: np.ndarray, err_model: np.ndarray, hotels: np.ndarray, *, ks: tuple[int, ...] = (1, 5)) -> dict[str, Any]:
    """Dong gop rong theo hotel = tong(|err_pers| - |err_model|); ty trong top-k va lift khi bo top-k hotel."""
    a, b = np.asarray(err_pers, float), np.asarray(err_model, float)
    codes, h = _codes(np.asarray(hotels))
    net = np.bincount(codes, weights=a - b, minlength=h)
    total = float(net.sum())
    order = np.argsort(-net, kind="mergesort")
    out: dict[str, Any] = {"net_total": total, "n_hotels": h}
    for k in ks:
        top = order[:k]
        out[f"top{k}_net"] = float(net[top].sum())
        out[f"top{k}_share_of_net"] = float(net[top].sum() / total) if total > 0 else None
        keep = ~np.isin(codes, top)
        out[f"lift_without_top{k}"] = lift(float(b[keep].mean()), float(a[keep].mean())) if keep.any() else None
    return out


def summary_metrics(pred: np.ndarray, y: np.ndarray, current: np.ndarray, hotels: np.ndarray, modes: np.ndarray, *, acc_tol: float = 0.2, stable_threshold: float = 0.02,
                    pred_persistence: np.ndarray | None = None) -> dict[str, Any]:
    pred, y, current = np.asarray(pred, float), np.asarray(y, float), np.asarray(current, float)
    pers = np.asarray(pred_persistence if pred_persistence is not None else current, float)
    if not (pred.shape == y.shape == current.shape == pers.shape == np.asarray(hotels).shape == np.asarray(modes).shape) or pred.ndim != 1 or pred.size == 0:
        raise DLInvalid("summary_metrics: shape khong khop")
    _finite(pred, y, current, pers, label="summary_metrics")
    err, err_p = np.abs(pred - y), np.abs(pers - y)
    out: dict[str, Any] = {"n": int(pred.size), "mae_vnd": float(err.mean()), "mae_persistence": float(err_p.mean()), "lift": lift(float(err.mean()), float(err_p.mean())),
                           "mae_log": mae_log(pred, y), "acc20": acc_within(pred, y, acc_tol), "acc20_persistence": acc_within(pers, y, acc_tol)}
    codes, h = _codes(np.asarray(hotels))
    per_hotel = np.bincount(codes, weights=err, minlength=h) / np.maximum(np.bincount(codes, minlength=h), 1)
    out["macro_hotel_mae"] = float(per_hotel.mean())
    masks = strata_masks(y, current, stable_threshold)
    out["strata"] = {name: {"n": int(m.sum()), "mae_vnd": float(err[m].mean()) if m.any() else None, "mae_persistence": float(err_p[m].mean()) if m.any() else None} for name, m in masks.items()}
    changed_all = strict_changed(y, current, stable_threshold)
    stable = ~changed_all
    # Strata DA DANG KY (protocol §8): exact-unchanged / stable (|y-cur| <= 2%, gom exact-unchanged) / changed > 2% (TOAN quan the, gom extreme) / extreme. `strata` o tren (ordinary,
    # changed_nonspike...) giu lai nhu chan doan bo sung, KHONG thay the nhom dang ky. Nhom rong => null (khong chia 0).
    out["registered_strata"] = {}
    for name, m in (("exact_unchanged", masks["exact_unchanged"]), ("stable", stable), ("changed", changed_all), ("extreme", masks["extreme"])):
        n = int(m.sum())
        me = float(err[m].mean()) if n else None
        mp = float(err_p[m].mean()) if n else None
        out["registered_strata"][name] = {"n": n, "mae_vnd": me, "mae_persistence": mp, "lift": lift(me, mp) if n else None}
    flagged = strict_changed(pred, current, stable_threshold)
    fcr_n = int((flagged & stable).sum())
    out["fcr"] = {"count": fcr_n, "stable_rows": int(stable.sum()), "fraction": float(fcr_n / stable.sum()) if stable.any() else None}
    by_mode = {}
    for mode in sorted(set(map(str, modes))):
        m = np.asarray(modes).astype(str) == mode
        by_mode[mode] = {"n": int(m.sum()), "mae_vnd": float(err[m].mean()), "mae_persistence": float(err_p[m].mean()), "lift": lift(float(err[m].mean()), float(err_p[m].mean()))}
    out["by_inference_mode"] = by_mode
    out["concentration"] = concentration(err_p, err, np.asarray(hotels))
    return out


def per_day_table(dates: np.ndarray, pred: np.ndarray, y: np.ndarray, pers: np.ndarray) -> dict[str, dict[str, Any]]:
    """Chan doan theo ngay quan sat: so hang, MAE mo hinh, MAE persistence, lift (chi chan doan; khong selector, khong CI)."""
    dates, pred, y, pers = np.asarray(dates).astype(str), np.asarray(pred, float), np.asarray(y, float), np.asarray(pers, float)
    _finite(pred, y, pers, label="per_day")
    out: dict[str, dict[str, Any]] = {}
    for d in sorted(set(dates)):
        m = dates == d
        mm, mp = float(np.abs(pred[m] - y[m]).mean()), float(np.abs(pers[m] - y[m]).mean())
        out[d] = {"n": int(m.sum()), "mae_vnd": mm, "mae_persistence": mp, "lift": lift(mm, mp)}
    return out


def seed_stats(per_seed_mae: dict[Any, float]) -> dict[str, Any]:
    """mean/std (ddof=1, neu >=2 seed)/min/max/range cua MAE tung seed; KHONG la CI cua ensemble va khong suy CI seed tu CI hotel."""
    v = np.array([per_seed_mae[k] for k in sorted(per_seed_mae)], dtype=float)
    _finite(v, label="seed_stats")
    return {"n_seeds": int(v.size), "mean": float(v.mean()), "std": float(v.std(ddof=1)) if v.size > 1 else None, "ddof": 1, "min": float(v.min()), "max": float(v.max()), "range": float(v.max() - v.min())}


def fcr_delta_pp(model_fcr: dict[str, Any], ref_fcr: dict[str, Any]) -> float | None:
    """Delta FCR (diem phan tram) = (ti le mo hinh - ti le doi chung) * 100 tren CUNG hang; None neu khong xac dinh."""
    a, b = model_fcr.get("fraction"), ref_fcr.get("fraction")
    if a is None or b is None:
        return None
    return float((a - b) * 100.0)
