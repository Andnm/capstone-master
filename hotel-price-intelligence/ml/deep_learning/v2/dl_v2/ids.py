# Deterministic row IDs hashed from sample identity for deep learning rows
from __future__ import annotations

import hashlib
import json
from typing import Any, Sequence

import numpy as np

from . import ID_PREFIX
from .common import DLInvalid, iso_date, iso_dates


def row_id(samples_sha256: str, horizon: int, hotel_id: str, checkin_iso: str, canonical_series_id: str, obs_iso: str) -> str:
    if not isinstance(horizon, (int, np.integer)) or isinstance(horizon, bool):
        raise DLInvalid("horizon phai la so nguyen")
    for name, value in (("samples_sha256", samples_sha256), ("hotel_id", hotel_id), ("checkin", checkin_iso), ("canonical_series_id", canonical_series_id), ("obs", obs_iso)):
        if not isinstance(value, str):
            raise DLInvalid(f"row_id: {name} phai la chuoi, nhan {type(value).__name__}")
    payload = json.dumps([samples_sha256, int(horizon), hotel_id, iso_date(checkin_iso), canonical_series_id, iso_date(obs_iso)], ensure_ascii=False, separators=(",", ":"))
    return ID_PREFIX + ":" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def row_ids(frame: Any, samples_sha256: str, horizon: int) -> np.ndarray:
    hotel = frame["hotel_id"].astype(str).to_numpy()
    series = frame["canonical_series_id"].astype(str).to_numpy()
    checkin = iso_dates(frame["checkin_date"].to_numpy())
    obs = iso_dates(frame["vn_observation_date"].to_numpy())
    ids = np.array([row_id(samples_sha256, int(horizon), h, c, s, o) for h, c, s, o in zip(hotel, checkin, series, obs)], dtype=object)
    if len(set(ids.tolist())) != len(ids):
        raise DLInvalid(f"row ID trung: {len(ids) - len(set(ids.tolist()))} hang")
    return ids


def ids_sha256(ids: Sequence[str]) -> str:
    digest = hashlib.sha256()
    for value in sorted(ids):
        digest.update(value.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def ids_ordered_sha256(ids: Sequence[str]) -> str:
    digest = hashlib.sha256()
    for value in ids:
        digest.update(value.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()
