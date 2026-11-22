"""Doi chung dong bang (protocol muc 2/3/D12): baseline snapshot tu `h*_predictions_v3.parquet`, ghep theo row ID, KHONG deserialize mo hinh HGB/XGB.

- Export bang cot whitelist qua Arrow (filter + projection TRUOC khi materialize): phan VALIDATION co `y_true`; phan TEST KHONG co `y_true` (chi ID + pred_*). Khong read-all roi drop.
- Verifier cuc bo chi doc footer/schema/hash.
- Loader validation: kiem ID 1-1 voi anchor (so hang, current_price, y_true khop CHINH XAC); loader test can VerifiedLock.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import json

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.dataset as ds
import pyarrow.parquet as pq

from .common import DLFailed, DLInvalid, atomic_write_json, iso_dates, sha256_file
from .evallock import VerifiedLock
from .ids import row_ids

KEY_COLUMNS = ("hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date")
VALIDATION_FILE = "baseline_validation.parquet"
TEST_FILE = "baseline_test.parquet"
MANIFEST_FILE = "baseline_snapshot_manifest.json"


def _pred_columns(frozen: dict[str, Any]) -> dict[str, str]:
    return {"pred_persistence": frozen["persistence"], "pred_hgb_pure": frozen["hgb_pure"], "pred_hgb_routed": frozen["hgb_routed"]}


def export_baseline_snapshot(preds_path: Path | str, out_dir: Path | str, frozen: dict[str, Any], *, horizon: int, expected_sha256: str | None = None) -> dict[str, Any]:
    """Xuat 2 tep Parquet + manifest (ghi `horizon` BAT BUOC: runtime kiem horizon manifest == horizon dang chay). Doc frozen predictions bang Arrow filter; phan test KHONG chieu `y_true`."""
    if not isinstance(horizon, int) or isinstance(horizon, bool) or horizon <= 0:
        raise DLInvalid("export_baseline_snapshot: horizon phai la so nguyen duong")
    preds_path, out_dir = Path(preds_path), Path(out_dir)
    sha = sha256_file(preds_path)
    if expected_sha256 and sha != expected_sha256:
        raise DLInvalid(f"frozen predictions bam {sha} != {expected_sha256}")
    out_dir.mkdir(parents=True, exist_ok=True)
    dataset = ds.dataset(str(preds_path), format="parquet")
    cols_map = _pred_columns(frozen)
    for source in list(cols_map.values()) + ["current_price", "y_true", "split", *KEY_COLUMNS]:
        if source not in dataset.schema.names:
            raise DLInvalid(f"frozen predictions thieu cot {source}")
    base_cols = list(KEY_COLUMNS) + ["split", "current_price"] + list(cols_map.values())
    val = dataset.to_table(columns=base_cols + ["y_true"], filter=ds.field("split") == "validation")
    test = dataset.to_table(columns=base_cols, filter=ds.field("split") == "test")
    rename = {v: k for k, v in cols_map.items()}
    val = val.rename_columns([rename.get(n, n) for n in val.column_names])
    test = test.rename_columns([rename.get(n, n) for n in test.column_names])
    pq.write_table(val, out_dir / VALIDATION_FILE)
    pq.write_table(test, out_dir / TEST_FILE)
    manifest = {"horizon": horizon, "frozen_pin": {"predictions_sha256": frozen.get("predictions_sha256"), "persistence": frozen["persistence"], "hgb_pure": frozen["hgb_pure"], "hgb_routed": frozen["hgb_routed"]},
                "source": str(preds_path), "source_sha256": sha, "validation": {"file": VALIDATION_FILE, "rows": int(val.num_rows), "columns": val.column_names, "sha256": sha256_file(out_dir / VALIDATION_FILE)},
                "test": {"file": TEST_FILE, "rows": int(test.num_rows), "columns": test.column_names, "sha256": sha256_file(out_dir / TEST_FILE), "has_y_true": "y_true" in test.column_names},
                "pred_columns": cols_map}
    if manifest["test"]["has_y_true"]:
        raise DLFailed("snapshot test khong duoc co y_true")
    atomic_write_json(out_dir / MANIFEST_FILE, manifest)
    return manifest


def snapshot_fingerprint(snapshot_dir: Path | str) -> dict[str, Any]:
    """Bam THUC TE cua manifest va tung payload cua snapshot (khong tin truong tu khai trong manifest)."""
    d = Path(snapshot_dir)
    man = json.loads((d / MANIFEST_FILE).read_text(encoding="utf-8"))
    return {"manifest_sha256": sha256_file(d / MANIFEST_FILE), "validation_sha256": sha256_file(d / man["validation"]["file"]), "test_sha256": sha256_file(d / man["test"]["file"]),
            "source_sha256": man.get("source_sha256"), "pred_columns": man.get("pred_columns"), "horizon": man.get("horizon")}


def verify_snapshot_footers(snapshot_dir: Path | str, *, frozen_pin: dict[str, Any] | None = None, horizon: int | None = None, expected_fingerprint: dict[str, Any] | None = None) -> dict[str, Any]:
    """Chi doc footer/schema/hash (khong giai ma du lieu): test khong co `y_true`; hash payload khop manifest; (neu co) khop PIN frozen cua cau hinh (source sha, anh xa cot, horizon) va
    fingerprint da ghim vao run/EVAL_LOCK. Export va verify la hai tang; runtime binding la tang thu ba."""
    d = Path(snapshot_dir)
    manifest = json.loads((d / MANIFEST_FILE).read_text(encoding="utf-8"))
    problems: list[str] = []
    for part in ("validation", "test"):
        path = d / manifest[part]["file"]
        if sha256_file(path) != manifest[part]["sha256"]:
            problems.append(f"{part}: hash khong khop manifest")
        names = pq.ParquetFile(str(path)).schema_arrow.names
        if part == "test" and "y_true" in names:
            problems.append("test co cot y_true")
        if part == "validation" and "y_true" not in names:
            problems.append("validation thieu y_true")
    if frozen_pin is not None:
        if manifest.get("source_sha256") != frozen_pin["predictions_sha256"]:
            problems.append(f"source_sha256 {manifest.get('source_sha256')} != pin {frozen_pin['predictions_sha256']}")
        if manifest.get("pred_columns") != _pred_columns(frozen_pin):
            problems.append("anh xa cot pred khac pin")
        if horizon is not None and manifest.get("horizon") != int(horizon):
            problems.append(f"horizon {manifest.get('horizon')} != {horizon}")
    if expected_fingerprint is not None:
        got = snapshot_fingerprint(d)
        diff = sorted(k for k in expected_fingerprint if got.get(k) != expected_fingerprint[k])
        if diff:
            problems.append(f"fingerprint snapshot doi so voi luc khoa: {diff}")
    if problems:
        raise DLFailed("baseline snapshot: " + "; ".join(problems))
    return manifest


def _load(path: Path, samples_sha256: str, horizon: int) -> pd.DataFrame:
    frame = pq.read_table(str(path)).to_pandas()
    for column in ("checkin_date", "vn_observation_date"):
        frame[column] = iso_dates(frame[column].to_numpy())
    frame["id"] = row_ids(frame, samples_sha256, horizon)
    return frame.set_index("id", verify_integrity=True)


def load_validation_baseline(snapshot_dir: Path | str, samples_sha256: str, horizon: int, anchor_ids: np.ndarray, current: np.ndarray, y: np.ndarray, *, frozen_pin: dict[str, Any],
                             expected_fingerprint: dict[str, Any] | None = None) -> pd.DataFrame:
    """Ghep theo ID voi anchor validation primary (thu tu `anchor_ids`); kiem PIN nguon + 1-1, current_price va y_true khop CHINH XAC."""
    verify_snapshot_footers(snapshot_dir, frozen_pin=frozen_pin, horizon=horizon, expected_fingerprint=expected_fingerprint)
    frame = _load(Path(snapshot_dir) / VALIDATION_FILE, samples_sha256, horizon)
    missing = [i for i in anchor_ids if i not in frame.index]
    if missing:
        raise DLInvalid(f"baseline thieu {len(missing)} ID cua anchor validation")
    if len(frame) != len(anchor_ids):
        raise DLInvalid(f"baseline validation {len(frame)} hang != anchor {len(anchor_ids)} (ghep khong 1-1)")
    out = frame.loc[list(anchor_ids)]
    if not np.array_equal(out["current_price"].to_numpy(float), np.asarray(current, float)):
        raise DLInvalid("baseline: current_price khong khop dataset")
    if not np.array_equal(out["y_true"].to_numpy(float), np.asarray(y, float)):
        raise DLInvalid("baseline: y_true khong khop dataset")
    return out


def load_test_baseline(snapshot_dir: Path | str, samples_sha256: str, horizon: int, lock: VerifiedLock | None, *, frozen_pin: dict[str, Any],
                       expected_fingerprint: dict[str, Any]) -> pd.DataFrame:
    """Baseline phan test (chi du bao): can VerifiedLock; PIN nguon + fingerprint da khoa; khong co y_true."""
    if not isinstance(lock, VerifiedLock) or lock.horizon != int(horizon):
        raise DLFailed("baseline test: can VerifiedLock dung horizon")
    verify_snapshot_footers(snapshot_dir, frozen_pin=frozen_pin, horizon=horizon, expected_fingerprint=expected_fingerprint)
    return _load(Path(snapshot_dir) / TEST_FILE, samples_sha256, horizon)
