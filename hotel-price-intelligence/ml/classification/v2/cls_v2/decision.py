"""Bang quyet dinh claim classification v2 (PLAN-LOCK r1 §7 + GPT 44/48) — ham thuan, khong cham du lieu.

Status ky thuat (`TECH_FAIL`/`INCOMPLETE`/`FAILED_UPSTREAM`) tach rieng, KHONG gan C0. Panel day du (usable + contract_complete) moi cho C2/C3. Panel thieu/contract chua du:
chay classification day du => so voi C0/C1 (tinh duoc): Delta_val > 0 => `C1_diagnostic`, Delta_val <= 0 huu han => `C0`, khong tinh duoc => `not_evaluable`; comparator confirmatory `not_evaluable`.
C3 = C2 + test gate CUNG comparator khoa: Delta_test >= +0.02, can duoi CI95 > 0, moi lop support > 0 va recall huu han > 0 o CA validation VA test, + holdout hop le (runner chi tra `C3_if_confirmed`).
"""
from __future__ import annotations

from typing import Any, Mapping

CLASSES = ("down", "stable", "up")


def _recalls_ok(summary: Mapping[str, Any] | None) -> bool:
    if not summary:
        return False
    for c in CLASSES:
        sup = (summary.get("support") or {}).get(c)
        rec = ((summary.get("per_class") or {}).get(c) or {}).get("recall")
        if sup is None or sup <= 0 or rec is None or not (rec > 0):
            return False
    return True


def delta_gate(delta: float | None, ci95: list[float] | None, practical: float, *, champion_summary: Mapping[str, Any] | None) -> dict[str, Any]:
    reasons: list[str] = []
    if delta is None:
        reasons.append("delta_not_computable")
    elif delta < practical:
        reasons.append("delta_below_practical")
    if ci95 is None:
        reasons.append("ci_undefined")
    elif not (ci95[0] > 0):
        reasons.append("ci_lower_not_positive")
    if not _recalls_ok(champion_summary):
        reasons.append("class_support_or_recall_not_positive")
    return {"passed": not reasons, "reasons": reasons}


def classify_claim(*, technical_status: str | None, branch: str, panel_state: str, val_delta: float | None, val_gate: Mapping[str, Any] | None, test: Mapping[str, Any] | None,
                   practical: float = 0.02) -> dict[str, Any]:
    """`panel_state`: full | partial | unavailable. `test`: None (chua mo) hoac {computed, same_comparator, delta, ci95, champion_summary_test, champion_summary_val}."""
    if technical_status:
        return {"status": technical_status, "claim_level": None, "test_status": None, "reasons": [technical_status.lower()]}
    if branch == "fixed":
        return {"status": "ok", "claim_level": "fixed_not_tuned", "test_status": None, "reasons": ["h14_fixed_branch_no_claim"]}
    if val_delta is None:
        return {"status": "ok", "claim_level": "not_evaluable", "test_status": None, "reasons": ["validation_delta_not_computable"]}
    if panel_state != "full":
        level = "C1_diagnostic" if val_delta > 0 else "C0"
        return {"status": "ok", "claim_level": level, "test_status": "not_evaluable", "reasons": [f"panel_{panel_state}_confirmatory_comparator_not_evaluable"]}
    gate_ok = bool(val_gate and val_gate.get("passed"))
    level = "C2" if gate_ok else ("C1" if val_delta > 0 else "C0")
    out: dict[str, Any] = {"status": "ok", "claim_level": level, "test_status": None, "reasons": list((val_gate or {}).get("reasons") or [])}
    if not gate_ok or test is None:
        return out
    if not test.get("computed") or not test.get("same_comparator"):
        out["test_status"] = "not_evaluable"
        return out
    td = test.get("delta")
    tgate = delta_gate(td, test.get("ci95"), practical, champion_summary=test.get("champion_summary_test"))
    if tgate["passed"] and _recalls_ok(test.get("champion_summary_val")):
        out.update(claim_level="C3_if_confirmed", test_status="gate_passed")
    elif td is not None and td > 0:
        out["test_status"] = "positive_on_holdout_below_gate"
    else:
        out["test_status"] = "not_reproduced_on_holdout"
    out["test_gate"] = tgate
    return out
