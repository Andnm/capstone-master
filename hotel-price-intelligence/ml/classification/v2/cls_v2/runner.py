"""MOT horizon cua classification v2 (CLS-PROTO-v2; PLAN-LOCK r1 + GPT 48): TRAIN (CV purged, 22 ung vien) -> TUNE-LOCK -> validation (finalist, champion, panel, gate, A1/A2) -> EVAL-LOCK ->
TEST: test_keys -> test_lock -> test_features -> du doan xac suat (artifact) -> NIEM PHONG -> noi dung panel upstream (sau seal) -> [journal marker] -> nhan MOT LAN -> cham TU ARTIFACT.

h1/h3 = nhanh CV; h14 = FIXED (donor h3 chon bang OOF TRAIN, refit mot lan tren TRAIN h14, KHONG champion/A1/A2, nhan `fixed_not_tuned`).
Bat bien: nhan test chi mo sau seal, mot lan; khong doc noi dung validation upstream truoc TUNE-LOCK; nhan luon tinh lai (y-c)/c strict va doi chieu nhan luu.
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Any, Callable, Mapping

import numpy as np
import pandas as pd

from family_common.upstream_pin import write_pin
from reg_v4.locks import LockError, SplitAccess, aligned_to, row_key_hash, write_lock
from reg_v4.runner import _stable, _write_json
from training.cv import PurgedExpandingWindowSplit
from training.v3_contract import feature_list_sha256, stable_sort

from . import metrics as M
from .artifacts import read_proba, write_proba
from .bootstrap import paired_bootstrap_delta
from .candidates import Candidate, probe_device, sample_candidates, verify_candidate_set
from .config import canonical_sha256, cap_for
from .data import check_and_encode_labels
from .decision import classify_claim, delta_gate
from .features import feature_sets, prepare_frame
from .labels import LABELS, assert_all_classes
from .panel import C0_ID, C1_ID, UpstreamPanel, momentum_class, pick_comparator
from .selection import FreezeError, _pick, choose_champion, fit_on_train, freeze_record, predict_frame, run_cv, select_finalists, verify_freeze

PROTOCOL = "CLS-PROTO-v2"
FIXED_PREFIX = "cls_fixed:"


class ClsFailed(RuntimeError):
    """Loi ky thuat lam horizon FAILED (khong gan C0)."""


def _digest(*arrays: Any) -> str:
    h = hashlib.sha256()
    for a in arrays:
        arr = np.ascontiguousarray(np.asarray(a))
        h.update(str(arr.dtype).encode() + str(arr.shape).encode())
        h.update(arr.tobytes() if arr.dtype != object else "|".join(map(str, arr.tolist())).encode("utf-8"))
    return h.hexdigest()


def make_cls_folds(tr: pd.DataFrame, h: int, cfg: Mapping[str, Any]) -> list[tuple[np.ndarray, np.ndarray]]:
    """CV mo rong cua so co purge (gap = h); quan the cham = hotel co trong phan fit cua CHINH fold (primary)."""
    splitter = PurgedExpandingWindowSplit(int(cfg["cv"]["n_splits"][str(int(h))]), gap_days=int(h), min_train_days=int(cfg["cv"]["min_train_days"]))
    hotels = tr["hotel_id"].to_numpy()
    out = []
    for fit, score in splitter.split(tr["vn_observation_date"]):
        fit, score = np.asarray(fit), np.asarray(score)
        seen = set(hotels[fit].tolist())
        mask = np.fromiter((x in seen for x in hotels[score].tolist()), dtype=bool, count=len(score))
        out.append((fit, score[mask]))
    return out


def _check_oracle(cfg: Mapping[str, Any], h: int, tr: pd.DataFrame, y: np.ndarray, folds: list | None) -> None:
    exp = (cfg.get("oracle") or {}).get(str(h))
    if not exp:
        return
    counts = np.bincount(y, minlength=3).tolist()
    if len(tr) != int(exp["train_rows"]) or counts != [int(c) for c in exp["class_counts"]]:
        raise ClsFailed(f"h{h}: TRAIN {len(tr)} hang, lop {counts} != oracle khoa {exp['train_rows']}, {exp['class_counts']}")
    if folds is not None:
        got = [int(len(s)) for _, s in folds]
        if got != [int(x) for x in exp["folds_eligible"]] or sum(got) != int(exp["oof_eligible"]):
            raise ClsFailed(f"h{h}: fold eligible {got} != oracle khoa {exp['folds_eligible']} (tong {exp['oof_eligible']})")


def pick_donor(cv: Mapping[str, Any], selection: Mapping[str, Any], cfg: Mapping[str, Any]) -> dict[str, Any] | None:
    """Donor h14 (D-C6): UNG VIEN co macro-F1 pooled OOF TRAIN cao nhat giua cac ho HOAN TAT (khong champion validation); hoa => MCC => ho don gian => chi so. Khong ho hoan tat => None."""
    complete = {f for f, info in selection["families"].items() if info.get("status") == "complete"}
    rows = [r for r in cv["candidates"] if r["status"] == "ok" and r["family"] in complete]
    if not rows:
        return None
    rank = {f: i for i, f in enumerate(cfg["tuning"]["family_order"])}
    best = _pick(rows, lambda r: (r["pooled"]["macro_f1"], r["pooled"]["mcc"]), float(cfg["panel"]["tie_atol"]), lambda r: (rank[r["family"]], r["order"]))
    return {"candidate_id": best["id"], "family": best["family"], "order": int(best["order"]), "params": dict(best["params"]), "cv_pooled_macro_f1": best["pooled"]["macro_f1"],
            "cv_pooled_mcc": best["pooled"]["mcc"], "candidates_sha256": canonical_sha256(_stable([{k: r[k] for k in ("id", "status")} | {"macro_f1": (r["pooled"] or {}).get("macro_f1")} for r in cv["candidates"]]))}


def run_horizon_cls(access: SplitAccess, features: list[str], h: int, cfg: Mapping[str, Any], panel: UpstreamPanel, out_dir: Path | str, *, dictionary: pd.DataFrame,
                    donor: Mapping[str, Any] | None = None, before_outcomes: Callable[[], None] | None = None, clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    started = time.time()
    h, out_dir = int(h), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    branch = "fixed" if h in [int(x) for x in cfg["horizons"]["fixed"]] else "cv"
    report: dict[str, Any] = {"protocol": PROTOCOL, "horizon": h, "branch": branch, "config_sha256": cfg.get("config_sha256"), "locks": {}, "status": "running",
                              "features": {"sha256": feature_list_sha256(features), "n": len(features)},
                              "panel": {"usable": panel.usable, "reason": panel.reason, "contract_complete": panel.contract_complete, "pin_sha256": panel.pin_sha256}}
    write_pin(out_dir, h, panel.pin)
    try:
        return _run(access, features, h, branch, cfg, panel, out_dir, dictionary, donor, before_outcomes, clock, report, started)
    except ClsFailed as exc:
        report.update(status="failed", technical_status="TECH_FAIL", reason=f"{exc}"[:500], contract_complete=False,
                      claims=classify_claim(technical_status="TECH_FAIL", branch=branch, panel_state="unavailable", val_delta=None, val_gate=None, test=None))
        report.setdefault("test", {"opened": False, "reason": "failed_before_test"})
        report["elapsed_seconds"] = round(time.time() - started, 1)
        _write_json(out_dir, f"h{h}_report.json", report)
        return report


def _run(access, features, h, branch, cfg, panel, out_dir, dictionary, donor, before_outcomes, clock, report, started):
    thr, tie = float(cfg["panel"]["momentum_threshold"]), float(cfg["panel"]["tie_atol"])
    practical, bcfg = float(cfg["panel"]["practical_gain_macro_f1"]), cfg["bootstrap"]
    tol = float(cfg["run"]["probability_tolerance"])
    # ======================= Giai doan 1: CHI TRAIN =======================
    tr = stable_sort(access.get("train"))
    y_tr = check_and_encode_labels(tr, h, where="train")
    if branch == "cv":
        verify_candidate_set(cfg)
        folds = make_cls_folds(tr, h, cfg)
        _check_oracle(cfg, h, tr, y_tr, folds)
        for k, (fit, score) in enumerate(folds):
            assert_all_classes(y_tr[fit], where=f"h{h} fold{k} fit")
            assert_all_classes(y_tr[score], where=f"h{h} fold{k} score")
        probe = probe_device(cfg)
        candidates = sample_candidates(cfg)
        deadline = clock() + cap_for(cfg, h)
        cv = run_cv(candidates, tr, y_tr, folds, features, cfg, clock=clock, deadline=deadline)
        selection = select_finalists(cv, cfg)
        donor_out = pick_donor(cv, selection, cfg) if h == 3 else None
        by_id = {c.id: c for c in candidates}
        tune_payload = {"horizon": h, "protocol": PROTOCOL, "branch": "cv", "config_sha256": cfg.get("config_sha256"), "upstream_pin_sha256": panel.pin_sha256,
                        "features_sha256": feature_list_sha256(features), "candidate_set_sha256": cfg["tuning"]["candidate_set_sha256"], "train_digest": _digest(row_key_hash(tr), y_tr),
                        "fold_digest": _digest(*[np.asarray(ix, dtype="<i8") for pair in folds for ix in pair]), "families": selection["families"],
                        "cv_selected_finalists": selection["finalists"], "budget_exhausted": cv["budget_exhausted"],
                        "cv_candidates": [{"id": r["id"], "status": r["status"], "macro_f1": (r["pooled"] or {}).get("macro_f1"), "mcc": (r["pooled"] or {}).get("mcc")} for r in cv["candidates"]],
                        "donor": donor_out}
        report.update(cv={k: cv[k] for k in ("budget_exhausted", "elapsed_seconds", "devices", "n_folds", "attempts")}, selection=selection, device_probe=probe, donor=donor_out)
        report["fits"] = {"cv_attempts": cv["attempts"]}
        fit_plan = [by_id[i] for i in selection["finalists"]]
        if not fit_plan:
            report["locks"]["tune_lock"] = access.advance("tune_locked", "tune_lock", _stable(tune_payload), out_dir / f"h{h}_tune_lock.json")
            report.update(status="no_valid_model", contract_complete=False, test={"opened": False, "reason": "no_valid_model"}, elapsed_seconds=round(time.time() - started, 1),
                          claims=classify_claim(technical_status="INCOMPLETE", branch="cv", panel_state="unavailable", val_delta=None, val_gate=None, test=None))
            _write_json(out_dir, f"h{h}_report.json", report)
            return report
    else:
        if donor is None:
            report.update(status="not_evaluated", reason="donor_h3_unavailable", contract_complete=False, test={"opened": False, "reason": "no_donor"}, elapsed_seconds=round(time.time() - started, 1),
                          claims={"status": "not_evaluated", "claim_level": None, "test_status": None, "reasons": ["no_donor"]})
            _write_json(out_dir, f"h{h}_report.json", report)
            return report
        _check_oracle(cfg, h, tr, y_tr, None)
        dcand = Candidate(id=donor["candidate_id"], family=donor["family"], order=int(donor["order"]), params=dict(donor["params"]))
        fit_plan = [dcand]
        tune_payload = {"horizon": h, "protocol": PROTOCOL, "branch": "fixed", "config_sha256": cfg.get("config_sha256"), "upstream_pin_sha256": panel.pin_sha256,
                        "features_sha256": feature_list_sha256(features), "train_digest": _digest(row_key_hash(tr), y_tr), "pipeline": FIXED_PREFIX + dcand.id,
                        "donor": {k: donor[k] for k in ("candidate_id", "family", "params", "cv_pooled_macro_f1", "candidates_sha256", "source_horizon", "source_tune_lock_sha256") if k in donor}}
        cv, selection, by_id = None, None, {dcand.id: dcand}
    report["locks"]["tune_lock"] = access.advance("tune_locked", "tune_lock", _stable(tune_payload), out_dir / f"h{h}_tune_lock.json")

    # ======================= Giai doan 2: validation (SAU TUNE-LOCK) =======================
    va = stable_sort(access.get("validation"))
    y_v = check_and_encode_labels(va, h, where="validation")
    cur_v, hot_v = va["current_price"].to_numpy(float), va["hotel_id"].to_numpy()
    fitted: dict[str, Any] = {}
    frames_for: dict[str, str] = {}
    val_proba: dict[str, np.ndarray] = {}
    failures: list[dict[str, str]] = []
    fits = 0
    for cand in fit_plan:
        model_id = cand.id if branch == "cv" else FIXED_PREFIX + cand.id
        try:
            fits += 1
            ft = fit_on_train(cand, tr, y_tr, features, cfg)
            val_proba[model_id] = predict_frame(ft, va, cfg)
            fitted[model_id], frames_for[model_id] = ft, "base36"
        except Exception as exc:  # noqa: BLE001 - refit loi => khong vao allowlist, run incomplete
            failures.append({"id": model_id, "reason": f"{type(exc).__name__}: {exc}"[:300]})
    scores = [{"id": m, "family": fitted[m].candidate.family, "order": fitted[m].candidate.order, "validation": M.summarize(y_v, M.argmax_class(p))} for m, p in val_proba.items()]
    champion = choose_champion(scores, cfg) if branch == "cv" else (scores[0] if scores else None)
    if champion is None:
        report.update(status="no_valid_model", contract_complete=False, finalist_failures=failures, test={"opened": False, "reason": "no_valid_model"}, elapsed_seconds=round(time.time() - started, 1),
                      claims=classify_claim(technical_status="INCOMPLETE", branch=branch, panel_state="unavailable", val_delta=None, val_gate=None, test=None))
        _write_json(out_dir, f"h{h}_report.json", report)
        return report
    champ_id = champion["id"]
    ablations: dict[str, Any] = {}
    if branch == "cv":                                                                       # A1/A2: refit cung ho/sieu tham so/loai trong so, chi khac tap feature (chan doan)
        fsets = feature_sets(features, dictionary)
        for tag, fs in (("a1", "a1_ratio"), ("a2", "a2_no_history")):
            mid = f"{champ_id}+{tag}"
            try:
                fits += 1
                ft = fit_on_train(fitted[champ_id].candidate, prepare_frame(tr, fs), y_tr, fsets[fs], cfg)
                val_proba[mid] = predict_frame(ft, prepare_frame(va, fs), cfg)
                fitted[mid], frames_for[mid] = ft, fs
                ablations[tag] = {"id": mid, "feature_set": fs, "n_features": len(fsets[fs]), "validation": M.summarize(y_v, M.argmax_class(val_proba[mid]))}
            except Exception as exc:  # noqa: BLE001
                failures.append({"id": mid, "reason": f"{type(exc).__name__}: {exc}"[:300]})
                ablations[tag] = {"id": mid, "status": "failed"}
    # ---- panel (noi dung upstream CHI sau TUNE-LOCK) ----
    preds_v: dict[str, np.ndarray] = {C0_ID: np.ones(len(y_v), dtype=np.int64), C1_ID: momentum_class(va["price_velocity"].to_numpy(float), thr)}
    c2_v = panel.validation_directions(va, cur_v, thr)
    preds_v.update(c2_v)
    panel_full = bool(panel.usable and panel.contract_complete and set(c2_v) == set(panel.members) and branch == "cv")
    panel_state = "full" if panel_full else ("partial" if panel.usable else "unavailable")
    order = [C0_ID, C1_ID, *sorted(panel.members)] if panel.usable else [C0_ID, C1_ID]
    comp = pick_comparator(y_v, preds_v, order, tie)
    champ_pred_v = M.argmax_class(val_proba[champ_id])
    champ_sum_v = M.summarize(y_v, champ_pred_v)
    boot_v = None
    gate_v = None
    if comp["comparator"] is not None:
        boot_v = paired_bootstrap_delta(hot_v, y_v, champ_pred_v, preds_v[comp["comparator"]], n=int(bcfg["n"]), seed=int(bcfg["seed"]), min_valid_fraction=float(bcfg["min_valid_fraction"]))
        gate_v = delta_gate(boot_v["point"], boot_v["ci95"], practical, champion_summary=champ_sum_v)
    claim_v = classify_claim(technical_status=None, branch=branch, panel_state=panel_state, val_delta=None if boot_v is None else boot_v["point"], val_gate=gate_v, test=None, practical=practical)
    allowlist = ([{"model_id": champ_id, "role": "champion"}] + [{"model_id": s["id"], "role": "finalist"} for s in scores if s["id"] != champ_id] + [{"model_id": a["id"], "role": f"ablation_{t}"}
                 for t, a in ablations.items() if a.get("status") != "failed"]) if branch == "cv" else [{"model_id": champ_id, "role": "champion"}]
    freeze = (freeze_record(cv, selection, scores, champion, cfg, allowlist) if branch == "cv" else None)
    val_receipts = [write_proba(out_dir / "val_pred" / f"h{h}", mid, va, p, tol=tol) for mid, p in val_proba.items()]
    val_receipt = {"horizon": h, "roles": val_receipts, "row_keys_sha256": row_key_hash(va), "n_rows": int(len(va))}
    val_receipt_sha = write_lock(out_dir / f"h{h}_val_pred_receipt.json", val_receipt)
    panel_roles = sorted({roles[0] for m, roles in panel.members.items() if m in c2_v}) if panel.usable else []
    eval_payload = {"horizon": h, "protocol": PROTOCOL, "branch": branch, "config_sha256": cfg.get("config_sha256"), "tune_lock_sha256": report["locks"]["tune_lock"], "upstream_pin_sha256": panel.pin_sha256,
                    "champion": champ_id, "allowlist": allowlist, "freeze": freeze, "finalist_failures": failures, "panel": {"state": panel_state, "members": order, "aliases": panel.members,
                    "c0_aliases": panel.c0_aliases, "validation_comparator": comp["comparator"], "table": _stable(comp["table"]), "locked_test_roles": panel_roles},
                    "validation": {"champion_summary": _stable({k: champ_sum_v[k] for k in ("macro_f1", "mcc", "support", "predicted_change_rate")}),
                                   "delta": None if boot_v is None else _stable({k: boot_v[k] for k in ("point", "ci95", "valid_fraction")}), "gate": gate_v, "claim": claim_v["claim_level"]},
                    "val_pred_receipt_sha256": val_receipt_sha, "val_row_keys_sha256": val_receipt["row_keys_sha256"]}
    report["locks"]["eval_lock"] = access.advance("eval_locked", "eval_lock", eval_payload, out_dir / f"h{h}_eval_lock.json")
    report["validation"] = {"n": int(len(va)), "finalist_scores": [{"id": s["id"], "macro_f1": s["validation"]["macro_f1"], "mcc": s["validation"]["mcc"]} for s in scores], "champion": champ_id,
                            "champion_summary": champ_sum_v, "panel": {"state": panel_state, "comparator": comp["comparator"], "table": comp["table"], "reason": panel.reason},
                            "delta_vs_comparator": boot_v, "gate": gate_v, "ablations": ablations, "claim": claim_v}
    report["val_pred_receipt_sha256"] = val_receipt_sha
    roles_locked = verify_freeze(freeze, cfg) if freeze is not None else {champ_id: "champion"}      # fail-closed: khoa hop le truoc khi mo test

    # ======================= Giai doan 3: TEST =======================
    te_keys = access.test_keys()
    pred_rel = f"test_pred/h{h}"
    test_payload = {"horizon": h, "roles": sorted(roles_locked), "panel_roles": panel_roles, "row_keys_sha256": row_key_hash(te_keys), "n_rows": int(len(te_keys)),
                    "eval_lock_sha256": report["locks"]["eval_lock"], "tune_lock_sha256": report["locks"]["tune_lock"], "upstream_pin_sha256": panel.pin_sha256, "pred_dir": pred_rel}
    report["locks"]["test_lock"] = access.advance("test_locked", "test_lock", test_payload, out_dir / f"h{h}_test_lock.json")
    te_feat = aligned_to(access.test_features(), te_keys)
    te_proba: dict[str, np.ndarray] = {}
    for mid in sorted(roles_locked):
        fs = frames_for[mid]
        te_proba[mid] = predict_frame(fitted[mid], prepare_frame(te_feat, fs) if fs != "base36" else te_feat, cfg)
    receipts = [write_proba(out_dir / pred_rel, mid, te_keys, p, tol=tol) for mid, p in te_proba.items()]
    receipt = {"horizon": h, "roles": receipts, "row_keys_sha256": test_payload["row_keys_sha256"], "test_lock_sha256": report["locks"]["test_lock"]}
    receipt_sha = write_lock(out_dir / f"h{h}_test_pred_receipt.json", receipt)
    access.seal_predictions(receipt_sha)
    report["test_pred_receipt_sha256"] = receipt_sha
    cur_te = te_feat["current_price"].to_numpy(float)
    c2_te = panel.test_directions(te_keys, cur_te, panel_roles, thr) if panel_roles else {}              # noi dung upstream: SAU seal, CHI role da khoa
    try:                                                                                        # nap + xac minh MOI artifact da niem phong TRUOC marker (hong => 0 lan mo nhan)
        scored = {mid: read_proba(out_dir / pred_rel, mid, te_keys, receipt, tol=tol) for mid in sorted(roles_locked)}
    except (LockError, OSError, ValueError, KeyError) as exc:
        raise ClsFailed(f"h{h}: artifact du doan TEST da niem phong khong doc/xac minh duoc truoc khi mo nhan: {type(exc).__name__}: {exc}"[:400]) from exc
    if before_outcomes is not None:
        before_outcomes()                                                                       # journal: check pin + dong bo + marker TRUOC khi mo nhan
    report["test"] = {"opened": False, "outcomes_open_attempted": True}                          # marker da ghi: tu day loi => audit, khong "chua mo"
    te_out = aligned_to(access.test_outcomes(), te_keys)
    y_te = check_and_encode_labels(te_out, h, where="test")
    hot_te = te_out["hotel_id"].to_numpy()
    preds_te: dict[str, np.ndarray] = {C0_ID: np.ones(len(y_te), dtype=np.int64), C1_ID: momentum_class(te_out["price_velocity"].to_numpy(float), thr)}
    preds_te.update(c2_te)
    champ_pred_t = M.argmax_class(scored[champ_id])
    champ_sum_t = M.summarize(y_te, champ_pred_t)
    table_t = {mid: M.summarize(y_te, M.argmax_class(p)) for mid, p in scored.items()}
    comp_id = comp["comparator"]
    same = comp_id in preds_te
    delta_t = None
    if same:
        delta_t = paired_bootstrap_delta(hot_te, y_te, champ_pred_t, preds_te[comp_id], n=int(bcfg["n"]), seed=int(bcfg["seed"]), min_valid_fraction=float(bcfg["min_valid_fraction"]))
    comparators_t = {m: M.summarize(y_te, p) for m, p in preds_te.items()}
    test_in = {"computed": True, "same_comparator": same, "delta": None if delta_t is None else delta_t["point"], "ci95": None if delta_t is None else delta_t["ci95"],
               "champion_summary_test": champ_sum_t, "champion_summary_val": champ_sum_v}
    claims = classify_claim(technical_status=None, branch=branch, panel_state=panel_state, val_delta=None if boot_v is None else boot_v["point"], val_gate=gate_v, test=test_in, practical=practical)
    report["test"] = {"opened": True, "outcomes_open_attempted": True, "n": int(len(te_keys)), "scored_from": "test_pred artifacts", "roles": table_t, "comparators": comparators_t, "validation_comparator": comp_id,
                      "same_comparator_scored": same, "delta_vs_validation_comparator": delta_t, "panel_roles_read": panel_roles}
    report["claims"] = {**claims, "claim_ceiling": "C3_if_confirmed" if branch == "cv" else "fixed_not_tuned", "claim_ready": False}
    report["finalist_failures"] = failures
    fit_report = report.setdefault("fits", {})
    fit_report["refits_and_ablations"] = fits
    cvat = fit_report.get("cv_attempts") or {}
    fit_report["total_attempts"] = int(cvat.get("completed", 0)) + int(cvat.get("failed", 0)) + fits
    fit_report["max_allowed"] = int(cfg["budget"]["max_fits"][str(h)])
    report["rows"] = {"train": int(len(tr)), "validation": int(len(va)), "test": int(len(te_keys))}
    issues = []
    if failures:
        issues.append("finalist_or_ablation_failed")
    if branch == "cv" and cv["budget_exhausted"]:
        issues.append("wall_clock_soft_cap_exceeded")
    if fit_report["total_attempts"] > fit_report["max_allowed"]:
        issues.append("fit_budget_exceeded")
    report["contract_issues"], report["contract_complete"] = issues, not issues
    report["status"] = "ok"
    report["elapsed_seconds"] = round(time.time() - started, 1)
    _write_json(out_dir, f"h{h}_report.json", report)
    return report
