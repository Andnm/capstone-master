"""MOT horizon cua DL v2 (PLAN-LOCK r1; GPT 50): TRAIN (CV, chon) -> TUNE-LOCK -> validation (+ comparator upstream sau lock) -> EVAL-LOCK -> test_keys -> test_lock -> du doan TEST (tu checkpoint DA LUU)
-> SEAL -> parity/hop le upstream (khong nhan) -> journal marker -> nhan MOT LAN -> cham TU ARTIFACT. `h14` = nhanh FIXED (donor nominee h3, 3 seed + mlp_l2; khong CV/chon).

Bat bien: validation chi doc SAU TUNE-LOCK; nhan/feature test chi SAU lock tuong ung; noi dung upstream validation sau TUNE-LOCK, test sau SEAL; artifact du doan niem phong duoc nap + xac minh TRUOC marker;
loi sau marker => report failed + `outcomes_open_attempted` (CLI giu AUDIT). Moi so/CI/claim tinh tu mang da khoa. Tran thoi gian: fit 600 s (cuong che monotonic) + tran mem horizon (INCOMPLETE, khong lay best tam).
"""
from __future__ import annotations

import hashlib
import json
import shutil
import time
from pathlib import Path
from typing import Any, Callable, Mapping

import numpy as np
import pandas as pd
import torch

from family_common.upstream_pin import write_pin
from reg_v4.locks import KEY_COLUMNS, LockError, SplitAccess, read_test_prediction, row_key_hash, write_lock, write_test_prediction
from reg_v4.runner import _stable, _write_json
from training.v3_contract import feature_list_sha256

from . import PROTOCOL_ID, __version__, claims, metrics, pipeline as pl
from .artifact import PREPROCESS_FILE, WEIGHTS_FILE, UnitStore
from .common import DLFailed, DLInvalid, sha256_json
from .config import candidate_by_id, candidate_table, cv_pin, static_pin
from .data import HorizonData, extend_validation, prepare_test, prepare_train
from .features import vocab
from .ids import ids_sha256
from .upstream import CONFIRM_ROLE, REFERENCE_ROLE, UpstreamError, UpstreamHorizon

CLAIM_CEILING = {"cv": "C3_if_confirmed", "fixed": "fixed_not_tuned"}


class DLRunFailed(DLFailed):
    """Loi ky thuat/hop dong trong mot horizon => report `failed` (khong gan lop C)."""


def _safe(name: str) -> str:
    return name.replace(":", "__")


def _clean(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _clean(v) for k, v in obj.items() if not str(k).startswith("_")}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if isinstance(obj, np.generic):
        return obj.item()
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    return obj


def check_oracle(cfg: Mapping[str, Any], h: int, hd: HorizonData, folds: list[pl.FoldSpec] | None) -> None:
    exp = cfg["oracle"].get(str(int(h)))
    if not exp:
        return
    if len(hd.train_idx) != int(exp["train_rows"]):
        raise DLRunFailed(f"h{h}: TRAIN {len(hd.train_idx)} hang != oracle khoa {exp['train_rows']}")
    if folds is not None:
        got = [[int(len(f.fit_idx)), int(len(f.score_idx)), int(f.primary.sum())] for f in folds]
        if got != [list(map(int, r)) for r in exp["folds"]] or sum(r[2] for r in got) != int(exp["oof_eligible"]):
            raise DLRunFailed(f"h{h}: bang fold {got} != oracle khoa {exp['folds']} (tong eligible {exp['oof_eligible']})")
    else:
        if int(hd.frame["hotel_id"].nunique()) != int(exp["hotels"]) or int(hd.frame["vn_observation_date"].nunique()) != int(exp["anchor_days"]):
            raise DLRunFailed(f"h{h}: TRAIN {hd.frame['hotel_id'].nunique()} hotel/{hd.frame['vn_observation_date'].nunique()} ngay != oracle {exp['hotels']}/{exp['anchor_days']}")


def publish_units(store: UnitStore, out_dir: Path, h: int, models: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    """Chep weights.pt + preprocess.json cua cac mo hinh DANG KY (refit toan TRAIN) tu kho don vi (Drive) vao thu muc run: run tu du de xac minh/du doan TEST; tra {duong_dan_tuong_doi: sha}."""
    shas: dict[str, str] = {}
    for name, m in models.items():
        for seed in sorted(m["prices"]):
            src = store.unit_dir(h, name, "full", seed)
            dst = out_dir / "units" / f"h{h}" / name / "full" / f"seed{seed}"
            dst.mkdir(parents=True, exist_ok=True)
            for fname in (WEIGHTS_FILE, PREPROCESS_FILE):
                shutil.copy2(src / fname, dst / fname)
                shas[f"units/h{h}/{name}/full/seed{seed}/{fname}"] = store.file_sha(h, name, "full", seed, fname)
    return shas


def restore_registered_units(out_dir: Path | str, h: int, units_root: Path | str) -> dict[str, str]:
    """Sau `journal.restore` (chi khoi phuc `h{h}_*.json` + `val_pred/` + `test_pred/`): chep lai checkpoint DA DANG KY (weights.pt/preprocess.json) tu kho don vi ben vung (Drive) vao thu muc run,
    kiem SHA == SHA da khoa trong EVAL-LOCK. Thieu/sai => DLFailed (run khoi phuc khong day du; khong tu tao lai). Bang danh gia hang (`*_evaluation_*.parquet`) KHONG duoc journal giu: so lieu nam trong report."""
    out_dir, units_root = Path(out_dir), Path(units_root)
    el = json.loads((out_dir / f"h{int(h)}_eval_lock.json").read_text(encoding="utf-8"))
    shas: dict[str, str] = {}
    for name, spec in (el.get("registered_models") or {}).items():
        for rel, want in (spec.get("checkpoints") or {}).items():
            src, dst = units_root / rel, out_dir / rel
            if not src.is_file():
                raise DLFailed(f"h{h}: khong khoi phuc duoc checkpoint {rel}: thieu trong kho don vi {units_root}")
            if hashlib.sha256(src.read_bytes()).hexdigest() != want:
                raise DLFailed(f"h{h}: checkpoint {rel} trong kho don vi khac SHA da khoa o EVAL-LOCK")
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            shas[rel] = want
    return shas


def _roles_from_prices(prices: Mapping[str, Mapping[int, np.ndarray]]) -> dict[str, np.ndarray]:
    """Vai tro du doan: `ens:<mo hinh>` (trung binh GIA ba seed) va `seed<k>:<mo hinh>`."""
    roles: dict[str, np.ndarray] = {}
    for name, per_seed in prices.items():
        roles[f"ens:{name}"] = pl.ensemble_price(dict(per_seed))
        for s in sorted(per_seed):
            roles[f"seed{s}:{name}"] = np.asarray(per_seed[s], float)
    return roles


def _write_roles(dir_: Path, keys: pd.DataFrame, roles: Mapping[str, np.ndarray]) -> list[dict[str, Any]]:
    return [write_test_prediction(dir_, r, keys, p) for r, p in sorted(roles.items())]


def _keys(frame: pd.DataFrame) -> pd.DataFrame:
    return frame[[c for c in KEY_COLUMNS if c in frame.columns]].reset_index(drop=True)


def _comparators(up: UpstreamHorizon | None, phase: str, keys: pd.DataFrame, cur: np.ndarray, state: dict[str, Any]) -> dict[str, np.ndarray] | None:
    """{persistence, hgb_pure, champion_A} (champion_A = hgb_pure khi khong co vai tro nay: nhanh FIXED) hoac None neu upstream khong dung duoc (comparator not_evaluable)."""
    if up is None:
        return None
    try:
        hgb = up.prices(phase, CONFIRM_ROLE, keys)
        ref = up.prices(phase, REFERENCE_ROLE, keys) if REFERENCE_ROLE in up.roles else hgb
    except UpstreamError as exc:
        state["upstream_error"] = str(exc)[:300]
        return None
    state["reference_is_hgb_pure_fallback"] = REFERENCE_ROLE not in up.roles
    return {"persistence": np.asarray(cur, float), "hgb_pure": hgb, "champion_A": ref}


def run_horizon_dl(access: SplitAccess, samples_path: Path | str, features: list[str], h: int, cfg: Mapping[str, Any], up: UpstreamHorizon | None, out_dir: Path | str, units_root: Path | str,
                   device: torch.device, *, samples_id: str, code_sha: str, env_fp: str, donor: Mapping[str, Any] | None = None, before_outcomes: Callable[[], None] | None = None,
                   clock: Callable[[], float] = time.monotonic, fit_clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    started = time.time()
    h, out_dir = int(h), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    branch = "fixed" if h in [int(x) for x in cfg["horizons"]["fixed"]] else "cv"
    report: dict[str, Any] = {"protocol": PROTOCOL_ID, "version": __version__, "horizon": h, "branch": branch, "config_sha256": cfg["config_sha256"], "code_sha256": code_sha,
                              "env_fingerprint": env_fp, "claim_ceiling": CLAIM_CEILING[branch], "locks": {}, "status": "running", "test": {"opened": False, "outcomes_open_attempted": False},
                              "features": {"sha256": feature_list_sha256(features), "n": len(features)},
                              "upstream": ({"pin_sha256": up.pin_sha256, "contract_complete": up.contract_complete, "roles": list(up.roles), "run_dir_name": up.run_dir.name} if up is not None
                                           else {"available": False})}
    if up is not None:
        write_pin(out_dir, h, up.pin)                                                       # pin provenance upstream => journal ghi SHA vao marker (erratum 1)
    budget = pl.Budget(float(cfg["budget"]["soft_cap_seconds_per_horizon"][str(h)]), float(cfg["budget"]["fit_seconds_cap"]), clock=clock)
    store = UnitStore(units_root)
    try:
        return _run(access, Path(samples_path), features, h, branch, cfg, up, out_dir, store, device, samples_id, code_sha, env_fp, donor, before_outcomes, budget, fit_clock, report, started)
    except pl.IncompleteRun as exc:
        report.update(status="incomplete", reason=f"{type(exc).__name__}: {exc}"[:500], contract_complete=False)
    except DLFailed as exc:
        report.update(status="failed", reason=f"{type(exc).__name__}: {exc}"[:500], contract_complete=False)
    except (LockError, UpstreamError) as exc:
        report.update(status="failed", reason=f"{type(exc).__name__}: {exc}"[:500], contract_complete=False)
    report["budget"] = _budget_report(budget)
    report["elapsed_seconds"] = round(time.time() - started, 1)
    _write_json(out_dir, f"h{h}_report.json", _clean(report))
    return report


def _budget_report(budget: pl.Budget) -> dict[str, Any]:
    return {"fits_run": budget.fits_run, "fits_reused": budget.fits_reused, "cumulative_fit_seconds": round(budget.cumulative_fit_seconds, 3), "over_fit_cap": budget.over_fit,
            "elapsed_seconds": round(float(budget.elapsed()), 3)}


def _run(access, samples_path, features, h, branch, cfg, up, out_dir, store, device, samples_id, code_sha, env_fp, donor, before_outcomes, budget, fit_clock, report, started):
    seeds = list(cfg["seeds"])
    # ======================= Giai doan 1: CHI TRAIN =======================
    hd = prepare_train(access, samples_path, cfg, h, samples_id=samples_id, features=features)
    report["train"] = {"n": int(len(hd.train_idx)), "context_cutoff": hd.audit["context_cutoff"], "windows": hd.audit["windows"], "train_digest": hd.audit["train_digest"],
                       "static_dim": len(hd.parts.names), "n_hotels": hd.audit["n_hotels_train"], "n_anchor_days": hd.audit["n_anchor_days"]}
    chosen: dict[str, Any] | None = None
    folds: list[pl.FoldSpec] | None = None
    if branch == "cv":
        folds, oof = pl.run_cv(hd, cfg, store, device, budget, code_sha, env_fp)
        check_oracle(cfg, h, hd, folds)
        cands = candidate_table(cfg)
        oof_scores = pl.score_oof(hd, cfg, folds, oof, cands, len(hd.parts.names))
        chosen = pl.choose(cfg, oof_scores)
        report["cv"] = {"folds": [{"fold": f.fold, "n_fit": int(len(f.fit_idx)), "n_score": int(len(f.score_idx)), "n_primary": int(f.primary.sum())} for f in folds], "oof": oof_scores,
                        "chosen": chosen}
        nominee_id = chosen["nominee"]["candidate"]
        tune_payload = {"horizon": h, "protocol": PROTOCOL_ID, "branch": "cv", "config_sha256": cfg["config_sha256"], "code_sha256": code_sha, "upstream_pin_sha256": getattr(up, "pin_sha256", None),
                        "features_sha256": feature_list_sha256(features), "static_dim": len(hd.parts.names), "train_digest": hd.audit["train_digest"],
                        "ids_sha256": ids_sha256(list(hd.ids)), "fold_table": report["cv"]["folds"], "oof_ids_sha256": oof_scores["ids_sha256"], "oof_scores": oof_scores["scores"],
                        "persistence_oof_mae": oof_scores["persistence_mae"], "finalists": chosen["finalists"], "nominee": chosen["nominee"], "sequence_nominee": chosen["sequence_nominee"],
                        "donor": {"candidate": nominee_id, "mlp_static_finalist": chosen["finalists"]["mlp_static"]["candidate"], "family": chosen["nominee"].get("family")}}
    else:
        check_oracle(cfg, h, hd, None)
        if donor is None:
            report.update(status="not_evaluated", reason="donor_h3_unavailable", contract_complete=False, elapsed_seconds=round(time.time() - started, 1))
            _write_json(out_dir, f"h{h}_report.json", _clean(report))
            return report
        nominee_id = f"dl_fixed__{donor['candidate']}"
        tune_payload = {"horizon": h, "protocol": PROTOCOL_ID, "branch": "fixed", "config_sha256": cfg["config_sha256"], "code_sha256": code_sha, "upstream_pin_sha256": getattr(up, "pin_sha256", None),
                        "features_sha256": feature_list_sha256(features), "static_dim": len(hd.parts.names), "train_digest": hd.audit["train_digest"], "ids_sha256": ids_sha256(list(hd.ids)),
                        "pipeline": nominee_id, "donor": {k: donor[k] for k in ("candidate", "mlp_static_finalist", "source_horizon", "source_tune_lock_sha256") if k in donor}}
    budget.check("truoc TUNE-LOCK")
    report["locks"]["tune_lock"] = access.advance("tune_locked", "tune_lock", _stable(_clean(tune_payload)), out_dir / f"h{h}_tune_lock.json")
    if branch == "cv":
        report["donor"] = tune_payload["donor"]

    # ======================= Giai doan 2: validation (SAU TUNE-LOCK) =======================
    hd = extend_validation(hd, access, samples_path, cfg)
    report["validation_data"] = {"n": int(len(hd.val_idx)), "context_cutoff": hd.audit["validation_context_cutoff"], "windows": hd.audit["validation_windows"], "train_digest_stable": True}
    if branch == "cv":
        models = pl.refit_models(hd, cfg, store, device, budget, code_sha, env_fp, chosen, seeds=seeds)
    else:
        models = _refit_fixed(hd, cfg, store, device, budget, code_sha, env_fp, donor, nominee_id, seeds, fit_clock)
    if budget.over_fit:
        raise pl.BudgetExceeded(f"don vi fit vuot tran {cfg['budget']['fit_seconds_cap']}s: {[o['unit'] for o in budget.over_fit]} (INCOMPLETE; khong khoa EVAL-LOCK, khong cham test)")
    budget.check("sau refit")
    checkpoints = publish_units(store, out_dir, h, models)
    for name, m in models.items():
        m["checkpoints"] = {k: v for k, v in checkpoints.items() if k.startswith(f"units/h{h}/{name}/")}
    report["reload_parity"] = pl.verify_reload_parity(hd, cfg, out_dir, models, device)
    budget.check("sau reload-parity")
    val_keys = _keys(hd.frame.iloc[hd.val_idx])
    cur_v, y_v = hd.current[hd.val_idx], hd.y[hd.val_idx]
    cmp_state: dict[str, Any] = {}
    base_v = _comparators(up, "validation", val_keys, cur_v, cmp_state)
    prices_v = {name: {int(s): p for s, p in m["prices"].items()} for name, m in models.items()}
    meta = {name: {k: m[k] for k in ("kind", "candidate", "loss")} for name, m in models.items()}
    if base_v is None:
        base_v = {"persistence": cur_v}                                                           # KHONG thay the HGB bang persistence: chi so voi persistence, so HGB = not_evaluable (null)
        report["validation_comparator"] = {"evaluable": False, **cmp_state}
    else:
        report["validation_comparator"] = {"evaluable": True, **cmp_state}
    val_block, val_table = pl.evaluate_models(cfg, ids=hd.ids[hd.val_idx], dates=hd.obs_date[hd.val_idx], hotels=hd.hotels[hd.val_idx], modes=hd.modes[hd.val_idx], cur=cur_v, y=y_v,
                                              base=base_v, prices=prices_v, meta=meta, chosen=chosen)
    if cmp_state.get("reference_is_hgb_pure_fallback") and report["validation_comparator"]["evaluable"]:
        val_block["baselines"]["champion_A"]["alias_of"] = CONFIRM_ROLE                         # nhanh FIXED: tham chieu phu = hgb_pure theo hop dong (alias duoc phep, khac thieu upstream)
    contract_ok = bool(up.contract_complete if up is not None else False)                       # upstream contract_complete=false => tran C1 (khong phai loi ky thuat cua DL)
    run_ok = True                                                                              # G_run: DL toi duoc buoc cham validation ma khong loi ky thuat/INCOMPLETE
    val_claim = _validation_claim(cfg, val_block, nominee_id, branch, run_ok=run_ok, comparator_ok=report["validation_comparator"]["evaluable"], contract_ok=contract_ok)
    val_block["claim_validation"] = val_claim
    report["validation"] = _clean(val_block)
    budget.check("sau cham validation")
    val_roles = _roles_from_prices(prices_v)
    val_receipt = {"horizon": h, "roles": _write_roles(out_dir / "val_pred" / f"h{h}", val_keys, val_roles), "row_keys_sha256": row_key_hash(val_keys), "n_rows": int(len(val_keys))}
    val_receipt_sha = write_lock(out_dir / f"h{h}_val_pred_receipt.json", val_receipt)
    val_table.to_parquet(out_dir / f"h{h}_evaluation_validation.parquet", index=False)
    registered = {name: {"kind": m["kind"], "candidate": m["candidate"], "loss": m["loss"], "drop_history_derived": m["drop_history_derived"], "checkpoints": m["checkpoints"]} for name, m in models.items()}
    eval_payload = {"horizon": h, "protocol": PROTOCOL_ID, "branch": branch, "class": val_claim["class"], "nominee": nominee_id, "registered_models": registered,
                    "sequence_nominee": (chosen or {}).get("sequence_nominee", {}).get("candidate"), "tune_lock_sha256": report["locks"]["tune_lock"],
                    "upstream_pin_sha256": getattr(up, "pin_sha256", None), "val_pred_receipt_sha256": val_receipt_sha, "val_row_keys_sha256": val_receipt["row_keys_sha256"],
                    "comparator_evaluable": report["validation_comparator"]["evaluable"], "validation_ids_sha256": val_block["ids_sha256"], "seeds": seeds,
                    "comparators": {"confirm": CONFIRM_ROLE, "reference": REFERENCE_ROLE, "baseline": "persistence", "upstream_roles_pinned": sorted(getattr(up, "roles", []))}}
    report["locks"]["eval_lock"] = access.advance("eval_locked", "eval_lock", _stable(_clean(eval_payload)), out_dir / f"h{h}_eval_lock.json")
    report["val_pred_receipt_sha256"] = val_receipt_sha
    report["budget"] = _budget_report(budget)

    # ======================= Giai doan 3: TEST (mot lan) =======================
    budget.check("truoc test")
    te_keys = access.test_keys()
    pred_rel = f"test_pred/h{h}"
    test_roles_models = sorted(models)
    test_payload = {"horizon": h, "models": test_roles_models, "row_keys_sha256": row_key_hash(te_keys), "n_rows": int(len(te_keys)), "eval_lock_sha256": report["locks"]["eval_lock"],
                    "tune_lock_sha256": report["locks"]["tune_lock"], "upstream_pin_sha256": getattr(up, "pin_sha256", None), "pred_dir": pred_rel}
    report["locks"]["test_lock"] = access.advance("test_locked", "test_lock", _stable(_clean(test_payload)), out_dir / f"h{h}_test_lock.json")
    te = prepare_test(hd, access, samples_path, cfg)
    if row_key_hash(_keys(te.frame)) != row_key_hash(te_keys):
        raise DLRunFailed(f"h{h}: tap hang feature TEST khac khoa da khoa")
    te_prices: dict[str, dict[int, np.ndarray]] = {}
    for name, spec in registered.items():
        te_prices[name] = pl._predict_from_stored(hd, cfg, out_dir, name, spec, pl.parts_slice(te.parts, te.val_idx), te.windows, te.current, device, seeds)
    test_keys_aligned = _keys(te.frame)
    te_roles = _roles_from_prices(te_prices)
    receipts = _write_roles(out_dir / pred_rel, test_keys_aligned, te_roles)
    receipt = {"horizon": h, "roles": receipts, "row_keys_sha256": row_key_hash(te_keys), "test_lock_sha256": report["locks"]["test_lock"]}
    receipt_sha = write_lock(out_dir / f"h{h}_test_pred_receipt.json", receipt)
    access.seal_predictions(receipt_sha)
    report["test_pred_receipt_sha256"] = receipt_sha
    try:                                                                                    # nap + xac minh MOI artifact niem phong TRUOC marker (hong => 0 lan mo nhan)
        scored_roles = {r: read_test_prediction(out_dir / pred_rel, r, test_keys_aligned, receipt) for r in te_roles}
    except (LockError, OSError, ValueError, KeyError) as exc:
        raise DLRunFailed(f"h{h}: artifact du doan TEST da niem phong khong doc/xac minh duoc truoc khi mo nhan: {type(exc).__name__}: {exc}"[:400]) from exc
    scored_prices = {name: {int(s): scored_roles[f"seed{s}:{name}"] for s in seeds} for name in registered}
    cmp_state_t: dict[str, Any] = {}
    base_t = _comparators(up, "test", test_keys_aligned, te.current, cmp_state_t)                  # noi dung upstream test: SAU seal, TRUOC nhan
    report["test_comparator"] = {"evaluable": base_t is not None, **cmp_state_t}
    report["test"] = {"opened": False, "outcomes_open_attempted": False}
    if before_outcomes is not None:
        before_outcomes()                                                                   # journal: check pin + dong bo + marker doc quyen TRUOC khi mo nhan
    report["test"]["outcomes_open_attempted"] = True
    te_out = access.test_outcomes()
    te_out = te_out.assign(**{c: te_out[c].astype(str) for c in KEY_COLUMNS if c in te_out.columns})
    aligned = test_keys_aligned.astype(str).merge(te_out[[c for c in KEY_COLUMNS if c in te_out.columns] + ["y_true"]], on=[c for c in KEY_COLUMNS if c in te_out.columns], how="left", validate="one_to_one")
    y_t = aligned["y_true"].to_numpy(float)
    if not (np.isfinite(y_t).all() and (y_t > 0).all()):
        raise DLRunFailed(f"h{h}: nhan TEST khong huu han/khong duong sau khi ghep khoa")
    cur_t = te.current
    if base_t is None:
        base_t = {"persistence": cur_t}
    ens_t = {name: {int(s): scored_prices[name][int(s)] for s in seeds} for name in scored_prices}
    test_block, test_table = pl.evaluate_models(cfg, ids=te.ids, dates=te.obs_date, hotels=te.hotels, modes=te.modes, cur=cur_t, y=y_t, base=base_t, prices=ens_t, meta=meta, chosen=chosen)
    test_block["n_anchors"] = int(len(te.ids))
    if cmp_state_t.get("reference_is_hgb_pure_fallback") and report["test_comparator"]["evaluable"]:
        test_block["baselines"]["champion_A"]["alias_of"] = CONFIRM_ROLE
    claim_final = _final_claim(cfg, val_claim, test_block, nominee_id, branch, comparator_ok=report["test_comparator"]["evaluable"], contract_complete=contract_ok)
    test_block["claim_final"] = claim_final
    report["test"] = {**_clean(test_block), "opened": True, "outcomes_open_attempted": True, "scored_from": "test_pred artifacts"}
    test_table.to_parquet(out_dir / f"h{h}_evaluation_test.parquet", index=False)
    report["claims"] = {"claim_level": claim_final["class"], "claim_ceiling": CLAIM_CEILING[branch], "claim_ready": False, "validation_class": val_claim["class"]}
    report["fits"] = {"run": budget.fits_run, "reused": budget.fits_reused, "expected": int(cfg["budget"]["fit_counts"][str(h)])}
    issues = []
    if budget.fits_run + budget.fits_reused != int(cfg["budget"]["fit_counts"][str(h)]):
        issues.append("fit_count_mismatch")
    if not (contract_ok and report["validation_comparator"]["evaluable"] and report["test_comparator"]["evaluable"]):
        issues.append("upstream_or_comparator_not_complete")
    report["contract_issues"] = issues
    report["contract_complete"] = not issues
    report["budget"] = _budget_report(budget)
    report["rows"] = {"train": int(len(hd.train_idx)), "validation": int(len(hd.val_idx)), "test": int(len(te.ids))}
    report["vocab_sha256"] = vocab(hd.parts.ratio_block)["sha256"]
    report["status"] = "ok"
    report["elapsed_seconds"] = round(time.time() - started, 1)
    _write_json(out_dir, f"h{h}_report.json", _clean(report))
    return report


def _refit_fixed(hd: HorizonData, cfg, store: UnitStore, device, budget, code_sha: str, env_fp: str, donor: Mapping[str, Any], nominee_id: str, seeds: list[int], fit_clock) -> dict[str, dict[str, Any]]:
    """h14 FIXED: refit DUNG ho/capacity/epochs cua donor (khong mang trong so/so chieu input), 3 seed, tren TRAIN h14 + control `mlp_l2` (finalist mlp_static cua h3, MSE tren z), 3 seed."""
    models: dict[str, dict[str, Any]] = {}

    def run(name: str, cand: dict[str, Any], loss: str, kind: str) -> None:
        prices, ckpts = {}, {}
        for seed in seeds:
            price, _ = pl.fit_unit(hd, cfg, cand, kind="full", fold="full", seed=seed, fit_idx=hd.train_idx, score_idx=hd.val_idx, store=store, device=device, budget=budget, code_sha=code_sha,
                                   env_fp=env_fp, loss=loss, drop=False, label=name, fit_clock=fit_clock)
            prices[seed] = price
            base_rel = f"units/h{hd.horizon}/{name}/full/seed{seed}"
            ckpts[f"{base_rel}/{WEIGHTS_FILE}"] = store.file_sha(hd.horizon, name, "full", seed, WEIGHTS_FILE)
            ckpts[f"{base_rel}/{PREPROCESS_FILE}"] = store.file_sha(hd.horizon, name, "full", seed, PREPROCESS_FILE)
        models[name] = {"kind": kind, "candidate": cand["id"], "loss": loss, "drop_history_derived": False, "prices": prices, "checkpoints": ckpts}

    run(nominee_id, candidate_by_id(cfg, donor["candidate"]), "l1_z", "nn_fixed")
    run("mlp_l2", candidate_by_id(cfg, donor["mlp_static_finalist"]), "mse_z", "control_l2")
    return models


def _validation_claim(cfg, block: dict[str, Any], nominee_id: str, branch: str, *, run_ok: bool, comparator_ok: bool, contract_ok: bool = True) -> dict[str, Any]:
    """Cong claim validation cho nominee toan cuc (nhanh CV) hoac mo ta (FIXED => `fixed_not_tuned`). Comparator khong dung duoc => `C1` voi ly do `comparator_not_evaluable` (khong thay the)."""
    nm = block["models"][nominee_id]
    if branch == "fixed":
        return {"nominee": nominee_id, "class": "fixed_not_tuned", "stage": "final", "reasons": [] if comparator_ok else ["comparator_not_evaluable"], "gate": None}
    ev = cfg["evaluation"]
    # G_pers (NN vs persistence) luon duoc cham, ke ca khi comparator HGB vang: C0 neu G_pers sai; C1 chi la TRAN khi G_pers dat nhung khong co HGB de xac nhan (PLAN-LOCK §4; GPT 58 M2)
    gate = claims.validation_gate(mae_nn=nm["ensemble"]["mae_vnd"], mae_hgb=(block["baselines"]["hgb_pure"]["mae_vnd"] if comparator_ok else None),
                                  mae_pers=block["baselines"]["persistence"]["mae_vnd"], delta_pers_ci=nm["vs_persistence"], delta_hgb_ci=(nm["vs_hgb"] if comparator_ok else None),
                                  seed_maes=list(nm["per_seed_mae"].values()), run_ok=run_ok, margin=float(ev["margin_vs_hgb"]), expected_n_seeds=len(cfg["seeds"]))
    cls = claims.classify_validation(tech_status="ok" if run_ok else "TECH_FAIL", gate=gate)
    if not comparator_ok and cls["class"] == "C1":
        cls = {"class": "C1", "stage": "final", "reasons": ["comparator_not_evaluable"]}                                              # G_pers dat, thieu HGB => tran C1 (ly do duy nhat)
    if cls["class"] == "validation_gate_met" and not contract_ok:                                  # upstream contract_complete=false => tran C1 (ghi ly do), khong cho C2/C3
        cls = {"class": "C1", "stage": "final", "reasons": ["upstream_contract_incomplete"]}
    return {"nominee": nominee_id, "gate": gate, **cls}


def _final_claim(cfg, val_claim: dict[str, Any], test_block: dict[str, Any], nominee_id: str, branch: str, *, comparator_ok: bool, contract_complete: bool) -> dict[str, Any]:
    nm = test_block["models"][nominee_id]
    if branch == "fixed":
        return {"nominee": nominee_id, "class": "fixed_not_tuned", "stage": "final", "reasons": [] if comparator_ok else ["comparator_not_evaluable"]}
    if val_claim["class"] != "validation_gate_met":                                                  # C0/C1/TECH_FAIL... giu nguyen (khong nang/ha chi vi test)
        return {"nominee": nominee_id, **{k: v for k, v in val_claim.items() if k not in ("nominee", "gate")}}
    if not comparator_ok:
        return {"nominee": nominee_id, "class": "C1", "stage": "final", "reasons": ["comparator_not_evaluable_test"]}
    mae_nn, mae_hgb = nm["ensemble"]["mae_vnd"], test_block["baselines"]["hgb_pure"]["mae_vnd"]
    gain = (1.0 - mae_nn / mae_hgb) if mae_hgb and np.isfinite(mae_hgb) and mae_hgb > 0 else None
    out = claims.finalize_after_test_v2(val_claim, gain_vs_hgb=gain, delta_ci=nm["vs_hgb"], delta_point=nm["vs_hgb"].get("observed"), margin=float(cfg["evaluation"]["margin_vs_hgb"]),
                                        holdout_valid=True, contract_complete=contract_complete)
    return {"nominee": nominee_id, "gain_vs_hgb": gain, **out}
