"""Retrospective decision metrics for aligned quotes on a locked horizon.

Callers must join prices by hotel, check-in, room/rate plan and Vietnam
observation date, and freeze any peer panel using information available at
the decision date. A missing future quote stays missing.
"""

from dataclasses import dataclass
from math import isfinite
from statistics import mean, median
from typing import Iterable, Mapping


@dataclass(frozen=True)
class Quote:
    current: float
    predicted: float
    later: float | None

    def __post_init__(self):
        for price in (self.current, self.predicted, self.later):
            if price is not None and (not isfinite(price) or price <= 0):
                raise ValueError("Prices must be finite and positive")
        if self.current is None or self.predicted is None:
            raise ValueError("A current quote and forecast are required")

    @property
    def predicted_pct(self) -> float:
        return 100 * (self.predicted - self.current) / self.current

    @property
    def observed_pct(self) -> float:
        if self.later is None:
            raise ValueError("Observed change requires a future quote")
        return 100 * (self.later - self.current) / self.current


@dataclass(frozen=True)
class ConsumerCase:
    lead_time_days: int
    quote: Quote


@dataclass(frozen=True)
class HotelierCase:
    lead_time_days: int
    high_demand: bool
    hotel_id: str
    target: Quote
    peers: Mapping[str, Quote]


def _mean_or_none(values: list[float]) -> float | None:
    return mean(values) if values else None


def _median_or_none(values: list[float]) -> float | None:
    return median(values) if values else None


def _validate_rule(horizon_days: int, *thresholds: float) -> None:
    if horizon_days < 1 or any(not isfinite(t) or t < 0 for t in thresholds):
        raise ValueError("Use a positive horizon and finite, nonnegative thresholds")


def evaluate_booking_timing(
    cases: Iterable[ConsumerCase], *, horizon_days: int, wait_threshold_pct: float
) -> dict:
    """Compare the forecast rule against booking immediately at the listed price."""
    _validate_rule(horizon_days, wait_threshold_pct)
    savings = []
    regrets = []
    n_input = n_eligible = n_wait = n_wait_paired = 0
    for case in cases:
        n_input += 1
        if case.lead_time_days < horizon_days:
            continue
        n_eligible += 1
        quote = case.quote
        wait = quote.predicted_pct < -wait_threshold_pct
        n_wait += wait
        if quote.later is None:
            continue
        n_wait_paired += wait
        paid = quote.later if wait else quote.current
        savings.append(quote.current - paid)
        regrets.append(paid - min(quote.current, quote.later))

    n_paired = len(savings)
    downside_count = sum(saving < 0 for saving in savings)
    return {
        "n_input": n_input,
        "n_eligible": n_eligible,
        "n_paired": n_paired,
        "n_without_later_quote": n_eligible - n_paired,
        "n_wait": n_wait,
        "n_wait_paired": n_wait_paired,
        "n_wait_without_later_quote": n_wait - n_wait_paired,
        "mean_saving_vnd": _mean_or_none(savings),
        "median_saving_vnd": _median_or_none(savings),
        "downside_count": downside_count,
        "downside_rate_paired": downside_count / n_paired if n_paired else None,
        "downside_rate_wait_paired": downside_count / n_wait_paired if n_wait_paired else None,
        "mean_regret_vnd": _mean_or_none(regrets),
    }


def evaluate_pricing_opportunities(
    cases: Iterable[HotelierCase],
    *,
    horizon_days: int,
    min_peers: int,
    market_threshold_pct: float,
    deviation_threshold_pp: float,
) -> dict:
    """Count high-demand pricing alerts and check them on the same peer panel.

    An alert requires a predicted peer-market move and a predicted deviation
    between that move and the target hotel's move. A confirmed alert has an
    observed market move and a deviation of the same sign at the chosen cutoffs.
    """
    _validate_rule(horizon_days, market_threshold_pct, deviation_threshold_pp)
    if min_peers < 1 or deviation_threshold_pp == 0:
        raise ValueError("Use a positive peer count and deviation threshold")

    n_input = n_high_demand = n_panels = n_confirmed = 0
    panel_sizes = []
    alert_lead_times = []
    predicted_deviations = []
    observed_deviations = []
    for case in cases:
        n_input += 1
        if case.lead_time_days < horizon_days or not case.high_demand:
            continue
        n_high_demand += 1
        if case.hotel_id in case.peers:
            raise ValueError("Peer panels must exclude the target hotel")
        if len(case.peers) < min_peers:
            continue
        n_panels += 1
        peers = tuple(case.peers.values())
        panel_sizes.append(len(peers))
        forecast_market = median(peer.predicted_pct for peer in peers)
        forecast_gap = case.target.predicted_pct - forecast_market
        if abs(forecast_market) <= market_threshold_pct or abs(forecast_gap) < deviation_threshold_pp:
            continue
        alert_lead_times.append(case.lead_time_days)
        predicted_deviations.append(forecast_gap)
        if case.target.later is None or any(peer.later is None for peer in peers):
            continue
        observed_market = median(peer.observed_pct for peer in peers)
        observed_gap = case.target.observed_pct - observed_market
        observed_deviations.append(observed_gap)
        n_confirmed += (
            abs(observed_market) > market_threshold_pct
            and observed_market * forecast_market > 0
            and abs(observed_gap) >= deviation_threshold_pp
            and observed_gap * forecast_gap > 0
        )

    n_alerts = len(alert_lead_times)
    n_paired = len(observed_deviations)
    return {
        "n_input": n_input,
        "n_high_demand_eligible": n_high_demand,
        "n_with_peer_panel": n_panels,
        "median_panel_size": _median_or_none(panel_sizes),
        "n_alerts": n_alerts,
        "n_alerts_paired": n_paired,
        "n_alerts_without_full_future_panel": n_alerts - n_paired,
        "n_confirmed_alerts": n_confirmed,
        "confirmation_rate_paired": n_confirmed / n_paired if n_paired else None,
        "median_alert_lead_time_to_checkin_days": _median_or_none(alert_lead_times),
        "median_predicted_deviation_pp": _median_or_none(predicted_deviations),
        "median_observed_deviation_pp_paired": _median_or_none(observed_deviations),
    }
