# Synthetic five-hotel warehouse scenarios used by dataset builder tests
from __future__ import annotations

import datetime as dt

from warehouse_fixture import FxItem, FxObs, FxRun, FxSource, room

D, T = dt.date, dt.datetime

HOTELS = {"h1": "Hà Nội", "h2": "Hà Nội", "h3": "Đà Lạt", "h4": "Phú Quốc", "h5": "Vũng Tàu"}
DAYS = range(1, 13)
CHECKIN_FAR = D(2026, 9, 20)
CHECKIN_FAR2 = D(2026, 9, 21)

HOLIDAYS_CSV = (
    "holiday_date,event_code,name,event_type,scope,city,is_tet,status,source_url\n"
    "2026-09-02,national_day,Quoc khanh,public_holiday,national,,0,confirmed,https://example.test\n"
    "2026-09-14,fest1,Le hoi Phu Quoc,festival,city,Phú Quốc,0,confirmed,https://example.test\n"
)


def price_a(day: int) -> int:
    return 100_000 + 10_000 * day


def finished(day: int) -> dt.datetime:
    return T(2026, 9, day, 10, 30)


def observed(day: int) -> dt.datetime:
    return T(2026, 9, day, 10, 15)


def dataset_fixture_spec() -> dict:
    runs = [FxRun(d, T(2026, 9, d, 10, 0), finished(d)) for d in DAYS]
    items: list[FxItem] = []
    obs: list[FxObs] = []
    ownership: list[tuple] = []
    rec = [0]

    def add_obs(item_id, day, price, spec=None, index=0):
        rec[0] += 1
        obs.append(FxObs(rec[0], item_id, observed(day), price, spec, index))

    for d in DAYS:
        items.append(FxItem(100 + d, d, "h1", CHECKIN_FAR, "success", finished(d)))
        add_obs(100 + d, d, price_a(d), room("A"), 0)
        if d % 2 == 0:
            add_obs(100 + d, d, price_a(d) + 5_000, room("B"), 1)
        items.append(FxItem(200 + d, d, "h2", CHECKIN_FAR, "success", finished(d)))
        add_obs(200 + d, d, price_a(d), room("A"), 0)
        add_obs(200 + d, d, price_a(d) + 1_000, room("A"), 1)
        if d <= 2:
            items.append(FxItem(300 + d, d, "h3", CHECKIN_FAR, "success", finished(d)))
            add_obs(300 + d, d, price_a(d), room("A"), 0)
        items.append(FxItem(400 + d, d, "h4", CHECKIN_FAR2, "success", finished(d)))
        add_obs(400 + d, d, price_a(d) * 2, room("A") if d <= 5 else room("C"), 0)
        if d == 7:
            items.append(FxItem(500 + d, d, "h5", CHECKIN_FAR2, "sold_out", finished(d)))
            add_obs(500 + d, d, None, None, 0)
        else:
            items.append(FxItem(500 + d, d, "h5", CHECKIN_FAR2, "success", finished(d)))
            add_obs(500 + d, d, price_a(d) * 3, room("A"), 0)
        crawl = D(2026, 9, d)
        ownership.append(("local_primary", crawl, "N1", CHECKIN_FAR))
        ownership.append(("local_primary", crawl, "N2", CHECKIN_FAR2))
    return {
        "sources": [FxSource("local_primary", 0, runs, items, obs, dump_taken_at="2026-09-13T00:00:00Z")],
        "hotels": HOTELS, "ownership_rows": ownership, "holidays_csv": HOLIDAYS_CSV,
    }
