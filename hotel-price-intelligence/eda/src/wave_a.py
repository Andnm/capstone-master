# Wave A EDA orchestration: collects warehouse coverage data and builds input manifests
from __future__ import annotations

import datetime as dt
import hashlib
import json
import platform
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

import matplotlib
import mysql.connector
import nbclient
import nbformat
import numpy as np
import pandas as pd
import psutil
import pyarrow
import scipy
import seaborn

import artifacts
import coverage_matrix
import db
import holidays
import manifest_resolution
import metrics
import null_taxonomy
import protocol_schedule as ps
import publication
import queries

REPO_ROOT = Path(__file__).resolve().parents[3]
EDA_DIR = Path(__file__).resolve().parents[1]
HPI_DIR = REPO_ROOT / "hotel-price-intelligence"

VN_HOLIDAYS_CSV = HPI_DIR / "data" / "vn_holidays.csv"
WAREHOUSE_MANIFEST_DIR = HPI_DIR / "data" / "warehouse"
PLAN_AUTHORITY_PATH = HPI_DIR / "EDA_CURATED_PLAN.md"


def resolve_wave_a_manifests(pointer_path: Path | None, *, ownership: Path | None = None, cohort: Path | None = None, source: Path | None = None,
                             kinds: tuple[str, ...] = ("ownership", "cohort", "source"),
                             manifest_dir: Path = WAREHOUSE_MANIFEST_DIR, pointer: dict[str, Any] | None = None) -> dict[str, Path]:
    pointer = pointer if pointer is not None else db.load_pointer(pointer_path or db.DEFAULT_POINTER_PATH)
    db._ensure_backend_importable()
    fns = manifest_resolution.default_identity_fns(REPO_ROOT)
    return manifest_resolution.resolve_manifest_paths(
        pointer, manifest_dir, fns, explicit={"ownership": ownership, "cohort": cohort, "source": source}, kinds=kinds)

EDA_GUARDED_PATHS = (
    "hotel-price-intelligence/eda/src",
    "hotel-price-intelligence/eda/run_wave_a.py",
    "hotel-price-intelligence/eda/notebooks/01_warehouse_full_history_eda.ipynb",
    "hotel-price-intelligence/eda/notebooks/02_curated_ml_eda.ipynb",
    "hotel-price-intelligence/eda/requirements-eda.txt",
    "hotel-price-intelligence/EDA_CURATED_PLAN.md",
)

_PLAIN_METRICS: tuple[str, ...] = (
    "preflight_rejections", "preflight_import_sources", "observation_date_ranges_main",
    "ownership_by_source_status_reason", "run_item_observation_by_source_crawl_date", "raw_vs_main_by_source",
    "run_duration_and_throughput", "run_day_status_counts_raw", "run_day_error_code_counts_raw",
    "active_hotel_by_crawl_date_source", "active_hotel_by_crawl_date_source_city", "checkin_dates_tracked_by_crawl_date_source",
    "crawl_date_lead_time_bucket_heatmap", "checkin_month_distribution_main", "checkin_weekday_distribution_main",
    "lead_time_bucket_distribution_main", "lead_time_bucket_distribution_by_city_source_main",
    "observation_counts_by_checkin_date_city_main",
    "price_distribution_overall_main", "price_distribution_overall_raw", "price_distribution_by_city_main",
    "price_distribution_by_lead_time_bucket_main", "price_distribution_by_weekday_main", "price_box_stats_by_city_main",
    "price_hotel_dispersion_main", "price_sensitivity_by_series_main", "price_histogram_linear_main", "price_histogram_log10_main",
    "price_outlier_summary_by_hotel_main", "price_outlier_sample_main",
    "item_status_counts_overall_main", "item_status_counts_by_city_main", "item_status_counts_by_hotel_main",
    "item_status_counts_by_checkin_month_main", "item_status_counts_by_lead_time_bucket_main",
    "item_status_counts_by_crawl_date_hotel_main",
    "missingness_available_observations", "missingness_by_selector_version", "missingness_by_crawl_date", "missingness_by_city",
    "missingness_by_item_status_sold_out", "artifact_completeness_by_source_crawl_date",
    "reference_observation_match_main", "reference_observation_match_raw", "reference_series_exists_observation_coverage_raw",
    "reference_series_exists_observation_coverage_raw_legacy_bucket", "reference_item_level_availability_main",
    "reference_approval_by_city_month", "reference_status_evidence_summary", "reference_uniqueness_per_series",
    "reference_candidate_coverage_summary",
    "canonical_series_facts_main", "history_length_by_hotel_checkin_main", "series_evidence_runs_distribution",
    "duplicate_series_groups", "duplicate_series_observation_totals",
    "wave_b_dataset_version_readiness",
)


def collect_wave_a_data(
    *, pointer_path: Path | None = None, ownership_manifest_path: Path | None = None,
    cohort_history_path: Path | None = None, cohort_history_base_dir: Path = REPO_ROOT,
    vn_holidays_csv: Path = VN_HOLIDAYS_CSV,
) -> dict[str, Any]:
    _started = time.monotonic()
    _paths = resolve_wave_a_manifests(pointer_path, ownership=ownership_manifest_path, cohort=cohort_history_path,
                                      kinds=("ownership", "cohort"))
    ownership_manifest_path, cohort_history_path = _paths["ownership"], _paths["cohort"]
    data: dict[str, Any] = {}
    metrics_out: dict[str, "pd.DataFrame"] = {}
    seconds: dict[str, float] = {}
    data["m"], data["metric_seconds"] = metrics_out, seconds
    connect_kwargs = {"pointer_path": pointer_path} if pointer_path is not None else {}
    with db.connect(**connect_kwargs) as (conn, snapshot):
        data["snapshot"] = snapshot

        def run(metric_id: str, **kwargs: Any) -> "pd.DataFrame":
            began = time.monotonic()
            frame = queries.run_metric(metric_id, conn, snapshot, **kwargs)
            seconds[metric_id] = round(time.monotonic() - began, 2)
            metrics_out[metric_id] = frame
            return frame

        run("preflight_core_counts")
        non_terminal = run("preflight_non_terminal_runs_items")
        if int(non_terminal["non_terminal_runs"].iloc[0]) != 0:
            raise RuntimeError("co crawl_runs chua terminal - batch chua an toan de doc, dung Wave A.")
        if int(non_terminal["non_terminal_items"].iloc[0]) != 0:
            raise RuntimeError("co crawl_run_items chua terminal (queued/running) - dung Wave A.")

        for metric_id in _PLAIN_METRICS:
            run(metric_id)
        for metric_id in queries.QUALITY_SCALAR_IDS:
            metrics_out[metric_id] = run(metric_id).fillna(0)
        data["quality_samples"] = queries.quality_violation_samples(conn, snapshot)

        null_taxonomy.validate_against_field_groups(queries._MISSINGNESS_FIELD_GROUPS)
        taxonomy = metrics.null_taxonomy_by_source(metrics_out["missingness_available_observations"])
        data["null_violation_samples"] = queries.null_violation_samples(conn, snapshot, taxonomy)

        began = time.monotonic()
        data["duplicate_audit_selection"] = metrics.duplicate_series_audit_selection(metrics_out["duplicate_series_groups"])
        data["duplicate_audit_details"] = queries.duplicate_series_audit_details(conn, snapshot, data["duplicate_audit_selection"])
        seconds["duplicate_series_audit_details"] = round(time.monotonic() - began, 2)

        holiday_csv = holidays.load_holiday_csv(vn_holidays_csv)
        data["holiday_csv"] = holiday_csv
        counts = metrics_out["observation_counts_by_checkin_date_city_main"]
        data["checkin_calendar"] = holidays.checkin_calendar_flags(holiday_csv.events, counts["checkin_date"].unique())
        flag_columns = list(holidays._FLAG_COLUMNS)
        flagged = data["checkin_calendar"][data["checkin_calendar"][flag_columns].any(axis=1)]
        run("price_distribution_by_calendar_flags_main", calendar_rows=flagged.to_dict("records"))

        began = time.monotonic()
        data["turnover_sample"] = queries.turnover_sample(conn, snapshot, metrics_out["canonical_series_facts_main"])
        seconds["turnover_sample_median_gap"] = round(time.monotonic() - began, 2)

        source_run_dates = queries.actual_crawl_dates_by_source(conn, snapshot)
        protocol_complete_through_date_by_source = queries.dump_taken_at_vn_date_by_source(conn, snapshot)
        run("collision_item_pairs")
        raw_identity_actual = run("item_identity_actual_raw")
        protocol_actual = run("protocol_continuity_actual")

        resolved_actual = ps.resolve_effective_hotel_id(
            protocol_actual, cohort_history_path, base_dir=cohort_history_base_dir
        )
        resolved_actual["checkin_month"] = pd.to_datetime(resolved_actual["checkin_date"]).dt.strftime("%Y-%m")
        checkin_ts = pd.to_datetime(resolved_actual["checkin_date"])
        crawl_ts = pd.to_datetime(resolved_actual["crawl_date"])
        resolved_actual["weekday_number"] = checkin_ts.dt.weekday.astype("int64")
        resolved_actual["weekday"] = checkin_ts.dt.day_name()
        resolved_actual["is_weekend_fri_sat"] = resolved_actual["weekday_number"].isin((4, 5))
        resolved_actual["lead_time"] = (checkin_ts - crawl_ts).dt.days.astype("int64")
        resolved_actual["lead_time_bucket"] = resolved_actual["lead_time"].map(
            lambda value: metrics.lead_time_bucket(int(value)) if value >= 0 else metrics.INVALID_LEAD_TIME_BUCKET
        )
        data["resolved_items_main"] = resolved_actual

        resolved_raw = ps.resolve_effective_hotel_id(
            raw_identity_actual, cohort_history_path, base_dir=cohort_history_base_dir
        )
        data["resolved_items_raw"] = resolved_raw

        pairs = metrics.collision_pairs_from_effective_items(resolved_raw)
        data["collision_item_pairs_effective"] = pairs
        success_pairs = pairs[(pairs["status_a"] == "success") & (pairs["status_b"] == "success")]
        began = time.monotonic()
        data["collision_option_detail"], data["collision_pair_coverage"] = queries.collision_option_analysis(
            conn, snapshot, success_pairs)
        seconds["collision_option_analysis"] = round(time.monotonic() - began, 2)

    data["core_counts"] = metrics_out["preflight_core_counts"]
    data["non_terminal"] = metrics_out["preflight_non_terminal_runs_items"]

    data["protocol_complete_through_date_by_source"] = {
        source: date.isoformat() for source, date in protocol_complete_through_date_by_source.items()
    }

    expected = ps.expected_schedule(
        ownership_manifest_path, cohort_history_path, base_dir=cohort_history_base_dir,
        protocol_complete_through_date_by_source=protocol_complete_through_date_by_source,
    )

    data["protocol_unattributed_errors"] = ps.summarize_unattributed(resolved_actual)

    actual_for_join = resolved_actual[resolved_actual["hotel_id_resolution"] != "unattributed"].copy()
    actual_for_join["hotel_id"] = actual_for_join["effective_hotel_id"]
    actual_for_join = actual_for_join[["source_code", "crawl_date", "checkin_date", "hotel_id", "outcome"]]
    data["protocol_classified"] = ps.classify_outcomes(
        expected, actual_for_join, source_run_dates=source_run_dates
    )

    data["cohort_history_versions"] = json.loads(Path(cohort_history_path).read_text(encoding="utf-8"))["versions"]

    data["pipeline_collect_seconds"] = round(time.monotonic() - _started, 1)
    return data


def _peak_memory_mb() -> float | None:
    try:
        mem_info = psutil.Process().memory_info()
        peak_bytes = getattr(mem_info, "peak_wset", None) or mem_info.rss
        return round(peak_bytes / (1024 * 1024), 1)
    except Exception:
        return None


def _path_for_manifest(path: Path) -> str:
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def _git_head(repo_root: Path = REPO_ROOT) -> str | None:
    try:
        return subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"], check=True, capture_output=True, text=True, timeout=10
        ).stdout.strip()
    except Exception:
        return None


def _hash_paths_content(paths: list[Path]) -> str:
    digest = hashlib.sha256()
    for path in sorted(paths, key=lambda p: str(p).replace("\\", "/")):
        digest.update(str(path.relative_to(REPO_ROOT)).replace("\\", "/").encode("utf-8"))
        digest.update(b"\x00")
        digest.update(path.read_bytes())
        digest.update(b"\x00")
    return digest.hexdigest()


def capture_code_provenance() -> dict[str, Any]:
    db._ensure_backend_importable()
    from app.warehouse.provenance import dirty_guarded_files

    dirty = dirty_guarded_files(repo_root=REPO_ROOT, paths=EDA_GUARDED_PATHS)
    src_files = sorted((EDA_DIR / "src").rglob("*.py"))
    src_files = [p for p in src_files if "__pycache__" not in p.parts and "tests" not in p.parts]
    notebook_files = sorted((EDA_DIR / "notebooks").glob("*.ipynb"))
    other_files = [EDA_DIR / "run_wave_a.py", EDA_DIR / "requirements-eda.txt", PLAN_AUTHORITY_PATH]
    content_hash = _hash_paths_content(src_files + notebook_files + other_files)
    return {
        "git_head": _git_head(),
        "dirty_guarded_files": dirty,
        "is_dirty": bool(dirty),
        "eda_src_and_notebooks_and_plan_content_sha256": content_hash,
        "plan_authority_sha256": hashlib.sha256(PLAN_AUTHORITY_PATH.read_bytes()).hexdigest(),
    }


def _library_versions() -> dict[str, str]:
    return {
        "python": platform.python_version(), "pandas": pd.__version__, "numpy": np.__version__,
        "matplotlib": matplotlib.__version__, "seaborn": seaborn.__version__, "scipy": scipy.__version__,
        "pyarrow": pyarrow.__version__, "mysql_connector_python": mysql.connector.__version__,
        "nbclient": nbclient.__version__, "nbformat": nbformat.__version__,
    }


def _cohort_workbook_versions(cohort_history_path: Path, *, base_dir: Path) -> list[dict[str, Any]]:
    db._ensure_backend_importable()
    from app.warehouse.cohort_manifest import load_cohort_manifest

    history = json.loads(cohort_history_path.read_text(encoding="utf-8"))
    rows = []
    for version in history["versions"]:
        workbook_path = base_dir / version["workbook_path"]
        computed = load_cohort_manifest(workbook_path)
        declared_sha256, declared_size = version["members_sha256"], version["size"]
        matches = computed.manifest_sha256 == declared_sha256 and computed.size == declared_size
        rows.append({
            "cohort_version": version["cohort_version"],
            "effective_from_crawl_date": version["effective_from_crawl_date"],
            "workbook_path": _path_for_manifest(workbook_path),
            "workbook_file_sha256": hashlib.sha256(workbook_path.read_bytes()).hexdigest(),
            "workbook_file_size_bytes": workbook_path.stat().st_size,
            "declared_members_sha256": declared_sha256, "declared_size": declared_size,
            "computed_members_sha256": computed.manifest_sha256, "computed_size": computed.size,
            "validation_status": "match" if matches else "mismatch",
        })
    return rows


def build_input_manifest(
    data: dict[str, Any], *, notebook_source_path: Path,
    warehouse_validation_report_path: Path | None = None,
    ownership_manifest_path: Path | None = None, cohort_history_path: Path | None = None,
    cohort_history_base_dir: Path = REPO_ROOT, source_manifest_path: Path | None = None,
) -> dict[str, Any]:
    snapshot: db.WarehouseSnapshot = data["snapshot"]
    m = data["m"]
    _identity = {"ownership_manifest_sha256": snapshot.ownership_manifest_sha256, "cohort_manifest_sha256": snapshot.cohort_manifest_sha256,
                 "source_manifest_sha256": snapshot.source_manifest_sha256}
    _paths = resolve_wave_a_manifests(None, ownership=ownership_manifest_path, cohort=cohort_history_path, source=source_manifest_path,
                                      pointer=_identity)
    ownership_manifest_path, cohort_history_path, source_manifest_path = _paths["ownership"], _paths["cohort"], _paths["source"]
    if warehouse_validation_report_path is None:
        warehouse_validation_report_path = HPI_DIR / "data" / "warehouse" / "reports" / f"{snapshot.batch_id}.json"
    warehouse_report = json.loads(warehouse_validation_report_path.read_text(encoding="utf-8"))
    if warehouse_report.get("batch_id") != snapshot.batch_id:
        raise ValueError(
            f"warehouse validation report {warehouse_validation_report_path.name} la cua batch "
            f"{warehouse_report.get('batch_id')!r}, KHAC batch dang doc {snapshot.batch_id!r}."
        )
    if warehouse_report.get("status") != "pass":
        raise ValueError(
            f"warehouse validation report {warehouse_validation_report_path.name} co status="
            f"{warehouse_report.get('status')!r}, KHONG PHAI 'pass' - warehouse nay chua an toan de "
            f"dung lam input EDA ('doi soat ... va report status PASS')."
        )

    core_counts = m["preflight_core_counts"].iloc[0].to_dict()
    import_step = warehouse_report["steps"]["11_import"]
    curated_step = warehouse_report["steps"]["14_curated"]
    report_counts = {
        "hotels": import_step["hotels"]["warehouse_distinct_hotels"],
        "crawl_runs": sum(s["crawl_runs_imported"] for s in import_step["per_source"].values()),
        "crawl_run_items": sum(s["crawl_run_items_imported"] for s in import_step["per_source"].values()),
        "price_observations": curated_step["price_observations"],
        "curated_observation_keys": curated_step["curated_observation_keys"],
        "rejections": sum(int(v) for v in import_step.get("rejections", {}).values()),
    }
    eda_counts = {field: int(core_counts[field]) for field in report_counts if field != "rejections"}
    eda_counts["rejections"] = int(m["preflight_rejections"]["n_rejections"].iloc[0])
    references_step = warehouse_report["steps"]["15_references"]
    ref_by_city_month = m["reference_approval_by_city_month"]
    reference_counts = {
        "series_with_reference": int(ref_by_city_month["n"].sum()),
        "approved": int(ref_by_city_month["approved"].sum()),
    }
    reconciliation = [
        {"check": field, "eda_value": eda_counts[field], "validation_report_value": int(report_counts[field]),
         "match": eda_counts[field] == int(report_counts[field])} for field in report_counts
    ] + [
        {"check": f"reference_{field}", "eda_value": reference_counts[field],
         "validation_report_value": int(references_step[field]), "match": reference_counts[field] == int(references_step[field])}
        for field in reference_counts
    ]
    mismatches = {row["check"]: row for row in reconciliation if not row["match"]}
    if mismatches:
        raise ValueError(
            f"preflight counts KHONG khop validation report (warehouse co the da bi doi sau build): {mismatches}"
        )

    db._ensure_backend_importable()
    from app.warehouse.source_manifest import load_source_manifest

    loaded_source_manifest = load_source_manifest(source_manifest_path)
    source_manifest_canonical_sha256 = loaded_source_manifest.manifest_sha256
    if source_manifest_canonical_sha256 != snapshot.source_manifest_sha256:
        raise ValueError(
            f"source_manifest_path={source_manifest_path} co manifest_sha256="
            f"{source_manifest_canonical_sha256} KHONG khop snapshot.source_manifest_sha256 "
            f"({snapshot.source_manifest_sha256}) - dang doc SAI file source manifest cua batch nay."
        )

    cohort_workbook_versions = _cohort_workbook_versions(cohort_history_path, base_dir=cohort_history_base_dir)
    cohort_mismatches = [v for v in cohort_workbook_versions if v["validation_status"] != "match"]
    if cohort_mismatches:
        raise ValueError(
            f"cohort workbook computed members hash/size KHONG khop declared trong "
            f"{cohort_history_path.name} (file tren dia co the da doi sau khi build warehouse, hoac "
            f"history JSON da cu): {cohort_mismatches}"
        )

    ranges = m["observation_date_ranges_main"].iloc[0]
    matrix = coverage_matrix.coverage_matrix_dataframe()
    missing_rows = coverage_matrix.missing_required_rows(matrix)
    provenance = capture_code_provenance()
    return {
        **snapshot.to_manifest_dict(),
        "warehouse_validation_report_path": _path_for_manifest(warehouse_validation_report_path),
        "warehouse_validation_report_sha256": hashlib.sha256(
            warehouse_validation_report_path.read_bytes()).hexdigest(),
        "warehouse_validation_report_status": warehouse_report["status"],
        "reconciled_counts": report_counts,
        "reconciled_reference_counts": reference_counts,
        "reconciliation": reconciliation,
        "sources": [
            {k: str(v) for k, v in row.items()} for row in m["preflight_import_sources"].to_dict("records")
        ],
        "protocol_complete_through_date_by_source": data["protocol_complete_through_date_by_source"],
        "protocol_complete_through_date_assumption": (
            "Dump cua nguon tai dump_taken_at duoc gia dinh da ghi nhan DAY DU moi run/item hoan tat "
            "TRUOC hoac TRONG ngay VN do - ngay sau protocol_complete_through_date KHONG duoc phan loai "
            "missing_source_run/missing_item_in_existing_run vi chua toi luc du lieu duoc chup."
        ),
        "source_manifest_path": _path_for_manifest(source_manifest_path),
        "source_manifest_file_sha256": hashlib.sha256(source_manifest_path.read_bytes()).hexdigest(),
        "source_manifest_canonical_sha256": source_manifest_canonical_sha256,
        "ownership_manifest_path": _path_for_manifest(ownership_manifest_path),
        "ownership_manifest_file_sha256": hashlib.sha256(ownership_manifest_path.read_bytes()).hexdigest(),
        "cohort_history_path": _path_for_manifest(cohort_history_path),
        "cohort_history_file_sha256": hashlib.sha256(cohort_history_path.read_bytes()).hexdigest(),
        "cohort_workbook_versions": cohort_workbook_versions,
        "vn_holidays_csv_path": _path_for_manifest(data["holiday_csv"].path),
        "vn_holidays_csv_sha256": data["holiday_csv"].sha256,
        "observed_date_min": str(ranges["observed_date_min"]), "observed_date_max": str(ranges["observed_date_max"]),
        "checkin_date_min": str(ranges["checkin_date_min"]), "checkin_date_max": str(ranges["checkin_date_max"]),
        "query_catalog_version": queries.CATALOG_VERSION,
        "query_catalog_metric_ids": sorted(queries.CATALOG),
        "published_tables": sorted(publication.PUBLISHED_TABLES),
        "published_figures": sorted(publication.PUBLISHED_FIGURES),
        "coverage_matrix": {
            "n_bullets": int(len(matrix)), "n_implemented": int(len(matrix) - len(missing_rows)),
            "n_missing": int(len(missing_rows)), "full_wave_a": bool(missing_rows.empty),
        },
        "timezone_convention": "UTC -> Asia/Ho_Chi_Minh bang offset co dinh +07:00 (khong DST)",
        "notebook_source_path": _path_for_manifest(notebook_source_path),
        "notebook_source_sha256": hashlib.sha256(notebook_source_path.read_bytes()).hexdigest(),
        "library_versions": _library_versions(),
        "code_provenance": provenance,
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
    }


def _add_null_taxonomy_findings(add: Callable[..., None], data: dict[str, Any]) -> None:
    taxonomy = metrics.null_taxonomy_by_source(data["m"]["missingness_available_observations"])
    samples = data.get("null_violation_samples", {})
    stats = metrics.required_field_null_stats(taxonomy)
    for row in stats.itertuples():
        count, denominator = int(row.n_null), int(row.n_total)
        role = row.canonical_key_role
        exempt = "" if row.sources_exempt == "none" else f" Nguon mien tru (ngoai le da khai bao trong registry): {row.sources_exempt}."
        if role == "none":
            cause = f"Field `required_contract` ({null_taxonomy.FIELD_RULES[row.field].rationale}) bi NULL tren observation available - vi pham hop dong du lieu.{exempt}"
        else:
            cause = (f"Field `required_contract` nam trong {role}: NULL doi ngu nghia canonical key (json null != true/false, hoac room thieu thanh phan) nen "
                     f"chia/gop nham rate plan hoac room.{exempt}")
        add(f"required_null_{row.field}", severity="medium" if count else "info", scope="MAIN", grain="observation", count=count,
            denominator=denominator, sample_keys=samples.get(row.field, []) if count else [],
            likely_cause=cause,
            action="Neu >0: xem sample_keys (record_id), doi chieu HTML/parser luc crawl; tuyet doi khong tu dien gia tri. Denominator la observation available cua chinh field.")
    summary = metrics.null_class_summary(taxonomy).set_index("null_class")
    descriptive = (
        (null_taxonomy.OPTIONAL_LISTING, "optional_listing_null_cells",
         "Field `optional_listing`: Booking co the khong cong bo (taxes_fees, bed_config, room_area, max_occupancy, price_includes_tax, review) - NULL mo ta listing, "
         "khong phai loi parser.", "Khong can hanh dong; ty le theo (source, field) o missingness_null_taxonomy.csv. Field nam trong room_identity_key (bed_config, "
         "room_area, max_occupancy) lam key it phan biet hon khi NULL."),
        (null_taxonomy.SOURCE_METADATA_EXPECTED_GAP, "source_metadata_expected_gap_null_cells",
         "Thieu THEO NGUON da khai bao trong registry (vd git_commit cua VPS: Docker khong co .git).",
         "Khong can hanh dong; chi doi khi ngoai le nguon thay doi (registry null_taxonomy)."),
    )
    for null_class, check_id, cause, action in descriptive:
        row = summary.loc[null_class]
        count = int(row["n_null_cells"])
        add(check_id, severity="info", scope="MAIN", grain="field_value_cell", count=count, denominator=int(row["n_total_cells"]),
            sample_keys=["aggregate rollup - xem tables/missingness_null_taxonomy.csv theo (source, field)"] if count else [],
            likely_cause=cause, action=action)


def _assert_duplicate_summary_reconciles_quality_metric(data: dict[str, Any], summary: "pd.DataFrame") -> None:
    grand = summary[(summary["scope"] == "RAW") & (summary["source_code"] == "(all)") & (summary["city"] == "(all)")].iloc[0]
    quality = data["m"]["quality_duplicate_daily_series"].iloc[0]
    expected = {"duplicate_groups": int(quality["n_duplicate_groups"]), "extra_observations": int(quality["n_extra_observations"]),
                "n_groups": int(quality["n_total_groups"])}
    actual = {key: int(grand[key]) for key in expected}
    if actual != expected:
        raise RuntimeError(f"duplicate_series_summary LECH quality_duplicate_daily_series (RAW tong): bang {actual} vs SQL {expected}")


def build_quality_findings(data: dict[str, Any]) -> "pd.DataFrame":
    m = data["m"]
    samples = data["quality_samples"]
    rows: list[dict[str, Any]] = []

    def add(check_id, *, severity, scope, grain, count, denominator, sample_keys, likely_cause, action):
        count = 0 if count is None or pd.isna(count) else int(count)
        denominator = None if denominator is None or pd.isna(denominator) else int(denominator)
        rate = (count / denominator) if denominator else None
        rows.append({
            "check_id": check_id, "severity": severity, "scope": scope, "grain": grain,
            "count": count, "denominator": denominator,
            "rate": rate, "sample_keys": json.dumps(sample_keys, ensure_ascii=False, default=str),
            "likely_cause": likely_cause, "recommended_action": action,
        })

    def _samples(check_id: str, count: int) -> list:
        return samples.get(check_id, []) if count else []

    p = m["quality_price_non_positive"].iloc[0]
    add("price_non_positive", severity="high" if p["n_violations"] else "info", scope="RAW", grain="observation",
       count=p["n_violations"], denominator=p["n_total"],
       sample_keys=_samples("price_non_positive", p["n_violations"]),
       likely_cause="Parser ghi gia <=0 tren observation khong sold-out (khong duoc phep - muc 4.5 tai lieu thiet ke).",
       action="Neu >0: dieu tra record_id cu the, kiem tra selector/parser tai thoi diem crawl.")

    c = m["quality_checkout_not_after_checkin"].iloc[0]
    add("checkout_not_after_checkin", severity="high" if c["n_violations"] else "info", scope="RAW",
       grain="observation", count=c["n_violations"], denominator=int(m["preflight_core_counts"]["price_observations"].iloc[0]),
       sample_keys=_samples("checkout_not_after_checkin", c["n_violations"]),
       likely_cause="checkout_date phai luon = checkin_date + 1 dem (DATEDIFF<>1 - MIN3: sua tu <= sang dung nghiep vu).",
       action="Neu >0: kiem tra logic tinh checkout_date luc crawl/import.")

    s = m["quality_success_item_without_observation"].iloc[0]
    add("success_item_without_observation", severity="high" if s["n_violations"] else "info", scope="MAIN",
       grain="item", count=s["n_violations"], denominator=s["n_total"],
       sample_keys=_samples("success_item_without_observation", s["n_violations"]),
       likely_cause="Item status=success nhung khong co price_observation nao - vi pham invariant import.",
       action="Neu >0: kiem tra importer._import_observations cho dung item_id nay.")

    k = m["quality_canonical_key_anomalies"].iloc[0]
    k_count = int(k["n_nonsoldout_missing_canonical"]) + int(k["n_soldout_with_room_key"])
    add("canonical_key_anomalies", severity="high" if k_count else "info",
       scope="RAW", grain="observation", count=k_count, denominator=k["n_total"],
       sample_keys=_samples("canonical_key_anomalies", k_count),
       likely_cause="P-A: non-sold-out phai co canonical key, sold-out phai la EMPTY sentinel (muc canonicalize).",
       action="Neu >0: kiem tra curated.build_curated_keys cho batch nay.")

    city = m["quality_city_outside_scope"].iloc[0]
    add("city_outside_scope", severity="medium" if city["n_violations"] else "info", scope="RAW", grain="hotel",
       count=city["n_violations"], denominator=city["n_total"],
       sample_keys=_samples("city_outside_scope", city["n_violations"]),
       likely_cause="hotels.city ngoai 5 thanh pho scope (tai lieu thiet ke muc 2) - co the do merge_policy hoac cohort sai.",
       action="Neu >0: liet ke hotel_id, doi chieu cohort manifest.")

    _add_null_taxonomy_findings(add, data)

    lt = m["quality_lead_time_mismatch"].iloc[0]
    add("lead_time_mismatch", severity="medium" if lt["n_mismatch"] else "info", scope="RAW", grain="observation",
       count=lt["n_mismatch"], denominator=lt["n_total"], sample_keys=_samples("lead_time_mismatch", lt["n_mismatch"]),
       likely_cause="lead_time luu san (luc insert) khac DATEDIFF(checkin_date, ngay VN cua observed_at) tinh lai.",
       action="Neu >0: kiem tra logic tinh lead_time luc insert (co the do offset/DST hoac gio he thong sai).")

    dup = m["quality_duplicate_daily_series"].iloc[0]
    dup_summary = metrics.duplicate_series_summary(m["duplicate_series_groups"], m["duplicate_series_observation_totals"])
    dup_grand = dup_summary[(dup_summary["scope"] == "RAW") & (dup_summary["source_code"] == "(all)") & (dup_summary["city"] == "(all)")].iloc[0]
    dup_selection = data["duplicate_audit_selection"].head(10)
    add("duplicate_daily_series", severity="high" if dup["n_duplicate_groups"] else "info",
       scope="RAW", grain="item x canonical key", count=dup["n_duplicate_groups"], denominator=dup["n_total_groups"],
       sample_keys=[
           {"group_id": r.group_id, "source_code": r.source_code, "hotel_id": r.hotel_id, "checkin_date": str(r.checkin_date), "item_id": int(r.item_id),
            "group_size": int(r.n_observations), "min_price": float(r.min_price), "max_price": float(r.max_price)}
           for r in dup_selection.itertuples()
       ] if dup["n_duplicate_groups"] else [],
       likely_cause=(
           f"Cung 1 item co > 1 observation trung canonical (room, rate) key. {int(dup_grand['divergent_price_groups']):,}/{int(dup_grand['duplicate_groups']):,} nhom "
           f"({dup_grand['divergent_share']:.1%}) co tu 2 muc gia tro len - KHONG phai dong trung byte; nhieu option khac gia cung roi vao mot key "
           "(key khong phan biet duoc chung). Chua ket luan parser sai hay canonicalizer can doi (khong doi canonicalization_version o vong EDA nay)."
           if int(dup_grand["duplicate_groups"]) else "Khong co nhom nao trung canonical key."),
       action="Doc duplicate_series_summary_by_source_city / duplicate_series_price_spread_summary / duplicate_series_audit_sample; anh huong len reference "
              "eligibility (unique-per-item), collision 1-1 va Wave B (ambiguous) xem EDA_REPORT 7.11. Quyet dinh doi key/cach chon offer la quyet dinh kien truc rieng.")

    pm = m["quality_parent_mismatch"].iloc[0]
    add("parent_mismatch", severity="high" if pm["n_mismatch"] else "info", scope="RAW", grain="observation",
       count=pm["n_mismatch"], denominator=pm["n_total"], sample_keys=_samples("parent_mismatch", pm["n_mismatch"]),
       likely_cause="Observation co hotel_id/checkin_date KHAC voi item cha (crawl_run_items) - vi pham invariant import.",
       action="Neu >0: kiem tra importer._import_observations, co the ghi nham observation vao item khac.")

    sentinel = m["quality_sold_out_sentinel_consistency"].iloc[0]
    add("sold_out_sentinel_consistency", severity="high" if sentinel["n_violations"] else "info",
       scope="MAIN", grain="item", count=sentinel["n_violations"], denominator=sentinel["n_total"],
       sample_keys=_samples("sold_out_sentinel_consistency", sentinel["n_violations"]),
       likely_cause="Item status=sold_out nhung KHONG co dung 1 observation sentinel (is_sold_out=1, canonical "
                    "room key=EMPTY_ROOM_KEY) - co the thieu, thua, hoac sai key.",
       action="Neu >0: kiem tra logic ghi sentinel sold-out luc import/curated cho item nay.")

    tpn = m["quality_price_total_per_night_inconsistent"].iloc[0]
    add("price_total_per_night_inconsistent", severity="medium" if tpn["n_violations"] else "info",
       scope="RAW", grain="observation", count=tpn["n_violations"], denominator=tpn["n_total"],
       sample_keys=_samples("price_total_per_night_inconsistent", tpn["n_violations"]),
       likely_cause="price_total phai LUON = price_per_night (tai lieu thiet ke muc 4.3: chi cao 1 dem/toi da 1 dem).",
       action="Neu >0: kiem tra parser co vo tinh tinh price_total theo so dem khac 1 hay khong.")

    outliers = m["price_outlier_summary_by_hotel_main"]
    n_outliers = int(outliers["n_outliers"].sum()) if len(outliers) else 0
    n_outlier_scope = int(outliers["n_obs"].sum()) if len(outliers) else 0
    outlier_sample = m["price_outlier_sample_main"].head(10)
    add("price_outlier_robust_within_hotel", severity="medium" if n_outliers else "info", scope="MAIN", grain="observation",
       count=n_outliers, denominator=n_outlier_scope,
       sample_keys=[
           {"record_id": int(r.record_id), "hotel_id": r.hotel_id, "checkin_date": str(r.checkin_date),
            "price_per_night": float(r.price_per_night), "hotel_median_price": float(r.hotel_median_price),
            "robust_z": round(float(r.price_robust_z), 2)} for r in outlier_sample.itertuples()
       ] if n_outliers else [],
       likely_cause=f"Gia lech >= {queries.OUTLIER_MAD_MULTIPLIER:g} robust-sigma (MAD) khoi median cua CHINH hotel (hotel >= "
                    f"{queries.OUTLIER_MIN_HOTEL_OBSERVATIONS} observation). Co the la phong cao cap/villa hop le trong cung hotel, HOAC gia bat "
                    "thuong that (xem anomaly registry v2, tai lieu thiet ke muc 4.5) - rule nay CHI FLAG, khong ket luan.",
       action="Khong xoa observation nao. Doi chieu sample_keys voi anomaly registry truoc khi coi la loi; day khong phai co is_anomaly.")

    unattributed_df = data["protocol_unattributed_errors"]
    unattributed_total = int(unattributed_df["n_unattributed_errors"].sum()) if len(unattributed_df) else 0
    unattributed_samples: list = []
    for raw in unattributed_df.get("sample_keys", []):
        unattributed_samples.extend(json.loads(raw))
    add("protocol_continuity_unattributed_errors", severity="info", scope="MAIN", grain="item",
       count=unattributed_total, denominator=int(m["item_status_counts_overall_main"]["n_items"].iloc[0]),
       sample_keys=unattributed_samples[:10],
       likely_cause="Item 'error' voi hotel_id=NULL VA source_hotel_link khong resolve duoc qua extract_hotel_slug "
                    "(dead link/CAPTCHA thuc su truoc khi Booking tra property page) - KHAC voi "
                    "item hotel_id=NULL nhung URL van resolve duoc (nhung da duoc gan lai vao protocol_classified).",
       action="Khong can hanh dong tru khi count bat thuong tang dot bien - xem sample_keys (source_link_hash).")

    effective_pairs = data["collision_item_pairs_effective"]
    item_summary = metrics.collision_item_summary(effective_pairs).iloc[0]
    n_pairs = int(item_summary["n_collision_item_pairs"])
    pair_sample = effective_pairs[effective_pairs["status_a"] != effective_pairs["status_b"]].head(10)
    add("collision_item_status_disagreement", severity="info" if not n_pairs else "medium" if item_summary["n_status_disagreement"] else "info",
       scope="RAW", grain="item pair", count=int(item_summary["n_status_disagreement"]), denominator=n_pairs,
       sample_keys=[
           {"item_id_a": int(r.item_id_a), "item_id_b": int(r.item_id_b), "hotel_id": r.hotel_id, "status_a": r.status_a, "status_b": r.status_b}
           for r in pair_sample.itertuples()
       ],
       likely_cause="2 nguon crawl cung (ngay VN, hotel, check-in) o thoi diem khac nhau va thu ket qua terminal khac nhau (vd 1 nguon "
                    "thay phong, nguon kia sold_out). Booking doi theo thoi diem/session - KHONG tu dong la loi parser.",
       action="Xem collision_item_time_diff_stratification: bat dong o bucket phut xa hon la divergence quan sat duoc, khong phai loi.")
    option_summary = metrics.collision_option_summary(data["collision_option_detail"]).iloc[0]
    n_option_pairs = int(option_summary["n_option_pairs"])
    diverged = n_option_pairs - int(option_summary["n_exact_price_match"])
    detail = data["collision_option_detail"]
    diverged_sample = detail[detail["price_abs_diff"] > 0].sort_values("price_abs_diff", ascending=False).head(10)
    add("collision_option_price_divergence", severity="medium" if diverged else "info", scope="RAW", grain="shared canonical option pair",
       count=diverged, denominator=n_option_pairs,
       sample_keys=[
           {"item_id_a": int(r.item_id_a), "item_id_b": int(r.item_id_b), "price_a": float(r.price_per_night_a),
            "price_b": float(r.price_per_night_b), "minutes_apart": round(float(r.observed_at_diff_minutes), 1)}
           for r in diverged_sample.itertuples()
       ],
       likely_cause="Cung canonical (room, rate) key nhung gia khac giua 2 nguon o thoi diem crawl khac nhau (dynamic pricing / inventory doi "
                    "theo phien). Mau so la shared canonical option-pairs duy nhat 1-1, khong phai item-pairs. KHONG gan loi parser neu chua co "
                    "bang chung parser (xem collision_option_time_diff_stratification).",
       action="Doc bang stratification theo phut chenh lech: gia khac o 0-5 phut moi dang nghi ngo, gia khac o >60 phut la divergence thong thuong.")

    return pd.DataFrame(rows)


def _price_sensitivity_summary(sensitivity: "pd.DataFrame") -> "pd.DataFrame":
    columns = ["aggregation", "n_units", "min_value", "p1", "p5", "p50", "p75", "p95", "p99", "max_value", "mean_value"]
    rows = []
    for aggregation, column in (("min_price", "min_price"), ("median_price", "median_price")):
        series = sensitivity[column].astype(float)
        if series.empty:
            rows.append({"aggregation": aggregation, "n_units": 0, **{c: np.nan for c in columns[2:]}})
            continue
        quantiles = series.quantile([0.01, 0.05, 0.50, 0.75, 0.95, 0.99])
        rows.append({
            "aggregation": aggregation, "n_units": int(series.count()), "min_value": series.min(),
            "p1": quantiles[0.01], "p5": quantiles[0.05], "p50": quantiles[0.50], "p75": quantiles[0.75],
            "p95": quantiles[0.95], "p99": quantiles[0.99], "max_value": series.max(), "mean_value": series.mean(),
        })
    return pd.DataFrame(rows, columns=columns)


def _observation_counts_by_calendar_flags(counts: "pd.DataFrame", calendar: "pd.DataFrame") -> "pd.DataFrame":
    flag_columns = list(holidays._FLAG_COLUMNS)
    merged = counts.merge(calendar, on=["checkin_date", "city"], how="left", validate="many_to_one")
    for column in flag_columns:
        merged[column] = merged[column].fillna(False).astype(bool)
    grouped = merged.groupby(flag_columns, as_index=False).agg(
        n_observations=("n_observations", "sum"), n_checkin_date_city_cells=("n_observations", "size"),
        n_distinct_checkin_dates=("checkin_date", "nunique"))
    total = grouped["n_observations"].sum()
    grouped["share_of_observations"] = grouped["n_observations"] / total if total else np.nan
    if int(total) != int(counts["n_observations"].sum()):
        raise RuntimeError(f"holiday join lam nhan/mat observation: {int(counts['n_observations'].sum())} -> {int(total)}")
    return grouped


def _cohort_attrition(data: dict[str, Any]) -> "pd.DataFrame":
    table = metrics.cohort_attrition_table(data["cohort_history_versions"])
    keep = ["cohort_version", "effective_from_crawl_date", "size", "size_change", "change_type", "members_sha256"]
    return table[[c for c in keep if c in table.columns]]


def _effective_items(data: dict[str, Any]) -> "pd.DataFrame":
    items = data["resolved_items_main"].copy()
    items["city"] = items["effective_city"].fillna("(unknown)")
    items["hotel_id_effective"] = items["effective_hotel_id"].fillna("(unattributed)")
    return items


def _effective_availability_tables(data: dict[str, Any]) -> dict[str, "pd.DataFrame"]:
    items = _effective_items(data)

    def rates(group_cols=()):
        return metrics.item_status_rates(metrics.item_status_counts_from_rows(items, group_cols=group_cols))

    return {
        "item_availability_overall": rates(),
        "item_availability_by_city": rates(("city",)),
        "item_availability_by_hotel": rates(("hotel_id_effective", "city")).rename(
            columns={"hotel_id_effective": "hotel_id"}),
        "item_availability_by_checkin_month": rates(("checkin_month",)),
        "item_availability_by_lead_time_bucket": metrics.order_lead_time_bucket_rows(
            rates(("lead_time_bucket",))),
        "item_availability_by_crawl_date_hotel": rates(("crawl_date", "hotel_id_effective")).rename(
            columns={"hotel_id_effective": "hotel_id"}),
    }


def _assert_effective_availability_reconciles_sql(data: dict[str, Any], availability_tables: dict[str, "pd.DataFrame"]) -> None:
    effective = availability_tables["item_availability_overall"].iloc[0]
    sql = data["m"]["item_status_counts_overall_main"].iloc[0]
    columns = (*metrics.ITEM_STATUS_COUNT_COLUMNS, "n_items")
    diffs = {c: {"effective": int(effective[c]), "sql_include_eda_main": int(sql[c])} for c in columns if int(effective[c]) != int(sql[c])}
    if diffs:
        raise RuntimeError(f"availability effective (item frame) LECH SQL include_eda_main: {diffs}")


def _item_grain_coverage_tables(data: dict[str, Any]) -> dict[str, "pd.DataFrame"]:
    items = _effective_items(data)
    month = metrics.item_coverage_with_anchors(items, group_cols=("checkin_month",))
    weekday = metrics.item_coverage_with_anchors(
        items, group_cols=("weekday_number", "weekday", "is_weekend_fri_sat"), list_dates=True)
    weekday = weekday.sort_values("weekday_number").reset_index(drop=True)
    lead = metrics.order_lead_time_bucket_rows(
        metrics.item_coverage_count(items, group_cols=("lead_time_bucket",)))
    lead_city_source = metrics.item_coverage_count(
        items, group_cols=("city", "source_code", "lead_time_bucket"))
    lead_city_source = (
        lead_city_source.assign(_rank=lead_city_source["lead_time_bucket"].map(
            {label: i for i, label in enumerate(metrics.LEAD_TIME_BUCKET_ORDER)}).fillna(999))
        .sort_values(["city", "source_code", "_rank", "lead_time_bucket"])
        .drop(columns="_rank").reset_index(drop=True)
    )

    flags = list(holidays._FLAG_COLUMNS)
    calendar = data["checkin_calendar"].rename(columns={"city": "effective_city"})
    joined = items.merge(calendar[["checkin_date", "effective_city", *flags]],
                         on=["checkin_date", "effective_city"], how="left", validate="many_to_one")
    for column in flags:
        joined[column] = joined[column].fillna(False).astype(bool)
    calendar_items = joined.groupby(flags, as_index=False).agg(
        n_items=("item_id", "size"),
        n_distinct_checkin_dates=("checkin_date", "nunique"),
    )
    cells = joined[["checkin_date", "effective_city", *flags]].drop_duplicates()
    cell_counts = cells.groupby(flags, as_index=False).size().rename(columns={"size": "n_checkin_date_city_cells"})
    calendar_items = calendar_items.merge(
        cell_counts, on=flags, how="left", validate="one_to_one")
    return {
        "item_checkin_month_distribution_main": month,
        "item_checkin_weekday_distribution_main": weekday,
        "item_lead_time_bucket_distribution_main": lead,
        "item_lead_time_bucket_distribution_by_city_source_main": lead_city_source,
        "item_calendar_coverage_main": calendar_items,
        "checkin_anchor_dates_main": metrics.checkin_anchor_dates_table(items, data["checkin_calendar"]),
    }


def _series_evidence_runs_share(data: dict[str, Any]) -> "pd.DataFrame":
    distribution = data["m"]["series_evidence_runs_distribution"]
    by_city = metrics.evidence_runs_share(distribution, group_cols=("city",))
    overall = metrics.evidence_runs_share(distribution).assign(city="(all)")
    return pd.concat([overall[by_city.columns], by_city], ignore_index=True)


def _reference_tables(data: dict[str, Any]) -> dict[str, "pd.DataFrame"]:
    m = data["m"]
    return {
        "reference_exact_key_coverage_main": metrics.exact_approved_key_observation_coverage(m["reference_observation_match_main"]),
        "reference_exact_key_coverage_raw": metrics.exact_approved_key_observation_coverage(m["reference_observation_match_raw"]),
        "reference_series_exists_coverage_raw": metrics.series_with_approved_reference_coverage(
            m["reference_series_exists_observation_coverage_raw"]),
        "reference_series_exists_coverage_raw_legacy_bucket": metrics.series_with_approved_reference_coverage(
            m["reference_series_exists_observation_coverage_raw_legacy_bucket"]),
        "reference_item_level_availability_by_lead_time": metrics.item_level_exact_reference_availability(
            m["reference_item_level_availability_main"]),
    }


def _collision_tables(data: dict[str, Any]) -> dict[str, "pd.DataFrame"]:
    pairs = data["collision_item_pairs_effective"]
    detail, coverage = data["collision_option_detail"], data["collision_pair_coverage"]
    return {
        "collision_item_status_concordance": metrics.collision_item_status_concordance(pairs),
        "collision_item_summary": metrics.collision_item_summary(pairs),
        "collision_item_time_diff_stratification": metrics.collision_item_time_diff_stratification(pairs),
        "collision_option_detail": detail,
        "collision_option_pair_coverage": coverage,
        "collision_option_summary": metrics.collision_option_summary(detail),
        "collision_option_coverage_summary": metrics.collision_option_coverage_summary(coverage),
        "collision_option_time_diff_stratification": metrics.collision_option_time_diff_stratification(detail),
    }


def _reconciliation_table(input_manifest: dict[str, Any]) -> "pd.DataFrame":
    return pd.DataFrame(input_manifest["reconciliation"], columns=["check", "eda_value", "validation_report_value", "match"])


def _protocol_exceptions(data: dict[str, Any]) -> "pd.DataFrame":
    classified = data["protocol_classified"]
    exceptions = classified[classified["outcome"] != "owner_success"]
    return exceptions[["owner_source", "crawl_date", "schedule_slot", "checkin_date", "hotel_id", "outcome"]].reset_index(drop=True)


def compute_wave_a_tables(data: dict[str, Any], input_manifest: dict[str, Any]) -> dict[str, "pd.DataFrame"]:
    m = data["m"]
    run_duration = m["run_duration_and_throughput"]
    effective_items = _effective_items(data)
    availability_tables = _effective_availability_tables(data)
    _assert_effective_availability_reconciles_sql(data, availability_tables)
    item_coverage_tables = _item_grain_coverage_tables(data)
    null_taxonomy_table = metrics.null_taxonomy_by_source(m["missingness_available_observations"])
    duplicate_summary = metrics.duplicate_series_summary(m["duplicate_series_groups"], m["duplicate_series_observation_totals"])
    _assert_duplicate_summary_reconciles_quality_metric(data, duplicate_summary)
    tables: dict[str, "pd.DataFrame"] = {
        "preflight_core_counts": m["preflight_core_counts"], "preflight_reconciliation": _reconciliation_table(input_manifest),
        "preflight_import_sources": m["preflight_import_sources"], "preflight_rejections": m["preflight_rejections"],
        "observation_date_ranges_main": m["observation_date_ranges_main"],
        "ownership_by_source_status_reason": m["ownership_by_source_status_reason"],
        "run_item_observation_by_source_crawl_date": m["run_item_observation_by_source_crawl_date"],
        "raw_vs_main_by_source": m["raw_vs_main_by_source"],
        "protocol_outcome_rates_by_source_date": metrics.protocol_outcome_rates_by_source_date(data["protocol_classified"]),
        "collision_item_pairs": data["collision_item_pairs_effective"],
        **_collision_tables(data),
        "collision_option_near_time_concentration": metrics.collision_near_time_concentration(
            data["collision_option_detail"], data["collision_item_pairs_effective"]),
        "run_duration_and_throughput": run_duration, "finish_hour_distribution": metrics.finish_hour_distribution(run_duration),
        "run_day_status_counts_raw": m["run_day_status_counts_raw"], "run_day_error_code_counts_raw": m["run_day_error_code_counts_raw"],
        "run_day_operational_flags": metrics.daily_operational_anomaly_flags(m["run_day_status_counts_raw"], run_duration),
        "run_day_operational_flags_raw_appendix": metrics.daily_operational_anomaly_flags(
            m["run_day_status_counts_raw"], run_duration, protocol_only=False),
        "active_hotel_by_crawl_date_source": metrics.active_hotels_from_effective_items(effective_items),
        "active_hotel_by_crawl_date_source_city": metrics.active_hotels_from_effective_items(effective_items, by_city=True),
        "checkin_dates_tracked_by_crawl_date_source": m["checkin_dates_tracked_by_crawl_date_source"],
        "checkin_month_distribution_main": m["checkin_month_distribution_main"],
        "checkin_weekday_distribution_main": m["checkin_weekday_distribution_main"],
        "lead_time_bucket_distribution_main": m["lead_time_bucket_distribution_main"],
        "crawl_date_lead_time_bucket_heatmap": m["crawl_date_lead_time_bucket_heatmap"],
        "cohort_attrition_by_version": _cohort_attrition(data),
        **item_coverage_tables,
        "protocol_continuity_summary": metrics.protocol_continuity(data["protocol_classified"], group_cols=("owner_source",)),
        "protocol_continuity_exceptions": _protocol_exceptions(data),
        "protocol_continuity_unattributed_errors": data["protocol_unattributed_errors"],
        "canonical_series_turnover_by_series_main": m["canonical_series_facts_main"],
        "canonical_series_turnover_joint_main": metrics.turnover_joint(m["canonical_series_facts_main"]),
        "canonical_series_turnover_by_observed_days": metrics.turnover_by_observed_days(metrics.turnover_joint(m["canonical_series_facts_main"])),
        "canonical_series_max_gap_distribution": metrics.max_gap_distribution(metrics.turnover_joint(m["canonical_series_facts_main"])),
        "canonical_series_median_gap_distribution": metrics.median_gap_distribution(m["canonical_series_facts_main"]),
        "canonical_series_turnover_sample_main": data["turnover_sample"],
        "lead_time_bucket_distribution_by_city_source_main": m["lead_time_bucket_distribution_by_city_source_main"],
        "holiday_calendar_flags_by_checkin_date_city": data["checkin_calendar"],
        "observation_counts_by_calendar_flags_main": _observation_counts_by_calendar_flags(
            m["observation_counts_by_checkin_date_city_main"], data["checkin_calendar"]),
        "vn_holidays_events_audit": data["holiday_csv"].events,
        "price_distribution_overall_main": m["price_distribution_overall_main"], "price_distribution_overall_raw": m["price_distribution_overall_raw"],
        "price_distribution_by_city_main": m["price_distribution_by_city_main"],
        "price_distribution_by_lead_time_bucket_main": m["price_distribution_by_lead_time_bucket_main"],
        "price_distribution_by_weekday_main": m["price_distribution_by_weekday_main"],
        "price_distribution_by_calendar_flags_main": m["price_distribution_by_calendar_flags_main"],
        "price_box_stats_by_city_main": m["price_box_stats_by_city_main"], "price_hotel_dispersion_main": m["price_hotel_dispersion_main"],
        "price_sensitivity_by_series_main": m["price_sensitivity_by_series_main"],
        "price_sensitivity_summary_main": _price_sensitivity_summary(m["price_sensitivity_by_series_main"]),
        "price_histogram_linear_main": m["price_histogram_linear_main"], "price_histogram_log10_main": m["price_histogram_log10_main"],
        "price_outlier_summary_by_hotel_main": m["price_outlier_summary_by_hotel_main"],
        "price_outlier_sample_main": m["price_outlier_sample_main"],
        **availability_tables,
        "missingness_overall_available_observations": metrics.missingness_overall(m["missingness_available_observations"]),
        "missingness_available_observations": m["missingness_available_observations"],
        "missingness_by_selector_version": m["missingness_by_selector_version"],
        "missingness_by_crawl_date": m["missingness_by_crawl_date"], "missingness_by_city": m["missingness_by_city"],
        "missingness_by_item_status_sold_out": m["missingness_by_item_status_sold_out"],
        "null_taxonomy_registry": null_taxonomy.registry_dataframe(),
        "missingness_null_taxonomy": null_taxonomy_table,
        "missingness_null_class_summary": metrics.null_class_summary(null_taxonomy_table),
        "missingness_required_contract_by_field": metrics.required_field_null_stats(null_taxonomy_table),
        "artifact_completeness_by_source_crawl_date": m["artifact_completeness_by_source_crawl_date"],
        "reference_approval_by_city_month": m["reference_approval_by_city_month"],
        "reference_status_evidence_summary": m["reference_status_evidence_summary"],
        "reference_uniqueness_per_series": m["reference_uniqueness_per_series"],
        "reference_candidate_coverage_summary": m["reference_candidate_coverage_summary"],
        **_reference_tables(data),
        "duplicate_series_summary_by_source_city": duplicate_summary,
        "duplicate_series_price_spread_summary": metrics.duplicate_series_price_spread_summary(m["duplicate_series_groups"]),
        "duplicate_series_audit_sample": metrics.duplicate_series_audit_sample(data["duplicate_audit_details"], data["duplicate_audit_selection"]),
        "quality_findings": build_quality_findings(data),
        "dataset_readiness_by_horizon": metrics.readiness_by_horizon(m["canonical_series_facts_main"]),
        "history_length_by_hotel_checkin_main": m["history_length_by_hotel_checkin_main"],
        "series_evidence_runs_distribution": m["series_evidence_runs_distribution"],
        "series_evidence_runs_share": _series_evidence_runs_share(data),
        "wave_b_dataset_version_readiness": m["wave_b_dataset_version_readiness"],
    }
    unexpected = set(tables) ^ set(publication.PUBLISHED_TABLES)
    if unexpected:
        raise RuntimeError(f"compute_wave_a_tables() lech publication.PUBLISHED_TABLES: {sorted(unexpected)}")
    return tables


def write_wave_a_tables(tables: dict[str, "pd.DataFrame"], analysis_dir: Path) -> None:
    metadata_rows = []
    for name, table in tables.items():
        spec = publication.PUBLISHED_TABLES[name]
        target = analysis_dir / publication.table_artifact_path(name)
        target.parent.mkdir(parents=True, exist_ok=True)
        table.to_csv(target, index=False)
        metadata_rows.append({
            "table": name, "artifact_path": publication.table_artifact_path(name), "metric_id": spec.metric_id, "plan_section": spec.section,
            "scope": spec.scope, "grain": spec.grain, "denominator": spec.denominator,
            "n_rows": int(len(table)), "n_columns": int(table.shape[1]),
            "file_size_bytes": int(target.stat().st_size),
            "columns": ", ".join(map(str, table.columns)),
        })
    pd.DataFrame(metadata_rows).to_csv(analysis_dir / "TABLE_METADATA.csv", index=False)


def save_figure(fig: Any, figures_dir: Path, name: str, *, dpi: int = 120) -> Path:
    path = Path(figures_dir) / publication.figure_artifact_path(name).split("/", 1)[1]
    fig.savefig(path, dpi=dpi)
    return path


def write_coverage_matrix_artifacts(analysis_dir: Path) -> "pd.DataFrame":
    matrix = coverage_matrix.coverage_matrix_dataframe()
    coverage_matrix.write_coverage_matrix_md(matrix, analysis_dir / "EDA_COVERAGE_MATRIX.md")
    matrix.to_csv(analysis_dir / "EDA_COVERAGE_MATRIX.csv", index=False)
    return matrix


def write_eda_summary(data: dict[str, Any], analysis_dir: Path, tables: dict[str, "pd.DataFrame"] | None = None) -> None:
    snapshot: db.WarehouseSnapshot = data["snapshot"]
    protocol_summary = metrics.protocol_continuity(data["protocol_classified"], group_cols=("owner_source",))
    availability = (
        tables["item_availability_overall"] if tables is not None
        else _effective_availability_tables(data)["item_availability_overall"]
    )
    slowest = sorted(data["metric_seconds"].items(), key=lambda kv: kv[1], reverse=True)[:10]
    matrix = coverage_matrix.coverage_matrix_dataframe()
    summary = {
        "database": snapshot.database, "batch_id": snapshot.batch_id,
        "core_counts": data["core_counts"].iloc[0].to_dict(),
        "item_availability_overall": availability.iloc[0].to_dict(),
        "protocol_continuity_by_source": protocol_summary.to_dict("records"),
        "reference_approved_series": int(data["m"]["reference_approval_by_city_month"]["approved"].sum()),
        "wave_b_ready": bool(data["m"]["wave_b_dataset_version_readiness"]["ready"].any())
        if len(data["m"]["wave_b_dataset_version_readiness"]) else False,
        "coverage_matrix": {"n_bullets": int(len(matrix)), "n_missing": int(len(coverage_matrix.missing_required_rows(matrix)))},
        "n_published_tables": len(tables) if tables is not None else len(publication.PUBLISHED_TABLES),
        "n_published_figures": len(publication.PUBLISHED_FIGURES),
        "pipeline_collect_seconds": data.get("pipeline_collect_seconds"),
        "slowest_metrics_seconds": dict(slowest),
        "peak_memory_mb": _peak_memory_mb(),
    }
    artifacts.atomic_write_json(analysis_dir / "eda_summary.json", summary)


def write_eda_report_and_dictionary(
    data: dict[str, Any], tables: dict[str, "pd.DataFrame"], analysis_dir: Path, *, input_manifest: dict[str, Any] | None = None,
) -> None:
    import report

    matrix = write_coverage_matrix_artifacts(analysis_dir)
    report.write_report(data, tables, analysis_dir, matrix=matrix, input_manifest=input_manifest)
    report.write_dictionary(data, tables, analysis_dir)
