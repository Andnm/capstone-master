"""Co lap: khong import runtime tu regression/shared/DB/xgboost/sklearn; sentinel cua test KHONG BAO GIO lot vao du lieu/tien xu ly/mo hinh cuc bo; nguon upstream khong bi sua."""
from __future__ import annotations

import ast
import json
import shutil
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import pytest

from dl_training import reader
from dl_training.common import sha256_file
from dl_training.config import load_config
from dl_training.data import prepare_horizon
from dltestenv import V1_DIR

PKG = V1_DIR / "dl_training"
FORBIDDEN = {"training", "dataset_builder", "eda", "backend", "app", "mysql", "pymysql", "sqlalchemy", "xgboost", "sklearn", "joblib", "shap", "tensorflow", "keras", "cls_training", "wl_training"}
ALLOWED_LOCAL = {"dl_training"}


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            out.add(node.module.split(".")[0])
    return out


def test_no_runtime_import_of_regression_shared_db_or_tabular_ml_libs():
    seen = {}
    for path in sorted(PKG.rglob("*.py")):
        bad = (_imports(path) & FORBIDDEN)
        if bad:
            seen[str(path.relative_to(PKG))] = bad
    assert not seen, seen
    for path in sorted((V1_DIR / "scripts").glob("*.py")):
        assert not (_imports(path) & FORBIDDEN), path


def test_upstream_copies_have_no_external_imports_beyond_numpy_pandas_stdlib():
    for path in sorted((PKG / "upstream").glob("*.py")):
        mods = _imports(path)
        assert mods <= {"__future__", "typing", "pathlib", "hashlib", "numpy", "pandas", "fractions"}, (path.name, mods)


def test_upstream_source_files_untouched_by_this_package():
    """Pin khop INPUT_MANIFEST (nguon duoc khoa o PASS PLAN-LOCK): neu ai sua nguon, bam LF doi => verify_dev_sources bao drift."""
    from dl_training import upstream_sync
    manifest = json.loads((V1_DIR / "UPSTREAM_MANIFEST.json").read_text(encoding="utf-8"))
    locked = {"cv.py": "9e994343c257a1eed73076a39d2cb0abcbae1b3966be05eb534471c2797e117a", "feature_spec.py": "0605a93c940b52443bd44b512e231e88fb1800a813eb68596503e2f7e0f76872"}
    for e in manifest["entries"]:
        name = Path(e["dest"]).name
        if name in locked:
            assert e["source_sha256_lf"] == locked[name]
    assert upstream_sync.verify_dev_sources() == []


def _sentinel_dataset(synth_h1, tmp_path):
    """Ban sao dataset tong hop voi MOI gia tri o hang TEST bi dat sentinel (nhan + gia hien tai)."""
    src = Path(synth_h1["datasets_root"]) / synth_h1["dataset_version"]
    dst_root = tmp_path / "datasets"
    dst = dst_root / "ds_sentinel_h1"
    shutil.copytree(src, dst)
    table = pq.read_table(dst / "samples.parquet")
    df = table.to_pandas()
    test = (df["split"] == "test").to_numpy()
    assert test.any()
    df.loc[test, "y_price_h1"] = 123456789.0
    df.loc[test, "current_price"] = 987654321.0
    df.loc[test, "rooms_left"] = 77777.0
    df.loc[test, "discount_percent"] = 66666.0
    import pyarrow as pa
    new = pa.Table.from_pandas(df, preserve_index=False, schema=table.schema)
    pq.write_table(new, dst / "samples.parquet")
    pin = {**synth_h1["pin"], "dataset_version": "ds_sentinel_h1", "samples_sha256": sha256_file(dst / "samples.parquet")}
    cfg = load_config(overrides={"test_mode": True, "candidates": {"epochs": [1, 2]}, "horizons": {"1": pin}})
    return cfg, dst_root


def test_test_sentinel_never_reaches_local_data_features_windows_or_scalers(synth_h1, tmp_path):
    cfg, root = _sentinel_dataset(synth_h1, tmp_path)
    reader.AUDIT.clear()
    hd = prepare_horizon(cfg, 1, root)
    banned_values = (123456789.0, 987654321.0, 77777.0, 66666.0)
    arrays = {"y": hd.y, "current": hd.current, "z": hd.z, "values": hd.parts.values, "fixed": hd.parts.fixed.astype(float), "flags": hd.parts.flags.astype(float), "seq": hd.windows.seq.astype(float),
              "age": hd.windows.age.astype(float)}
    for name, arr in arrays.items():
        for v in banned_values:
            assert not np.isin(arr, v).any(), (name, v)
    assert set(hd.frame["split"]) == {"train", "validation"}
    assert all(a["test_rows_materialized"] == 0 for a in reader.AUDIT)
    # thong ke scaler cung khong mang dau vet sentinel
    from dl_training.features import fit_scaler
    sc = fit_scaler(hd.parts, hd.train_idx)
    assert np.all(np.abs(sc.mean) < 1e6) and np.all(sc.std < 1e6)


def test_future_rows_after_cutoff_never_in_context(synth_h1):
    ctx = reader.read_context_frame(synth_h1["samples_path"], "2026-08-20")
    assert ctx["vn_observation_date"].max() <= "2026-08-20"
    assert "y_price_h1" not in ctx.columns and not any(c.startswith(("y_", "label_", "has_label_")) for c in ctx.columns)
