# Finalist and nominee selection with tie-break rules for deep learning candidates
from __future__ import annotations

import math
from typing import Any, Sequence

from .common import DLInvalid

SEQUENCE_FAMILIES = ("lstm", "transformer")


def select_best(cands: Sequence[dict[str, Any]], mae_persistence: float, tie_atol: float) -> dict[str, Any]:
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
    out: dict[str, dict[str, Any]] = {}
    for family in sorted({s["family"] for s in scores}):
        group = [s for s in scores if s["family"] == family]
        pick = select_best(group, mae_persistence, tie_atol)
        out[family] = {"candidate": pick["winner"], "selection": pick}
    return out


def nominee(finalists: dict[str, dict[str, Any]], scores: Sequence[dict[str, Any]], mae_persistence: float, tie_atol: float, *, families: Sequence[str] | None = None) -> dict[str, Any]:
    by_id = {s["id"]: s for s in scores}
    pool = [by_id[f["candidate"]] for fam, f in finalists.items() if families is None or fam in families]
    if not pool:
        raise DLInvalid("nominee: khong co finalist trong pham vi")
    pick = select_best(pool, mae_persistence, tie_atol)
    return {"candidate": pick["winner"], "selection": pick}
