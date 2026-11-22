"""Dieu phoi MOT horizon (Colab hoac fixture): chuan bi du lieu -> CV -> chon -> refit -> reload-parity -> validation -> EVAL_LOCK -> test -> bao cao -> COMPLETE (ghi SAU CUNG).

Identity co so (protocol/config/code/dataset/frozen-pin/baseline/moi truong/thiet bi) duoc tinh va doi chieu voi `RUN_IDENTITY.json` TRUOC khi ghi bat ky tep nao vao run_dir: khac => DLInvalid (khong ghi de,
khong dung lai don vi cua run khac). `stage`: "validation" (toi het EVAL_LOCK, KHONG doc test; COMPLETE stage validation_complete) | "all" (them test sau EVAL_LOCK; all_complete). Resume:
COMPLETE da du stage => xac minh day du roi tra bao cao cu; COMPLETE o stage thap hon hoac INCOMPLETE/TECH_FAIL => luu COMPLETE cu thanh `COMPLETE.prev.*` roi tiep tuc (don vi fit tai dung).
Moi vi pham ngan sach/ky thuat => status INCOMPLETE/TECH_FAIL va COMPLETE mang semantic_status != complete (khong bao gio la cache thanh cong).
"""
from __future__ import annotations

import json
import time
import traceback
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd
import torch

from . import __version__, baseline as bl, codeid, features, pipeline as pl, runtime, verify
from .artifact import STAGES, UnitStore, archive_complete, write_complete
from .common import DLFailed, DLInvalid, atomic_write_json, sha256_json, utc_now
from .config import candidate_table, horizon_pin
from .data import HorizonData, prepare_horizon

EXPOSURE_NOTE = ("Test cua nf1/nf3 DA LO cho regression/classification/weighted: ket qua la dev_exploratory, tran C2; C3 chi voi holdout sach sau rebuild. "
                 "Khong viet 'khong overfit/khong leakage'; 'khong do duoc khac biet' != 'tuong duong'; CI hotel chi dieu kien tren ensemble da fit, khong bao phu phuong sai seed/ngay.")
RUN_IDENTITY_FILE = "RUN_IDENTITY.json"
STAGE_NAMES = {"validation": "validation_complete", "all": "all_complete"}
_ENV_KEYS = ("python", "torch", "numpy", "pandas", "pyarrow", "torch_cuda_build", "cudnn_version", "cuda_available", "gpu_name", "gpu_capability", "arch_list")


def _status(run_dir: Path, **fields: Any) -> None:
    path = run_dir / "TRAIN_STATUS.json"
    body = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"history": []}
    body.update(fields)
    body["history"].append({"at_utc": utc_now(), **fields})
    atomic_write_json(path, body)


def _clean(obj: Any) -> Any:
    """Bo khoa rieng (`_...`) va chuyen numpy ve kieu Python cho JSON."""
    if isinstance(obj, dict):
        return {str(k): _clean(v) for k, v in obj.items() if not str(k).startswith("_")}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if isinstance(obj, np.generic):
        return obj.item()
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    return obj


def env_fingerprint(env: dict[str, Any], device: str) -> str:
    """Bam cua cac thanh phan moi truong anh huong so hoc (phien ban IMPORT that, CUDA/GPU, thiet bi). Khac => don vi fit cu KHONG duoc tai dung."""
    return sha256_json({"device": device, **{k: env.get(k) for k in _ENV_KEYS}})


def base_identity(cfg: dict[str, Any], horizon: int, code_sha: str, env_fp: str, baseline_fp: dict[str, Any], device: str) -> dict[str, Any]:
    pin = horizon_pin(cfg, horizon)
    proto = cfg["protocol"]
    return {"protocol": proto["id"], "protocol_revision": proto["revision"], "protocol_sha256": proto["protocol_sha256"], "input_manifest_sha256": proto["input_manifest_sha256"],
            "config_sha256": cfg["config_sha256"], "code_sha256": code_sha, "horizon": int(horizon), "dataset_version": pin["dataset_version"], "samples_sha256": pin["samples_sha256"],
            "frozen_pin_sha256": sha256_json(pin["frozen"]), "baseline_fingerprint": baseline_fp, "env_fingerprint": env_fp, "device": device, "test_mode": bool(cfg.get("test_mode"))}


def provenance_identity(cfg: dict[str, Any], horizon: int, snapshot_dir: Path | str) -> dict[str, Any]:
    """Phan identity kiem duoc tren MAY KHAC (khong gom moi truong/thiet bi): dung cho `train_dl.py --verify` doi chieu COMPLETE voi ma/cau hinh/dataset/baseline hien co."""
    full = base_identity(cfg, horizon, codeid.runtime_code_sha256(), "", bl.snapshot_fingerprint(snapshot_dir), "")
    full.pop("env_fingerprint")
    full.pop("device")
    return full


def _diff_keys(a: dict[str, Any], b: dict[str, Any]) -> list[str]:
    return sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))


def inspect_run_dir(run_dir: Path, identity: dict[str, Any], stage: str, *, resume: bool) -> dict[str, Any]:
    """TRUOC khi ghi tep nao: quyet dinh 'fresh' | 'continue' | 'cached'. Khac identity / khong ro nguon goc / resume=False tren thu muc co du lieu => DLInvalid."""
    if not run_dir.exists() or not any(run_dir.iterdir()):
        return {"action": "fresh"}
    ident_path = run_dir / RUN_IDENTITY_FILE
    if not ident_path.is_file():
        raise DLInvalid(f"run_dir khong rong va khong co {RUN_IDENTITY_FILE} (khong ro nguon goc): {run_dir}")
    try:
        stored = json.loads(ident_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise DLInvalid(f"{RUN_IDENTITY_FILE} hong: {exc}") from exc
    if stored.get("identity_sha256") != sha256_json(stored.get("identity", {})):
        raise DLInvalid(f"{RUN_IDENTITY_FILE}: bam khong khop (tep bi sua)")
    diff = _diff_keys(stored["identity"], identity)
    if diff:
        raise DLInvalid(f"run_dir thuoc identity khac o cac khoa {diff} - dung run_dir moi (khong tai dung don vi/ket qua cua run khac)")
    if not resume:
        raise DLInvalid("run_dir da co du lieu cua dung identity nhung resume=False")
    complete = run_dir / "COMPLETE"
    if not complete.is_file():
        return {"action": "continue"}
    try:
        body = json.loads(complete.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise DLInvalid(f"COMPLETE hong: {exc}") from exc
    extra = body.get("extra") or {}
    if extra.get("semantic_status") == "complete":
        have = extra.get("stage")
        if have in STAGES and STAGES[have] >= STAGES[STAGE_NAMES[stage]]:
            verify.verify_run(run_dir, expected_identity=identity, required_stage=STAGE_NAMES[stage], horizon=identity["horizon"], level="semantic")        # cache chi khi SEMANTIC dung
            return {"action": "cached"}
        verify.verify_run(run_dir, expected_identity=identity, horizon=identity["horizon"], level="semantic")       # stage thap hon: van phai hop le (semantic) truoc khi luu lam lich su
    return {"action": "continue", "archive": True}


def _predictions_note() -> str:
    return "bang du bao/diem theo hang nam trong h{h}_evaluation_validation.parquet (va _test.parquet sau EVAL_LOCK); cot ens::<mo hinh> = trung binh gia ba seed; seed<k>::<mo hinh> = tung seed"


def run_horizon(cfg: dict[str, Any], horizon: int, datasets_root: Path | str, snapshot_dir: Path | str, run_dir: Path | str, device: torch.device, *, stage: str = "all",
                resume: bool = True, selftest: dict[str, Any] | None = None, clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    if stage not in STAGE_NAMES:
        raise DLInvalid(f"stage khong hop le: {stage!r} (validation | all)")
    run_dir = Path(run_dir)
    h = int(horizon)
    pin = horizon_pin(cfg, h)
    code_sha = codeid.runtime_code_sha256()
    env = runtime.environment_record(device.type)
    env_fp = env_fingerprint(env, device.type)
    if not cfg.get("test_mode") and (not isinstance(selftest, dict) or not selftest.get("passed")):
        raise DLInvalid("production can ket qua self-test DAT (selftest.passed) truoc khi chay horizon")
    bl.verify_snapshot_footers(snapshot_dir, frozen_pin=pin["frozen"], horizon=h)
    baseline_fp = bl.snapshot_fingerprint(snapshot_dir)
    identity = base_identity(cfg, h, code_sha, env_fp, baseline_fp, device.type)
    decision = inspect_run_dir(run_dir, identity, stage, resume=resume)               # KHONG ghi gi truoc dong nay
    if decision["action"] == "cached":
        return json.loads((run_dir / f"h{h}_report.json").read_text(encoding="utf-8"))
    run_dir.mkdir(parents=True, exist_ok=True)
    if decision["action"] == "fresh":
        atomic_write_json(run_dir / RUN_IDENTITY_FILE, {"identity": identity, "identity_sha256": sha256_json(identity), "created_at_utc": utc_now()})
    if decision.get("archive"):                                                      # COMPLETE cu (stage thap hon / INCOMPLETE / TECH_FAIL): luu lich su roi tiep tuc
        archive_complete(run_dir)
    atomic_write_json(run_dir / "config_resolved.json", cfg)
    atomic_write_json(run_dir / "environment_resolved.json", {**env, "device": device.type, "env_fingerprint": env_fp})
    selftest_sha = atomic_write_json(run_dir / "selftest.json", selftest) if selftest is not None else None
    drift = runtime.env_drift(env, cfg.get("reference_runtime", {}))
    budget = pl.Budget(float(cfg["budget"]["soft_cap_seconds_per_horizon"]), float(cfg["budget"]["soft_cap_seconds_per_fit"]), clock=clock)
    store = UnitStore(run_dir)
    report: dict[str, Any] = {"protocol": cfg["protocol"], "version": __version__, "horizon": h, "config_sha256": cfg["config_sha256"], "code_sha256": code_sha, "env_fingerprint": env_fp,
                              "identity": identity, "selftest_sha256": selftest_sha, "exposure_note": EXPOSURE_NOTE, "test_mode": bool(cfg.get("test_mode")), "status": "running",
                              "started_at_utc": utc_now(), "device": device.type, "stage_requested": stage, "evaluation_tables": _predictions_note().replace("{h}", str(h))}
    try:
        _status(run_dir, state="prepare", horizon=h, stage=stage)
        hd = prepare_horizon(cfg, h, datasets_root)
        report.update({"dataset": {"pins": hd.audit["pins"], "n_train": hd.audit["n_train"], "n_validation": hd.audit["n_validation"], "n_validation_primary": hd.audit["n_validation_primary"],
                                   "context_cutoff": hd.audit["context_cutoff"], "windows": hd.audit["windows"], "static_diagnostics": hd.audit["static_diagnostics"]},
                       "feature_lineage_sha256": hd.lineage["sha256"], "static_dim": len(hd.parts.names)})
        atomic_write_json(run_dir / "feature_lineage.json", hd.lineage)
        atomic_write_json(run_dir / "vocab.json", features.vocab(hd.parts.ratio_block))
        _status(run_dir, state="cv")
        folds, oof = pl.run_cv(hd, cfg, store, device, budget, code_sha, env_fp)
        cands = candidate_table(cfg)
        oof_scores = pl.score_oof(hd, cfg, folds, oof, cands, len(hd.parts.names))
        chosen = pl.choose(cfg, oof_scores)
        report["cv"] = {"folds": [{"fold": f.fold, "n_fit": int(len(f.fit_idx)), "n_score": int(len(f.score_idx)), "n_primary": int(f.primary.sum())} for f in folds], "oof": oof_scores,
                        "chosen": chosen}
        atomic_write_json(run_dir / f"h{h}_cv_scores.json", _clean(report["cv"]))
        _status(run_dir, state="refit")
        models = pl.refit_models(hd, cfg, store, device, budget, code_sha, env_fp, chosen)
        if budget.over_fit:
            over = [o["unit"] + (" (tai dung)" if o["reused"] else "") for o in budget.over_fit]
            raise pl.BudgetExceeded(f"don vi fit vuot tran {cfg['budget']['soft_cap_seconds_per_fit']}s: {over} (INCOMPLETE; khong khoa EVAL_LOCK, khong cham test)")
        budget.check("sau refit")
        report["reload_parity"] = pl.verify_reload_parity(hd, cfg, run_dir, models, device)
        budget.check("sau reload-parity")
        vprim = hd.val_idx[hd.seen[hd.val_idx]]                      # frozen chi phu hotel da thay (primary)
        base = bl.load_validation_baseline(snapshot_dir, hd.samples_sha256, h, hd.ids[vprim], hd.current[vprim], hd.y[vprim], frozen_pin=pin["frozen"], expected_fingerprint=baseline_fp)
        val_block, val_table = pl.evaluate_validation(hd, cfg, chosen, models, base, run_ok=True)
        report["validation"] = _clean(val_block)
        budget.check("sau cham validation")                                                    # vuot tran => INCOMPLETE TRUOC khi khoa/mo test
        val_table.to_parquet(run_dir / f"h{h}_evaluation_validation.parquet", index=False)
        report["eval_lock_sha256"] = pl.write_eval_lock(run_dir, hd, cfg, chosen, models, val_block["ids_sha256"], baseline_fp, complete=True)
        report["budget"] = {"fits_run": budget.fits_run, "fits_reused": budget.fits_reused, "cumulative_fit_seconds": budget.cumulative_fit_seconds, "over_fit_cap": budget.over_fit,
                            "elapsed_seconds": float(budget.elapsed())}
        _status(run_dir, state="validation_done", claim=report["validation"]["claim_validation"]["class"]["class"])
        if stage == "all":
            _status(run_dir, state="test")
            budget.check("truoc test")
            test_block, _test_table = pl.score_test_stage(hd, cfg, run_dir, datasets_root, snapshot_dir, report["validation"], chosen, device)     # bang/khoi/receipt da COMMIT ben vung ben trong
            report["test"] = _clean(test_block)
            report["claim_final"] = report["test"]["claim_final"]
            budget.check("sau test")
        else:
            report["claim_final"] = {"nominee": chosen["nominee"]["candidate"], "class": report["validation"]["claim_validation"]["class"]}
        budget.check("truoc report/COMPLETE")
        report["env_drift"] = bool(drift)
        report["env_drift_detail"] = drift
        report["evidence_label"] = "test_mode_fixture_not_evidence" if cfg.get("test_mode") else "dev_exploratory" + ("+exploratory_env_drift" if drift else "")
        report["status"] = "complete"
        report["contract_complete"] = True
    except BaseException as exc:
        report["status"] = "INCOMPLETE" if isinstance(exc, pl.IncompleteRun) else "TECH_FAIL"
        report["contract_complete"] = False
        report["error"] = {"type": type(exc).__name__, "message": str(exc), "traceback": traceback.format_exc()}
        report["finished_at_utc"] = utc_now()
        atomic_write_json(run_dir / f"h{h}_report.json", _clean(report))
        _status(run_dir, state=report["status"], error=str(exc))
        write_complete(run_dir, [run_dir / f"h{h}_report.json"], extra={"semantic_status": report["status"], "identity": identity, "horizon": h})
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        return report
    report["finished_at_utc"] = utc_now()
    atomic_write_json(run_dir / f"h{h}_report.json", _clean(report))
    _status(run_dir, state="complete")                                                  # trang thai cuoi TRUOC COMPLETE (COMPLETE ghi sau cung)
    files = [p for p in sorted(run_dir.rglob("*")) if p.is_file() and not p.name.startswith("COMPLETE") and not p.name.endswith(".tmp")]
    write_complete(run_dir, files, extra={"semantic_status": "complete", "stage": STAGE_NAMES[stage], "identity": identity, "horizon": h, "claim_final": report["claim_final"]["class"]["class"],
                                          "eval_lock_sha256": report["eval_lock_sha256"]})
    return report
