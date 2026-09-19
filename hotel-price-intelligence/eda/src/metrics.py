# Pandas metrics on summarized tables: lead-time buckets, item status rates, coverage
from __future__ import annotations

import numpy as np
import pandas as pd

HORIZON_DAYS: tuple[int, ...] = (1, 3, 7, 14)

LEAD_TIME_BUCKETS: tuple[tuple[int, int | None, str], ...] = (
    (0, 0, "0"), (1, 3, "1-3"), (4, 7, "4-7"), (8, 14, "8-14"),
    (15, 30, "15-30"), (31, 60, "31-60"), (61, None, "61+"),
)
LEAD_TIME_BUCKET_ORDER = tuple(label for _lo, _hi, label in LEAD_TIME_BUCKETS)
INVALID_LEAD_TIME_BUCKET = "(invalid)"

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


def order_lead_time_bucket_rows(df: "pd.DataFrame", *, column: str = "lead_time_bucket",
                                order: tuple[str, ...] = LEAD_TIME_BUCKET_ORDER) -> "pd.DataFrame":
    rank = {label: index for index, label in enumerate(order)}
    keys = df[column].map(lambda value: rank.get(value, len(order)))
    return df.assign(_rank=keys).sort_values(["_rank", column], kind="stable").drop(columns="_rank").reset_index(drop=True)


TERMINAL_ITEM_STATUSES: tuple[str, ...] = ("success", "sold_out", "not_bookable", "partial", "error")
ITEM_STATUS_COUNT_COLUMNS: tuple[str, ...] = tuple(f"n_{status}" for status in TERMINAL_ITEM_STATUSES)


def finalize_item_status_counts(counts: "pd.DataFrame", group_cols: "list[str] | tuple[str, ...]" = ()) -> "pd.DataFrame":
    count_columns = [*ITEM_STATUS_COUNT_COLUMNS, "n_items"]
    missing = [c for c in [*group_cols, *count_columns] if c not in counts.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    frame = counts.copy()
    for column in count_columns:
        frame[column] = frame[column].fillna(0).astype("int64")
    status_total = frame[list(ITEM_STATUS_COUNT_COLUMNS)].sum(axis=1)
    bad = frame["n_items"] != status_total
    if bad.any():
        raise ValueError(
            f"{int(bad.sum())} nhom co n_items != tong 5 status terminal {TERMINAL_ITEM_STATUSES} - co item khong terminal "
            f"(queued/running) hoac status la lot vao: {frame.loc[bad].head(3).to_dict('records')}"
        )
    return frame[[*group_cols, *count_columns]]


def item_status_rates(counts: "pd.DataFrame") -> "pd.DataFrame":
    if "n_items" not in counts.columns:
        raise ValueError("thieu cot bat buoc 'n_items'")
    out = counts.copy()
    denominator = out["n_items"].replace(0, np.nan)
    for status in TERMINAL_ITEM_STATUSES:
        out[f"{status}_rate"] = out[f"n_{status}"] / denominator
    return out


def status_present_report(overall_counts: "pd.DataFrame") -> dict[str, int]:
    row = overall_counts.iloc[0]
    return {status: int(row[f"n_{status}"]) for status in TERMINAL_ITEM_STATUSES}


def item_status_counts_from_rows(
    items: "pd.DataFrame", *, group_cols: "tuple[str, ...] | list[str]" = (),
) -> "pd.DataFrame":
    group_cols = list(group_cols)
    required = ["item_status", *group_cols]
    missing = [c for c in required if c not in items.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    unknown = set(items["item_status"].dropna().unique()) - set(TERMINAL_ITEM_STATUSES)
    if unknown:
        raise ValueError(f"item_status ngoai tap terminal {TERMINAL_ITEM_STATUSES}: {sorted(unknown)}")

    if group_cols:
        if items.empty:
            return pd.DataFrame(columns=[*group_cols, *ITEM_STATUS_COUNT_COLUMNS, "n_items"])
        grouped = (
            items.groupby([*group_cols, "item_status"], dropna=False).size()
            .unstack("item_status", fill_value=0)
            .reindex(columns=TERMINAL_ITEM_STATUSES, fill_value=0)
            .rename(columns={status: f"n_{status}" for status in TERMINAL_ITEM_STATUSES})
            .reset_index()
        )
    else:
        counts = items["item_status"].value_counts()
        grouped = pd.DataFrame([{
            f"n_{status}": int(counts.get(status, 0)) for status in TERMINAL_ITEM_STATUSES
        }])
    grouped["n_items"] = grouped[list(ITEM_STATUS_COUNT_COLUMNS)].sum(axis=1)
    return finalize_item_status_counts(grouped, group_cols)


def active_hotels_from_effective_items(items: "pd.DataFrame", *, by_city: bool = False) -> "pd.DataFrame":
    required = ["source_code", "crawl_date", "effective_hotel_id", "effective_city"]
    missing = [c for c in required if c not in items.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    frame = items[items["effective_hotel_id"].notna()].copy()
    group_cols = ["source_code", "crawl_date"] + (["effective_city"] if by_city else [])
    output_cols = ["source_code", "vn_crawl_date"] + (["city"] if by_city else []) + ["n_active_hotels"]
    if frame.empty:
        return pd.DataFrame(columns=output_cols)
    if by_city:
        frame["effective_city"] = frame["effective_city"].fillna("(unknown)")
    out = frame.groupby(group_cols, dropna=False)["effective_hotel_id"].nunique().reset_index(name="n_active_hotels")
    out = out.rename(columns={"crawl_date": "vn_crawl_date", "effective_city": "city"})
    out["n_active_hotels"] = out["n_active_hotels"].astype("int64")
    return out[output_cols].sort_values(output_cols[:-1]).reset_index(drop=True)


def item_coverage_count(items: "pd.DataFrame", *, group_cols: "tuple[str, ...] | list[str]") -> "pd.DataFrame":
    group_cols = list(group_cols)
    missing = [c for c in group_cols if c not in items.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    if items.empty:
        return pd.DataFrame(columns=[*group_cols, "n_items"])
    return (
        items.groupby(group_cols, dropna=False).size().reset_index(name="n_items")
        .sort_values(group_cols).reset_index(drop=True)
    )


def collision_pairs_from_effective_items(items: "pd.DataFrame") -> "pd.DataFrame":
    required = (
        "item_id", "source_code", "crawl_date", "checkin_date", "effective_hotel_id",
        "item_status", "ownership_status", "item_finished_at",
    )
    missing = [c for c in required if c not in items.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    output = [
        "source_a", "source_b", "item_id_a", "item_id_b", "vn_crawl_date", "hotel_id",
        "checkin_date", "status_a", "status_b", "ownership_status_a", "ownership_status_b",
        "observed_finish_a", "observed_finish_b",
    ]
    base = items[items["effective_hotel_id"].notna()].copy()
    key = ["crawl_date", "effective_hotel_id", "checkin_date"]
    if base.empty:
        return pd.DataFrame(columns=output)
    selected = base[["item_id", "source_code", *key, "item_status", "ownership_status", "item_finished_at"]]
    pairs = selected.merge(selected, on=key, suffixes=("_a", "_b"))
    pairs = pairs[pairs["source_code_a"] < pairs["source_code_b"]].copy()
    if pairs.empty:
        return pd.DataFrame(columns=output)
    pairs = pairs.rename(columns={
        "source_code_a": "source_a", "source_code_b": "source_b",
        "crawl_date": "vn_crawl_date", "effective_hotel_id": "hotel_id",
        "item_status_a": "status_a", "item_status_b": "status_b",
        "item_finished_at_a": "observed_finish_a", "item_finished_at_b": "observed_finish_b",
    })
    return pairs[output].sort_values(
        ["vn_crawl_date", "hotel_id", "checkin_date", "source_a", "source_b"]
    ).reset_index(drop=True)


def _rate_from_counts(
    aggregated: "pd.DataFrame", *, n_col: str, n_true_col: str, rate_col: str,
) -> "pd.DataFrame":
    missing = [c for c in (n_col, n_true_col) if c not in aggregated.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    result = aggregated.copy()
    result[rate_col] = result[n_true_col] / result[n_col].replace(0, np.nan)
    return result


def exact_approved_key_observation_coverage(aggregated: "pd.DataFrame") -> "pd.DataFrame":
    return _rate_from_counts(aggregated, n_col="n_observations", n_true_col="n_matched", rate_col="match_rate")


def series_with_approved_reference_coverage(aggregated: "pd.DataFrame") -> "pd.DataFrame":
    return _rate_from_counts(
        aggregated, n_col="n_observations", n_true_col="n_series_has_reference", rate_col="series_reference_rate"
    )


def item_level_exact_reference_availability(aggregated: "pd.DataFrame") -> "pd.DataFrame":
    return _rate_from_counts(aggregated, n_col="n_items", n_true_col="n_items_matched", rate_col="availability_rate")


def missingness_overall(by_source: "pd.DataFrame") -> "pd.DataFrame":
    required = ("field_group", "field", "n_null", "n_total")
    missing = [c for c in required if c not in by_source.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    grouped = by_source.groupby(["field_group", "field"], as_index=False, sort=False)[["n_null", "n_total"]].sum()
    grouped["null_rate"] = grouped["n_null"] / grouped["n_total"].replace(0, np.nan)
    return grouped


def evidence_runs_share(distribution: "pd.DataFrame", *, group_cols: "tuple[str, ...]" = ()) -> "pd.DataFrame":
    required = ("evidence_runs_bucket", "n_series")
    missing = [c for c in required if c not in distribution.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    frame = distribution.copy()
    keys = list(group_cols)
    if not keys:
        frame["_all"] = "all"
        keys = ["_all"]
    grouped = frame.groupby(keys).apply(
        lambda g: pd.Series({
            "n_series": int(g["n_series"].sum()),
            "n_series_ge3": int(g.loc[g["evidence_runs_bucket"] == "3+", "n_series"].sum()),
        }), include_groups=False,
    ).reset_index()
    grouped["share_ge3"] = grouped["n_series_ge3"] / grouped["n_series"].replace(0, np.nan)
    return grouped.drop(columns="_all") if "_all" in grouped.columns else grouped


FACTS_JOINT_COLUMNS = ("n_observed_days", "max_gap_days", "n_series", "n_reappearance_events", "sum_span_days")
FACTS_SERIES_COLUMNS = (
    "hotel_id", "checkin_date", "canonical_series_id", "n_observed_days", "first_observed",
    "last_observed", "span_days", "max_gap_days", "median_gap_days", "n_reappearance_events",
)


def _require_facts(facts: "pd.DataFrame") -> None:
    required = (*FACTS_SERIES_COLUMNS, *(f"n_pairs_h{k}" for k in HORIZON_DAYS))
    missing = [c for c in required if c not in facts.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")


def turnover_joint(facts: "pd.DataFrame") -> "pd.DataFrame":
    _require_facts(facts)
    if facts.empty:
        columns = [*FACTS_JOINT_COLUMNS, *(f"n_pairs_h{k}" for k in HORIZON_DAYS),
                   *(f"n_series_pair_h{k}" for k in HORIZON_DAYS)]
        return pd.DataFrame(columns=columns)
    frame = facts.copy()
    for k in HORIZON_DAYS:
        frame[f"n_series_pair_h{k}"] = (frame[f"n_pairs_h{k}"] > 0).astype("int64")
    aggregations = {
        "n_series": ("canonical_series_id", "size"),
        "n_reappearance_events": ("n_reappearance_events", "sum"),
        "sum_span_days": ("span_days", "sum"),
    }
    for k in HORIZON_DAYS:
        aggregations[f"n_pairs_h{k}"] = (f"n_pairs_h{k}", "sum")
        aggregations[f"n_series_pair_h{k}"] = (f"n_series_pair_h{k}", "sum")
    return (
        frame.groupby(["n_observed_days", "max_gap_days"], as_index=False).agg(**aggregations)
        .sort_values(["n_observed_days", "max_gap_days"]).reset_index(drop=True)
    )


def turnover_sample_rows(facts: "pd.DataFrame", *, limit: int = 200) -> "pd.DataFrame":
    _require_facts(facts)
    return (
        facts.sort_values(
            ["max_gap_days", "n_observed_days", "hotel_id", "checkin_date", "canonical_series_id"],
            ascending=[False, False, True, True, True], kind="stable",
        )
        .head(limit)[list(FACTS_SERIES_COLUMNS)].reset_index(drop=True)
    )


def readiness_by_horizon(facts: "pd.DataFrame", *, horizons: tuple[int, ...] = HORIZON_DAYS) -> "pd.DataFrame":
    _require_facts(facts)
    n_series = int(len(facts))
    rows = []
    for k in horizons:
        column = f"n_pairs_h{k}"
        if column not in facts.columns:
            raise ValueError(f"thieu cot {column}")
        rows.append({
            "horizon_days": k, "theoretical_date_pairs": int(facts[column].sum()),
            "series_with_pair": int((facts[column] > 0).sum()), "n_series": n_series,
            "actual_causal_labels": pd.NA, "actual_status": "not_available",
        })
    return pd.DataFrame(rows)


def median_gap_days_by_series(presence: "pd.DataFrame") -> "pd.DataFrame":
    missing = [c for c in ("canonical_series_id", "d") if c not in presence.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    frame = presence.copy()
    frame["d"] = pd.to_datetime(frame["d"])
    frame = frame.sort_values(["canonical_series_id", "d"])
    frame["gap"] = frame.groupby("canonical_series_id")["d"].diff().dt.days
    return frame.groupby("canonical_series_id")["gap"].median().reset_index(name="median_gap_days")


def turnover_by_observed_days(joint: "pd.DataFrame") -> "pd.DataFrame":
    required = ("n_observed_days", "max_gap_days", "n_series", "n_reappearance_events", "sum_span_days")
    missing = [c for c in required if c not in joint.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    frame = joint.assign(
        n_series_with_reappearance=lambda d: d["n_series"].where(d["max_gap_days"] > 1, 0),
        sum_observed_days=lambda d: d["n_observed_days"] * d["n_series"],
    )
    grouped = frame.groupby("n_observed_days", as_index=False).agg(
        n_series=("n_series", "sum"), n_series_with_reappearance=("n_series_with_reappearance", "sum"),
        n_reappearance_events=("n_reappearance_events", "sum"), sum_span_days=("sum_span_days", "sum"),
        sum_observed_days=("sum_observed_days", "sum"),
    )
    grouped["mean_span_days"] = grouped["sum_span_days"] / grouped["n_series"].replace(0, np.nan)
    grouped["observed_fraction_of_span"] = grouped["sum_observed_days"] / grouped["sum_span_days"].replace(0, np.nan)
    grouped["reappearance_rate"] = grouped["n_series_with_reappearance"] / grouped["n_series"].replace(0, np.nan)
    return grouped[["n_observed_days", "n_series", "n_series_with_reappearance", "reappearance_rate", "n_reappearance_events",
                    "mean_span_days", "observed_fraction_of_span"]]


def max_gap_distribution(joint: "pd.DataFrame") -> "pd.DataFrame":
    required = ("max_gap_days", "n_series")
    missing = [c for c in required if c not in joint.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    grouped = joint.groupby("max_gap_days", as_index=False)["n_series"].sum()
    grouped["share_of_series"] = grouped["n_series"] / grouped["n_series"].sum() if grouped["n_series"].sum() else np.nan
    return grouped


def median_gap_distribution(facts: "pd.DataFrame") -> "pd.DataFrame":
    _require_facts(facts)
    if facts.empty:
        return pd.DataFrame(columns=["median_gap_days", "n_series", "share_of_series"])
    grouped = facts.groupby("median_gap_days", as_index=False).size().rename(columns={"size": "n_series"})
    grouped["share_of_series"] = grouped["n_series"] / grouped["n_series"].sum()
    return grouped.sort_values("median_gap_days").reset_index(drop=True)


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


def protocol_outcome_rates_by_source_date(classified: "pd.DataFrame") -> "pd.DataFrame":
    counts = protocol_continuity(classified, group_cols=("owner_source", "crawl_date"))
    failure_cols = [c for c in PROTOCOL_ITEM_OUTCOMES if c.startswith("owner_failure_status_")]
    missing_cols = [c for c in PROTOCOL_ITEM_OUTCOMES if c.startswith("missing_")]
    out = pd.DataFrame({
        "owner_source": counts["owner_source"], "crawl_date": counts["crawl_date"], "n_scheduled": counts["n_scheduled"],
        "n_owner_success": counts["owner_success"], "n_owner_failure": counts[failure_cols].sum(axis=1),
        "n_missing": counts[missing_cols].sum(axis=1),
    })
    denominator = out["n_scheduled"].replace(0, np.nan)
    out["owner_success_rate"] = out["n_owner_success"] / denominator
    out["owner_failure_rate"] = out["n_owner_failure"] / denominator
    out["missing_rate"] = out["n_missing"] / denominator
    return out.sort_values(["owner_source", "crawl_date"]).reset_index(drop=True)


def finish_hour_distribution(run_duration: "pd.DataFrame") -> "pd.DataFrame":
    required = ("source_code", "finished_at_vn")
    missing = [c for c in required if c not in run_duration.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    frame = run_duration.copy()
    frame["finish_hour_vn"] = pd.to_datetime(frame["finished_at_vn"]).dt.hour
    return frame.groupby(["source_code", "finish_hour_vn"]).size().reset_index(name="n_runs")


_ANOMALY_RATE_COLUMNS = ("error_rate", "sold_out_rate", "not_bookable_rate")


def daily_operational_anomaly_flags(
    day_counts: "pd.DataFrame", run_duration: "pd.DataFrame", *, z_threshold: float = 2.0,
) -> "pd.DataFrame":
    for name, frame, required in (
        ("day_counts", day_counts, ("source_code", "vn_crawl_date", "n_items", "n_sold_out", "n_not_bookable", "n_error")),
        ("run_duration", run_duration, ("source_code", "vn_crawl_date", "duration_minutes")),
    ):
        missing = [c for c in required if c not in frame.columns]
        if missing:
            raise ValueError(f"{name} thieu cot bat buoc {missing}")
    duration_by_day = run_duration.groupby(["source_code", "vn_crawl_date"], as_index=False).agg(
        n_runs=("duration_minutes", "size"), duration_minutes=("duration_minutes", "sum"))
    merged = day_counts.merge(duration_by_day, on=["source_code", "vn_crawl_date"], how="left")
    denominator = merged["n_items"].replace(0, np.nan)
    merged["error_rate"] = merged["n_error"] / denominator
    merged["sold_out_rate"] = merged["n_sold_out"] / denominator
    merged["not_bookable_rate"] = merged["n_not_bookable"] / denominator
    flag_sources = {"duration_minutes": "is_duration_anomalous", "error_rate": "is_error_rate_anomalous",
                    "sold_out_rate": "is_sold_out_rate_anomalous", "not_bookable_rate": "is_not_bookable_rate_anomalous"}
    for column, flag in flag_sources.items():
        grouped = merged.groupby("source_code")[column]
        std = grouped.transform("std").replace(0, np.nan)
        enough_days = grouped.transform("count") >= 3
        z = (merged[column] - grouped.transform("mean")) / std
        merged[f"{column}_z"] = z.where(enough_days)
        merged[flag] = (merged[f"{column}_z"].abs() >= z_threshold).fillna(False).astype(bool)
    merged["is_any_anomalous"] = merged[list(flag_sources.values())].any(axis=1)
    return merged.sort_values(["source_code", "vn_crawl_date"]).reset_index(drop=True)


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
    if minutes < 6:
        return "0-5"
    if minutes < 16:
        return "6-15"
    if minutes < 61:
        return "16-60"
    return "61+"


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
        return pd.DataFrame(columns=["status_a", "status_b", "n_pairs", "is_concordant"])
    out = item_pairs.groupby(["status_a", "status_b"]).size().reset_index(name="n_pairs")
    out["is_concordant"] = out["status_a"] == out["status_b"]
    return out


def collision_item_summary(item_pairs: "pd.DataFrame") -> "pd.DataFrame":
    required = ("status_a", "status_b")
    missing = [c for c in required if c not in item_pairs.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    n_pairs = len(item_pairs)
    concordant = int((item_pairs["status_a"] == item_pairs["status_b"]).sum()) if n_pairs else 0
    success_success = int(((item_pairs["status_a"] == "success") & (item_pairs["status_b"] == "success")).sum()) if n_pairs else 0
    return pd.DataFrame([{
        "n_collision_item_pairs": n_pairs, "n_status_concordant": concordant, "n_status_disagreement": n_pairs - concordant,
        "status_disagreement_rate": ((n_pairs - concordant) / n_pairs) if n_pairs else np.nan,
        "n_success_success_pairs": success_success,
    }])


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


def collision_option_summary(option_detail: "pd.DataFrame") -> "pd.DataFrame":
    required = (
        "price_abs_diff", "price_relative_diff", "currency_concordant",
        "breakfast_included_concordant", "free_cancellation_concordant",
        "cancellation_policy_concordant", "price_includes_tax_concordant",
        "taxes_fees_state", "taxes_fees_concordant", "taxes_fees_abs_diff",
    )
    missing = [c for c in required if c not in option_detail.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    n = len(option_detail)
    if n == 0:
        return pd.DataFrame([{
            "n_option_pairs": 0, "n_exact_price_match": 0, "exact_price_match_rate": np.nan,
            "median_price_abs_diff": np.nan, "mean_price_abs_diff": np.nan, "max_price_abs_diff": np.nan,
            "median_price_relative_diff": np.nan, "mean_price_relative_diff": np.nan, "max_price_relative_diff": np.nan,
            "currency_concordance_rate": np.nan, "breakfast_included_concordance_rate": np.nan,
            "free_cancellation_concordance_rate": np.nan, "cancellation_policy_concordance_rate": np.nan,
            "price_includes_tax_concordance_rate": np.nan, "taxes_fees_concordance_rate": np.nan,
            "n_taxes_both_null": 0, "n_taxes_one_null": 0, "n_taxes_both_present": 0,
            "median_taxes_fees_abs_diff": np.nan, "mean_taxes_fees_abs_diff": np.nan,
            "max_taxes_fees_abs_diff": np.nan,
        }])
    absolute = option_detail["price_abs_diff"].astype(float)
    relative = option_detail["price_relative_diff"].astype(float)
    exact = int((absolute == 0).sum())
    tax_states = option_detail["taxes_fees_state"].value_counts()
    tax_present = option_detail.loc[
        option_detail["taxes_fees_state"] == "both_present", "taxes_fees_abs_diff"
    ].astype(float)
    return pd.DataFrame([{
        "n_option_pairs": n, "n_exact_price_match": exact, "exact_price_match_rate": exact / n,
        "median_price_abs_diff": absolute.median(), "mean_price_abs_diff": absolute.mean(), "max_price_abs_diff": absolute.max(),
        "median_price_relative_diff": relative.median(), "mean_price_relative_diff": relative.mean(),
        "max_price_relative_diff": relative.max(),
        "currency_concordance_rate": float(option_detail["currency_concordant"].astype(bool).mean()),
        "breakfast_included_concordance_rate": float(option_detail["breakfast_included_concordant"].astype(bool).mean()),
        "free_cancellation_concordance_rate": float(option_detail["free_cancellation_concordant"].astype(bool).mean()),
        "cancellation_policy_concordance_rate": float(option_detail["cancellation_policy_concordant"].astype(bool).mean()),
        "price_includes_tax_concordance_rate": float(option_detail["price_includes_tax_concordant"].astype(bool).mean()),
        "taxes_fees_concordance_rate": float(option_detail["taxes_fees_concordant"].astype(bool).mean()),
        "n_taxes_both_null": int(tax_states.get("both_null", 0)),
        "n_taxes_one_null": int(tax_states.get("one_null", 0)),
        "n_taxes_both_present": int(tax_states.get("both_present", 0)),
        "median_taxes_fees_abs_diff": tax_present.median() if len(tax_present) else np.nan,
        "mean_taxes_fees_abs_diff": tax_present.mean() if len(tax_present) else np.nan,
        "max_taxes_fees_abs_diff": tax_present.max() if len(tax_present) else np.nan,
    }])


def collision_option_time_diff_stratification(option_detail: "pd.DataFrame") -> "pd.DataFrame":
    required = ("observed_at_diff_minutes", "price_abs_diff")
    missing = [c for c in required if c not in option_detail.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    columns = ["time_diff_bucket", "n_option_pairs", "n_exact_price_match", "exact_price_match_rate"]
    if option_detail.empty:
        return pd.DataFrame({
            "time_diff_bucket": list(TIME_DIFF_BUCKET_ORDER), "n_option_pairs": [0] * len(TIME_DIFF_BUCKET_ORDER),
            "n_exact_price_match": [0] * len(TIME_DIFF_BUCKET_ORDER),
            "exact_price_match_rate": [np.nan] * len(TIME_DIFF_BUCKET_ORDER),
        })[columns]
    frame = option_detail.copy()
    frame["time_diff_bucket"] = time_diff_minutes_bucket_series(frame["observed_at_diff_minutes"].astype(float))
    grouped = frame.groupby("time_diff_bucket", observed=True).agg(
        n_option_pairs=("price_abs_diff", "size"),
        n_exact_price_match=("price_abs_diff", lambda s: int((s == 0).sum())),
    ).reindex(TIME_DIFF_BUCKET_ORDER, fill_value=0).rename_axis("time_diff_bucket").reset_index()
    grouped["exact_price_match_rate"] = grouped["n_exact_price_match"] / grouped["n_option_pairs"].replace(0, np.nan)
    return grouped[columns]


def collision_option_coverage_summary(pair_coverage: "pd.DataFrame") -> "pd.DataFrame":
    required = ("option_jaccard", "n_shared_options", "n_union_options", "n_ambiguous_shared_keys", "n_duplicate_canonical_keys")
    missing = [c for c in required if c not in pair_coverage.columns]
    if missing:
        raise ValueError(f"thieu cot bat buoc {missing}")
    n = len(pair_coverage)
    if n == 0:
        return pd.DataFrame([{
            "n_success_success_pairs": 0, "mean_option_jaccard": np.nan, "median_option_jaccard": np.nan,
            "n_pairs_identical_option_sets": 0, "n_pairs_disjoint_option_sets": 0,
            "total_shared_options": 0, "total_union_options": 0, "total_ambiguous_shared_keys": 0,
            "total_duplicate_canonical_keys": 0,
        }])
    jaccard = pair_coverage["option_jaccard"].astype(float)
    return pd.DataFrame([{
        "n_success_success_pairs": n, "mean_option_jaccard": jaccard.mean(), "median_option_jaccard": jaccard.median(),
        "n_pairs_identical_option_sets": int((jaccard == 1.0).sum()), "n_pairs_disjoint_option_sets": int((jaccard == 0.0).sum()),
        "total_shared_options": int(pair_coverage["n_shared_options"].sum()),
        "total_union_options": int(pair_coverage["n_union_options"].sum()),
        "total_ambiguous_shared_keys": int(pair_coverage["n_ambiguous_shared_keys"].sum()),
        "total_duplicate_canonical_keys": int(pair_coverage["n_duplicate_canonical_keys"].sum()),
    }])
