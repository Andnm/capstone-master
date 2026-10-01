# Converts UTC timestamps to Vietnam calendar dates with a fixed +07:00 offset
from __future__ import annotations

import datetime as dt

import pandas as pd

VN_OFFSET = dt.timedelta(hours=7)
VN_OFFSET_LABEL = "+07:00"


def to_vn_date(observed_at_utc: dt.datetime) -> dt.date:
    if not isinstance(observed_at_utc, dt.datetime):
        raise TypeError(f"can datetime.datetime, nhan {type(observed_at_utc)!r}")
    if observed_at_utc.tzinfo is not None:
        raise ValueError(
            f"observed_at_utc phai la NAIVE datetime (quy uoc: da la UTC) - nhan tzinfo="
            f"{observed_at_utc.tzinfo!r}. Neu gia tri that su tz-aware, strip tz truoc va tu xac nhan "
            f"no dung la UTC, khong goi thang ham nay."
        )
    return (observed_at_utc + VN_OFFSET).date()


def to_vn_date_series(observed_at_utc: "pd.Series") -> "pd.Series":
    if not pd.api.types.is_datetime64_any_dtype(observed_at_utc):
        raise TypeError(f"can cot datetime64, nhan dtype={observed_at_utc.dtype!r}")
    if isinstance(observed_at_utc.dtype, pd.DatetimeTZDtype):
        raise ValueError(
            "cot dang tz-aware - EDA quy uoc datetime tu warehouse la NAIVE UTC, khong duoc gan tz o day."
        )
    if observed_at_utc.isna().any():
        raise ValueError(
            "cot co gia tri NULL/NaT - observed_at la NOT NULL trong warehouse; NULL o day nghia la "
            "query/join da lam mat dong, phai dieu tra truoc khi tinh ngay VN."
        )
    return (observed_at_utc + VN_OFFSET).dt.date


def lead_time_days(checkin_date: dt.date, observed_at_utc: dt.datetime) -> int:
    return (checkin_date - to_vn_date(observed_at_utc)).days


def lead_time_days_series(checkin_date: "pd.Series", observed_at_utc: "pd.Series") -> "pd.Series":
    vn_date = to_vn_date_series(observed_at_utc)
    checkin_normalized = pd.to_datetime(checkin_date).dt.date
    return pd.Series(
        [(c - v).days for c, v in zip(checkin_normalized, vn_date)],
        index=checkin_date.index, dtype="int64",
    )
