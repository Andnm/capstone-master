# Pandas metrics on summarized tables: lead-time buckets, item status rates, coverage
from __future__ import annotations

import numpy as np
import pandas as pd

LEAD_TIME_BUCKETS: tuple[tuple[int, int | None, str], ...] = (
    (0, 0, "0"), (1, 3, "1-3"), (4, 7, "4-7"), (8, 14, "8-14"),
    (15, 30, "15-30"), (31, 60, "31-60"), (61, None, "61+"),
)
LEAD_TIME_BUCKET_ORDER = tuple(label for _lo, _hi, label in LEAD_TIME_BUCKETS)

LEGACY_LAST_MINUTE_BUCKETS: tuple[tuple[int, int | None, str], ...] = (
    (0, 3, "0-3"), (4, 7, "4-7"), (8, 14, "8-14"),
    (15, 30, "15-30"), (31, 60, "31-60"), (61, None, "61+"),
)
LEGACY_LAST_MINUTE_BUCKET_ORDER = tuple(label for _lo, _hi, label in LEGACY_LAST_MINUTE_BUCKETS)


def _bucket_sql_case(buckets: tuple[tuple[int, int | None, str], ...], column_expr: str) -> str:
    parts = [
        (f"WHEN {column_expr} >= {lo} THEN '{label}'" if hi is None
         else f"WHEN {column_expr} BETWEEN {lo} AND {hi} THEN '{label}'")
        for lo, hi, label in buckets
    ]
    return "CASE " + " ".join(parts) + " END"


def lead_time_bucket_sql_case(column_expr: str) -> str:
    return _bucket_sql_case(LEAD_TIME_BUCKETS, column_expr)


def legacy_last_minute_bucket_sql_case(column_expr: str) -> str:
    return _bucket_sql_case(LEGACY_LAST_MINUTE_BUCKETS, column_expr)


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


def _rate_from_counts(
    aggregated: "pd.DataFrame", *, n_col: str, n_true_col: str, rate_col: str,
) -> "pd.DataFrame":
    missing = [c for c in (n_col, n_true_col) if c not in aggregated.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    result = aggregated.copy()
    result[rate_col] = result[n_true_col] / result[n_col]
    return result


def exact_approved_key_observation_coverage(aggregated: "pd.DataFrame") -> "pd.DataFrame":
    return _rate_from_counts(aggregated, n_col="n_observations", n_true_col="n_matched", rate_col="match_rate")


def series_with_approved_reference_coverage(aggregated: "pd.DataFrame") -> "pd.DataFrame":
    return _rate_from_counts(
        aggregated, n_col="n_observations", n_true_col="n_series_has_reference", rate_col="series_reference_rate"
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


def not_bookable_rate_by_crawl_date_hotel(items: "pd.DataFrame") -> "pd.DataFrame":
    required = ("crawl_date", "hotel_id", "status")
    missing = [c for c in required if c not in items.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    grouped = items.groupby(["crawl_date", "hotel_id"]).agg(
        n_items=("status", "size"),
        n_not_bookable=("status", lambda s: int((s == "not_bookable").sum())),
    ).reset_index()
    grouped["not_bookable_rate"] = grouped["n_not_bookable"] / grouped["n_items"]
    return grouped


def finish_hour_distribution(run_duration: "pd.DataFrame") -> "pd.DataFrame":
    required = ("source_code", "finished_at_vn")
    missing = [c for c in required if c not in run_duration.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    frame = run_duration.copy()
    frame["finish_hour_vn"] = pd.to_datetime(frame["finished_at_vn"]).dt.hour
    return frame.groupby(["source_code", "finish_hour_vn"]).size().reset_index(name="n_runs")


def anomalous_crawl_days(run_duration: "pd.DataFrame", *, z_threshold: float = 2.0) -> "pd.DataFrame":
    required = ("source_code", "duration_minutes")
    missing = [c for c in required if c not in run_duration.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    frame = run_duration.copy()
    grouped = frame.groupby("source_code")["duration_minutes"]
    mean = grouped.transform("mean")
    std = grouped.transform("std").replace(0, np.nan)
    frame["duration_z_score"] = (frame["duration_minutes"] - mean) / std
    frame["is_duration_anomalous"] = (frame["duration_z_score"].abs() >= z_threshold).fillna(False)
    return frame


def robust_price_outliers(price_observations: "pd.DataFrame", *, mad_multiplier: float = 5.0) -> "pd.DataFrame":
    required = ("hotel_id", "price_per_night")
    missing = [c for c in required if c not in price_observations.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    grouped = price_observations.groupby("hotel_id")["price_per_night"]
    hotel_median_price = grouped.transform("median")
    abs_dev = (price_observations["price_per_night"] - hotel_median_price).abs()
    price_mad = abs_dev.groupby(price_observations["hotel_id"]).transform("median")
    n_per_hotel = grouped.transform("size")
    robust_std = (price_mad * 1.4826).replace(0, np.nan)
    price_robust_z = abs_dev / robust_std
    is_price_outlier = ((n_per_hotel >= 5) & (price_robust_z >= mad_multiplier)).fillna(False)
    return pd.DataFrame({
        "hotel_median_price": hotel_median_price, "price_mad": price_mad,
        "price_robust_z": price_robust_z, "is_price_outlier": is_price_outlier,
    })


def hotel_price_dispersion(price_observations: "pd.DataFrame", *, min_observations: int = 5) -> "pd.DataFrame":
    required = ("hotel_id", "price_per_night")
    missing = [c for c in required if c not in price_observations.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    grouped = price_observations.groupby("hotel_id")["price_per_night"].agg(
        n_observations="size", median="median", mean="mean", std="std",
    ).reset_index()
    grouped = grouped[grouped["n_observations"] >= min_observations].copy()
    grouped["coefficient_of_variation"] = grouped["std"] / grouped["mean"]
    return grouped


def cohort_attrition_table(cohort_versions: list[dict]) -> "pd.DataFrame":
    if not cohort_versions:
        raise ValueError("cohort_versions rong")
    required = ("cohort_version", "effective_from_crawl_date", "size")
    missing = [c for c in required if c not in cohort_versions[0]]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    frame = pd.DataFrame(cohort_versions).sort_values("effective_from_crawl_date").reset_index(drop=True)
    frame["size_change"] = frame["size"].diff().fillna(0).astype(int)
    frame["change_type"] = "baseline"
    later = frame.index > 0
    frame.loc[later, "change_type"] = np.select(
        [frame.loc[later, "size_change"] < 0, frame.loc[later, "size_change"] > 0],
        ["attrition", "addition"], default="unchanged",
    )
    return frame


_TIME_DIFF_BUCKETS: tuple[tuple[float, float | None, str], ...] = (
    (0, 5, "0-5"), (6, 15, "6-15"), (16, 60, "16-60"), (61, None, "61+"),
)
TIME_DIFF_BUCKET_ORDER = tuple(label for _lo, _hi, label in _TIME_DIFF_BUCKETS)


def time_diff_minutes_bucket(minutes: float) -> str:
    if minutes < 0:
        raise ValueError(f"minutes={minutes} am - khong hop le")
    for lo, hi, label in _TIME_DIFF_BUCKETS:
        if minutes >= lo and (hi is None or minutes <= hi):
            return label
    raise AssertionError(f"khong bucket duoc minutes={minutes}")


def time_diff_minutes_bucket_series(minutes: "pd.Series") -> "pd.Series":
    if (minutes < 0).any():
        raise ValueError("co gia tri phut < 0 - kiem tra du lieu nguon truoc khi bucket")
    return minutes.map(time_diff_minutes_bucket).astype(
        pd.CategoricalDtype(categories=TIME_DIFF_BUCKET_ORDER, ordered=True)
    )


def collision_item_status_concordance(item_pairs: "pd.DataFrame") -> "pd.DataFrame":
    required = ("status_a", "status_b")
    missing = [c for c in required if c not in item_pairs.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    if item_pairs.empty:
        return pd.DataFrame(columns=["status_a", "status_b", "n_pairs"])
    return item_pairs.groupby(["status_a", "status_b"]).size().reset_index(name="n_pairs")


def collision_item_time_diff_stratification(item_pairs: "pd.DataFrame") -> "pd.DataFrame":
    required = ("observed_finish_a", "observed_finish_b")
    missing = [c for c in required if c not in item_pairs.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    if item_pairs.empty:
        return pd.DataFrame({"time_diff_bucket": list(TIME_DIFF_BUCKET_ORDER), "n_pairs": [0] * len(TIME_DIFF_BUCKET_ORDER)})
    diff_minutes = (
        (pd.to_datetime(item_pairs["observed_finish_a"]) - pd.to_datetime(item_pairs["observed_finish_b"]))
        .abs().dt.total_seconds() / 60.0
    )
    bucketed = time_diff_minutes_bucket_series(diff_minutes)
    return (
        bucketed.value_counts().reindex(TIME_DIFF_BUCKET_ORDER, fill_value=0)
        .rename_axis("time_diff_bucket").reset_index(name="n_pairs")
    )


def collision_option_time_diff_stratification(option_detail: "pd.DataFrame") -> "pd.DataFrame":
    required = ("observed_at_diff_minutes", "price_abs_diff")
    missing = [c for c in required if c not in option_detail.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    if option_detail.empty:
        return pd.DataFrame(columns=[
            "time_diff_bucket", "n_option_pairs", "n_exact_price_match", "exact_price_match_rate"])
    frame = option_detail.copy()
    frame["time_diff_bucket"] = time_diff_minutes_bucket_series(frame["observed_at_diff_minutes"])
    grouped = frame.groupby("time_diff_bucket", observed=True).agg(
        n_option_pairs=("price_abs_diff", "size"),
        n_exact_price_match=("price_abs_diff", lambda s: int((s == 0).sum())),
    ).reindex(TIME_DIFF_BUCKET_ORDER, fill_value=0).rename_axis("time_diff_bucket").reset_index()
    grouped["exact_price_match_rate"] = grouped["n_exact_price_match"] / grouped["n_option_pairs"].replace(0, np.nan)
    return grouped
