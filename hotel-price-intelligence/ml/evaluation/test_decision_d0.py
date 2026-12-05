"""Synthetic fixtures of DECISION_PROTOCOL v3 section 6 (booker, hotelier and counting gates)."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from decision_d0 import (
    D0Error,
    attach_predictions,
    booker_coverage_counts,
    booker_eligibility,
    compare_signals,
    dashboard_peers,
    hotelier_coverage_counts,
    hotelier_eligibility,
    hotelier_units,
    lead_bucket,
    prepare_window,
    rate_difference_ci,
    run_booker,
    run_hotelier,
    summarize_hotelier,
)

W = "2026-10-26"
START = "2026-10-06"


def row(hotel, checkin, obs, price, *, series=None, city="HCM", h1=None, h3=None, h7=None, lag7=None, mean7=None,
        holiday=False, eve=False, festival=False, weekend=False):
    return {"hotel_id": hotel, "checkin_date": checkin, "canonical_series_id": series or f"{hotel}|{checkin}",
            "vn_observation_date": obs, "city": city, "current_price": price, "price_lag_7": lag7, "price_rolling_mean_7": mean7,
            "is_public_holiday": holiday, "is_holiday_eve": eve, "is_festival_period": festival, "is_weekend": weekend,
            "_h1": h1, "_h3": h3, "_h7": h7}


def window(rows, horizons=(1, 3), start=START, end=W):
    raw = pd.DataFrame(rows)
    frame = prepare_window(raw, start=start, end=end)
    preds = {}
    for h in horizons:
        pred = raw[["hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date", f"_h{h}"]].rename(columns={f"_h{h}": "pred_price"})
        preds[h] = pred.dropna(subset=["pred_price"])
    return attach_predictions(frame, preds)


def flat(hotel, checkin, days_prices, **extra):
    """Series with forecasts equal to the current price unless overridden per day."""
    out = []
    for day, price in days_prices:
        out.append(row(hotel, checkin, day, price, h1=price, h3=price, **extra))
    return out


def book(rows, **options):
    return run_booker(window(rows), window_end=W, **options)


def outcome(rows, **options):
    result = book(rows, **options)
    assert result["n_primary"] == 1
    return result["model"]


# --------------------------------------------------------------------------- booker
def test_book_now_without_a_predicted_fall_and_exactly_minus_two_percent():
    rows = [row("a", "2026-10-30", "2026-10-10", 100, h1=100, h3=101)]
    assert outcome(rows)["n_waited"] == 0
    rows = [row("a", "2026-10-30", "2026-10-10", 100, h1=98, h3=98), row("a", "2026-10-30", "2026-10-11", 50, h1=50, h3=50)]
    result = outcome(rows)
    assert result["n_waited"] == 0 and result["resolved"]["mean_saving_vnd"] == 0
    rows[0]["_h3"] = 97.99
    assert outcome(rows)["n_waited"] == 1


@pytest.mark.parametrize("later, saving, worse", [(80, 20, 0.0), (130, -30, 1.0)])
def test_wait_then_price_moves(later, saving, worse):
    rows = [row("a", "2026-10-30", "2026-10-10", 100, h1=90, h3=100),
            row("a", "2026-10-30", "2026-10-11", later, h1=later, h3=later)]
    resolved = outcome(rows)["resolved"]
    assert resolved["mean_saving_vnd"] == saving and resolved["worse_rate"] == worse
    assert resolved["mean_regret_vnd"] == later - min(100, later)


def test_forced_booking_on_check_in_day_and_skipped_days():
    rows = [row("a", "2026-10-13", "2026-10-10", 100, h1=50, h3=50), row("a", "2026-10-13", "2026-10-13", 120)]
    result = outcome(rows)
    assert result["n_waited"] == 1 and result["skipped_days_total"] == 2
    assert result["resolved"]["mean_saving_vnd"] == -20


@pytest.mark.parametrize("last_obs, at_end, early", [("2026-10-26", 1, 0), ("2026-10-25", 0, 1)])
def test_censored_when_check_in_is_after_the_window(last_obs, at_end, early):
    rows = [row("a", "2026-10-30", last_obs, 100, h1=50, h3=50)]
    result = outcome(rows)
    assert result["status_all"]["censored"]["n"] == 1
    assert (result["censored_last_obs_at_window_end"], result["censored_stopped_earlier"]) == (at_end, early)
    assert result["resolved"]["n"] == 0


def test_unresolved_when_no_quote_through_check_in():
    rows = [row("a", "2026-10-20", "2026-10-15", 100, h1=50, h3=50)]
    assert outcome(rows)["status_all"]["unresolved_no_quote_through_checkin"]["n"] == 1
    filled = outcome(rows, fill_unresolved=True)
    assert filled["resolved"]["n"] == 1 and filled["resolved"]["mean_saving_vnd"] == 0


@pytest.mark.parametrize("with_final", [True, False])
def test_wait_until_check_in_benchmark(with_final):
    rows = flat("a", "2026-10-12", [("2026-10-10", 100), ("2026-10-11", 90)])
    if with_final:
        rows.append(row("a", "2026-10-12", "2026-10-12", 70))
    hold = book(rows)["wait_until_checkin"]
    if with_final:
        assert hold["resolved"]["mean_saving_vnd"] == 30
    else:
        assert hold["status_all"]["unresolved_no_quote_through_checkin"]["n"] == 1


def test_paired_comparisons_use_the_common_resolved_set():
    rows = (flat("a", "2026-10-12", [("2026-10-10", 100), ("2026-10-11", 100), ("2026-10-12", 60)])
            + flat("b", "2026-10-20", [("2026-10-10", 100)]))
    paired = book(rows)["paired"]["model_vs_wait_until_checkin"]
    assert paired["n_series"] == 2 and paired["n_common"] == 1
    assert paired["coverage_model"] == 1.0 and paired["coverage_other"] == 0.5
    assert paired["mean_saving_model"] == 0 and paired["mean_saving_other"] == 40


def test_horizons_beyond_check_in_are_not_missing():
    rows = [row("a", "2026-10-12", "2026-10-10", 100, h1=100, h3=None), row("a", "2026-10-12", "2026-10-11", 100, h1=100)]
    result = book(rows)
    assert result["n_primary"] == 1 and result["n_excluded_missing_forecast"] == 0
    assert result["prediction_coverage"]["3"]["quotes"] == 0


def test_missing_forecast_excludes_the_series_from_every_rule():
    rows = [row("a", "2026-10-30", "2026-10-10", 100, h1=90, h3=90), row("a", "2026-10-30", "2026-10-11", 80, h1=None, h3=80),
            row("a", "2026-10-30", "2026-10-12", 50, h1=50, h3=50)] + flat("b", "2026-10-30", [("2026-10-10", 100)])
    result = book(rows)
    assert result["n_primary"] == 1 and result["n_excluded_missing_forecast"] == 1
    assert result["book_now"]["n_series"] == result["mean7"]["n_series"] == 1
    fallback = result["excluded_book_at_first_missing"]
    assert fallback["resolved"]["mean_saving_vnd"] == 20 and fallback["n_waited"] == 1
    assert result["mean7_own_population"]["n_series"] == 2


def test_headline_needs_both_h1_and_h3():
    rows = flat("a", "2026-10-30", [("2026-10-10", 100)])
    result = run_booker(window(rows, horizons=(1,)), window_end=W)
    assert result["model"]["status"] == "not_evaluated" and "[3]" in result["model"]["reason"]
    assert result["mean7_own_population"]["n_series"] == 1
    assert booker_coverage_counts(result) == {"n_primary": 0, "n_primary_hotels": 0, "model_resolved": 0}
    sensitivity = run_booker(window(rows, horizons=(1,)), window_end=W, horizons=(1,), model_horizons_available=(1,))
    assert sensitivity["model"]["status"] == "evaluated"


def test_series_with_only_check_in_day_quotes_are_counted_and_excluded():
    rows = [row("a", "2026-10-10", "2026-10-10", 100)] + flat("b", "2026-10-30", [("2026-10-10", 100)])
    result = book(rows)
    assert result["n_series_lead0_only"] == 1 and result["n_series_with_lead"] == 1


def test_no_price_after_the_window_end_is_read():
    rows = [row("a", "2026-10-30", "2026-10-26", 100, h1=50, h3=50), row("a", "2026-10-30", "2026-10-27", 10, h1=10, h3=10)]
    assert outcome(rows)["status_all"]["censored"]["n"] == 1
    frame = window(rows, end="2026-10-27")
    with pytest.raises(D0Error, match="past the window end"):
        run_booker(frame, window_end=W)


@pytest.mark.parametrize("price", [0, -5, float("nan"), float("inf")])
def test_non_positive_or_non_finite_prices_are_rejected(price):
    with pytest.raises(D0Error, match="finite and positive"):
        prepare_window(pd.DataFrame([row("a", "2026-10-30", "2026-10-10", price)]), start=START, end=W)


def test_non_positive_forecast_counts_as_missing():
    rows = [row("a", "2026-10-30", "2026-10-10", 100, h1=-1, h3=100)]
    assert book(rows)["n_excluded_missing_forecast"] == 1


# --------------------------------------------------------------------------- hotelier
T = "2026-10-10"
T7 = "2026-10-17"
D = "2026-10-25"


def market(peer_prices, *, forecast=110, target_price=100, target_lag=100, target_later=100, holiday=True, n_future=None,
           peer_lag=100, peer_later=None, series_suffix=""):
    """Target plus peers in the same city and check-in; peers quoted at t and (optionally) t+7."""
    rows = [row("target", D, T, target_price, lag7=target_lag, holiday=holiday, h7=target_price)]
    if target_later is not None:
        rows.append(row("target", D, T7, target_later, lag7=target_price, holiday=holiday, h7=target_later))
    n_future = len(peer_prices) if n_future is None else n_future
    for i, price in enumerate(peer_prices):
        name = f"p{i}{series_suffix}"
        rows.append(row(name, D, T, price, h7=forecast if forecast is None else price * forecast / 100, lag7=peer_lag, holiday=holiday))
        if i < n_future:
            later = price * 1.1 if peer_later is None else peer_later
            rows.append(row(name, D, T7, later, h7=later, holiday=holiday))
    return rows


def unit(rows, **options):
    units = hotelier_units(window(rows, horizons=(7,)), window_end=W, **options)
    found = [u for u in units if u["hotel_id"] == "target" and u["obs_day"] == pd.Timestamp(T).value // 86_400_000_000_000]
    assert len(found) == 1
    return found[0]


def test_peers_exclude_the_target_and_need_no_review_score():
    u = unit(market([100] * 5))
    assert u["n_g0"] == 5 and u["M"]["n"] == 5 and u["M"]["forecast"] == pytest.approx(0.10)
    assert u["M"]["direction"] == 1 and u["M"]["confirmed"] and u["M"]["gap_vnd"] == pytest.approx(10.0)


def test_other_city_and_check_in_are_not_peers():
    rows = market([100] * 5) + [row("far", D, T, 100, city="Hà Nội", h7=200, lag7=100), row("late", "2026-10-26", T, 100, h7=200, lag7=100)]
    assert unit(rows)["n_g0"] == 5


@pytest.mark.parametrize("peers, n_future, signal, matched", [(4, 4, False, False), (6, 4, True, False), (6, 5, True, True)])
def test_five_peers_required_at_each_state(peers, n_future, signal, matched):
    u = unit(market([100] * peers, n_future=n_future))
    assert (u["M"]["forecast"] is not None) is signal
    assert (u["M"]["market"] is not None) is matched
    assert u["M"]["direction"] == (1 if signal else 0)


def test_g1_drops_peers_without_a_forecast():
    rows = market([100] * 6)
    for r in rows:
        if r["hotel_id"] in ("p0", "p1"):
            r["_h7"] = None
    u = unit(rows)
    assert u["n_g0"] == 6 and u["M"]["n"] == 4 and u["M"]["forecast"] is None


@pytest.mark.parametrize("forecast, momentum_lag, direction", [(102, 100, 0), (98, 90, 0), (110, None, 0), (110, 100, 1)])
def test_exact_thresholds_and_missing_momentum(forecast, momentum_lag, direction):
    u = unit(market([100] * 5, forecast=forecast, target_lag=momentum_lag))
    assert u["M"]["direction"] == direction
    assert u["M"]["computable"] is (momentum_lag is not None)


def test_momentum_exactly_two_percent_still_stands():
    u = unit(market([100] * 5, target_price=102, target_lag=100))
    assert u["momentum"] == 0.02 and u["M"]["direction"] == 1


def test_downward_alert_and_no_alert_when_target_already_follows():
    down = unit(market([100] * 5, forecast=90, target_price=110, target_lag=100, peer_later=90))
    assert down["M"]["direction"] == -1 and down["M"]["confirmed"]
    assert unit(market([100] * 5, target_price=110, target_lag=100))["M"]["direction"] == 0
    assert unit(market([100] * 5, forecast=90, target_price=100, target_lag=100))["M"]["direction"] == 0


def test_confirmed_group_move_with_negative_target_gap():
    u = unit(market([100] * 5, target_later=130))
    assert u["M"]["confirmed"] is True and u["M"]["gap_vnd"] == pytest.approx(-20.0)


def test_missing_target_price_keeps_confirmation_without_gap():
    u = unit(market([100] * 5, target_later=None))
    assert u["M"]["confirmed"] is True and u["M"]["gap_vnd"] is None and u["target_later"] is None


def test_no_alert_without_high_demand_unless_the_flag_is_dropped():
    rows = market([100] * 5, holiday=False)
    assert unit(rows)["M"]["direction"] == 0
    assert unit(rows, demand_flags=None)["M"]["direction"] == 1


def test_even_peer_count_uses_the_middle_mean():
    rows = market([100] * 6)
    for i, factor in enumerate((90, 95, 100, 106, 110, 120)):
        next(r for r in rows if r["hotel_id"] == f"p{i}" and r["vn_observation_date"] == T)["_h7"] = factor
    assert unit(rows)["M"]["forecast"] == pytest.approx(0.03)


def test_two_series_for_one_hotel_and_check_in_stop_the_run():
    rows = market([100] * 5) + [row("target", D, T, 100, series="other", lag7=100, holiday=True, h7=100)]
    with pytest.raises(D0Error, match="more than one series"):
        hotelier_units(window(rows, horizons=(7,)), window_end=W)


def test_momentum_rule_uses_only_columns_of_the_anchor_row():
    base = unit(market([100] * 5, peer_lag=90))
    changed = unit(market([100] * 5, peer_lag=90, peer_later=500))
    assert base["R"]["forecast"] == changed["R"]["forecast"] == pytest.approx(10 / 90)
    assert base["R"]["direction"] == changed["R"]["direction"] == 1
    assert base["R"]["market"] != changed["R"]["market"]


def test_lead_time_and_window_limits():
    def days(rows, end=W):
        units = hotelier_units(window(rows, horizons=(7,), end=end), window_end=end)
        return {str(np.datetime64(int(u["obs_day"]), "D")) for u in units}

    rows = market([100] * 5)
    assert days(rows) == {T, T7}  # lead 15 and 8, both with t + 7 inside the window
    assert days(rows, end="2026-10-23") == {T}  # T7 + 7 falls after the window end
    assert days(rows, end=T) == set()
    assert days([row("target", "2026-10-16", T, 100, lag7=100, h7=100)]) == set()  # lead 6


def test_h7_not_granted_is_not_replaced_by_h3():
    result = run_hotelier(window(market([100] * 5), horizons=(3,)), window_end=W, model_available=True)
    assert result["model"]["status"] == "not_evaluated" and result["momentum"]["funnel"]["units"] > 0
    assert hotelier_coverage_counts(result) == {"high_demand_units": 0, "target_hotels": 0}
    result = run_hotelier(window(market([100] * 5), horizons=(7,)), window_end=W, model_available=False)
    assert result["model"]["status"] == "not_evaluated"


def test_funnel_small_sample_reports_counts_only_and_compares_on_common_units():
    units = hotelier_units(window(market([100] * 5, peer_lag=90), horizons=(7,)), window_end=W)
    summary = summarize_hotelier(units, "M")
    assert summary["funnel"]["alerts_matched"] >= 1 and summary["confirmation"]["mean"] is None
    assert summary["target_gap_all"]["median_vnd"] is None
    loose = summarize_hotelier(units, "M", min_matched_alerts=1)
    assert loose["confirmation"]["mean"] is not None
    both = compare_signals(units, min_matched_alerts=1)
    assert both["n_comparable"] <= both["n_units"] and both["model"]["rule"] == "M" and both["momentum"]["rule"] == "R"


def test_require_all_matched_sensitivity():
    rows = market([100] * 6, n_future=5)
    assert unit(rows)["M"]["market"] is not None
    assert unit(rows, require_all_matched=True)["M"]["market"] is None


def test_dashboard_group_from_frozen_metadata():
    scores = {"target": 8.0, "p0": 8.5, "p1": 8.6, "p2": 7.5, "p3": 7.4, "p4": None, "p5": 8.1, "p6": 8.2}
    u = unit(market([100] * 7), peer_filter=dashboard_peers(scores), min_peers=3)
    assert u["n_g0"] == 4  # p0, p2, p5, p6: gap in tenths <= 5


def panel_market(specs):
    """specs: name -> (has M forecast, has price_lag_7, change realised at t+7 or None). The target alerts under both signals."""
    rows = [row("target", D, T, 100, lag7=100, holiday=True, h7=100), row("target", D, T7, 100, lag7=100, holiday=True, h7=100)]
    for name, (has_m, has_lag, change) in specs.items():
        rows.append(row(name, D, T, 100, h7=110 if has_m else None, lag7=90 if has_lag else None, holiday=True))
        if change is not None:
            rows.append(row(name, D, T7, 100 + change, h7=None, holiday=True))
    return rows


def test_panel_needs_five_shared_peers_even_when_each_signal_has_enough():
    specs = {f"p{i}": (i <= 5, i >= 2, 10) for i in range(8)}  # M: p0..p5, R: p2..p7, shared p2..p5
    u = unit(panel_market(specs))
    assert (u["M"]["n"], u["R"]["n"], u["panel"]["M"]["n"]) == (6, 6, 4)
    assert u["M"]["direction"] == u["R"]["direction"] == 1
    assert u["panel"]["M"]["forecast"] is None and not u["panel"]["R"]["computable"] and u["panel"]["R"]["direction"] == 0


def test_panel_scores_both_signals_against_one_shared_outcome():
    shared = {f"s{i}": (True, True, change) for i, change in enumerate((1, 3, 5, 7, 9))}
    u = unit(panel_market({**shared, "only_m": (True, False, 50), "only_r": (False, True, -50)}))
    assert u["M"]["market"] == pytest.approx(0.06) and u["R"]["market"] == pytest.approx(0.04)  # separate tables
    assert u["panel"]["M"]["market"] == u["panel"]["R"]["market"] == pytest.approx(0.05)
    assert u["panel"]["M"]["n"] == u["panel"]["R"]["n"] == 5
    assert u["panel"]["M"]["forecast"] == pytest.approx(0.10) and u["panel"]["R"]["forecast"] == pytest.approx(10 / 90)
    assert u["panel"]["M"]["gap_vnd"] == u["panel"]["R"]["gap_vnd"] == pytest.approx(5.0)


def test_panel_is_unmatched_when_fewer_than_five_shared_peers_are_priced_later():
    specs = {f"s{i}": (True, True, 10 if i < 4 else None) for i in range(6)}
    u = unit(panel_market(specs))
    assert u["panel"]["M"]["n"] == 6 and u["panel"]["M"]["n_matched"] == 4
    assert u["panel"]["M"]["market"] is None and u["panel"]["R"]["market"] is None and u["panel"]["M"]["confirmed"] is None


def test_panel_comparison_reports_cross_counts_and_withholds_small_samples():
    units = hotelier_units(window(panel_market({f"s{i}": (True, True, 10) for i in range(6)}), horizons=(7,)), window_end=W)
    small = compare_signals(units)
    assert small["confirmation_difference"]["difference"] is None and small["model"]["confirmation"]["mean"] is None
    loose = compare_signals(units, min_matched_alerts=1)
    assert loose["confirmation_difference"]["difference"] == 0.0
    assert loose["cross_alerts"]["both"]["units"] >= 1
    assert sum(c["units"] for c in loose["cross_alerts"].values()) == loose["n_comparable_high_demand_matched"]


def test_rate_difference_is_a_ratio_of_cluster_totals():
    hotels = np.array(["a", "a", "b", "b"], dtype=object)
    num_a, den_a = np.array([1.0, 1, 0, 0]), np.array([1.0, 1, 1, 1])
    num_b, den_b = np.array([0.0, 0, 1, 0]), np.array([0.0, 0, 1, 1])
    out = rate_difference_ci(num_a, den_a, num_b, den_b, hotels)
    assert out["difference"] == pytest.approx(0.5 - 0.5) and out["n_hotels"] == 2
    assert 0 < out["draws_used"] < 2000  # draws holding only hotel "a" have no momentum alert
    assert rate_difference_ci(num_a, den_a, num_b, np.zeros(4), hotels)["difference"] is None


# --------------------------------------------------------------------------- counting gates
def test_test_eligibility_uses_counts_and_grants_only():
    counts = {"n_primary": 200, "n_primary_hotels": 30, "model_resolved": 100}
    ok = {1: True, 3: True}
    assert booker_eligibility(counts, granted=ok, reload_parity=ok)["eligible"]
    for change in ({"n_primary": 199}, {"n_primary_hotels": 29}, {"model_resolved": 99}):
        assert not booker_eligibility({**counts, **change}, granted=ok, reload_parity=ok)["eligible"]
    assert not booker_eligibility(counts, granted={1: True, 3: False}, reload_parity=ok)["eligible"]
    assert not booker_eligibility(counts, granted=ok, reload_parity={1: True})["eligible"]
    h = {"high_demand_units": 200, "target_hotels": 30}
    assert hotelier_eligibility(h, granted_h7=True, reload_parity_h7=True)["eligible"]
    assert not hotelier_eligibility(h, granted_h7=False, reload_parity_h7=True)["eligible"]
    assert not hotelier_eligibility({**h, "target_hotels": 29}, granted_h7=True, reload_parity_h7=True)["eligible"]


def test_predictions_must_have_unique_keys():
    rows = flat("a", "2026-10-30", [(T, 100)])
    raw = pd.DataFrame(rows)
    frame = prepare_window(raw, start=START, end=W)
    pred = raw[["hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date"]].assign(pred_price=100.0)
    with pytest.raises(D0Error, match="duplicate key"):
        attach_predictions(frame, {1: pd.concat([pred, pred])})
    assert np.isnan(attach_predictions(frame, {1: pred.iloc[0:0]})["pred_h1"]).all()


def test_lead_bucket_matches_the_dataset_buckets():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "shared"))
    from dataset_builder.feature_spec import LEAD_TIME_BUCKETS

    for lead in range(0, 120):
        assert lead_bucket(lead) == next(name for lo, hi, name in LEAD_TIME_BUCKETS if lo <= lead <= hi), lead
