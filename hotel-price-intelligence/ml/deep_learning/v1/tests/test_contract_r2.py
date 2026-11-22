"""GPT 08 (R1-R6): phan vi du + oracle cho cache semantic/identity/stage, artifact tai kiem duoc, tinh lai phan tich, diagnostics, padding NaN/inf.

Moi test chay tren run tong hop (fixture phien `run_h1`/`run_h3`, chi DOC/SAO CHEP) hoac tren don vi sao chep; khong du lieu that, khong GPU.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import torch

import synth
from dl_training import analysis, artifact, baseline as bl, claims, codeid, features, metrics, models as M, pipeline as pl, runner, trainer as T
from dl_training.artifact import PREPROCESS_FILE, PRED_FILE, UNIT_FILE, WEIGHTS_FILE, UnitStore, verify_complete, write_complete
from dl_training.common import DLFailed, DLInvalid, atomic_write_json, sha256_file, sha256_json
from dl_training.config import effective_hash, load_config
from dl_training.data import prepare_horizon
from dl_training.ids import ids_ordered_sha256

CPU = torch.device("cpu")


# ------------------------------------------------------------------ tien ich
def _files(d: Path) -> dict[str, str]:
    return {str(p.relative_to(d)).replace("\\", "/"): sha256_file(p) for p in sorted(d.rglob("*")) if p.is_file()}


def _resign(unit_dir: Path, body: dict) -> None:
    for name in list(body["files"]):
        p = unit_dir / name
        if p.is_file():
            body["files"][name] = sha256_file(p)
    (unit_dir / UNIT_FILE).write_text(json.dumps(body), encoding="utf-8")


def _unit_copy(run, tmp_path, label="mlp_l2"):
    h = run["report"]["horizon"]
    seed = run["s"]["cfg"]["seeds"][0]
    src = run["dir"] / "units" / f"h{h}" / label / "full" / f"seed{seed}"
    dst_root = tmp_path / "store"
    dst = dst_root / "units" / f"h{h}" / label / "full" / f"seed{seed}"
    shutil.copytree(src, dst)
    body = json.loads((dst / UNIT_FILE).read_text(encoding="utf-8"))
    return UnitStore(dst_root), dst, body, (h, label, "full", seed)


# ------------------------------------------------------------------ R1: COMPLETE phan vi du + schema
def test_R1_verify_complete_rejects_empty_files_and_missing_or_bad_semantic(tmp_path):
    f = tmp_path / "x.txt"
    f.write_text("a", encoding="utf-8")
    c = tmp_path / "COMPLETE"
    c.write_text(json.dumps({"status": "complete", "files": {}}), encoding="utf-8")              # phan vi du 1: khong co tep nao, khong semantic
    with pytest.raises(DLInvalid, match="files rong"):
        verify_complete(tmp_path)
    c.write_text(json.dumps({"status": "complete", "files": {"x.txt": sha256_file(f)}, "extra": {}}), encoding="utf-8")
    with pytest.raises(DLInvalid, match="semantic_status"):
        verify_complete(tmp_path)
    c.write_text(json.dumps({"status": "complete", "files": {"x.txt": sha256_file(f)}}), encoding="utf-8")
    with pytest.raises(DLInvalid, match="semantic_status"):
        verify_complete(tmp_path)
    c.write_text(json.dumps({"status": "complete", "files": {"x.txt": sha256_file(f)}, "extra": {"semantic_status": "TECH_FAIL"}}), encoding="utf-8")
    with pytest.raises(DLFailed, match="semantic_status"):
        verify_complete(tmp_path)
    for bad in ("../x.txt", "/abs/x.txt", "C:/x.txt", "a\\b.txt", ""):
        c.write_text(json.dumps({"status": "complete", "files": {bad: "0" * 64}, "extra": {"semantic_status": "complete", "stage": "all_complete", "identity": {"horizon": 1}}}), encoding="utf-8")
        with pytest.raises(DLInvalid, match="khong an toan|ra ngoai"):
            verify_complete(tmp_path)
    with pytest.raises(DLInvalid):
        write_complete(tmp_path, [], extra={"semantic_status": "INCOMPLETE"})                     # khong ghi duoc COMPLETE rong
    with pytest.raises(DLInvalid):
        write_complete(tmp_path, [f], extra={})                                                   # khong ghi duoc khi thieu semantic_status


def test_R1_complete_requires_artifacts_stage_and_identity_match(run_h1, tmp_path):
    d = tmp_path / "copy"
    shutil.copytree(run_h1["dir"], d)
    body = json.loads((d / "COMPLETE").read_text(encoding="utf-8"))
    ident = body["extra"]["identity"]
    verify_complete(d, expected_identity=ident, required_stage="all_complete", horizon=1)
    for key, bad in (("config_sha256", "0" * 64), ("code_sha256", "0" * 64), ("env_fingerprint", "0" * 64), ("samples_sha256", "0" * 64), ("baseline_fingerprint", {"x": 1}),
                     ("horizon", 3), ("protocol_sha256", "0" * 64)):
        with pytest.raises(DLInvalid, match=key):
            verify_complete(d, expected_identity={**ident, key: bad}, horizon=1)
    for name in ("vocab.json", "h1_evaluation_validation.parquet", "EVAL_LOCK.json", "h1_evaluation_test.parquet", "TEST_EXPOSURE.json"):
        broken = json.loads(json.dumps(body))
        del broken["files"][name]
        (d / "COMPLETE").write_text(json.dumps(broken), encoding="utf-8")
        with pytest.raises(DLInvalid, match="thieu artifact bat buoc"):
            verify_complete(d, horizon=1)
    # validation-only khong du cho 'all'
    low = json.loads(json.dumps(body))
    low["extra"]["stage"] = "validation_complete"
    (d / "COMPLETE").write_text(json.dumps(low), encoding="utf-8")
    verify_complete(d, required_stage="validation_complete", horizon=1)
    with pytest.raises(DLFailed, match="stage"):
        verify_complete(d, required_stage="all_complete", horizon=1)
    with pytest.raises(DLInvalid, match="stage yeu cau"):
        verify_complete(d, required_stage="nonsense", horizon=1)


# ------------------------------------------------------------------ R1: don vi fit phan vi du
def _expect_none(store, key, identity, fragment):
    h, label, fold, seed = key
    assert store.read_valid(h, label, fold, seed, identity) is None
    assert fragment in store.last_reason, store.last_reason


def test_R1_unit_oracles_missing_extra_short_nan_negative_dtype_weights_preprocess(run_h1, tmp_path):
    store, d, body, key = _unit_copy(run_h1, tmp_path / "base")
    ident = body["identity"]
    assert store.read_valid(*key, ident) is not None
    n = ident["n_score"]

    def fresh(name):
        s, dd, b, k = _unit_copy(run_h1, tmp_path / name)
        return s, dd, b, k

    s, dd, b, k = fresh("missing")                                                                # thieu 1 tep
    (dd / WEIGHTS_FILE).unlink()
    _expect_none(s, k, ident, "thieu/sai bam")
    s, dd, b, k = fresh("extra")                                                                  # tap tep thua
    b["files"]["extra.bin"] = "0" * 64
    (dd / UNIT_FILE).write_text(json.dumps(b), encoding="utf-8")
    _expect_none(s, k, ident, "tap tep sai/thieu")
    s, dd, b, k = fresh("empty")                                                                  # phan vi du 2: files rong
    b["files"] = {}
    (dd / UNIT_FILE).write_text(json.dumps(b), encoding="utf-8")
    _expect_none(s, k, ident, "tap tep sai/thieu")
    for name, vec, fragment in (("short", np.array([-99.0]), "dtype/hinh dang/do dai"), ("nan", np.full(n, np.nan), "khong huu han"), ("neg", np.full(n, -5.0), "khong duong"),
                                ("zero", np.zeros(n), "khong duong"), ("f32", np.full(n, 5.0, dtype=np.float32), "dtype"), ("inf", np.full(n, np.inf), "khong huu han"),
                                ("2d", np.full((n, 1), 5.0), "hinh dang")):
        s, dd, b, k = fresh(name)
        np.save(dd / PRED_FILE, vec, allow_pickle=False)
        _resign(dd, b)                                                                            # ky lai bam: chi kiem semantic vector (khong chi bam)
        _expect_none(s, k, ident, fragment)
    s, dd, b, k = fresh("params")                                                                 # n_params sai so voi checkpoint
    b["metrics"]["n_params"] += 1
    (dd / UNIT_FILE).write_text(json.dumps(b), encoding="utf-8")
    _expect_none(s, k, ident, "tong tham so")
    s, dd, b, k = fresh("pre_key")                                                                # preprocess thieu khoa
    pre = json.loads((dd / PREPROCESS_FILE).read_text(encoding="utf-8"))
    del pre["scaler"]
    (dd / PREPROCESS_FILE).write_text(json.dumps(pre), encoding="utf-8")
    _resign(dd, b)
    _expect_none(s, k, ident, "thieu khoa")
    s, dd, b, k = fresh("pre_dim")
    pre = json.loads((dd / PREPROCESS_FILE).read_text(encoding="utf-8"))
    pre["static_dim"] += 1
    (dd / PREPROCESS_FILE).write_text(json.dumps(pre), encoding="utf-8")
    _resign(dd, b)
    _expect_none(s, k, ident, "static_dim")
    s, dd, b, k = fresh("pre_std")
    pre = json.loads((dd / PREPROCESS_FILE).read_text(encoding="utf-8"))
    pre["scaler"]["std"][0] = 0.0
    (dd / PREPROCESS_FILE).write_text(json.dumps(pre), encoding="utf-8")
    _resign(dd, b)
    _expect_none(s, k, ident, "std")
    s, dd, b, k = fresh("pre_fit_ids")                                                            # preprocess cua tap fit khac
    pre = json.loads((dd / PREPROCESS_FILE).read_text(encoding="utf-8"))
    pre["fit_ids_ordered_sha256"] = "0" * 64
    (dd / PREPROCESS_FILE).write_text(json.dumps(pre), encoding="utf-8")
    _resign(dd, b)
    _expect_none(s, k, ident, "preprocess khong khop")
    s, dd, b, k = fresh("sym")                                                                    # ten tep trong ban ghi khong duoc chua duong dan
    with pytest.raises(DLInvalid):
        artifact._safe_member(dd, "../weights.pt")
    with pytest.raises(DLInvalid):
        artifact._safe_member(dd, "sub/weights.pt")


def test_R1_unit_identity_binds_env_code_config_and_id_order(run_h1, tmp_path):
    store, d, body, key = _unit_copy(run_h1, tmp_path)
    ident = body["identity"]
    for k, bad in (("env_fingerprint", "0" * 64), ("code_sha256", "0" * 64), ("config_sha256", "0" * 64), ("score_ids_ordered_sha256", "0" * 64), ("fit_ids_ordered_sha256", "0" * 64),
                   ("seed", 1), ("loss", "l1_z" if ident["loss"] != "l1_z" else "mse_z"), ("drop_history_derived", not ident["drop_history_derived"]), ("n_score", ident["n_score"] + 1)):
        assert store.read_valid(*key, {**ident, k: bad}) is None and store.last_reason == "identity khong khop", k
    perm = ids_ordered_sha256(list(reversed([str(i) for i in range(10)])))
    assert perm != ids_ordered_sha256([str(i) for i in range(10)])                                # thu tu ID co nghia (khong chi tap sap xep)
    assert pl.Budget(10, 5).cumulative_fit_seconds == 0.0


def test_R1_budget_counts_reused_seconds_and_cap_applies_to_cached_units():
    b = pl.Budget(horizon_seconds=10.0, fit_seconds=5.0)
    b.record_reused("u1", 6.0)
    assert b.over_fit == [{"unit": "u1", "seconds": 6.0, "reused": True}] and b.fits_reused == 1 and b.fits_run == 0
    b.check()
    b.record_reused("u2", 5.0)
    assert b.cumulative_fit_seconds == 11.0
    with pytest.raises(pl.BudgetExceeded):
        b.check()


# ------------------------------------------------------------------ R1: run_dir identity / stage / resume
def test_R1_run_dir_identity_mismatch_refused_before_any_write(run_h1, synth_h1, tmp_path, monkeypatch):
    d = tmp_path / "h1"
    shutil.copytree(run_h1["dir"], d)
    before = _files(d)
    args = (1, synth_h1["datasets_root"], synth_h1["snapshot_dir"], d, CPU)
    cfg = synth_h1["cfg"]
    cfg2 = {**cfg, "evaluation": {**cfg["evaluation"], "bootstrap": {**cfg["evaluation"]["bootstrap"], "draws": 123}}}
    cfg2["config_sha256"] = effective_hash(cfg2)
    with pytest.raises(DLInvalid, match="config_sha256"):
        runner.run_horizon(cfg2, *args)
    monkeypatch.setattr(codeid, "runtime_code_sha256", lambda: "0" * 64)
    with pytest.raises(DLInvalid, match="code_sha256"):
        runner.run_horizon(cfg, *args)
    monkeypatch.undo()
    monkeypatch.setattr(runner, "env_fingerprint", lambda env, device: "0" * 64)
    with pytest.raises(DLInvalid, match="env_fingerprint"):
        runner.run_horizon(cfg, *args)
    monkeypatch.undo()
    synth.poison_snapshot(synth_h1["snapshot_dir"], tmp_path / "snap2", source_sha=None)
    with pytest.raises(DLInvalid, match="baseline_fingerprint"):
        runner.run_horizon(cfg, 1, synth_h1["datasets_root"], tmp_path / "snap2", d, CPU)
    with pytest.raises(DLInvalid, match="resume=False"):
        runner.run_horizon(cfg, *args, resume=False)
    assert _files(d) == before                                                                    # khong tep nao bi ghi de / them (config/environment/status/COMPLETE nguyen ven)
    # run dir DANG DO (khong co COMPLETE: crash/INCOMPLETE): RUN_IDENTITY la rao chan DUY NHAT - khong duoc tai dung don vi cua config khac
    d2 = tmp_path / "h1_midrun"
    shutil.copytree(run_h1["dir"], d2)
    (d2 / "COMPLETE").unlink()
    before2 = _files(d2)
    with pytest.raises(DLInvalid, match="config_sha256"):
        runner.run_horizon(cfg2, 1, synth_h1["datasets_root"], synth_h1["snapshot_dir"], d2, CPU)
    monkeypatch.setattr(codeid, "runtime_code_sha256", lambda: "0" * 64)
    with pytest.raises(DLInvalid, match="code_sha256"):
        runner.run_horizon(cfg, 1, synth_h1["datasets_root"], synth_h1["snapshot_dir"], d2, CPU)
    assert _files(d2) == before2


def test_R1_unknown_or_tampered_run_dir_refused(synth_h1, run_h1, tmp_path):
    stray = tmp_path / "stray"
    stray.mkdir()
    (stray / "x.txt").write_text("hi", encoding="utf-8")
    with pytest.raises(DLInvalid, match="RUN_IDENTITY"):
        runner.run_horizon(synth_h1["cfg"], 1, synth_h1["datasets_root"], synth_h1["snapshot_dir"], stray, CPU)
    assert [p.name for p in stray.iterdir()] == ["x.txt"]
    d = tmp_path / "h1"
    shutil.copytree(run_h1["dir"], d)
    body = json.loads((d / "RUN_IDENTITY.json").read_text(encoding="utf-8"))
    body["identity"]["horizon"] = 3
    (d / "RUN_IDENTITY.json").write_text(json.dumps(body), encoding="utf-8")
    with pytest.raises(DLInvalid, match="bam khong khop"):
        runner.run_horizon(synth_h1["cfg"], 1, synth_h1["datasets_root"], synth_h1["snapshot_dir"], d, CPU)
    d2 = tmp_path / "h1b"
    shutil.copytree(run_h1["dir"], d2)
    (d2 / "feature_lineage.json").write_text("{}", encoding="utf-8")                              # tep doi SAU COMPLETE: cache khong duoc tin, KHONG chay lai im lang
    with pytest.raises(DLFailed):
        runner.run_horizon(synth_h1["cfg"], 1, synth_h1["datasets_root"], synth_h1["snapshot_dir"], d2, CPU)


def test_R1_stage_validation_then_all_continues_same_models_and_scores_test_once(run_h1, synth_h1, tmp_path):
    d = tmp_path / "h1"
    shutil.copytree(run_h1["dir"], d)
    for name in ("COMPLETE", "TEST_EXPOSURE.json", "h1_evaluation_test.parquet"):
        (d / name).unlink()                                                                       # tra ve trang thai ngay sau stage validation
    args = (1, synth_h1["datasets_root"], synth_h1["snapshot_dir"], d, CPU)
    lock_sha = sha256_file(d / "EVAL_LOCK.json")
    rep_v = runner.run_horizon(synth_h1["cfg"], *args, stage="validation")
    body = verify_complete(d, horizon=1)
    assert body["extra"]["stage"] == "validation_complete" and rep_v["status"] == "complete" and "test" not in rep_v
    assert not (d / "TEST_EXPOSURE.json").exists() and not (d / "h1_evaluation_test.parquet").exists() and sha256_file(d / "EVAL_LOCK.json") == lock_sha
    with pytest.raises(DLFailed, match="stage"):
        verify_complete(d, required_stage="all_complete", horizon=1)                              # phan vi du 3: validation-only khong duoc tinh la xong 'all'
    rep_a = runner.run_horizon(synth_h1["cfg"], *args, stage="all")
    assert rep_a["status"] == "complete" and rep_a["budget"]["fits_run"] == 0 and rep_a["budget"]["fits_reused"] == 114
    body = verify_complete(d, required_stage="all_complete", expected_identity=run_h1["report"]["identity"], horizon=1)
    assert body["extra"]["stage"] == "all_complete" and sha256_file(d / "EVAL_LOCK.json") == lock_sha and list(d.glob("COMPLETE.prev.*"))
    events = json.loads((d / "TEST_EXPOSURE.json").read_text(encoding="utf-8"))["events"]
    assert [e["event"] for e in events] == ["test_read_started", "test_scored"]
    assert rep_a["test"] == run_h1["report"]["test"]                                              # cung mo hinh/preprocess da luu => ket qua test trung khop run day du
    attempts = (d / "attempts.jsonl").read_text(encoding="utf-8")
    assert attempts == (run_h1["dir"] / "attempts.jsonl").read_text(encoding="utf-8")             # khong co lan fit moi nao (ledger giu nguyen)
    # da all_complete: goi lai (ca 'validation' lan 'all') chi xac minh + tra cache
    sha_c = sha256_file(d / "COMPLETE")
    assert runner.run_horizon(synth_h1["cfg"], *args, stage="all")["claim_final"] == rep_a["claim_final"] and sha256_file(d / "COMPLETE") == sha_c


def test_R1_overcap_unit_stays_incomplete_on_resume_and_no_refit(synth_h1, tmp_path):
    cfg = load_config(overrides={"test_mode": True, "horizons": {"1": synth_h1["pin"]}, "candidates": {"epochs": [1]}, "evaluation": {"bootstrap": {"draws": 50}},
                                 "budget": {"soft_cap_seconds_per_fit": 0.0, "soft_cap_seconds_per_horizon": 600}})
    d = tmp_path / "h1"
    args = (1, synth_h1["datasets_root"], synth_h1["snapshot_dir"], d, CPU)
    r1 = runner.run_horizon(cfg, *args)
    assert r1["status"] == "INCOMPLETE" and r1["error"]["type"] == "BudgetExceeded" and not (d / "EVAL_LOCK.json").exists() and not (d / "TEST_EXPOSURE.json").exists()
    with pytest.raises(DLFailed, match="semantic_status"):
        verify_complete(d, horizon=1)
    started1 = (d / "attempts.jsonl").read_text(encoding="utf-8").count('"started"')
    r2 = runner.run_horizon(cfg, *args)                                                            # resume: don vi tai dung vuot tran van INCOMPLETE (cache khong 'khoi' no)
    assert r2["status"] == "INCOMPLETE" and "(tai dung)" in r2["error"]["message"] and not (d / "EVAL_LOCK.json").exists()
    assert (d / "attempts.jsonl").read_text(encoding="utf-8").count('"started"') == started1       # khong fit lai
    assert list(d.glob("COMPLETE.prev.*"))


# ------------------------------------------------------------------ R3: artifact tai kiem duoc
def _rebuild(run, tmp_path=None):
    d = run["dir"]
    if tmp_path is not None:
        d = tmp_path / "copy"
        shutil.copytree(run["dir"], d)
    s, rep = run["s"], run["report"]
    h = rep["horizon"]
    hd = prepare_horizon(s["cfg"], h, s["datasets_root"])
    budget = pl.Budget(600, 600)
    models = pl.refit_models(hd, s["cfg"], UnitStore(d), CPU, budget, rep["code_sha256"], rep["env_fingerprint"], rep["cv"]["chosen"])
    assert budget.fits_run == 0 and budget.fits_reused == 18
    return hd, models, d


def test_R3_artifacts_store_preprocess_vocab_tables_and_all_seeds(run_h1):
    rep, d = run_h1["report"], run_h1["dir"]
    hd = prepare_horizon(run_h1["s"]["cfg"], 1, run_h1["s"]["datasets_root"])
    assert json.loads((d / "vocab.json").read_text(encoding="utf-8")) == features.vocab(False)
    scaler = features.fit_scaler(hd.parts, hd.train_idx)
    for label in ("mlp_l2", "a1_drop_history_derived"):
        for seed in run_h1["s"]["cfg"]["seeds"]:
            pre = json.loads((d / "units" / "h1" / label / "full" / f"seed{seed}" / PREPROCESS_FILE).read_text(encoding="utf-8"))
            assert pre["scaler"] == scaler.to_json() and pre["names"] == hd.parts.names and pre["lineage_sha256"] == hd.lineage["sha256"] and pre["fit_ids_ordered_sha256"] == ids_ordered_sha256(list(hd.ids[hd.train_idx]))
            if label == "mlp_l2":
                assert pre["keep_mask"] is None and pre["static_dim"] == 80
            else:
                assert sum(pre["keep_mask"]) == pre["static_dim"] == 50 and len(pre["keep_mask"]) == 80
    for split, block in (("validation", rep["validation"]), ("test", rep["test"])):
        t = pd.read_parquet(d / f"h1_evaluation_{split}.parquet")
        base_cols = {"id", "date", "hotel_id", "mode", "current", "y", "pred_persistence", "pred_hgb_pure", "pred_hgb_routed"}
        assert base_cols <= set(t.columns) and ids_ordered_sha256(list(t["id"])) == block["ids_ordered_sha256"] and len(t) == block["n_primary"]
        for name in block["models"]:
            assert f"ens::{name}" in t.columns and all(f"seed{s}::{name}" in t.columns for s in run_h1["s"]["cfg"]["seeds"])


def test_R3_reload_parity_runs_from_stored_weights_and_preprocess_without_refitting_scaler(run_h1, tmp_path, monkeypatch):
    hd, models, d = _rebuild(run_h1, tmp_path)
    assert len(run_h1["report"]["reload_parity"]) == 6 and all(len(v) == 3 for v in run_h1["report"]["reload_parity"].values())
    monkeypatch.setattr(pl, "fit_scaler", lambda *a, **k: (_ for _ in ()).throw(AssertionError("scaler khong duoc tinh lai luc suy luan")))
    monkeypatch.setattr(features, "fit_scaler", lambda *a, **k: (_ for _ in ()).throw(AssertionError("scaler khong duoc tinh lai luc suy luan")))
    par = pl.verify_reload_parity(hd, run_h1["s"]["cfg"], d, models, CPU)
    assert set(par) == set(models) and all(v["max_rel_diff"] <= 1e-5 for m in par.values() for v in m.values())
    name = next(iter(models))
    seed = next(iter(models[name]["prices"]))
    models[name]["prices"][seed] = models[name]["prices"][seed] * (1 + 1e-3)                      # du bao luc fit khac du bao tu artifact luu => that bai truoc lock
    with pytest.raises(DLFailed, match="reload-parity"):
        pl.verify_reload_parity(hd, run_h1["s"]["cfg"], d, models, CPU)


def test_R3_preprocess_is_hash_bound_and_actually_used_for_inference(run_h1, tmp_path):
    hd, models, d = _rebuild(run_h1, tmp_path)
    name = "mlp_l2"
    m = models[name]
    for seed in m["prices"]:
        key = f"units/h1/{name}/full/seed{seed}/{PREPROCESS_FILE}"
        p = d / key
        pre = json.loads(p.read_text(encoding="utf-8"))
        pre["scaler"]["mean"][0] += 5.0                                                            # van hop le ve schema
        p.write_text(json.dumps(pre), encoding="utf-8")
        with pytest.raises(DLInvalid, match="bam"):
            pl.verify_reload_parity(hd, run_h1["s"]["cfg"], d, {name: m}, CPU)                    # bam ghim trong registry (lock) khong khop
        m["checkpoints"][key] = sha256_file(p)                                                     # (gia lap ke tan cong cap nhat ca bam) ...
    with pytest.raises(DLFailed, match="reload-parity"):
        pl.verify_reload_parity(hd, run_h1["s"]["cfg"], d, {name: m}, CPU)                        # ... du bao van lech => phat hien: preprocess LUU la thu duoc DUNG


def test_R3_analysis_recomputes_reconciles_and_detects_tampered_tables(run_h1, run_h3, tmp_path):
    for run, h in ((run_h1, 1), (run_h3, 3)):
        res = analysis.analyze_horizon(run["dir"], h)
        assert res["reconciled"] is True and res["problems"] == [] and not any(res["mismatches"].values()) and "test" in res and "validation" in res
        assert res["validation"]["claim_validation"] == run["report"]["validation"]["claim_validation"] and res["test"]["claim_final"] == run["report"]["claim_final"]
    cfg = run_h1["s"]["cfg"]
    rep = run_h1["report"]
    t = pd.read_parquet(run_h1["dir"] / "h1_evaluation_validation.parquet")
    chosen = rep["cv"]["chosen"]
    seed = cfg["seeds"][0]
    nominee = chosen["nominee"]["candidate"]
    t2 = t.copy()
    t2[f"seed{seed}::{nominee}"] = t2[f"seed{seed}::{nominee}"] * 1.01                              # sua 1 seed: ens khong con bang trung binh + chi so lech
    block, problems = analysis.recompute_block(cfg, t2, rep["validation"], chosen)
    assert any("ens::" in p for p in problems) and analysis.deep_compare(analysis._jsonable(block), rep["validation"])
    t3 = t.copy()
    t3["y"] = t3["y"] * 1.0001
    block3, _ = analysis.recompute_block(cfg, t3, rep["validation"], chosen)
    assert analysis.deep_compare(analysis._jsonable(block3), rep["validation"])
    t4 = t.iloc[::-1].reset_index(drop=True)                                                       # sai thu tu hang => bam ID co thu tu khac
    _, problems4 = analysis.recompute_block(cfg, t4, rep["validation"], chosen)
    assert any("thu tu" in p for p in problems4)
    d = tmp_path / "copy"
    shutil.copytree(run_h1["dir"], d)
    (d / "h1_evaluation_validation.parquet").write_bytes((d / "h1_evaluation_validation.parquet").read_bytes() + b"x")
    with pytest.raises(DLFailed):
        analysis.analyze_horizon(d, 1)                                                              # bang doi sau COMPLETE => khong phan tich


# ------------------------------------------------------------------ R6: diagnostics va test cung schema
def test_R6_test_block_has_same_schema_and_diagnostics_as_validation(run_h1, run_h3):
    for run in (run_h1, run_h3):
        v, t = run["report"]["validation"], run["report"]["test"]
        assert set(v["models"]) == set(t["models"]) and set(v["baselines"]) == set(t["baselines"]) and set(v["diagnostics"]) == set(t["diagnostics"])
        for name in v["models"]:
            assert set(v["models"][name]) == set(t["models"][name])
            for key in ("per_day", "per_seed_mae", "per_seed_stats", "vs_hgb", "vs_persistence", "lift_ci", "fcr_delta_pp_vs_persistence", "fcr_delta_pp_vs_hgb_pure", "ensemble"):
                assert key in t["models"][name]
        assert "per_day" in t["baselines"]["hgb_pure"] and "claim_validation" in v and "claim_final" in t and "claim_validation" not in t
        st = next(iter(t["models"].values()))["per_seed_stats"]
        assert st["n_seeds"] == 3 and st["ddof"] == 1 and st["min"] <= st["mean"] <= st["max"] and st["range"] == pytest.approx(st["max"] - st["min"])
        assert all(d["n"] > 0 and {"mae_vnd", "mae_persistence", "lift"} <= set(d) for d in next(iter(v["models"].values()))["per_day"].values())


def test_R6_per_day_seed_stats_fcr_delta_and_nonfinite_rejection():
    dates = np.array(["2026-09-01", "2026-09-01", "2026-09-02"])
    y, pred, pers = np.array([100.0, 200.0, 300.0]), np.array([110.0, 190.0, 330.0]), np.array([100.0, 200.0, 300.0])
    pd_ = metrics.per_day_table(dates, pred, y, pers)
    assert pd_["2026-09-01"]["n"] == 2 and pd_["2026-09-01"]["mae_vnd"] == pytest.approx(10.0) and pd_["2026-09-01"]["mae_persistence"] == 0.0 and pd_["2026-09-01"]["lift"] is None
    assert pd_["2026-09-02"]["mae_vnd"] == pytest.approx(30.0)
    s = metrics.seed_stats({1: 10.0, 2: 12.0, 3: 14.0})
    assert s["mean"] == 12.0 and s["std"] == pytest.approx(2.0) and s["ddof"] == 1 and s["range"] == 4.0 and metrics.seed_stats({1: 5.0})["std"] is None
    assert metrics.fcr_delta_pp({"fraction": 0.05}, {"fraction": 0.01}) == pytest.approx(4.0) and metrics.fcr_delta_pp({"fraction": None}, {"fraction": 0.1}) is None
    for bad in (np.array([np.nan, 1.0, 1.0]), np.array([np.inf, 1.0, 1.0])):
        with pytest.raises(DLInvalid):
            metrics.mae(bad, y)
        with pytest.raises(DLInvalid):
            metrics.per_day_table(dates, bad, y, pers)
        with pytest.raises(DLInvalid):
            metrics.paired_delta_ci(bad, np.abs(y - pers), np.array(["a", "b", "c"]), draws=10, seed=1)
    with pytest.raises(DLInvalid):
        metrics.seed_stats({1: float("nan"), 2: 1.0})
    with pytest.raises(DLInvalid):
        metrics.paired_delta_ci(np.array([1.0, 2.0]), np.array([1.0]), np.array(["a", "b"]), draws=10, seed=1)


def test_R6_claims_reject_wrong_seed_count_reversed_or_infinite_ci_and_nonfinite():
    good = {"observed": 5.0, "ci_lower": 1.0, "ci_upper": 9.0, "undefined": False}
    base = dict(mae_nn=90.0, mae_hgb=100.0, mae_pers=120.0, delta_pers_ci=good, delta_hgb_ci=good, seed_maes=[90.0, 91.0, 92.0], run_ok=True)
    assert claims.validation_gate(**base, expected_n_seeds=3)["gates"]["G_seed"] is True
    for seeds in ([90.0, 91.0], [90.0] * 4, []):
        with pytest.raises(DLInvalid, match="so seed"):
            claims.validation_gate(**{**base, "seed_maes": seeds}, expected_n_seeds=3)
    for ci in ({**good, "ci_lower": 9.0, "ci_upper": 1.0}, {**good, "ci_upper": float("inf")}, {**good, "ci_lower": float("nan")}, {**good, "observed": float("nan")}):
        with pytest.raises(DLInvalid):
            claims.validation_gate(**{**base, "delta_hgb_ci": ci}, expected_n_seeds=3)
        with pytest.raises(DLInvalid):
            claims.validation_gate(**{**base, "delta_pers_ci": ci}, expected_n_seeds=3)
    with pytest.raises(DLInvalid):
        claims.validation_gate(**{**base, "mae_nn": float("nan")}, expected_n_seeds=3)
    with pytest.raises(DLInvalid):
        claims.validation_gate(**{**base, "seed_maes": [90.0, float("inf"), 92.0]}, expected_n_seeds=3)
    und = claims.validation_gate(**{**base, "delta_hgb_ci": {"observed": 5.0, "ci_lower": None, "ci_upper": None, "undefined": True}}, expected_n_seeds=3)
    assert "undefined_support" in und["hgb_reasons"] and und["gates"]["G_ci"] is False                # undefined support: ly do tuong minh, khong im lang


# ------------------------------------------------------------------ R6/padding: NaN/inf o vi tri dem khong ro ri
@pytest.mark.parametrize("family", ["mlp_flat", "lstm", "transformer"])
def test_R6_pad_positions_with_nan_inf_do_not_leak_forward_or_gradient(family):
    rng = np.random.default_rng(0)
    n = 24
    lengths = rng.integers(1, 15, n)
    mask = np.arange(14)[None, :] < lengths[:, None]
    seq = (rng.normal(size=(n, 14, 8)) * mask[:, :, None]).astype(np.float32)
    age = (rng.integers(0, 30, (n, 14)) * mask).astype(np.float32)
    static = rng.normal(size=(n, 80)).astype(np.float32)
    caps = {"mlp_flat": [64, 32], "lstm": {"hidden": 32}, "transformer": {"d_model": 32, "nhead": 2}}
    torch.manual_seed(3)
    m = M.build_model(family, caps[family], 80, dropout=0.0, proj=64, head_hidden=64).eval()
    seq_bad, age_bad = seq.copy(), age.copy()
    seq_bad[~mask] = np.nan
    seq_bad[(~mask)[:, :, None].repeat(8, axis=2) & (np.arange(8)[None, None, :] == 0)] = np.inf
    age_bad[~mask] = -np.inf

    def run(s, a):
        m.zero_grad()
        out = m(M.make_batch(static, s, mask, lengths.astype(np.int64), a, CPU))
        out.abs().sum().backward()
        return out.detach().clone(), [p.grad.clone() for p in m.parameters() if p.grad is not None]
    o1, g1 = run(seq, age)
    o2, g2 = run(seq_bad, age_bad)
    assert torch.isfinite(o2).all() and torch.equal(o1, o2)
    assert all(torch.isfinite(g).all() for g in g2) and all(torch.allclose(a, b, atol=1e-6) for a, b in zip(g1, g2))
    with pytest.raises(DLFailed):                                                                    # nhung gia tri khong huu han o buoc HOP LE van fail-closed (khong sanitize nham)
        T.validate_arrays(T.DataArrays(static, np.where(mask[:, :, None] & (np.arange(14)[None, :, None] == 0), np.nan, seq).astype(np.float32), mask, lengths.astype(np.int64), age, None), "x")


def test_R6_runtime_code_hash_and_registered_pins_present():
    assert len(codeid.runtime_code_sha256()) == 64 and "dl_training/analysis.py" in codeid.runtime_code_listing()
    cfg = load_config()
    assert "reload_parity_rtol" not in cfg["runtime"] and sha256_json(cfg["horizons"]["1"]["frozen"])           # GPT 10 C3: khong co dung sai reload (so sanh bang nhau tuyet doi)
