# Unit tests for booking timing and pricing alert decision metrics
import pytest

from decision_simulation import (
    ConsumerCase,
    HotelierCase,
    Quote,
    evaluate_booking_timing,
    evaluate_pricing_opportunities,
)


def test_booking_timing_does_not_replace_censored_quotes_or_round_the_threshold():
    cases = [
        ConsumerCase(3, Quote(100, 98, 80)),
        ConsumerCase(3, Quote(100, 97.999, 90)),
        ConsumerCase(4, Quote(100, 90, 125)),
        ConsumerCase(5, Quote(100, 90, None)),
        ConsumerCase(1, Quote(100, 90, 1)),
    ]
    assert evaluate_booking_timing(cases, horizon_days=3, wait_threshold_pct=2) == {
        "n_input": 5,
        "n_eligible": 4,
        "n_paired": 3,
        "n_without_later_quote": 1,
        "n_wait": 3,
        "n_wait_paired": 2,
        "n_wait_without_later_quote": 1,
        "mean_saving_vnd": -5,
        "median_saving_vnd": 0,
        "downside_count": 1,
        "downside_rate_paired": 1 / 3,
        "downside_rate_wait_paired": 1 / 2,
        "mean_regret_vnd": 15,
    }


def test_booking_timing_zero_pairs_has_undefined_metrics():
    cases = [ConsumerCase(1, Quote(100, 97, None))]
    result = evaluate_booking_timing(cases, horizon_days=1, wait_threshold_pct=2)
    assert result["n_wait_without_later_quote"] == 1
    assert result["mean_regret_vnd"] is None
    assert result["downside_rate_paired"] is None


def test_pricing_alerts_retain_the_peer_panel_through_outcome():
    peers = {str(i): Quote(100, 110, 108) for i in range(5)}
    cases = [
        HotelierCase(3, True, "target", Quote(100, 100, 101), peers),
        HotelierCase(5, True, "target", Quote(100, 100, 102), {**peers, "0": Quote(100, 110, None)}),
        HotelierCase(8, True, "target", Quote(100, 100, 119), peers),
        HotelierCase(8, True, "target", Quote(100, 100, 81), {k: peers[k] for k in ("0", "1", "2", "3")}),
        HotelierCase(8, False, "target", Quote(100, 100, 81), peers),
    ]
    result = evaluate_pricing_opportunities(
        cases, horizon_days=3, min_peers=5, market_threshold_pct=2, deviation_threshold_pp=10
    )
    assert result["n_high_demand_eligible"] == 4
    assert result["n_with_peer_panel"] == 3
    assert result["n_alerts"] == 3
    assert result["n_alerts_paired"] == 2
    assert result["n_alerts_without_full_future_panel"] == 1
    assert result["n_confirmed_alerts"] == 0
    assert result["median_alert_lead_time_to_checkin_days"] == 5


def test_pricing_alert_confirmation_and_self_peer_guard():
    peers = {str(i): Quote(100, 110, 108) for i in range(5)}
    case = HotelierCase(3, True, "target", Quote(100, 100, 98), peers)
    rule = dict(horizon_days=3, min_peers=5, market_threshold_pct=2, deviation_threshold_pp=10)
    assert evaluate_pricing_opportunities([case], **rule)["n_confirmed_alerts"] == 1
    bad = HotelierCase(3, True, "target", case.target, {**peers, "target": case.target})
    with pytest.raises(ValueError, match="exclude the target"):
        evaluate_pricing_opportunities([bad], **rule)


@pytest.mark.parametrize("price", [0, -1, float("inf"), float("nan")])
def test_invalid_prices_are_rejected(price):
    with pytest.raises(ValueError, match="positive"):
        Quote(100, 98, price)
