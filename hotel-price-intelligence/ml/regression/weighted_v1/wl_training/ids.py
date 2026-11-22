"""ID hang co phien ban (protocol muc 3): `wlr-row-v1:` + SHA-256(JSON [samples_sha256, "h{h}", hotel_id, checkin_date, canonical_series_id, vn_observation_date]).
Nam truong cuoi deu la `str` (ngay ISO YYYY-MM-DD) de cau noi tep du bao dong bang (ngay chuoi) voi samples.parquet (date32) cho CUNG ID.
"""
from __future__ import annotations

import hashlib
import json

import numpy as np
import pandas as pd

from .common import WLFailed, WLInvalidInput

ID_PREFIX = "wlr-row-v1:"
GRAIN4 = ["hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date"]


def normalize_iso(values) -> np.ndarray:
    """Ngay -> chuoi ISO `YYYY-MM-DD` (nhan date, datetime, chuoi). Khong dung duoc => WLInvalidInput."""
    s = pd.Series(values)
    try:
        out = pd.to_datetime(s).dt.strftime("%Y-%m-%d")
    except Exception as exc:  # noqa: BLE001
        raise WLInvalidInput(f"khong chuan hoa duoc cot ngay sang ISO: {type(exc).__name__}: {exc}") from exc
    if out.isna().any():
        raise WLInvalidInput("cot ngay co gia tri thieu sau chuan hoa")
    return out.to_numpy(dtype=object)


def build_row_ids(samples_sha256: str, horizon: int, frame: pd.DataFrame) -> np.ndarray:
    """Mang ID (object/str) theo THU TU HANG CUA `frame`. Thieu cot grain => WLInvalidInput."""
    missing = [c for c in GRAIN4 if c not in frame.columns]
    if missing:
        raise WLInvalidInput(f"thieu cot grain de dung ID: {missing}")
    for col in GRAIN4:                                          # gia tri thieu THAT bi tu choi TRUOC astype(str) (None -> "None" se lam hai grain khac nhau trung nhau)
        if frame[col].isna().any():
            raise WLInvalidInput(f"cot grain {col!r} co {int(frame[col].isna().sum())} gia tri thieu")
    for col in ("hotel_id", "canonical_series_id"):
        if (frame[col].astype(str).str.strip() == "").any():
            raise WLInvalidInput(f"cot grain {col!r} co chuoi rong/chi khoang trang")
    hotel = frame["hotel_id"].astype(str).to_numpy(dtype=object)
    series = frame["canonical_series_id"].astype(str).to_numpy(dtype=object)
    checkin = normalize_iso(frame["checkin_date"])
    obs = normalize_iso(frame["vn_observation_date"])
    tag = f"h{int(horizon)}"
    ids = np.empty(len(frame), dtype=object)
    for i in range(len(frame)):
        payload = json.dumps([samples_sha256, tag, hotel[i], checkin[i], series[i], obs[i]], ensure_ascii=False, separators=(",", ":"))
        ids[i] = ID_PREFIX + hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return ids


def assert_unique_ids(ids: np.ndarray, frame: pd.DataFrame | None = None, label: str = "ids") -> None:
    """ID duy nhat; neu co `frame` thi grain bon cot cung duy nhat. Trung/thieu => WLFailed."""
    ids = np.asarray(ids, dtype=object)
    if len(ids) == 0:
        raise WLFailed(f"{label}: rong")
    if pd.isna(pd.Series(ids)).any():
        raise WLFailed(f"{label}: co ID thieu")
    if len(set(ids.tolist())) != len(ids):
        raise WLFailed(f"{label}: ID trung ({len(ids) - len(set(ids.tolist()))} ID trung)")
    if frame is not None:
        key = pd.DataFrame({"hotel": frame["hotel_id"].astype(str).to_numpy(), "series": frame["canonical_series_id"].astype(str).to_numpy(),
                            "checkin": normalize_iso(frame["checkin_date"]), "obs": normalize_iso(frame["vn_observation_date"])})
        if key.duplicated().any():
            raise WLFailed(f"{label}: grain bon cot trung ({int(key.duplicated().sum())} hang)")


def map_by_id(source_ids: np.ndarray, target_ids: np.ndarray) -> np.ndarray:
    """Vi tri trong `source_ids` cho tung phan tu cua `target_ids` (1-1 bat buoc; thieu/trung => WLFailed). Dung de ghep du bao dung ID, khong dua vao thu tu."""
    source_ids, target_ids = np.asarray(source_ids, dtype=object), np.asarray(target_ids, dtype=object)
    assert_unique_ids(source_ids, label="source_ids")
    assert_unique_ids(target_ids, label="target_ids")
    pos = {k: i for i, k in enumerate(source_ids.tolist())}
    missing = [k for k in target_ids.tolist() if k not in pos]
    if missing:
        raise WLFailed(f"{len(missing)} ID dich khong co trong nguon (cau noi khong 1-1)")
    if len(target_ids) != len(source_ids):
        raise WLFailed(f"so ID nguon {len(source_ids)} != so ID dich {len(target_ids)} (cau noi khong 1-1)")
    return np.array([pos[k] for k in target_ids.tolist()], dtype=np.int64)
