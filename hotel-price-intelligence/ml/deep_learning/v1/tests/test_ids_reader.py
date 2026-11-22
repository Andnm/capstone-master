"""T1, T8, T28, T30 + hop dong reader/EVAL_LOCK (khong doc test, khong cot nhan trong ngu canh)."""
from __future__ import annotations

import json
import shutil

import numpy as np
import pandas as pd
import pyarrow.dataset as ds
import pytest

from dl_training import baseline as bl
from dl_training import evallock, reader
from dl_training.common import DLFailed, DLInvalid
from dl_training.features import BASE_FEATURES
from dl_training.ids import ids_sha256, row_id, row_ids


def _frame(h, c, s, o):
    return pd.DataFrame({"hotel_id": h, "checkin_date": c, "canonical_series_id": s, "vn_observation_date": o})


def test_T1_ids_invariant_to_order_and_unique():
    f = _frame(["a", "b", "a"], ["2026-09-01", "2026-09-02", "2026-09-03"], ["s1", "s2", "s3"], ["2026-08-01", "2026-08-02", "2026-08-03"])
    ids = row_ids(f, "x" * 64, 1)
    ids_rev = row_ids(f.iloc[::-1].reset_index(drop=True), "x" * 64, 1)
    assert list(ids) == list(ids_rev[::-1]) and ids_sha256(list(ids)) == ids_sha256(list(ids_rev))
    dup = pd.concat([f, f.iloc[[0]]], ignore_index=True)
    with pytest.raises(DLInvalid):
        row_ids(dup, "x" * 64, 1)


def test_T1_ids_depend_on_sha_horizon_and_date_normalisation():
    a = row_id("s" * 64, 1, "h", "2026-09-01", "c", "2026-08-01")
    assert a != row_id("t" * 64, 1, "h", "2026-09-01", "c", "2026-08-01")
    assert a != row_id("s" * 64, 3, "h", "2026-09-01", "c", "2026-08-01")
    import datetime as dt
    assert a == row_id("s" * 64, 1, "h", dt.date(2026, 9, 1).isoformat(), "c", "2026-08-01")
    with pytest.raises(DLInvalid):
        row_id("s" * 64, 1, "h", "01/09/2026", "c", "2026-08-01")


def test_T30_row_id_injective_against_separator_ambiguity():
    # nhieu cap chuoi cho cung chuoi noi `|` nhung JSON-array tach duoc
    a = row_id("s" * 64, 1, "x|y", "2026-09-01", "z", "2026-08-01")
    b = row_id("s" * 64, 1, "x", "2026-09-01", "y|z", "2026-08-01")
    c = row_id("s" * 64, 1, 'x","y', "2026-09-01", "z", "2026-08-01")
    assert len({a, b, c}) == 3
    assert a.startswith("dl-row-v1:") and len(a) == len("dl-row-v1:") + 64


def test_T8_local_readers_never_materialize_test(synth_h1, monkeypatch):
    path = synth_h1["samples_path"]
    calls = []
    real_open = reader._open_dataset

    class Spy:
        def __init__(self, inner):
            self.inner = inner
            self.schema = inner.schema

        def to_table(self, columns=None, filter=None, **kw):
            calls.append({"columns": list(columns), "filter": str(filter)})
            return self.inner.to_table(columns=columns, filter=filter, **kw)

    monkeypatch.setattr(reader, "_open_dataset", lambda p: Spy(real_open(p)))
    reader.AUDIT.clear()
    anc = reader.read_anchor_frame(path, 1, BASE_FEATURES)
    ctx = reader.read_context_frame(path, "2026-08-30")
    assert "test" not in set(anc["split"].astype(str)) and "test" not in set(ctx["split"].dropna().astype(str))
    assert all(a["test_rows_materialized"] == 0 for a in reader.AUDIT)
    # predicate Arrow CO LOAI test truoc khi doc (khong chi sau khi doc)
    assert any("split" in c["filter"] and "test" in c["filter"] for c in calls[1:])
    # khong cot nhan cua horizon khac / khong co cot y_* trong ngu canh
    ctx_cols = [c for c in calls[1]["columns"]]
    assert not any(c.startswith(("y_", "has_label_", "label_")) for c in ctx_cols)
    with pytest.raises(DLFailed):
        reader.read_anchor_frame(path, 1, BASE_FEATURES, splits=("train", "test"))


def test_T8_context_reader_includes_null_split_rows(synth_h1):
    ctx = reader.read_context_frame(synth_h1["samples_path"], "2026-08-27")
    assert ctx["split"].isna().any()                       # vung purge nam trong ngu canh (feature qua khu)


def test_context_projection_rejects_label_columns():
    with pytest.raises(DLInvalid):
        reader._assert_context_columns(["current_price", "y_price_h1"])
    with pytest.raises(DLInvalid):
        reader._assert_context_columns(["label_usable_h1"])


def test_verified_lock_cannot_be_forged_and_test_readers_require_it(synth_h1):
    with pytest.raises(DLInvalid):
        evallock.VerifiedLock(1, "c", "s", ("m",), "x", _token=object())
    with pytest.raises(DLFailed):
        reader.read_test_targets(synth_h1["samples_path"], 1, None)
    with pytest.raises(DLFailed):
        reader.read_test_anchor_features(synth_h1["samples_path"], 1, BASE_FEATURES, None)
    with pytest.raises(DLFailed):
        reader.read_context_frame(synth_h1["samples_path"], "2026-09-05", lock="not a lock")  # type: ignore[arg-type]


def _lock(tmp_path, ckpt_bytes=b"abc"):
    ck = tmp_path / "units" / "w.pt"
    ck.parent.mkdir(parents=True)
    ck.write_bytes(ckpt_bytes)
    from dl_training.common import sha256_file
    evallock.write_lock(tmp_path / "EVAL_LOCK.json", horizon=1, config_sha256="c" * 64, samples_sha256="s" * 64,
                        registered_models={"m": {"kind": "nn_finalist", "checkpoints": {"units/w.pt": sha256_file(ck)}}, "persistence": {"kind": "baseline"}},
                        validation_ids_sha256="v" * 64, validation_complete=True)
    return tmp_path / "EVAL_LOCK.json", ck


def test_eval_lock_verified_by_content_not_exists(tmp_path):
    path, ck = _lock(tmp_path)
    lock = evallock.verify_lock(path, horizon=1, config_sha256="c" * 64, samples_sha256="s" * 64)
    assert lock.registered_models == ("m", "persistence")
    body = json.loads(path.read_text(encoding="utf-8"))
    body["registered_models"]["extra_model"] = {"kind": "baseline"}
    path.write_text(json.dumps(body), encoding="utf-8")
    with pytest.raises(DLInvalid):
        evallock.verify_lock(path, horizon=1, config_sha256="c" * 64, samples_sha256="s" * 64)


def test_eval_lock_checkpoint_tamper_wrong_config_incomplete_validation_and_single_scoring(tmp_path):
    path, ck = _lock(tmp_path)
    ck.write_bytes(b"tampered")
    with pytest.raises(DLInvalid):
        evallock.verify_lock(path, horizon=1, config_sha256="c" * 64, samples_sha256="s" * 64)
    path2, ck2 = _lock(tmp_path / "b")
    with pytest.raises(DLInvalid):
        evallock.verify_lock(path2, horizon=1, config_sha256="d" * 64, samples_sha256="s" * 64)
    with pytest.raises(DLInvalid):
        evallock.verify_lock(path2, horizon=3, config_sha256="c" * 64, samples_sha256="s" * 64)
    evallock.verify_lock(path2, horizon=1, config_sha256="c" * 64, samples_sha256="s" * 64)
    evallock.record_exposure(path2, "test_scored", 1)
    with pytest.raises(DLFailed):
        evallock.verify_lock(path2, horizon=1, config_sha256="c" * 64, samples_sha256="s" * 64)
    path3 = tmp_path / "c"
    path3.mkdir()
    evallock.write_lock(path3 / "EVAL_LOCK.json", horizon=1, config_sha256="c" * 64, samples_sha256="s" * 64, registered_models={"m": {"kind": "baseline"}}, validation_ids_sha256="v",
                        validation_complete=False)
    with pytest.raises(DLFailed):
        evallock.verify_lock(path3 / "EVAL_LOCK.json", horizon=1, config_sha256="c" * 64, samples_sha256="s" * 64)
    with pytest.raises(DLFailed):
        evallock.verify_lock(tmp_path / "missing" / "EVAL_LOCK.json", horizon=1, config_sha256="c" * 64, samples_sha256="s" * 64)


def test_eval_lock_idempotent_and_refuses_change(tmp_path):
    kw = dict(horizon=1, config_sha256="c" * 64, samples_sha256="s" * 64, registered_models={"m": {"kind": "baseline"}}, validation_ids_sha256="v", validation_complete=True)
    first = evallock.write_lock_idempotent(tmp_path / "EVAL_LOCK.json", **kw)
    assert evallock.write_lock_idempotent(tmp_path / "EVAL_LOCK.json", **kw) == first
    kw2 = {**kw, "registered_models": {"m": {"kind": "baseline"}, "z": {"kind": "baseline"}}}
    with pytest.raises(DLInvalid):
        evallock.write_lock_idempotent(tmp_path / "EVAL_LOCK.json", **kw2)


def test_T28_baseline_snapshot_test_part_has_no_y_true(synth_h1, tmp_path):
    d = synth_h1["snapshot_dir"]
    man = bl.verify_snapshot_footers(d)
    assert man["test"]["has_y_true"] is False
    names_val = ds.dataset(str(d / bl.VALIDATION_FILE)).schema.names
    names_test = ds.dataset(str(d / bl.TEST_FILE)).schema.names
    assert "y_true" in names_val and "y_true" not in names_test
    shutil.copytree(d, tmp_path / "bad")
    import pyarrow.parquet as pq
    t = pq.read_table(tmp_path / "bad" / bl.TEST_FILE).append_column("y_true", pq.read_table(tmp_path / "bad" / bl.TEST_FILE)["current_price"])
    pq.write_table(t, tmp_path / "bad" / bl.TEST_FILE)
    with pytest.raises(DLFailed):
        bl.verify_snapshot_footers(tmp_path / "bad")


def test_baseline_loaders_require_lock_and_one_to_one(synth_h1, prepared_h1):
    hd = prepared_h1
    pin = synth_h1["pin"]["frozen"]
    fp = bl.snapshot_fingerprint(synth_h1["snapshot_dir"])
    with pytest.raises(DLFailed):
        bl.load_test_baseline(synth_h1["snapshot_dir"], hd.samples_sha256, 1, None, frozen_pin=pin, expected_fingerprint=fp)
    v = hd.val_idx[hd.seen[hd.val_idx]]                            # frozen chi phu primary
    assert len(v) < len(hd.val_idx)                                # fixture co hotel chua thay => khong phai primary
    base = bl.load_validation_baseline(synth_h1["snapshot_dir"], hd.samples_sha256, 1, hd.ids[v], hd.current[v], hd.y[v], frozen_pin=pin, expected_fingerprint=fp)
    assert len(base) == len(v)
    with pytest.raises(DLInvalid):                                 # sai y -> khong khop
        bl.load_validation_baseline(synth_h1["snapshot_dir"], hd.samples_sha256, 1, hd.ids[v], hd.current[v], hd.y[v] + 1.0, frozen_pin=pin)
    with pytest.raises(DLInvalid):                                 # thieu ID (frozen nhieu hon anchor => khong 1-1)
        bl.load_validation_baseline(synth_h1["snapshot_dir"], hd.samples_sha256, 1, hd.ids[v][:-1], hd.current[v][:-1], hd.y[v][:-1], frozen_pin=pin)
    with pytest.raises(DLInvalid):                                 # them anchor khong primary => thieu ID trong baseline
        bl.load_validation_baseline(synth_h1["snapshot_dir"], hd.samples_sha256, 1, hd.ids[hd.val_idx], hd.current[hd.val_idx], hd.y[hd.val_idx], frozen_pin=pin)


_poison_snapshot = __import__("synth").poison_snapshot


def test_R2_snapshot_source_pin_and_mapping_bound_to_config_not_to_own_manifest(synth_h1, prepared_h1, tmp_path):
    hd, pin = prepared_h1, synth_h1["pin"]["frozen"]
    v = hd.val_idx[hd.seen[hd.val_idx]]
    _poison_snapshot(synth_h1["snapshot_dir"], tmp_path / "poison")
    # truoc day: loader tra 93/93 hang (manifest tu nhat quan). Nay: nguon sai bi chan vi PIN cua cau hinh
    with pytest.raises(DLFailed, match="source_sha256"):
        bl.verify_snapshot_footers(tmp_path / "poison", frozen_pin=pin, horizon=1)
    with pytest.raises(DLFailed, match="source_sha256"):
        bl.load_validation_baseline(tmp_path / "poison", hd.samples_sha256, 1, hd.ids[v], hd.current[v], hd.y[v], frozen_pin=pin)
    bl.verify_snapshot_footers(tmp_path / "poison")                                                  # khong pin: chi nhat quan noi bo (day la tang export/package, khong thay the pin)
    # nguon DUNG pin nhung payload doi + manifest cap nhat: chi fingerprint da khoa moi bat duoc
    _poison_snapshot(synth_h1["snapshot_dir"], tmp_path / "payload", source_sha=None)
    fp = bl.snapshot_fingerprint(synth_h1["snapshot_dir"])
    bl.verify_snapshot_footers(tmp_path / "payload", frozen_pin=pin, horizon=1)
    with pytest.raises(DLFailed, match="fingerprint"):
        bl.verify_snapshot_footers(tmp_path / "payload", frozen_pin=pin, horizon=1, expected_fingerprint=fp)
    # anh xa cot / horizon sai
    shutil.copytree(synth_h1["snapshot_dir"], tmp_path / "map")
    man = json.loads((tmp_path / "map" / bl.MANIFEST_FILE).read_text(encoding="utf-8"))
    man["pred_columns"]["pred_hgb_pure"] = "pred_other"
    (tmp_path / "map" / bl.MANIFEST_FILE).write_text(json.dumps(man), encoding="utf-8")
    with pytest.raises(DLFailed, match="anh xa cot"):
        bl.verify_snapshot_footers(tmp_path / "map", frozen_pin=pin, horizon=1)
    with pytest.raises(DLFailed, match="horizon"):
        bl.verify_snapshot_footers(synth_h1["snapshot_dir"], frozen_pin=pin, horizon=3)


def test_R2_eval_lock_binds_baseline_fingerprint_and_blocks_test_after_change(run_h1, synth_h1, tmp_path):
    d = tmp_path / "copy"
    shutil.copytree(run_h1["dir"], d)
    (d / "TEST_EXPOSURE.json").unlink()
    body = json.loads((d / "EVAL_LOCK.json").read_text(encoding="utf-8"))
    assert body["extra"]["baseline_snapshot"] == bl.snapshot_fingerprint(synth_h1["snapshot_dir"]) and body["extra"]["frozen"] == synth_h1["pin"]["frozen"]
    kw = dict(horizon=1, config_sha256=synth_h1["cfg"]["config_sha256"], samples_sha256=run_h1["report"]["dataset"]["pins"]["samples_sha256"])
    evallock.verify_lock(d / "EVAL_LOCK.json", baseline_dir=synth_h1["snapshot_dir"], baseline_fingerprint_fn=bl.snapshot_fingerprint, **kw)
    _poison_snapshot(synth_h1["snapshot_dir"], tmp_path / "changed", source_sha=None)               # snapshot doi SAU validation (payload + manifest cap nhat cho khop)
    with pytest.raises(DLInvalid, match="baseline snapshot doi"):
        evallock.verify_lock(d / "EVAL_LOCK.json", baseline_dir=tmp_path / "changed", baseline_fingerprint_fn=bl.snapshot_fingerprint, **kw)
    with pytest.raises(DLInvalid):                                                                    # co baseline_dir ma thieu ham kiem => khong bo qua am tham
        evallock.verify_lock(d / "EVAL_LOCK.json", baseline_dir=synth_h1["snapshot_dir"], **kw)
