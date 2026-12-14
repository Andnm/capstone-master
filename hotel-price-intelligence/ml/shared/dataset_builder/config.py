# Builds the canonical dataset build config with its hash and sufficiency settings
from __future__ import annotations

import datetime as dt
import numbers
import re
from typing import Any

from . import BUILDER_VERSION
from . import env  # noqa: F401
from .calendar_features import calendar_input_descriptor
from .code_identity import builder_code_manifest
from .feature_spec import HORIZONS, feature_config, label_config
from .n1_policy import excluded_hotels as n1_excluded_hotels

from app.warehouse.hashing import canonical_json, sha256_hex  # noqa: E402

REFERENCE_ALGORITHM_VERSION = "warehouse-causal-1.0.0"
DATASET_VERSION_RE = re.compile(r"^ds_[0-9]{8}_[a-z0-9]{1,24}$")
PURPOSES = ("rehearsal", "dev", "official")
ANOMALY_MODES = ("evaluation_asof", "retrospective_full")

REGISTERED_SUFFICIENCY_GATES = {
    "h1_h3_h7": {
        "eligible_prediction_dates": {"train": 28, "validation": 7, "test": 7},
        "labeled_samples": {"train": 5000, "validation": 1000, "test": 1000},
        "hotels_per_eval_split": {"total": 150, "per_city": 20},
    },
    "h14": {
        "eligible_prediction_dates": {"train": 14, "validation": 7, "test": 7},
        "labeled_samples": {"train": 2500, "validation": 500, "test": 500},
        "hotels_per_eval_split": {"total": 100, "per_city": 15},
    },
}


def strict_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, numbers.Integral):
        raise ValueError(f"{name} phai la so nguyen, nhan {value!r} ({type(value).__name__})")
    return int(value)


def normalize_evaluation_horizons(values: Any) -> list[int]:
    if values is None or isinstance(values, (str, bytes)):
        raise ValueError(f"evaluation_horizons phai la danh sach so nguyen, nhan {values!r}")
    try:
        raw = list(values)
    except TypeError as exc:
        raise ValueError(f"evaluation_horizons khong hop le: {values!r}") from exc
    items = [strict_int(v, "evaluation_horizons[]") for v in raw]
    if not items:
        raise ValueError("evaluation_horizons khong duoc rong")
    if len(set(items)) != len(items):
        raise ValueError(f"evaluation_horizons co gia tri trung: {items}")
    outside = [h for h in items if h not in HORIZONS]
    if outside:
        raise ValueError(f"evaluation_horizons {outside} ngoai tap {list(HORIZONS)}")
    return sorted(items)


def validate_horizon_contract(evaluation_horizons: Any, purge_gap_days: Any, *, policy: dict[str, Any] | None = None) -> list[int]:
    horizons = normalize_evaluation_horizons(evaluation_horizons)
    purge = strict_int(purge_gap_days, "purge_gap_days")
    if purge < max(horizons):
        raise ValueError(f"purge_gap_days={purge} < max(evaluation_horizons)={max(horizons)}: purge phai bao phu horizon lon nhat duoc danh gia")
    if policy is not None and list(policy.get("horizon_candidates_desc", [])) != sorted(horizons, reverse=True):
        raise ValueError(f"split_selection_policy.horizon_candidates_desc={policy.get('horizon_candidates_desc')} khac evaluation_horizons {horizons}")
    return horizons


def split_selection_policy(evaluation_horizons: Any = HORIZONS) -> dict[str, Any]:
    return {
        "name": "gate_driven_v1",
        "horizon_candidates_desc": sorted(normalize_evaluation_horizons(evaluation_horizons), reverse=True),
        "gates": REGISTERED_SUFFICIENCY_GATES,
        "val_test_window_days": "min_eligible_dates(H) + H",
        "train_min_window_days": "min_eligible_dates_train(H) + H",
        "test_is_latest_window": True,
        "fallback_when_infeasible": {"train": 0.6, "validation": 0.2, "test": 0.2, "sufficiency": "none"},
        "primary_requires_hotel_seen_in_train": True,
    }


DEFAULT_REQUIRED_LABEL_SPLITS = {"h1": ["train", "validation", "test"]}


def reference_quality_gate(*, min_runs: int, min_coverage: float) -> dict[str, Any]:
    return {
        "min_runs": int(min_runs),
        "min_coverage": float(min_coverage),
        "unique_per_item": True,
        "require_price_not_null": True,
        "evidence": "run completed + include_reference, item success + include_reference, is_sold_out=0, canonical_room_key<>EMPTY",
        "rank_order": [
            "observation_count = distinct_item_count DESC", "item_coverage DESC", "distinct_run_count DESC",
            "max_occupancy<=2 DESC", "observation_count DESC", "canonical_room_key ASC", "canonical_rate_key ASC",
        ],
    }


def _iso(value: dt.datetime) -> str:
    return value.replace(microsecond=0).isoformat() + "Z"


def build_config(
    *, import_batch_id: str, purpose: str, min_runs: int, min_coverage: float,
    anomaly_mode: str, anomaly_cutoff_at: dt.datetime | None, anomaly_registry_file_sha256: str,
    random_seed: int = 20261005, purge_gap_days: int | None = None, exclude_hotels: tuple[str, ...] = (),
    required_label_splits: dict[str, list[str]] | None = None, builder_code: dict[str, Any] | None = None,
    calendar_input: dict[str, Any] | None = None, evaluation_horizons: Any = None, n1_policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if purpose not in PURPOSES:
        raise ValueError(f"purpose {purpose!r} khong thuoc {PURPOSES}")
    if anomaly_mode not in ANOMALY_MODES:
        raise ValueError(f"anomaly_mode {anomaly_mode!r} khong thuoc {ANOMALY_MODES}")
    if anomaly_mode == "evaluation_asof" and anomaly_cutoff_at is None:
        raise ValueError("evaluation_asof can anomaly_cutoff_at (1 cutoff duy nhat cho ca train/val/test).")
    horizons = normalize_evaluation_horizons(list(HORIZONS) if evaluation_horizons is None else evaluation_horizons)
    purge = max(horizons) if purge_gap_days is None else strict_int(purge_gap_days, "purge_gap_days")
    validate_horizon_contract(horizons, purge)
    label = label_config()
    feature = feature_config()
    return {
        "builder_version": BUILDER_VERSION,
        "builder_code": builder_code if builder_code is not None else builder_code_manifest(),
        "calendar_input": calendar_input if calendar_input is not None else calendar_input_descriptor(),
        "purpose": purpose,
        "import_batch_id": import_batch_id,
        "reference_algorithm_version": REFERENCE_ALGORITHM_VERSION,
        "label_config": label,
        "label_config_sha256": sha256_hex(canonical_json(label)),
        "feature_config": feature,
        "feature_config_sha256": sha256_hex(canonical_json(feature)),
        "reference_quality_gate": reference_quality_gate(min_runs=min_runs, min_coverage=min_coverage),
        "split_selection_policy": split_selection_policy(horizons),
        "purge_gap_days": purge,
        "random_seed": int(random_seed),
        "horizons_days": list(HORIZONS),
        "computed_label_horizons": list(HORIZONS),
        "evaluation_horizons": horizons,
        "n1_policy": n1_policy,
        "eligibility_overrides": {"exclude_hotels": sorted(set(exclude_hotels) | set(n1_excluded_hotels(n1_policy))),
                                  "sources": {"operator": sorted(exclude_hotels), "n1_policy": sorted(n1_excluded_hotels(n1_policy))}},
        "pass_requirements": {"required_label_splits": required_label_splits if required_label_splits is not None
                              else {f"h{min(horizons)}": ["train", "validation", "test"]}},
        "anomaly": {
            "mode": anomaly_mode,
            "cutoff_at": _iso(anomaly_cutoff_at) if anomaly_cutoff_at else None,
            "registry_file_sha256": anomaly_registry_file_sha256,
        },
    }


def config_sha256(config: dict[str, Any]) -> str:
    return sha256_hex(canonical_json(config))


def default_registry_sha256() -> str:
    from app.scraper.anomaly_registry_lib import DEFAULT_REGISTRY_PATH, registry_file_sha256
    return registry_file_sha256(DEFAULT_REGISTRY_PATH.read_bytes())


def default_registry_sha256_for(path) -> str:
    from pathlib import Path
    from app.scraper.anomaly_registry_lib import registry_file_sha256
    return registry_file_sha256(Path(path).read_bytes())


def verify_config_projection(config: dict[str, Any], row: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    try:
        validate_horizon_contract(config.get("evaluation_horizons"), config.get("purge_gap_days"), policy=config.get("split_selection_policy"))
    except ValueError as exc:
        problems.append(f"hop dong horizon: {exc}")
    if config.get("computed_label_horizons") != list(HORIZONS):
        problems.append(f"computed_label_horizons={config.get('computed_label_horizons')} != {list(HORIZONS)}")
    if config_sha256(config) != row["build_config_sha256"]:
        problems.append("build_config_sha256 lech canonical JSON hien tai")
    if sha256_hex(canonical_json(config["label_config"])) != config["label_config_sha256"]:
        problems.append("label_config_sha256 trong JSON lech sub-object")
    if sha256_hex(canonical_json(config["feature_config"])) != config["feature_config_sha256"]:
        problems.append("feature_config_sha256 trong JSON lech sub-object")
    for key, column in (("import_batch_id", "import_batch_id"), ("reference_algorithm_version", "reference_algorithm_version"),
                        ("label_config_sha256", "label_config_sha256"), ("feature_config_sha256", "feature_config_sha256"),
                        ("purge_gap_days", "purge_gap_days"), ("random_seed", "random_seed")):
        if config[key] != row[column]:
            problems.append(f"cot {column}={row[column]!r} lech JSON {config[key]!r}")
    return problems
