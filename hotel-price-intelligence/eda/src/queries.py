# Catalog of read-only SQL metrics run against the warehouse for EDA
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any, Callable

import pandas as pd

import contracts
import db
import metrics
import timezone

CoreTable = str

CATALOG_VERSION = "eda-catalog-1.0.0"


@dataclass(frozen=True)
class Metric:
    metric_id: str
    title: str
    grain: str
    scope: str
    numerator: str
    denominator: str
    output_schema: tuple[str, ...]
    fn: Callable[..., "pd.DataFrame"]


CATALOG: dict[str, Metric] = {}


class MetricSchemaError(ValueError):
    pass


def _register(metric_id: str, *, title: str, grain: str, scope: str, numerator: str, denominator: str,
             output_schema: tuple[str, ...]):
    def deco(fn):
        if metric_id in CATALOG:
            raise KeyError(f"metric_id {metric_id!r} da dang ky - trung ten")
        CATALOG[metric_id] = Metric(metric_id, title, grain, scope, numerator, denominator, output_schema, fn)
        return fn
    return deco


def run_metric(metric_id: str, conn, snapshot: db.WarehouseSnapshot, **kwargs) -> "pd.DataFrame":
    if metric_id not in CATALOG:
        raise KeyError(f"metric_id {metric_id!r} chua dang ky trong CATALOG")
    metric = CATALOG[metric_id]
    df = metric.fn(conn, snapshot, **kwargs)
    actual_cols, expected_cols = set(df.columns), set(metric.output_schema)
    if actual_cols != expected_cols:
        raise MetricSchemaError(
            f"metric {metric_id!r}: cot tra ve {sorted(actual_cols)} KHONG khop output_schema da khai bao "
            f"{sorted(expected_cols)} - thieu {sorted(expected_cols - actual_cols)}, "
            f"thua {sorted(actual_cols - expected_cols)}."
        )
    return df


@_register(
    "preflight_core_counts", title="So dong 4 bang core + curated keys, doi soat voi validation report",
    grain="warehouse (1 dong)", scope="RAW", numerator="COUNT(*) tuyet doi", denominator="khong co",
    output_schema=("hotels", "crawl_runs", "crawl_run_items", "price_observations", "curated_observation_keys"),
)
def preflight_core_counts(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT (SELECT COUNT(*) FROM hotels) hotels, (SELECT COUNT(*) FROM crawl_runs) crawl_runs,
               (SELECT COUNT(*) FROM crawl_run_items) crawl_run_items,
               (SELECT COUNT(*) FROM price_observations) price_observations,
               (SELECT COUNT(*) FROM curated_observation_keys) curated_observation_keys
    """
    return db.read_sql(conn, sql)


@_register(
    "preflight_non_terminal_runs_items", title="Run/item chua terminal (queued/running) - PHAI = 0",
    grain="warehouse (1 dong)", scope="RAW", numerator="COUNT(*) tuyet doi", denominator="khong co",
    output_schema=("non_terminal_runs", "non_terminal_items"),
)
def preflight_non_terminal_runs_items(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT (SELECT COUNT(*) FROM crawl_runs WHERE status NOT IN ('completed','failed')) non_terminal_runs,
               (SELECT COUNT(*) FROM crawl_run_items WHERE status IN ('queued','running')) non_terminal_items
    """
    return db.read_sql(conn, sql)


@_register(
    "ownership_by_source_status_reason", title="Item theo (source, ownership_status, exclusion_reason)",
    grain="item", scope="RAW",
    numerator="COUNT(*) trong tung nhom", denominator="tong item RAW cua dung batch (bang ky mau)",
    output_schema=("source_code", "ownership_status", "exclusion_reason", "n_items"),
)
def ownership_by_source_status_reason(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT source_code, ownership_status, exclusion_reason, COUNT(*) n_items
        FROM etl_item_map WHERE import_batch_id=%s AND include_eda_raw=TRUE
        GROUP BY 1, 2, 3 ORDER BY 1, 2, 3
    """
    return db.read_sql(conn, sql, (snapshot.batch_id,))


@_register(
    "run_item_observation_by_source_crawl_date", title="Run/item/observation theo nguon + ngay crawl (VN)",
    grain="source x vn_crawl_date", scope="RAW",
    numerator="COUNT(*) tuyet doi", denominator="khong co (bang mo ta, khong phai ty le)",
    output_schema=("source_code", "vn_crawl_date", "runs", "items", "observations"),
)
def run_item_observation_by_source_crawl_date(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT rm.source_code, DATE(CONVERT_TZ(r.started_at,'+00:00','+07:00')) vn_crawl_date,
               COUNT(DISTINCT r.id) runs, COUNT(DISTINCT i.id) items, COUNT(po.record_id) observations
        FROM crawl_runs r
        JOIN etl_run_map rm ON rm.warehouse_run_id=r.id AND rm.import_batch_id=%s AND rm.include_eda_raw=TRUE
        JOIN crawl_run_items i ON i.crawl_run_id=r.id
        JOIN etl_item_map m ON m.warehouse_item_id=i.id AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
        LEFT JOIN price_observations po ON po.crawl_run_item_id=i.id
        GROUP BY 1, 2 ORDER BY 1, 2
    """
    return db.read_sql(conn, sql, (snapshot.batch_id, snapshot.batch_id))


@_register(
    "main_item_status",
    title="Item MAIN (moi item 1 dong, status terminal, kem crawl_date/lead_time) - input cho "
          "item_availability_rates theo nhieu chieu (city/checkin_month/lead_time/crawl_date)",
    grain="item", scope="MAIN",
    numerator="n/a - day la du lieu tho cho metrics.item_availability_rates", denominator="n/a",
    output_schema=("item_id", "status", "source_code", "hotel_id", "checkin_date", "city", "crawl_date", "lead_time"),
)
def main_item_status(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT i.id item_id, i.status, m.source_code, i.hotel_id, i.checkin_date, h.city,
               DATE(CONVERT_TZ(r.started_at,'+00:00','+07:00')) crawl_date,
               DATEDIFF(i.checkin_date, DATE(CONVERT_TZ(r.started_at,'+00:00','+07:00'))) lead_time
        FROM crawl_run_items i
        JOIN etl_item_map m ON m.warehouse_item_id=i.id AND m.import_batch_id=%s AND m.include_eda_main=TRUE
        JOIN crawl_runs r ON r.id=i.crawl_run_id
        LEFT JOIN hotels h ON h.hotel_id=i.hotel_id
    """
    return db.read_sql(conn, sql, (snapshot.batch_id,))


@_register(
    "reference_observation_match_main",
    title="Exact approved-key coverage theo lead_time_bucket (scope MAIN) - aggregate THANG trong SQL",
    grain="lead_time_bucket", scope="MAIN",
    numerator="SUM(observation co canonical key = mot reference approved cua dung (hotel_id, checkin_date))",
    denominator="COUNT(*) observation MAIN khong sold-out trong bucket",
    output_schema=("lead_time_bucket", "n_observations", "n_matched"),
)
def reference_observation_match_main(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    bucket_case = metrics.lead_time_bucket_sql_case("po.lead_time")
    sql = f"""
        SELECT {bucket_case} lead_time_bucket, COUNT(*) n_observations, SUM(r.id IS NOT NULL) n_matched
        FROM price_observations po
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_main=TRUE
        JOIN curated_observation_keys cok ON cok.record_id=po.record_id
        LEFT JOIN hotel_reference_rooms r ON r.hotel_id=po.hotel_id AND r.checkin_date=po.checkin_date
         AND r.status='approved' AND r.room_identity_key=cok.canonical_room_key
         AND r.rate_plan_key=cok.canonical_rate_key
        WHERE po.is_sold_out=0
        GROUP BY 1
    """
    return db.read_sql(conn, sql, (snapshot.batch_id,))


@_register(
    "reference_observation_match_raw",
    title="Nhu tren nhung scope RAW/toan bo non-sold-out (phu luc doi chieu the project rules) - aggregate THANG trong SQL",
    grain="lead_time_bucket", scope="RAW",
    numerator="SUM(observation co canonical key = mot reference approved cua dung (hotel_id, checkin_date))",
    denominator="COUNT(*) observation RAW khong sold-out trong bucket (bao gom ca off-plan/duplicate/pre-protocol)",
    output_schema=("lead_time_bucket", "n_observations", "n_matched"),
)
def reference_observation_match_raw(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    bucket_case = metrics.lead_time_bucket_sql_case("po.lead_time")
    sql = f"""
        SELECT {bucket_case} lead_time_bucket, COUNT(*) n_observations, SUM(r.id IS NOT NULL) n_matched
        FROM price_observations po
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
        JOIN curated_observation_keys cok ON cok.record_id=po.record_id
        LEFT JOIN hotel_reference_rooms r ON r.hotel_id=po.hotel_id AND r.checkin_date=po.checkin_date
         AND r.status='approved' AND r.room_identity_key=cok.canonical_room_key
         AND r.rate_plan_key=cok.canonical_rate_key
        WHERE po.is_sold_out=0
        GROUP BY 1
    """
    return db.read_sql(conn, sql, (snapshot.batch_id,))


def _series_exists_coverage_sql(bucket_case: str) -> str:
    return f"""
        SELECT {bucket_case} lead_time_bucket, COUNT(*) n_observations,
               SUM(r.id IS NOT NULL) n_series_has_reference
        FROM price_observations po
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
        LEFT JOIN hotel_reference_rooms r ON r.hotel_id=po.hotel_id AND r.checkin_date=po.checkin_date
         AND r.status='approved'
        WHERE po.is_sold_out=0
        GROUP BY 1
    """


@_register(
    "reference_series_exists_observation_coverage_raw",
    title="Observation thuoc mot SERIES co reference approved (KHONG doi hoi dung key) - metric turnover "
          "phu tro, DA CHOT reviewer file 09 muc 2 - KHAC voi exact-key o tren, xem series_has_approved_reference. "
          "Aggregate THANG trong SQL (reviewer file 11 muc 4).",
    grain="lead_time_bucket", scope="RAW",
    numerator="SUM(observation ma (hotel_id, checkin_date) CO mot hang hotel_reference_rooms status=approved, "
              "khong doi hoi room_identity_key/rate_plan_key cua chinh no trung reference)",
    denominator="COUNT(*) observation khong sold-out trong bucket (khong loc scope)",
    output_schema=("lead_time_bucket", "n_observations", "n_series_has_reference"),
)
def reference_series_exists_observation_coverage_raw(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    bucket_case = metrics.lead_time_bucket_sql_case("po.lead_time")
    return db.read_sql(conn, _series_exists_coverage_sql(bucket_case), (snapshot.batch_id,))


@_register(
    "reference_series_exists_observation_coverage_raw_legacy_bucket",
    title="Nhu reference_series_exists_observation_coverage_raw nhung bucket LEGACY (0-3 gop) - doi "
          "chieu TRUC TIEP dinh dang bang lich su the project rules (reviewer review 12 file 11 muc 6.1)",
    grain="legacy_lead_time_bucket", scope="RAW",
    numerator="SUM(observation ma (hotel_id, checkin_date) CO mot hang hotel_reference_rooms status=approved)",
    denominator="COUNT(*) observation khong sold-out trong bucket (khong loc scope)",
    output_schema=("lead_time_bucket", "n_observations", "n_series_has_reference"),
)
def reference_series_exists_observation_coverage_raw_legacy_bucket(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    bucket_case = metrics.legacy_last_minute_bucket_sql_case("po.lead_time")
    return db.read_sql(conn, _series_exists_coverage_sql(bucket_case), (snapshot.batch_id,))


@_register(
    "reference_item_level_availability_main", title="Success MAIN item thuoc series co reference approved - co option khop khong",
    grain="item", scope="MAIN",
    numerator="item co it nhat 1 observation khop dung key approved",
    denominator="success MAIN item thuoc (hotel_id, checkin_date) co reference approved (da loc san)",
    output_schema=("item_id", "hotel_id", "checkin_date", "lead_time", "has_matching_option"),
)
def reference_item_level_availability_main(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT i.id item_id, i.hotel_id, i.checkin_date,
               MIN(po.lead_time) lead_time,
               MAX(r.id IS NOT NULL) has_matching_option
        FROM crawl_run_items i
        JOIN etl_item_map m ON m.warehouse_item_id=i.id AND m.import_batch_id=%s AND m.include_eda_main=TRUE
        JOIN hotel_reference_rooms r_exists ON r_exists.hotel_id=i.hotel_id
         AND r_exists.checkin_date=i.checkin_date AND r_exists.status='approved'
        JOIN price_observations po ON po.crawl_run_item_id=i.id AND po.is_sold_out=0
        JOIN curated_observation_keys cok ON cok.record_id=po.record_id
        LEFT JOIN hotel_reference_rooms r ON r.hotel_id=i.hotel_id AND r.checkin_date=i.checkin_date
         AND r.status='approved' AND r.room_identity_key=cok.canonical_room_key
         AND r.rate_plan_key=cok.canonical_rate_key
        WHERE i.status='success'
        GROUP BY i.id, i.hotel_id, i.checkin_date
    """
    df = db.read_sql(conn, sql, (snapshot.batch_id,))
    df["has_matching_option"] = contracts.coerce_boolean_series(df["has_matching_option"], nullable=False)
    return df


@_register(
    "reference_approval_by_city_month", title="Approved/proposed count + rate theo city, check-in month",
    grain="full-history reference series (hotel_id, checkin_date)", scope="REFERENCE EVIDENCE",
    numerator="COUNT(status='approved')", denominator="COUNT(*) series co candidate",
    output_schema=("city", "checkin_month", "approved", "proposed", "n", "approval_rate"),
)
def reference_approval_by_city_month(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT h.city, DATE_FORMAT(r.checkin_date, '%%Y-%%m') checkin_month,
               SUM(r.status='approved') approved, SUM(r.status='proposed') proposed, COUNT(*) n
        FROM hotel_reference_rooms r LEFT JOIN hotels h ON h.hotel_id=r.hotel_id
        GROUP BY 1, 2 ORDER BY 1, 2
    """
    df = db.read_sql(conn, sql)
    df["approval_rate"] = df["approved"] / df["n"]
    return df


@_register(
    "price_observations_main", title="Observation MAIN, khong sold-out, gia hop le - dau vao price_distribution_stats",
    grain="observation", scope="MAIN",
    numerator="n/a - du lieu tho", denominator="n/a",
    output_schema=("record_id", "hotel_id", "checkin_date", "vn_observation_date", "lead_time", "city",
                   "source_code", "price_per_night", "price_total"),
)
def price_observations_main(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT po.record_id, po.hotel_id, po.checkin_date,
               DATE(CONVERT_TZ(po.observed_at,'+00:00','+07:00')) vn_observation_date,
               po.lead_time, h.city, m.source_code, po.price_per_night, po.price_total
        FROM price_observations po
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_main=TRUE
        LEFT JOIN hotels h ON h.hotel_id=po.hotel_id
        WHERE po.is_sold_out=0 AND po.price_per_night IS NOT NULL AND po.price_per_night > 0
    """
    return db.read_sql(conn, sql, (snapshot.batch_id,))


@_register(
    "price_observations_raw", title="Nhu price_observations_main nhung scope RAW - phu luc doi chieu (plan 7.7: tach RAW/MAIN)",
    grain="observation", scope="RAW",
    numerator="n/a - du lieu tho", denominator="n/a",
    output_schema=("record_id", "hotel_id", "checkin_date", "vn_observation_date", "lead_time", "city",
                   "source_code", "price_per_night", "price_total"),
)
def price_observations_raw(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT po.record_id, po.hotel_id, po.checkin_date,
               DATE(CONVERT_TZ(po.observed_at,'+00:00','+07:00')) vn_observation_date,
               po.lead_time, h.city, m.source_code, po.price_per_night, po.price_total
        FROM price_observations po
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
        LEFT JOIN hotels h ON h.hotel_id=po.hotel_id
        WHERE po.is_sold_out=0 AND po.price_per_night IS NOT NULL AND po.price_per_night > 0
    """
    return db.read_sql(conn, sql, (snapshot.batch_id,))


@_register(
    "quality_price_total_per_night_inconsistent",
    title="price_total <> price_per_night tren observation 1 dem (the project rules: price_total LUON = price_per_night)",
    grain="observation", scope="RAW", numerator="COUNT(*) lech", denominator="tat ca observation co gia (khong sold-out)",
    output_schema=("n_violations", "n_total"),
)
def quality_price_total_per_night_inconsistent(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT SUM(po.price_total IS NOT NULL AND po.price_per_night IS NOT NULL
                   AND po.price_total <> po.price_per_night) n_violations,
               SUM(po.price_total IS NOT NULL OR po.price_per_night IS NOT NULL) n_total
        FROM price_observations po
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
        WHERE po.is_sold_out=0
    """
    return db.read_sql(conn, sql, (snapshot.batch_id,))


@_register(
    "quality_price_non_positive", title="Observation KHONG sold-out nhung gia <= 0 hoac NULL",
    grain="observation", scope="RAW",
    numerator="COUNT(*) vi pham", denominator="tat ca observation khong sold-out",
    output_schema=("n_violations", "n_total"),
)
def quality_price_non_positive(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT SUM(po.price_per_night IS NULL OR po.price_per_night <= 0) n_violations, COUNT(*) n_total
        FROM price_observations po
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
        WHERE po.is_sold_out=0
    """
    return db.read_sql(conn, sql, (snapshot.batch_id,))


@_register(
    "quality_checkout_not_after_checkin", title="checkout_date <> checkin_date + 1 dem (the project rules: chi cao 1 dem)",
    grain="observation", scope="RAW", numerator="COUNT(*) vi pham", denominator="tat ca observation",
    output_schema=("n_violations",),
)
def quality_checkout_not_after_checkin(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT COUNT(*) n_violations FROM price_observations po
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
        WHERE DATEDIFF(po.checkout_date, po.checkin_date) <> 1
    """
    return db.read_sql(conn, sql, (snapshot.batch_id,))


@_register(
    "quality_success_item_without_observation", title="Item status='success' nhung khong co observation nao",
    grain="item", scope="MAIN", numerator="COUNT(*) vi pham", denominator="tat ca success MAIN item",
    output_schema=("n_violations", "n_total"),
)
def quality_success_item_without_observation(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT
          (SELECT COUNT(*) FROM crawl_run_items i
             JOIN etl_item_map m ON m.warehouse_item_id=i.id AND m.import_batch_id=%s AND m.include_eda_main=TRUE
             WHERE i.status='success'
               AND NOT EXISTS (SELECT 1 FROM price_observations po WHERE po.crawl_run_item_id=i.id)
          ) n_violations,
          (SELECT COUNT(*) FROM crawl_run_items i
             JOIN etl_item_map m ON m.warehouse_item_id=i.id AND m.import_batch_id=%s AND m.include_eda_main=TRUE
             WHERE i.status='success'
          ) n_total
    """
    return db.read_sql(conn, sql, (snapshot.batch_id, snapshot.batch_id))


@_register(
    "wave_b_dataset_version_readiness",
    title="dataset_build_manifests status=pass + 3 bang ml_* CUNG dataset_version - reviewer review 12 M7",
    grain="dataset_version", scope="ML CURATED",
    numerator="n/a - bang readiness, khong phai ty le", denominator="n/a",
    output_schema=("dataset_version", "import_batch_id", "status", "n_reference_assignments",
                   "n_item_matches", "n_samples", "ready"),
)
def wave_b_dataset_version_readiness(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT dbm.dataset_version, dbm.import_batch_id, dbm.status,
               (SELECT COUNT(*) FROM ml_reference_assignments a WHERE a.dataset_version=dbm.dataset_version) n_reference_assignments,
               (SELECT COUNT(*) FROM ml_item_reference_matches x WHERE x.dataset_version=dbm.dataset_version) n_item_matches,
               (SELECT COUNT(*) FROM ml_samples s WHERE s.dataset_version=dbm.dataset_version) n_samples
        FROM dataset_build_manifests dbm
        WHERE dbm.status='pass' AND dbm.import_batch_id=%s
        ORDER BY dbm.finished_at DESC
    """
    df = db.read_sql(conn, sql, (snapshot.batch_id,))
    df["ready"] = (df["n_reference_assignments"] > 0) & (df["n_item_matches"] > 0) & (df["n_samples"] > 0)
    df["ready"] = contracts.coerce_boolean_series(df["ready"], nullable=False)
    return df


@_register(
    "series_history_length", title="So ngay quan sat + so evidence run cho moi (hotel_id, checkin_date, canonical_series_id)",
    grain="canonical series", scope="MAIN",
    numerator="n/a - dau vao cho metrics.canonical_series_turnover + readiness table", denominator="n/a",
    output_schema=("hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date"),
)
def series_daily_presence_main(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT DISTINCT po.hotel_id, po.checkin_date, cok.canonical_series_id,
               DATE(CONVERT_TZ(po.observed_at,'+00:00','+07:00')) vn_observation_date
        FROM price_observations po
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_main=TRUE
        JOIN curated_observation_keys cok ON cok.record_id=po.record_id
        WHERE po.is_sold_out=0
    """
    return db.read_sql(conn, sql, (snapshot.batch_id,))


def run_all_scalar_metrics(conn, snapshot: db.WarehouseSnapshot) -> dict[str, "pd.DataFrame"]:
    scalar_ids = (
        "preflight_core_counts", "preflight_non_terminal_runs_items", "quality_price_non_positive",
        "quality_checkout_not_after_checkin", "quality_success_item_without_observation",
        "quality_canonical_key_anomalies", "quality_city_outside_scope", "quality_unexpected_nulls_by_field_group",
        "quality_lead_time_mismatch", "quality_duplicate_daily_series", "quality_parent_mismatch",
        "quality_sold_out_sentinel_consistency", "quality_price_total_per_night_inconsistent",
    )
    return {metric_id: run_metric(metric_id, conn, snapshot) for metric_id in scalar_ids}


@_register(
    "run_duration_and_throughput", title="Thoi luong + throughput moi crawl run (VN)",
    grain="run", scope="RAW",
    numerator="n/a - bang mo ta, khong phai ty le", denominator="n/a",
    output_schema=("source_code", "run_id", "vn_crawl_date", "started_at_vn", "finished_at_vn",
                   "duration_minutes", "n_items", "n_observations", "n_checkin_slots", "items_per_hour",
                   "observations_per_hour", "crosses_next_crawl_day"),
)
def run_duration_and_throughput(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT rm.source_code, r.id run_id,
               DATE(CONVERT_TZ(r.started_at,'+00:00','+07:00')) vn_crawl_date,
               CONVERT_TZ(r.started_at,'+00:00','+07:00') started_at_vn,
               CONVERT_TZ(r.finished_at,'+00:00','+07:00') finished_at_vn,
               TIMESTAMPDIFF(SECOND, r.started_at, r.finished_at) / 60.0 duration_minutes,
               COUNT(DISTINCT i.id) n_items, COUNT(po.record_id) n_observations,
               COUNT(DISTINCT i.checkin_date) n_checkin_slots,
               (DATE(CONVERT_TZ(r.finished_at,'+00:00','+07:00'))
                > DATE(CONVERT_TZ(r.started_at,'+00:00','+07:00'))) crosses_next_crawl_day
        FROM crawl_runs r
        JOIN etl_run_map rm ON rm.warehouse_run_id=r.id AND rm.import_batch_id=%s AND rm.include_eda_raw=TRUE
        JOIN crawl_run_items i ON i.crawl_run_id=r.id
        JOIN etl_item_map m ON m.warehouse_item_id=i.id AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
        LEFT JOIN price_observations po ON po.crawl_run_item_id=i.id
        WHERE r.finished_at IS NOT NULL
        GROUP BY 1, 2, 3, 4, 5, 6
        ORDER BY 1, 3
    """
    df = db.read_sql(conn, sql, (snapshot.batch_id, snapshot.batch_id))
    df["crosses_next_crawl_day"] = contracts.coerce_boolean_series(df["crosses_next_crawl_day"], nullable=False)
    hours = df["duration_minutes"] / 60.0
    df["items_per_hour"] = df["n_items"] / hours.replace(0, pd.NA)
    df["observations_per_hour"] = df["n_observations"] / hours.replace(0, pd.NA)
    return df


@_register(
    "active_hotel_by_crawl_date_source", title="So hotel active (>=1 owned terminal item) theo ngay crawl + nguon",
    grain="crawl day", scope="MAIN",
    numerator="COUNT(DISTINCT hotel_id) co it nhat 1 owned terminal item trong ngay",
    denominator="khong co - bang mo ta theo thoi gian",
    output_schema=("source_code", "vn_crawl_date", "n_active_hotels"),
)
def active_hotel_by_crawl_date_source(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT m.source_code, DATE(CONVERT_TZ(r.started_at,'+00:00','+07:00')) vn_crawl_date,
               COUNT(DISTINCT i.hotel_id) n_active_hotels
        FROM crawl_run_items i
        JOIN etl_item_map m ON m.warehouse_item_id=i.id AND m.import_batch_id=%s
         AND m.ownership_status IN ('owner_success','owner_failure')
        JOIN crawl_runs r ON r.id=i.crawl_run_id
        GROUP BY 1, 2 ORDER BY 1, 2
    """
    return db.read_sql(conn, sql, (snapshot.batch_id,))


@_register(
    "active_hotel_by_crawl_date_source_city",
    title="Nhu active_hotel_by_crawl_date_source nhung them chieu city (plan 7.4: 'theo crawl date, city va source')",
    grain="crawl day x city", scope="MAIN",
    numerator="COUNT(DISTINCT hotel_id) co it nhat 1 owned terminal item trong ngay, trong dung city",
    denominator="khong co - bang mo ta theo thoi gian",
    output_schema=("source_code", "vn_crawl_date", "city", "n_active_hotels"),
)
def active_hotel_by_crawl_date_source_city(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT m.source_code, DATE(CONVERT_TZ(r.started_at,'+00:00','+07:00')) vn_crawl_date,
               COALESCE(h.city, '(unknown)') city, COUNT(DISTINCT i.hotel_id) n_active_hotels
        FROM crawl_run_items i
        JOIN etl_item_map m ON m.warehouse_item_id=i.id AND m.import_batch_id=%s
         AND m.ownership_status IN ('owner_success','owner_failure')
        JOIN crawl_runs r ON r.id=i.crawl_run_id
        LEFT JOIN hotels h ON h.hotel_id=i.hotel_id
        GROUP BY 1, 2, 3 ORDER BY 1, 2, 3
    """
    return db.read_sql(conn, sql, (snapshot.batch_id,))


@_register(
    "checkin_dates_tracked_by_crawl_date_source",
    title="So check-in date DUOC THEO DOI moi ngay crawl, theo nguon (plan 7.4: 'so check-in date duoc theo doi/ngay')",
    grain="crawl day", scope="MAIN",
    numerator="COUNT(DISTINCT checkin_date) trong ngay crawl do", denominator="khong co - bang mo ta",
    output_schema=("source_code", "vn_crawl_date", "n_checkin_dates_tracked"),
)
def checkin_dates_tracked_by_crawl_date_source(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT m.source_code, DATE(CONVERT_TZ(r.started_at,'+00:00','+07:00')) vn_crawl_date,
               COUNT(DISTINCT i.checkin_date) n_checkin_dates_tracked
        FROM crawl_run_items i
        JOIN etl_item_map m ON m.warehouse_item_id=i.id AND m.import_batch_id=%s
         AND m.ownership_status IN ('owner_success','owner_failure')
        JOIN crawl_runs r ON r.id=i.crawl_run_id
        GROUP BY 1, 2 ORDER BY 1, 2
    """
    return db.read_sql(conn, sql, (snapshot.batch_id,))


@_register(
    "crawl_date_lead_time_bucket_heatmap",
    title="So item theo (crawl_date, lead_time_bucket) - du lieu nguon cho heatmap (plan 7.4: "
          "'heatmap crawl_date x checkin_date hoac crawl_date x lead_time bucket')",
    grain="crawl day x lead_time_bucket", scope="MAIN",
    numerator="COUNT(*) item", denominator="khong co - bang mo ta",
    output_schema=("vn_crawl_date", "lead_time_bucket", "n_items"),
)
def crawl_date_lead_time_bucket_heatmap(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    bucket_case = metrics.lead_time_bucket_sql_case("DATEDIFF(i.checkin_date, DATE(CONVERT_TZ(r.started_at,'+00:00','+07:00')))")
    sql = f"""
        SELECT DATE(CONVERT_TZ(r.started_at,'+00:00','+07:00')) vn_crawl_date,
               {bucket_case} lead_time_bucket, COUNT(*) n_items
        FROM crawl_run_items i
        JOIN etl_item_map m ON m.warehouse_item_id=i.id AND m.import_batch_id=%s AND m.include_eda_main=TRUE
        JOIN crawl_runs r ON r.id=i.crawl_run_id
        GROUP BY 1, 2 ORDER BY 1, 2
    """
    return db.read_sql(conn, sql, (snapshot.batch_id,))


def actual_crawl_dates_by_source(conn, snapshot: db.WarehouseSnapshot) -> dict[str, set]:
    sql = """
        SELECT DISTINCT rm.source_code, DATE(CONVERT_TZ(r.started_at,'+00:00','+07:00')) vn_crawl_date
        FROM crawl_runs r JOIN etl_run_map rm ON rm.warehouse_run_id=r.id AND rm.import_batch_id=%s
    """
    df = db.read_sql(conn, sql, (snapshot.batch_id,))
    result: dict[str, set] = {}
    for source_code, group in df.groupby("source_code"):
        result[source_code] = set(group["vn_crawl_date"])
    return result


def quality_violation_samples(
    conn, snapshot: db.WarehouseSnapshot, *, sample_size: int = 10,
) -> dict[str, list]:
    samples: dict[str, list] = {}

    sql_price = """
        SELECT po.record_id FROM price_observations po
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
        WHERE po.is_sold_out=0 AND (po.price_per_night IS NULL OR po.price_per_night<=0)
        ORDER BY po.record_id LIMIT %s
    """
    samples["price_non_positive"] = db.read_sql(
        conn, sql_price, (snapshot.batch_id, sample_size))["record_id"].tolist()

    sql_checkout = """
        SELECT po.record_id FROM price_observations po
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
        WHERE DATEDIFF(po.checkout_date, po.checkin_date) <> 1
        ORDER BY po.record_id LIMIT %s
    """
    samples["checkout_not_after_checkin"] = db.read_sql(
        conn, sql_checkout, (snapshot.batch_id, sample_size))["record_id"].tolist()

    sql_success_no_obs = """
        SELECT i.id item_id FROM crawl_run_items i
        JOIN etl_item_map m ON m.warehouse_item_id=i.id AND m.import_batch_id=%s AND m.include_eda_main=TRUE
        WHERE i.status='success'
          AND NOT EXISTS (SELECT 1 FROM price_observations po WHERE po.crawl_run_item_id=i.id)
        ORDER BY i.id LIMIT %s
    """
    samples["success_item_without_observation"] = db.read_sql(
        conn, sql_success_no_obs, (snapshot.batch_id, sample_size))["item_id"].tolist()

    db._ensure_backend_importable()
    from app.warehouse.canonicalize import EMPTY_ROOM_KEY
    sql_canonical = """
        SELECT po.record_id FROM price_observations po
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
        LEFT JOIN curated_observation_keys cok ON cok.record_id=po.record_id
        WHERE (po.is_sold_out=0 AND (cok.record_id IS NULL OR cok.canonical_room_key IS NULL))
           OR (po.is_sold_out=1 AND cok.canonical_room_key IS NOT NULL AND cok.canonical_room_key<>%s)
        ORDER BY po.record_id LIMIT %s
    """
    samples["canonical_key_anomalies"] = db.read_sql(
        conn, sql_canonical, (snapshot.batch_id, EMPTY_ROOM_KEY, sample_size))["record_id"].tolist()

    sql_city = """
        SELECT hotel_id FROM hotels
        WHERE city IS NOT NULL AND city NOT IN ('Hồ Chí Minh','Hà Nội','Vũng Tàu','Đà Lạt','Phú Quốc')
        ORDER BY hotel_id LIMIT %s
    """
    samples["city_outside_scope"] = db.read_sql(conn, sql_city, (sample_size,))["hotel_id"].tolist()

    sql_lead_time_mismatch = """
        SELECT po.record_id FROM price_observations po
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
        WHERE po.lead_time <> DATEDIFF(po.checkin_date, DATE(CONVERT_TZ(po.observed_at,'+00:00','+07:00')))
        ORDER BY po.record_id LIMIT %s
    """
    samples["lead_time_mismatch"] = db.read_sql(
        conn, sql_lead_time_mismatch, (snapshot.batch_id, sample_size))["record_id"].tolist()

    sql_duplicate_series = """
        SELECT po.crawl_run_item_id FROM price_observations po
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
        JOIN curated_observation_keys cok ON cok.record_id=po.record_id
        WHERE po.is_sold_out=0
        GROUP BY po.crawl_run_item_id, cok.canonical_room_key, cok.canonical_rate_key
        HAVING COUNT(*) > 1
        ORDER BY po.crawl_run_item_id LIMIT %s
    """
    samples["duplicate_daily_series"] = db.read_sql(
        conn, sql_duplicate_series, (snapshot.batch_id, sample_size))["crawl_run_item_id"].tolist()

    sql_parent_mismatch = """
        SELECT po.record_id FROM price_observations po
        JOIN crawl_run_items i ON i.id=po.crawl_run_item_id
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
        WHERE NOT (po.hotel_id <=> i.hotel_id) OR NOT (po.checkin_date <=> i.checkin_date)
        ORDER BY po.record_id LIMIT %s
    """
    samples["parent_mismatch"] = db.read_sql(
        conn, sql_parent_mismatch, (snapshot.batch_id, sample_size))["record_id"].tolist()

    sql_sentinel = """
        SELECT i.id FROM crawl_run_items i
        JOIN etl_item_map m ON m.warehouse_item_id=i.id AND m.import_batch_id=%s AND m.include_eda_main=TRUE
        WHERE i.status='sold_out' AND (
          SELECT COUNT(*) FROM price_observations po JOIN curated_observation_keys cok ON cok.record_id=po.record_id
          WHERE po.crawl_run_item_id=i.id AND po.is_sold_out=1 AND cok.canonical_room_key=%s
        ) <> 1
        ORDER BY i.id LIMIT %s
    """
    db._ensure_backend_importable()
    from app.warehouse.canonicalize import EMPTY_ROOM_KEY
    samples["sold_out_sentinel_consistency"] = db.read_sql(
        conn, sql_sentinel, (snapshot.batch_id, EMPTY_ROOM_KEY, sample_size))["id"].tolist()

    sql_total_per_night = """
        SELECT po.record_id FROM price_observations po
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
        WHERE po.is_sold_out=0 AND po.price_total IS NOT NULL AND po.price_per_night IS NOT NULL
          AND po.price_total <> po.price_per_night
        ORDER BY po.record_id LIMIT %s
    """
    samples["price_total_per_night_inconsistent"] = db.read_sql(
        conn, sql_total_per_night, (snapshot.batch_id, sample_size))["record_id"].tolist()

    return samples


def dump_taken_at_vn_date_by_source(conn, snapshot: db.WarehouseSnapshot) -> dict[str, "dt.date"]:
    sql = "SELECT source_code, dump_taken_at FROM etl_import_sources WHERE import_batch_id=%s"
    df = db.read_sql(conn, sql, (snapshot.batch_id,))
    return {row.source_code: timezone.to_vn_date(row.dump_taken_at) for row in df.itertuples()}


@_register(
    "protocol_continuity_actual",
    title="Item da resolve owner_success/owner_failure + source_hotel_link/hash - dau vao "
          "protocol_schedule.resolve_effective_hotel_id/classify_outcomes",
    grain="item", scope="MAIN",
    numerator="n/a - du lieu tho cho protocol_schedule.classify_outcomes", denominator="n/a",
    output_schema=("source_code", "crawl_date", "checkin_date", "hotel_id", "source_hotel_link",
                   "source_link_hash", "outcome"),
)
def protocol_continuity_actual(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT m.source_code, DATE(CONVERT_TZ(r.started_at,'+00:00','+07:00')) crawl_date,
               i.checkin_date, i.hotel_id, i.source_hotel_link, i.source_link_hash,
               IF(m.ownership_status='owner_success', 'owner_success', m.exclusion_reason) outcome
        FROM crawl_run_items i
        JOIN etl_item_map m ON m.warehouse_item_id=i.id AND m.import_batch_id=%s
         AND m.ownership_status IN ('owner_success','owner_failure')
        JOIN crawl_runs r ON r.id=i.crawl_run_id
    """
    return db.read_sql(conn, sql, (snapshot.batch_id,))


_MISSINGNESS_FIELD_GROUPS: dict[str, tuple[str, ...]] = {
    "room_identity": ("room_type_raw", "max_occupancy", "bed_config", "room_area"),
    "rate_plan": ("breakfast_included", "cancellation_policy", "price_includes_tax"),
    "price": ("price_per_night", "taxes_fees"),
    "hotel_attributes": ("review_score", "review_count", "address"),
    "artifact_source_metadata": ("scraper_version", "selector_version", "git_commit"),
}
_MISSINGNESS_HOTEL_FIELDS = {"review_score", "review_count", "address"}
_MISSINGNESS_RUN_FIELDS = {"scraper_version", "selector_version", "git_commit"}


def _missingness_wide_sql(group_select: str) -> str:
    fields = [f for group in _MISSINGNESS_FIELD_GROUPS.values() for f in group]
    select_parts = ", ".join(
        f"SUM(h.{f} IS NULL) n_null_{f}" if f in _MISSINGNESS_HOTEL_FIELDS
        else f"SUM(r.{f} IS NULL) n_null_{f}" if f in _MISSINGNESS_RUN_FIELDS
        else f"SUM(po.{f} IS NULL) n_null_{f}"
        for f in fields
    )
    return f"""
        SELECT {group_select}, COUNT(*) n_total, {select_parts}
        FROM price_observations po
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_main=TRUE
        JOIN crawl_runs r ON r.id=po.crawl_run_id
        LEFT JOIN hotels h ON h.hotel_id=po.hotel_id
        WHERE po.is_sold_out=0
        GROUP BY 1
    """


def _missingness_wide_to_long(wide: "pd.DataFrame", *, group_col: str) -> "pd.DataFrame":
    rows = []
    for _, row in wide.iterrows():
        for group_name, group_fields in _MISSINGNESS_FIELD_GROUPS.items():
            for field in group_fields:
                n_null = int(row[f"n_null_{field}"])
                n_total = int(row["n_total"])
                rows.append({
                    group_col: row[group_col], "field": field, "field_group": group_name,
                    "n_null": n_null, "n_total": n_total,
                    "null_rate": (n_null / n_total) if n_total else 0.0,
                })
    return pd.DataFrame(rows, columns=[group_col, "field", "field_group", "n_null", "n_total", "null_rate"])


@_register(
    "missingness_available_observations", title="Missingness theo field group tren observation KHONG sold-out (MAIN), theo nguon",
    grain="observation", scope="MAIN",
    numerator="COUNT(field IS NULL)", denominator="COUNT(*) observation KHONG sold-out trong nhom",
    output_schema=("source_code", "field", "field_group", "n_null", "n_total", "null_rate"),
)
def missingness_available_observations(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    wide = db.read_sql(conn, _missingness_wide_sql("m.source_code source_code"), (snapshot.batch_id,))
    return _missingness_wide_to_long(wide, group_col="source_code")


@_register(
    "missingness_by_selector_version", title="Missingness theo field group, theo crawl_runs.selector_version",
    grain="observation", scope="MAIN",
    numerator="COUNT(field IS NULL)", denominator="COUNT(*) observation KHONG sold-out trong nhom",
    output_schema=("selector_version", "field", "field_group", "n_null", "n_total", "null_rate"),
)
def missingness_by_selector_version(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    wide = db.read_sql(
        conn, _missingness_wide_sql("COALESCE(r.selector_version, '(unknown)') selector_version"),
        (snapshot.batch_id,))
    return _missingness_wide_to_long(wide, group_col="selector_version")


@_register(
    "missingness_by_crawl_date", title="Missingness theo field group, theo ngay crawl (VN)",
    grain="observation", scope="MAIN",
    numerator="COUNT(field IS NULL)", denominator="COUNT(*) observation KHONG sold-out trong nhom",
    output_schema=("vn_crawl_date", "field", "field_group", "n_null", "n_total", "null_rate"),
)
def missingness_by_crawl_date(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    wide = db.read_sql(
        conn, _missingness_wide_sql("DATE(CONVERT_TZ(r.started_at,'+00:00','+07:00')) vn_crawl_date"),
        (snapshot.batch_id,))
    return _missingness_wide_to_long(wide, group_col="vn_crawl_date")


@_register(
    "missingness_by_city", title="Missingness theo field group, theo thanh pho",
    grain="observation", scope="MAIN",
    numerator="COUNT(field IS NULL)", denominator="COUNT(*) observation KHONG sold-out trong nhom",
    output_schema=("city", "field", "field_group", "n_null", "n_total", "null_rate"),
)
def missingness_by_city(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    wide = db.read_sql(conn, _missingness_wide_sql("COALESCE(h.city, '(unknown)') city"), (snapshot.batch_id,))
    return _missingness_wide_to_long(wide, group_col="city")


@_register(
    "quality_canonical_key_anomalies", title="Non-sold-out thieu canonical key; sold-out ma co canonical room key",
    grain="observation", scope="RAW",
    numerator="COUNT(*) vi pham tung loai", denominator="tat ca observation RAW",
    output_schema=("n_nonsoldout_missing_canonical", "n_soldout_with_room_key", "n_total"),
)
def quality_canonical_key_anomalies(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    db._ensure_backend_importable()
    from app.warehouse.canonicalize import EMPTY_ROOM_KEY

    sql = """
        SELECT
          SUM(po.is_sold_out=0 AND (cok.record_id IS NULL OR cok.canonical_room_key IS NULL)) n_nonsoldout_missing_canonical,
          SUM(po.is_sold_out=1 AND cok.canonical_room_key IS NOT NULL
              AND cok.canonical_room_key <> %s) n_soldout_with_room_key,
          COUNT(*) n_total
        FROM price_observations po
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
        LEFT JOIN curated_observation_keys cok ON cok.record_id=po.record_id
    """
    return db.read_sql(conn, sql, (EMPTY_ROOM_KEY, snapshot.batch_id))


@_register(
    "quality_city_outside_scope", title="Hotel co city ngoai 5 thanh pho scope (khong tinh NULL)",
    grain="hotel", scope="RAW", numerator="COUNT(*) vi pham", denominator="tat ca hotel co city",
    output_schema=("n_violations", "n_total"),
)
def quality_city_outside_scope(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT SUM(city NOT IN ('Hồ Chí Minh','Hà Nội','Vũng Tàu','Đà Lạt','Phú Quốc')) n_violations,
               COUNT(*) n_total
        FROM hotels WHERE city IS NOT NULL
    """
    return db.read_sql(conn, sql)


@_register(
    "quality_unexpected_nulls_by_field_group", title="NULL ngoai du kien tren cac field_value_cell available (tong hop)",
    grain="field_value_cell (source, field, observation)", scope="MAIN",
    numerator="tong n_null cua missingness_available_observations",
    denominator="tong n_total tuong ung",
    output_schema=("n_unexpected_null_field_value_cells", "n_total_field_value_cells"),
)
def quality_unexpected_nulls_by_field_group(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    detail = run_metric("missingness_available_observations", conn, snapshot)
    return pd.DataFrame({
        "n_unexpected_null_field_value_cells": [int(detail["n_null"].sum())],
        "n_total_field_value_cells": [int(detail["n_total"].sum())],
    })


@_register(
    "quality_lead_time_mismatch",
    title="lead_time luu san (luc insert) khac lead_time tinh lai tu ngay VN cua observed_at (plan 7.11)",
    grain="observation", scope="RAW",
    numerator="COUNT(*) observation co lead_time luu san != DATEDIFF(checkin_date, ngay VN cua observed_at)",
    denominator="tat ca observation RAW",
    output_schema=("n_mismatch", "n_total"),
)
def quality_lead_time_mismatch(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT SUM(po.lead_time <> DATEDIFF(po.checkin_date, DATE(CONVERT_TZ(po.observed_at,'+00:00','+07:00')))) n_mismatch,
               COUNT(*) n_total
        FROM price_observations po
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
    """
    return db.read_sql(conn, sql, (snapshot.batch_id,))


@_register(
    "quality_duplicate_daily_series",
    title="Cung 1 item co >1 observation trung canonical (room,rate) key - vi pham ky vong 1 option/canonical key/item (plan 7.11)",
    grain="item x canonical key", scope="RAW",
    numerator="COUNT(*) nhom (item,canonical_room_key,canonical_rate_key) co >1 observation",
    denominator="TOAN BO nhom (item,canonical_room_key,canonical_rate_key) khong sold-out, scope RAW",
    output_schema=("n_duplicate_groups", "n_extra_observations", "n_total_groups"),
)
def quality_duplicate_daily_series(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT SUM(cnt>1) n_duplicate_groups, SUM(GREATEST(cnt-1,0)) n_extra_observations, COUNT(*) n_total_groups
        FROM (
          SELECT po.crawl_run_item_id, cok.canonical_room_key, cok.canonical_rate_key, COUNT(*) cnt
          FROM price_observations po
          JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
           AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
          JOIN curated_observation_keys cok ON cok.record_id=po.record_id
          WHERE po.is_sold_out=0
          GROUP BY 1, 2, 3
        ) g
    """
    return db.read_sql(conn, sql, (snapshot.batch_id,))


@_register(
    "quality_parent_mismatch",
    title="Observation co hotel_id/checkin_date KHAC voi item cha (crawl_run_items) - plan 7.11 "
          "'observation co hotel/check-in khac item cha'",
    grain="observation", scope="RAW",
    numerator="COUNT(*) observation lech hotel_id/checkin_date so voi item cha",
    denominator="tat ca observation RAW",
    output_schema=("n_mismatch", "n_total"),
)
def quality_parent_mismatch(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT SUM(NOT (po.hotel_id <=> i.hotel_id) OR NOT (po.checkin_date <=> i.checkin_date)) n_mismatch,
               COUNT(*) n_total
        FROM price_observations po
        JOIN crawl_run_items i ON i.id=po.crawl_run_item_id
        JOIN etl_item_map m ON m.warehouse_item_id=po.crawl_run_item_id
         AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
    """
    return db.read_sql(conn, sql, (snapshot.batch_id,))


@_register(
    "quality_sold_out_sentinel_consistency",
    title="Item status=sold_out phai co DUNG 1 observation sentinel (is_sold_out=1, canonical room key = EMPTY_ROOM_KEY) - plan 7.8",
    grain="item", scope="MAIN",
    numerator="COUNT(*) item sold_out KHONG co dung 1 sentinel (0 hoac >1, hoac sentinel sai key)",
    denominator="tat ca item status=sold_out, scope MAIN",
    output_schema=("n_violations", "n_total"),
)
def quality_sold_out_sentinel_consistency(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    db._ensure_backend_importable()
    from app.warehouse.canonicalize import EMPTY_ROOM_KEY

    sql = """
        SELECT SUM(sentinel_count<>1) n_violations, COUNT(*) n_total
        FROM (
          SELECT i.id,
            (SELECT COUNT(*) FROM price_observations po
             JOIN curated_observation_keys cok ON cok.record_id=po.record_id
             WHERE po.crawl_run_item_id=i.id AND po.is_sold_out=1 AND cok.canonical_room_key=%s) sentinel_count
          FROM crawl_run_items i
          JOIN etl_item_map m ON m.warehouse_item_id=i.id AND m.import_batch_id=%s AND m.include_eda_main=TRUE
          WHERE i.status='sold_out'
        ) t
    """
    return db.read_sql(conn, sql, (EMPTY_ROOM_KEY, snapshot.batch_id))


@_register(
    "collision_item_pairs",
    title="Candidate collision item-pair: 2 nguon KHAC NHAU cung (vn_crawl_date, hotel_id, checkin_date) - reviewer file 11 muc 3.1",
    grain="item pair (source_a, source_b, item_id_a, item_id_b)", scope="RAW",
    numerator="n/a - du lieu tho cho collision_item_status_concordance/collision_option_level_detail",
    denominator="n/a",
    output_schema=("source_a", "source_b", "item_id_a", "item_id_b", "vn_crawl_date", "hotel_id",
                   "checkin_date", "status_a", "status_b", "observed_finish_a", "observed_finish_b"),
)
def collision_item_pairs(conn, snapshot: db.WarehouseSnapshot) -> "pd.DataFrame":
    sql = """
        SELECT a.source_code source_a, b.source_code source_b, a.item_id item_id_a, b.item_id item_id_b,
               a.vn_crawl_date, a.hotel_id, a.checkin_date, a.status status_a, b.status status_b,
               a.finished_at observed_finish_a, b.finished_at observed_finish_b
        FROM (
          SELECT i.id item_id, m.source_code, i.hotel_id, i.checkin_date, i.status, i.finished_at,
                 DATE(CONVERT_TZ(r.started_at,'+00:00','+07:00')) vn_crawl_date
          FROM crawl_run_items i
          JOIN etl_item_map m ON m.warehouse_item_id=i.id AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
          JOIN crawl_runs r ON r.id=i.crawl_run_id
        ) a
        JOIN (
          SELECT i.id item_id, m.source_code, i.hotel_id, i.checkin_date, i.status, i.finished_at,
                 DATE(CONVERT_TZ(r.started_at,'+00:00','+07:00')) vn_crawl_date
          FROM crawl_run_items i
          JOIN etl_item_map m ON m.warehouse_item_id=i.id AND m.import_batch_id=%s AND m.include_eda_raw=TRUE
          JOIN crawl_runs r ON r.id=i.crawl_run_id
        ) b
        ON a.vn_crawl_date=b.vn_crawl_date AND a.hotel_id=b.hotel_id AND a.checkin_date=b.checkin_date
           AND a.source_code < b.source_code
    """
    return db.read_sql(conn, sql, (snapshot.batch_id, snapshot.batch_id))


def collision_option_level_detail(conn, snapshot: db.WarehouseSnapshot, success_pairs: "pd.DataFrame") -> "pd.DataFrame":
    columns = [
        "item_id_a", "item_id_b", "source_a", "source_b", "canonical_room_key", "canonical_rate_key",
        "price_per_night_a", "price_per_night_b", "price_abs_diff", "price_relative_diff",
        "observed_at_a", "observed_at_b", "observed_at_diff_minutes",
        "currency_concordant", "breakfast_included_concordant", "free_cancellation_concordant",
        "price_includes_tax_concordant",
    ]
    if success_pairs.empty:
        return pd.DataFrame(columns=columns)

    item_ids = sorted(set(success_pairs["item_id_a"]) | set(success_pairs["item_id_b"]))
    placeholders = ",".join(["%s"] * len(item_ids))
    sql = f"""
        SELECT po.crawl_run_item_id item_id, cok.canonical_room_key, cok.canonical_rate_key,
               po.price_per_night, po.observed_at, po.breakfast_included, po.free_cancellation,
               po.price_includes_tax
        FROM price_observations po
        JOIN curated_observation_keys cok ON cok.record_id=po.record_id
        WHERE po.is_sold_out=0 AND po.crawl_run_item_id IN ({placeholders})
    """
    observations = db.read_sql(conn, sql, tuple(item_ids))

    rows: list[dict] = []
    for pair in success_pairs.itertuples():
        options_a = observations[observations["item_id"] == pair.item_id_a]
        options_b = observations[observations["item_id"] == pair.item_id_b]
        if options_a.empty or options_b.empty:
            continue
        shared = options_a.merge(
            options_b, on=["canonical_room_key", "canonical_rate_key"], suffixes=("_a", "_b")
        )
        for opt in shared.itertuples():
            price_a, price_b = float(opt.price_per_night_a), float(opt.price_per_night_b)
            abs_diff = abs(price_a - price_b)
            mean_price = (price_a + price_b) / 2
            time_diff_minutes = abs((opt.observed_at_a - opt.observed_at_b).total_seconds()) / 60.0
            rows.append({
                "item_id_a": pair.item_id_a, "item_id_b": pair.item_id_b,
                "source_a": pair.source_a, "source_b": pair.source_b,
                "canonical_room_key": opt.canonical_room_key, "canonical_rate_key": opt.canonical_rate_key,
                "price_per_night_a": price_a, "price_per_night_b": price_b,
                "price_abs_diff": abs_diff,
                "price_relative_diff": (abs_diff / mean_price) if mean_price else None,
                "observed_at_a": opt.observed_at_a, "observed_at_b": opt.observed_at_b,
                "observed_at_diff_minutes": time_diff_minutes,
                "currency_concordant": True,
                "breakfast_included_concordant": bool(opt.breakfast_included_a) == bool(opt.breakfast_included_b),
                "free_cancellation_concordant": bool(opt.free_cancellation_a) == bool(opt.free_cancellation_b),
                "price_includes_tax_concordant": opt.price_includes_tax_a == opt.price_includes_tax_b,
            })
    return pd.DataFrame(rows, columns=columns)
