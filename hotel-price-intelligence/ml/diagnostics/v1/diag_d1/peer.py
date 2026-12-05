"""Proxy nhom so sanh (PHASE-D-PROTO §7, bo sung SAU khi TEST da mo, tham do): chi dung quan sat o ngay t-1 cua khach san KHAC cung thanh pho, cung ngay nhan phong."""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import pins


def _days(series: pd.Series) -> np.ndarray:
    return pd.to_datetime(series.astype(str), format="%Y-%m-%d").to_numpy("datetime64[D]")


def peer_table(pool: pd.DataFrame) -> dict[tuple[str, np.datetime64, np.datetime64], tuple[np.ndarray, np.ndarray]]:
    """(thanh pho, ngay nhan phong, ngay quan sat) -> (khach san, trung vi gia cac chuoi cua khach san do)."""
    work = pd.DataFrame({"city": pool["city"].astype(str).to_numpy(), "hotel_id": pool["hotel_id"].astype(str).to_numpy(),
                         "d": _days(pool["checkin_date"]), "t": _days(pool["vn_observation_date"]), "price": pool["current_price"].to_numpy(float)})
    med = work.groupby(["city", "d", "t", "hotel_id"], sort=True)["price"].median().reset_index()
    cities, ds, ts = med["city"].to_numpy(str), med["d"].to_numpy("datetime64[D]"), med["t"].to_numpy("datetime64[D]")
    hotels, prices = med["hotel_id"].to_numpy(str), med["price"].to_numpy(float)
    table: dict[tuple[str, np.datetime64, np.datetime64], list[int]] = {}
    for i, key in enumerate(zip(cities.tolist(), ds.astype("int64").tolist(), ts.astype("int64").tolist())):
        table.setdefault(key, []).append(i)
    return {key: (hotels[ix], prices[ix]) for key, ix in table.items()}


def peer_features(frame: pd.DataFrame, table: dict, *, min_peers: int = pins.PEER_MIN) -> tuple[np.ndarray, np.ndarray]:
    """(peer_price_ratio, peer_count) theo thu tu hang cua `frame`. Thieu (NaN) khi it hon `min_peers` khach san khac co quan sat o t-1."""
    cities = frame["city"].astype(str).tolist()
    hotels = frame["hotel_id"].astype(str).tolist()
    ds = _days(frame["checkin_date"]).astype("int64").tolist()
    prev = (_days(frame["vn_observation_date"]) - np.timedelta64(1, "D")).astype("int64").tolist()
    current = frame["current_price"].to_numpy(float)
    ratio = np.full(len(frame), np.nan)
    count = np.zeros(len(frame))
    for i, (city, hotel, d, t) in enumerate(zip(cities, hotels, ds, prev)):
        got = table.get((city, d, t))
        if got is None:
            continue
        others = got[1][got[0] != hotel]
        count[i] = len(others)
        if len(others) >= min_peers:
            ratio[i] = current[i] / float(np.median(others))
    return ratio, count
