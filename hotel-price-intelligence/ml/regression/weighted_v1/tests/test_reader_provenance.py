"""T14, T20, T29 + doc du lieu/giao dich: reader khong nap nhan test (spy + poison), manifest, CODE_MANIFEST, giao dich, snapshot."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import wl_training.reader as rd
from synth import SENTINEL, write_workspace
from wl_training import provenance as prov
from wl_training.common import WLFailed, WLInvalidInput, file_sha256
from wl_training.runner import RunTransaction

COLS = ["hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date", "warehouse_record_id", "inference_mode", "city", "lead_time_bucket", "current_price",
        "label_usable_h1", "y_price_h1", "x0", "x1"]


def test_T20_reader_never_materializes_test_labels_poison_and_spy(tmp_path, monkeypatch):
    ws, _ = write_workspace(tmp_path)
    path = ws / "outputs" / "datasets" / "ds_x" / "samples.parquet"
    seen = {}
    real_open = rd._open_dataset

    class Spy:
        def __init__(self, inner):
            self.inner = inner

        def to_table(self, columns=None, filter=None, **kw):
            seen["columns"], seen["filter"] = list(columns), str(filter)
            return self.inner.to_table(columns=columns, filter=filter, **kw)

    monkeypatch.setattr(rd, "_open_dataset", lambda p: Spy(real_open(p)))
    rd.AUDIT.clear()
    frame = rd.read_samples(path, COLS)
    assert set(frame["split"]) == {"train", "validation"}
    for col in frame.columns:
        if pd.api.types.is_numeric_dtype(frame[col]):
            assert not (frame[col] == SENTINEL).any(), f"nhan test doc hai lot vao cot {col}"       # poison khong xuat hien
    assert "y_price_h3" not in frame.columns and "y_price_h3" not in seen["columns"]
    assert "train" in seen["filter"] and "validation" in seen["filter"] and "test" not in seen["filter"]
    audit = rd.AUDIT[-1]
    assert audit["test_rows_materialized"] == 0 and audit["splits_observed"] == ["train", "validation"]


def test_T20_forbidden_splits_and_frozen_reader(tmp_path):
    ws, _ = write_workspace(tmp_path)
    path = ws / "outputs" / "datasets" / "ds_x" / "samples.parquet"
    with pytest.raises(WLFailed):
        rd._read(path, COLS, ("train", "test"), rd.ALLOWED_SPLITS, "x")
    with pytest.raises(WLFailed):
        rd._read(path, COLS, ("test",), rd.ALLOWED_SPLITS, "x")
    fro = rd.read_frozen_validation(ws / "frozen" / "h1_predictions.parquet", ["hotel_id", "y_true"])
    assert set(fro["split"]) == {"validation"} and not (fro["y_true"] == SENTINEL).any()


def test_T20_projection_has_no_foreign_labels():
    cols = rd.projection_columns(["x0", "city"], 1)
    assert "y_price_h1" in cols and "label_usable_h1" in cols and "warehouse_record_id" in cols
    assert not [c for c in cols if c.startswith("y_price_h") and not c.endswith("_h1")]
    with pytest.raises(WLFailed):
        rd.assert_no_foreign_labels(cols + ["y_price_h3"], 1)


def test_prepare_frames_usable_filter_primary_population_and_invalid(tmp_path):
    ws, _ = write_workspace(tmp_path, with_unseen_val_hotel=True)
    raw = rd.read_samples(ws / "outputs" / "datasets" / "ds_x" / "samples.parquet", COLS)
    train, val, info = rd.prepare_horizon_frames(raw, 1)
    assert info["validation_all_rows"] > info["validation_primary_rows"] and "hotel-unseen" not in set(val["hotel_id"])
    assert info["train_hotels"] == 12 and train["vn_observation_date"].map(type).eq(str).all()
    assert list(train.index) == list(range(len(train)))
    bad = raw.copy()
    bad.loc[bad.index[0], "y_price_h1"] = np.inf
    with pytest.raises(WLInvalidInput):
        rd.prepare_horizon_frames(bad, 1)
    dropped = raw.copy()
    dropped.loc[dropped.index[:50], "label_usable_h1"] = False               # hang khong dung duoc bi loai, khong bao loi
    t2, _, i2 = rd.prepare_horizon_frames(dropped, 1)
    assert i2["train_rows"] < info["train_rows"] and len(t2) == i2["train_rows"]


def _mini_manifest(tmp_path, versions=None):
    f1, f2 = tmp_path / "a.txt", tmp_path / "b.txt"
    f1.write_text("alpha", encoding="utf-8")
    f2.write_text("beta", encoding="utf-8")
    man = {"files": {"a.txt": {"group": "dataset", "bytes": f1.stat().st_size, "sha256": file_sha256(f1)}, "b.txt": {"group": "dataset", "bytes": f2.stat().st_size, "sha256": file_sha256(f2)}},
           "library_versions": versions if versions is not None else prov.current_library_versions()}
    mp = tmp_path / "INPUT_MANIFEST.json"
    mp.write_text(json.dumps(man), encoding="utf-8")
    return mp, f1


def test_T14_T29_input_manifest_hash_and_runtime_checks(tmp_path):
    mp, f1 = _mini_manifest(tmp_path)
    ok = prov.verify_input_manifest(mp, file_sha256(mp), tmp_path)
    assert ok["n_files_verified"] == 2 and ok["runtime_checked"]
    with pytest.raises(WLFailed):
        prov.verify_input_manifest(mp, "0" * 64, tmp_path)                      # SHA cua chinh manifest lech ghim
    f1.write_text("tampered", encoding="utf-8")
    with pytest.raises(WLFailed):
        prov.verify_input_manifest(mp, file_sha256(mp), tmp_path)               # tep dau vao bi doi
    mp2, _ = _mini_manifest(tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path, versions={"sklearn": "0.0"})
    with pytest.raises(WLFailed):
        prov.verify_input_manifest(mp2, file_sha256(mp2), mp2.parent)           # thu vien lech manifest
    assert prov.verify_input_manifest(mp2, file_sha256(mp2), mp2.parent, check_runtime=False)["runtime_checked"] is False


def test_T14_code_manifest_detects_change_and_excludes_noise(tmp_path):
    root = tmp_path / "code"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "a.py").write_text("x=1\n", encoding="utf-8")
    (root / "__pycache__").mkdir()
    (root / "__pycache__" / "a.pyc").write_bytes(b"junk")
    (root / "results").mkdir()
    (root / "results" / "r.json").write_text("{}", encoding="utf-8")
    man = prov.build_code_manifest(root)
    assert list(man["files"]) == ["pkg/a.py"]
    mp = tmp_path / "CODE_MANIFEST.json"
    mp.write_text(json.dumps(man), encoding="utf-8")
    assert prov.verify_code_manifest(mp, root)["n_files"] == 1
    (root / "pkg" / "a.py").write_text("x=2\n", encoding="utf-8")
    with pytest.raises(WLFailed):
        prov.verify_code_manifest(mp, root)


def test_T29_transaction_refuses_overwrite_and_failed_runs_leave_no_result(tmp_path):
    tx = RunTransaction(tmp_path, "run1")
    tx.write_json("x.json", {"a": 1})
    final = tx.commit()
    assert final.is_dir() and (final / "x.json").is_file() and not (tmp_path / "run1.tmp").exists()
    with pytest.raises(WLFailed):
        RunTransaction(tmp_path, "run1")                                          # ten da ton tai
    tx2 = RunTransaction(tmp_path, "run2")
    failed = tx2.fail("FAILED", "boom", None)
    assert failed.name.startswith("run2.failed-") and (failed / "FAILED.json").is_file() and not (tmp_path / "run2").exists()
    with pytest.raises(WLFailed):
        RunTransaction(tmp_path, "run2")                                          # khong ghi de ca khi chi con thu muc failed


def test_exposure_snapshot_fields_and_hash():
    snap = prov.exposure_snapshot(config_sha256="c" * 64, protocol_sha256="p" * 64, input_manifest={"n": 1}, reader_audit=[{"test_rows_materialized": 0}], code=None, run_role="primary_dev")
    assert snap["test_label_rows_materialized"] == 0 and len(snap["snapshot_sha256"]) == 64 and snap["run_role"] == "primary_dev" and snap["prior_exposure"] == []
    assert not any("no weighted-loss result" in s or "chua ai thay" in s for s in snap["statements"])                    # khong khang dinh toan cuc 'chua ai thay ket qua'
    assert any("before the first model fit of this execution" in s for s in snap["statements"])
    bad = prov.exposure_snapshot(config_sha256="c", protocol_sha256="p", input_manifest={}, reader_audit=[{"test_rows_materialized": 3}], code=None, run_role="synthetic_fixture")
    assert bad["test_label_rows_materialized"] == 3


def test_08b_run_roles_do_not_share_a_no_prior_results_claim(tmp_path):
    kw = dict(config_sha256="c", protocol_sha256="p", input_manifest={}, reader_audit=[], code=None)
    f = tmp_path / "claude_results.json"
    f.write_text("{}", encoding="utf-8")
    prior = prov.build_prior_exposure(["read Claude's results.json before this replication"], [f])
    assert prior[0] == {"note": "read Claude's results.json before this replication"} and prior[1]["sha256"] == file_sha256(f) and prior[1]["bytes"] == 2
    rep = prov.exposure_snapshot(**kw, run_role="independent_replication", prior_exposure=prior)
    dev = prov.exposure_snapshot(**kw, run_role="primary_dev")
    assert rep["prior_exposure_declared"] is True and dev["prior_exposure_declared"] is False and rep["run_role"] != dev["run_role"]
    with pytest.raises(WLFailed):
        prov.exposure_snapshot(**kw, run_role="independent_replication", prior_exposure=[])             # replication khong duoc de trong khai bao tiep xuc
    with pytest.raises(WLFailed):
        prov.exposure_snapshot(**kw, run_role="oops")
    with pytest.raises(WLFailed):
        prov.build_prior_exposure([" "])
    with pytest.raises(WLFailed):
        prov.build_prior_exposure(None, [tmp_path / "missing.json"])


def test_low_priority_returns_status_dict():
    out = prov.set_low_priority()
    assert set(out) >= {"priority", "ok"}
