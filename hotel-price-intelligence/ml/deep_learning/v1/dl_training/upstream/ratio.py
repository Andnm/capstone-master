from __future__ import annotations

import hashlib

import numpy as np
import pandas as pd


STABLE_SORT = ["vn_observation_date", "hotel_id", "checkin_date", "canonical_series_id", "warehouse_record_id"]


DATE_COLUMNS = ("checkin_date", "vn_observation_date")


RATIO_BLOCK_COLUMNS = ("r_mean14", "r_max14", "r_min14", "log_current", "cv7", "abs_velocity")


RATIO_BLOCK_DEFINITION = (
    "r_mean14=current/price_rolling_mean_14 [mean>0]; r_max14=current/price_max_trailing_14 [den>0]; r_min14=current/price_min_trailing_14 [den>0]; "
    "log_current=ln(current) [current>0]; cv7=price_rolling_std_7/price_rolling_mean_7 [mean>0, std>=0]; abs_velocity=|price_velocity|; "
    "non-finite or non-positive denominator => NaN")


RATIO_BLOCK_SHA256 = hashlib.sha256(RATIO_BLOCK_DEFINITION.encode("utf-8")).hexdigest()


def stable_sort(frame: pd.DataFrame) -> pd.DataFrame:
    out = frame.copy()
    for column in DATE_COLUMNS:
        out[column] = out[column].astype(str)
    return out.sort_values(STABLE_SORT, kind="mergesort").reset_index(drop=True)


def add_ratio_block(frame: pd.DataFrame) -> pd.DataFrame:
    out = frame.copy()
    cur = pd.to_numeric(out["current_price"], errors="coerce").to_numpy(float)
    invalid: dict[str, int] = {}

    def num(column: str) -> np.ndarray:
        return pd.to_numeric(out[column], errors="coerce").to_numpy(float)

    def finalize(name: str, result: np.ndarray, valid_inputs: np.ndarray) -> np.ndarray:
        bad = valid_inputs & ~np.isfinite(result)
        invalid[name] = int(bad.sum())
        result = np.where(np.isfinite(result), result, np.nan)
        return result

    def ratio(name: str, den: np.ndarray) -> np.ndarray:
        ok = np.isfinite(cur) & np.isfinite(den) & (den > 0)
        result = np.full(len(out), np.nan)
        with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
            result[ok] = cur[ok] / den[ok]
        return finalize(name, result, ok)

    out["r_mean14"] = ratio("r_mean14", num("price_rolling_mean_14"))
    out["r_max14"] = ratio("r_max14", num("price_max_trailing_14"))
    out["r_min14"] = ratio("r_min14", num("price_min_trailing_14"))
    log_current = np.full(len(out), np.nan)
    ok = np.isfinite(cur) & (cur > 0)
    log_current[ok] = np.log(cur[ok])
    out["log_current"] = finalize("log_current", log_current, ok)
    mean7, std7 = num("price_rolling_mean_7"), num("price_rolling_std_7")
    cv7 = np.full(len(out), np.nan)
    ok = np.isfinite(mean7) & (mean7 > 0) & np.isfinite(std7) & (std7 >= 0)
    with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
        cv7[ok] = std7[ok] / mean7[ok]
    out["cv7"] = finalize("cv7", cv7, ok)
    velocity = num("price_velocity")
    abs_velocity = np.full(len(out), np.nan)
    ok = np.isfinite(velocity)
    abs_velocity[ok] = np.abs(velocity[ok])
    out["abs_velocity"] = finalize("abs_velocity", abs_velocity, ok)
    out.attrs["ratio_block_invalid"] = invalid
    return out


def _threshold_fraction(threshold: float) -> tuple[int, int]:
    from fractions import Fraction

    frac = Fraction(str(threshold))
    return frac.numerator, frac.denominator


def strict_changed(y: np.ndarray, cur: np.ndarray, threshold: float = 0.02) -> np.ndarray:
    num, den = _threshold_fraction(threshold)
    y, cur = np.asarray(y, float), np.asarray(cur, float)
    if y.shape != cur.shape:
        raise ValueError(f"strict_changed: shape {y.shape} != {cur.shape}")
    finite = np.isfinite(y) & np.isfinite(cur)
    bound = float(max(np.abs(y[finite]).max(initial=0.0), np.abs(cur[finite]).max(initial=0.0)))
    in_domain = bool(finite.all() and (y == np.floor(y)).all() and (cur == np.floor(cur)).all() and bound * max(num, den) < 2.0 ** 53)
    if in_domain:
        return np.abs(y - cur) * den > num * cur
    return _strict_changed_exact(y, cur, finite, num, den)


def _strict_changed_exact(y: np.ndarray, cur: np.ndarray, finite: np.ndarray, num: int, den: int) -> np.ndarray:
    from fractions import Fraction  # noqa: PLC0415

    out = np.zeros(len(y.ravel()), dtype=bool)
    for i, (a, b, ok) in enumerate(zip(y.ravel().tolist(), cur.ravel().tolist(), finite.ravel().tolist())):
        if ok:
            out[i] = abs(Fraction(a) - Fraction(b)) * den > num * Fraction(b)
    return out.reshape(y.shape)


def strata_masks(y: np.ndarray, cur: np.ndarray, threshold: float = 0.02) -> dict[str, np.ndarray]:
    y, cur = np.asarray(y, float), np.asarray(cur, float)
    ordinary = (y >= 0.5 * cur) & (y <= 2.0 * cur)
    return {"all": np.ones(len(y), bool), "ordinary": ordinary, "extreme": ~ordinary,
            "changed_nonspike": ordinary & strict_changed(y, cur, threshold), "exact_unchanged": y == cur}
