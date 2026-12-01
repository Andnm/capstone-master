"""Chon finalist/nominee (protocol muc 7): quy tac hoa CO mau so, so voi `best` toan cuc (khong chuoi cap), roi it tham so hon, roi ID candidate nho hon (thu tu khoa trong config).

Voi moi candidate `lift_c = 1 - MAE_c / MAE_persistence` tren DUNG ID chung; hoa neu `best - lift_c <= tie_atol` (tuong duong chenh MAE <= tie_atol * MAE_persistence).
MAE_persistence = 0 => lift khong xac dinh (khong chia 0): chon MAE nho nhat, chi EXACT equality moi qua tie-break tham so/ID.
Validation KHONG tham gia chon.
"""
from __future__ import annotations

import math
from typing import Any, Sequence

from .common import DLInvalid

SEQUENCE_FAMILIES = ("lstm", "transformer")


def select_best(cands: Sequence[dict[str, Any]], mae_persistence: float, tie_atol: float) -> dict[str, Any]:
    """`cands`: {id, order, n_params, mae}. Tra {winner, tie_group, best_lift|None, mode: 'lift'|'mae_exact', ...}."""
    if not cands:
        raise DLInvalid("select_best: khong co candidate")
    for c in cands:
        if not math.isfinite(c["mae"]):
            raise DLInvalid(f"select_best: MAE khong huu han cho {c['id']}")
    if mae_persistence > 0 and math.isfinite(mae_persistence):
        lifts = {c["id"]: 1.0 - c["mae"] / mae_persistence for c in cands}
        best = max(lifts.values())
        group = [c for c in cands if best - lifts[c["id"]] <= tie_atol]
        mode = "lift"
    else:
        best_mae = min(c["mae"] for c in cands)
        group = [c for c in cands if c["mae"] == best_mae]
        lifts = {c["id"]: None for c in cands}
        best = None
        mode = "mae_exact"
    group.sort(key=lambda c: (c["n_params"], c["order"]))
    winner = group[0]
    return {"winner": winner["id"], "tie_group": [c["id"] for c in sorted(group, key=lambda c: (c["n_params"], c["order"]))], "best_lift": best, "mode": mode,
            "lifts": lifts, "tie_atol": tie_atol}


def family_finalists(scores: Sequence[dict[str, Any]], mae_persistence: float, tie_atol: float) -> dict[str, dict[str, Any]]:
    """`scores`: {id, family, order, n_params, mae}. Finalist moi ho = select_best trong ho."""
    out: dict[str, dict[str, Any]] = {}
    for family in sorted({s["family"] for s in scores}):
        group = [s for s in scores if s["family"] == family]
        pick = select_best(group, mae_persistence, tie_atol)
        out[family] = {"candidate": pick["winner"], "selection": pick}
    return out


def nominee(finalists: dict[str, dict[str, Any]], scores: Sequence[dict[str, Any]], mae_persistence: float, tie_atol: float, *, families: Sequence[str] | None = None) -> dict[str, Any]:
    """NN nominee toan cuc (families=None) hoac sequence_nominee (families=SEQUENCE_FAMILIES): finalist co diem OOF tot nhat; alias cua mot finalist, khong them fit."""
    by_id = {s["id"]: s for s in scores}
    pool = [by_id[f["candidate"]] for fam, f in finalists.items() if families is None or fam in families]
    if not pool:
        raise DLInvalid("nominee: khong co finalist trong pham vi")
    pick = select_best(pool, mae_persistence, tie_atol)
    return {"candidate": pick["winner"], "selection": pick}
