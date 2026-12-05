"""TreeSHAP dung san trong XGBoost (`pred_contribs`) cho champion_A; don vi log-ratio log(y/current)."""
from __future__ import annotations

from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from . import pins


def sample_rows(n: int, size: int = pins.SHAP_ROWS, seed: int = pins.SHAP_SEED) -> np.ndarray:
    """Chi so hang lay ngau nhien khong hoan lai (da sap tang); it hon `size` thi lay het."""
    if n <= size:
        return np.arange(n)
    return np.sort(np.random.default_rng(int(seed)).choice(n, size=int(size), replace=False))


def tree_shap(est: Any, X: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(phi n x p, bias n, margin n)."""
    import xgboost  # noqa: PLC0415

    booster = est.get_booster()
    matrix = xgboost.DMatrix(X)
    contrib = np.asarray(booster.predict(matrix, pred_contribs=True), float)
    margin = np.asarray(booster.predict(matrix, output_margin=True), float)
    if contrib.shape != (len(X), X.shape[1] + 1):
        raise RuntimeError(f"pred_contribs shape {contrib.shape} khac {(len(X), X.shape[1] + 1)}")
    return contrib[:, :-1], contrib[:, -1], margin


def additivity_error(phi: np.ndarray, bias: np.ndarray, margin: np.ndarray) -> float:
    return float(np.abs(phi.sum(axis=1) + bias - margin).max())


def _spearman(x: np.ndarray, y: np.ndarray) -> float | None:
    if len(x) < 2:
        return None
    value = pd.Series(x).rank().corr(pd.Series(y).rank())
    return None if pd.isna(value) else float(value)


def summarize(phi: np.ndarray, X: np.ndarray, features: Sequence[str], categories: Mapping[str, Sequence[str]], city: np.ndarray, *,
              top: int = pins.SHAP_TOP, city_min: int = pins.SHAP_CITY_MIN_ROWS) -> dict[str, Any]:
    features = list(features)
    mean_abs = np.abs(phi).mean(axis=0)
    total = float(mean_abs.sum())
    order = np.argsort(-mean_abs, kind="stable")
    ranked: list[dict[str, Any]] = []
    for rank, j in enumerate(order[:top], start=1):
        name, x = features[j], X[:, j]
        present = ~np.isnan(x)
        item: dict[str, Any] = {"rank": rank, "feature": name, "mean_abs_phi": float(mean_abs[j]), "share": float(mean_abs[j] / total) if total > 0 else None,
                                "missing_share": float(1 - present.mean())}
        if name in categories:
            item["mean_phi_by_label"] = {label: {"n": int((x == code).sum()), "mean_phi": float(phi[x == code, j].mean())}
                                         for code, label in enumerate(categories[name]) if (x == code).any()}
        else:
            item["spearman_value_vs_phi"] = _spearman(x[present], phi[present, j])
        ranked.append(item)
    index = {f: j for j, f in enumerate(features)}
    grouped = {**{k: list(v) for k, v in pins.ABLATION_GROUPS.items()}, "kept_always": list(pins.NEVER_ABLATED)}
    groups = {name: float(sum(mean_abs[index[f]] for f in members if f in index) / total) if total > 0 else None for name, members in grouped.items()}
    by_city: dict[str, Any] = {}
    for label in sorted(set(city.tolist())):
        mask = city == label
        if int(mask.sum()) >= city_min:
            local = np.abs(phi[mask]).mean(axis=0)
            by_city[str(label)] = {"n": int(mask.sum()), "mean_abs_phi_of_global_top": {features[j]: float(local[j]) for j in order[:top]}}
    return {"n_rows": int(len(phi)), "unit": "log_ratio", "mean_abs_phi_total": total, "top": ranked, "group_share": groups, "by_city": by_city,
            "city_min_rows": int(city_min), "all_features_mean_abs_phi": {f: float(mean_abs[j]) for j, f in enumerate(features)}}
