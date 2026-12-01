"""Chien dich train-v4 (nhieu horizon trong MOT run): thu tu CV truoc -> FIXED sau (donor h3->h14), manifest `hgb_pure`, snapshot comparator (validation-only), journal ben vung.

Thuan (khong doc dataset_dir cho xac minh - driver lam viec do); nhan `samples_path`, `meta` da xac minh, `features`. Dung de test voi Parquet tong hop.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from training.runner import _dataset_summary
from training.v3_runtime import FitLedger

from .contract import MODE_RESEARCH_H7, TRAINING_VERSION_V4, donor_for
from .data import LazyHorizonData, primary_selection_info
from .journal import AuditRequired, Journal
from .locks import SplitAccess, canonical_json, sha256_bytes
from .runner import run_horizon_v4


def order_horizons(horizons: list[int], cfg: Mapping[str, Any]) -> list[int]:
    """Nhanh CV truoc (de co donor), nhanh FIXED sau (h14 sau h3)."""
    fixed = {int(h) for h in cfg["fixed_branch"]["horizons"]}
    return [h for h in sorted(horizons) if h not in fixed] + [h for h in sorted(horizons) if h in fixed]


def run_campaign(*, cfg: Mapping[str, Any], mode: str, horizons: list[int], samples_path: Path, features: list[str], meta: Mapping[str, Any], dataset_dir: Path,
                 out_dir: Path, device: str = "auto", env_status: Mapping[str, Any] | None = None, provenance: Mapping[str, Any] | None = None,
                 colab_manifest: Mapping[str, Any] | None = None, cache_root: Path | None = None, on_horizon: Callable[[int, Mapping[str, Any]], None] | None = None,
                 dataset_summary: Callable[[int], Mapping[str, Any]] | None = None, ledger_factory: Callable[[], FitLedger] | None = None,
                 journal: Journal | None = None) -> dict[str, Any]:
    out_dir = Path(out_dir)
    results: dict[int, Mapping[str, Any]] = {}
    started = time.time()
    for h in order_horizons([int(x) for x in horizons], cfg):
        state = journal.state(h) if journal is not None else "none"
        if state == "outcomes_opened":
            raise AuditRequired(f"h{h}: journal ghi nhan nhan TEST da duoc mo nhung chua hoan tat — DUNG de audit, khong tu cham lai (journal {journal.dir})")
        if state == "done":
            report = journal.restore(h, out_dir)
            report["_restored_from_journal"] = True
            results[h] = report
            if on_horizon is not None:
                on_horizon(h, report)
            continue
        fixed_h = h in [int(x) for x in cfg["fixed_branch"]["horizons"]]
        loader = LazyHorizonData(samples_path, h, cfg)
        access = SplitAccess(loader)
        donor = donor_for(h, cfg, results) if fixed_h else None
        summary = dict(dataset_summary(h)) if dataset_summary else dict(_dataset_summary(dict(meta), Path(dataset_dir), h))
        report = run_horizon_v4(
            access, features, h, cfg, mode=mode, out_dir=out_dir, device_request=device, donor=donor, env_status=env_status, dataset=summary,
            info=(lambda hh=h: primary_selection_info(samples_path, hh, cfg)), provenance=provenance, colab_manifest=colab_manifest,
            research=(mode == MODE_RESEARCH_H7 and h == 7), cache_dir=(Path(cache_root) / f"h{h}") if cache_root is not None else None,
            ledger=(ledger_factory() if ledger_factory else None), before_outcomes=((lambda hh=h: journal.open_outcomes(out_dir, hh)) if journal is not None else None))
        report["_disk_reads"] = [{"purpose": r["purpose"], "split": r["split"], "columns": list(r["columns"])} for r in loader.reads]
        report["_disk_reads_in_order"] = [r["split"] for r in loader.reads]
        results[h] = report
        if journal is not None:
            journal.complete(out_dir, h)
        if on_horizon is not None:
            on_horizon(h, report)
    manifest = hgb_pure_manifest(results, cfg, meta, out_dir)
    snapshot = comparator_snapshot(results, cfg, meta, out_dir)
    (out_dir / "hgb_pure_manifest.json").write_bytes(canonical_json(manifest))
    (out_dir / "comparator_snapshot.json").write_bytes(canonical_json(snapshot))
    return {"results": results, "hgb_pure_manifest": manifest, "comparator_snapshot": snapshot, "elapsed_seconds": round(time.time() - started, 1)}


def _receipt_entry(out_dir: Path, h: int, file_name: str, role: str, rel_dir: str) -> dict[str, Any] | None:
    path = out_dir / file_name
    if not path.is_file():
        return None
    receipt = json.loads(path.read_text(encoding="utf-8"))
    entry = next((e for e in receipt["roles"] if e["role"] == role), None)
    return {**entry, "path": f"{rel_dir}/h{int(h)}/{entry['file']}", "row_keys_sha256": receipt.get("row_keys_sha256"), "receipt_file": file_name} if entry else None


def hgb_pure_manifest(results: Mapping[int, Mapping[str, Any]], cfg: Mapping[str, Any], meta: Mapping[str, Any], out_dir: Path) -> dict[str, Any]:
    """Dinh danh HGB-L1 pure moi horizon (khoa RIENG voi champion tong): h1/h3 = winner scorer A cua ho hgb_l1 (matrix tree); h14 = `hgb_l1_fixed[h3]`. Ghim bang SHA khoa + receipt du doan
    (validation VA test) + danh sach feature + digest tham so/cau hinh (GPT 30 M2)."""
    horizons: dict[str, Any] = {}
    role = cfg["test_lock"]["hgb_pure_name"]
    for h, r in sorted(results.items()):
        pure = r.get("hgb_pure")
        entry: dict[str, Any] = {"horizon": int(h), "status": r.get("status"), "branch": r.get("branch"), "branch_mode": r.get("branch_mode"), "hgb_pure": pure,
                                 "tune_lock_sha256": (r.get("locks") or {}).get("tune_lock"), "eval_lock_sha256": (r.get("locks") or {}).get("eval_lock"),
                                 "test_lock_sha256": (r.get("locks") or {}).get("test_lock"), "config_sha256": r.get("config_sha256")}
        if pure is not None and r.get("status") == "ok":
            entry["val_pred_receipt_entry"] = _receipt_entry(out_dir, h, f"h{int(h)}_val_pred_receipt.json", role, cfg["test_lock"].get("val_artifact_dir", "val_pred"))
            entry["test_pred_receipt_entry"] = _receipt_entry(out_dir, h, f"h{int(h)}_test_pred_receipt.json", role, cfg["test_lock"]["artifact_dir"])
        horizons[str(h)] = entry
    return {"training_version": TRAINING_VERSION_V4, "config_sha256": cfg.get("config_sha256"), "dataset_name": meta.get("dataset_name"),
            "dataset_content_sha256": meta.get("samples_content_sha256"), "horizons": horizons,
            "note": "hgb_pure = HGB-L1 winner scorer A (h1/h3) hoac hgb_l1_fixed[donor h3] (h14); doc lap voi champion tong; du doan validation/test o val_pred|test_pred/h*/hgb_pure.parquet (receipt)"}


def comparator_snapshot(results: Mapping[int, Mapping[str, Any]], cfg: Mapping[str, Any], meta: Mapping[str, Any], out_dir: Path) -> dict[str, Any]:
    """Comparator VALIDATION-only theo CHINH SACH DA DANG KY: nhanh CV => `champion_A`/`champion_B` v3 (persistence-first + tie rule) lay tu EVAL-LOCK; nhanh FIXED => `hgb_pure`/pipeline.
    Khong dung `max` tren diem tho (GPT 30 M2). Thieu vai tro/horizon khong ok => `not_evaluable`. Khong chua nhan/diem TEST."""
    out: dict[str, Any] = {}
    for h, r in sorted(results.items()):
        if r.get("status") != "ok":
            out[str(h)] = {"status": "not_evaluable", "reason": r.get("reason") or r.get("status")}
            continue
        specs = r.get("role_specs") or {}
        locks = r.get("locks") or {}
        if r.get("branch") == "cv":
            champs = {arm: (r.get("champions") or {}).get(arm, {}).get("winner") for arm in ("A", "B")}
            roles = {f"champion_{a}": {"model": c, "validation": (r["comparator_scores_validation_only"].get(c) if c and c != "persistence" else {"lift_vnd": 0.0, "lift_log": 0.0})} for a, c in champs.items()}
            policy = "champion_A (scorer A, persistence-first, tie_atol, thu tu pool) va champion_B (scorer B); roles tren validation, khoa o EVAL-LOCK"
        else:
            champs = None
            roles = {role: {"model": spec.get("model"), "validation": r["comparator_scores_validation_only"].get(spec.get("model")) if spec.get("model") else {"lift_vnd": 0.0, "lift_log": 0.0}}
                     for role, spec in specs.items() if role in ("persistence", cfg["test_lock"]["hgb_pure_name"]) or role.startswith("pipeline:")}
            policy = "FIXED: khong champion; vai tro persistence / hgb_pure / pipeline"
        missing = [role for role, v in roles.items() if v["validation"] is None]
        out[str(h)] = {"status": "ok" if not missing else "not_evaluable", "missing_roles": missing, "branch": r.get("branch"), "comparator_policy": policy, "roles": roles,
                       "champions_validation": champs, "scores_validation_only": r.get("comparator_scores_validation_only"), "eval_lock_sha256": locks.get("eval_lock"),
                       "test_lock_sha256": locks.get("test_lock"), "tune_lock_sha256": locks.get("tune_lock"), "val_pred_receipt_sha256": r.get("val_pred_receipt_sha256"),
                       "test_roles": list(r.get("test_lock_roles") or [])}
    return {"training_version": TRAINING_VERSION_V4, "config_sha256": cfg.get("config_sha256"), "dataset_name": meta.get("dataset_name"), "horizons": out,
            "note": "VALIDATION-only; khong chua nhan/diem TEST. Thieu mo hinh => not_evaluable, khong thay the comparator khac."}


def campaign_digest(campaign: Mapping[str, Any]) -> str:
    return sha256_bytes(canonical_json({"hgb_pure_manifest": campaign["hgb_pure_manifest"], "comparator_snapshot": campaign["comparator_snapshot"]}))
