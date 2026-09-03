# Unit tests for the anomaly signal detector and its four signal types
import importlib.util
import sys
from datetime import datetime, timedelta
from pathlib import Path

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "recompute_anomalies.py"
_spec = importlib.util.spec_from_file_location("recompute_anomalies", _SCRIPT_PATH)
recompute_anomalies = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = recompute_anomalies
_spec.loader.exec_module(recompute_anomalies)
apply_rule = recompute_anomalies.apply_rule
compute_decisions = recompute_anomalies.compute_decisions

_BASE_TIME = datetime(2026, 9, 1, 0, 30)
_REC = 0


def _row(hotel_id, room_key, item_id, day_offset, checkin_date, price, *, is_sold_out=False):
    global _REC
    _REC += 1
    return {
        "record_id": _REC,
        "hotel_id": hotel_id,
        "room_identity_key": room_key,
        "crawl_run_item_id": item_id,
        "observed_at": _BASE_TIME + timedelta(days=day_offset),
        "checkin_date": checkin_date,
        "price_per_night": price,
        "is_sold_out": is_sold_out,
    }


_CHECKIN_A = datetime(2026, 10, 1).date()
_CHECKIN_B = datetime(2026, 10, 8).date()
_CHECKIN_C = datetime(2026, 10, 15).date()


def _status(decisions, record_id):
    return decisions[record_id][0]


def test_lumina_always_high_room_stays_suspected_persistence_alone_not_confirmed():
    rows = []
    r1 = _row("lumina", "suite", 101, 0, _CHECKIN_A, 90_000_000)
    rows += [r1, _row("lumina", "deluxe", 101, 0, _CHECKIN_A, 3_000_000),
             _row("lumina", "standard", 101, 0, _CHECKIN_A, 2_800_000)]
    r2 = _row("lumina", "suite", 102, 1, _CHECKIN_B, 90_000_000)
    rows += [r2, _row("lumina", "deluxe", 102, 1, _CHECKIN_B, 3_100_000),
             _row("lumina", "standard", 102, 1, _CHECKIN_B, 2_900_000)]
    r3 = _row("lumina", "suite", 103, 2, _CHECKIN_A, 90_000_000)
    rows += [r3, _row("lumina", "deluxe", 103, 2, _CHECKIN_A, 3_050_000),
             _row("lumina", "standard", 103, 2, _CHECKIN_A, 2_950_000)]

    decisions, counts = compute_decisions(rows)

    assert _status(decisions, r1["record_id"]) == "suspected"
    assert decisions[r1["record_id"]][1] == "contextual_high"
    assert _status(decisions, r2["record_id"]) == "suspected"
    assert _status(decisions, r3["record_id"]) == "suspected"
    assert decisions[r3["record_id"]][1] == "persistent_contextual_high"
    assert counts.get("confirmed", 0) == 0


def test_broad_hotel_wide_surge_stays_normal():
    rows = [
        _row("roma", "ocean_view", 201, 0, _CHECKIN_A, 50_000_000),
        _row("roma", "city_view", 201, 0, _CHECKIN_A, 45_000_000),
        _row("roma", "garden_view", 201, 0, _CHECKIN_A, 48_000_000),
    ]
    decisions, _ = compute_decisions(rows)
    for r in rows:
        assert _status(decisions, r["record_id"]) == "normal"


def test_temporal_spike_with_context_high_confirms_immediately():
    rows = []
    for day in range(5):
        iid = 300 + day
        rows.append(_row("hotelx", "deluxe", iid, day, _CHECKIN_A, 3_000_000))
        rows.append(_row("hotelx", "standard", iid, day, _CHECKIN_A, 2_800_000))
        rows.append(_row("hotelx", "economy", iid, day, _CHECKIN_A, 2_500_000))
    spike = _row("hotelx", "deluxe", 399, 10, _CHECKIN_A, 25_000_000)
    rows.append(spike)
    rows.append(_row("hotelx", "standard", 399, 10, _CHECKIN_A, 2_900_000))
    rows.append(_row("hotelx", "economy", 399, 10, _CHECKIN_A, 2_600_000))

    decisions, _ = compute_decisions(rows)
    assert _status(decisions, spike["record_id"]) == "confirmed"
    assert decisions[spike["record_id"]][1] == "high_price_outlier"


def test_different_checkin_dates_do_not_contaminate_each_others_temporal_history():
    rows = []
    for day in range(4):
        iid = 500 + day
        rows.append(_row("phutho", "std_room", iid, day, _CHECKIN_A, 300_000))
        rows.append(_row("phutho", "sib1", iid, day, _CHECKIN_A, 280_000))
        rows.append(_row("phutho", "sib2", iid, day, _CHECKIN_A, 290_000))
    y_records = []
    for day in range(4, 7):
        iid = 600 + day
        r = _row("phutho", "std_room", iid, day, _CHECKIN_B, 10_000_000 + day * 10_000)
        y_records.append(r)
        rows.append(r)
        rows.append(_row("phutho", "sib1", iid, day, _CHECKIN_B, 290_000))
        rows.append(_row("phutho", "sib2", iid, day, _CHECKIN_B, 300_000))

    decisions, _ = compute_decisions(rows)

    third_y = y_records[2]
    assert _status(decisions, third_y["record_id"]) in ("suspected", "insufficient_evidence")
    assert decisions[third_y["record_id"]][1] != "high_price_outlier"


def test_legitimate_low_price_not_caught_by_symmetric_rule():
    cheap = _row("hoteld", "promo_room", 401, 0, _CHECKIN_A, 1_000_000)
    rows = [
        cheap,
        _row("hoteld", "deluxe", 401, 0, _CHECKIN_A, 3_000_000),
        _row("hoteld", "standard", 401, 0, _CHECKIN_A, 2_900_000),
    ]
    decisions, _ = compute_decisions(rows)
    assert _status(decisions, cheap["record_id"]) == "normal"


def test_price_below_absolute_floor_is_confirmed_implausible_low():
    tiny = _row("hotele", "solo_room", 501, 0, _CHECKIN_A, 40_000)
    rows = [tiny]
    decisions, _ = compute_decisions(rows)
    assert decisions[tiny["record_id"]] == ("confirmed", "implausible_low")


def test_single_room_type_in_hotel_is_insufficient_evidence():
    only = _row("hotelf", "only_room", 601, 0, _CHECKIN_A, 50_000_000)
    rows = [only]
    decisions, _ = compute_decisions(rows)
    assert decisions[only["record_id"]] == ("insufficient_evidence", None)


def test_multiple_rate_plans_do_not_inflate_context_for_sibling_room():
    x1 = _row("hotelg", "room_x", 701, 0, _CHECKIN_A, 2_000_000)
    x2 = _row("hotelg", "room_x", 701, 0, _CHECKIN_A, 2_200_000)
    x3 = _row("hotelg", "room_x", 701, 0, _CHECKIN_A, 2_400_000)
    y = _row("hotelg", "room_y", 701, 0, _CHECKIN_A, 2_100_000)
    z = _row("hotelg", "room_z", 701, 0, _CHECKIN_A, 1_900_000)
    rows = [x1, x2, x3, y, z]

    decisions, _ = compute_decisions(rows)
    for r in (x1, x2, x3):
        assert _status(decisions, r["record_id"]) == "normal"
    assert _status(decisions, y["record_id"]) == "normal"
    assert _status(decisions, z["record_id"]) == "normal"


def test_not_applicable_for_sold_out_and_null_price_and_null_room_key():
    sold_out = _row("hotelh", "deluxe", 801, 0, _CHECKIN_A, None, is_sold_out=True)
    null_price = _row("hotelh", "standard", 801, 0, _CHECKIN_A, None)
    null_room_key = _row("hotelh", None, 801, 0, _CHECKIN_A, 3_000_000)
    valid = _row("hotelh", "suite", 801, 0, _CHECKIN_A, 3_100_000)
    rows = [sold_out, null_price, null_room_key, valid]

    decisions, counts = compute_decisions(rows)
    assert decisions[sold_out["record_id"]] == ("not_applicable", None)
    assert decisions[null_price["record_id"]] == ("not_applicable", None)
    assert decisions[null_room_key["record_id"]] == ("not_applicable", None)
    assert counts["not_applicable"] == 3
    assert _status(decisions, valid["record_id"]) == "insufficient_evidence"


def test_future_observation_does_not_change_past_record_flags():
    rows_past = []
    r1 = _row("lumina2", "suite", 901, 0, _CHECKIN_A, 90_000_000)
    rows_past += [r1, _row("lumina2", "deluxe", 901, 0, _CHECKIN_A, 3_000_000),
                  _row("lumina2", "standard", 901, 0, _CHECKIN_A, 2_800_000)]
    r2 = _row("lumina2", "suite", 902, 1, _CHECKIN_B, 90_000_000)
    rows_past += [r2, _row("lumina2", "deluxe", 902, 1, _CHECKIN_B, 3_100_000),
                  _row("lumina2", "standard", 902, 1, _CHECKIN_B, 2_900_000)]

    decisions_before, _ = compute_decisions(rows_past)
    status_before_r1 = decisions_before[r1["record_id"]]
    status_before_r2 = decisions_before[r2["record_id"]]

    rows_future = list(rows_past)
    r3 = _row("lumina2", "suite", 903, 2, _CHECKIN_C, 90_000_000)
    rows_future += [r3, _row("lumina2", "deluxe", 903, 2, _CHECKIN_C, 3_050_000),
                     _row("lumina2", "standard", 903, 2, _CHECKIN_C, 2_950_000)]

    decisions_after, _ = compute_decisions(rows_future)
    assert decisions_after[r1["record_id"]] == status_before_r1
    assert decisions_after[r2["record_id"]] == status_before_r2


def test_compute_decisions_is_idempotent_and_reversible():
    rows = []
    r1 = _row("hoteli", "suite", 1001, 0, _CHECKIN_A, 90_000_000)
    rows += [r1, _row("hoteli", "deluxe", 1001, 0, _CHECKIN_A, 3_000_000),
             _row("hoteli", "standard", 1001, 0, _CHECKIN_A, 2_800_000)]

    decisions_a, _ = compute_decisions(rows)
    decisions_b, _ = compute_decisions(rows)
    assert decisions_a == decisions_b

    rows_fixed = [dict(r) for r in rows]
    for r in rows_fixed:
        if r["room_identity_key"] == "suite":
            r["price_per_night"] = 3_050_000
    decisions_fixed, _ = compute_decisions(rows_fixed)
    fixed_status = decisions_fixed[r1["record_id"]]
    assert fixed_status[0] == "normal"


def test_apply_rule_matrix_direct():
    assert apply_rule(price=10_000, context_median=1_000_000, context_room_count=5,
                       temporal_median=None, temporal_sufficient=False, persistence_ok=True) \
        == ("confirmed", "implausible_low")
    assert apply_rule(price=5_000_000, context_median=None, context_room_count=1,
                       temporal_median=None, temporal_sufficient=False, persistence_ok=False) \
        == ("insufficient_evidence", None)
    assert apply_rule(price=1_000_000, context_median=1_000_000, context_room_count=3,
                       temporal_median=None, temporal_sufficient=False, persistence_ok=False) \
        == ("normal", None)
    assert apply_rule(price=10_000_000, context_median=1_000_000, context_room_count=3,
                       temporal_median=None, temporal_sufficient=False, persistence_ok=False) \
        == ("suspected", "contextual_high")
    assert apply_rule(price=10_000_000, context_median=1_000_000, context_room_count=3,
                       temporal_median=None, temporal_sufficient=False, persistence_ok=True) \
        == ("suspected", "persistent_contextual_high")
    assert apply_rule(price=10_000_000, context_median=1_000_000, context_room_count=3,
                       temporal_median=1_000_000, temporal_sufficient=True, persistence_ok=False) \
        == ("confirmed", "high_price_outlier")


class _FakeScopeCursor:
    def __init__(self):
        self.executed_sql = None

    def execute(self, sql, params=None):
        self.executed_sql = " ".join(sql.split())

    def fetchall(self):
        return []


def test_load_scope_filters_completed_run_and_success_item():
    cursor = _FakeScopeCursor()
    recompute_anomalies._load_scope(cursor)
    assert "JOIN crawl_runs cr" in cursor.executed_sql
    assert "cr.status = 'completed'" in cursor.executed_sql
    assert "cri.status = 'success'" in cursor.executed_sql


class _FakeApplyCursor:

    def __init__(self, initial_state):
        self.state = dict(initial_state)
        self.temp_rows: dict[int, bool] = {}
        self.executed: list[tuple[str, object]] = []
        self.rowcount = 0
        self._pending_fetch = None

    def execute(self, sql, params=None):
        text = " ".join(sql.split())
        self.executed.append((text, params))
        if text.startswith("CREATE TEMPORARY TABLE"):
            self.temp_rows = {}
        elif text.startswith("SELECT COUNT(*) AS n FROM anomaly_decisions"):
            self._pending_fetch = {"n": len(self.temp_rows)}
        elif text.startswith("UPDATE price_observations"):
            changed = 0
            for rid, confirmed in self.temp_rows.items():
                if self.state.get(rid) != confirmed:
                    self.state[rid] = confirmed
                    changed += 1
            self.rowcount = changed
        elif text.startswith("DROP TEMPORARY TABLE"):
            pass
        else:
            self._pending_fetch = None

    def executemany(self, sql, seq):
        for rid, confirmed in seq:
            self.temp_rows[rid] = confirmed

    def fetchone(self):
        return self._pending_fetch

    def close(self):
        pass


def test_apply_flips_both_directions_by_record_id():
    cursor = _FakeApplyCursor({1: False, 2: True, 3: False})
    decisions = {
        1: ("confirmed", "implausible_low"),
        2: ("normal", None),
        3: ("normal", None),
    }
    updated = recompute_anomalies._apply(cursor, decisions)
    assert cursor.state == {1: True, 2: False, 3: False}
    assert updated == 2


class _FakeApplyCursorDropsOneRow(_FakeApplyCursor):

    def executemany(self, sql, seq):
        seq = list(seq)
        super().executemany(sql, seq[:-1])


def test_apply_raises_and_never_updates_when_temp_table_count_mismatches():
    cursor = _FakeApplyCursorDropsOneRow({1: False, 2: False})
    decisions = {1: ("confirmed", "implausible_low"), 2: ("normal", None)}
    try:
        recompute_anomalies._apply(cursor, decisions)
        assert False, "phai raise RuntimeError khi temp table thieu dong"
    except RuntimeError:
        pass
    assert not any(sql.startswith("UPDATE price_observations") for sql, _ in cursor.executed)
    assert cursor.state == {1: False, 2: False}
