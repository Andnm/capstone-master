"""Diagnostic summaries of a fixed model and persistence on the same rows.

The caller must use the locked run receipt to verify the predictions and align
them to the official scoring population before attaching the audited outcomes.
This module has no dataset-loading, selection, or training entry point.
"""

import numpy as np
import pandas as pd

from training.v3_contract import strata_masks, strict_changed


_GROUP_FIELDS = (
    "city",
    "lead_time_bucket",
    "inference_mode",
    "vn_observation_date",
)
_PRICE_FIELDS = ("current_price", "pred_price", "y_true")


def _summarize(frame: pd.DataFrame) -> dict:
    baseline = frame["_baseline_error"].sum()
    model = frame["_model_error"].sum()
    num_rows = len(frame)
    return {
        "n_rows": num_rows,
        "n_hotels": int(frame["hotel_id"].nunique()),
        "n_days": int(frame["vn_observation_date"].nunique()),
        "persistence_mae_vnd": float(baseline / num_rows) if num_rows else None,
        "model_mae_vnd": float(model / num_rows) if num_rows else None,
        "mae_gap_vnd": float((baseline - model) / num_rows) if num_rows else None,
        "relative_lift_vnd": float(1 - model / baseline) if baseline > 0 else None,
    }


def _gain_concentration(frame: pd.DataFrame) -> dict:
    net = frame["_baseline_error"] - frame["_model_error"]
    gains = net.groupby(frame["hotel_id"]).sum().sort_values(ascending=False, kind="stable")
    positive = gains.clip(lower=0)
    total_gain = float(gains.sum())
    total_positive_gain = float(positive.sum())
    return {
        "net_gain_vnd": total_gain,
        "positive_hotel_gain_vnd": total_positive_gain,
        "n_hotels_with_positive_gain": int((gains > 0).sum()),
        "top_hotel": str(gains.index[0]) if len(gains) else None,
        "shares_by_top_n": {
            n: {
                "net_gain_share": float(gains.iloc[:n].sum() / total_gain) if total_gain > 0 else None,
                "positive_gain_share": float(positive.iloc[:n].sum() / total_positive_gain)
                if total_positive_gain > 0
                else None,
            }
            for n in (1, 5)
        },
    }


def paired_breakdown(rows: pd.DataFrame, *, row_key: tuple[str, ...]) -> dict:
    """Summarize sealed forecasts and persistence, preserving paired denominators."""
    if not row_key:
        raise ValueError("The official row key is required")
    key_frame = rows[list(row_key)]
    if key_frame.isna().any().any() or key_frame.duplicated().any():
        raise ValueError("Rows must have a unique, non-missing official key")
    if rows[["hotel_id", "vn_observation_date"]].isna().any().any():
        raise ValueError("Every diagnostic row requires a hotel and observation date")

    prices = rows[list(_PRICE_FIELDS)].to_numpy(dtype=float)
    if not np.isfinite(prices).all() or (prices <= 0).any():
        raise ValueError("Paired prices must be finite and positive")
    current, predicted, actual = prices.T

    frame = rows[["hotel_id", *_GROUP_FIELDS]].copy()
    frame["_baseline_error"] = abs(actual - current)
    frame["_model_error"] = abs(actual - predicted)
    strata = strata_masks(actual, current)
    strata["stable_within_2pct"] = ~strict_changed(actual, current)

    return {
        "overall": _summarize(frame),
        "by_field": {
            field: [
                {"group": None if pd.isna(value) else str(value), **_summarize(group)}
                for value, group in frame.groupby(field, dropna=False, observed=True)
            ]
            for field in _GROUP_FIELDS
        },
        "by_price_stratum": {name: _summarize(frame.loc[mask]) for name, mask in strata.items()},
        "concentration": _gain_concentration(frame),
    }
