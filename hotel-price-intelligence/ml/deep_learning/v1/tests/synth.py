"""Dataset TONG HOP nho cho test (cung schema/kieu cot voi samples.parquet that, chi cac cot ma pipeline doc) + frozen predictions + cau hinh test_mode.

`make_synthetic(root, horizon=1)` -> dict(datasets_root, dataset_version, samples_path, frozen_path, snapshot_dir, cfg, frame). Khong dung du lieu that; khong can mang/GPU.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

V1_DIR = Path(__file__).resolve().parents[1]
if str(V1_DIR) not in sys.path:
    sys.path.insert(0, str(V1_DIR))

from dl_training import baseline as bl  # noqa: E402
from dl_training.common import sha256_file  # noqa: E402
from dl_training.config import load_config  # noqa: E402
from dl_training.features import BASE_FEATURES  # noqa: E402
from dl_training.upstream.feature_spec import CITIES, LEAD_TIME_BUCKETS  # noqa: E402

START = dt.date(2026, 8, 1)


def _bucket(lead: int) -> str:
    for lo, hi, label in LEAD_TIME_BUCKETS:
        if lo <= lead <= hi:
            return label
    return "gt60"


def _gen_frame(horizon: int, n_hotels: int, n_days: int, seed: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rows = []
    for h in range(n_hotels):
        hotel = f"hotel-{h:02d}"
        city = CITIES[h % len(CITIES)]
        base = float(rng.integers(500, 3000) * 1000)
        late = h == n_hotels - 1                       # khach san CHI xuat hien sau train => khong "seen"
        max_occ = None if rng.random() < 0.1 else int(rng.integers(1, 7))
        area = None if rng.random() < 0.05 else float(rng.integers(15, 80))
        bf = bool(rng.random() < 0.5)
        fc = None if rng.random() < 0.03 else bool(rng.random() < 0.5)
        for c_off in (12, 26, 38):
            checkin = START + dt.timedelta(days=c_off)
            price = base * (1 + 0.1 * rng.normal())
            hist: list[tuple[int, float]] = []
            first_day = 24 if late else 0
            for day in range(first_day, min(c_off, n_days - 1) + 1):
                if rng.random() < 0.08 and day not in (first_day,):
                    continue                              # lo ngay
                step = 0.0 if rng.random() > 0.25 else float(rng.choice([-0.1, -0.05, 0.05, 0.08]))
                price = float(round(price * (1 + step + 0.002 * rng.normal()) / 1000) * 1000)
                prior = [(d, p) for d, p in hist if d < day]
                p_by_day = {d: p for d, p in prior}

                def lag(k: int):
                    return p_by_day.get(day - k, np.nan)
                last7 = [p for d, p in prior if day - 7 <= d <= day - 1]
                last14 = [p for d, p in prior if day - 14 <= d <= day - 1]
                last30 = [p for d, p in prior if day - 30 <= d <= day - 1]
                prev = prior[-1][1] if prior else np.nan
                since = np.nan
                if prior:
                    since = 0
                    for d, p in reversed(prior):
                        if p != price:
                            since = day - d
                            break
                    else:
                        since = day - prior[0][0]
                lead = c_off - day
                rows.append({
                    "hotel_id": hotel, "checkin_date": checkin, "canonical_series_id": f"{hotel}|{checkin.isoformat()}|room", "vn_observation_date": START + dt.timedelta(days=day),
                    "dayidx": day, "inference_mode": "cold_start" if len(prior) <= 2 else "history_enriched", "city": city, "max_occupancy": max_occ, "room_area_m2": area,
                    "breakfast_included": bf, "free_cancellation": fc, "current_price": price, "price_lag_1": lag(1), "price_lag_3": lag(3), "price_lag_7": lag(7), "price_lag_14": lag(14),
                    "price_rolling_mean_7": float(np.mean(last7)) if last7 else np.nan, "price_rolling_mean_14": float(np.mean(last14)) if last14 else np.nan,
                    "price_rolling_std_7": float(np.std(last7, ddof=1)) if len(last7) > 1 else np.nan, "price_velocity": (price - prev) / prev if prior else np.nan,
                    "price_min_trailing_14": float(np.min(last14)) if last14 else np.nan, "price_max_trailing_14": float(np.max(last14)) if last14 else np.nan,
                    "price_vs_own_mean_30": price / float(np.mean(last30)) if last30 else np.nan, "days_since_last_price_change": since, "history_observation_count": len(prior),
                    "history_span_days": float(day - prior[0][0]) if prior else np.nan, "lead_time": lead, "lead_time_bucket": _bucket(lead),
                    "rooms_left": np.nan if rng.random() < 0.4 else float(rng.integers(1, 8)), "discount_percent": np.nan if rng.random() < 0.5 else float(rng.integers(5, 90)),
                    "is_public_holiday": bool(rng.random() < 0.05), "is_holiday_eve": bool(rng.random() < 0.05), "is_tet_period": False, "is_festival_period": bool(rng.random() < 0.1),
                    "days_to_nearest_holiday": int(rng.integers(0, 30)), "is_last_minute": lead <= 3,
                })
                hist.append((day, price))
    df = pd.DataFrame(rows)
    cd = pd.to_datetime(df["checkin_date"])
    df["day_of_week"] = cd.dt.weekday.astype(int)
    df["is_weekend"] = df["day_of_week"].isin([4, 5])
    df["month"] = cd.dt.month.astype(int)
    df["week_of_year"] = cd.dt.isocalendar().week.astype(int)
    df["quarter"] = cd.dt.quarter.astype(int)
    return df


def _assign_splits(df: pd.DataFrame, horizon: int) -> pd.DataFrame:
    day = df["dayidx"]
    split = np.where(day <= 19, "train", np.where(day <= 22, None, np.where(day <= 29, "validation", np.where(day <= 31, None, "test"))))
    df["split"] = split
    # nhan: gia tai (obs + h ngay) cua cung chuoi, cung split
    key = df[["hotel_id", "checkin_date", "dayidx"]].copy()
    price_map = {(r.hotel_id, r.checkin_date, r.dayidx): p for r, p in zip(key.itertuples(index=False), df["current_price"])}
    split_map = {(r.hotel_id, r.checkin_date, r.dayidx): s for r, s in zip(key.itertuples(index=False), df["split"])}
    y, usable = [], []
    for r, s in zip(key.itertuples(index=False), df["split"]):
        k = (r.hotel_id, r.checkin_date, r.dayidx + horizon)
        ok = s is not None and k in price_map and split_map[k] == s
        y.append(price_map[k] if ok else np.nan)
        usable.append(bool(ok))
    df[f"y_price_h{horizon}"] = y
    df[f"label_usable_h{horizon}"] = usable
    seen_hotels = set(df.loc[(df["split"] == "train") & df[f"label_usable_h{horizon}"], "hotel_id"])
    df[f"hotel_seen_in_train_h{horizon}"] = df["hotel_id"].isin(seen_hotels)
    return df


def poison_snapshot(src, dst, *, source_sha="0" * 64, mult=5.0) -> None:
    """Phan vi du GPT m07 (R2): doi pred_hgb_pure = mult x current, CAP NHAT bam payload trong manifest (manifest tu nhat quan); `source_sha` (neu khac None) ghi de source_sha256 cua manifest."""
    import shutil
    shutil.copytree(src, dst)
    man_path = Path(dst) / bl.MANIFEST_FILE
    man = json.loads(man_path.read_text(encoding="utf-8"))
    path = Path(dst) / man["validation"]["file"]
    t = pq.read_table(path).to_pandas()
    t["pred_hgb_pure"] = t["current_price"] * mult
    t.to_parquet(path, index=False)
    man["validation"]["sha256"] = sha256_file(path)
    if source_sha is not None:
        man["source_sha256"] = source_sha
    man_path.write_text(json.dumps(man), encoding="utf-8")


def make_synthetic(root: Path | str, horizon: int = 1, *, n_hotels: int = 14, n_days: int = 40, seed: int = 0, overrides: dict | None = None) -> dict:
    root = Path(root)
    version = f"ds_synth_h{horizon}"
    ddir = root / "datasets" / version
    ddir.mkdir(parents=True, exist_ok=True)
    df = _assign_splits(_gen_frame(horizon, n_hotels, n_days, seed), horizon)
    cols = [*BASE_FEATURES, "hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date", "split", f"label_usable_h{horizon}", f"hotel_seen_in_train_h{horizon}", f"y_price_h{horizon}"]
    out = df[cols].copy()
    for c in ("max_occupancy",):
        out[c] = out[c].astype("Int64")
    for c in ("breakfast_included", "free_cancellation"):
        out[c] = out[c].astype("boolean")
    for c in ("days_to_nearest_holiday", "rooms_left"):
        out[c] = out[c].astype("float64") if c == "rooms_left" else out[c].astype("int64")
    table = pa.Table.from_pandas(out, preserve_index=False)
    schema = table.schema
    schema = schema.set(schema.get_field_index("checkin_date"), pa.field("checkin_date", pa.date32()))
    schema = schema.set(schema.get_field_index("vn_observation_date"), pa.field("vn_observation_date", pa.date32()))
    table = table.cast(schema)
    samples_path = ddir / "samples.parquet"
    pq.write_table(table, samples_path)
    rows = []
    for c in BASE_FEATURES:
        rows.append({"column": c, "group": "static", "description": "synth", "formula_or_source": "synth", "leakage_note": "synth"})
    for c in ("hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date", "split"):
        rows.append({"column": c, "group": "identifier", "description": "", "formula_or_source": "", "leakage_note": ""})
    for c in (f"label_usable_h{horizon}", f"hotel_seen_in_train_h{horizon}", f"y_price_h{horizon}"):
        rows.append({"column": c, "group": "label", "description": "", "formula_or_source": "", "leakage_note": ""})
    pd.DataFrame(rows).to_csv(ddir / "data_dictionary.csv", index=False)
    (ddir / "dataset_contract.json").write_text(json.dumps({"synthetic": True, "horizon": horizon}), encoding="utf-8")
    # frozen predictions (validation + test anchors usable)
    usable = df[df[f"label_usable_h{horizon}"] & df["split"].isin(["validation", "test"]) & df[f"hotel_seen_in_train_h{horizon}"]].copy()      # frozen that chi phu primary
    rng = np.random.default_rng(seed + 99)
    frozen = pd.DataFrame({"hotel_id": usable["hotel_id"].to_numpy(), "checkin_date": [d.isoformat() for d in usable["checkin_date"]], "canonical_series_id": usable["canonical_series_id"].to_numpy(),
                           "vn_observation_date": [d.isoformat() for d in usable["vn_observation_date"]], "split": usable["split"].to_numpy(), "inference_mode": usable["inference_mode"].to_numpy(),
                           "city": usable["city"].to_numpy(), "lead_time_bucket": usable["lead_time_bucket"].to_numpy(), "current_price": usable["current_price"].to_numpy(),
                           "y_true": usable[f"y_price_h{horizon}"].to_numpy()})
    frozen["pred_persistence"] = frozen["current_price"]
    frozen["pred_hgb_l1-test"] = frozen["current_price"] * (1 + 0.01 * rng.normal(size=len(frozen)))
    frozen["pred_routed:hgb_l1-test"] = frozen["pred_hgb_l1-test"]
    frozen_path = root / f"h{horizon}_predictions_v3.parquet"
    frozen.to_parquet(frozen_path, index=False)
    n_train = int(((out["split"] == "train") & out[f"label_usable_h{horizon}"]).sum())
    val = (out["split"] == "validation") & out[f"label_usable_h{horizon}"]
    n_val, n_val_p = int(val.sum()), int((val & out[f"hotel_seen_in_train_h{horizon}"]).sum())
    test = (out["split"] == "test") & out[f"label_usable_h{horizon}"]
    n_test, n_test_p = int(test.sum()), int((test & out[f"hotel_seen_in_train_h{horizon}"]).sum())
    pin = {"dataset_version": version, "samples_sha256": sha256_file(samples_path), "contract_sha256": sha256_file(ddir / "dataset_contract.json"), "dictionary_sha256": sha256_file(ddir / "data_dictionary.csv"),
           "ratio_block": horizon == 3, "expected_static_dim": 92 if horizon == 3 else 80, "cv": {"n_splits": 2, "min_train_days": 5, "gap_days": horizon},
           "expected_rows": {"train_usable": n_train, "validation_usable": n_val, "validation_primary": n_val_p, "test_usable": n_test, "test_primary": n_test_p},
           "frozen": {"predictions_sha256": sha256_file(frozen_path), "report_sha256": "0" * 64, "persistence": "pred_persistence", "hgb_pure": "pred_hgb_l1-test", "hgb_routed": "pred_routed:hgb_l1-test"}}
    ov = {"test_mode": True, "candidates": {"epochs": [1, 2]}, "horizons": {str(horizon): pin}, "evaluation": {"bootstrap": {"draws": 200}}, "budget": {"soft_cap_seconds_per_horizon": 600}}
    if overrides:
        from dl_training.config import _deep_update
        ov = _deep_update(ov, overrides)
    cfg = load_config(overrides=ov)
    snapshot_dir = root / f"baseline_h{horizon}"
    bl.export_baseline_snapshot(frozen_path, snapshot_dir, pin["frozen"], horizon=horizon)
    return {"datasets_root": root / "datasets", "dataset_version": version, "samples_path": samples_path, "frozen_path": frozen_path, "snapshot_dir": snapshot_dir, "cfg": cfg, "frame": df, "pin": pin}
