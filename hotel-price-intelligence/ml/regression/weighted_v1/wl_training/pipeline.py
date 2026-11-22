"""Dieu phoi MOT horizon (protocol muc 4-8): OOF giai doan 1 -> fit toan-train -> validation giai doan 2 -> chan doan. Nhan nhung mang da chuan bi (khong doc dia):
test dung du lieu tong hop; runner.py lo doc dataset/provenance/ghi ket qua.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

import numpy as np
import pandas as pd

from . import common  # noqa: F401
from .bootstrap import cluster_bootstrap_delta, concentration, per_cluster_delta, validate_ci
from .common import WLFailed, WLInvalidInput, WLReproducibilityFailed
from .decision import classify
from .fitting import EstimatorFactory, FitLedger, fit_arm, predict_z
from .folds import eligible_masks, fold_table, make_folds, pooled_eligible_mask
from .ids import map_by_id
from .metrics import arm_summary, to_price
from .selection import alpha_key, compare_to_baseline, stage1_select
from .weights import compute_event_weights, event_mask
from training.target import to_target


@dataclass
class HorizonInputs:
    horizon: int
    train: pd.DataFrame            # stable_sort; cot: y_true, current_price, hotel_id, vn_observation_date (ISO str), inference_mode, city, lead_time_bucket, row_id
    val: pd.DataFrame              # validation primary, cung cot
    X_train: np.ndarray
    X_val: np.ndarray
    sample_info: dict[str, Any]


def _routing_mask(modes: np.ndarray, routing: Mapping[str, bool]) -> np.ndarray:
    unknown = sorted(set(modes.tolist()) - set(routing))
    if unknown:
        raise WLFailed(f"inference_mode ngoai chinh sach routing dong bang: {unknown}")
    return np.array([bool(routing[m]) for m in modes.tolist()], dtype=bool)


def _policy_z(z: np.ndarray, use: np.ndarray) -> np.ndarray:
    return np.where(use, z, 0.0)


def _group_table(labels: np.ndarray, ae_base: np.ndarray, ae_arm: np.ndarray) -> list[dict[str, Any]]:
    rows = []
    for name in sorted(set(np.asarray(labels).astype(str).tolist())):
        m = np.asarray(labels).astype(str) == name
        n = int(m.sum())
        rows.append({"group": name, "n": n, "mae_base": float(ae_base[m].mean()), "mae_arm": float(ae_arm[m].mean()), "sum_ae_delta": float((ae_arm[m] - ae_base[m]).sum())})
    return rows


def strata_diagnostic(df: pd.DataFrame, y: np.ndarray, cur: np.ndarray, price_base: np.ndarray, price_arm: np.ndarray, changed: np.ndarray) -> dict[str, Any]:
    """Strata ex-post (dung y => CHAN DOAN; khong chon/route/loc)."""
    ae_b, ae_a = np.abs(price_base - y), np.abs(price_arm - y)
    exact = y == cur
    small = (~changed) & (~exact)
    extreme = (y < 0.5 * cur) | (y > 2.0 * cur)
    kind = np.where(exact, "exact_unchanged", np.where(small, "small_change_le_2pct", "changed_gt_2pct"))
    return {"price_change_kind": _group_table(kind, ae_b, ae_a), "extreme": _group_table(np.where(extreme, "extreme", "ordinary"), ae_b, ae_a),
            "inference_mode": _group_table(df["inference_mode"].to_numpy(), ae_b, ae_a), "lead_time_bucket": _group_table(df["lead_time_bucket"].to_numpy(), ae_b, ae_a),
            "city": _group_table(df["city"].to_numpy(), ae_b, ae_a), "observation_day": _group_table(df["vn_observation_date"].astype(str).to_numpy(), ae_b, ae_a)}


def check_frozen_bridge(val: pd.DataFrame, frozen: pd.DataFrame, frozen_ids: np.ndarray) -> pd.DataFrame:
    """Cau noi ID 1-1 validation <-> du bao dong bang (theo ID, khong theo thu tu); current/y phai bang CHINH XAC. Tra `frozen` da ghep theo thu tu `val`."""
    pos = map_by_id(frozen_ids, val["row_id"].to_numpy(dtype=object))            # vi tri trong `frozen` cho tung hang validation (1-1 bat buoc)
    fz = frozen.iloc[pos].reset_index(drop=True)
    if not (np.array_equal(fz["current_price"].to_numpy(float), val["current_price"].to_numpy(float)) and np.array_equal(fz["y_true"].to_numpy(float), val["y_true"].to_numpy(float))):
        raise WLFailed("replay: current/y cua du bao dong bang khong bang chinh xac voi validation")
    return fz


def replay_diagnostic(val: pd.DataFrame, z_pure: np.ndarray, use: np.ndarray, frozen: pd.DataFrame, frozen_ids: np.ndarray, columns: Mapping[str, str], replay_cfg: Mapping[str, float]) -> dict[str, Any]:
    """So sanh alpha=1(None) voi cot HGB DUNG TEN (pure) va routed cua du bao dong bang. Chi chan doan (`legacy_prediction_parity`)."""
    fz = check_frozen_bridge(val, frozen, frozen_ids)
    cur, y = val["current_price"].to_numpy(float), val["y_true"].to_numpy(float)
    pure_new, routed_new = to_price(cur, z_pure, label="replay pure"), to_price(cur, _policy_z(z_pure, use), label="replay routed")
    out: dict[str, Any] = {"n": int(len(val)), "tolerance": {"atol": float(replay_cfg["atol"]), "rtol": float(replay_cfg["rtol"])}}
    parity = True
    for name, new in (("pure", pure_new), ("routed", routed_new)):
        old = fz[columns[name]].to_numpy(float)
        diff = np.abs(new - old)
        tol = float(replay_cfg["atol"]) + float(replay_cfg["rtol"]) * np.abs(old)
        within = diff <= tol
        out[name] = {"frozen_column": columns[name], "max_abs_diff": float(diff.max()), "mean_abs_diff": float(diff.mean()), "share_within_tolerance": float(within.mean()),
                     "mae_new": float(np.abs(new - y).mean()), "mae_frozen": float(np.abs(old - y).mean()), "delta_mae": float(np.abs(new - y).mean() - np.abs(old - y).mean())}
        parity = parity and bool(within.all())
    out["legacy_prediction_parity"] = bool(parity)
    return out


def preflight_horizon(inp: HorizonInputs, hcfg: Mapping[str, Any], cfg: Mapping[str, Any], *, frozen: tuple[pd.DataFrame, np.ndarray] | None = None,
                      enforce_expected: bool = True) -> dict[str, Any]:
    """Kiem tra KHONG fit: bang fold/eligible so voi oracle khoa, so hang, routing phu mode, cau noi ID toi du bao dong bang."""
    h = int(inp.horizon)
    tr, va = inp.train, inp.val
    _routing_mask(tr["inference_mode"].astype(str).to_numpy(), hcfg["routing"])
    _routing_mask(va["inference_mode"].astype(str).to_numpy(), hcfg["routing"])
    folds = make_folds(tr, h, cfg)
    masks = eligible_masks(tr, folds)
    ftable = fold_table(tr, folds, masks)
    elig, _ = pooled_eligible_mask(len(tr), folds, masks)
    exp = hcfg.get("expected")
    if enforce_expected and exp:
        got = [[r["n_fit"], r["n_score_all"], r["n_score_eligible"]] for r in ftable]
        if got != [list(map(int, r)) for r in exp["folds"]] or int(elig.sum()) != int(exp["oof_eligible"]):
            raise WLFailed(f"h{h}: bang fold/eligible {got} (tong {int(elig.sum())}) != oracle khoa {exp['folds']} (tong {exp['oof_eligible']})")
        si = inp.sample_info
        if (si["train_rows"], si["validation_all_rows"], si["validation_primary_rows"]) != (exp["train_rows"], exp["validation_all"], exp["validation_primary"]):
            raise WLFailed(f"h{h}: so hang {si} != oracle khoa {exp}")
    out: dict[str, Any] = {"horizon": h, "folds": ftable, "oof_eligible": int(elig.sum()), "sample_info": dict(inp.sample_info), "expected_checked": bool(enforce_expected and exp)}
    if frozen is not None:
        check_frozen_bridge(va, frozen[0], frozen[1])
        out["frozen_bridge"] = {"n": int(len(va)), "one_to_one": True, "current_y_exact": True}
    return out


def run_horizon(inp: HorizonInputs, hcfg: Mapping[str, Any], cfg: Mapping[str, Any], ledger: FitLedger, factory: EstimatorFactory, *, enforce_expected: bool = True,
                frozen: tuple[pd.DataFrame, np.ndarray] | None = None) -> dict[str, Any]:
    h = int(inp.horizon)
    alphas = [float(a) for a in cfg["alphas"]]
    thr, tol_rel, tie = float(cfg["event_threshold"]), float(cfg["tolerance_rel"]), float(cfg["tie_atol"])
    tr, va = inp.train, inp.val
    y_tr, cur_tr = tr["y_true"].to_numpy(float), tr["current_price"].to_numpy(float)
    z_tr = to_target(y_tr, cur_tr, "log_ratio")
    y_v, cur_v = va["y_true"].to_numpy(float), va["current_price"].to_numpy(float)
    use_tr, use_v = _routing_mask(tr["inference_mode"].astype(str).to_numpy(), hcfg["routing"]), _routing_mask(va["inference_mode"].astype(str).to_numpy(), hcfg["routing"])

    # ---- folds + eligible (truoc moi fit); oracle khoa kiem trong preflight_horizon ----
    pre = preflight_horizon(inp, hcfg, cfg, frozen=frozen, enforce_expected=enforce_expected)
    folds = make_folds(tr, h, cfg)
    masks = eligible_masks(tr, folds)
    ftable = pre["folds"]
    elig, fold_id = pooled_eligible_mask(len(tr), folds, masks)

    # ---- giai doan 1: OOF (alpha 1/2/4/8 canonical + ones-control tuong minh) ----
    arm_names: list[Any] = list(alphas) + ["ones"]
    z_oof = {a: np.full(len(tr), np.nan) for a in arm_names}
    for k, (fit_idx, score_idx) in enumerate(folds):
        X_fit, z_fit, y_fit, cur_fit = inp.X_train[fit_idx], z_tr[fit_idx], y_tr[fit_idx], cur_tr[fit_idx]
        for a in alphas:
            w, winfo = compute_event_weights(y_fit, cur_fit, a, thr)
            est = fit_arm(factory, X_fit, z_fit, w, mode="canonical", ledger=ledger, horizon=h, arm=f"alpha{alpha_key(a)}", kind=f"cv_fold{k}", extra={"fold": k, "weights": winfo})
            z_oof[a][score_idx] = predict_z(est, inp.X_train[score_idx], label=f"h{h} cv fold{k} alpha{alpha_key(a)}")
        est = fit_arm(factory, X_fit, z_fit, None, mode="explicit_ones", ledger=ledger, horizon=h, arm="ones", kind=f"cv_fold{k}", extra={"fold": k})
        z_oof["ones"][score_idx] = predict_z(est, inp.X_train[score_idx], label=f"h{h} cv fold{k} ones")
    y_o, cur_o, use_o = y_tr[elig], cur_tr[elig], use_tr[elig]
    changed_o = event_mask(y_o, cur_o, thr)
    z_o = {a: z_oof[a][elig] for a in arm_names}
    if any(not np.isfinite(v).all() for v in z_o.values()):
        raise WLFailed(f"h{h}: OOF con NaN tren hang eligible (hang eligible khong duoc cham)")
    price_pol = {a: to_price(cur_o, _policy_z(z_o[a], use_o), label=f"h{h} oof policy {a}") for a in arm_names}
    price_pure = {a: to_price(cur_o, z_o[a], label=f"h{h} oof pure {a}") for a in arm_names}
    sel = stage1_select(y_o, cur_o, {a: price_pol[a] for a in alphas}, alphas, changed_o, tol_rel=tol_rel, tie_atol=tie, threshold=thr)
    stage1_pure = {alpha_key(a): compare_to_baseline(y_o, cur_o, price_pure[1.0], price_pure[a], changed_o, tol_rel=tol_rel, threshold=thr) for a in alphas if float(a) != 1.0}
    ones_oof = {"policy": compare_to_baseline(y_o, cur_o, price_pol[1.0], price_pol["ones"], changed_o, tol_rel=tol_rel, threshold=thr),
                "pure": compare_to_baseline(y_o, cur_o, price_pure[1.0], price_pure["ones"], changed_o, tol_rel=tol_rel, threshold=thr)}
    hot_o = tr["hotel_id"].to_numpy()[elig]
    acc_tol = float(cfg["accuracy_tolerance"])
    oof_summary = {(alpha_key(a) if a != "ones" else "ones"): {"policy": arm_summary(y_o, cur_o, price_pol[a], changed_o, hotel_ids=hot_o, accuracy_tol=acc_tol, threshold=thr, z_pred=_policy_z(z_o[a], use_o)),
                                                                "pure": arm_summary(y_o, cur_o, price_pure[a], changed_o, hotel_ids=hot_o, accuracy_tol=acc_tol, threshold=thr, z_pred=z_o[a])}
                   for a in arm_names}
    # tuong phan phu da dang ky (v4 muc 2): alpha vs ones, KHONG tham gia selector
    alpha_vs_ones = {alpha_key(a): {"policy": compare_to_baseline(y_o, cur_o, price_pol["ones"], price_pol[a], changed_o, tol_rel=tol_rel, threshold=thr),
                                    "pure": compare_to_baseline(y_o, cur_o, price_pure["ones"], price_pure[a], changed_o, tol_rel=tol_rel, threshold=thr)} for a in alphas if float(a) != 1.0}
    # chan doan OOF eligible cho moi tuong phan da dang ky (khong fit them, khong cham validation cho nhanh khong phai winner)
    df_o = tr.loc[elig]
    days_o = df_o["vn_observation_date"].astype(str).to_numpy()

    def _diag(base_key: Any, arm_key: Any) -> dict[str, Any]:
        pb, pa = price_pol[base_key], price_pol[arm_key]
        ae_b, ae_a = np.abs(pb - y_o), np.abs(pa - y_o)
        return {"strata": strata_diagnostic(df_o, y_o, cur_o, pb, pa, changed_o), "concentration": concentration(hot_o, ae_b, ae_a), "per_day": per_cluster_delta(days_o, ae_b, ae_a),
                "note": "OOF eligible, policy-applied; diagnostic only (does not select or rescue)"}

    oof_diagnostics = {**{f"alpha{alpha_key(a)}_vs_alpha1": _diag(1.0, a) for a in alphas if float(a) != 1.0}, "ones_vs_alpha1": _diag(1.0, "ones"),
                       **{f"alpha{alpha_key(a)}_vs_ones": _diag("ones", a) for a in alphas if float(a) != 1.0}}
    winner = float(sel["winner"])

    # ---- fit toan-train: baseline, ones, probe, winner (neu khac 1) ----
    w_full, winfo_full = compute_event_weights(y_tr, cur_tr, 1.0, thr)
    est_base = fit_arm(factory, inp.X_train, z_tr, w_full, mode="canonical", ledger=ledger, horizon=h, arm="alpha1", kind="full_train", extra={"weights": winfo_full})
    z_base_v, z_base_tr = predict_z(est_base, inp.X_val, label=f"h{h} full alpha1 val"), predict_z(est_base, inp.X_train, label=f"h{h} full alpha1 train")
    est_ones = fit_arm(factory, inp.X_train, z_tr, None, mode="explicit_ones", ledger=ledger, horizon=h, arm="ones", kind="full_train")
    z_ones_v = predict_z(est_ones, inp.X_val, label=f"h{h} full ones val")
    est_probe = fit_arm(factory, inp.X_train, z_tr, w_full, mode="canonical", ledger=ledger, horizon=h, arm="alpha1", kind="determinism_probe", extra={"weights": winfo_full})
    z_probe_v, z_probe_tr = predict_z(est_probe, inp.X_val, label=f"h{h} probe val"), predict_z(est_probe, inp.X_train, label=f"h{h} probe train")
    repro = {"val_bitwise_equal": bool(np.array_equal(z_base_v, z_probe_v)), "train_bitwise_equal": bool(np.array_equal(z_base_tr, z_probe_tr))}
    if not (repro["val_bitwise_equal"] and repro["train_bitwise_equal"]):
        raise WLReproducibilityFailed(f"h{h}: probe tat dinh khong bang tung bit {repro}")
    z_win_v = None
    if winner != 1.0:
        w_win, winfo_win = compute_event_weights(y_tr, cur_tr, winner, thr)
        est_win = fit_arm(factory, inp.X_train, z_tr, w_win, mode="canonical", ledger=ledger, horizon=h, arm=f"alpha{alpha_key(winner)}", kind="full_train", extra={"weights": winfo_win})
        z_win_v = predict_z(est_win, inp.X_val, label=f"h{h} full winner val")

    # ---- validation (giai doan 2 + chan doan) ----
    changed_v = event_mask(y_v, cur_v, thr)
    hot_v = va["hotel_id"].to_numpy()
    price_v_pol = {"alpha1": to_price(cur_v, _policy_z(z_base_v, use_v), label=f"h{h} val base policy"), "ones": to_price(cur_v, _policy_z(z_ones_v, use_v), label=f"h{h} val ones policy")}
    price_v_pure = {"alpha1": to_price(cur_v, z_base_v, label=f"h{h} val base pure"), "ones": to_price(cur_v, z_ones_v, label=f"h{h} val ones pure")}
    if z_win_v is not None:
        price_v_pol["winner"] = to_price(cur_v, _policy_z(z_win_v, use_v), label=f"h{h} val winner policy")
        price_v_pure["winner"] = to_price(cur_v, z_win_v, label=f"h{h} val winner pure")
    z_v_pol = {"alpha1": _policy_z(z_base_v, use_v), "ones": _policy_z(z_ones_v, use_v)}
    z_v_pure = {"alpha1": z_base_v, "ones": z_ones_v}
    if z_win_v is not None:
        z_v_pol["winner"], z_v_pure["winner"] = _policy_z(z_win_v, use_v), z_win_v
    val_summary = {name: {"policy": arm_summary(y_v, cur_v, price_v_pol[name], changed_v, hotel_ids=hot_v, accuracy_tol=acc_tol, threshold=thr, z_pred=z_v_pol[name]),
                          "pure": arm_summary(y_v, cur_v, price_v_pure[name], changed_v, hotel_ids=hot_v, accuracy_tol=acc_tol, threshold=thr, z_pred=z_v_pure[name])} for name in price_v_pol}
    stage2: dict[str, Any] | None = None
    guards_pass: bool | None = None
    ci_hotel: dict[str, Any] | None = None
    if winner != 1.0:
        cmp_ = compare_to_baseline(y_v, cur_v, price_v_pol["alpha1"], price_v_pol["winner"], changed_v, tol_rel=tol_rel, threshold=thr)
        guards_pass = bool(cmp_["eligible"])
        ae_b, ae_w = np.abs(price_v_pol["alpha1"] - y_v), np.abs(price_v_pol["winner"] - y_v)
        bcfg = cfg["bootstrap"]
        days = va["vn_observation_date"].astype(str).to_numpy()
        stage2 = {"winner_alpha": winner, "guards": cmp_, "winner_vs_ones": compare_to_baseline(y_v, cur_v, price_v_pol["ones"], price_v_pol["winner"], changed_v, tol_rel=tol_rel, threshold=thr)}
        if guards_pass:
            ci_hotel = cluster_bootstrap_delta(hot_v, ae_b, ae_w, n_draws=int(bcfg["n"]), seed=int(bcfg["seed"]), percentiles=bcfg["percentiles"])
            stage2["ci_hotel"] = ci_hotel
        stage2["day_cluster_iid_bootstrap_diagnostic"] = {"note": "diagnostic only; does not select or rescue", **cluster_bootstrap_delta(days, ae_b, ae_w, n_draws=int(bcfg["n"]), seed=int(bcfg["seed"]), percentiles=bcfg["percentiles"]),
                                                          "per_day": per_cluster_delta(days, ae_b, ae_w)}
        stage2["concentration"] = concentration(hot_v, ae_b, ae_w)
        stage2["strata_winner_vs_alpha1"] = strata_diagnostic(va, y_v, cur_v, price_v_pol["alpha1"], price_v_pol["winner"], changed_v)
    ae_b1, ae_o1 = np.abs(price_v_pol["alpha1"] - y_v), np.abs(price_v_pol["ones"] - y_v)
    val_ones = {"policy": compare_to_baseline(y_v, cur_v, price_v_pol["alpha1"], price_v_pol["ones"], changed_v, tol_rel=tol_rel, threshold=thr),
                "strata": strata_diagnostic(va, y_v, cur_v, price_v_pol["alpha1"], price_v_pol["ones"], changed_v), "concentration": concentration(hot_v, ae_b1, ae_o1),
                "per_day": per_cluster_delta(va["vn_observation_date"].astype(str).to_numpy(), ae_b1, ae_o1),
                "pure": compare_to_baseline(y_v, cur_v, price_v_pure["alpha1"], price_v_pure["ones"], changed_v, tol_rel=tol_rel, threshold=thr),
                "note": "auxiliary diagnostic only; not a causal decomposition of median/tie/event effects"}
    replay = None
    if frozen is not None:
        replay = replay_diagnostic(va, z_base_v, use_v, frozen[0], frozen[1], hcfg["frozen_columns"], cfg["replay"])
    validate_ci(ci_hotel)                                              # CI khong huu han/lower>upper => WLFailed, khong thanh C1
    verdict = classify(winner_alpha=winner, guards_pass=guards_pass, ci=ci_hotel)
    oof_table = pd.DataFrame({"row_id": tr["row_id"].to_numpy(dtype=object), "fold": fold_id, "eligible": elig, **{f"z_alpha{alpha_key(a)}": z_oof[a] for a in alphas}, "z_ones": z_oof["ones"]})
    val_table = pd.DataFrame({"row_id": va["row_id"].to_numpy(dtype=object), "z_alpha1": z_base_v, "z_ones": z_ones_v, "z_probe": z_probe_v, **({"z_winner": z_win_v} if z_win_v is not None else {})})
    return {"horizon": h, "model": hcfg["model"], "matrix": hcfg["matrix"], "sample_info": dict(inp.sample_info), "folds": ftable, "oof_eligible": int(elig.sum()),
            "stage1": {**sel, "pure_vs_alpha1": stage1_pure, "ones_vs_alpha1": ones_oof, "alpha_vs_ones": alpha_vs_ones, "summary_by_arm": oof_summary, "diagnostics": oof_diagnostics}, "winner_alpha": winner,
            "reproducibility_probe": repro, "validation": {"summary_by_arm": val_summary, "stage2": stage2, "ones_vs_alpha1": val_ones, "replay": replay},
            "verdict": verdict, "fits_used": ledger.count(h), "_tables": {"oof": oof_table, "validation": val_table}}
