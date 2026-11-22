"""Dung chuoi (protocol muc 4): K=14 quan sat gan nhat cua CUNG (hotel, checkin, canonical) co ngay <= ngay anchor (gom anchor), cu->moi, DEM PHAI, mask, KHONG noi suy.

8 kenh/buoc, cong thuc co dinh (khong thong ke hoc duoc): c0=ln(price_s/current_anchor); c1=ln(1+rooms_left_s) (thieu->0); c2=discount_s/100 (thieu->0); c3=(t-date_s)/14;
c4=(date_s-date_{s-1})/14 (buoc dau 0); c5=ln(1+lead_time_s)/5; c6=1[rooms thieu]; c7=1[discount thieu]. Dem = 0 SAU bien doi; mask rieng. `age` (ngay that) dung cho ma hoa vi tri.
Moi cua so duoc audit: ngay <= anchor, cung khoa, ngay tang ngat. Ngu canh gom hang `split=NULL` (feature qua khu, khong nhan).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from .common import DLInvalid, sha256_bytes

SEQ_LEN = 14
N_CHANNELS = 8
CONTEXT_REQUIRED = ("hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date", "current_price", "rooms_left", "discount_percent", "lead_time")


@dataclass
class Windows:
    seq: np.ndarray        # (N, K, 8) float32
    mask: np.ndarray       # (N, K) bool (True = buoc hop le)
    lengths: np.ndarray    # (N,) int64
    age: np.ndarray        # (N, K) float32 ngay that (0 o dem)
    audit: dict[str, Any]

    def take(self, idx: np.ndarray) -> "Windows":
        return Windows(self.seq[idx], self.mask[idx], self.lengths[idx], self.age[idx], dict(self.audit))


def _days(values: np.ndarray) -> np.ndarray:
    return pd.to_datetime(pd.Series(values), format="%Y-%m-%d").to_numpy().astype("datetime64[D]").astype(np.int64)


def build_windows(context: pd.DataFrame, anchors: pd.DataFrame, *, seq_len: int = SEQ_LEN) -> Windows:
    """`context`: cac cot CONTEXT_REQUIRED (+ `split` tuy chon cho audit), ngay ISO. `anchors`: 4 cot khoa; moi anchor PHAI co mat trong ngu canh."""
    missing = [c for c in CONTEXT_REQUIRED if c not in context.columns]
    if missing:
        raise DLInvalid(f"ngu canh thieu cot {missing}")
    if len(anchors) == 0:
        raise DLInvalid("khong co anchor")
    ctx = context.reset_index(drop=True)
    series_code = ctx.groupby(["hotel_id", "checkin_date", "canonical_series_id"], sort=True).ngroup().to_numpy()
    day = _days(ctx["vn_observation_date"].to_numpy())
    order = np.lexsort((day, series_code))
    s = series_code[order]
    d = day[order]
    if len(s) > 1:
        same = np.diff(s) == 0
        if (np.diff(d)[same] <= 0).any():
            raise DLInvalid("ngu canh: ngay khong tang ngat trong mot chuoi (trung/lon xon)")
    first = np.r_[0, np.flatnonzero(np.diff(s)) + 1] if len(s) else np.array([], dtype=int)
    counts = np.diff(np.r_[first, len(s)])
    pos = np.arange(len(s)) - np.repeat(first, counts)
    price = pd.to_numeric(ctx["current_price"], errors="coerce").to_numpy(float)[order]
    rooms = pd.to_numeric(ctx["rooms_left"], errors="coerce").to_numpy(float)[order]
    disc = pd.to_numeric(ctx["discount_percent"], errors="coerce").to_numpy(float)[order]
    lead = pd.to_numeric(ctx["lead_time"], errors="coerce").to_numpy(float)[order]
    split = ctx["split"].to_numpy()[order] if "split" in ctx.columns else np.full(len(s), None, dtype=object)
    key = pd.MultiIndex.from_arrays([ctx["hotel_id"].to_numpy()[order], ctx["checkin_date"].to_numpy()[order], ctx["canonical_series_id"].to_numpy()[order],
                                     ctx["vn_observation_date"].to_numpy()[order]])
    if not key.is_unique:
        raise DLInvalid("ngu canh: khoa (hotel, checkin, series, ngay) khong duy nhat")
    anchor_key = pd.MultiIndex.from_arrays([anchors["hotel_id"].to_numpy(), anchors["checkin_date"].to_numpy(), anchors["canonical_series_id"].to_numpy(),
                                            anchors["vn_observation_date"].to_numpy()])
    i = key.get_indexer(anchor_key)
    if (i < 0).any():
        raise DLInvalid(f"{int((i < 0).sum())} anchor khong co trong ngu canh")
    length = np.minimum(seq_len, pos[i] + 1).astype(np.int64)
    j = np.arange(seq_len)[None, :]
    valid = j < length[:, None]
    idx = np.where(valid, (i - length + 1)[:, None] + j, i[:, None])
    cur = price[i]
    t = d[i]
    p, rm, dc, ld, dd = price[idx], rooms[idx], disc[idx], lead[idx], d[idx]
    if not (np.isfinite(p[valid]).all() and (p[valid] > 0).all()):
        raise DLInvalid("ngu canh: gia khong huu han/khong duong o buoc hop le")
    if (np.isnan(ld[valid])).any() or (ld[valid] < 0).any() or np.isinf(ld[valid]).any():
        raise DLInvalid("ngu canh: lead_time thieu/am/khong huu han o buoc hop le")
    if np.isinf(rm[valid & ~np.isnan(rm)]).any() or (rm[valid & ~np.isnan(rm)] < 0).any() or np.isinf(dc[valid & ~np.isnan(dc)]).any() or (dc[valid & ~np.isnan(dc)] < 0).any():
        raise DLInvalid("ngu canh: rooms_left/discount_percent am hoac khong huu han")
    # audit nhan qua: ngay <= anchor, cung chuoi, ngay tang ngat
    if (dd[valid] > np.broadcast_to(t[:, None], dd.shape)[valid]).any():
        raise DLInvalid("audit: co buoc sau ngay anchor")
    if (s[idx][valid] != np.broadcast_to(s[i][:, None], idx.shape)[valid]).any():
        raise DLInvalid("audit: cua so lan sang chuoi khac")
    step_gap = np.diff(dd, axis=1)
    both = valid[:, 1:] & valid[:, :-1]
    if (step_gap[both] <= 0).any():
        raise DLInvalid("audit: ngay khong tang ngat trong cua so")
    seq = np.zeros((len(i), seq_len, N_CHANNELS))
    with np.errstate(invalid="ignore"):
        seq[:, :, 0] = np.log(p / cur[:, None])
        seq[:, :, 1] = np.where(np.isnan(rm), 0.0, np.log1p(np.where(np.isnan(rm), 0.0, rm)))
        seq[:, :, 2] = np.where(np.isnan(dc), 0.0, dc / 100.0)
        seq[:, :, 3] = (t[:, None] - dd) / 14.0
        gap = np.zeros_like(seq[:, :, 4])
        gap[:, 1:] = step_gap / 14.0
        seq[:, :, 4] = gap
        seq[:, :, 5] = np.log1p(np.where(np.isnan(ld), 0.0, ld)) / 5.0
        seq[:, :, 6] = np.isnan(rm).astype(float)
        seq[:, :, 7] = np.isnan(dc).astype(float)
    seq = np.where(valid[:, :, None], seq, 0.0)
    if not np.isfinite(seq).all():
        raise DLInvalid("chuoi co gia tri khong huu han")
    age = np.where(valid, (t[:, None] - dd).astype(float), 0.0).astype(np.float32)
    null_ctx = np.array([x is None or (isinstance(x, float) and np.isnan(x)) or (not isinstance(x, str)) for x in split]) if len(split) else np.array([], bool)
    touches_null = (null_ctx[idx] & valid).any(axis=1) if len(null_ctx) else np.zeros(len(i), bool)
    seq32 = seq.astype(np.float32)
    audit = {"n_anchors": int(len(i)), "seq_len": int(seq_len), "n_channels": N_CHANNELS, "length_min": int(length.min()), "length_max": int(length.max()), "length_mean": float(length.mean()),
             "n_full_windows": int((length == seq_len).sum()), "n_length_1": int((length == 1).sum()), "n_windows_touching_null_split": int(touches_null.sum()),
             "n_windows_with_calendar_gap": int((((step_gap > 1) & both).any(axis=1)).sum()), "max_age_days": float(age.max()), "seq_sha256": sha256_bytes(seq32.tobytes())}
    return Windows(seq=seq32, mask=valid, lengths=length, age=age, audit=audit)
