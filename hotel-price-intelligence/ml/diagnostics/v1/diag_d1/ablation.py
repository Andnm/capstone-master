"""Ablation bo tung nhom feature (PHASE-D-PROTO §7): cung tham so champion_A, cung seed, CPU, cung tap hang giua moi nhanh; do tren fold purge TRAIN va tren validation."""
from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pandas as pd

from reg_v4.locks import KEY_COLUMNS
from training.encoder import TreeEncoder
from training.target import to_target
from training.v3_contract import price_from_z
from training.v3_metrics import EvalSet

from . import pins


def check_partition(features: Sequence[str]) -> None:
    """Cac nhom + nhom khong bao gio bo phai chia dung (khong trung, khong sot) danh sach feature cua luot d4."""
    grouped = [f for members in pins.ABLATION_GROUPS.values() for f in members] + list(pins.NEVER_ABLATED)
    if len(grouped) != len(set(grouped)) or set(grouped) != set(features):
        missing, extra = sorted(set(features) - set(grouped)), sorted(set(grouped) - set(features))
        raise ValueError(f"nhom ablation khong phu dung feature: sot {missing}, thua {extra}")


def arm_features(arm: str, features: Sequence[str]) -> list[str]:
    if arm in ("full", "full_peer"):
        return list(features)
    if arm not in pins.ARMS:
        raise ValueError(f"nhanh khong biet: {arm!r}")
    drop = set(pins.ABLATION_GROUPS[arm[len("no_"):]])
    return [f for f in features if f not in drop]


def arm_matrix(arm: str, frame: pd.DataFrame, features: Sequence[str], peer: tuple[np.ndarray, np.ndarray] | None) -> np.ndarray:
    X = TreeEncoder(arm_features(arm, features)).transform(frame).to_numpy(float)
    if arm == "full_peer":
        if peer is None or len(peer[0]) != len(frame):
            raise ValueError("full_peer can peer_price_ratio/peer_count dung so hang")
        X = np.column_stack([X, peer[0], peer[1]])
    return X


def paired_delta_mae(ev: EvalSet, price_arm: np.ndarray, price_full: np.ndarray, mask: np.ndarray | None = None) -> dict[str, Any]:
    """MAE(nhanh) - MAE(full) tren cung hang, CI95 bootstrap cum khach san (draw cua `EvalSet`; khach san vang trong mask dong gop 0 ca tu va mau)."""
    m = np.ones(len(ev.y), bool) if mask is None else np.asarray(mask, bool)
    if not m.any():
        return {"n": 0}
    err_arm, err_full = np.abs(price_arm - ev.y), np.abs(price_full - ev.y)
    diff = np.where(m, err_arm - err_full, 0.0)
    num, den = ev.hotel_sum(diff)[ev.idx].sum(1), ev.hotel_sum(m.astype(float))[ev.idx].sum(1)
    ok = den > 0
    boot = num[ok] / den[ok]
    persistence = float(ev.ep[m].mean())
    return {"n": int(m.sum()), "n_hotels": int(len(np.unique(ev.codes[m]))), "n_dates": int(len(set(ev.dates[m]))),
            "mae_arm": float(err_arm[m].mean()), "mae_full": float(err_full[m].mean()), "mae_persistence": persistence,
            "lift_vnd_arm": float(1 - err_arm[m].mean() / persistence) if persistence > 0 else None,
            "delta_mae_vnd": float(err_arm[m].mean() - err_full[m].mean()),
            "ci95_hotel": [float(np.quantile(boot, 0.025)), float(np.quantile(boot, 0.975))] if len(boot) else None,
            "undefined_bootstrap_denominators": int((~ok).sum())}


def strata_masks(frame: pd.DataFrame) -> dict[str, dict[str, np.ndarray]]:
    out: dict[str, dict[str, np.ndarray]] = {}
    for column in ("inference_mode", "city"):
        values = frame[column].astype(str).to_numpy()
        out[column] = {label: values == label for label in sorted(set(values.tolist()))}
    return out


def evaluate_arms(frame: pd.DataFrame, prices: Mapping[str, np.ndarray], cfg: Mapping[str, Any]) -> tuple[EvalSet, dict[str, Any]]:
    """`frame` co y_true/current_price/hotel_id/vn_observation_date/inference_mode/city; `prices[arm]` theo cung thu tu hang."""
    ev = EvalSet(frame, n_boot=int(cfg["bootstrap"]["n"]), seed=int(cfg["bootstrap"]["seed"]), stable_threshold=float(cfg["stable_threshold"]))
    masks = strata_masks(frame)
    result: dict[str, Any] = {}
    for arm, price in prices.items():
        entry = {"overall": paired_delta_mae(ev, price, prices["full"])}
        for column, groups in masks.items():
            entry[f"by_{column}"] = {label: paired_delta_mae(ev, price, prices["full"], mask) for label, mask in groups.items()}
        result[arm] = entry
    return ev, result


def run_ablation(build: Callable[[], Any], features: Sequence[str], tr: pd.DataFrame, va: pd.DataFrame, folds: Sequence[tuple[np.ndarray, np.ndarray]],
                 peer_tr: tuple[np.ndarray, np.ndarray], peer_va: tuple[np.ndarray, np.ndarray], cfg: Mapping[str, Any], log: Callable[[str], None] = print
                 ) -> tuple[dict[str, Any], pd.DataFrame, pd.DataFrame]:
    """Tra (ket qua, bang du doan OOF, bang du doan validation)."""
    check_partition(features)
    ytr, ctr = tr["y_true"].to_numpy(float), tr["current_price"].to_numpy(float)
    ztr = to_target(tr["y_true"], tr["current_price"], "log_ratio")
    cur_va = va["current_price"].to_numpy(float)
    fold_of = np.full(len(tr), -1)
    for k, (_, val_ix) in enumerate(folds):
        if (fold_of[val_ix] >= 0).any():
            raise ValueError("fold validation chong nhau")
        fold_of[val_ix] = k
    oof_rows = np.flatnonzero(fold_of >= 0)
    oof_prices: dict[str, np.ndarray] = {}
    val_prices: dict[str, np.ndarray] = {}
    sizes: dict[str, int] = {}
    for arm in pins.ARMS:
        Xtr = arm_matrix(arm, tr, features, peer_tr if arm == "full_peer" else None)
        Xva = arm_matrix(arm, va, features, peer_va if arm == "full_peer" else None)
        sizes[arm] = int(Xtr.shape[1])
        oof = np.full(len(tr), np.nan)
        for fit_ix, val_ix in folds:
            est = build()
            est.fit(Xtr[fit_ix], ztr[fit_ix])
            oof[val_ix] = price_from_z(ctr[val_ix], np.asarray(est.predict(Xtr[val_ix]), float), label=f"ablation {arm} oof")
        est = build()
        est.fit(Xtr, ztr)
        oof_prices[arm] = oof[oof_rows]
        val_prices[arm] = price_from_z(cur_va, np.asarray(est.predict(Xva), float), label=f"ablation {arm} validation")
        log(f"  ablation {arm}: {sizes[arm]} cot, {len(folds)} fold + 1 fit TRAIN")
    oof_frame = tr.iloc[oof_rows].reset_index(drop=True)
    ev_oof, oof_result = evaluate_arms(oof_frame, oof_prices, cfg)
    _, val_result = evaluate_arms(va, val_prices, cfg)
    per_fold: dict[str, list[dict[str, Any]]] = {}
    fold_oof = fold_of[oof_rows]
    for arm, price in oof_prices.items():
        rows = []
        for k in range(len(folds)):
            m = fold_oof == k
            err, base = np.abs(price[m] - ev_oof.y[m]).mean(), ev_oof.ep[m].mean()
            rows.append({"fold": k, "n_val": int(m.sum()), "mae_vnd": float(err), "persistence_mae_vnd": float(base), "lift_vnd": float(1 - err / base) if base > 0 else None})
        per_fold[arm] = rows
    peer_cover = {name: {"rows": int(len(r)), "ratio_missing_share": float(np.isnan(r).mean()), "median_peer_count": float(np.median(c))}
                  for name, (r, c) in (("train", peer_tr), ("validation", peer_va))}
    result = {"arms": list(pins.ARMS), "n_columns": sizes, "oof": {arm: {**oof_result[arm], "per_fold": per_fold[arm]} for arm in pins.ARMS},
              "validation": val_result, "peer_coverage": peer_cover, "n_oof_rows": int(len(oof_rows)), "n_validation_rows": int(len(va)),
              "note": "mo ta tren TRAIN (OOF) va validation; full_peer bo sung sau khi TEST da mo (tham do)"}
    keys = [c for c in KEY_COLUMNS if c in tr.columns]
    oof_table = oof_frame[keys + ["current_price", "inference_mode", "city"]].copy()
    oof_table["fold"] = fold_oof
    val_table = va[keys + ["current_price", "inference_mode", "city"]].copy().reset_index(drop=True)
    for arm in pins.ARMS:
        oof_table[f"pred_{arm}"] = oof_prices[arm]
        val_table[f"pred_{arm}"] = val_prices[arm]
    return result, oof_table, val_table
