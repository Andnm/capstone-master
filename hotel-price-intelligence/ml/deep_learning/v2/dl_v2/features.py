"""Khoi tinh (protocol muc 5, cong thuc T1): danh sach cot/thu tu/cong thuc TUONG MINH; co thieu theo luoc do co dinh; chuan hoa fit-local (ddof=0).

Bo cuc ma tran tinh (code assert): [fixed 41 = cat16 | bool6 | boolnull-values2 | boolnull-flags2 | calendar15] | nonnull3 | nullable18 | flags18 | (h3) ratio6 | ratio-flags6
=> h1 = 80, h3 = 92. Mien: NaN tho chi o cot nullable; +-inf/ngoai mien (am khi doi x>=0...) => DLInvalid (khong clip, khong dat 0).
Khong co `hotel_id`/series/record ID/split/`hotel_seen_*`/`*_match_status`/`label_*` trong ma tran.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from .common import DLInvalid, sha256_json
from dataset_builder.feature_spec import CATEGORY_DOMAINS
from training.v3_contract import RATIO_BLOCK_COLUMNS, RATIO_BLOCK_SHA256, add_ratio_block

BASE_FEATURES = ("inference_mode", "city", "max_occupancy", "room_area_m2", "breakfast_included", "free_cancellation", "current_price", "price_lag_1", "price_lag_3", "price_lag_7",
                 "price_lag_14", "price_rolling_mean_7", "price_rolling_mean_14", "price_rolling_std_7", "price_velocity", "price_min_trailing_14", "price_max_trailing_14",
                 "price_vs_own_mean_30", "days_since_last_price_change", "history_observation_count", "history_span_days", "day_of_week", "is_weekend", "month", "week_of_year",
                 "quarter", "is_public_holiday", "is_holiday_eve", "days_to_nearest_holiday", "is_tet_period", "is_festival_period", "lead_time", "lead_time_bucket", "is_last_minute",
                 "rooms_left", "discount_percent")
CAT_COLUMNS = ("inference_mode", "city", "lead_time_bucket")
BOOL_COLUMNS = ("is_weekend", "is_public_holiday", "is_holiday_eve", "is_tet_period", "is_festival_period", "is_last_minute")
BOOL_NULLABLE = ("breakfast_included", "free_cancellation")
NUM_NONNULL = (("current_price", "ln"), ("history_observation_count", "ln1p"), ("lead_time", "ln1p"))
NUM_NULLABLE = (("max_occupancy", "ln1p"), ("room_area_m2", "ln1p"), ("price_lag_1", "ln_ratio"), ("price_lag_3", "ln_ratio"), ("price_lag_7", "ln_ratio"), ("price_lag_14", "ln_ratio"),
                ("price_rolling_mean_7", "ln_ratio"), ("price_rolling_mean_14", "ln_ratio"), ("price_rolling_std_7", "ratio_cur"), ("price_velocity", "slog1p"),
                ("price_min_trailing_14", "ln_ratio"), ("price_max_trailing_14", "ln_ratio"), ("price_vs_own_mean_30", "ln"), ("days_since_last_price_change", "ln1p"),
                ("history_span_days", "ln1p"), ("days_to_nearest_holiday", "ln1p"), ("rooms_left", "ln1p"), ("discount_percent", "div100"))
RATIO6 = (("r_mean14", "identity"), ("r_max14", "identity"), ("r_min14", "identity"), ("log_current", "identity"), ("cv7", "ln1p"), ("abs_velocity", "ln1p"))
UNKNOWN = "__UNKNOWN__"
EXPECTED_DIM = {False: 80, True: 92}

assert len(BASE_FEATURES) == 36 and len(NUM_NULLABLE) == 18 and len(RATIO6) == 6


def cat_domain(column: str) -> tuple[str, ...]:
    return tuple(CATEGORY_DOMAINS[column])


def _num(frame: pd.DataFrame, column: str) -> np.ndarray:
    series = frame[column]
    try:
        out = series.to_numpy(dtype=float, na_value=np.nan)
    except (TypeError, ValueError):
        out = pd.to_numeric(series, errors="coerce").to_numpy(float)
    return out


def _bool_array(frame: pd.DataFrame, column: str, nullable: bool) -> tuple[np.ndarray, np.ndarray]:
    series = frame[column]
    missing = series.isna().to_numpy()
    if missing.any() and not nullable:
        raise DLInvalid(f"{column}: NaN o cot bool khong-null")
    raw = series.astype("float64").to_numpy() if series.dtype != object else pd.to_numeric(series, errors="coerce").to_numpy(float)
    filled = np.where(missing, 0.0, raw)
    if not np.isin(filled, (0.0, 1.0)).all():
        raise DLInvalid(f"{column}: gia tri khong phai bool/0/1")
    return filled, missing


@dataclass
class StaticParts:
    fixed: np.ndarray                    # (N, 41) float32
    values: np.ndarray                   # (N, 21 [+6]) float64, NaN = thieu
    flags: np.ndarray                    # (N, 18 [+6]) float32
    names: list[str]                     # ten cot cua ma tran lap rap (thu tu cuoi)
    value_names: list[str]
    ratio_block: bool
    diagnostics: dict[str, Any] = field(default_factory=dict)

    @property
    def n_rows(self) -> int:
        return int(self.fixed.shape[0])


def _transform(kind: str, x: np.ndarray, cur: np.ndarray, column: str, nullable: bool, diag: dict[str, int]) -> np.ndarray:
    if np.isinf(x).any():
        raise DLInvalid(f"{column}: gia tri +-inf")
    nan = np.isnan(x)
    if nan.any() and not nullable:
        raise DLInvalid(f"{column}: NaN o cot khong-null")
    out = np.full(x.shape, np.nan)
    ok = ~nan
    if kind == "ln":
        if nullable:
            good = ok & (x > 0)
            diag[column] = int((ok & ~(x > 0)).sum())
        else:
            if (x[ok] <= 0).any():
                raise DLInvalid(f"{column}: gia tri khong duong")
            good = ok
        out[good] = np.log(x[good])
    elif kind == "ln1p":
        if (x[ok] < 0).any():
            raise DLInvalid(f"{column}: gia tri am (mien yeu cau >= 0)")
        out[ok] = np.log1p(x[ok])
    elif kind == "ln_ratio":
        good = ok & (x > 0) & (cur > 0)
        diag[column] = int((ok & ~good).sum())
        out[good] = np.log(x[good] / cur[good])
    elif kind == "ratio_cur":
        if (x[ok] < 0).any():
            raise DLInvalid(f"{column}: gia tri am (mien yeu cau >= 0)")
        out[ok] = x[ok] / cur[ok]
    elif kind == "slog1p":
        out[ok] = np.sign(x[ok]) * np.log1p(np.abs(x[ok]))
    elif kind == "div100":
        if (x[ok] < 0).any():
            raise DLInvalid(f"{column}: gia tri am (mien yeu cau >= 0)")
        out[ok] = x[ok] / 100.0
    elif kind == "identity":
        out[ok] = x[ok]
    else:                                                   # pragma: no cover
        raise DLInvalid(f"kind khong biet {kind}")
    if not np.isfinite(out[ok & ~np.isnan(out)]).all():
        raise DLInvalid(f"{column}: ket qua bien doi khong huu han")
    return out


def _calendar(frame: pd.DataFrame, column: str, lo: int, hi: int) -> np.ndarray:
    x = _num(frame, column)
    if np.isnan(x).any() or np.isinf(x).any() or (x < lo).any() or (x > hi).any() or (x != np.floor(x)).any():
        raise DLInvalid(f"{column}: ngoai mien nguyen [{lo},{hi}] hoac thieu")
    return x.astype(int)


def build_static_parts(frame: pd.DataFrame, *, ratio_block: bool) -> StaticParts:
    """Bien doi T1 cho TOAN BO frame (khong thong ke hoc duoc). Ratio6 (neu co) tinh tren cot THO truoc T1 theo dinh nghia ghim."""
    missing_cols = [c for c in BASE_FEATURES if c not in frame.columns]
    if missing_cols:
        raise DLInvalid(f"thieu cot base: {missing_cols}")
    n = len(frame)
    diag: dict[str, Any] = {"unknown_category": {}, "nonpositive_to_missing": {}}
    fixed_names: list[str] = []
    fixed_blocks: list[np.ndarray] = []
    # --- one-hot danh muc (+ UNKNOWN)
    for column in CAT_COLUMNS:
        domain = cat_domain(column)
        raw = frame[column].astype(object).to_numpy()
        block = np.zeros((n, len(domain) + 1), dtype=np.float32)
        index = {v: i for i, v in enumerate(domain)}
        unknown = 0
        for row, value in enumerate(raw):
            j = index.get(value) if isinstance(value, str) else None
            if j is None:
                block[row, len(domain)] = 1.0
                unknown += 1
            else:
                block[row, j] = 1.0
        diag["unknown_category"][column] = unknown
        fixed_blocks.append(block)
        fixed_names += [f"{column}={v}" for v in domain] + [f"{column}={UNKNOWN}"]
    # --- bool khong-null
    for column in BOOL_COLUMNS:
        value, _ = _bool_array(frame, column, nullable=False)
        fixed_blocks.append(value.reshape(-1, 1).astype(np.float32))
        fixed_names.append(column)
    # --- bool nullable: gia tri roi co
    nv, nf = [], []
    for column in BOOL_NULLABLE:
        value, miss = _bool_array(frame, column, nullable=True)
        nv.append(value.astype(np.float32))
        nf.append(miss.astype(np.float32))
    fixed_blocks.append(np.stack(nv, axis=1))
    fixed_names += [f"{c}" for c in BOOL_NULLABLE]
    fixed_blocks.append(np.stack(nf, axis=1))
    fixed_names += [f"{c}__missing" for c in BOOL_NULLABLE]
    # --- lich
    dow, quarter = _calendar(frame, "day_of_week", 0, 6), _calendar(frame, "quarter", 1, 4)
    month, week = _calendar(frame, "month", 1, 12), _calendar(frame, "week_of_year", 1, 53)
    fixed_blocks.append(np.eye(7, dtype=np.float32)[dow]); fixed_names += [f"day_of_week={i}" for i in range(7)]
    fixed_blocks.append(np.eye(4, dtype=np.float32)[quarter - 1]); fixed_names += [f"quarter={i + 1}" for i in range(4)]
    fixed_blocks.append(np.stack([np.sin(2 * np.pi * (month - 1) / 12), np.cos(2 * np.pi * (month - 1) / 12)], axis=1).astype(np.float32)); fixed_names += ["month_sin", "month_cos"]
    fixed_blocks.append(np.stack([np.sin(2 * np.pi * (week - 1) / 53), np.cos(2 * np.pi * (week - 1) / 53)], axis=1).astype(np.float32)); fixed_names += ["week_sin", "week_cos"]
    fixed = np.concatenate(fixed_blocks, axis=1)
    if fixed.shape[1] != 41:
        raise DLInvalid(f"khoi co dinh {fixed.shape[1]} != 41")
    # --- so
    cur = _num(frame, "current_price")
    if np.isnan(cur).any() or np.isinf(cur).any() or (cur <= 0).any():
        raise DLInvalid("current_price phai huu han va duong")
    value_cols, value_names, flag_cols, flag_names = [], [], [], []
    for column, kind in NUM_NONNULL:
        value_cols.append(_transform(kind, _num(frame, column), cur, column, False, diag["nonpositive_to_missing"]))
        value_names.append(column)
    for column, kind in NUM_NULLABLE:
        out = _transform(kind, _num(frame, column), cur, column, True, diag["nonpositive_to_missing"])
        value_cols.append(out); value_names.append(column)
        flag_cols.append(np.isnan(out).astype(np.float32)); flag_names.append(f"{column}__missing")
    if ratio_block:
        rb = add_ratio_block(frame[list(BASE_FEATURES)])
        diag["ratio_block_invalid"] = dict(rb.attrs.get("ratio_block_invalid", {}))
        diag["ratio_block_sha256"] = RATIO_BLOCK_SHA256
        for column, kind in RATIO6:
            out = _transform(kind, rb[column].to_numpy(float), cur, column, True, diag["nonpositive_to_missing"])
            value_cols.append(out); value_names.append(column)
            flag_cols.append(np.isnan(out).astype(np.float32)); flag_names.append(f"{column}__missing")
    values = np.stack(value_cols, axis=1)
    flags = np.stack(flag_cols, axis=1)
    k_nonnull, k_nullable = len(NUM_NONNULL), len(NUM_NULLABLE)
    names = list(fixed_names) + value_names[:k_nonnull + k_nullable] + flag_names[:k_nullable]
    if ratio_block:
        names += value_names[k_nonnull + k_nullable:] + flag_names[k_nullable:]
    if len(names) != EXPECTED_DIM[ratio_block]:
        raise DLInvalid(f"kich thuoc ma tran tinh {len(names)} != {EXPECTED_DIM[ratio_block]}")
    return StaticParts(fixed=fixed, values=values, flags=flags, names=names, value_names=value_names, ratio_block=ratio_block, diagnostics=diag)


@dataclass
class StaticScaler:
    value_names: list[str]
    mean: np.ndarray
    std: np.ndarray
    n_fit: np.ndarray
    all_nan: list[str]

    def to_json(self) -> dict[str, Any]:
        return {"value_names": self.value_names, "mean": [float(v) for v in self.mean], "std": [float(v) for v in self.std], "n_fit": [int(v) for v in self.n_fit],
                "all_nan_in_fit": self.all_nan, "std_ddof": 0}

    @staticmethod
    def from_json(obj: dict[str, Any]) -> "StaticScaler":
        return StaticScaler(list(obj["value_names"]), np.array(obj["mean"], float), np.array(obj["std"], float), np.array(obj["n_fit"], int), list(obj.get("all_nan_in_fit", [])))


def fit_scaler(parts: StaticParts, fit_idx: np.ndarray) -> StaticScaler:
    """mean/std (ddof=0) CHI tren hang fit, gia tri khong thieu; cot toan-NaN => tam 0/thang 1; std<1e-8 => 1."""
    v = parts.values[np.asarray(fit_idx)]
    mean = np.zeros(v.shape[1]); std = np.ones(v.shape[1]); n_fit = np.zeros(v.shape[1], dtype=int); all_nan: list[str] = []
    for j in range(v.shape[1]):
        col = v[:, j]
        col = col[~np.isnan(col)]
        n_fit[j] = len(col)
        if len(col) == 0:
            all_nan.append(parts.value_names[j])
            continue
        mean[j] = float(col.mean())
        s = float(col.std(ddof=0))
        std[j] = s if s >= 1e-8 else 1.0
    return StaticScaler(list(parts.value_names), mean, std, n_fit, all_nan)


def assemble_static(parts: StaticParts, scaler: StaticScaler, idx: np.ndarray | None = None) -> np.ndarray:
    """Ma tran tinh float32 cho cac hang `idx` (None = tat ca): fixed | chuan hoa(nonnull+nullable) | co thieu | (h3) ratio chuan hoa | co ratio. Thieu -> 0 sau chuan hoa."""
    if scaler.value_names != parts.value_names:
        raise DLInvalid("scaler khong khop danh sach cot gia tri")
    rows = np.arange(parts.n_rows) if idx is None else np.asarray(idx)
    z = (parts.values[rows] - scaler.mean) / scaler.std
    z = np.where(np.isnan(z), 0.0, z).astype(np.float32)
    k = len(NUM_NONNULL) + len(NUM_NULLABLE)
    cols = [parts.fixed[rows], z[:, :k], parts.flags[rows, :len(NUM_NULLABLE)]]
    if parts.ratio_block:
        cols += [z[:, k:], parts.flags[rows, len(NUM_NULLABLE):]]
    out = np.concatenate(cols, axis=1)
    if not np.isfinite(out).all():
        raise DLInvalid("ma tran tinh co gia tri khong huu han")
    return out


def lineage(parts: StaticParts) -> dict[str, Any]:
    """feature_lineage: thu tu tung chieu + cong thuc; bam de ghim."""
    kinds = {c: k for c, k in NUM_NONNULL + NUM_NULLABLE + RATIO6}
    entries = []
    for name in parts.names:
        base = name.replace("__missing", "")
        entries.append({"name": name, "kind": "flag" if name.endswith("__missing") else kinds.get(name, "fixed"), "source": base})
    body = {"base_features": list(BASE_FEATURES), "ratio_block": parts.ratio_block, "ratio_block_sha256": RATIO_BLOCK_SHA256 if parts.ratio_block else None,
            "dim": len(parts.names), "columns": entries, "transforms": {c: k for c, k in NUM_NONNULL + NUM_NULLABLE + (RATIO6 if parts.ratio_block else ())},
            "category_domains": {c: list(cat_domain(c)) for c in CAT_COLUMNS}}
    body["sha256"] = sha256_json({k: v for k, v in body.items()})
    return body


def vocab(ratio_block: bool) -> dict[str, Any]:
    """vocab.json: mien danh muc co dinh (+ UNKNOWN), mien lich, danh sach cot goc va cot ma tran theo thu tu; bam de ghim."""
    body = {"category_domains": {c: list(cat_domain(c)) + [UNKNOWN] for c in CAT_COLUMNS}, "calendar_domains": {"day_of_week": [0, 6], "quarter": [1, 4], "month": [1, 12], "week_of_year": [1, 53]},
            "base_features": list(BASE_FEATURES), "num_nonnull": [c for c, _ in NUM_NONNULL], "num_nullable": [c for c, _ in NUM_NULLABLE], "ratio6": [c for c, _ in RATIO6] if ratio_block else [],
            "bool_columns": list(BOOL_COLUMNS), "bool_nullable": list(BOOL_NULLABLE), "unknown_token": UNKNOWN, "expected_dim": EXPECTED_DIM[ratio_block]}
    body["sha256"] = sha256_json(dict(body))
    return body
