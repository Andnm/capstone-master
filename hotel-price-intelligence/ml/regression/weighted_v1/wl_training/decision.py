"""Bang quyet dinh lop ket qua (protocol muc 7) - ham thuan, khong cham du lieu.

Lop: C0-OOF (khong alpha du dieu kien o giai doan 1), C0-VAL (winner da khoa truot guard o validation), C1 (dat guard; CI hotel can duoi <= 0 hoac undefined),
C2 (dat guard, can duoi CI hotel > 0), FAILED / FAILED_REPRODUCIBILITY (loi ky thuat: KHONG gan lop C; loi ky thuat != C0). Tran la C2; khong co C3 o thread nay.
"""
from __future__ import annotations

from typing import Any, Mapping

STATEMENTS = {
    "C0-OOF": "no weighted variant met the no-harm conditions on the development OOF; training without weights is kept",
    "C0-VAL": "the locked candidate did not keep the no-harm conditions on the development validation",
    "C1": "exploratory candidate; see the CI reason for what can be said",
    "C2": "on development validation (environment drift from the pinned runtime) the improvement has a hotel-cluster CI excluding 0 at the fixed configuration; development scope only",
    "FAILED": "run did not complete",
    "FAILED_REPRODUCIBILITY": "run did not complete: the deterministic probe was not bitwise equal",
}


def classify(*, winner_alpha: float | None, guards_pass: bool | None, ci: Mapping[str, Any] | None, technical_failure: str | None = None,
             reproducibility_failure: bool = False) -> dict[str, Any]:
    if reproducibility_failure:
        return {"class": "FAILED_REPRODUCIBILITY", "reason": technical_failure or "probe_not_bitwise_equal", "statement": STATEMENTS["FAILED_REPRODUCIBILITY"], "ceiling": None}
    if technical_failure:
        return {"class": "FAILED", "reason": technical_failure, "statement": STATEMENTS["FAILED"], "ceiling": None}
    if winner_alpha is None or float(winner_alpha) == 1.0:
        return {"class": "C0-OOF", "reason": "no_alpha_eligible_in_oof", "statement": STATEMENTS["C0-OOF"], "ceiling": "C2"}
    if not guards_pass:           # False hoac None (khong danh gia duoc) => khong dat
        return {"class": "C0-VAL", "reason": "winner_failed_or_not_evaluable_guards_on_validation", "statement": STATEMENTS["C0-VAL"], "ceiling": "C2"}
    if ci is None or ci.get("status") != "ok" or ci.get("ci_lower") is None or ci.get("ci_upper") is None:
        return {"class": "C1", "reason": "ci_undefined", "detail": (ci or {}).get("reason", "ci_missing"), "statement": STATEMENTS["C1"], "ceiling": "C2"}
    lower, upper = float(ci["ci_lower"]), float(ci["ci_upper"])
    if lower > 0.0:
        return {"class": "C2", "reason": "ci_lower_positive", "statement": STATEMENTS["C2"], "ceiling": "C2", "ci": [lower, upper]}
    if upper < 0.0:
        detail = "ci_entirely_negative"
        say = "winner is worse than the baseline at the CI level (interval below 0)"
    else:
        detail = "ci_contains_zero"
        say = "improvement cannot be distinguished from 0"
    return {"class": "C1", "reason": "ci_lower_not_positive", "detail": detail, "statement": say, "ceiling": "C2", "ci": [lower, upper]}
