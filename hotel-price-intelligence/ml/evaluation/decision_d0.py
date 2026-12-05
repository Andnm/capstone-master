"""Retrospective decision simulations of DECISION_PROTOCOL v3 (booker and hotelier).

Pure functions on listed-price rows of one evaluation window. There is no dataset loader, no model
inference and no selection here: callers pass window rows and granted forecasts, and every result is a
description of observed listed prices, not a statement about real savings or revenue.
"""
from __future__ import annotations

from math import isfinite
from typing import Callable, Iterable, Mapping

import numpy as np
import pandas as pd

ROW_KEY = ("hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date")
SERIES_KEY = ("hotel_id", "checkin_date", "canonical_series_id")
BOOTSTRAP_DRAWS = 2000
BOOTSTRAP_SEED = 20261204
BOOKER_HORIZONS = (1, 3)
HOTELIER_HORIZON = 7
MIN_PEERS = 5
DEMAND_FLAGS = ("is_public_holiday", "is_holiday_eve", "is_festival_period")


class D0Error(ValueError):
    """Input that the protocol does not allow."""


def ratio(new: float, base: float) -> float:
    """(new - base) / base; keeps exact thresholds such as -2% exact for integer prices."""
    return (new - base) / base


def _days(values: pd.Series, name: str) -> np.ndarray:
    parsed = pd.to_datetime(values, errors="raise")
    if parsed.isna().any():
        raise D0Error(f"{name}: missing date")
    return parsed.to_numpy().astype("datetime64[D]").astype(np.int64)


def day_number(value) -> int:
    return int(np.datetime64(pd.Timestamp(value).date(), "D").astype(np.int64))


def prepare_window(rows: pd.DataFrame, *, start, end) -> pd.DataFrame:
    """Keep only observations inside [start, end]; later prices are removed before any computation."""
    needed = [*ROW_KEY, "city", "current_price"]
    missing = [c for c in needed if c not in rows.columns]
    if missing:
        raise D0Error(f"missing columns: {missing}")
    frame = rows.copy()
    frame["obs_day"] = _days(frame["vn_observation_date"], "vn_observation_date")
    frame["checkin_day"] = _days(frame["checkin_date"], "checkin_date")
    lo, hi = day_number(start), day_number(end)
    if hi < lo:
        raise D0Error("window end before start")
    frame = frame[(frame["obs_day"] >= lo) & (frame["obs_day"] <= hi)].reset_index(drop=True)
    price = frame["current_price"].to_numpy(dtype=float)
    if not (np.isfinite(price).all() and (price > 0).all()):
        raise D0Error("current_price must be finite and positive")
    if frame[list(ROW_KEY)].isna().any().any() or frame.duplicated(list(ROW_KEY)).any():
        raise D0Error("row key must be complete and unique")
    if frame.duplicated([*SERIES_KEY, "obs_day"]).any():
        raise D0Error("a series has two rows on one observation date")
    lead = frame["checkin_day"] - frame["obs_day"]
    if "lead_time" in frame.columns and not np.array_equal(lead.to_numpy(), frame["lead_time"].to_numpy(dtype=np.int64)):
        raise D0Error("lead_time disagrees with the dates")
    if (lead < 0).any():
        raise D0Error("observation after check-in")
    frame["lead_time"] = lead
    return frame


def attach_predictions(frame: pd.DataFrame, predictions: Mapping[int, pd.DataFrame]) -> pd.DataFrame:
    """Add pred_h{h} by the full row key. Absent, non-finite or non-positive forecasts stay NaN."""
    out = frame.copy()
    for h, pred in predictions.items():
        keys = list(ROW_KEY)
        absent = [c for c in [*keys, "pred_price"] if c not in pred.columns]
        if absent:
            raise D0Error(f"h{h} predictions: missing columns {absent}")
        right = pred[[*keys, "pred_price"]].copy()
        right["obs_day"] = _days(right["vn_observation_date"], "vn_observation_date")
        right["checkin_day"] = _days(right["checkin_date"], "checkin_date")
        join = ["hotel_id", "checkin_day", "canonical_series_id", "obs_day"]
        right = right[[*join, "pred_price"]]
        if right.duplicated(join).any():
            raise D0Error(f"h{h} predictions: duplicate key")
        values = out[join].merge(right, on=join, how="left", validate="one_to_one")["pred_price"].to_numpy(dtype=float)
        values[~(np.isfinite(values) & (values > 0))] = np.nan
        out[f"pred_h{h}"] = values
    return out


# --------------------------------------------------------------------------- bootstrap
def cluster_ci(values: np.ndarray, clusters: np.ndarray, *, draws: int = BOOTSTRAP_DRAWS, seed: int = BOOTSTRAP_SEED) -> dict:
    """Percentile 95% CI of a row mean, resampling hotels with replacement."""
    values = np.asarray(values, dtype=float)
    if len(values) == 0:
        return {"mean": None, "ci95": None, "n": 0, "n_hotels": 0}
    codes, uniques = pd.factorize(clusters)
    k = len(uniques)
    sums = np.bincount(codes, weights=values, minlength=k)
    counts = np.bincount(codes, minlength=k).astype(float)
    result = {"mean": float(values.mean()), "n": int(len(values)), "n_hotels": int(k), "ci95": None}
    if k >= 2:
        picks = np.random.default_rng(seed).integers(0, k, size=(draws, k))
        means = sums[picks].sum(axis=1) / counts[picks].sum(axis=1)
        result["ci95"] = [float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))]
    return result


def _stat(values: Iterable[float], fn: Callable) -> float | None:
    data = np.asarray(list(values), dtype=float)
    return float(fn(data)) if len(data) else None


# --------------------------------------------------------------------------- booker
def booker_series(window: pd.DataFrame) -> tuple[list[dict], int]:
    """Series with at least one quote with lead_time >= 1; also the count of check-in-day-only series."""
    series, only_lead0 = [], 0
    ordered = window.sort_values([*SERIES_KEY, "obs_day"], kind="stable")
    for key, group in ordered.groupby(list(SERIES_KEY), sort=False, dropna=False):
        records = group.to_dict("records")
        first = next((i for i, r in enumerate(records) if r["lead_time"] >= 1), None)
        if first is None:
            only_lead0 += 1
            continue
        series.append({"key": key, "hotel_id": key[0], "rows": records[first:], "checkin_day": int(records[0]["checkin_day"])})
    return series, only_lead0


def needed_horizons(lead_time: int, horizons: Iterable[int]) -> list[int]:
    return [h for h in horizons if h <= lead_time]


def first_missing_forecast(item: Mapping, horizons: Iterable[int]) -> int | None:
    """Index of the first quote lacking a required forecast; horizons beyond check-in are not required."""
    for i, row in enumerate(item["rows"]):
        if row["lead_time"] < 1:
            continue
        for h in needed_horizons(row["lead_time"], horizons):
            value = row.get(f"pred_h{h}", np.nan)
            if value is None or not isfinite(value) or value <= 0:
                return i
    return None


def model_rule(horizons: Iterable[int], threshold_pct: float, *, book_at_missing: bool = False) -> Callable:
    horizons = tuple(horizons)

    def wait(row: Mapping) -> bool:
        required = needed_horizons(row["lead_time"], horizons)
        values = [row.get(f"pred_h{h}", np.nan) for h in required]
        if any(v is None or not isfinite(v) or v <= 0 for v in values):
            if book_at_missing:
                return False
            raise D0Error("missing forecast inside the primary population")
        if not values:
            return False
        return min(ratio(v, row["current_price"]) for v in values) < -threshold_pct / 100

    return wait


def mean7_rule(threshold_pct: float) -> Callable:
    def wait(row: Mapping) -> bool:
        value = row.get("price_rolling_mean_7", np.nan)
        if value is None or not isfinite(value) or value <= 0:
            return False
        return ratio(value, row["current_price"]) < -threshold_pct / 100

    return wait


def wait_until_checkin(row: Mapping) -> bool:
    return True


def book_now(row: Mapping) -> bool:
    return False


def walk(item: Mapping, rule: Callable, *, window_end: int, fill_unresolved: bool = False) -> dict:
    """Sequential policy on one series from its first eligible quote."""
    rows, checkin = item["rows"], item["checkin_day"]
    start_price = float(rows[0]["current_price"])
    skipped, booked = 0, None
    for i, row in enumerate(rows):
        if row["lead_time"] == 0 or not rule(row):
            booked = i
            break
        if i + 1 < len(rows):
            skipped += int(rows[i + 1]["obs_day"] - row["obs_day"] - 1)
    out = {"hotel_id": item["hotel_id"], "key": item["key"], "city": rows[0]["city"], "start_lead": int(rows[0]["lead_time"]),
           "start_price": start_price, "waited": booked != 0, "skipped_days": skipped, "last_obs_at_window_end": None}
    if booked is None:
        last = rows[-1]
        out["status"] = "censored" if checkin > window_end else "unresolved_no_quote_through_checkin"
        if out["status"] == "censored":
            out["last_obs_at_window_end"] = bool(last["obs_day"] == window_end)
        if not fill_unresolved:
            return out
        paid = float(last["current_price"])
        out["status_filled_from"] = out["status"]
    else:
        paid = float(rows[booked]["current_price"])
    horizon_end = min(checkin, window_end)
    lowest = min(float(r["current_price"]) for r in rows if r["obs_day"] <= horizon_end)
    saving = start_price - paid
    out.update(status="resolved", paid=paid, saving=saving, saving_pct=100 * saving / start_price,
               regret=paid - lowest, worse=paid > start_price)
    return out


def summarize_booker(outcomes: list[dict]) -> dict:
    n = len(outcomes)
    waited = [o for o in outcomes if o["waited"]]
    resolved = [o for o in outcomes if o["status"] == "resolved"]

    def rates(rows: list[dict]) -> dict:
        total = len(rows)
        states = ("resolved", "censored", "unresolved_no_quote_through_checkin")
        return {s: {"n": sum(r["status"] == s for r in rows), "rate": sum(r["status"] == s for r in rows) / total if total else None} for s in states}

    def money(rows: list[dict]) -> dict:
        hotels = np.array([r["hotel_id"] for r in rows], dtype=object)
        return {"n": len(rows), "n_hotels": len(set(hotels.tolist())),
                "mean_saving_vnd": _stat((r["saving"] for r in rows), np.mean),
                "median_saving_vnd": _stat((r["saving"] for r in rows), np.median),
                "mean_saving_pct": _stat((r["saving_pct"] for r in rows), np.mean),
                "median_saving_pct": _stat((r["saving_pct"] for r in rows), np.median),
                "mean_regret_vnd": _stat((r["regret"] for r in rows), np.mean),
                "median_regret_vnd": _stat((r["regret"] for r in rows), np.median),
                "worse_rate": _stat((float(r["worse"]) for r in rows), np.mean),
                "saving_ci": cluster_ci(np.array([r["saving"] for r in rows], dtype=float), hotels),
                "worse_ci": cluster_ci(np.array([float(r["worse"]) for r in rows], dtype=float), hotels)}

    censored = [o for o in outcomes if o["status"] == "censored"]
    return {"n_series": n, "n_hotels": len({o["hotel_id"] for o in outcomes}), "n_waited": len(waited),
            "wait_rate": len(waited) / n if n else None, "status_all": rates(outcomes), "status_waited": rates(waited),
            "censored_last_obs_at_window_end": sum(bool(o["last_obs_at_window_end"]) for o in censored),
            "censored_stopped_earlier": sum(not o["last_obs_at_window_end"] for o in censored),
            "skipped_days_total": sum(o["skipped_days"] for o in outcomes),
            "resolved": money(resolved), "resolved_waited": money([o for o in resolved if o["waited"]])}


def by_group(outcomes: list[dict], key: Callable) -> dict:
    groups: dict[str, list[dict]] = {}
    for o in outcomes:
        groups.setdefault(str(key(o)), []).append(o)
    return {name: summarize_booker(rows) for name, rows in sorted(groups.items())}


def lead_bucket(lead: int) -> str:
    """Dataset buckets (dataset_builder.feature_spec.LEAD_TIME_BUCKETS), inclusive upper bounds; a test keeps both in step."""
    for upper, name in ((2, "lt3"), (6, "3-7"), (13, "7-14"), (29, "14-30"), (59, "30-60")):
        if lead <= upper:
            return name
    return "gt60"


def paired(model: list[dict], other: list[dict]) -> dict:
    """Series resolved under both policies, with each policy's own coverage."""
    if [o["key"] for o in model] != [o["key"] for o in other]:
        raise D0Error("paired policies must run on the same series")
    both = [(a, b) for a, b in zip(model, other) if a["status"] == "resolved" and b["status"] == "resolved"]
    hotels = np.array([a["hotel_id"] for a, _ in both], dtype=object)
    n = len(model)
    return {"n_series": n,
            "coverage_model": sum(o["status"] == "resolved" for o in model) / n if n else None,
            "coverage_other": sum(o["status"] == "resolved" for o in other) / n if n else None,
            "n_common": len(both),
            "mean_saving_model": _stat((a["saving"] for a, _ in both), np.mean),
            "mean_saving_other": _stat((b["saving"] for _, b in both), np.mean),
            "worse_rate_model": _stat((float(a["worse"]) for a, _ in both), np.mean),
            "worse_rate_other": _stat((float(b["worse"]) for _, b in both), np.mean),
            "saving_difference_ci": cluster_ci(np.array([a["saving"] - b["saving"] for a, b in both], dtype=float), hotels)}


def run_booker(window: pd.DataFrame, *, window_end, horizons: Iterable[int] = BOOKER_HORIZONS,
               model_horizons_available: Iterable[int] = BOOKER_HORIZONS, threshold_pct: float = 2.0,
               fill_unresolved: bool = False) -> dict:
    """Headline needs forecasts for every horizon in `horizons`; otherwise M is not evaluated."""
    horizons = tuple(horizons)
    if not isfinite(threshold_pct) or threshold_pct < 0:
        raise D0Error("threshold must be finite and nonnegative")
    end = day_number(window_end)
    if len(window) and int(window["obs_day"].max()) > end:
        raise D0Error("window rows extend past the window end")
    series, only_lead0 = booker_series(window)

    def run(rows, rule):
        return [walk(s, rule, window_end=end, fill_unresolved=fill_unresolved) for s in rows]

    result: dict = {"threshold_pct": threshold_pct, "horizons": list(horizons), "fill_unresolved": fill_unresolved,
                    "n_series_with_lead": len(series), "n_series_lead0_only": only_lead0}
    available = set(model_horizons_available)
    absent = [h for h in horizons if h not in available or f"pred_h{h}" not in window.columns]
    r_all = run(series, mean7_rule(threshold_pct))
    result["mean7_own_population"] = summarize_booker(r_all)
    if absent:
        result["model"] = {"status": "not_evaluated", "reason": f"no granted forecast for horizon(s) {absent}"}
        return result

    primary, dropped, coverage = [], [], {h: {"quotes": 0, "with_forecast": 0, "by_day": {}} for h in horizons}
    for item in series:
        for row in item["rows"]:
            for h in needed_horizons(row["lead_time"], horizons) if row["lead_time"] >= 1 else []:
                value = row.get(f"pred_h{h}", np.nan)
                ok = bool(isfinite(value) and value > 0)
                day = coverage[h]["by_day"].setdefault(int(row["obs_day"]), [0, 0])
                coverage[h]["quotes"] += 1
                coverage[h]["with_forecast"] += ok
                day[0] += 1
                day[1] += ok
        (primary if first_missing_forecast(item, horizons) is None else dropped).append(item)

    m = run(primary, model_rule(horizons, threshold_pct))
    r = run(primary, mean7_rule(threshold_pct))
    now = run(primary, book_now)
    hold = run(primary, wait_until_checkin)
    result.update(
        prediction_coverage={str(h): {"quotes": c["quotes"], "with_forecast": c["with_forecast"],
                                      "by_day": {str(np.datetime64(d, "D")): {"quotes": v[0], "with_forecast": v[1]} for d, v in sorted(c["by_day"].items())}}
                             for h, c in coverage.items()},
        n_primary=len(primary), n_primary_hotels=len({s["hotel_id"] for s in primary}), n_excluded_missing_forecast=len(dropped),
        model={"status": "evaluated", **summarize_booker(m)},
        model_by_city=by_group(m, lambda o: o["city"]),
        model_by_start_lead=by_group(m, lambda o: lead_bucket(o["start_lead"])),
        mean7=summarize_booker(r), book_now=summarize_booker(now), wait_until_checkin=summarize_booker(hold),
        paired={"model_vs_book_now": paired(m, now), "model_vs_mean7": paired(m, r), "model_vs_wait_until_checkin": paired(m, hold)},
        excluded_book_at_first_missing=summarize_booker(run(dropped, model_rule(horizons, threshold_pct, book_at_missing=True))),
    )
    return result


# --------------------------------------------------------------------------- hotelier
def same_city_peers(target: Mapping, candidates: list[Mapping]) -> list[Mapping]:
    return candidates


def dashboard_peers(metadata: Mapping[str, float | None], *, cap: int = 15, max_gap_tenths: int = 5) -> Callable:
    """Post-hoc group of the dashboard rule from frozen end-of-period review scores."""
    tenths = {k: (None if v is None or not isfinite(v) else int(round(v * 10))) for k, v in metadata.items()}

    def select(target: Mapping, candidates: list[Mapping]) -> list[Mapping]:
        own = tenths.get(target["hotel_id"])
        if own is None:
            return []
        scored = [(abs(tenths[c["hotel_id"]] - own), str(c["hotel_id"]), c) for c in candidates if tenths.get(c["hotel_id"]) is not None]
        return [c for gap, _, c in sorted(scored, key=lambda x: x[:2]) if gap <= max_gap_tenths][:cap]

    return select


def _finite_positive(value) -> bool:
    return value is not None and isfinite(value) and value > 0


def high_demand(row: Mapping, flags: Iterable[str]) -> bool:
    values = [row.get(f) for f in flags]
    if any(v is None or pd.isna(v) for v in values):
        raise D0Error("calendar flag missing")
    return any(bool(v) for v in values)


def alert_direction(forecast: float, momentum: float, threshold: float) -> int:
    if forecast > threshold and momentum <= threshold:
        return 1
    if forecast < -threshold and momentum > threshold:
        return -1
    return 0


def _signal(group: list[dict], future: Mapping, min_peers: int, require_all: bool, change: Callable) -> dict:
    """Peer forecast from information at t, and the realised median move at t+7 on the matched peers."""
    matched = [(p, future[(p["hotel_id"], p["canonical_series_id"], p["checkin_day"])]) for p in group
               if (p["hotel_id"], p["canonical_series_id"], p["checkin_day"]) in future]
    out = {"n": len(group), "forecast": None, "n_matched": len(matched), "market": None}
    if len(group) < min_peers:
        return out
    out["forecast"] = float(np.median([change(p) for p in group]))
    if len(matched) >= min_peers and not (require_all and len(matched) < len(group)):
        out["market"] = float(np.median([ratio(later, p["current_price"]) for p, later in matched]))
    return out


def hotelier_units(window: pd.DataFrame, *, window_end, horizon: int = HOTELIER_HORIZON, threshold_pct: float = 2.0,
                   min_peers: int = MIN_PEERS, demand_flags: Iterable[str] | None = DEMAND_FLAGS,
                   require_all_matched: bool = False, peer_filter: Callable = same_city_peers,
                   train_hotels: set | None = None, with_model: bool = True) -> list[dict]:
    """One record per (hotel, check-in, observation date) with lead_time >= horizon and t+horizon inside the window."""
    end = day_number(window_end)
    if len(window) and int(window["obs_day"].max()) > end:
        raise D0Error("window rows extend past the window end")
    if window.duplicated(["hotel_id", "checkin_day", "obs_day"]).any() or \
            (window.groupby(["hotel_id", "checkin_day"])["canonical_series_id"].nunique() > 1).any():
        raise D0Error("a (hotel, check-in) pair has more than one series")
    if with_model and f"pred_h{horizon}" not in window.columns:
        raise D0Error(f"no pred_h{horizon} column")
    records = window.to_dict("records")
    by_group: dict[tuple, list[dict]] = {}
    price_at: dict[tuple, float] = {}
    for row in records:
        by_group.setdefault((row["city"], row["checkin_day"], row["obs_day"]), []).append(row)
        price_at[(row["hotel_id"], row["canonical_series_id"], row["checkin_day"], row["obs_day"])] = float(row["current_price"])
    threshold = threshold_pct / 100
    units = []
    for (city, checkin, t), group in sorted(by_group.items(), key=lambda kv: (str(kv[0][0]), kv[0][1], kv[0][2])):
        if checkin - t < horizon or t + horizon > end:
            continue
        future = {(p["hotel_id"], p["canonical_series_id"], p["checkin_day"]): price_at[k]
                  for p in group for k in [(p["hotel_id"], p["canonical_series_id"], p["checkin_day"], t + horizon)] if k in price_at}
        for target in group:
            g0 = peer_filter(target, [p for p in group if p["hotel_id"] != target["hotel_id"]])
            lag = target.get("price_lag_7", np.nan)
            m = ratio(target["current_price"], lag) if _finite_positive(lag) else None
            unit = {"hotel_id": target["hotel_id"], "city": city, "checkin_day": checkin, "obs_day": t, "lead_time": int(checkin - t),
                    "n_g0": len(g0), "momentum": m,
                    "high_demand": True if demand_flags is None else high_demand(target, demand_flags),
                    "n_peers_unseen_in_train": None if train_hotels is None else sum(p["hotel_id"] not in train_hotels for p in g0),
                    "target_later": future.get((target["hotel_id"], target["canonical_series_id"], target["checkin_day"]))}
            rules = {"R": ([p for p in g0 if _finite_positive(p.get("price_lag_7", np.nan))],
                           lambda p: ratio(p["current_price"], p["price_lag_7"]))}
            if with_model:
                rules["M"] = ([p for p in g0 if _finite_positive(p.get(f"pred_h{horizon}", np.nan))],
                              lambda p: ratio(p[f"pred_h{horizon}"], p["current_price"]))
            def score(members: list, change: Callable) -> dict:
                s = _signal(members, future, min_peers, require_all_matched, change)
                computable = s["forecast"] is not None and m is not None
                direction = alert_direction(s["forecast"], m, threshold) if computable and unit["high_demand"] else 0
                confirmed = gap = None
                if direction and s["market"] is not None:
                    confirmed = bool(np.sign(s["market"]) == np.sign(s["forecast"]) and abs(s["market"]) > threshold)
                    if unit["target_later"] is not None:
                        gap = float(np.sign(s["forecast"]) * (target["current_price"] * (1 + s["market"]) - unit["target_later"]))
                return {**s, "computable": computable, "direction": direction, "confirmed": confirmed, "gap_vnd": gap}

            for name, (members, change) in rules.items():
                unit[name] = score(members, change)
            if with_model:
                # panel chung J1: cung peer cho ca hai tin hieu, nen cung mot ket cuc tren J2
                usable = {id(p) for p in rules["R"][0]}
                panel = [p for p in rules["M"][0] if id(p) in usable]
                unit["panel"] = {name: score(panel, change) for name, (_, change) in rules.items()}
            units.append(unit)
    return units


def summarize_hotelier(units: list[dict], rule: str, *, threshold_pct: float = 2.0, min_matched_alerts: int = 30) -> dict:
    threshold = threshold_pct / 100
    signal = [u for u in units if u[rule]["forecast"] is not None]
    with_m = [u for u in signal if u["momentum"] is not None]
    demand = [u for u in with_m if u["high_demand"]]
    alerts = [u for u in demand if u[rule]["direction"]]
    matched = [u for u in alerts if u[rule]["market"] is not None]
    confirmed = [u for u in matched if u[rule]["confirmed"]]
    gaps = [u for u in matched if u[rule]["gap_vnd"] is not None]
    first: dict[tuple, dict] = {}
    for u in sorted(alerts, key=lambda x: x["obs_day"]):
        first.setdefault((u["hotel_id"], u["checkin_day"]), u)
    enough = len(matched) >= min_matched_alerts

    def gap_block(rows: list[dict]) -> dict:
        values = [u[rule]["gap_vnd"] for u in rows if u[rule]["gap_vnd"] is not None]
        return {"n": len(values), "median_vnd": _stat(values, np.median) if enough else None,
                "mean_vnd": _stat(values, np.mean) if enough else None,
                "share_positive": _stat([float(v > 0) for v in values], np.mean) if enough else None}

    base = [u for u in units if u["high_demand"] and u[rule]["market"] is not None]
    base_hotels = np.array([u["hotel_id"] for u in base], dtype=object)
    rates = {}
    for name, test in (("up", lambda u: u[rule]["market"] > threshold), ("down", lambda u: u[rule]["market"] < -threshold)):
        rates[name] = cluster_ci(np.array([float(test(u)) for u in base]), base_hotels)
    confirm_hotels = np.array([u["hotel_id"] for u in matched], dtype=object)
    unseen = [u["n_peers_unseen_in_train"] for u in units if u["n_peers_unseen_in_train"] is not None]
    return {"rule": rule,
            "funnel": {"units": len(units), "peer_signal": len(signal), "with_momentum": len(with_m), "high_demand": len(demand),
                       "alerts_up": sum(u[rule]["direction"] == 1 for u in alerts),
                       "alerts_down": sum(u[rule]["direction"] == -1 for u in alerts),
                       "alerts_matched": len(matched), "alerts_confirmed": len(confirmed), "alerts_with_target_later": len(gaps)},
            "n_target_hotels_high_demand": len({u["hotel_id"] for u in demand}),
            "peer_counts": {"median_g0": _stat((u["n_g0"] for u in units), np.median),
                            "median_signal": _stat((u[rule]["n"] for u in units), np.median),
                            "median_matched": _stat((u[rule]["n_matched"] for u in units), np.median),
                            "mean_peers_unseen_in_train": _stat(unseen, np.mean)},
            "confirmation": cluster_ci(np.array([float(u[rule]["confirmed"]) for u in matched]), confirm_hotels) if enough else {"n": len(matched), "mean": None, "ci95": None},
            "target_gap_all": gap_block(matched), "target_gap_confirmed": gap_block(confirmed),
            "base_rate_high_demand": rates,
            "first_alert_lead_time": {"n": len(first), "median": _stat((u["lead_time"] for u in first.values()), np.median)},
            "alerts_by_city": _counts(alerts, rule, lambda u: u["city"]),
            "alerts_by_lead": _counts(alerts, rule, lambda u: lead_bucket(u["lead_time"]))}


def _counts(alerts: list[dict], rule: str, key: Callable) -> dict:
    out: dict[str, dict] = {}
    for u in alerts:
        block = out.setdefault(str(key(u)), {"alerts": 0, "matched": 0, "confirmed": 0})
        block["alerts"] += 1
        block["matched"] += u[rule]["market"] is not None
        block["confirmed"] += bool(u[rule]["confirmed"])
    return dict(sorted(out.items()))


def rate_difference_ci(num_a: np.ndarray, den_a: np.ndarray, num_b: np.ndarray, den_b: np.ndarray, clusters: np.ndarray, *,
                       draws: int = BOOTSTRAP_DRAWS, seed: int = BOOTSTRAP_SEED) -> dict:
    """sum(num_a)/sum(den_a) - sum(num_b)/sum(den_b), resampling hotels; draws without any alert on one side are dropped."""
    if not len(clusters) or not den_a.sum() or not den_b.sum():
        return {"difference": None, "ci95": None, "n_hotels": 0, "draws_used": 0}
    codes, uniques = pd.factorize(clusters)
    k = len(uniques)
    totals = [np.bincount(codes, weights=np.asarray(v, dtype=float), minlength=k) for v in (num_a, den_a, num_b, den_b)]
    out = {"difference": float(num_a.sum() / den_a.sum() - num_b.sum() / den_b.sum()), "ci95": None, "n_hotels": int(k), "draws_used": 0}
    if k >= 2:
        picks = np.random.default_rng(seed).integers(0, k, size=(draws, k))
        na, da, nb, db = (t[picks].sum(axis=1) for t in totals)
        valid = (da > 0) & (db > 0)
        out["draws_used"] = int(valid.sum())
        if valid.any():
            diff = na[valid] / da[valid] - nb[valid] / db[valid]
            out["ci95"] = [float(np.percentile(diff, 2.5)), float(np.percentile(diff, 97.5))]
    return out


def compare_signals(units: list[dict], *, min_matched_alerts: int = 30, threshold_pct: float = 2.0) -> dict:
    """M against the momentum rule on the common peer panel J1 = G1_M and G1_R, scored against one shared outcome on J2."""
    comparable = [u for u in units if u["panel"]["M"]["computable"]]
    panel = [{**u, "M": u["panel"]["M"], "R": u["panel"]["R"]} for u in comparable]
    matched = [u for u in panel if u["high_demand"] and u["M"]["market"] is not None]
    cross = {name: {"units": 0, "confirmed_model": 0, "confirmed_momentum": 0} for name in ("both", "model_only", "momentum_only", "neither")}
    for u in matched:
        a, b = bool(u["M"]["direction"]), bool(u["R"]["direction"])
        cell = cross["both" if a and b else "model_only" if a else "momentum_only" if b else "neither"]
        cell["units"] += 1
        cell["confirmed_model"] += bool(u["M"]["confirmed"])
        cell["confirmed_momentum"] += bool(u["R"]["confirmed"])
    num_m, num_r = (np.array([float(bool(u[rule]["confirmed"])) for u in matched]) for rule in ("M", "R"))
    den_m, den_r = (np.array([float(u[rule]["direction"] != 0) for u in matched]) for rule in ("M", "R"))
    enough = den_m.sum() >= min_matched_alerts and den_r.sum() >= min_matched_alerts
    hotels = np.array([u["hotel_id"] for u in matched], dtype=object)
    n = len(units)
    return {"n_units": n, "n_comparable": len(panel), "n_comparable_high_demand_matched": len(matched),
            "n_target_hotels_comparable": len({u["hotel_id"] for u in panel}),
            "coverage_model_own": sum(u["M"]["computable"] for u in units) / n if n else None,
            "coverage_momentum_own": sum(u["R"]["computable"] for u in units) / n if n else None,
            "coverage_panel": len(panel) / n if n else None,
            "coverage_panel_matched": sum(u["M"]["market"] is not None for u in panel) / n if n else None,
            "model": summarize_hotelier(panel, "M", min_matched_alerts=min_matched_alerts, threshold_pct=threshold_pct),
            "momentum": summarize_hotelier(panel, "R", min_matched_alerts=min_matched_alerts, threshold_pct=threshold_pct),
            "cross_alerts": cross,
            "confirmation_difference": rate_difference_ci(num_m, den_m, num_r, den_r, hotels) if enough
            else {"difference": None, "ci95": None, "n_hotels": len(set(hotels.tolist())), "draws_used": 0}}


def run_hotelier(window: pd.DataFrame, *, window_end, model_available: bool, threshold_pct: float = 2.0, **options) -> dict:
    with_model = bool(model_available) and f"pred_h{HOTELIER_HORIZON}" in window.columns
    units = hotelier_units(window, window_end=window_end, threshold_pct=threshold_pct, with_model=with_model, **options)
    result = {"threshold_pct": threshold_pct, "horizon": HOTELIER_HORIZON, "n_units": len(units),
              "momentum": summarize_hotelier(units, "R", threshold_pct=threshold_pct)}
    if with_model:
        result["model"] = {"status": "evaluated", **summarize_hotelier(units, "M", threshold_pct=threshold_pct)}
        result["model_vs_momentum_panel"] = compare_signals(units, threshold_pct=threshold_pct)
    else:
        result["model"] = {"status": "not_evaluated", "reason": "no granted h7 forecast; h3 is not substituted"}
    return result


# --------------------------------------------------------------------------- TEST eligibility (counts only)
def booker_eligibility(coverage: Mapping, *, granted: Mapping[int, bool], reload_parity: Mapping[int, bool]) -> dict:
    checks = {
        "granted_h1_h3": all(granted.get(h, False) for h in BOOKER_HORIZONS),
        "local_reload_parity_h1_h3": all(reload_parity.get(h, False) for h in BOOKER_HORIZONS),
        "primary_series_ge_200": coverage.get("n_primary", 0) >= 200,
        "primary_hotels_ge_30": coverage.get("n_primary_hotels", 0) >= 30,
        "model_resolved_ge_100": coverage.get("model_resolved", 0) >= 100,
    }
    return {"eligible": all(checks.values()), "checks": checks}


def hotelier_eligibility(coverage: Mapping, *, granted_h7: bool, reload_parity_h7: bool) -> dict:
    checks = {
        "granted_h7": bool(granted_h7),
        "local_reload_parity_h7": bool(reload_parity_h7),
        "high_demand_units_ge_200": coverage.get("high_demand_units", 0) >= 200,
        "target_hotels_ge_30": coverage.get("target_hotels", 0) >= 30,
    }
    return {"eligible": all(checks.values()), "checks": checks}


def booker_coverage_counts(result: Mapping) -> dict:
    if result["model"]["status"] != "evaluated":
        return {"n_primary": 0, "n_primary_hotels": 0, "model_resolved": 0}
    return {"n_primary": result["n_primary"], "n_primary_hotels": result["n_primary_hotels"],
            "model_resolved": result["model"]["status_all"]["resolved"]["n"]}


def hotelier_coverage_counts(result: Mapping) -> dict:
    if result["model"]["status"] != "evaluated":
        return {"high_demand_units": 0, "target_hotels": 0}
    return {"high_demand_units": result["model"]["funnel"]["high_demand"],
            "target_hotels": result["model"]["n_target_hotels_high_demand"]}
