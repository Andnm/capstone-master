"""Dataset TONG HOP nho cho test DL v2 (cung cot/kieu voi samples.parquet official o phan pipeline doc): sinh tu `_gen_frame`/`_assign_splits` cua v1 (phan thuan), them `warehouse_record_id`,
`dataset_version`. Khong dung du lieu that; khong can mang/GPU. `write_synth(dir, horizon)` ghi `samples.parquet`."""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd

from dataset_builder.feature_spec import CITIES, LEAD_TIME_BUCKETS

START = dt.date(2026, 8, 1)


def _bucket(lead: int) -> str:
    for lo, hi, label in LEAD_TIME_BUCKETS:
        if lo <= lead <= hi:
            return label
    return "gt60"


def _gen_frame(horizon: int, n_hotels: int, n_days: int, seed: int, offsets: tuple = (12, 26, 38)) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rows = []
    for h in range(n_hotels):
        hotel = f"hotel-{h:02d}"
        city = CITIES[h % len(CITIES)]
        base = float(rng.integers(500, 3000) * 1000)
        late = h == n_hotels - 1                       # khach san CHI xuat hien sau train => khong "seen"
        max_occ = None if rng.random() < 0.1 else int(rng.integers(1, 7))
        area = None if rng.random() < 0.05 else float(rng.integers(15, 80))
        bf = bool(rng.random() < 0.5)
        fc = None if rng.random() < 0.03 else bool(rng.random() < 0.5)
        for c_off in offsets:
            checkin = START + dt.timedelta(days=c_off)
            price = base * (1 + 0.1 * rng.normal())
            hist: list[tuple[int, float]] = []
            first_day = 24 if late else 0
            for day in range(first_day, min(c_off, n_days - 1) + 1):
                if rng.random() < 0.08 and day not in (first_day,):
                    continue                              # lo ngay
                step = 0.0 if rng.random() > 0.25 else float(rng.choice([-0.1, -0.05, 0.05, 0.08]))
                price = float(round(price * (1 + step + 0.002 * rng.normal()) / 1000) * 1000)
                prior = [(d, p) for d, p in hist if d < day]
                p_by_day = {d: p for d, p in prior}

                def lag(k: int):
                    return p_by_day.get(day - k, np.nan)
                last7 = [p for d, p in prior if day - 7 <= d <= day - 1]
                last14 = [p for d, p in prior if day - 14 <= d <= day - 1]
                last30 = [p for d, p in prior if day - 30 <= d <= day - 1]
                prev = prior[-1][1] if prior else np.nan
                since = np.nan
                if prior:
                    since = 0
                    for d, p in reversed(prior):
                        if p != price:
                            since = day - d
                            break
                    else:
                        since = day - prior[0][0]
                lead = c_off - day
                rows.append({
                    "hotel_id": hotel, "checkin_date": checkin, "canonical_series_id": f"{hotel}|{checkin.isoformat()}|room", "vn_observation_date": START + dt.timedelta(days=day),
                    "dayidx": day, "inference_mode": "cold_start" if len(prior) <= 2 else "history_enriched", "city": city, "max_occupancy": max_occ, "room_area_m2": area,
                    "breakfast_included": bf, "free_cancellation": fc, "current_price": price, "price_lag_1": lag(1), "price_lag_3": lag(3), "price_lag_7": lag(7), "price_lag_14": lag(14),
                    "price_rolling_mean_7": float(np.mean(last7)) if last7 else np.nan, "price_rolling_mean_14": float(np.mean(last14)) if last14 else np.nan,
                    "price_rolling_std_7": float(np.std(last7, ddof=1)) if len(last7) > 1 else np.nan, "price_velocity": (price - prev) / prev if prior else np.nan,
                    "price_min_trailing_14": float(np.min(last14)) if last14 else np.nan, "price_max_trailing_14": float(np.max(last14)) if last14 else np.nan,
                    "price_vs_own_mean_30": price / float(np.mean(last30)) if last30 else np.nan, "days_since_last_price_change": since, "history_observation_count": len(prior),
                    "history_span_days": float(day - prior[0][0]) if prior else np.nan, "lead_time": lead, "lead_time_bucket": _bucket(lead),
                    "rooms_left": np.nan if rng.random() < 0.4 else float(rng.integers(1, 8)), "discount_percent": np.nan if rng.random() < 0.5 else float(rng.integers(5, 90)),
                    "is_public_holiday": bool(rng.random() < 0.05), "is_holiday_eve": bool(rng.random() < 0.05), "is_tet_period": False, "is_festival_period": bool(rng.random() < 0.1),
                    "days_to_nearest_holiday": int(rng.integers(0, 30)), "is_last_minute": lead <= 3,
                })
                hist.append((day, price))
    df = pd.DataFrame(rows)
    cd = pd.to_datetime(df["checkin_date"])
    df["day_of_week"] = cd.dt.weekday.astype(int)
    df["is_weekend"] = df["day_of_week"].isin([4, 5])
    df["month"] = cd.dt.month.astype(int)
    df["week_of_year"] = cd.dt.isocalendar().week.astype(int)
    df["quarter"] = cd.dt.quarter.astype(int)
    return df


def _assign_splits(df: pd.DataFrame, horizon: int, bounds: tuple = (19, 22, 29, 31)) -> pd.DataFrame:
    train_end, val_start, val_end, test_start = bounds[0], bounds[1] + 1, bounds[2], bounds[3] + 1
    day = df["dayidx"]
    split = np.where(day <= train_end, "train", np.where(day < val_start, None, np.where(day <= val_end, "validation", np.where(day < test_start, None, "test"))))
    df["split"] = split
    # nhan: gia tai (obs + h ngay) cua cung chuoi, cung split
    key = df[["hotel_id", "checkin_date", "dayidx"]].copy()
    price_map = {(r.hotel_id, r.checkin_date, r.dayidx): p for r, p in zip(key.itertuples(index=False), df["current_price"])}
    split_map = {(r.hotel_id, r.checkin_date, r.dayidx): s for r, s in zip(key.itertuples(index=False), df["split"])}
    y, usable = [], []
    for r, s in zip(key.itertuples(index=False), df["split"]):
        k = (r.hotel_id, r.checkin_date, r.dayidx + horizon)
        ok = s is not None and k in price_map and split_map[k] == s
        y.append(price_map[k] if ok else np.nan)
        usable.append(bool(ok))
    df[f"y_price_h{horizon}"] = y
    df[f"label_usable_h{horizon}"] = usable
    seen_hotels = set(df.loc[(df["split"] == "train") & df[f"label_usable_h{horizon}"], "hotel_id"])
    df[f"hotel_seen_in_train_h{horizon}"] = df["hotel_id"].isin(seen_hotels)
    return df




def make_frame(horizons=(1, 3, 14), *, n_hotels: int = 14, n_days: int = 40, seed: int = 0, name: str = "ds_synth", offsets: tuple = (12, 26, 38), bounds: tuple = (19, 22, 29, 31)) -> pd.DataFrame:
    """Khung tong hop cho nhieu horizon cung luc (cot nhan rieng moi horizon; `split` theo ngay quan sat, chung)."""
    df = _gen_frame(horizons[0], n_hotels, n_days, seed, offsets)
    for h in horizons:
        df = _assign_splits(df, h, bounds)
    df["warehouse_record_id"] = np.arange(len(df), dtype="int64")
    df["dataset_version"] = name
    return df.drop(columns=["dayidx"])


def write_synth(directory: Path | str, horizons=(1, 3, 14), **kw) -> Path:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    df = make_frame(horizons, **kw)
    path = directory / "samples.parquet"
    df.to_parquet(path, index=False)
    return path
