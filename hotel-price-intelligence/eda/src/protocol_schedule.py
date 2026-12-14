# Expected crawl schedule replayed from ownership and cohort manifests
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Mapping

import pandas as pd

import db


def expected_schedule(
    ownership_manifest_path: str | Path, cohort_history_path: str | Path, *, base_dir: str | Path,
    protocol_complete_through_date_by_source: Mapping[str, dt.date],
) -> "pd.DataFrame":
    db._ensure_backend_importable()
    from app.warehouse.cohort_manifest import load_cohort_history
    from app.warehouse.ownership_manifest import load_ownership_manifest

    manifest = load_ownership_manifest(ownership_manifest_path)
    cohort = load_cohort_history(cohort_history_path, base_dir=base_dir)

    rows: list[dict] = []
    for row in manifest.rows:
        window = manifest.planned_window(row.owner_source)
        if window is None:
            continue
        complete_through = protocol_complete_through_date_by_source.get(row.owner_source)
        window_end = min(window[1], complete_through) if complete_through is not None else window[1]
        if not (window[0] <= row.crawl_date <= window_end):
            continue
        for hotel_id in cohort.hotel_city:
            if not cohort.contains_at(hotel_id, row.crawl_date):
                continue
            rows.append({
                "owner_source": row.owner_source, "crawl_date": row.crawl_date,
                "schedule_slot": row.schedule_slot, "checkin_date": row.checkin_date, "hotel_id": hotel_id,
            })
    return pd.DataFrame(
        rows, columns=["owner_source", "crawl_date", "schedule_slot", "checkin_date", "hotel_id"]
    )


def classify_outcomes(
    expected: "pd.DataFrame", actual: "pd.DataFrame", *,
    source_run_dates: Mapping[str, set[dt.date]] | None = None,
) -> "pd.DataFrame":
    required_expected = ("owner_source", "crawl_date", "checkin_date", "hotel_id")
    required_actual = ("source_code", "crawl_date", "checkin_date", "hotel_id", "outcome")
    missing_e = [c for c in required_expected if c not in expected.columns]
    missing_a = [c for c in required_actual if c not in actual.columns]
    if missing_e:
        raise ValueError(f"expected thieu cot {missing_e}")
    if missing_a:
        raise ValueError(f"actual thieu cot {missing_a}")

    actual_renamed = actual.rename(columns={"source_code": "owner_source"})
    join_keys = ["owner_source", "crawl_date", "checkin_date", "hotel_id"]
    duplicated = actual_renamed.duplicated(subset=join_keys)
    if duplicated.any():
        raise ValueError(
            f"actual co {int(duplicated.sum())} dong trung khoa {join_keys} - du lieu bat thuong "
            f"(1 item phai resolve ownership DUNG 1 lan), kiem tra truoc khi merge de tranh nhan dong am tham."
        )

    merged = expected.merge(actual_renamed[[*join_keys, "outcome"]], on=join_keys, how="left")
    merged["outcome"] = merged["outcome"].fillna("missing_run")

    if source_run_dates is not None:
        run_rows = [
            {"owner_source": source, "crawl_date": crawl_date}
            for source, dates in source_run_dates.items() for crawl_date in dates
        ]
        run_dates_df = pd.DataFrame(run_rows, columns=["owner_source", "crawl_date"])
        run_dates_df["_has_run"] = True
        merged = merged.merge(run_dates_df, on=["owner_source", "crawl_date"], how="left")
        merged["_has_run"] = merged["_has_run"].fillna(False).astype(bool)
        missing_mask = merged["outcome"] == "missing_run"
        merged.loc[missing_mask & merged["_has_run"], "outcome"] = "missing_item_in_existing_run"
        merged.loc[missing_mask & ~merged["_has_run"], "outcome"] = "missing_source_run"
        merged = merged.drop(columns=["_has_run"])
    return merged


def resolve_effective_hotel_id(
    actual: "pd.DataFrame", cohort_history_path: str | Path, *, base_dir: str | Path,
) -> "pd.DataFrame":
    db._ensure_backend_importable()
    from app.scraper.url_utils import extract_hotel_slug
    from app.warehouse.cohort_manifest import load_cohort_history

    required = ("hotel_id", "source_hotel_link", "crawl_date")
    missing = [c for c in required if c not in actual.columns]
    if missing:
        raise ValueError(f"actual thieu cot {missing}")

    cohort = load_cohort_history(cohort_history_path, base_dir=base_dir)

    result = actual.copy()
    result["effective_hotel_id"] = result["hotel_id"]
    result["hotel_id_resolution"] = "original"
    result.loc[result["hotel_id"].isna(), "hotel_id_resolution"] = "unattributed"

    missing_idx = result.index[result["hotel_id"].isna()]
    for idx in missing_idx:
        link = result.at[idx, "source_hotel_link"]
        crawl_date = result.at[idx, "crawl_date"]
        slug = extract_hotel_slug(link)
        if slug and cohort.contains_at(slug, crawl_date):
            result.at[idx, "effective_hotel_id"] = slug
            result.at[idx, "hotel_id_resolution"] = "resolved_from_link"

    result["effective_city"] = result["effective_hotel_id"].map(cohort.hotel_city)

    return result


def summarize_unattributed(resolved_actual: "pd.DataFrame", *, sample_size: int = 10) -> "pd.DataFrame":
    required = ("source_code", "crawl_date", "hotel_id_resolution", "source_link_hash")
    missing = [c for c in required if c not in resolved_actual.columns]
    if missing:
        raise ValueError(f"resolved_actual thieu cot {missing}")

    columns = ["source_code", "crawl_date", "n_unattributed_errors", "sample_keys"]
    unattributed = resolved_actual[resolved_actual["hotel_id_resolution"] == "unattributed"]
    if unattributed.empty:
        return pd.DataFrame(columns=columns)

    rows: list[dict] = []
    for (source_code, crawl_date), group in unattributed.groupby(["source_code", "crawl_date"]):
        samples = group["source_link_hash"].drop_duplicates().head(sample_size).tolist()
        rows.append({
            "source_code": source_code, "crawl_date": crawl_date,
            "n_unattributed_errors": len(group), "sample_keys": json.dumps(samples),
        })
    return pd.DataFrame(rows, columns=columns).sort_values(["source_code", "crawl_date"]).reset_index(drop=True)
