"""Cong claim + lop ket qua (protocol muc 8): ham TOAN PHAN, uu tien TECH_FAIL/INCOMPLETE > C0 > C1 (ma ly do day du) > validation_gate_met (pending_test) -> C2/C1 sau test.

Tran C2 (dev, test da lo); C3 chi voi holdout sach sau rebuild. Trial cuc bo: `trial_only/not_evaluated` (khong co C0/C1/C2). Margin 2% tinh tu so CHUA lam tron.
"""
from __future__ import annotations

import math
from typing import Any

from .common import DLInvalid

MARGIN = 0.02
TECH_STATUSES = ("TECH_FAIL", "INCOMPLETE")


def _ci_state(ci: dict[str, Any] | None) -> str:
    """'undefined' | 'lower_positive' | 'entirely_negative' | 'contains_zero' (CI95 cua delta MAE). CI dao nguoc/vo han/NaN => DLInvalid (khong im lang)."""
    if not ci or ci.get("undefined") or ci.get("ci_lower") is None or ci.get("ci_upper") is None:
        return "undefined"
    lo, hi, obs = ci["ci_lower"], ci["ci_upper"], ci.get("observed")
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (lo, hi)) or (obs is not None and not math.isfinite(obs)):
        raise DLInvalid("CI khong huu han/NaN")
    if lo > hi:
        raise DLInvalid(f"CI dao nguoc: [{lo}, {hi}]")
    if ci["ci_lower"] > 0:
        return "lower_positive"
    if ci["ci_upper"] < 0:
        return "entirely_negative"
    return "contains_zero"


def validation_gate(*, mae_nn: float, mae_hgb: float | None, mae_pers: float, delta_pers_ci: dict[str, Any] | None, delta_hgb_ci: dict[str, Any] | None, seed_maes: list[float],
                    run_ok: bool, margin: float = MARGIN, expected_n_seeds: int | None = None) -> dict[str, Any]:
    reasons: list[str] = []
    for name, v in (("mae_nn", mae_nn), ("mae_pers", mae_pers)):
        if not (isinstance(v, (int, float)) and math.isfinite(v)):
            raise DLInvalid(f"validation_gate: {name} khong huu han")
    if expected_n_seeds is not None and len(seed_maes) != int(expected_n_seeds):
        raise DLInvalid(f"validation_gate: so seed {len(seed_maes)} != {expected_n_seeds} (production can dung 3)")
    if any(not (isinstance(m, (int, float)) and math.isfinite(m)) for m in seed_maes):
        raise DLInvalid("validation_gate: MAE theo seed khong huu han")
    # G_pers
    st = _ci_state(delta_pers_ci)
    g_pers = st == "lower_positive"
    pers_reasons = []
    if st == "undefined":
        pers_reasons.append("undefined_support")
    else:
        if delta_pers_ci["observed"] <= 0:
            pers_reasons.append("point_not_positive")
        if not g_pers:
            pers_reasons.append("ci_lower_not_positive")
    # G_margin
    margin_evaluable = bool(mae_hgb is not None and math.isfinite(mae_hgb) and mae_hgb > 0 and math.isfinite(mae_nn))               # mae_hgb=None: comparator HGB vang => cac cong HGB khong dat, van co G_pers
    gain = (1.0 - mae_nn / mae_hgb) if margin_evaluable else None
    g_margin = bool(margin_evaluable and gain >= margin)
    if not margin_evaluable:
        reasons.append("undefined_support")
    elif gain <= 0:
        reasons.append("no_point_gain_vs_hgb")
    elif not g_margin:
        reasons.append("gain_below_margin")
    # G_ci
    sh = _ci_state(delta_hgb_ci)
    g_ci = sh == "lower_positive"
    if sh == "undefined":
        reasons.append("undefined_support")
    elif sh == "entirely_negative":
        reasons.append("ci_entirely_negative")
    elif sh == "contains_zero":
        reasons.append("ci_lower_not_positive_contains0")
    # G_seed
    g_seed = bool(seed_maes) and all(math.isfinite(m) and m < mae_hgb for m in seed_maes) if (mae_hgb is not None and math.isfinite(mae_hgb)) else False
    if not g_seed:
        reasons.append("seed_instability")
    gates = {"G_pers": g_pers, "G_margin": g_margin, "G_ci": g_ci, "G_seed": g_seed, "G_run": bool(run_ok)}
    return {"gates": gates, "gain_vs_hgb": gain, "pers_reasons": pers_reasons, "hgb_reasons": sorted(set(reasons)), "delta_pers_state": st, "delta_hgb_state": sh}


def classify_validation(*, tech_status: str, gate: dict[str, Any] | None) -> dict[str, Any]:
    """Lop o giai doan validation: TECH_FAIL/INCOMPLETE > C0 > C1 > validation_gate_met (pending_test)."""
    if tech_status in TECH_STATUSES:
        return {"class": tech_status, "stage": "final", "reasons": [tech_status]}
    if tech_status != "ok" or gate is None:
        return {"class": "INCOMPLETE", "stage": "final", "reasons": ["tech_status_unknown"]}
    g = gate["gates"]
    if not g["G_run"]:
        return {"class": "TECH_FAIL", "stage": "final", "reasons": ["run_not_ok"]}
    if not g["G_pers"]:
        return {"class": "C0", "stage": "final", "reasons": list(gate["pers_reasons"])}
    if g["G_margin"] and g["G_ci"] and g["G_seed"]:
        return {"class": "validation_gate_met", "stage": "pending_test", "reasons": []}
    return {"class": "C1", "stage": "final", "reasons": list(gate["hgb_reasons"])}


def finalize_after_test(validation_class: dict[str, Any], test_delta_point: float | None) -> dict[str, Any]:
    """Sau test: gate_met + diem uoc luong test cua delta MAE(HGB - NN) > 0 => C2 (dev conditional gain); nguoc lai C1 + test_guard_fail. Cac lop khac giu nguyen."""
    if validation_class["class"] != "validation_gate_met":
        return dict(validation_class)
    if test_delta_point is not None and math.isfinite(test_delta_point) and test_delta_point > 0:
        return {"class": "C2", "stage": "final", "reasons": [], "note": "dev conditional gain; test da lo, khong phai xac nhan doc lap"}
    return {"class": "C1", "stage": "final", "reasons": ["test_guard_fail"]}


def trial_class() -> dict[str, Any]:
    return {"class": "trial_only/not_evaluated", "stage": "trial", "reasons": []}


def finalize_after_test_v2(validation_class: dict[str, Any], *, gain_vs_hgb: float | None, delta_ci: dict[str, Any] | None, delta_point: float | None, margin: float = MARGIN,
                           holdout_valid: bool = True, contract_complete: bool = True) -> dict[str, Any]:
    """[v2] Lop SAU TEST (PLAN-LOCK r1 §6; chi nhanh CV da `validation_gate_met`): `C3_if_confirmed` neu test dat margin (>= 0,02 so chua lam tron) VA can duoi CI ΔMAE(HGB pure − NN) > 0 VA holdout hop le
    (exposure ledger: EVAL-LOCK truoc test, test mo mot lan) VA run `contract_complete`; `C2` neu diem uoc luong test ΔMAE > 0 nhung chua du dieu kien tren; con lai `C1` + `test_guard_fail`.
    Lop khac giu nguyen. `C3_if_confirmed` KHONG phai xac nhan: can PASS RESULTS + exposure audit (khong tu tuyen bo)."""
    if validation_class["class"] != "validation_gate_met":
        return dict(validation_class)
    state = _ci_state(delta_ci)
    margin_ok = bool(gain_vs_hgb is not None and math.isfinite(gain_vs_hgb) and gain_vs_hgb >= margin)
    if margin_ok and state == "lower_positive" and holdout_valid and contract_complete:
        return {"class": "C3_if_confirmed", "stage": "final", "reasons": [], "note": "can PASS RESULTS + exposure audit; khong phai xac nhan doc lap"}
    if delta_point is not None and math.isfinite(delta_point) and delta_point > 0:
        why = []
        if not margin_ok:
            why.append("test_margin_not_met")
        if state != "lower_positive":
            why.append(f"test_ci_{state}")
        if not holdout_valid:
            why.append("holdout_not_valid")
        if not contract_complete:
            why.append("contract_incomplete")
        return {"class": "C2", "stage": "final", "reasons": why, "note": "diem uoc luong test ΔMAE > 0 nhung chua du dieu kien C3"}
    return {"class": "C1", "stage": "final", "reasons": ["test_guard_fail"]}
