"""T11, T16, T17, T18, T19, T20, T29, T35, T40, T41 + pipeline end-to-end tren du lieu tong hop (h1 va h3), resume, ngan sach, khoa danh gia, rang buoc tai nguyen."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import torch

from dl_training import artifact, claims, codeid, evallock, pipeline as pl, reader, runner, runtime, selftest, trial, upstream_sync
from dl_training.artifact import UnitStore, verify_complete, write_complete
from dl_training.common import DLFailed, DLInvalid, atomic_write_json, sha256_file
from dl_training.config import LOCKED, candidate_table, effective_hash, load_config

CPU = torch.device("cpu")


# run_h1 / run_h3: fixture phien trong conftest (mot run day du cho moi horizon, dung chung, chi doc/sao chep)
def test_end_to_end_complete_both_horizons(run_h1, run_h3):
    for r, h in ((run_h1, 1), (run_h3, 3)):
        rep = r["report"]
        assert rep["status"] == "complete" and rep["contract_complete"] is True, rep.get("error", {}).get("message")
        body = verify_complete(r["dir"], horizon=h)
        assert body["extra"]["semantic_status"] == "complete" and body["extra"]["stage"] == "all_complete" and body["extra"]["identity"]["horizon"] == h
        names = {p.name for p in r["dir"].iterdir()}
        assert {"COMPLETE", "EVAL_LOCK.json", "TEST_EXPOSURE.json", "TRAIN_STATUS.json", f"h{h}_report.json", f"h{h}_cv_scores.json", "feature_lineage.json", "environment_resolved.json",
                "config_resolved.json", "attempts.jsonl", "RUN_IDENTITY.json", "vocab.json", f"h{h}_evaluation_validation.parquet", f"h{h}_evaluation_test.parquet", f"h{h}_test_block.json",
                f"h{h}_test_receipt.json"} <= names
        assert rep["static_dim"] == (92 if h == 3 else 80) and rep["claim_final"]["class"]["class"] in ("C0", "C1", "C2")
        assert "unrounded" not in json.dumps(rep) and "exposure_note" in rep
        hist = [x["state"] for x in json.loads((r["dir"] / "TRAIN_STATUS.json").read_text(encoding="utf-8"))["history"] if "state" in x]
        assert hist[:3] == ["prepare", "cv", "refit"] and hist[-1] == "complete" and "test" in hist


def test_report_structure_registered_models_and_budget(run_h1):
    rep = run_h1["report"]
    models = rep["validation"]["models"]
    assert {"mlp_l2", "a1_drop_history_derived"} <= set(models) and sum(m["kind"] == "nn_finalist" for m in models.values()) == 4
    chosen = rep["cv"]["chosen"]
    assert set(chosen["finalists"]) == {"mlp_static", "mlp_flat", "lstm", "transformer"}
    assert chosen["sequence_nominee"]["candidate"].split("-")[0] in ("lstm", "transformer")
    lock = json.loads((run_h1["dir"] / "EVAL_LOCK.json").read_text(encoding="utf-8"))
    reg = lock["registered_models"]
    assert reg["nn_nominee"]["alias_of"] == chosen["nominee"]["candidate"] and reg["sequence_nominee"]["alias_of"] == chosen["sequence_nominee"]["candidate"]
    assert {"persistence", "hgb_pure", "hgb_routed"} <= set(reg) and reg["persistence"]["kind"] == "baseline"
    b = rep["budget"]
    n_cand = 16
    assert b["fits_run"] == n_cand * 3 * 2 + 4 * 3 + 6 and b["over_fit_cap"] == []           # 2 fold tong hop; 96 CV + 12 refit + 6 control
    diag = rep["validation"]["diagnostics"]
    assert {"sequence_best_vs_mlp_flat", "mlp_flat_vs_mlp_static", "mlp_l2_vs_mlp_static_l1", "a1_vs_sequence_nominee", "family_finalists_vs_hgb"} <= set(diag)
    for m in models.values():
        assert "vs_hgb" in m and "vs_persistence" in m and "lift_ci" in m


def test_T41_a1_unit_static_dim_and_control_loss(run_h1, run_h3):
    for r in (run_h1, run_h3):
        rep = r["report"]
        h = rep["horizon"]
        seq = rep["cv"]["chosen"]["sequence_nominee"]["candidate"]
        a1 = json.loads((r["dir"] / "units" / f"h{h}" / "a1_drop_history_derived" / "full" / "seed20261122" / "unit.json").read_text(encoding="utf-8"))
        assert a1["identity"]["candidate"] == seq and a1["identity"]["drop_history_derived"] is True and a1["metrics"]["static_dim"] == 50
        l2 = json.loads((r["dir"] / "units" / f"h{h}" / "mlp_l2" / "full" / "seed20261122" / "unit.json").read_text(encoding="utf-8"))
        assert l2["identity"]["loss"] == "mse_z" and l2["identity"]["candidate"] == rep["cv"]["chosen"]["finalists"]["mlp_static"]["candidate"]


def test_T11_labels_match_contract_synthetic(prepared_h1, synth_h1):
    hd = prepared_h1
    df = synth_h1["frame"]
    key = {(r.hotel_id, r.checkin_date, r.dayidx): r.current_price for r in df.itertuples(index=False)}
    fr = hd.frame
    import datetime as dt
    for i in np.random.default_rng(0).choice(len(fr), 25, replace=False):
        r = fr.iloc[i]
        ck = dt.date.fromisoformat(r["checkin_date"])
        day = (dt.date.fromisoformat(r["vn_observation_date"]) - dt.date(2026, 8, 1)).days
        assert key[(r["hotel_id"], ck, day + 1)] == r["y_price"]
        assert (ck - dt.date.fromisoformat(r["vn_observation_date"])).days >= 1                 # h <= lead


def test_second_test_scoring_refused_and_lock_survives_rerun(run_h1):
    r = run_h1
    lock_path = r["dir"] / "EVAL_LOCK.json"
    sha_before, complete_before = sha256_file(lock_path), sha256_file(r["dir"] / "COMPLETE")
    rep2 = runner.run_horizon(r["s"]["cfg"], 1, r["s"]["datasets_root"], r["s"]["snapshot_dir"], r["dir"], CPU, stage="validation")
    assert sha256_file(lock_path) == sha_before and sha256_file(r["dir"] / "COMPLETE") == complete_before      # all_complete >= validation: tra cache da xac minh, khong ghi gi
    assert rep2["budget"]["fits_run"] == 114 and rep2["status"] == "complete"
    with pytest.raises(DLFailed):
        evallock.verify_lock(lock_path, horizon=1, config_sha256=r["s"]["cfg"]["config_sha256"], samples_sha256=r["report"]["dataset"]["pins"]["samples_sha256"])


def _lock_checkpoints(d):
    lock = json.loads((d / "EVAL_LOCK.json").read_text(encoding="utf-8"))
    return sorted(rel for spec in lock["registered_models"].values() for rel in (spec.get("checkpoints") or {}))


def test_tamper_checkpoint_after_lock_blocks_test(run_h3, synth_h3, tmp_path):
    d = tmp_path / "copy"
    shutil.copytree(run_h3["dir"], d)
    (d / "TEST_EXPOSURE.json").unlink()                                                          # gia lap chua cham test
    cps = _lock_checkpoints(d)
    weights = [c for c in cps if c.endswith("weights.pt")]
    pres = [c for c in cps if c.endswith("preprocess.json")]
    assert weights and pres and len(weights) == len(pres) == 6 * 3                              # 6 mo hinh dang ky x 3 seed, ca weights lan preprocess bi ghim
    kw = dict(horizon=3, config_sha256=synth_h3["cfg"]["config_sha256"], samples_sha256=run_h3["report"]["dataset"]["pins"]["samples_sha256"])
    evallock.verify_lock(d / "EVAL_LOCK.json", **kw)                                             # nguyen ven => hop le
    w = d / weights[0]
    original = w.read_bytes()
    w.write_bytes(original + b"x")
    with pytest.raises(DLInvalid):
        evallock.verify_lock(d / "EVAL_LOCK.json", **kw)
    w.write_bytes(original)
    p = d / pres[0]
    body = json.loads(p.read_text(encoding="utf-8"))
    body["scaler"]["mean"][0] += 1.0                                                             # preprocess bi sua sau khoa
    p.write_text(json.dumps(body), encoding="utf-8")
    with pytest.raises(DLInvalid):
        evallock.verify_lock(d / "EVAL_LOCK.json", **kw)


# ------------------------------------------------------------------ T18 resume theo identity + bam + semantic
def _unit(store_dir, h):
    return sorted((store_dir / "units" / f"h{h}").rglob("unit.json"))[0]


def test_T18_resume_requires_complete_identity_and_hashes(run_h1, tmp_path):
    d = tmp_path / "r"
    shutil.copytree(run_h1["dir"], d)
    store = UnitStore(d)
    unit_path = _unit(d, 1)
    body = json.loads(unit_path.read_text(encoding="utf-8"))
    ident = body["identity"]
    parts = unit_path.relative_to(d / "units" / "h1").parts
    cand, fold, seed = parts[0], parts[1], int(parts[2][4:])
    fold_v = "full" if fold == "full" else int(fold[4:])
    assert store.read_valid(1, cand, fold_v, seed, ident) is not None
    assert store.read_valid(1, cand, fold_v, seed, {**ident, "seed": 999}) is None and store.last_reason == "identity khong khop"
    assert store.read_valid(1, cand, fold_v, seed, {**ident, "code_sha256": "0" * 64}) is None
    pred = unit_path.parent / artifact.PRED_FILE
    original = pred.read_bytes()
    pred.write_bytes(original + b"zz")
    assert store.read_valid(1, cand, fold_v, seed, ident) is None and "bam" in store.last_reason
    pred.write_bytes(original)
    body["status"] = "running"
    unit_path.write_text(json.dumps(body), encoding="utf-8")
    assert store.read_valid(1, cand, fold_v, seed, ident) is None and store.last_reason == "status=running"
    unit_path.write_text("{ not json", encoding="utf-8")
    assert store.read_valid(1, cand, fold_v, seed, ident) is None and store.last_reason == "unit.json hong"
    unit_path.unlink()
    assert store.read_valid(1, cand, fold_v, seed, ident) is None and store.last_reason == "chua co"


def test_T18_corrupt_unit_is_refit_alone_and_failed_fit_leaves_no_unit(synth_h1, run_h1, tmp_path, monkeypatch):
    d = tmp_path / "r"
    shutil.copytree(run_h1["dir"], d)
    (d / "COMPLETE").unlink()
    first = _unit(d, 1)
    (first.parent / artifact.WEIGHTS_FILE).write_bytes(b"corrupt")
    rep = runner.run_horizon(synth_h1["cfg"], 1, synth_h1["datasets_root"], synth_h1["snapshot_dir"], d, CPU, stage="validation")
    assert rep["budget"]["fits_run"] == 1 and rep["budget"]["fits_reused"] == 113
    parts = first.relative_to(d / "units" / "h1").parts
    started = [json.loads(l) for l in (d / "attempts.jsonl").read_text(encoding="utf-8").splitlines()
               if json.loads(l)["candidate"] == parts[0] and json.loads(l)["seed"] == int(parts[2][4:]) and json.loads(l)["outcome"] == "started"]
    assert len(started) == 2                                                                      # lan dau + chay lai tu dau; ledger giu nguyen, khong xoa
    # fit that bai: khong ghi unit.json, attempts ghi 'failed'
    d2 = tmp_path / "fail"
    store = UnitStore(d2)
    hd = None
    from dl_training.data import prepare_horizon
    hd = prepare_horizon(synth_h1["cfg"], 1, synth_h1["datasets_root"])
    cand = candidate_table(synth_h1["cfg"])[0]

    def boom(*a, **k):
        raise DLFailed("loi gia lap")
    monkeypatch.setattr(pl, "fit_predict", boom)
    with pytest.raises(DLFailed):
        pl.fit_unit(hd, synth_h1["cfg"], cand, kind="full", fold="full", seed=1, fit_idx=hd.train_idx, score_idx=hd.val_idx, store=store, device=CPU, budget=pl.Budget(100, 100), code_sha="c" * 64,
                    env_fp="e" * 64)
    assert not list(d2.rglob("unit.json"))
    attempts = [json.loads(l) for l in (d2 / "attempts.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [a["outcome"] for a in attempts] == ["started", "failed"]


def test_T18_complete_with_semantic_incomplete_is_not_a_cache(tmp_path):
    f = tmp_path / "x.txt"
    f.write_text("a", encoding="utf-8")
    write_complete(tmp_path, [f], extra={"semantic_status": "INCOMPLETE"})
    with pytest.raises(DLFailed, match="semantic_status"):
        verify_complete(tmp_path)
    with pytest.raises(DLInvalid):                                                               # complete ma khong stage/identity => khong ghi duoc
        write_complete(tmp_path, [f], extra={"semantic_status": "complete"})
    write_complete(tmp_path, [f], extra={"semantic_status": "complete", "stage": "validation_complete", "identity": {"horizon": 1}})
    with pytest.raises(DLInvalid, match="thieu artifact bat buoc"):                              # tap tep khong du artifact bat buoc theo stage
        verify_complete(tmp_path)
    f.write_text("b", encoding="utf-8")                                                          # tep doi sau COMPLETE
    with pytest.raises(DLFailed):
        verify_complete(tmp_path)


def test_T19_interrupted_copy_leftovers_and_complete_last(run_h1, tmp_path):
    d = tmp_path / "drive"
    shutil.copytree(run_h1["dir"], d)
    old = json.loads((d / "COMPLETE").read_text(encoding="utf-8"))["extra"]
    (d / "COMPLETE").unlink()
    (d / "h1_report.json.tmp").write_text("{partial", encoding="utf-8")                         # copy dang do
    with pytest.raises(DLFailed):
        verify_complete(d)                                                                       # chua COMPLETE => chua hop le
    (d / "h1_report.json.tmp").unlink()
    files = [p for p in sorted(d.rglob("*")) if p.is_file()]
    write_complete(d, files, extra={"semantic_status": "complete", "stage": old["stage"], "identity": old["identity"]})
    assert verify_complete(d)["status"] == "complete"
    ts = json.loads((d / "TRAIN_STATUS.json").read_text(encoding="utf-8"))
    assert ts["state"] == "complete" and len(ts["history"]) >= 6                                 # status ben vung tren duong ben, khong chi o /content


def test_budget_exceeded_is_incomplete_without_interim_best(synth_h1, tmp_path):
    cfg = load_config(overrides={"test_mode": True, **{k: v for k, v in synth_h1["cfg"].items() if k in ("horizons",)}, "budget": {"soft_cap_seconds_per_horizon": 0.0}, "candidates": {"epochs": [1, 2]},
                                 "evaluation": {"bootstrap": {"draws": 50}}})
    d = tmp_path / "b"
    rep = runner.run_horizon(cfg, 1, synth_h1["datasets_root"], synth_h1["snapshot_dir"], d, CPU, stage="all")
    assert rep["status"] == "INCOMPLETE" and rep["contract_complete"] is False and "BudgetExceeded" in rep["error"]["type"]
    assert not (d / "EVAL_LOCK.json").exists()
    with pytest.raises(DLFailed, match="semantic_status"):
        verify_complete(d)


def test_fold_plan_purge_strict_and_primary_is_fold_local(prepared_h1, synth_h1, prepared_h3, synth_h3):
    for hd, s in ((prepared_h1, synth_h1), (prepared_h3, synth_h3)):
        folds = pl.fold_plan(hd, s["cfg"])
        assert len(folds) == 2
        for f in folds:
            gap = (pd.Timestamp(hd.obs_date[f.score_idx].min()) - pd.Timestamp(hd.obs_date[f.fit_idx].max())).days
            assert gap > hd.horizon
            assert set(hd.hotels[f.fit_idx]) >= set(hd.hotels[f.score_idx][f.primary])
            assert (~f.primary).sum() == (~np.isin(hd.hotels[f.score_idx], np.unique(hd.hotels[f.fit_idx]))).sum()
    bad = load_config(overrides={"test_mode": True, "horizons": {"1": {**synth_h1["pin"], "cv": {"n_splits": 2, "min_train_days": 5, "gap_days": 0}}}})
    from dl_training.upstream.cv import CVError
    try:
        pl.fold_plan(prepared_h1, bad)
    except (DLInvalid, CVError):
        pass


# ------------------------------------------------------------------ T16 dot bien nguon/dau vao/cau hinh
def test_T16_config_locked_values_effective_hash_and_test_mode_gate():
    import yaml
    from dl_training import config as C
    cfg = load_config()
    assert cfg["config_sha256"] == effective_hash(cfg) and cfg["test_mode"] is False
    raw0 = yaml.safe_load((Path(__file__).resolve().parents[1] / "configs" / "train.yaml").read_text(encoding="utf-8"))
    C.validate(raw0)                                                                             # nguyen ban hop le
    cases = (("training.lr", 0.01), ("seeds", [1, 2, 3]), ("candidates.epochs", [10, 20]), ("evaluation.margin_vs_hgb", 0.01), ("runtime.deterministic", "warn_only"),
             ("sequence.length", 7), ("runtime.tf32", True), ("runtime.sdpa_backend", "flash"), ("candidates.capacity.lstm.S.hidden", 16), ("evaluation.bootstrap.seed", 1),
             ("training.batch_size", 256), ("runtime.pooling", "gather"), ("horizons.3.expected_static_dim", 90), ("training.dropout", 0.2),
             # GPT 08 R5: 7/7 phan vi du m07 (truoc day deu duoc nhan) + moi tham so protocol/trial/ngan sach/pin
             ("trial.epochs", 60), ("trial.max_train_anchors", 999999), ("trial.threads", 20), ("trial.rss_limit_bytes", 32 << 30), ("evaluation.stable_threshold", 0.2),
             ("protocol.protocol_sha256", "0" * 64), ("horizons.1.samples_sha256", "0" * 64), ("trial.interop_threads", 8), ("trial.deadline_seconds", 3000), ("trial.seed", 1),
             ("trial.capacity", "L"), ("trial.families", ["lstm"]), ("trial.cold_start_quota", 0.9), ("trial.tiny_overfit_anchors", 4096), ("evaluation.acc_tolerance", 0.5),
             ("budget.soft_cap_seconds_per_horizon", 10 ** 9), ("budget.soft_cap_seconds_per_fit", 10 ** 9), ("protocol.input_manifest_sha256", "0" * 64), ("protocol.revision", "r1"),
             ("horizons.3.contract_sha256", "0" * 64), ("horizons.3.dictionary_sha256", "0" * 64), ("horizons.1.dataset_version", "ds_other"), ("horizons.1.frozen.predictions_sha256", "0" * 64),
             ("horizons.3.frozen.hgb_pure", "pred_other"), ("horizons.1.expected_rows.train_usable", 1), ("reference_runtime.torch", "9.9"),
             ("runtime.cublas_workspace_config", ":16:8"), ("runtime.mha_fastpath", True), ("selection.tie_atol", 1e-6))
    for key, bad in cases:
        assert any(key == k or key.startswith(k + ".") for k in LOCKED), key
        raw = yaml.safe_load((Path(__file__).resolve().parents[1] / "configs" / "train.yaml").read_text(encoding="utf-8"))
        node = raw
        parts = key.split(".")
        for part in parts[:-1]:
            node = node[part]
        node[parts[-1]] = bad
        with pytest.raises(DLInvalid):
            C.validate(raw)
    assert effective_hash({**cfg, "extra": 1}) != cfg["config_sha256"]
    with pytest.raises(DLInvalid):
        load_config(overrides={"training": {"lr": 0.5}})                                          # override ngoai test_mode bi tu choi
    t = load_config(overrides={"test_mode": True, "training": {"lr": 0.5}})
    assert t["test_mode"] is True and t["config_sha256"] != cfg["config_sha256"]
    assert len(candidate_table(cfg)) == 16 and [c["id"] for c in candidate_table(cfg)][:2] == ["mlp_static-S-e30", "mlp_static-S-e60"]


def test_T16_upstream_copy_edit_and_source_drift_detected(tmp_path, monkeypatch):
    assert upstream_sync.verify_packaged() == [] and upstream_sync.verify_dev_sources() == []
    clone = tmp_path / "upstream"
    shutil.copytree(upstream_sync.UPSTREAM_DIR, clone)
    monkeypatch.setattr(upstream_sync, "UPSTREAM_DIR", clone)
    target = clone / "cv.py"
    target.write_text(target.read_text(encoding="utf-8") + "\n# sua tay\n", encoding="utf-8")
    problems = upstream_sync.verify_packaged()
    assert problems and any("cv.py" in p for p in problems)
    (clone / "extra.py").write_text("x = 1\n", encoding="utf-8")
    assert any("ngoai manifest" in p for p in upstream_sync.verify_packaged())


def test_T16_runtime_code_hash_changes_with_content_and_unit_identity_binds_it(prepared_h1, synth_h1, monkeypatch, tmp_path):
    base = codeid.runtime_code_sha256()
    listing = codeid.runtime_code_listing()
    assert "dl_training/pipeline.py" in listing and "configs/train.yaml" in listing and "UPSTREAM_MANIFEST.json" in listing and not any("tests/" in k for k in listing)
    real = codeid._lf_bytes
    monkeypatch.setattr(codeid, "_lf_bytes", lambda p: real(p) + (b"#x" if p.name == "trainer.py" else b""))
    assert codeid.runtime_code_sha256() != base
    monkeypatch.undo()
    assert codeid.runtime_code_sha256() == base
    cand = candidate_table(synth_h1["cfg"])[0]
    hd = prepared_h1
    i1 = pl.unit_identity(synth_h1["cfg"], hd, cand["id"], cand, "full", "full", 1, "l1_z", hd.train_idx, hd.val_idx, False, base, "e" * 64)
    i2 = pl.unit_identity(synth_h1["cfg"], hd, cand["id"], cand, "full", "full", 1, "l1_z", hd.train_idx, hd.val_idx, False, "f" * 64, "e" * 64)
    i3 = pl.unit_identity(synth_h1["cfg"], hd, cand["id"], cand, "full", "full", 1, "l1_z", hd.train_idx, hd.val_idx, False, base, "9" * 64)
    assert i1 != i2 and sha_json(i1) != sha_json(i2) and i1 != i3
    for k in ("config_sha256", "lineage_sha256", "fit_ids_ordered_sha256", "score_ids_ordered_sha256", "samples_sha256", "seed", "loss", "drop_history_derived", "env_fingerprint"):
        assert k in i1
    # thu tu ID score/fit RANG BUOC vao identity (khong chi tap)
    perm = hd.val_idx[::-1].copy()
    assert pl.unit_identity(synth_h1["cfg"], hd, cand["id"], cand, "full", "full", 1, "l1_z", hd.train_idx, perm, False, base, "e" * 64)["score_ids_ordered_sha256"] != i1["score_ids_ordered_sha256"]
    assert pl.unit_identity(synth_h1["cfg"], hd, cand["id"], cand, "full", "full", 1, "l1_z", hd.train_idx[::-1].copy(), hd.val_idx, False, base, "e" * 64)["fit_ids_ordered_sha256"] != i1["fit_ids_ordered_sha256"]


def sha_json(o):
    from dl_training.common import sha256_json
    return sha256_json(o)


# ------------------------------------------------------------------ T17 / T29 tai nguyen va uu tien
def trial_cfg(**kw):
    return {**load_config()["trial"], **kw}


def test_T17_preflight_fails_before_fit_on_each_violation(monkeypatch):
    if runtime.IS_WINDOWS:
        monkeypatch.setattr(runtime, "get_priority_class", lambda pid=None: 0x20)
        with pytest.raises(DLFailed, match="uu tien"):
            runtime.preflight_resources(trial_cfg())
        monkeypatch.setattr(runtime, "get_priority_class", lambda pid=None: runtime.BELOW_NORMAL)
    else:
        monkeypatch.setattr(runtime, "IS_WINDOWS", False)
    torch.set_num_threads(2)
    try:
        with pytest.raises(DLFailed, match="threads"):
            runtime.preflight_resources(trial_cfg(threads=1))
    finally:
        torch.set_num_threads(4)
    with pytest.raises(DLFailed, match="RSS"):
        runtime.preflight_resources(trial_cfg(threads=64, rss_limit_bytes=1))
    with pytest.raises(DLFailed, match="RAM"):
        runtime.preflight_resources(trial_cfg(threads=64), min_free_ram_bytes=1 << 60)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    with pytest.raises(DLFailed, match="CUDA"):
        runtime.preflight_resources(trial_cfg(threads=64))
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    rec = runtime.preflight_resources(trial_cfg(threads=64, rss_limit_bytes=1 << 40), min_free_ram_bytes=1)
    assert rec["problems"] == [] and rec["cuda_available"] is False and rec["interop_threads"] == 1 and rec["blas_env"]["OMP_NUM_THREADS"] == "4"


def test_R5_preflight_checks_interop_blas_env_and_hidden_cuda(monkeypatch):
    """GPT 08 R5: preflight doc lai inter-op, BLAS/OpenMP env, CUDA_VISIBLE_DEVICES (rong KHONG an GPU tren Windows) va tensor mac dinh tren CPU."""
    cfg = trial_cfg(threads=64, rss_limit_bytes=1 << 40)
    monkeypatch.setattr(runtime, "get_priority_class", lambda pid=None: runtime.BELOW_NORMAL)
    runtime.preflight_resources(cfg, min_free_ram_bytes=1)                                       # nen nguyen ven => dat
    monkeypatch.setattr(torch, "get_num_interop_threads", lambda: 2)
    with pytest.raises(DLFailed, match="inter-op"):
        runtime.preflight_resources(cfg, min_free_ram_bytes=1)
    monkeypatch.undo()
    monkeypatch.setattr(runtime, "get_priority_class", lambda pid=None: runtime.BELOW_NORMAL)
    monkeypatch.delenv("OMP_NUM_THREADS")
    with pytest.raises(DLFailed, match="OMP_NUM_THREADS"):
        runtime.preflight_resources(cfg, min_free_ram_bytes=1)
    monkeypatch.setenv("OMP_NUM_THREADS", "999")
    with pytest.raises(DLFailed, match="OMP_NUM_THREADS"):
        runtime.preflight_resources(trial_cfg(threads=6, rss_limit_bytes=1 << 40), min_free_ram_bytes=1)
    monkeypatch.setenv("OMP_NUM_THREADS", "4")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")
    with pytest.raises(DLFailed, match="CUDA_VISIBLE_DEVICES"):
        runtime.preflight_resources(cfg, min_free_ram_bytes=1)
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "-1")
    assert runtime.cpu_only_problems() == [] and runtime.blas_env_problems(4) == []
    assert runtime.blas_env_problems(2) and "OMP_NUM_THREADS" in runtime.blas_env_problems(2)[0]


def test_R5_set_threads_reads_back_and_fails_on_mismatch(monkeypatch):
    got = runtime.set_threads(4, 1)
    assert got["num_threads"] == 4 and got["num_interop_threads"] == 1
    with pytest.raises(DLFailed, match="inter-op"):
        runtime.set_threads(4, 3)                                                                # da song song => khong dat duoc => doc lai khac => that bai, khong ghi chu im lang
    monkeypatch.setattr(torch, "get_num_threads", lambda: 9)
    with pytest.raises(DLFailed, match="intra"):
        runtime.set_threads(4, 1)


def test_T17_watchdog_triggers_on_rss_and_deadline_for_own_process_only():
    hits = []
    w = runtime.Watchdog(1, 60, on_violation=hits.append, interval=0.02)
    w.start()
    time.sleep(0.2)
    w.join(timeout=2)
    assert hits and "RSS" in hits[0] and w.violation
    hits2 = []
    w2 = runtime.Watchdog(1 << 40, 0.05, on_violation=hits2.append, interval=0.02)
    w2.start()
    time.sleep(0.3)
    w2.join(timeout=2)
    assert hits2 == ["vuot han thoi gian"]
    ok = runtime.Watchdog(1 << 40, 60, interval=0.02)
    ok.start()
    time.sleep(0.1)
    ok.stop()
    ok.join(timeout=2)
    assert ok.violation is None and ok.peak_rss > 0


@pytest.mark.skipif(not runtime.IS_WINDOWS, reason="uu tien BELOW_NORMAL chi doc lai tren Windows")
def test_T29_priority_is_read_back_not_self_declared(monkeypatch):
    original = runtime.get_priority_class()
    try:
        res = runtime.set_below_normal()
        assert res["ok"] is True and res["readback"] == runtime.BELOW_NORMAL == runtime.get_priority_class()
        monkeypatch.setattr(runtime, "get_priority_class", lambda pid=None: 0x20)              # doc lai that = NORMAL => ok phai False du set_call thanh cong
        res2 = runtime.set_below_normal()
        assert res2["set_call"] is True and res2["ok"] is False and res2["readback"] == 0x20
        monkeypatch.undo()
        out = runtime.launch_guarded_child([sys.executable, "-c", "import time; time.sleep(0.5)"], timeout=30)
        assert out["returncode"] == 0 and out["child_priority"] == runtime.BELOW_NORMAL and out["parent"]["ok"]
        slow = runtime.launch_guarded_child([sys.executable, "-c", "import time; time.sleep(30)"], timeout=1.0)
        assert slow["timeout"] is True and slow["returncode"] is None
        # watchdog CAY con (R5): vuot RSS => giet dung cay con, khong cho het han
        t0 = time.monotonic()
        big = runtime.launch_guarded_child([sys.executable, "-c", "import time; time.sleep(30)"], timeout=60, rss_limit_bytes=1)
        assert time.monotonic() - t0 < 20 and big["watchdog_violation"] and "RSS" in big["watchdog_violation"] and big["returncode"] != 0 and big["peak_tree_rss"] > 1
        # han thoi gian cua watchdog cay con
        late = runtime.launch_guarded_child([sys.executable, "-c", "import time; time.sleep(30)"], timeout=1.0, rss_limit_bytes=1 << 40)
        assert late["watchdog_violation"] == "vuot han thoi gian" and late["timeout"] is True
    finally:
        monkeypatch.undo()
        if original and original != runtime.BELOW_NORMAL:
            runtime._k32.SetPriorityClass(runtime._k32.GetCurrentProcess(), original)


def test_apply_runtime_readback_mismatch_is_failure(synth_h1, monkeypatch):
    rt = synth_h1["cfg"]["runtime"]
    assert runtime.apply_runtime(rt, device="cpu")["deterministic_algorithms"] is True
    with pytest.raises(DLFailed):
        runtime.apply_runtime({**rt, "deterministic": "warn_only"}, device="cpu")
    monkeypatch.setattr(torch, "is_deterministic_algorithms_warn_only_enabled", lambda: True)
    with pytest.raises(DLFailed, match="strict"):
        runtime.apply_runtime(rt, device="cpu")
    monkeypatch.undo()
    with pytest.raises(DLFailed):
        runtime.apply_runtime({**rt, "sdpa_backend": "flash"}, device="cpu")


# ------------------------------------------------------------------ T20 / T35 self-test
def test_T20_selftest_cpu_runs_all_families_and_reports_inventory(synth_h1):
    st = selftest.run_selftest(synth_h1["cfg"], CPU)
    assert st["passed"] and set(st["families"]) == {"mlp_static", "mlp_flat", "lstm", "transformer"}
    for rec in st["families"].values():
        assert rec["ok"] and rec["forward_finite"] and rec["grads_finite"] and rec["reload_torch_equal"] and rec["eval_repeat_torch_equal"]
        assert rec["train_repeat_weights"]["bit_equal"] is True and rec["train_repeat_weights"]["allclose"] is True and rec["seconds_per_20_steps"] > 0
    assert st["operator_inventory"]["transformer"]


@pytest.mark.skipif(not torch.cuda.is_available(), reason="can GPU CUDA that (Colab)")
def test_T20_selftest_gpu_actual_tensors(synth_h1):
    runtime.apply_runtime(synth_h1["cfg"]["runtime"], device="cuda")
    st = selftest.run_selftest(synth_h1["cfg"], torch.device("cuda"))
    assert st["passed"], st


def test_T35_repeat_comparison_registered_tolerance_never_loosened():
    a = {"w": torch.tensor([1.0, 2.0, 3.0])}
    assert selftest._compare(a, {"w": a["w"].clone()}, 1e-6, 1e-5) == {"bit_equal": True, "allclose": True, "finite": True, "max_abs_diff": 0.0, "atol": 1e-6, "rtol": 1e-5}
    near = selftest._compare(a, {"w": a["w"] + 1e-7}, 1e-6, 1e-5)
    assert near["bit_equal"] is False and near["allclose"] is True                                # bao CA HAI, khong goi allclose la bit-exact
    far = selftest._compare(a, {"w": a["w"] + 1e-3}, 1e-6, 1e-5)
    assert far["allclose"] is False and far["bit_equal"] is False
    nan = selftest._compare({"w": torch.tensor([float("nan")])}, {"w": torch.tensor([float("nan")])}, 1e-6, 1e-5)
    assert nan["allclose"] is False and nan["finite"] is False
    assert selftest._compare(a, {"w": torch.zeros(2)}, 1e-6, 1e-5)["allclose"] is False
    assert selftest._compare(a, {"x": a["w"]}, 1e-6, 1e-5)["allclose"] is False


def test_T35_runtime_error_not_rescued_by_tolerance_and_repeat_steps_locked(synth_h1, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("scatter_add_cuda_kernel does not have a deterministic implementation")
    monkeypatch.setattr(selftest, "fit_predict", boom)
    st = selftest.run_selftest(synth_h1["cfg"], CPU)
    assert st["passed"] is False and all("runtime_error" in r and r["ok"] is False for r in st["families"].values())
    cfg = dict(synth_h1["cfg"])
    cfg["runtime"] = {**cfg["runtime"], "selftest_repeat_steps": 21}
    with pytest.raises(ValueError):
        selftest.run_selftest(cfg, CPU)


# ------------------------------------------------------------------ T40 trial
def test_T40_trial_is_trial_only_8_fits_and_no_c_class(tmp_path, monkeypatch):
    import synth
    s1 = synth.make_synthetic(tmp_path, 1)
    s3 = synth.make_synthetic(tmp_path, 3)
    cfg = load_config(overrides={"test_mode": True, "candidates": {"epochs": [1, 2]}, "horizons": {"1": s1["pin"], "3": s3["pin"]}, "evaluation": {"bootstrap": {"draws": 50}},
                                 "trial": {"max_train_anchors": 200, "max_val_anchors": 30, "tiny_overfit_anchors": 32}})
    reader.AUDIT.clear()
    calls = []
    real_fit = trial.fit_predict

    def spy(family, spec, dim, train, score, **kw):                                              # dem LOI GOI fit_predict thuc te (GPT m08: truoc day 16 loi goi, bao 8)
        calls.append({"family": family, "epochs": kw["epochs"], "n_train": len(train)})
        return real_fit(family, spec, dim, train, score, **kw)
    monkeypatch.setattr(trial, "fit_predict", spy)
    report = trial.run_trial(cfg, tmp_path / "datasets", CPU)
    assert len(calls) == report["fit_calls"] == report["fits_total"] == 8 and all(c["epochs"] == 1 for c in calls)
    assert report["class"]["class"] == "trial_only/not_evaluated" and report["label"] == "local_trial_real" and report["status"] == "complete"
    assert not any(k in json.dumps(report["class"]) for k in ("C0", "C1", "C2")) and "tiny_overfit" not in report         # kiem overfit KHONG chay tren du lieu that
    for h in ("1", "3"):
        rec = report["horizons"][h]
        assert set(rec["fits"]) == {"mlp_static", "mlp_flat", "lstm", "transformer"} and rec["n_train"] <= 200 and rec["n_validation"] <= 30
        assert all(f["prices_finite_positive"] and f["epochs"] == 1 and f["seed"] == 20261122 for f in rec["fits"].values())
        assert all(len(f["prediction_sha256"]) == 64 and len(f["state_digest"]) == 64 for f in rec["fits"].values())
        rc = rec["selection_receipt"]
        assert len(rc["train_ids_ordered_sha256"]) == 64 and len(rc["validation_ids_ordered_sha256"]) == 64 and rc["n_cold_train"] >= 0 and len(rc["scaler_sha256"]) == 64
    assert reader.AUDIT and all(a["test_rows_materialized"] == 0 for a in reader.AUDIT)
    # tai lap: cung cau hinh/du lieu => cung digest (replay doc lap doi chieu duoc)
    again = trial.run_trial(cfg, tmp_path / "datasets", CPU)
    for h in ("1", "3"):
        for fam, f in report["horizons"][h]["fits"].items():
            assert again["horizons"][h]["fits"][fam]["prediction_sha256"] == f["prediction_sha256"] and again["horizons"][h]["fits"][fam]["state_digest"] == f["state_digest"]
        assert again["horizons"][h]["selection_receipt"] == report["horizons"][h]["selection_receipt"]


def test_R4_trial_deadline_is_absolute_and_blocks_before_any_fit(tmp_path, monkeypatch):
    import synth
    s1 = synth.make_synthetic(tmp_path, 1)
    cfg = load_config(overrides={"test_mode": True, "candidates": {"epochs": [1, 2]}, "horizons": {"1": s1["pin"]}, "evaluation": {"bootstrap": {"draws": 50}}})
    calls = []
    monkeypatch.setattr(trial, "fit_predict", lambda *a, **k: calls.append(1))
    with pytest.raises(DLFailed, match="han tuyet doi"):
        trial.run_trial(cfg, tmp_path / "datasets", CPU, deadline_epoch=time.time() - 1.0)
    assert calls == []


def test_R4_trial_with_wrong_fit_count_is_failure_not_complete(tmp_path):
    import synth
    s1 = synth.make_synthetic(tmp_path, 1)
    s3 = synth.make_synthetic(tmp_path, 3)
    cfg = load_config(overrides={"test_mode": True, "candidates": {"epochs": [1, 2]}, "horizons": {"1": s1["pin"], "3": s3["pin"]}, "evaluation": {"bootstrap": {"draws": 50}},
                                 "trial": {"max_train_anchors": 120, "max_val_anchors": 20, "families": ["mlp_static", "lstm"]}})
    with pytest.raises(DLFailed, match="DUNG 8 fit"):
        trial.run_trial(cfg, tmp_path / "datasets", CPU)                                            # 2 ho x 2 horizon = 4 fit: khong duoc ghi 'complete'


def test_R4_functionality_check_is_synthetic_separate_ledger_and_failure_is_not_complete(tmp_path, monkeypatch):
    import synth
    s1 = synth.make_synthetic(tmp_path, 1)
    cfg = load_config(overrides={"test_mode": True, "candidates": {"epochs": [1, 2]}, "horizons": {"1": s1["pin"]}, "evaluation": {"bootstrap": {"draws": 50}}, "trial": {"tiny_overfit_anchors": 32}})
    monkeypatch.setattr(trial, "prepare_horizon", lambda *a, **k: (_ for _ in ()).throw(AssertionError("kiem chuc nang KHONG duoc dung du lieu that")))
    ok = trial.run_functionality_check(cfg, CPU, epochs=60)
    assert ok["label"] == "synthetic/functionality" and ok["data"] == "synthetic_fixture_not_real_rows" and ok["fits_total"] == ok["fit_calls"] == len(ok["fit_ledger"]) == 4
    assert ok["ok"] is True and ok["status"] == "complete" and set(ok["families"]) == {"mlp_static", "mlp_flat", "lstm", "transformer"}
    bad = trial.run_functionality_check(cfg, CPU, epochs=1)                                        # 1 epoch khong giam loss duoi 0,5 => khong dat
    assert bad["ok"] is False and bad["status"] == "FAILED_FUNCTIONALITY" and bad["status"] != "complete"


def test_subsample_trial_is_deterministic_with_cold_quota(prepared_h1):
    from dl_training.data import subsample_trial
    a = subsample_trial(prepared_h1, max_train=200, max_val=40, cold_quota=0.25)
    b = subsample_trial(prepared_h1, max_train=200, max_val=40, cold_quota=0.25)
    assert np.array_equal(a.ids, b.ids) and len(a.train_idx) <= 200 and len(a.val_idx) <= 40
    cold = (a.modes[a.train_idx] == "cold_start").mean()
    assert 0.2 <= cold <= 0.3 or len(a.train_idx) < 200
    assert a.seen[a.val_idx].all() and "KHONG cung primary" in a.audit["trial_subsample"]["note"]
    assert a.parts.fixed.shape[0] == len(a.frame) == a.windows.seq.shape[0]
