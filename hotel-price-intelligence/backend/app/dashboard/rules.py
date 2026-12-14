# Stdlib price-change, direction threshold and peer-group rules shared with the builder
from __future__ import annotations

import math

DIRECTION_THRESHOLD_PCT = 2.0
SUPPORTED_HORIZONS: tuple[int, ...] = (1, 3)
UNSUPPORTED_HORIZONS: tuple[int, ...] = (7, 14)

MIN_GROUP_SIZE = 5
MAX_PEERS = 15
REVIEW_BAND_TENTHS = 5
POSITION_ALERT_PCT = 15.0
MARKET_ALERT_PCT = DIRECTION_THRESHOLD_PCT


def pct_change(current: float, predicted: float) -> float:
    if not (math.isfinite(current) and current > 0 and math.isfinite(predicted)):
        raise ValueError(f"pct_change: giá không hợp lệ current={current!r} predicted={predicted!r}")
    return 100.0 * (predicted - current) / current


def direction_from_pct(pct: float) -> str:
    if not math.isfinite(pct):
        raise ValueError(f"direction_from_pct: pct không hữu hạn: {pct!r}")
    if pct > DIRECTION_THRESHOLD_PCT:
        return "up"
    if pct < -DIRECTION_THRESHOLD_PCT:
        return "down"
    return "stable"


def tenths_from_score(score: float | int | str | None) -> int | None:
    from decimal import Decimal

    if score is None:
        return None
    scaled = Decimal(str(score)) * 10
    if scaled != scaled.to_integral_value():
        raise ValueError(f"review score có hơn 1 chữ số thập phân: {score!r}")
    value = int(scaled)
    if not 0 <= value <= 100:
        raise ValueError(f"review score ngoài [0, 10]: {score!r}")
    return value


def semantic_config() -> dict:
    return {
        "pctUnit": "percentage_points",
        "direction": {"thresholdPct": DIRECTION_THRESHOLD_PCT, "comparison": "strict: > +T up, < -T down, else stable; unrounded"},
        "horizons": {"served": list(SUPPORTED_HORIZONS), "unsupported": list(UNSUPPORTED_HORIZONS), "leadPolicy": "lead_time >= horizon"},
        "compset": {"scope": "same city, same check-in, quote at as-of", "bandTenths": REVIEW_BAND_TENTHS, "maxPeers": MAX_PEERS, "minGroupSize": MIN_GROUP_SIZE,
                    "reviewRepresentation": "integer tenths", "aggregation": "median", "noWidening": True},
        "alerts": {"positionPct": POSITION_ALERT_PCT, "positionComparison": ">=", "marketPct": MARKET_ALERT_PCT, "marketComparison": ">"},
    }
