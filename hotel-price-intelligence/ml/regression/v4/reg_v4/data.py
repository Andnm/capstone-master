# Purpose-limited lazy Parquet reader that logs columns and filters per read
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from training.provenance import DatasetVerificationError
from training.runner import SPLITS

from .locks import KEY_COLUMNS, AccessViolation, aligned_to, is_outcome_column


class ReaderViolation(RuntimeError):
    pass


def verify_samples_header(path: Path, meta: Mapping[str, Any]) -> dict[str, Any]:
    pf = pq.ParquetFile(path)
    declared = int(meta["declared_rows"])
    problems: list[str] = []
    if int(pf.metadata.num_rows) != declared:
        problems.append(f"so dong {pf.metadata.num_rows} != khai bao {declared}")
    versions = set(pd.read_parquet(path, columns=["dataset_version"])["dataset_version"].dropna().astype(str))
    if versions != {meta["dataset_name"]}:
        problems.append(f"dataset_version trong du lieu {sorted(versions)} khac ten thu muc {meta['dataset_name']!r}")
    if problems:
        raise DatasetVerificationError("dataset KHONG qua xac minh: " + "; ".join(problems))
    return {"num_rows": int(pf.metadata.num_rows), "columns": list(pf.schema_arrow.names)}


class LazyHorizonData:

    def __init__(self, samples_path: Path | str, horizon: int, cfg: Mapping[str, Any]):
        self.path = Path(samples_path)
        self.h = int(horizon)
        self.cfg = cfg
        self.reads: list[dict[str, Any]] = []
        self._names = list(pq.ParquetFile(self.path).schema_arrow.names)
        h = self.h
        self._own = [c for c in (f"y_price_h{h}", f"label_usable_h{h}") if c in self._names]
        self._flag_seen = f"hotel_seen_in_train_h{h}" if f"hotel_seen_in_train_h{h}" in self._names else None
        self._non_outcome = [c for c in self._names if not is_outcome_column(c)]
        self._train: pd.DataFrame | None = None
        self._train_hotels: set[str] | None = None
        self.stats: dict[str, Any] = {"excluded_invalid_target": {}}

    def _read(self, purpose: str, split: str, columns: list[str]) -> pd.DataFrame:
        if split not in SPLITS:
            raise ValueError(f"split khong biet: {split!r}")
        y_allowed = {f"y_price_h{self.h}"} if purpose in ("train", "validation", "test_outcomes") else set()
        for c in columns:
            if c.startswith("y_") and c not in y_allowed:
                raise ReaderViolation(f"muc dich {purpose!r} khong duoc doc cot nhan {c!r} (horizon {self.h})")
            if c.startswith(("label_source_record_id", "has_label")) or (c.startswith("label_") and c not in (f"label_usable_h{self.h}",)):
                raise ReaderViolation(f"muc dich {purpose!r} khong duoc doc cot {c!r}")
        filters = [("split", "==", split)]
        self.reads.append({"purpose": purpose, "split": split, "columns": tuple(columns), "filters": tuple(filters)})
        frame = pd.read_parquet(self.path, columns=columns, filters=filters)
        if "split" in frame.columns and not (frame["split"] == split).all():
            raise ReaderViolation(f"filter split={split!r} khong ap dung dung (muc dich {purpose!r})")
        return frame

    def _usable_labelled(self, frame: pd.DataFrame, split: str) -> pd.DataFrame:
        h = self.h
        keep = frame[f"label_usable_h{h}"].fillna(False).astype(bool) & frame[f"y_price_h{h}"].notna() & (frame["current_price"] > 0) & (frame[f"y_price_h{h}"] > 0)
        self.stats["excluded_invalid_target"][split] = int((frame[f"label_usable_h{h}"].fillna(False).astype(bool) & ~keep).sum())
        out = frame[keep].copy()
        out["y_true"] = out[f"y_price_h{h}"].astype(float)
        return out

    def _ensure_train(self) -> pd.DataFrame:
        if self._train is None:
            cols = list(dict.fromkeys(self._non_outcome + self._own))
            self._train = self._usable_labelled(self._read("train", "train", cols), "train")
            self._train_hotels = set(self._train["hotel_id"])
        return self._train

    def _check_seen_flag(self, frame: pd.DataFrame, split: str) -> None:
        if self._flag_seen is not None and self._flag_seen in frame.columns:
            if not (frame[self._flag_seen].astype(bool) == frame["hotel_id"].isin(self._train_hotels)).all():
                raise DatasetVerificationError(f"{self._flag_seen} trong Parquet khong khop dinh nghia 'hotel co mau train label_usable_h{self.h}' (split {split}).")

    def _primary(self) -> bool:
        return bool(self.cfg.get("primary_requires_seen_hotel", True))

    def train(self) -> pd.DataFrame:
        return self._ensure_train().copy()

    def validation(self) -> pd.DataFrame:
        self._ensure_train()
        cols = list(dict.fromkeys(self._non_outcome + self._own))
        frame = self._usable_labelled(self._read("validation", "validation", cols), "validation")
        self._check_seen_flag(frame, "validation")
        return (frame[frame["hotel_id"].isin(self._train_hotels)].copy() if self._primary() else frame)

    def _test_population_columns(self) -> list[str]:
        return list(dict.fromkeys(KEY_COLUMNS + ["split", "hotel_id", "current_price", f"label_usable_h{self.h}"] + ([self._flag_seen] if self._flag_seen else [])))

    def _test_population(self, frame: pd.DataFrame) -> pd.DataFrame:
        keep = frame[f"label_usable_h{self.h}"].fillna(False).astype(bool) & (frame["current_price"] > 0)
        out = frame[keep]
        self._check_seen_flag(out, "test")
        return out[out["hotel_id"].isin(self._train_hotels)] if self._primary() else out

    def test_keys(self) -> pd.DataFrame:
        self._ensure_train()
        frame = self._read("test_keys", "test", self._test_population_columns())
        return self._test_population(frame)[KEY_COLUMNS].copy().reset_index(drop=True)

    def test_features(self, keys: pd.DataFrame) -> pd.DataFrame:
        self._ensure_train()
        frame = self._read("test_features", "test", list(self._non_outcome))
        out = _restrict_to_keys(frame, keys)
        if len(out) != len(keys):
            raise AccessViolation(f"feature TEST thieu hang so voi khoa: {len(out)}/{len(keys)}")
        return out

    def test_outcomes(self, keys: pd.DataFrame) -> pd.DataFrame:
        self._ensure_train()
        cols = list(dict.fromkeys(self._non_outcome + self._own))
        frame = self._read("test_outcomes", "test", cols)
        frame = self._test_population(frame).copy()
        y = frame[f"y_price_h{self.h}"].to_numpy(float)
        if not (np.isfinite(y).all() and (y > 0).all()):
            raise AccessViolation(f"gia dich TEST khong huu han/khong duong tren quan the da khoa: {int((~(np.isfinite(y) & (y > 0))).sum())}/{len(y)} hang (khong cat hang sau khi thay gia)")
        frame["y_true"] = y
        return frame


def _restrict_to_keys(frame: pd.DataFrame, keys: pd.DataFrame) -> pd.DataFrame:
    cols = [c for c in KEY_COLUMNS if c in keys.columns]
    k = keys[cols].astype(str)
    f = frame.copy()
    for c in cols:
        f[c] = f[c].astype(str)
    return k.merge(f, on=cols, how="inner", validate="one_to_one").reset_index(drop=True)


def primary_selection_info(samples_path: Path | str, horizon: int, cfg: Mapping[str, Any]) -> dict[str, Any]:
    h = int(horizon)
    names = set(pq.ParquetFile(samples_path).schema_arrow.names)
    cols = [c for c in ("split", "hotel_id", "current_price", f"label_usable_h{h}", "prediction_match_status", f"label_match_status_h{h}") if c in names]
    frame = pd.read_parquet(samples_path, columns=cols)
    usable = frame[frame[f"label_usable_h{h}"].fillna(False).astype(bool) & (frame["current_price"] > 0)]
    all_frames = {s: usable[usable["split"] == s] for s in SPLITS}
    train_hotels = set(all_frames["train"]["hotel_id"])
    primary_only = bool(cfg.get("primary_requires_seen_hotel", True))
    frames = dict(all_frames)
    if primary_only:
        for s in ("validation", "test"):
            frames[s] = all_frames[s][all_frames[s]["hotel_id"].isin(train_hotels)]
    strata_all = None
    if "prediction_match_status" in names and f"label_match_status_h{h}" in names:
        strata_all = {s: {"n_all_hotels": int(len(all_frames[s])), "n_exact_only": int(((all_frames[s]["prediction_match_status"] == "exact") & (all_frames[s][f"label_match_status_h{h}"] == "exact")).sum()),
                          "n_any_alias": int(((all_frames[s]["prediction_match_status"] == "alias") | (all_frames[s][f"label_match_status_h{h}"] == "alias")).sum())} for s in SPLITS}
    return {"strata_all_hotels": strata_all, "primary_requires_seen_hotel": primary_only, "train_hotels": len(train_hotels),
            "rows_all_hotels": {s: int(len(all_frames[s])) for s in SPLITS}, "rows_primary": {s: int(len(frames[s])) for s in SPLITS},
            "excluded_unseen_hotel_rows": {s: int(len(all_frames[s]) - len(frames[s])) for s in ("validation", "test")},
            "excluded_unseen_hotels": {s: int(all_frames[s]["hotel_id"].nunique() - frames[s]["hotel_id"].nunique()) for s in ("validation", "test")},
            "rule": "validation/test chi giu mau cua hotel co >= 1 mau train label_usable cung horizon; quan the dem bang co cau truc (usable flag, current_price > 0), khong doc y_*",
            "source": "structural projection (no y_*)"}
