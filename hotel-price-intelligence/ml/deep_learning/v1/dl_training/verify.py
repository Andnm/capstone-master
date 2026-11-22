"""Xac nhan run o MUC SEMANTIC (GPT 10 C1): ngoai toan ven byte (`artifact.verify_complete`), doc NOI DUNG report/EVAL_LOCK/unit/receipt va kiem dependency closure.

`verify_run(level="semantic")`: report that su `status=complete`, `contract_complete=True`, dung horizon/config/code/identity/stage; EVAL_LOCK khop identity (config, dataset, fingerprint baseline, frozen pin) va nam trong
manifest; moi checkpoint+preprocess ma lock tham chieu (6 mo hinh x 3 seed) CO MAT trong COMPLETE, dung ten/so luong/seed, bam khop; moi unit.json (full + CV) complete, identity khop run (config/code/env/dataset/
seed/loss/fold); bang danh gia khop bam ID co thu tu cua report; receipt test + TEST_EXPOSURE nhat quan voi stage; RUN_IDENTITY va selftest (production) la artifact duoc ghim trong listing.
`level="integrity"`: chi byte/schema/stage/identity cua COMPLETE - KHONG goi la semantic verified. Khong fit, khong doc raw test.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

import pyarrow.parquet as pq

from .artifact import PRED_FILE, PREPROCESS_FILE, STAGES, UNIT_FILE, WEIGHTS_FILE, verify_complete
from .common import DLInvalid, sha256_json
from .config import candidate_table, effective_hash
from .ids import ids_ordered_sha256

STAGE_TO_REQUEST = {"validation_complete": "validation", "all_complete": "all"}
UNIT_FILES = (PRED_FILE, WEIGHTS_FILE, PREPROCESS_FILE, UNIT_FILE)


def _need(cond: bool, msg: str) -> None:
    if not cond:
        raise DLInvalid(f"semantic: {msg}")


def _load(run_dir: Path, files: Mapping[str, str], rel: str) -> Any:
    _need(rel in files, f"{rel} khong co trong listing COMPLETE")
    return json.loads((run_dir / rel).read_text(encoding="utf-8"))


def _check_unit(run_dir: Path, files: Mapping[str, str], rel_dir: str, *, identity: Mapping[str, Any], label: str, kind: str, fold: Any, seed: int, loss: str, drop: bool) -> None:
    for name in UNIT_FILES:
        _need(f"{rel_dir}/{name}" in files, f"unit {rel_dir}: thieu {name} trong listing")
    u = _load(run_dir, files, f"{rel_dir}/{UNIT_FILE}")
    _need(u.get("status") == "complete", f"unit {rel_dir}: status={u.get('status')}")
    ident = u.get("identity", {})
    want = {"label": label, "kind": kind, "fold": fold, "seed": seed, "loss": loss, "drop_history_derived": drop, "horizon": identity["horizon"], "config_sha256": identity["config_sha256"],
            "code_sha256": identity["code_sha256"], "env_fingerprint": identity["env_fingerprint"], "samples_sha256": identity["samples_sha256"], "protocol": identity["protocol"]}
    bad = sorted(k for k, v in want.items() if ident.get(k) != v)
    _need(not bad, f"unit {rel_dir}: identity khac run o {bad}")
    _need(u.get("identity_sha256") == sha256_json(ident), f"unit {rel_dir}: identity_sha256 sai")
    for name in (PRED_FILE, WEIGHTS_FILE, PREPROCESS_FILE):
        _need(u["files"].get(name) == files[f"{rel_dir}/{name}"], f"unit {rel_dir}: bam {name} trong unit.json != listing COMPLETE")
    _need(set(u["files"]) == {PRED_FILE, WEIGHTS_FILE, PREPROCESS_FILE}, f"unit {rel_dir}: tap tep trong unit.json sai")


def verify_run(run_dir: Path | str, *, expected_identity: Mapping[str, Any] | None = None, required_stage: str | None = None, horizon: int | None = None, level: str = "semantic") -> dict[str, Any]:
    run_dir = Path(run_dir)
    body = verify_complete(run_dir, expected_identity=expected_identity, required_stage=required_stage, horizon=horizon)
    if level == "integrity":
        return {"level": "integrity", "note": "chi toan ven byte/schema/stage/identity cua COMPLETE; KHONG kiem semantic", "stage": body["extra"]["stage"], "n_files": len(body["files"])}
    if level != "semantic":
        raise DLInvalid(f"level khong biet: {level}")
    files, extra = body["files"], body["extra"]
    identity, stage = extra["identity"], extra["stage"]
    h = int(identity["horizon"])
    # ---- cau hinh hieu luc + identity
    cfg = _load(run_dir, files, "config_resolved.json")
    _need(effective_hash(cfg) == cfg.get("config_sha256") == identity["config_sha256"], "config_resolved.json: bam hieu luc != config_sha256 != identity")
    _need(bool(cfg.get("test_mode")) == bool(identity["test_mode"]), "test_mode cua config != identity")
    run_identity = _load(run_dir, files, "RUN_IDENTITY.json")
    _need(run_identity.get("identity") == identity and run_identity.get("identity_sha256") == sha256_json(identity), "RUN_IDENTITY.json khong khop identity cua COMPLETE")
    env = _load(run_dir, files, "environment_resolved.json")
    _need(env.get("env_fingerprint") == identity["env_fingerprint"] and env.get("device") == identity["device"], "environment_resolved.json khong khop identity")
    # ---- report
    report = _load(run_dir, files, f"h{h}_report.json")
    _need(report.get("status") == "complete" and report.get("contract_complete") is True, f"report tu nhan status={report.get('status')} contract_complete={report.get('contract_complete')}")
    _need(report.get("horizon") == h and report.get("config_sha256") == identity["config_sha256"] and report.get("code_sha256") == identity["code_sha256"], "report khac horizon/config/code cua identity")
    _need(report.get("identity") == identity, "report.identity != COMPLETE.identity")
    _need(report.get("stage_requested") == STAGE_TO_REQUEST[stage], f"report.stage_requested={report.get('stage_requested')} khong khop stage {stage}")
    _need(("test" in report) == (stage == "all_complete"), "khoi `test` cua report khong khop stage")
    _need(report["claim_final"]["class"]["class"] == extra.get("claim_final"), "claim_final cua report != COMPLETE.extra")
    if not identity["test_mode"]:
        st = _load(run_dir, files, "selftest.json")
        _need(st.get("passed") is True and report.get("selftest_sha256") == files["selftest.json"], "production: selftest.json phai pass va duoc report ghim bam")
    # ---- EVAL_LOCK
    lock = _load(run_dir, files, "EVAL_LOCK.json")
    declared = lock.get("lock_sha256")
    _need(declared == sha256_json({k: v for k, v in lock.items() if k != "lock_sha256"}), "EVAL_LOCK: bam noi dung sai")
    _need(declared == extra.get("eval_lock_sha256") == report.get("eval_lock_sha256"), "EVAL_LOCK.lock_sha256 != COMPLETE/report")
    _need(lock.get("validation_status") == "validation_scored_complete", "EVAL_LOCK: validation chua cham xong")
    _need(lock.get("horizon") == h and lock.get("config_sha256") == identity["config_sha256"] and lock.get("samples_sha256") == identity["samples_sha256"], "EVAL_LOCK khac horizon/config/dataset")
    _need(lock["extra"].get("baseline_snapshot") == identity["baseline_fingerprint"] and sha256_json(lock["extra"].get("frozen")) == identity["frozen_pin_sha256"], "EVAL_LOCK khac baseline fingerprint/frozen pin cua identity")
    # ---- dependency closure: lock -> 6 mo hinh x seed -> weights/preprocess/unit
    seeds = [int(s) for s in cfg["seeds"]]
    _need(len(seeds) == 3 and len(set(seeds)) == 3 or bool(cfg.get("test_mode")), "so seed != 3")
    reg = lock["registered_models"]
    nn = {n: s for n, s in reg.items() if s["kind"] not in ("alias", "baseline")}
    kinds = sorted(s["kind"] for s in nn.values())
    _need(kinds == ["ablation_a1", "control_l2", "nn_finalist", "nn_finalist", "nn_finalist", "nn_finalist"], f"tap mo hinh dang ky sai: {kinds}")
    chosen = report["cv"]["chosen"]
    _need({n for n, s in nn.items() if s["kind"] == "nn_finalist"} == {f["candidate"] for f in chosen["finalists"].values()} and len(chosen["finalists"]) == 4, "finalist trong lock != report")
    _need(reg["nn_nominee"]["alias_of"] == chosen["nominee"]["candidate"] and reg["sequence_nominee"]["alias_of"] == chosen["sequence_nominee"]["candidate"], "alias nominee trong lock != report")
    for name, spec in sorted(nn.items()):
        want_keys = {f"units/h{h}/{name}/full/seed{s}/{fname}" for s in seeds for fname in (WEIGHTS_FILE, PREPROCESS_FILE)}
        _need(set(spec["checkpoints"]) == want_keys, f"{name}: tap checkpoint trong lock != {len(seeds)} seed x (weights+preprocess)")
        for key in want_keys:
            _need(key in files, f"{name}: checkpoint {key} lock tham chieu KHONG co trong COMPLETE (dependency closure)")
            _need(spec["checkpoints"][key] == files[key], f"{name}: bam {key} trong lock != COMPLETE")
        loss = "mse_z" if spec["kind"] == "control_l2" else "l1_z"
        for s in seeds:
            _check_unit(run_dir, files, f"units/h{h}/{name}/full/seed{s}", identity=identity, label=name, kind="full", fold="full", seed=s, loss=loss, drop=spec["kind"] == "ablation_a1")
    n_splits = int(cfg["horizons"][str(h)]["cv"]["n_splits"])
    for cand in candidate_table(cfg):
        for s in seeds:
            for k in range(n_splits):
                _check_unit(run_dir, files, f"units/h{h}/{cand['id']}/fold{k}/seed{s}", identity=identity, label=cand["id"], kind="cv", fold=k, seed=s, loss="l1_z", drop=False)
    # ---- bang danh gia + receipt test + TEST_EXPOSURE
    val_ids = pq.read_table(str(run_dir / f"h{h}_evaluation_validation.parquet"), columns=["id"]).column("id").to_pylist()
    _need(ids_ordered_sha256(val_ids) == report["validation"]["ids_ordered_sha256"] and len(val_ids) == report["validation"]["n_primary"], "bang validation khong khop ID co thu tu/so hang cua report")
    exposure_path = run_dir / "TEST_EXPOSURE.json"
    events = json.loads(exposure_path.read_text(encoding="utf-8")).get("events", []) if "TEST_EXPOSURE.json" in files else []
    scored = [e for e in events if e.get("event") == "test_scored" and e.get("horizon") == h]
    started = [e for e in events if e.get("event") == "test_read_started" and e.get("horizon") == h]
    if stage == "validation_complete":
        _need(not scored, "stage validation_complete nhung TEST_EXPOSURE co test_scored")
    else:
        _need(len(scored) == 1 and len(started) >= 1, f"stage all_complete can DUNG 1 test_scored va >=1 test_read_started (co {len(scored)}/{len(started)})")
        _need(events.index(scored[0]) > events.index(started[0]), "test_scored truoc test_read_started")
        receipt = _load(run_dir, files, f"h{h}_test_receipt.json")
        _need(receipt["table_sha256"] == files[f"h{h}_evaluation_test.parquet"] and receipt["block_sha256"] == files[f"h{h}_test_block.json"], "receipt test khong khop bam bang/khoi trong COMPLETE")
        _need(receipt["lock_sha256"] == declared and receipt["config_sha256"] == identity["config_sha256"] and receipt["samples_sha256"] == identity["samples_sha256"], "receipt test khac lock/config/dataset")
        _need(receipt["baseline_fingerprint"] == identity["baseline_fingerprint"] and receipt["seeds"] == seeds and receipt["models"] == sorted(nn), "receipt test khac baseline/seed/tap mo hinh")
        _need(scored[0]["detail"].get("table_sha256") == receipt["table_sha256"] and scored[0]["detail"].get("block_sha256") == receipt["block_sha256"], "test_scored khong khop receipt")
        test_ids = pq.read_table(str(run_dir / f"h{h}_evaluation_test.parquet"), columns=["id"]).column("id").to_pylist()
        _need(ids_ordered_sha256(test_ids) == report["test"]["ids_ordered_sha256"] == receipt["ids_ordered_sha256"] and len(test_ids) == report["test"]["n_primary"] == receipt["n_primary"],
              "bang test khong khop ID co thu tu/so hang cua report/receipt")
        exp = cfg["horizons"][str(h)]["expected_rows"]
        _need(report["test"]["n_anchors"] == exp["test_usable"] and report["test"]["n_primary"] == exp["test_primary"], "so anchor/primary test cua report != PIN expected_rows")
    return {"level": "semantic", "stage": stage, "horizon": h, "n_files": len(files), "models": sorted(nn), "seeds": seeds, "cv_units": len(candidate_table(cfg)) * len(seeds) * n_splits,
            "claim_final": extra.get("claim_final")}
