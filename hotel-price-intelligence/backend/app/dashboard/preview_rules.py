"""Hằng số của chế độ XEM THỬ mô hình, dùng chung cho builder (ml_serving) và API (dashboard). Chỉ stdlib.

Chế độ xem thử không thay đổi luật phục vụ: `rules.semantic_config()` của snapshot chính giữ nguyên.
"""
from __future__ import annotations

from . import rules

SNAPSHOT_SCHEMA = "preview-snapshot-1"
PREDICTIONS_SCHEMA = "preview-predictions-1"
EVALUATION_SCHEMA = "preview-evaluation-2"
HORIZONS: tuple[int, ...] = (1, 3, 7, 14)
SIGNAL_HORIZONS: tuple[int, ...] = (1, 3)
SIGNAL_THRESHOLD_PCT = 2.0
SIGNAL_CODES: tuple[str, ...] = ("wait", "book", "insufficient")
STATUS: dict[int, str] = {1: "trial", 3: "trial", 7: "exploratory", 14: "fixed_not_tuned"}


def semantic_config() -> dict:
    return {
        "schema": SNAPSHOT_SCHEMA,
        "horizons": list(HORIZONS),
        "status": {str(h): STATUS[h] for h in HORIZONS},
        "leadPolicy": "lead_time >= horizon",
        "direction": rules.semantic_config()["direction"],
        "signal": {"rule": "decision_d0.model_rule", "horizons": list(SIGNAL_HORIZONS), "thresholdPct": SIGNAL_THRESHOLD_PCT,
                   "comparison": "wait iff min((forecast-current)/current) < -T/100 over needed horizons", "missingForecast": "insufficient", "lead0": "book"},
    }
