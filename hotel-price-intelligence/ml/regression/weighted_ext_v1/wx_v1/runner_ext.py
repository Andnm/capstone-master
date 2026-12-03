"""MOT horizon cua weighted_ext_v1 (WX-PROTO-v1): FORK co kiem soat cua `wl_v2.runner._run` (WL-PROTO-v5). Hai nhanh:
- `cv` (h7 research, tran C2_exploratory): giai doan 1 TRAIN-only (OOF, rule U chon alpha) y het v2.
- `fixed` (h14, tran fixed_not_tuned): KHONG co giai doan 1 (alpha=2 dang ky truoc); fit toan-TRAIN alpha=1 / ones / alpha=2 (cap 3), khong probe.
Khac biet SO VOI `wl_v2/runner.py` (tat ca la nhan/quyen han/nhanh fixed; phan con lai giu nguyen tung dong): (a) tran claim theo horizon (khong C3); (b) ten lop TEST khong chua C3
(`test_guard_fail` / `test_guard_pass_ci_not_positive` / `test_guard_pass_ci_positive`); (c) nhanh fixed bo giai doan 1, TUNE-LOCK ghi `mode=fixed` + alpha + ham bam TRAIN; (d) nhanh fixed khong fit probe
(parity voi upstream o validation VA TEST la kiem tai lap); (e) bao cao them DELTA MAE theo ngay quan sat va leave-one-day-out (validation va TEST); (f) hang so/FAMILY/PROTOCOL_ID cua wx.
Bat bien (nhu v2): lop C0-OOF/C0-VAL => 0 lan mo nhan TEST. Parity lech (validation hoac test) => FAILED_REPRODUCIBILITY, nhan TEST CHUA MO. Upstream khong dung duoc => `dependency_unverified` (xu ly o CLI)."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Mapping

import numpy as np
import pandas as pd

from family_common.upstream_pin import write_pin
from reg_v4.locks import LockError, SplitAccess, aligned_to, read_test_prediction, row_key_hash, write_lock, write_test_prediction
from reg_v4.runner import _stable, _write_json
from training.encoder import TreeEncoder
from training.target import to_target
from training.v3_contract import feature_list_sha256, stable_sort
from wl_v2.bootstrap import cluster_bootstrap_delta, concentration, validate_ci
from wl_v2.decision import classify
from wl_v2.diagnostics import day_cluster_bootstrap, diagnostic_bundle
from wl_v2.fitting import FitLedger, fit_arm, predict_z
from wl_v2.folds import eligible_masks, fold_table, make_folds, pooled_eligible_mask
from wl_v2.metrics import arm_summary, to_price
from wl_v2.runner import _val_roles, digest_arrays, make_factory, parity
from wl_v2.selection import alpha_key, compare_to_baseline, stage1_select
from wl_v2.upstream import UpstreamHorizon
from wl_v2.weights import compute_event_weights, event_mask

from .common import CODE_VERSION, PROTOCOL_ID, WLFailed, WLReproducibilityFailed, json_sha256

TEST_ROLES = ("control_alpha1", "weighted_alpha_star")


def per_day_delta(dates: Any, err_base: np.ndarray, err_new: np.ndarray) -> dict[str, Any]:
    """DELTA MAE = MAE(base) - MAE(new) (duong = cai thien) theo tung ngay quan sat va leave-one-day-out. Chi mo ta; khong chon gi."""
    d = np.asarray(dates).astype(str)
    eb, en = np.asarray(err_base, float), np.asarray(err_new, float)
    if not (len(d) == len(eb) == len(en)) or len(d) == 0:
        raise WLFailed("per_day_delta: do dai khong khop/rong")
    total, sb, sn = len(d), float(eb.sum()), float(en.sum())
    days, loo = [], []
    for day in sorted(set(d.tolist())):
        m = d == day
        n = int(m.sum())
        days.append({"day": day, "n": n, "mae_base": float(eb[m].mean()), "mae_new": float(en[m].mean()), "delta_mae": float(eb[m].mean() - en[m].mean())})
        rest = total - n
        if rest > 0:
            loo.append({"left_out_day": day, "n": int(rest), "delta_mae": float((sb - eb[m].sum()) / rest - (sn - en[m].sum()) / rest)})
    return {"n_days": len(days), "days": days, "leave_one_day_out": loo, "pooled_delta_mae": float(sb / total - sn / total), "days_with_improvement": int(sum(1 for r in days if r["delta_mae"] > 0))}


def run_horizon_wx(access: SplitAccess, features: list[str], h: int, cfg: Mapping[str, Any], reg_cfg: Mapping[str, Any], up: UpstreamHorizon, out_dir: Path | str, *,
                   ledger: FitLedger | None = None, before_outcomes: Callable[[], None] | None = None) -> dict[str, Any]:
    started = time.time()
    h = int(h)
    wx = cfg["wx"]
    if int(wx["horizon"]) != h:
        raise WLFailed(f"cau hinh theo horizon {wx['horizon']} != h{h}")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ledger = ledger or FitLedger({int(k): int(v) for k, v in cfg["budget"]["fit_limits"].items()})
    alphas = [float(a) for a in cfg["alphas"]]
    thr, tol_rel, tie = float(cfg["event_threshold"]), float(cfg["tolerance_rel"]), float(cfg["tie_atol"])
    report: dict[str, Any] = {"protocol": PROTOCOL_ID, "code_version": CODE_VERSION, "horizon": h, "config_sha256": cfg.get("config_sha256"), "claim_ceiling": wx["claim_ceiling"],
                              "wx": {"kind": wx["kind"], "alpha_fixed": wx["alpha_fixed"], "research": wx["kind"] == "cv"},
                              "upstream": {"run_dir_name": up.run_dir.name, "pin_sha256": up.pin_sha256, "contract_complete": up.contract_complete, "hgb_pure": {
                                  k: up.hgb_pure.get(k) for k in ("model_name", "params_sha256", "features_sha256", "n_features", "matrix")}},
                              "features": {"sha256": feature_list_sha256(features), "n": len(features)}, "locks": {}, "status": "running"}
    write_pin(out_dir, h, up.pin)                                                       # pin provenance upstream trong thu muc run => journal ghi SHA vao marker (erratum 1)
    try:
        return _run(access, features, h, cfg, reg_cfg, up, out_dir, ledger, before_outcomes, report, alphas, thr, tol_rel, tie, started)
    except WLReproducibilityFailed as exc:
        report.update(status="failed", verdict={"class": "FAILED_REPRODUCIBILITY", "reason": str(exc)[:500]}, contract_complete=False)
    except WLFailed as exc:
        report.update(status="failed", verdict={"class": "FAILED", "reason": f"{type(exc).__name__}: {exc}"[:500]}, contract_complete=False)
    report["test"] = report.get("test") or {"opened": False, "reason": "failed_before_test"}
    report["fits_used"], report["ledger"] = ledger.count(h), ledger.summary()
    report["elapsed_seconds"] = round(time.time() - started, 1)
    _write_json(out_dir, f"h{h}_report.json", report)
    return report


def _run(access, features, h, cfg, reg_cfg, up, out_dir, ledger, before_outcomes, report, alphas, thr, tol_rel, tie, started) -> dict[str, Any]:
    wx = cfg["wx"]
    kind, ceiling = wx["kind"], wx["claim_ceiling"]
    factory = make_factory(reg_cfg, up.hgb_pure["params"])
    enc = TreeEncoder(features)
    # ================= Giai doan 1: CHI TRAIN =================
    tr = stable_sort(access.get("train"))
    y_tr, cur_tr = tr["y_true"].to_numpy(float), tr["current_price"].to_numpy(float)
    z_tr = to_target(tr["y_true"], tr["current_price"], "log_ratio")
    X_tr = enc.transform(tr).to_numpy(float)
    exp = (cfg.get("oracle") or {}).get(str(h))
    if kind == "cv":
        folds = make_folds(tr, h, cfg)
        masks = eligible_masks(tr, folds)
        ftable = fold_table(tr, folds, masks)
        elig, fold_id = pooled_eligible_mask(len(tr), folds, masks)
        if exp:
            got = [[r["n_fit"], r["n_score_all"], r["n_score_eligible"]] for r in ftable]
            if int(len(tr)) != int(exp["train_rows"]) or got != [list(map(int, r)) for r in exp["folds"]] or int(elig.sum()) != int(exp["oof_eligible"]):
                raise WLFailed(f"h{h}: bang fold/eligible {got} (train {len(tr)}, tong {int(elig.sum())}) != oracle khoa {exp}")
        train_digest = digest_arrays(row_key_hash(tr), y_tr, cur_tr, X_tr)
        fold_digest = digest_arrays(*[np.asarray(ix, dtype="<i8") for pair in folds for ix in pair])
        arms: list[Any] = list(alphas) + ["ones"]
        z_oof = {a: np.full(len(tr), np.nan) for a in arms}
        for k, (fit_idx, score_idx) in enumerate(folds):
            Xf, zf, yf, cf = X_tr[fit_idx], z_tr[fit_idx], y_tr[fit_idx], cur_tr[fit_idx]
            for a in alphas:                                                             # alpha=1 cung la REFIT tren phan fit cua fold (baseline OOF, khong lay mo hinh toan-TRAIN)
                w, winfo = compute_event_weights(yf, cf, a, thr)
                est = fit_arm(factory, Xf, zf, w, mode="canonical", ledger=ledger, horizon=h, arm=f"alpha{alpha_key(a)}", kind=f"cv_fold{k}", extra={"fold": k, "weights": winfo})
                z_oof[a][score_idx] = predict_z(est, X_tr[score_idx], label=f"h{h} cv fold{k} alpha{alpha_key(a)}")
            est = fit_arm(factory, Xf, zf, None, mode="explicit_ones", ledger=ledger, horizon=h, arm="ones", kind=f"cv_fold{k}", extra={"fold": k})
            z_oof["ones"][score_idx] = predict_z(est, X_tr[score_idx], label=f"h{h} cv fold{k} ones")
        y_o, cur_o = y_tr[elig], cur_tr[elig]
        changed_o = event_mask(y_o, cur_o, thr)
        z_o = {a: z_oof[a][elig] for a in arms}
        if any(not np.isfinite(v).all() for v in z_o.values()):
            raise WLFailed(f"h{h}: OOF con NaN tren hang eligible")
        price_o = {a: to_price(cur_o, z_o[a], label=f"h{h} oof pure {a}") for a in arms}
        sel = stage1_select(y_o, cur_o, {a: price_o[a] for a in alphas}, alphas, changed_o, tol_rel=tol_rel, tie_atol=tie, threshold=thr)
        hot_o = tr["hotel_id"].to_numpy()[elig]
        acc_tol = float(cfg["accuracy_tolerance"])
        oof_summary = {(alpha_key(a) if a != "ones" else "ones"): arm_summary(y_o, cur_o, price_o[a], changed_o, hotel_ids=hot_o, accuracy_tol=acc_tol, threshold=thr, z_pred=z_o[a]) for a in arms}
        ones_vs_alpha1 = compare_to_baseline(y_o, cur_o, price_o[1.0], price_o["ones"], changed_o, tol_rel=tol_rel, threshold=thr)
        winner = float(sel["winner"])
        df_o = tr.loc[elig]
        oof_diagnostics = {**{f"alpha{alpha_key(a)}_vs_alpha1": diagnostic_bundle(df_o, y_o, cur_o, price_o[1.0], price_o[a], changed_o, hot_o) for a in alphas if float(a) != 1.0},
                           "ones_vs_alpha1": diagnostic_bundle(df_o, y_o, cur_o, price_o[1.0], price_o["ones"], changed_o, hot_o)}
        report["stage1"] = {"selector": "oof_pure_alpha1_refit_per_fold", "folds": ftable, "oof_eligible": int(elig.sum()), "selection": sel, "summary_by_arm": oof_summary, "ones_vs_alpha1": ones_vs_alpha1,
                            "diagnostics": oof_diagnostics}
        tune_payload = {"horizon": h, "protocol": PROTOCOL_ID, "mode": "cv", "config_sha256": cfg.get("config_sha256"), "upstream_pin_sha256": up.pin_sha256,
                        "hgb_pure": {k: up.hgb_pure.get(k) for k in ("model_name", "params_sha256", "features_sha256")}, "folds": ftable, "oof_eligible": int(elig.sum()),
                        "train_digest": train_digest, "fold_digest": fold_digest, "winner_alpha": winner, "stage1_class": sel.get("stage1_class"), "eligible_alphas": sel.get("eligible_alphas"),
                        "per_alpha": _stable(sel.get("per_alpha"))}
    else:                                                                                # fixed: khong CV/OOF/chon; alpha DANG KY TRUOC
        if exp and int(len(tr)) != int(exp["train_rows"]):
            raise WLFailed(f"h{h}: so hang TRAIN {len(tr)} != oracle khoa {exp}")
        acc_tol = float(cfg["accuracy_tolerance"])
        train_digest = digest_arrays(row_key_hash(tr), y_tr, cur_tr, X_tr)
        winner = float(wx["alpha_fixed"])
        changed_tr = event_mask(y_tr, cur_tr, thr)
        sel = {"stage1_class": "fixed_preregistered", "winner": winner, "eligible_alphas": [winner]}
        report["stage1"] = {"selector": "fixed_preregistered", "alpha": winner, "train_rows": int(len(tr)), "event_rows": int(changed_tr.sum()), "event_share": float(changed_tr.mean()), "selection": sel}
        tune_payload = {"horizon": h, "protocol": PROTOCOL_ID, "mode": "fixed", "config_sha256": cfg.get("config_sha256"), "upstream_pin_sha256": up.pin_sha256,
                        "hgb_pure": {k: up.hgb_pure.get(k) for k in ("model_name", "params_sha256", "features_sha256")}, "train_rows": int(len(tr)), "train_digest": train_digest,
                        "winner_alpha": winner, "stage1_class": "fixed_preregistered", "eligible_alphas": [winner]}
    report["locks"]["tune_lock"] = access.advance("tune_locked", "tune_lock", tune_payload, out_dir / f"h{h}_tune_lock.json")

    # ================= Giai doan 2: validation (SAU TUNE-LOCK) =================
    va = stable_sort(access.get("validation"))
    y_v, cur_v = va["y_true"].to_numpy(float), va["current_price"].to_numpy(float)
    X_v = enc.transform(va).to_numpy(float)
    w_full, winfo_full = compute_event_weights(y_tr, cur_tr, 1.0, thr)
    est_base = fit_arm(factory, X_tr, z_tr, w_full, mode="canonical", ledger=ledger, horizon=h, arm="alpha1", kind="full_train", extra={"weights": winfo_full})
    z_base_v, z_base_tr = predict_z(est_base, X_v, label=f"h{h} full alpha1 val"), predict_z(est_base, X_tr, label=f"h{h} full alpha1 train")
    est_ones = fit_arm(factory, X_tr, z_tr, None, mode="explicit_ones", ledger=ledger, horizon=h, arm="ones", kind="full_train")
    z_ones_v = predict_z(est_ones, X_v, label=f"h{h} full ones val")
    if kind == "cv":
        est_probe = fit_arm(factory, X_tr, z_tr, w_full, mode="canonical", ledger=ledger, horizon=h, arm="alpha1", kind="determinism_probe", extra={"weights": winfo_full})
        z_probe_v, z_probe_tr = predict_z(est_probe, X_v, label=f"h{h} probe val"), predict_z(est_probe, X_tr, label=f"h{h} probe train")
        repro = {"val_bitwise_equal": bool(np.array_equal(z_base_v, z_probe_v)), "train_bitwise_equal": bool(np.array_equal(z_base_tr, z_probe_tr))}
        if not all(repro.values()):
            raise WLReproducibilityFailed(f"h{h}: probe tat dinh khong bang tung bit {repro}")
    else:
        repro = {"skipped": "fixed_no_probe: parity alpha=1 voi hgb_pure upstream o validation va TEST la kiem tai lap"}
    price_up_v = up.val_prices(va)                                                       # noi dung hgb_pure upstream: CHI sau TUNE-LOCK
    par_v = parity(to_price(cur_v, z_base_v, label=f"h{h} val parity"), price_up_v, cfg["parity"])
    if not par_v["passed"]:
        raise WLReproducibilityFailed(f"h{h}: parity validation alpha=1 vs hgb_pure upstream vuot dung sai: {par_v}")
    z_win_v, est_win = None, None
    if winner != 1.0:
        w_win, winfo_win = compute_event_weights(y_tr, cur_tr, winner, thr)
        est_win = fit_arm(factory, X_tr, z_tr, w_win, mode="canonical", ledger=ledger, horizon=h, arm=f"alpha{alpha_key(winner)}", kind="full_train", extra={"weights": winfo_win})
        z_win_v = predict_z(est_win, X_v, label=f"h{h} full winner val")
    changed_v, hot_v = event_mask(y_v, cur_v, thr), va["hotel_id"].to_numpy()
    val_prices = _val_roles(cur_v, z_base_v, z_ones_v, z_win_v)
    z_by_role = {"control_alpha1": z_base_v, "ones": z_ones_v, **({"weighted_alpha_star": z_win_v} if z_win_v is not None else {})}
    val_summary = {r: arm_summary(y_v, cur_v, p, changed_v, hotel_ids=hot_v, accuracy_tol=acc_tol, threshold=thr, z_pred=z_by_role[r]) for r, p in val_prices.items()}
    routing = up.routing_for_model()
    policy_diag = None
    if routing is not None:                                                                # chan doan policy-applied SAU khoa (khong chon alpha)
        modes = va["inference_mode"].astype(str).to_numpy()
        use = np.array([bool(routing.get(m, False)) for m in modes.tolist()], dtype=bool)
        policy_diag = {r: arm_summary(y_v, cur_v, to_price(cur_v, np.where(use, z, 0.0), label=f"val policy {r}"), changed_v, hotel_ids=hot_v, accuracy_tol=acc_tol, threshold=thr,
                                      z_pred=np.where(use, z, 0.0)) for r, z in z_by_role.items()}
    guards_pass: bool | None = None
    ci_hotel: dict[str, Any] | None = None
    stage2: dict[str, Any] = {"winner_alpha": winner}
    val_diagnostics: dict[str, Any] = {"ones_vs_alpha1": diagnostic_bundle(va, y_v, cur_v, val_prices["control_alpha1"], val_prices["ones"], changed_v, hot_v)}
    if winner != 1.0:
        cmp_ = compare_to_baseline(y_v, cur_v, val_prices["control_alpha1"], val_prices["weighted_alpha_star"], changed_v, tol_rel=tol_rel, threshold=thr)
        guards_pass = bool(cmp_["eligible"])
        stage2["guards"] = cmp_
        if guards_pass:
            bcfg = cfg["bootstrap"]
            ci_hotel = cluster_bootstrap_delta(hot_v, np.abs(val_prices["control_alpha1"] - y_v), np.abs(val_prices["weighted_alpha_star"] - y_v), n_draws=int(bcfg["n"]), seed=int(bcfg["seed"]),
                                               percentiles=bcfg["percentiles"])
            stage2["ci_hotel"] = ci_hotel
        stage2["concentration"] = concentration(hot_v, np.abs(val_prices["control_alpha1"] - y_v), np.abs(val_prices["weighted_alpha_star"] - y_v))
        stage2["per_day"] = per_day_delta(va["vn_observation_date"], np.abs(val_prices["control_alpha1"] - y_v), np.abs(val_prices["weighted_alpha_star"] - y_v))
        val_diagnostics["winner_vs_alpha1"] = {**diagnostic_bundle(va, y_v, cur_v, val_prices["control_alpha1"], val_prices["weighted_alpha_star"], changed_v, hot_v),
                                               "day_cluster_iid_bootstrap": day_cluster_bootstrap(va, val_prices["control_alpha1"], val_prices["weighted_alpha_star"], y_v, cfg["bootstrap"])}
    validate_ci(ci_hotel)
    verdict = classify(winner_alpha=winner, guards_pass=guards_pass, ci=ci_hotel)
    verdict["claim_ceiling"] = ceiling
    report["validation"] = {"parity": par_v, "reproducibility_probe": repro, "summary_by_arm": val_summary, "policy_applied_diagnostic": policy_diag, "stage2": stage2, "n": int(len(va)),
                            "validation_status": {"guard_passed": guards_pass, "ci": (ci_hotel or {}).get("status") if ci_hotel else None}, "diagnostics": val_diagnostics}
    report["verdict"] = verdict
    val_dir = out_dir / "val_pred" / f"h{h}"
    val_receipts = [write_test_prediction(val_dir, role, va, price) for role, price in val_prices.items()]
    val_receipt = {"horizon": h, "roles": val_receipts, "row_keys_sha256": row_key_hash(va), "n_rows": int(len(va))}
    val_receipt_sha = write_lock(out_dir / f"h{h}_val_pred_receipt.json", val_receipt)
    test_roles = list(TEST_ROLES) if verdict["class"] in ("C1", "C2") else []
    eval_payload = {"horizon": h, "protocol": PROTOCOL_ID, "class": verdict["class"], "winner_alpha": winner, "test_roles": test_roles, "tune_lock_sha256": report["locks"]["tune_lock"],
                    "upstream_pin_sha256": up.pin_sha256, "val_pred_receipt_sha256": val_receipt_sha, "val_row_keys_sha256": val_receipt["row_keys_sha256"],
                    "parity_validation": _stable({k: v for k, v in par_v.items()}), "validation_summary_sha256": json_sha256(_stable(val_summary))}
    report["locks"]["eval_lock"] = access.advance("eval_locked", "eval_lock", eval_payload, out_dir / f"h{h}_eval_lock.json")
    report["val_pred_receipt_sha256"] = val_receipt_sha
    report["rows"] = {"train": int(len(tr)), "validation": int(len(va))}
    if not test_roles:                                                                    # C0-OOF/C0-VAL: KHONG mo nhan TEST
        report["test"] = {"opened": False, "reason": f"class_{verdict['class']}_no_test"}
        return _finalize(report, out_dir, h, ledger, started, cfg, up)

    # ================= Giai doan 3: TEST (chi C1/C2) =================
    te_keys = access.test_keys()
    pred_rel = f"test_pred/h{h}"
    test_payload = {"horizon": h, "roles": test_roles, "row_keys_sha256": row_key_hash(te_keys), "n_rows": int(len(te_keys)), "eval_lock_sha256": report["locks"]["eval_lock"],
                    "tune_lock_sha256": report["locks"]["tune_lock"], "upstream_pin_sha256": up.pin_sha256, "pred_dir": pred_rel}
    report["locks"]["test_lock"] = access.advance("test_locked", "test_lock", test_payload, out_dir / f"h{h}_test_lock.json")
    te_feat = aligned_to(access.test_features(), te_keys)
    cur_te = te_feat["current_price"].to_numpy(float)
    X_te = enc.transform(te_feat).to_numpy(float)
    z_ctrl_te = predict_z(est_base, X_te, label=f"h{h} test control_alpha1")
    z_win_te = predict_z(est_win, X_te, label=f"h{h} test weighted_alpha_star")
    test_prices = {"control_alpha1": to_price(cur_te, z_ctrl_te, label="test control_alpha1"), "weighted_alpha_star": to_price(cur_te, z_win_te, label="test weighted_alpha_star")}
    pred_dir = out_dir / pred_rel
    receipts = [write_test_prediction(pred_dir, r, te_keys, test_prices[r]) for r in test_roles]
    receipt = {"horizon": h, "roles": receipts, "row_keys_sha256": test_payload["row_keys_sha256"], "test_lock_sha256": report["locks"]["test_lock"]}
    receipt_sha = write_lock(out_dir / f"h{h}_test_pred_receipt.json", receipt)
    access.seal_predictions(receipt_sha)
    report["test_pred_receipt_sha256"] = receipt_sha
    try:                                                                                 # nap + xac minh CA HAI artifact da niem phong TRUOC marker (hong => 0 lan mo nhan)
        price_ctrl = read_test_prediction(pred_dir, "control_alpha1", te_keys, receipt)
        price_win = read_test_prediction(pred_dir, "weighted_alpha_star", te_keys, receipt)
    except (LockError, OSError, ValueError, KeyError) as exc:
        raise WLFailed(f"h{h}: artifact du doan TEST da niem phong khong doc/xac minh duoc truoc khi mo nhan: {type(exc).__name__}: {exc}"[:400]) from exc
    price_up_te = up.test_prices(te_keys)                                                # noi dung hgb_pure TEST upstream (rang buoc vao pin): SAU seal, TRUOC nhan
    par_t = parity(price_ctrl, price_up_te, cfg["parity"])
    report["test"] = {"opened": False, "parity_test": par_t}
    if not par_t["passed"]:
        raise WLReproducibilityFailed(f"h{h}: parity TEST control_alpha1 vs hgb_pure upstream vuot dung sai (0 lan mo nhan): {par_t}")
    if before_outcomes is not None:
        before_outcomes()                                                                # journal: check_pin + dong bo + marker doc quyen TRUOC khi mo nhan
    report["test"] = {**report["test"], "outcomes_open_attempted": True}                  # marker da ghi: tu day loi => audit, khong "chua mo"
    te_out = aligned_to(access.test_outcomes(), te_keys)
    y_te, cur_o_te = te_out["y_true"].to_numpy(float), te_out["current_price"].to_numpy(float)
    changed_te, hot_te = event_mask(y_te, cur_o_te, thr), te_out["hotel_id"].to_numpy()
    cmp_t = compare_to_baseline(y_te, cur_o_te, price_up_te, price_win, changed_te, tol_rel=tol_rel, threshold=thr)   # baseline = hgb_pure upstream (artifact da ghim), KHONG phai control
    ci_t = None
    if cmp_t["eligible"]:
        bcfg = cfg["bootstrap"]
        ci_t = cluster_bootstrap_delta(hot_te, np.abs(price_up_te - y_te), np.abs(price_win - y_te), n_draws=int(bcfg["n"]), seed=int(bcfg["seed"]), percentiles=bcfg["percentiles"])
        validate_ci(ci_t)
    test_class = ("test_guard_pass_ci_positive" if (cmp_t["eligible"] and ci_t and ci_t.get("status") == "ok" and ci_t.get("ci_lower") is not None and float(ci_t["ci_lower"]) > 0.0)
                  else ("test_guard_pass_ci_not_positive" if cmp_t["eligible"] else "test_guard_fail"))
    report["test"] = {"opened": True, "outcomes_open_attempted": True, "n": int(len(te_keys)), "parity_test": par_t, "guards": cmp_t, "ci_hotel": ci_t, "test_class": test_class,
                      "scored_from": "test_pred artifacts (verified before marker)",
                      "summary": {"hgb_pure_upstream": arm_summary(y_te, cur_o_te, price_up_te, changed_te, hotel_ids=hot_te, accuracy_tol=acc_tol, threshold=thr),
                                  "control_alpha1": arm_summary(y_te, cur_o_te, price_ctrl, changed_te, hotel_ids=hot_te, accuracy_tol=acc_tol, threshold=thr),
                                  "weighted_alpha_star": arm_summary(y_te, cur_o_te, price_win, changed_te, hotel_ids=hot_te, accuracy_tol=acc_tol, threshold=thr)},
                      "concentration": concentration(hot_te, np.abs(price_up_te - y_te), np.abs(price_win - y_te)),
                      "per_day": per_day_delta(te_out["vn_observation_date"], np.abs(price_up_te - y_te), np.abs(price_win - y_te)),
                      "diagnostics": {"weighted_vs_hgb_pure": diagnostic_bundle(te_out, y_te, cur_o_te, price_up_te, price_win, changed_te, hot_te)}}
    report["rows"]["test"] = int(len(te_keys))
    return _finalize(report, out_dir, h, ledger, started, cfg, up)


def _finalize(report: dict[str, Any], out_dir: Path, h: int, ledger: FitLedger, started: float, cfg: Mapping[str, Any], up: UpstreamHorizon) -> dict[str, Any]:
    ceiling = cfg["wx"]["claim_ceiling"]
    report["fits_used"], report["ledger"] = ledger.count(h), ledger.summary()
    claim_blocks = [] if up.contract_complete else ["upstream_contract_complete_false"]
    report["contract_complete"] = True
    report["claims"] = {"claim_ceiling": ceiling, "claim_ready": False, "claim_block_reasons": claim_blocks,
                        "why": "wx khong tuyen bo claim: h7 tran C2_exploratory (OOF rat nho), h14 tran fixed_not_tuned (mot cau hinh co dinh, <=7 ngay TEST); can PASS RESULTS + exposure audit"}
    report["status"] = "ok"
    report["elapsed_seconds"] = round(time.time() - started, 1)
    _write_json(out_dir, f"h{h}_report.json", report)
    return report
