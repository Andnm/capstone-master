# Pandas metrics on summarized tables: lead-time buckets, item status rates, coverage
from __future__ import annotations

import numpy as np
import pandas as pd

LEAD_TIME_BUCKETS: tuple[tuple[int, int | None, str], ...] = (
    (0, 0, "0"), (1, 3, "1-3"), (4, 7, "4-7"), (8, 14, "8-14"),
    (15, 30, "15-30"), (31, 60, "31-60"), (61, None, "61+"),
)
LEAD_TIME_BUCKET_ORDER = tuple(label for _lo, _hi, label in LEAD_TIME_BUCKETS)


def lead_time_bucket(lead_time: int) -> str:
    if lead_time < 0:
        raise ValueError(f"lead_time={lead_time} am - khong hop le (muc 4.2.a: lead_time>=0)")
    for lo, hi, label in LEAD_TIME_BUCKETS:
        if lead_time >= lo and (hi is None or lead_time <= hi):
            return label
    raise AssertionError(f"khong bucket duoc lead_time={lead_time} - thieu range trong LEAD_TIME_BUCKETS")


def lead_time_bucket_series(lead_time: "pd.Series") -> "pd.Series":
    if (lead_time < 0).any():
        bad = lead_time[lead_time < 0]
        raise ValueError(f"co {len(bad)} lead_time < 0 - kiem tra du lieu nguon truoc khi bucket")
    return lead_time.map(lead_time_bucket).astype(
        pd.CategoricalDtype(categories=LEAD_TIME_BUCKET_ORDER, ordered=True)
    )


TERMINAL_ITEM_STATUSES: tuple[str, ...] = ("success", "sold_out", "not_bookable", "partial", "error")


def item_availability_rates(items: "pd.DataFrame", *, group_cols: tuple[str, ...] = ()) -> "pd.DataFrame":
    if "status" not in items.columns:
        raise ValueError("thieu cot bat buoc 'status'")
    unknown = set(items["status"].unique()) - set(TERMINAL_ITEM_STATUSES)
    if unknown:
        raise ValueError(
            f"status ngoai tap terminal da biet {TERMINAL_ITEM_STATUSES}: {unknown} - item chua "
            f"terminal (queued/running) lot vao day? Warehouse PASS phai co 0 item non-terminal."
        )

    frame = items.copy()
    keys = list(group_cols)
    if not keys:
        frame["_all"] = "all"
        keys = ["_all"]

    counted = frame.groupby(keys)["status"].value_counts().unstack("status", fill_value=0)
    for status in TERMINAL_ITEM_STATUSES:
        if status not in counted.columns:
            counted[status] = 0
    counted = counted[list(TERMINAL_ITEM_STATUSES)]
    counted["n_items"] = counted.sum(axis=1)
    for status in TERMINAL_ITEM_STATUSES:
        counted[f"{status}_rate"] = counted[status] / counted["n_items"]
    result = counted.reset_index()
    if "_all" in result.columns:
        result = result.drop(columns=["_all"])
    return result


def status_present_report(items: "pd.DataFrame") -> dict[str, int]:
    counts = items["status"].value_counts().to_dict()
    return {status: int(counts.get(status, 0)) for status in TERMINAL_ITEM_STATUSES}


def _boolean_rate_by_group(
    frame: "pd.DataFrame", *, bool_col: str, group_cols: tuple[str, ...],
    n_col: str, n_true_col: str, rate_col: str,
) -> "pd.DataFrame":
    if bool_col not in frame.columns:
        raise ValueError(f"thieu cot bat buoc {bool_col!r}")
    work = frame.copy()
    keys = list(group_cols)
    if not keys:
        work["_all"] = "all"
        keys = ["_all"]
    grouped = work.groupby(keys).agg(**{
        n_col: (bool_col, "size"), n_true_col: (bool_col, "sum"),
    }).reset_index()
    grouped[rate_col] = grouped[n_true_col] / grouped[n_col]
    if "_all" in grouped.columns:
        grouped = grouped.drop(columns=["_all"])
    return grouped


def exact_approved_key_observation_coverage(
    observations: "pd.DataFrame", *, group_cols: tuple[str, ...] = (),
) -> "pd.DataFrame":
    return _boolean_rate_by_group(
        observations, bool_col="matches_approved_key", group_cols=group_cols,
        n_col="n_observations", n_true_col="n_matched", rate_col="match_rate",
    )


def series_with_approved_reference_coverage(
    observations: "pd.DataFrame", *, group_cols: tuple[str, ...] = (),
) -> "pd.DataFrame":
    return _boolean_rate_by_group(
        observations, bool_col="series_has_approved_reference", group_cols=group_cols,
        n_col="n_observations", n_true_col="n_series_has_reference", rate_col="series_reference_rate",
    )


def item_level_exact_reference_availability(
    items: "pd.DataFrame", *, group_cols: tuple[str, ...] = (),
) -> "pd.DataFrame":
    if "has_matching_option" not in items.columns:
        raise ValueError("thieu cot bat buoc 'has_matching_option'")
    frame = items.copy()
    keys = list(group_cols)
    if not keys:
        frame["_all"] = "all"
        keys = ["_all"]
    grouped = frame.groupby(keys).agg(
        n_items=("has_matching_option", "size"),
        n_items_matched=("has_matching_option", "sum"),
    ).reset_index()
    grouped["availability_rate"] = grouped["n_items_matched"] / grouped["n_items"]
    if "_all" in grouped.columns:
        grouped = grouped.drop(columns=["_all"])
    return grouped


PRICE_PERCENTILES: tuple[float, ...] = (0.01, 0.05, 0.50, 0.75, 0.95, 0.99)


def price_distribution_stats(observations: "pd.DataFrame", *, group_cols: tuple[str, ...] = ()) -> "pd.DataFrame":
    if "price_per_night" not in observations.columns:
        raise ValueError("thieu cot bat buoc 'price_per_night'")
    frame = observations.copy()
    keys = list(group_cols)
    if not keys:
        frame["_all"] = "all"
        keys = ["_all"]

    def _agg(series: "pd.Series") -> "pd.Series":
        data = {"count": series.count(), "min": series.min(), "max": series.max(), "mean": series.mean()}
        for q in PRICE_PERCENTILES:
            data[f"p{int(q * 100)}"] = series.quantile(q)
        return pd.Series(data)

    result = frame.groupby(keys)["price_per_night"].apply(_agg).unstack()
    result = result.reset_index()
    if "_all" in result.columns:
        result = result.drop(columns=["_all"])
    return result


def price_sensitivity_by_series(
    observations: "pd.DataFrame", *, agg: str = "median",
) -> "pd.DataFrame":
    required = ("hotel_id", "checkin_date", "vn_observation_date", "price_per_night")
    missing = [c for c in required if c not in observations.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    if agg not in ("median", "min"):
        raise ValueError(f"agg={agg!r} phai la 'median' hoac 'min' (dinh nghia truoc, muc 7.7)")
    grouped = observations.groupby(["hotel_id", "checkin_date", "vn_observation_date"]).agg(
        price_per_night=("price_per_night", agg), n_options=("price_per_night", "size"),
    ).reset_index()
    return grouped


def canonical_series_turnover(
    daily_presence: "pd.DataFrame",
) -> "pd.DataFrame":
    required = ("hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date")
    missing = [c for c in required if c not in daily_presence.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")

    def _summarize(group: "pd.DataFrame") -> "pd.Series":
        dates = sorted(group["vn_observation_date"].unique())
        gaps = [(b - a).days for a, b in zip(dates, dates[1:])]
        return pd.Series({
            "n_observed_days": len(dates), "first_observed": dates[0], "last_observed": dates[-1],
            "max_gap_days": max(gaps) if gaps else 0,
            "median_gap_days": float(np.median(gaps)) if gaps else 0.0,
        })

    return (
        daily_presence.groupby(["hotel_id", "checkin_date", "canonical_series_id"])
        .apply(_summarize, include_groups=False).reset_index()
    )


HORIZON_DAYS: tuple[int, ...] = (1, 3, 7, 14)


def theoretical_horizon_pairs(
    daily_presence: "pd.DataFrame", *, horizons: tuple[int, ...] = HORIZON_DAYS,
) -> "pd.DataFrame":
    required = ("hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date")
    missing = [c for c in required if c not in daily_presence.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")

    rows = []
    for (hotel_id, checkin_date, series_id), group in daily_presence.groupby(
        ["hotel_id", "checkin_date", "canonical_series_id"]
    ):
        observed = set(group["vn_observation_date"])
        for horizon in horizons:
            delta = pd.Timedelta(days=horizon)
            pair_count = sum(1 for d in observed if (pd.Timestamp(d) + delta).date() in observed)
            rows.append({
                "hotel_id": hotel_id, "checkin_date": checkin_date, "canonical_series_id": series_id,
                "horizon_days": horizon, "source_pair_count": pair_count,
            })
    return pd.DataFrame(rows, columns=[
        "hotel_id", "checkin_date", "canonical_series_id", "horizon_days", "source_pair_count",
    ])


def dataset_readiness_by_horizon(pairs: "pd.DataFrame") -> "pd.DataFrame":
    required = ("horizon_days", "source_pair_count", "hotel_id", "checkin_date", "canonical_series_id")
    missing = [c for c in required if c not in pairs.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    grouped = pairs.groupby("horizon_days").agg(
        theoretical_date_pairs=("source_pair_count", "sum"),
        series_with_pair=("source_pair_count", lambda s: int((s > 0).sum())),
        n_series=("source_pair_count", "size"),
    ).reset_index()
    grouped["actual_causal_labels"] = pd.NA
    grouped["actual_status"] = "not_available"
    return grouped


PROTOCOL_ITEM_OUTCOMES: tuple[str, ...] = (
    "owner_success", "owner_failure_status_sold_out", "owner_failure_status_not_bookable",
    "owner_failure_status_error",
    "missing_source_run", "missing_item_in_existing_run",
)


def protocol_continuity(
    scheduled: "pd.DataFrame", *, group_cols: tuple[str, ...] = (),
) -> "pd.DataFrame":
    if "outcome" not in scheduled.columns:
        raise ValueError("thieu cot bat buoc 'outcome'")
    unknown = set(scheduled["outcome"].unique()) - set(PROTOCOL_ITEM_OUTCOMES)
    if unknown:
        raise ValueError(f"outcome ngoai tap da biet {PROTOCOL_ITEM_OUTCOMES}: {unknown}")
    frame = scheduled.copy()
    keys = list(group_cols)
    if not keys:
        frame["_all"] = "all"
        keys = ["_all"]
    counted = frame.groupby(keys)["outcome"].value_counts().unstack("outcome", fill_value=0)
    for outcome in PROTOCOL_ITEM_OUTCOMES:
        if outcome not in counted.columns:
            counted[outcome] = 0
    counted = counted[list(PROTOCOL_ITEM_OUTCOMES)]
    counted["n_scheduled"] = counted.sum(axis=1)
    result = counted.reset_index()
    if "_all" in result.columns:
        result = result.drop(columns=["_all"])
    return result
