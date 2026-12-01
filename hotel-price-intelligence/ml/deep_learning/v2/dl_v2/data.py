"""Chuan bi du lieu MOT horizon theo GIAI DOAN (PLAN-LOCK r1 §1/§6; GPT 50): `prepare_train` (CHI TRAIN) -> TUNE-LOCK -> `extend_validation` -> EVAL-LOCK -> `prepare_test` (sau `test_lock`).

Anchor di qua `SplitAccess` + `DlLazyHorizonData` (allowlist cot theo muc dich); ngu canh di qua `reader.read_context_frame` voi cutoff o predicate Arrow THEO GIAI DOAN:
- TRAIN: cutoff = ngay anchor TRAIN lon nhat (khong doc hang validation/test); validation: cutoff = ngay anchor validation lon nhat (CHI tu `tune_locked`); test: SAU `test_lock`.
- Moi cua so chuoi duoc audit (`build_windows`): ngay <= anchor, cung chuoi, ngay tang ngat. Thong ke scaler/median CHI fit tren anchor fit (xem pipeline).
- `extend_validation` KIEM mang phan TRAIN khong doi byte nao khi mo rong ngu canh sang giai doan validation (digest `train_digest`): ngu canh tuong lai khong duoc doi cua so anchor som.
Anchor la quan the primary: validation/test chi hotel da thay o TRAIN (`LazyHorizonData`); `seen` = True moi hang.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from reg_v4.data import LazyHorizonData
from reg_v4.locks import SplitAccess

from . import reader
from .common import DLInvalid, iso_dates
from .config import static_pin
from .features import BASE_FEATURES, StaticParts, build_static_parts, lineage
from .ids import row_ids
from .sequences import Windows, build_windows

SORT_COLUMNS = ["vn_observation_date", "hotel_id", "checkin_date", "canonical_series_id"]
OUTCOME_PREFIXES = ("y_", "has_label_", "label_source_record_id")


class DlLazyHorizonData(LazyHorizonData):
    """Nguon cua `SplitAccess` cho DL: nhu hoi quy v4 (khong doi); them `samples_path` de doc ngu canh feature-only qua `reader` (khong doc nhan)."""


@dataclass
class HorizonData:
    horizon: int
    samples_id: str                     # dinh danh dataset dung trong row ID (noi dung samples da ghim)
    frame: pd.DataFrame                 # anchor da sap, cot: khoa, split, inference_mode, current_price, y_price, seen + feature
    ids: np.ndarray
    parts: StaticParts
    windows: Windows
    z: np.ndarray
    train_idx: np.ndarray
    val_idx: np.ndarray
    lineage: dict[str, Any]
    audit: dict[str, Any] = field(default_factory=dict)

    @property
    def hotels(self) -> np.ndarray:
        return self.frame["hotel_id"].to_numpy()

    @property
    def current(self) -> np.ndarray:
        return self.frame["current_price"].to_numpy(float)

    @property
    def y(self) -> np.ndarray:
        return self.frame["y_price"].to_numpy(float)

    @property
    def obs_date(self) -> np.ndarray:
        return self.frame["vn_observation_date"].to_numpy()

    @property
    def modes(self) -> np.ndarray:
        return self.frame["inference_mode"].to_numpy()

    @property
    def seen(self) -> np.ndarray:
        return self.frame["seen"].to_numpy(bool)


def _anchors(frame: pd.DataFrame, samples_id: str, h: int, split: str) -> pd.DataFrame:
    """Anchor da chuan hoa: sap tat dinh, y_true -> y_price, seen = True (primary), loai cot nhan nhieu horizon."""
    raw = frame.copy()
    if len(raw) == 0:
        raise DLInvalid(f"khong co anchor {split} dung duoc (h{h})")
    if (raw["split"].astype(str) != split).any():
        raise DLInvalid(f"anchor {split}: lan hang split khac")
    drop = [c for c in raw.columns if c != "y_true" and (str(c).startswith(OUTCOME_PREFIXES) or str(c).startswith("hotel_seen_in_train") or str(c).startswith("label_usable"))]
    raw = raw.drop(columns=drop, errors="ignore").rename(columns={"y_true": "y_price"})
    raw["seen"] = True
    for column in reader.DATE_COLUMNS:                                                  # ngay ISO (chuoi): khop khoa ngu canh
        raw[column] = iso_dates(raw[column].to_numpy())
    return raw.sort_values(SORT_COLUMNS, kind="mergesort").reset_index(drop=True)


def _finite_positive(raw: pd.DataFrame, label: str) -> tuple[np.ndarray, np.ndarray]:
    y = pd.to_numeric(raw["y_price"], errors="coerce").to_numpy(float)
    cur = pd.to_numeric(raw["current_price"], errors="coerce").to_numpy(float)
    if not (np.isfinite(y).all() and (y > 0).all() and np.isfinite(cur).all() and (cur > 0).all()):
        raise DLInvalid(f"{label}: y_price/current_price phai huu han va duong")
    z = np.log(y / cur)
    if not np.isfinite(z).all():
        raise DLInvalid(f"{label}: z khong huu han")
    return y, z


def _digest_train_part(hd_ids: np.ndarray, z: np.ndarray, parts: StaticParts, windows: Windows, n: int) -> str:
    """Digest BYTE THAT cua phan TRAIN (ID, z, ma tran tinh, chuoi/mask/age): mo rong ngu canh sang validation khong duoc doi byte nao cua no."""
    h = hashlib.sha256()
    h.update("|".join(map(str, hd_ids[:n].tolist())).encode("utf-8"))
    for arr in (z[:n], parts.fixed[:n], parts.values[:n], parts.flags[:n], windows.seq[:n], windows.mask[:n], windows.lengths[:n], windows.age[:n]):
        a = np.ascontiguousarray(arr)
        h.update(str(a.dtype).encode() + str(a.shape).encode())
        h.update(a.tobytes())
    return h.hexdigest()


def prepare_train(access: SplitAccess, samples_path: Path | str, cfg: dict[str, Any], h: int, *, samples_id: str, features: list[str]) -> HorizonData:
    """CHI TRAIN: anchor TRAIN (qua `access.get('train')`) + ngu canh <= ngay anchor TRAIN lon nhat. `val_idx` rong."""
    h = int(h)
    pin = static_pin(cfg, h)
    if set(features) != set(BASE_FEATURES):
        raise DLInvalid(f"danh sach feature theo data_dictionary khac BASE_FEATURES: {sorted(set(features) ^ set(BASE_FEATURES))}")
    raw = _anchors(access.get("train"), samples_id, h, "train")
    y, z = _finite_positive(raw, f"h{h} train")
    ids = row_ids(raw, samples_id, h)
    cutoff = str(raw["vn_observation_date"].max())
    cutoff_iso = pd.Timestamp(cutoff).strftime("%Y-%m-%d")
    context = reader.read_context_frame(samples_path, cutoff_iso, kind="train", stage=access.stage)
    windows = build_windows(context, raw[list(reader.KEY_COLUMNS)])
    parts = build_static_parts(raw, ratio_block=bool(pin["ratio_block"]))
    if len(parts.names) != int(pin["expected_static_dim"]):
        raise DLInvalid(f"h{h}: kich thuoc tinh {len(parts.names)} != {pin['expected_static_dim']}")
    n = len(raw)
    audit = {"n_train": n, "context_cutoff": cutoff_iso, "context_rows": int(len(context)), "windows": windows.audit, "static_diagnostics": parts.diagnostics,
             "train_digest": _digest_train_part(ids, z, parts, windows, n), "n_hotels_train": int(raw["hotel_id"].nunique()), "n_anchor_days": int(raw["vn_observation_date"].nunique())}
    return HorizonData(h, samples_id, raw, ids, parts, windows, z, np.arange(n), np.array([], dtype=int), lineage(parts), audit)


def extend_validation(hd: HorizonData, access: SplitAccess, samples_path: Path | str, cfg: dict[str, Any]) -> HorizonData:
    """SAU TUNE-LOCK: them anchor validation (primary) + ngu canh <= ngay anchor validation lon nhat. PHAN TRAIN phai GIONG HET (digest) — khong ngu canh nao tu validation lot vao cua so anchor TRAIN."""
    h = hd.horizon
    if len(hd.val_idx):
        raise DLInvalid("HorizonData da co validation")
    pin = static_pin(cfg, h)
    val = _anchors(access.get("validation"), hd.samples_id, h, "validation")
    _finite_positive(val, f"h{h} validation")
    if set(val.columns) != set(hd.frame.columns):
        raise DLInvalid(f"h{h}: cot anchor validation khac TRAIN: {sorted(set(val.columns) ^ set(hd.frame.columns))}")
    raw = pd.concat([hd.frame, val[hd.frame.columns]], ignore_index=True)
    n_train = len(hd.frame)
    if not raw["vn_observation_date"].iloc[:n_train].max() < val["vn_observation_date"].min():
        raise DLInvalid(f"h{h}: validation khong nam sau TRAIN theo ngay quan sat (split theo thoi gian)")
    y, z = _finite_positive(raw, f"h{h} train+validation")
    ids = row_ids(raw, hd.samples_id, h)
    cutoff_iso = pd.Timestamp(str(val["vn_observation_date"].max())).strftime("%Y-%m-%d")
    context = reader.read_context_frame(samples_path, cutoff_iso, kind="validation", stage=access.stage)
    windows = build_windows(context, raw[list(reader.KEY_COLUMNS)])
    parts = build_static_parts(raw, ratio_block=bool(pin["ratio_block"]))
    digest = _digest_train_part(ids, z, parts, windows, n_train)
    if digest != hd.audit["train_digest"]:
        raise DLInvalid(f"h{h}: phan TRAIN doi byte khi mo rong ngu canh sang validation (digest {digest[:12]} != {hd.audit['train_digest'][:12]}): ro ri ngu canh tuong lai")
    split = raw["split"].to_numpy()
    audit = dict(hd.audit)
    audit.update(n_validation=int(len(val)), validation_context_cutoff=cutoff_iso, validation_context_rows=int(len(context)), validation_windows=windows.audit, train_digest_stable=True)
    return HorizonData(h, hd.samples_id, raw, ids, parts, windows, z, np.flatnonzero(split == "train"), np.flatnonzero(split == "validation"), lineage(parts), audit)


def prepare_test(hd: HorizonData, access: SplitAccess, samples_path: Path | str, cfg: dict[str, Any]) -> HorizonData:
    """SAU `test_lock`: feature test (khong nhan; qua `access.test_features`, dung tap hang khoa) + ngu canh test (feature-only, SAU lock) -> HorizonData chi co anchor test (`val_idx` = tat ca, nhan khong co)."""
    h = hd.horizon
    pin = static_pin(cfg, h)
    feat = access.test_features()
    raw = feat.copy()
    raw["seen"] = True
    raw = raw.drop(columns=[c for c in raw.columns if str(c).startswith(OUTCOME_PREFIXES) or str(c).startswith("hotel_seen_in_train") or str(c).startswith("label_usable")], errors="ignore")
    for column in reader.DATE_COLUMNS:
        raw[column] = iso_dates(raw[column].to_numpy())
    raw = raw.sort_values(SORT_COLUMNS, kind="mergesort").reset_index(drop=True)
    cur = pd.to_numeric(raw["current_price"], errors="coerce").to_numpy(float)
    if not (np.isfinite(cur).all() and (cur > 0).all()):
        raise DLInvalid(f"h{h} test: current_price phai huu han va duong")
    ids = row_ids(raw, hd.samples_id, h)
    cutoff_iso = pd.Timestamp(str(raw["vn_observation_date"].max())).strftime("%Y-%m-%d")
    context = reader.read_context_frame(samples_path, cutoff_iso, kind="test", stage=access.stage)
    windows = build_windows(context, raw[list(reader.KEY_COLUMNS)])
    parts = build_static_parts(raw, ratio_block=bool(pin["ratio_block"]))
    audit = {"n_test": int(len(raw)), "test_context_cutoff": cutoff_iso, "test_context_rows": int(len(context)), "test_windows": windows.audit}
    empty = np.full(len(raw), np.nan)
    out = HorizonData(h, hd.samples_id, raw.assign(y_price=empty), ids, parts, windows, empty, np.array([], dtype=int), np.arange(len(raw)), lineage(parts), audit)
    return out
