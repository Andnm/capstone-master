"""Nap + chuan bi du lieu cho MOT horizon (anchor train+validation, ngu canh, cua so, ma tran tinh, ID). Moi doc qua `reader` (whitelist, audit); khong doc test.

`prepare_horizon` xac minh pin (bam samples/contract/dictionary), so khop so hang ky vong, nhan co dinh `z = ln(y/current)`. Ket qua `HorizonData` la tap anchor da sap tat dinh.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from . import reader
from .common import DLInvalid, sha256_file
from .config import horizon_pin
from .features import BASE_FEATURES, StaticParts, build_static_parts, lineage
from .ids import row_ids
from .sequences import Windows, build_windows
from .upstream.schema import read_dictionary, select_features

SORT_COLUMNS = ["vn_observation_date", "hotel_id", "checkin_date", "canonical_series_id"]


@dataclass
class HorizonData:
    horizon: int
    samples_sha256: str
    frame: pd.DataFrame                 # anchor da sap, cot: khoa, split, inference_mode, current_price, y_price, seen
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

    def take(self, idx: np.ndarray) -> "HorizonData":
        """Tap con (giu thu tu `idx`); train_idx/val_idx tinh lai theo split."""
        idx = np.asarray(idx)
        frame = self.frame.iloc[idx].reset_index(drop=True)
        parts = StaticParts(self.parts.fixed[idx], self.parts.values[idx], self.parts.flags[idx], list(self.parts.names), list(self.parts.value_names), self.parts.ratio_block,
                            dict(self.parts.diagnostics))
        split = frame["split"].to_numpy()
        return HorizonData(self.horizon, self.samples_sha256, frame, self.ids[idx], parts, self.windows.take(idx), self.z[idx], np.flatnonzero(split == "train"),
                           np.flatnonzero(split == "validation"), self.lineage, dict(self.audit))


def verify_pins(dataset_dir: Path, pin: dict[str, Any]) -> dict[str, str]:
    got = {"samples_sha256": sha256_file(dataset_dir / "samples.parquet"), "contract_sha256": sha256_file(dataset_dir / "dataset_contract.json"),
           "dictionary_sha256": sha256_file(dataset_dir / "data_dictionary.csv")}
    for key, value in got.items():
        if value != pin[key]:
            raise DLInvalid(f"pin {key} khong khop: {value} != {pin[key]} ({dataset_dir})")
    return got


def prepare_horizon(cfg: dict[str, Any], horizon: int, datasets_root: Path | str, *, check_counts: bool = True) -> HorizonData:
    pin = horizon_pin(cfg, horizon)
    dataset_dir = Path(datasets_root) / pin["dataset_version"]
    hashes = verify_pins(dataset_dir, pin)
    features = select_features(read_dictionary(dataset_dir))
    if set(features) != set(BASE_FEATURES):
        raise DLInvalid(f"danh sach feature theo data_dictionary khac BASE_FEATURES: {sorted(set(features) ^ set(BASE_FEATURES))}")
    path = dataset_dir / "samples.parquet"
    raw = reader.read_anchor_frame(path, horizon, BASE_FEATURES)
    h = int(horizon)
    usable = raw[f"label_usable_h{h}"].to_numpy(bool)
    raw = raw.loc[usable].copy()
    raw = raw.rename(columns={f"y_price_h{h}": "y_price", f"hotel_seen_in_train_h{h}": "seen"}).drop(columns=[f"label_usable_h{h}"])
    raw = raw.sort_values(SORT_COLUMNS, kind="mergesort").reset_index(drop=True)
    exp = pin["expected_rows"]
    n_train, n_val = int((raw["split"] == "train").sum()), int((raw["split"] == "validation").sum())
    val_primary = int(((raw["split"] == "validation") & raw["seen"].astype(bool)).sum())
    if check_counts and (n_train != exp["train_usable"] or n_val != exp["validation_usable"] or val_primary != exp["validation_primary"]):
        raise DLInvalid(f"so hang anchor khong khop pin: train {n_train}/{exp['train_usable']}, val {n_val}/{exp['validation_usable']}, val_primary {val_primary}/{exp['validation_primary']}")
    raw["seen"] = np.where(raw["split"] == "train", True, raw["seen"].astype(bool))
    y = pd.to_numeric(raw["y_price"], errors="coerce").to_numpy(float)
    cur = pd.to_numeric(raw["current_price"], errors="coerce").to_numpy(float)
    if not (np.isfinite(y).all() and (y > 0).all() and np.isfinite(cur).all() and (cur > 0).all()):
        raise DLInvalid("y_price/current_price phai huu han va duong")
    z = np.log(y / cur)
    if not np.isfinite(z).all():
        raise DLInvalid("z khong huu han")
    ids = row_ids(raw, hashes["samples_sha256"], h)
    cutoff = raw.loc[raw["split"] == "validation", "vn_observation_date"].max()
    context = reader.read_context_frame(path, cutoff)
    windows = build_windows(context, raw[list(reader.KEY_COLUMNS)])
    parts = build_static_parts(raw, ratio_block=bool(pin["ratio_block"]))
    if len(parts.names) != int(pin["expected_static_dim"]):
        raise DLInvalid(f"kich thuoc tinh {len(parts.names)} != {pin['expected_static_dim']}")
    split = raw["split"].to_numpy()
    audit = {"n_train": n_train, "n_validation": n_val, "n_validation_primary": val_primary, "context_cutoff": cutoff, "context_rows": int(len(context)), "windows": windows.audit,
             "pins": hashes, "static_diagnostics": parts.diagnostics}
    return HorizonData(h, hashes["samples_sha256"], raw, ids, parts, windows, z, np.flatnonzero(split == "train"), np.flatnonzero(split == "validation"), lineage(parts), audit)


def subsample_trial(hd: HorizonData, *, max_train: int, max_val: int, cold_quota: float) -> HorizonData:
    """Tap con tat dinh cho thu nghiem cuc bo: sap theo ID (SHA-256 hex => xao tron tat dinh), han ngach cold_start `cold_quota`; train + validation (primary)."""
    modes = hd.modes
    chosen: list[np.ndarray] = []
    for split_name, limit, pool in (("train", max_train, hd.train_idx), ("validation", max_val, hd.val_idx)):
        pool = pool[hd.seen[pool]] if split_name == "validation" else pool
        cold = pool[modes[pool] == "cold_start"]
        warm = pool[modes[pool] != "cold_start"]
        n_cold = min(len(cold), int(round(limit * cold_quota)))
        n_warm = min(len(warm), limit - n_cold)
        cold_sel = cold[np.argsort(hd.ids[cold], kind="mergesort")][:n_cold]
        warm_sel = warm[np.argsort(hd.ids[warm], kind="mergesort")][:n_warm]
        chosen.append(np.concatenate([cold_sel, warm_sel]))
    idx = np.sort(np.concatenate(chosen))
    sub = hd.take(idx)
    sub.audit = dict(hd.audit)
    sub.audit["trial_subsample"] = {"max_train": max_train, "max_val": max_val, "cold_quota": cold_quota, "n_train": int(len(sub.train_idx)), "n_validation": int(len(sub.val_idx)),
                                    "note": "phan bo cold_start 25% KHONG cung primary that: khong so metric voi headline HGB day du"}
    return sub
