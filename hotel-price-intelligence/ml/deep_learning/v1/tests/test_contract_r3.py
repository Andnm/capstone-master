"""GPT 10 (C1-C5): COMPLETE semantic + dependency closure, ngan sach o fit cuoi/horizon/clock, reload bang nhau tuyet doi, strata dang ky, commit test ben vung + fault injection.

Dung fixture phien `run_h1` (conftest). Moi kich ban SAO CHEP run day du roi "tua lai" ve trang thai can thu; khong du lieu that, khong GPU.
"""
from __future__ import annotations

import dataclasses
import json
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import torch

from dl_training import artifact, evallock, metrics, pipeline as pl, reader, runner, trial, verify
from dl_training.artifact import write_complete
from dl_training.common import DLFailed, DLInvalid, atomic_write_json, sha256_file, sha256_json
from dl_training.data import prepare_horizon

CPU = torch.device("cpu")


# ------------------------------------------------------------------ tien ich
def _copy(run, tmp_path, name="h1") -> Path:
    d = tmp_path / name
    shutil.copytree(run["dir"], d)
    return d


def _recomplete(d: Path, **extra_over) -> None:
    """Dung lai COMPLETE tu cac tep HIEN CO (ke tan cong 'hop thuc hoa' tap tep sau khi sua): bam dung, identity/stage cu."""
    old = json.loads((d / "COMPLETE").read_text(encoding="utf-8"))["extra"]
    files = [p for p in sorted(d.rglob("*")) if p.is_file() and not p.name.startswith("COMPLETE") and not p.name.endswith(".tmp")]
    write_complete(d, files, extra={**old, **extra_over})


def _validation_state(run, tmp_path, name="h1") -> Path:
    """Tra ve trang thai ngay SAU stage validation (EVAL_LOCK + bang validation + don vi), TRUOC test."""
    d = _copy(run, tmp_path, name)
    for n in ("COMPLETE", "TEST_EXPOSURE.json", "h1_evaluation_test.parquet", "h1_test_block.json", "h1_test_receipt.json"):
        (d / n).unlink()
    return d


def _args(run, d, **kw):
    s = run["s"]
    return (s["cfg"], 1, s["datasets_root"], s["snapshot_dir"], d, CPU), kw


def _go(run, d, **kw):
    a, k = _args(run, d, **kw)
    return runner.run_horizon(*a, **k)


def _semantic(run, d, stage="all_complete"):
    return verify.verify_run(d, expected_identity=run["report"]["identity"], required_stage=stage, horizon=1, level="semantic")


# ------------------------------------------------------------------ C1: COMPLETE semantic + dependency closure
def test_C1_semantic_verifies_real_run_and_integrity_level_is_not_called_semantic(run_h1, run_h3):
    for run, h in ((run_h1, 1), (run_h3, 3)):
        res = verify.verify_run(run["dir"], expected_identity=run["report"]["identity"], required_stage="all_complete", horizon=h, level="semantic")
        assert res["level"] == "semantic" and len(res["models"]) == 6 and res["seeds"] == run["s"]["cfg"]["seeds"] and res["cv_units"] == 16 * 3 * 2
        low = verify.verify_run(run["dir"], horizon=h, level="integrity")
        assert low["level"] == "integrity" and "KHONG kiem semantic" in low["note"]


def test_C1_m10_counterexample_failed_report_without_units_is_not_accepted(run_h1, tmp_path):
    """Phan vi du GPT m10: report tu nhan TECH_FAIL, lock tham chieu checkpoint khong co, COMPLETE hop le ve byte: truoc day ACCEPTED."""
    d = tmp_path / "bare"
    d.mkdir()
    for p in run_h1["dir"].iterdir():
        if p.is_file() and not p.name.startswith("COMPLETE"):
            shutil.copy2(p, d / p.name)
    report = json.loads((d / "h1_report.json").read_text(encoding="utf-8"))
    report.update({"status": "TECH_FAIL", "contract_complete": False})
    atomic_write_json(d / "h1_report.json", report)
    old = json.loads((run_h1["dir"] / "COMPLETE").read_text(encoding="utf-8"))["extra"]
    files = [p for p in sorted(d.rglob("*")) if p.is_file()]
    write_complete(d, files, extra={**old, "stage": "validation_complete"})
    artifact.verify_complete(d, expected_identity=old["identity"], required_stage="validation_complete", horizon=1)          # lop byte: van chap nhan (lo hong cu)
    with pytest.raises(DLInvalid, match="semantic"):
        verify.verify_run(d, expected_identity=old["identity"], required_stage="validation_complete", horizon=1, level="semantic")


@pytest.mark.parametrize("case", ["failed_report", "no_units", "missing_seed_unit", "missing_full_model", "missing_cv_unit", "stage_vs_report", "unit_identity", "unit_status", "lock_baseline",
                                  "exposure_extra_scored", "receipt_hash", "table_ids", "run_identity_missing", "claim_mismatch", "report_identity", "lock_checkpoint_hash"])
def test_C1_semantic_rejects_each_inconsistency_even_with_re_signed_complete(run_h1, tmp_path, case):
    d = _copy(run_h1, tmp_path)
    seed = run_h1["s"]["cfg"]["seeds"][1]
    if case == "failed_report":
        rep = json.loads((d / "h1_report.json").read_text(encoding="utf-8"))
        rep.update({"status": "TECH_FAIL", "contract_complete": False})
        atomic_write_json(d / "h1_report.json", rep)
        _recomplete(d)
        match = "tu nhan"
    elif case == "no_units":
        shutil.rmtree(d / "units")
        _recomplete(d)
        match = "KHONG co trong COMPLETE|thieu|listing"
    elif case == "missing_seed_unit":
        shutil.rmtree(d / "units" / "h1" / "mlp_l2" / "full" / f"seed{seed}")
        _recomplete(d)
        match = "mlp_l2"
    elif case == "missing_full_model":
        shutil.rmtree(d / "units" / "h1" / "a1_drop_history_derived")
        _recomplete(d)
        match = "a1_drop_history_derived"
    elif case == "missing_cv_unit":
        shutil.rmtree(next((d / "units" / "h1" / "lstm-S-e1" / "fold0").glob("seed*")))
        _recomplete(d)
        match = "lstm-S-e1"
    elif case == "stage_vs_report":
        _recomplete(d, stage="validation_complete")
        match = "stage_requested|khoi `test`"
    elif case == "unit_identity":
        up = d / "units" / "h1" / "mlp_l2" / "full" / f"seed{seed}" / artifact.UNIT_FILE
        u = json.loads(up.read_text(encoding="utf-8"))
        u["identity"]["env_fingerprint"] = "0" * 64
        u["identity_sha256"] = sha256_json(u["identity"])
        up.write_text(json.dumps(u), encoding="utf-8")
        _recomplete(d)
        match = "identity khac run"
    elif case == "unit_status":
        up = d / "units" / "h1" / "mlp_l2" / "full" / f"seed{seed}" / artifact.UNIT_FILE
        u = json.loads(up.read_text(encoding="utf-8"))
        u["status"] = "running"
        up.write_text(json.dumps(u), encoding="utf-8")
        _recomplete(d)
        match = "status=running"
    elif case == "lock_baseline":
        lp = d / "EVAL_LOCK.json"
        lock = json.loads(lp.read_text(encoding="utf-8"))
        lock["extra"]["baseline_snapshot"] = {**lock["extra"]["baseline_snapshot"], "validation_sha256": "0" * 64}
        lock["lock_sha256"] = sha256_json({k: v for k, v in lock.items() if k != "lock_sha256"})
        lp.write_text(json.dumps(lock), encoding="utf-8")
        _recomplete(d, eval_lock_sha256=lock["lock_sha256"])
        match = "EVAL_LOCK"
    elif case == "lock_checkpoint_hash":                                                           # lock ghi bam checkpoint KHAC tep that (lock + report + COMPLETE deu duoc ky lai cho nhat quan)
        lp = d / "EVAL_LOCK.json"
        lock = json.loads(lp.read_text(encoding="utf-8"))
        key = next(iter(lock["registered_models"]["mlp_l2"]["checkpoints"]))
        lock["registered_models"]["mlp_l2"]["checkpoints"][key] = "0" * 64
        lock["lock_sha256"] = sha256_json({k: v for k, v in lock.items() if k != "lock_sha256"})
        lp.write_text(json.dumps(lock), encoding="utf-8")
        rep = json.loads((d / "h1_report.json").read_text(encoding="utf-8"))
        rep["eval_lock_sha256"] = lock["lock_sha256"]
        atomic_write_json(d / "h1_report.json", rep)
        _recomplete(d, eval_lock_sha256=lock["lock_sha256"])
        match = "trong lock != COMPLETE"
    elif case == "exposure_extra_scored":
        ep = d / "TEST_EXPOSURE.json"
        ev = json.loads(ep.read_text(encoding="utf-8"))
        ev["events"].append(dict(ev["events"][-1]))
        ep.write_text(json.dumps(ev), encoding="utf-8")
        _recomplete(d)
        match = "DUNG 1 test_scored"
    elif case == "receipt_hash":
        rp = d / "h1_test_receipt.json"
        rc = json.loads(rp.read_text(encoding="utf-8"))
        rc["table_sha256"] = "0" * 64
        rp.write_text(json.dumps(rc), encoding="utf-8")
        _recomplete(d)
        match = "receipt test"
    elif case == "table_ids":
        tp = d / "h1_evaluation_test.parquet"
        t = pd.read_parquet(tp)
        t.iloc[::-1].reset_index(drop=True).to_parquet(tp, index=False)
        _recomplete(d)
        match = "receipt test|bang test"
    elif case == "run_identity_missing":
        (d / "RUN_IDENTITY.json").unlink()
        _recomplete(d)
        match = "thieu artifact bat buoc"
    elif case == "claim_mismatch":
        _recomplete(d, claim_final="C2" if run_h1["report"]["claim_final"]["class"]["class"] != "C2" else "C0")
        match = "claim_final"
    else:
        rep = json.loads((d / "h1_report.json").read_text(encoding="utf-8"))
        rep["identity"]["device"] = "cuda"
        atomic_write_json(d / "h1_report.json", rep)
        _recomplete(d)
        match = "report.identity"
    err = (DLInvalid, DLFailed)
    with pytest.raises(err, match=match):
        verify.verify_run(d, horizon=1, level="semantic")


# ------------------------------------------------------------------ C2: ngan sach o fit cuoi / horizon / dong ho
class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_C2_last_new_fit_over_horizon_cap_is_incomplete_even_if_each_fit_under_cap(run_h1, tmp_path, monkeypatch):
    d = _validation_state(run_h1, tmp_path)
    for n in ("EVAL_LOCK.json", "h1_evaluation_validation.parquet"):
        (d / n).unlink()
    shutil.rmtree(d / "units" / "h1" / "a1_drop_history_derived" / "full" / f"seed{run_h1['s']['cfg']['seeds'][-1]}")          # chi fit lai DUNG 1 don vi (fit cuoi)
    real = pl.fit_predict
    calls = []

    def slow_last(*a, **k):
        res = real(*a, **k)
        calls.append(1)
        return dataclasses.replace(res, seconds=599.0)                                              # DUOI tran moi fit (600): chi nhanh tran horizon bi vuot
    monkeypatch.setattr(pl, "fit_predict", slow_last)
    real_reused = pl.Budget.record_reused

    def reused_with_cost(self, label, seconds):                                                     # moi don vi tai dung ton them 5 s: 113 x 5 = 565 s (< 600) -> chi fit cuoi lam vuot
        self.cumulative_fit_seconds += 5.0
        return real_reused(self, label, seconds)
    monkeypatch.setattr(pl.Budget, "record_reused", reused_with_cost)
    cfg = run_h1["s"]["cfg"]
    assert float(cfg["budget"]["soft_cap_seconds_per_horizon"]) == 600.0 and float(cfg["budget"]["soft_cap_seconds_per_fit"]) == 600.0
    rep = _go(run_h1, d)
    assert len(calls) == 1 and rep["status"] == "INCOMPLETE" and rep["error"]["type"] == "BudgetExceeded" and "sau fit" in rep["error"]["message"] and "tran mem" in rep["error"]["message"]
    assert not (d / "EVAL_LOCK.json").exists() and not (d / "h1_evaluation_validation.parquet").exists()     # chua khoa/chua cham => khong mo test
    with pytest.raises(DLFailed, match="semantic_status"):
        artifact.verify_complete(d, horizon=1)


@pytest.mark.parametrize("where,patch_target", [("sau reload-parity", "verify_reload_parity"), ("sau cham validation", "evaluate_validation")])
def test_C2_time_spent_in_reload_or_metrics_counts_against_horizon_cap(run_h1, tmp_path, monkeypatch, where, patch_target):
    d = _validation_state(run_h1, tmp_path)
    for n in ("EVAL_LOCK.json", "h1_evaluation_validation.parquet"):
        (d / n).unlink()
    clock = FakeClock()
    real = getattr(pl, patch_target)

    def slow(*a, **k):
        out = real(*a, **k)
        clock.now += 1000.0                                                                        # reload / metrics ton 1000 s (> tran 600 s)
        return out
    monkeypatch.setattr(pl, patch_target, slow)
    rep = _go(run_h1, d, clock=clock)
    assert rep["status"] == "INCOMPLETE" and where in rep["error"]["message"]
    assert not (d / "EVAL_LOCK.json").exists() and not (d / "TEST_EXPOSURE.json").exists()          # truoc khi khoa/mo test


def test_C2_over_cap_after_test_scored_is_incomplete_then_resume_finalizes_without_raw_reads(run_h1, tmp_path, monkeypatch):
    d = _validation_state(run_h1, tmp_path)
    clock = FakeClock()
    real = pl.score_test_stage

    def slow(*a, **k):
        out = real(*a, **k)
        clock.now += 1000.0                                                                        # tran bi vuot SAU khi test da cham + commit
        return out
    monkeypatch.setattr(pl, "score_test_stage", slow)
    rep = _go(run_h1, d, clock=clock)
    assert rep["status"] == "INCOMPLETE" and "sau test" in rep["error"]["message"]
    events = json.loads((d / "TEST_EXPOSURE.json").read_text(encoding="utf-8"))["events"]
    assert [e["event"] for e in events] == ["test_read_started", "test_scored"]                     # da commit ben vung truoc khi biet vuot tran
    monkeypatch.undo()
    boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("khong duoc doc lai raw test / fit khi hoan tat tu artifact"))
    monkeypatch.setattr(reader, "read_test_anchor_features", boom)
    monkeypatch.setattr(reader, "read_test_targets", boom)
    monkeypatch.setattr(pl, "fit_predict", boom)
    done = _go(run_h1, d)
    assert done["status"] == "complete" and done["test"] == run_h1["report"]["test"] and done["budget"]["fits_run"] == 0
    assert [e["event"] for e in json.loads((d / "TEST_EXPOSURE.json").read_text(encoding="utf-8"))["events"]] == ["test_read_started", "test_scored"]
    _semantic(run_h1, d)


# ------------------------------------------------------------------ C3: reload bang nhau TUYET DOI
def test_C3_reload_requires_exact_equality_one_ulp_fails_and_no_tolerance_key(run_h1, tmp_path):
    hd = prepare_horizon(run_h1["s"]["cfg"], 1, run_h1["s"]["datasets_root"])
    d = _copy(run_h1, tmp_path)
    rep = run_h1["report"]
    models = pl.refit_models(hd, run_h1["s"]["cfg"], artifact.UnitStore(d), CPU, pl.Budget(600, 600), rep["code_sha256"], rep["env_fingerprint"], rep["cv"]["chosen"])
    par = pl.verify_reload_parity(hd, run_h1["s"]["cfg"], d, models, CPU)
    assert all(v["bit_equal"] is True and v["max_abs_diff"] == 0.0 and v["max_rel_diff"] == 0.0 for m in par.values() for v in m.values())
    name = next(iter(models))
    seed = next(iter(models[name]["prices"]))
    models[name]["prices"][seed] = np.nextafter(models[name]["prices"][seed], np.inf)               # lech 1 ULP o moi phan tu: 1e-5 cu se cho qua; nay phai FAIL
    with pytest.raises(DLFailed, match="khong bang nhau tuyet doi"):
        pl.verify_reload_parity(hd, run_h1["s"]["cfg"], d, models, CPU)
    assert "reload_parity_rtol" not in run_h1["s"]["cfg"]["runtime"]


# ------------------------------------------------------------------ C4: strata dang ky
def test_C4_registered_strata_exact_stable_changed_extreme_on_m10_fixture():
    cur = np.array([100.0, 100.0, 100.0, 100.0])
    y = np.array([100.0, 101.0, 103.0, 300.0])
    hotels = np.array(["a", "a", "b", "b"])
    modes = np.array(["history_enriched"] * 4)
    s = metrics.summary_metrics(cur.copy(), y, cur, hotels, modes)["registered_strata"]
    assert {k: v["n"] for k, v in s.items()} == {"exact_unchanged": 1, "stable": 2, "changed": 2, "extreme": 1}
    assert s["exact_unchanged"]["mae_vnd"] == 0.0 and s["stable"]["mae_vnd"] == pytest.approx(0.5) and s["changed"]["mae_vnd"] == pytest.approx(101.5) and s["extreme"]["mae_vnd"] == 200.0
    assert s["stable"]["mae_persistence"] == pytest.approx(0.5) and s["changed"]["lift"] == pytest.approx(0.0) and s["exact_unchanged"]["lift"] is None      # persistence MAE 0 => khong chia 0
    old = metrics.summary_metrics(cur.copy(), y, cur, hotels, modes)["strata"]
    assert set(old) >= {"ordinary", "changed_nonspike", "extreme", "exact_unchanged"} and old["changed_nonspike"]["n"] == 1             # chan doan cu giu lai, KHONG thay nhom dang ky
    empty = metrics.summary_metrics(cur.copy(), cur.copy(), cur, hotels, modes)["registered_strata"]
    assert empty["changed"]["n"] == 0 and empty["changed"]["mae_vnd"] is None and empty["changed"]["lift"] is None and empty["extreme"]["lift"] is None


def test_C4_report_blocks_carry_registered_strata_and_partition_counts(run_h1):
    for block in (run_h1["report"]["validation"], run_h1["report"]["test"]):
        for base in ("persistence", "hgb_pure", "hgb_routed"):
            rs = block["baselines"][base]["registered_strata"]
            assert set(rs) == {"exact_unchanged", "stable", "changed", "extreme"} and rs["stable"]["n"] + rs["changed"]["n"] == block["n_primary"] and rs["exact_unchanged"]["n"] <= rs["stable"]["n"]
        for m in block["models"].values():
            assert set(m["ensemble"]["registered_strata"]) == {"exact_unchanged", "stable", "changed", "extreme"}


# ------------------------------------------------------------------ C5: commit test ben vung + fault injection
class Crash(KeyboardInterrupt):
    """Mo phong chet tien trinh giua cac moc commit."""


def _golden(run):
    return run["report"]["test"]


@pytest.mark.parametrize("point", ["_commit_table", "_commit_block", "_commit_receipt", "_commit_exposure"])
def test_C5_crash_before_test_scored_rescoring_gives_identical_result(run_h1, tmp_path, monkeypatch, point):
    d = _validation_state(run_h1, tmp_path)
    real = getattr(pl, point)

    def die(*a, **k):
        raise Crash(point)
    monkeypatch.setattr(pl, point, die)
    with pytest.raises(Crash):
        _go(run_h1, d)
    events = [e["event"] for e in json.loads((d / "TEST_EXPOSURE.json").read_text(encoding="utf-8"))["events"]]
    assert events == ["test_read_started"]                                                         # chua test_scored => chay lai duoc
    monkeypatch.undo()
    rep = _go(run_h1, d)
    assert rep["status"] == "complete" and rep["test"] == _golden(run_h1)
    events = [e["event"] for e in json.loads((d / "TEST_EXPOSURE.json").read_text(encoding="utf-8"))["events"]]
    assert events == ["test_read_started", "test_read_started", "test_scored"]
    _semantic(run_h1, d)
    paths = pl.test_artifact_paths(d, 1)
    for k in ("table", "block", "receipt"):
        assert sha256_file(paths[k]) == sha256_file(pl.test_artifact_paths(run_h1["dir"], 1)[k])    # artifact giong het ban chay mot lan


@pytest.mark.parametrize("point", ["after_scored_before_report", "after_report_before_complete"])
def test_C5_crash_after_test_scored_finalizes_from_artifacts_with_zero_raw_reads_and_zero_fits(run_h1, tmp_path, monkeypatch, point):
    d = _validation_state(run_h1, tmp_path)
    if point == "after_scored_before_report":
        real_claim = pl.add_test_claim

        def die(*a, **k):
            raise Crash(point)
        monkeypatch.setattr(pl, "add_test_claim", die)
    else:
        real_wc = runner.write_complete

        def die_wc(run_dir, files, *, extra):
            if extra.get("semantic_status") == "complete":
                raise Crash(point)
            return real_wc(run_dir, files, extra=extra)
        monkeypatch.setattr(runner, "write_complete", die_wc)
    with pytest.raises(Crash):
        _go(run_h1, d)
    assert [e["event"] for e in json.loads((d / "TEST_EXPOSURE.json").read_text(encoding="utf-8"))["events"]] == ["test_read_started", "test_scored"]
    lock_sha = sha256_file(d / "EVAL_LOCK.json")
    monkeypatch.undo()
    boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("khong duoc doc lai raw test / fit"))
    monkeypatch.setattr(reader, "read_test_anchor_features", boom)
    monkeypatch.setattr(reader, "read_test_targets", boom)
    monkeypatch.setattr(pl, "fit_predict", boom)
    rep = _go(run_h1, d)
    assert rep["status"] == "complete" and rep["test"] == _golden(run_h1) and rep["budget"]["fits_run"] == 0
    assert sha256_file(d / "EVAL_LOCK.json") == lock_sha
    assert [e["event"] for e in json.loads((d / "TEST_EXPOSURE.json").read_text(encoding="utf-8"))["events"]] == ["test_read_started", "test_scored"]      # khong cham lan hai
    _semantic(run_h1, d)


@pytest.mark.parametrize("damage", ["table_bytes", "block_bytes", "receipt_deleted", "receipt_lock", "table_deleted", "receipt_models"])
def test_C5_committed_artifacts_missing_or_wrong_make_run_incomplete_never_rescore_or_touch_lock(run_h1, tmp_path, monkeypatch, damage):
    d = _validation_state(run_h1, tmp_path)
    monkeypatch.setattr(pl, "add_test_claim", lambda *a, **k: (_ for _ in ()).throw(Crash("x")))
    with pytest.raises(Crash):
        _go(run_h1, d)
    monkeypatch.undo()
    paths = pl.test_artifact_paths(d, 1)
    if damage == "table_bytes":
        paths["table"].write_bytes(paths["table"].read_bytes() + b"x")
    elif damage == "block_bytes":
        paths["block"].write_bytes(paths["block"].read_bytes() + b" ")
    elif damage == "receipt_deleted":
        paths["receipt"].unlink()
    elif damage == "table_deleted":
        paths["table"].unlink()
    else:
        rc = json.loads(paths["receipt"].read_text(encoding="utf-8"))
        if damage == "receipt_lock":
            rc["lock_sha256"] = "0" * 64
        else:
            rc["models"] = rc["models"][:-1]
        paths["receipt"].write_text(json.dumps(rc), encoding="utf-8")
    lock_sha, expo = sha256_file(d / "EVAL_LOCK.json"), sha256_file(d / "TEST_EXPOSURE.json")
    boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("khong duoc cham lai"))
    monkeypatch.setattr(reader, "read_test_anchor_features", boom)
    monkeypatch.setattr(reader, "read_test_targets", boom)
    rep = _go(run_h1, d)
    assert rep["status"] == "INCOMPLETE" and rep["error"]["type"] == "CommittedTestInvalid" and "khong cham lai" in rep["error"]["message"]
    assert sha256_file(d / "EVAL_LOCK.json") == lock_sha and sha256_file(d / "TEST_EXPOSURE.json") == expo                  # lock/exposure khong bi sua
    with pytest.raises(DLFailed, match="semantic_status"):
        artifact.verify_complete(d, horizon=1)


def test_C5_test_anchor_counts_checked_against_pin_before_labels_are_read(run_h1, tmp_path, monkeypatch):
    s = run_h1["s"]
    hd = prepare_horizon(s["cfg"], 1, s["datasets_root"])
    d = _validation_state(run_h1, tmp_path)
    cfg = json.loads(json.dumps(s["cfg"]))                                                          # cung config_sha256 (chuoi) nhung PIN expected_rows bi lech trong bo nho
    cfg["horizons"]["1"]["expected_rows"]["test_usable"] += 1
    calls = []
    real = reader.read_test_targets
    monkeypatch.setattr(reader, "read_test_targets", lambda *a, **k: calls.append(1) or real(*a, **k))
    with pytest.raises(DLInvalid, match="khong khop PIN"):
        pl.score_test_stage(hd, cfg, d, s["datasets_root"], s["snapshot_dir"], run_h1["report"]["validation"], run_h1["report"]["cv"]["chosen"], CPU)
    assert calls == []                                                                              # nhan test CHUA bi doc
    assert [e["event"] for e in json.loads((d / "TEST_EXPOSURE.json").read_text(encoding="utf-8"))["events"]] == ["test_read_started"]


def test_C5_analysis_uses_pin_for_n_anchors_not_report_copy(run_h1):
    from dl_training import analysis
    res = analysis.analyze_horizon(run_h1["dir"], 1)
    exp = run_h1["s"]["cfg"]["horizons"]["1"]["expected_rows"]
    assert res["reconciled"] is True and res["test"]["n_anchors"] == exp["test_usable"] and res["complete"]["verified_level"] == "semantic"
