"""Snapshot demo CHỈ PERSISTENCE trên dữ liệu cuối kỳ: không bundle, không model, không replay.

Giá ở mỗi mốc 1/3 ngày = giá niêm yết quan sát tại as-of. Builder đọc DUY NHẤT các cột quan sát (không `y_*`, `label_*`, `has_label_*`, `split`)
sau khi sha256 `samples.parquet` khớp `output_checksums.json`. Đầu ra cùng định dạng và cùng đường publish nguyên tử với snapshot có model.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from app.dashboard import rules
from app.dashboard.rules import SUPPORTED_HORIZONS

from .errors import IntegrityError, SnapshotError
from .registry import sha256_file
from .snapshot import BACKEND_DIR, KEY_META_COLUMNS, SNAPSHOT_SCHEMA, _history, canonical_json, hotel_catalog, pair_record, sha256_bytes

BUILDER_VERSION = "serving-baseline-1.0.0"
PREDICTION_SOURCE = "persistence_baseline"
CLAIM_LEVEL = "baseline_only_retrospective"
ROUTING_REASON = "baseline_only"
OBSERVATION_COLUMNS = tuple(KEY_META_COLUMNS)
CODE_INVENTORY_FILES = ("app/ml_serving/__init__.py", "app/ml_serving/errors.py", "app/ml_serving/registry.py", "app/ml_serving/snapshot.py", "app/ml_serving/baseline_snapshot.py",
                        "app/ml_serving/hotel_meta.py", "app/dashboard/rules.py", "scripts/build_serving_snapshot.py")


def read_observations(dataset_dir: Path) -> tuple[pd.DataFrame, str, dict[str, Any]]:
    """Trả (cột quan sát, datasetVersion, thông tin input). Kiểm checksum TRƯỚC khi đọc; chỉ chiếu cột quan sát."""
    dataset_dir = Path(dataset_dir)
    checks = json.loads((dataset_dir / "output_checksums.json").read_text(encoding="utf-8"))["samples.parquet"]
    actual = sha256_file(dataset_dir / "samples.parquet")
    if actual != checks["file_sha256"]:
        raise IntegrityError(f"samples.parquet không khớp output_checksums.json: {dataset_dir.name}")
    contract = json.loads((dataset_dir / "dataset_contract.json").read_text(encoding="utf-8"))
    frame = pd.read_parquet(dataset_dir / "samples.parquet", columns=list(OBSERVATION_COLUMNS))
    if len(frame) != int(checks["rows"]):
        raise IntegrityError(f"số hàng samples.parquet != checksums: {dataset_dir.name}")
    info = {"fileSha256": actual, "rows": int(checks["rows"]), "contentSha256": checks.get("content_sha256"), "purpose": contract.get("purpose"),
            "columnsRead": list(OBSERVATION_COLUMNS)}
    return frame, str(contract["dataset_version"]), info


def _asof_pairs(frame: pd.DataFrame) -> tuple[pd.DataFrame, str, int]:
    dates = frame["vn_observation_date"].astype(str)
    as_of = dates.max()
    base = frame[dates == as_of]
    if base.duplicated(["hotel_id", "checkin_date"]).any() or base["warehouse_record_id"].duplicated().any():
        raise SnapshotError(f"lát as-of {as_of} có cặp (hotel, check-in) hoặc record trùng")
    pairs = base[base["lead_time"] >= min(SUPPORTED_HORIZONS)].sort_values(["hotel_id", "checkin_date"]).reset_index(drop=True)
    if pairs.empty:
        raise SnapshotError(f"lát as-of {as_of} không có cặp nào có lead_time >= {min(SUPPORTED_HORIZONS)}")
    price = pairs["current_price"].to_numpy(float)
    if not all(math.isfinite(p) and p > 0 for p in price):
        raise SnapshotError("giá hiện tại không hữu hạn/không dương ở lát as-of")
    return pairs, as_of, int(len(base) - len(pairs))


def _persistence_horizons(current: float, lead: int, as_of: str) -> dict[str, Any]:
    day = datetime.strptime(as_of, "%Y-%m-%d")
    return {str(h): {"method": "persistence", "routingReason": ROUTING_REASON, "predictedPrice": current, "expectedDelta": 0.0, "expectedPctChange": 0.0,
                     "direction": rules.direction_from_pct(0.0), "targetObservationDate": (day + timedelta(days=h)).strftime("%Y-%m-%d")}
            for h in SUPPORTED_HORIZONS if lead >= h}


def code_inventory(backend_dir: Path = BACKEND_DIR) -> dict[str, str]:
    return {rel: sha256_file(Path(backend_dir) / rel) for rel in CODE_INVENTORY_FILES}


def build_baseline_payload(dataset_dir: Path, hotels_meta: Mapping[str, Mapping[str, Any]], *, generated_at: datetime | None = None) -> dict[str, Any]:
    """Tính toàn bộ nội dung snapshot (chưa ghi); cùng khóa payload với `build_snapshot_payload` để dùng chung `publish_snapshot`."""
    generated_at = generated_at or datetime.now(timezone.utc)
    frame, dataset_version, input_info = read_observations(dataset_dir)
    pair_rows, as_of, lead0 = _asof_pairs(frame)
    history = _history(frame, set(pair_rows["canonical_series_id"]), as_of)
    week_ago = (datetime.strptime(as_of, "%Y-%m-%d") - timedelta(days=7)).strftime("%Y-%m-%d")
    pairs = [pair_record(row, history, week_ago, _persistence_horizons(float(row.current_price), int(row.lead_time), as_of)) for row in pair_rows.itertuples(index=False)]
    hotels, missing_meta, city_mismatch = hotel_catalog(pairs, hotels_meta)

    catalog = {"schema": "serving-catalog-1", "dataAsOf": as_of, "pairs": pairs}
    inventory = code_inventory()
    builder = {"version": BUILDER_VERSION, "codeSha256": sha256_bytes(canonical_json(inventory)), "codeInventory": inventory,
               "config": {"historyPolicy": "vn_observation_date <= dataAsOf (causal, no fill)", "change7Policy": "price at exact asOf-7 of same series else null",
                          "prediction": "predicted price = observed price at dataAsOf", "columnsRead": list(OBSERVATION_COLUMNS)}}
    semantic = rules.semantic_config()
    versions = {f"h{h}": dataset_version for h in SUPPORTED_HORIZONS}
    content = {"catalog": catalog, "history": history, "hotels": hotels, "predictionSource": PREDICTION_SOURCE, "datasetVersions": versions,
               "schema": SNAPSHOT_SCHEMA, "claimLevel": CLAIM_LEVEL, "builder": builder, "semanticConfig": semantic}
    content_sha = sha256_bytes(canonical_json(content))
    counts = {"pairs": len(pairs), "hotels": len(hotels), "pairsH1": sum("1" in p["horizons"] for p in pairs), "pairsH3": sum("3" in p["horizons"] for p in pairs),
              "lead0Excluded": lead0, "historySeries": len(history), "historySpanNull": sum(p["historySpanDays"] is None for p in pairs),
              "hotelsWithoutMetadata": missing_meta, "hotelCityMismatchWithMetadata": city_mismatch}
    manifest = {"schema": SNAPSHOT_SCHEMA, "snapshotId": f"serve-v2-{as_of}-{content_sha[:8]}", "contentSha256": content_sha, "dataAsOf": as_of,
                "generatedAt": generated_at.strftime("%Y-%m-%dT%H:%M:%SZ"), "claimLevel": CLAIM_LEVEL, "builder": builder, "semanticConfig": semantic,
                "datasetVersions": versions, "datasetInputs": {"observations": input_info}, "bundles": [], "counts": counts,
                "capabilities": {"horizons": list(SUPPORTED_HORIZONS), "classifier": {"available": False, "reason": "not_validated"}, "predictionSource": PREDICTION_SOURCE}}
    modelinfo = {"schema": "serving-modelinfo-1", "horizons": [], "classifier": {"available": False, "reason": "not_validated", "horizons": []}}
    return {"manifest": manifest, "catalog": catalog, "history": history, "hotels": {"schema": "serving-hotels-1", "hotels": hotels}, "modelinfo": modelinfo}
