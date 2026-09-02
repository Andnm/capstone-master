# Unit tests for dead-link classification and registry integrity in the quality monitor
import importlib.util
from pathlib import Path

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "daily_quality_monitor.py"
_spec = importlib.util.spec_from_file_location("daily_quality_monitor", _SCRIPT_PATH)
daily_quality_monitor = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(daily_quality_monitor)


def test_classify_dead_link_rows_json_null_is_legacy_not_confirmed():
    rows = [
        {"hotel_name_hint": "Mac Valley", "checkin_date": "2026-09-17", "has_evidence": False, "probe_verdict": None},
    ]
    confirmed, legacy = daily_quality_monitor._classify_dead_link_rows(rows)
    assert confirmed == []
    assert legacy == ["Mac Valley@2026-09-17"]


def test_classify_dead_link_rows_verdict_confirmed_is_confirmed():
    rows = [
        {"hotel_name_hint": "Hotel A", "checkin_date": "2026-09-20", "has_evidence": True, "probe_verdict": "confirmed"},
    ]
    confirmed, legacy = daily_quality_monitor._classify_dead_link_rows(rows)
    assert confirmed == ["Hotel A@2026-09-20"]
    assert legacy == []


def test_classify_dead_link_rows_other_verdict_is_neither_confirmed_nor_legacy():
    rows = [
        {"hotel_name_hint": "Hotel B", "checkin_date": "2026-09-21", "has_evidence": True, "probe_verdict": "not_confirmed"},
    ]
    confirmed, legacy = daily_quality_monitor._classify_dead_link_rows(rows)
    assert confirmed == []
    assert legacy == []


def test_classify_dead_link_rows_mixed_batch():
    rows = [
        {"hotel_name_hint": "Confirmed Hotel", "checkin_date": "2026-09-20", "has_evidence": True, "probe_verdict": "confirmed"},
        {"hotel_name_hint": "Legacy Hotel", "checkin_date": "2026-09-17", "has_evidence": False, "probe_verdict": None},
    ]
    confirmed, legacy = daily_quality_monitor._classify_dead_link_rows(rows)
    assert confirmed == ["Confirmed Hotel@2026-09-20"]
    assert legacy == ["Legacy Hotel@2026-09-17"]
