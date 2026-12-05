"""Du lieu tong hop (Parquet 36 feature cua hop dong) + luot upstream that dung `run_horizon_v4` tren du lieu do, de thu Phase D end-to-end."""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from dataset_builder.feature_spec import CATEGORY_DOMAINS
from training.config import _with_hash
from training.v3_contract import feature_list_sha256
from v4_fixtures import small_cfg_v4

from diag_d1 import pins
from reg_v4.data import LazyHorizonData
from reg_v4.locks import SplitAccess
from reg_v4.runner import run_horizon_v4

BASE = dt.date(2026, 8, 21)
FEATURES = ["inference_mode", "city", "max_occupancy", "room_area_m2", "breakfast_included", "free_cancellation", "current_price", "price_lag_1", "price_lag_3",
            "price_lag_7", "price_lag_14", "price_rolling_mean_7", "price_rolling_mean_14", "price_rolling_std_7", "price_velocity", "price_min_trailing_14",
            "price_max_trailing_14", "price_vs_own_mean_30", "days_since_last_price_change", "history_observation_count", "history_span_days", "day_of_week",
            "is_weekend", "month", "week_of_year", "quarter", "is_public_holiday", "is_holiday_eve", "days_to_nearest_holiday", "is_tet_period",
            "is_festival_period", "lead_time", "lead_time_bucket", "is_last_minute", "rooms_left", "discount_percent"]


def _bucket(lead: int) -> str:
    domain = CATEGORY_DOMAINS["lead_time_bucket"]
    edges = (3, 7, 14, 30, 60)
    return domain[sum(lead > e for e in edges)]


def synthetic_samples(n_hotels: int = 36, train_days: int = 34, val_days: int = 8, test_days: int = 5, seed: int = 5) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rng7 = np.random.default_rng(seed + 7)                       # nhan h7 dung bo sinh rieng: du lieu h1/h3 khong doi
    cities = list(CATEGORY_DOMAINS["city"])[:3]
    spans = {"train": range(0, train_days), "validation": range(train_days + 3, train_days + 3 + val_days),
             "test": range(train_days + val_days + 6, train_days + val_days + 6 + test_days)}
    base = np.exp(rng.normal(14.0, 0.4, size=n_hotels))
    checkins = [BASE + dt.timedelta(days=75 + k) for k in range(3)]
    rows, record = [], 0
    for split, days in spans.items():
        for t in days:
            observed = BASE + dt.timedelta(days=t)
            for h in range(n_hotels):
                for c, checkin in enumerate(checkins):
                    record += 1
                    mean14 = base[h] * float(np.exp(rng.normal(0, 0.01)))
                    spike = rng.random() < 0.18
                    dev = float(rng.choice([-1, 1]) * rng.uniform(0.2, 0.5)) if spike else float(rng.normal(0, 0.02))
                    cur = mean14 * float(np.exp(dev))
                    z1 = -0.7 * dev if abs(dev) > 0.15 else (float(rng.normal(0, 0.05)) if rng.random() < 0.1 else 0.0)
                    z3 = -0.6 * dev if abs(dev) > 0.15 else (float(rng.normal(0, 0.07)) if rng.random() < 0.15 else 0.0)
                    lead = (checkin - observed).days
                    row = {name: float(rng.normal()) for name in FEATURES}
                    row.update({"inference_mode": "cold_start" if t < 3 else "history_enriched", "city": cities[h % 3], "current_price": cur,
                                "price_rolling_mean_14": mean14, "price_max_trailing_14": mean14 * 1.15, "price_min_trailing_14": mean14 * 0.85,
                                "price_vs_own_mean_30": cur / mean14, "lead_time": lead, "lead_time_bucket": _bucket(lead), "is_last_minute": bool(lead <= 3),
                                "day_of_week": checkin.weekday(), "is_weekend": checkin.weekday() >= 4, "breakfast_included": bool(h % 2),
                                "free_cancellation": None if rng.random() < 0.05 else bool(c % 2), "rooms_left": np.nan if rng.random() < 0.6 else float(rng.integers(1, 5))})
                    usable = rng.random() > 0.03
                    row.update({"hotel_id": f"hotel-{h:03d}", "checkin_date": checkin, "canonical_series_id": f"series-{h}-{c}", "vn_observation_date": observed,
                                "warehouse_record_id": record, "split": split, "dataset_version": "ds_synth",
                                "y_price_h1": cur * float(np.exp(z1)) if usable else np.nan, "label_usable_h1": usable,
                                "y_price_h3": cur * float(np.exp(z3)) if usable else np.nan, "label_usable_h3": usable})
                    z7 = -0.5 * dev if abs(dev) > 0.15 else (float(rng7.normal(0, 0.09)) if rng7.random() < 0.2 else 0.0)
                    usable7 = rng7.random() > 0.03
                    row.update({"y_price_h7": cur * float(np.exp(z7)) if usable7 else np.nan, "label_usable_h7": usable7})
                    rows.append(row)
    return pd.DataFrame(rows)


def small_cfg() -> dict:
    cfg = copy.deepcopy(small_cfg_v4(families=("hgb_l1", "xgb_abs"), n_iter=3, grid_axes=("max_depth", "learning_rate")))
    hgb = cfg["tuning"]["families"]["hgb_l1"]["space"]
    hgb["learning_rate"], hgb["max_iter"] = [0.0005, 0.001], [1, 2]
    xgb = cfg["tuning"]["families"]["xgb_abs"]["space"]
    xgb["learning_rate"], xgb["n_estimators"], xgb["max_depth"] = [0.2, 0.3], [40, 60], [2, 3]
    cfg["controls"]["hgb_l2"]["params"].update(max_iter=1, learning_rate=0.001)               # control yeu: champion tong hop phai la mot finalist XGBoost
    cfg["controls"]["xgb_l2"]["params"].update(n_estimators=1, learning_rate=0.001)
    rf = cfg["controls"]["rf_l2"]["tuning"]["space"]
    rf["n_estimators"], rf["max_depth"] = [1, 2], [1]
    cfg["controls"]["ridge"]["tuning"]["alpha_grid"] = [1.0e12, 2.0e12]
    cfg["ablation"]["enabled"] = False
    cfg["bootstrap"] = {"n": 50, "seed": 20261008}
    return _with_hash(cfg)


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_manifest(run: Path, cfg: dict, mode: str = "official") -> dict:
    manifest = {"state": "pass", "mode": mode, "config_sha256": cfg["config_sha256"], "lineage": {"delivery_id": "test_delivery", "aggregate_sha256": "a" * 64},
                "dataset": {"samples_file_sha256": "unused"},
                "outputs": {p.relative_to(run).as_posix(): sha(p) for p in sorted(run.rglob("*")) if p.is_file() and p.name != "run_manifest.json"}}
    (run / "run_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return {"delivery_id": "test_delivery", "lineage_aggregate_sha256": "a" * 64, "run_manifest_sha256": sha(run / "run_manifest.json")}


def build_upstream(root: Path) -> dict:
    """Tra {samples, upstream_dir, cfg, expected, research_dir, research_expected}. Upstream = dau ra that cua `run_horizon_v4` (h1, h3; h7 mode research_h7)."""
    samples = root / "samples.parquet"
    synthetic_samples().to_parquet(samples, index=False)
    cfg = small_cfg()
    run = root / "run_1"
    run.mkdir()
    for h in (1, 3):
        report = run_horizon_v4(SplitAccess(LazyHorizonData(samples, h, cfg)), list(FEATURES), h, cfg, mode="official", out_dir=run, device_request="cpu")
        assert report["status"] == "ok", report.get("reason")
        report_path = run / f"h{h}_report.json"
        assert report_path.is_file()
    expected = write_manifest(run, cfg)
    research = root / "run_1_h7"
    research.mkdir()
    report = run_horizon_v4(SplitAccess(LazyHorizonData(samples, 7, cfg)), list(FEATURES), 7, cfg, mode="research_h7", out_dir=research, device_request="cpu")
    assert report["status"] == "ok", report.get("reason")
    research_expected = write_manifest(research, cfg, mode="research_h7")
    assert feature_list_sha256(FEATURES) == json.loads((run / "h1_report.json").read_text(encoding="utf-8"))["features"]["sha256"]
    assert set(FEATURES) == set(sum((list(v) for v in pins.ABLATION_GROUPS.values()), [])) | set(pins.NEVER_ABLATED)
    return {"samples": samples, "upstream_dir": run, "cfg": cfg, "expected": expected, "research_dir": research, "research_expected": research_expected}
