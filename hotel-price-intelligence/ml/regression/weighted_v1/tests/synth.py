"""Du lieu TONG HOP + estimator gia cho test weighted_v1 (khong dung dataset that).

DGP: moi hang co huong s = sign(x0). 80% hang 'stable' voi p = +-1,5% (cung huong s), 20% hang 'changed' voi p = +-3% (cung huong). Gia nguyen (VND).
Estimator gia `weight_aware`: neu `sample_weight` la vector -> du bao z = 0,015*sign(x0) (cai thien ca stable lan changed, khong co do > 2%); neu None -> z = 0 (= persistence).
`ignore`: luon z = 0 (moi D = 0 => khong alpha nao du dieu kien). `noisy`: them nhieu moi lan fit (probe tat dinh phai that bai).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from wl_training.pipeline import HorizonInputs

CITIES = ["Hồ Chí Minh", "Hà Nội", "Vũng Tàu", "Đà Lạt", "Phú Quốc"]
BUCKETS = ["lt3", "3-7", "7-14", "14-30", "30-60", "gt60"]
MODES = ["cold_start", "history_enriched"]


def make_frame(h: int, days: list[str], n_hotels: int, rng: np.random.Generator, *, id_prefix: str, hotels: list[str] | None = None) -> pd.DataFrame:
    hotels = hotels or [f"hotel-{i:03d}" for i in range(n_hotels)]
    rows = []
    for d in days:
        for hotel in hotels:
            rows.append((hotel, d))
    df = pd.DataFrame(rows, columns=["hotel_id", "vn_observation_date"])
    n = len(df)
    x0 = rng.normal(size=n)
    x0[x0 == 0] = 0.1
    s = np.sign(x0)
    u = rng.random(n)
    p = np.where(u < 0.8, 0.015 * s, 0.03 * s)
    cur = (500_000 + 100_000 * rng.integers(0, 10, size=n)).astype(float)
    y = np.round(cur * (1.0 + p))
    df["current_price"] = cur
    df["y_true"] = y
    df["x0"] = x0
    df["x1"] = rng.normal(size=n)
    df["inference_mode"] = np.where(rng.random(n) < 0.3, "cold_start", "history_enriched")
    df["city"] = [CITIES[i % 5] for i in range(n)]
    df["lead_time_bucket"] = [BUCKETS[i % 6] for i in range(n)]
    df["row_id"] = [f"{id_prefix}{i}" for i in range(n)]
    return df


def make_inputs(h: int = 1, n_train_days: int = 26, n_val_days: int = 4, n_hotels: int = 16, seed: int = 7) -> HorizonInputs:
    rng = np.random.default_rng(seed)
    days = [str(d.date()) for d in pd.date_range("2026-08-18", periods=n_train_days + 2 + n_val_days)]
    train_days, val_days = days[:n_train_days], days[n_train_days + 2:]
    tr = make_frame(h, train_days, n_hotels, rng, id_prefix="tr")
    va = make_frame(h, val_days, n_hotels, rng, id_prefix="va")
    for df in (tr, va):
        df.sort_values(["vn_observation_date", "hotel_id"], kind="mergesort", inplace=True)
        df.reset_index(drop=True, inplace=True)
    cols = ["x0", "x1", "current_price"]
    info = {"train_rows": len(tr), "validation_all_rows": len(va), "validation_primary_rows": len(va), "samples_sha256": "0" * 64}
    return HorizonInputs(horizon=h, train=tr, val=va, X_train=tr[cols].to_numpy(float), X_val=va[cols].to_numpy(float), sample_info=info)


def cfg_small(n_boot: int = 200) -> dict:
    return {"alphas": [1, 2, 4, 8], "event_threshold": 0.02, "tolerance_rel": 1e-12, "tie_atol": 1e-12, "accuracy_tolerance": 0.2,
            "cv": {"min_train_days": 14, "n_splits": {"1": 3, "3": 2}}, "bootstrap": {"n": n_boot, "seed": 20261008, "percentiles": [2.5, 97.5]},
            "replay": {"atol": 1e-6, "rtol": 1e-10}, "budget": {"max_fits": {"1": 19, "3": 14}}}


def hcfg_small(model: str = "m") -> dict:
    return {"model": model, "matrix": "tree", "routing": {"cold_start": False, "history_enriched": True},
            "frozen_columns": {"pure": "pred_pure", "routed": "pred_routed"}, "expected": None}


class FakeEstimator:
    def __init__(self, mode: str, log: list, counter: list):
        self.mode, self.log, self.counter = mode, log, counter
        self.sw = None

    def fit(self, X, z, sample_weight=None):
        self.sw = sample_weight
        self.log.append({"n": int(len(z)), "sample_weight": None if sample_weight is None else np.asarray(sample_weight).copy(), "kwarg_passed": sample_weight is not None})
        return self

    def predict(self, X):
        X = np.asarray(X, float)
        if self.mode == "weight_aware" and self.sw is not None:
            return 0.015 * np.sign(X[:, 0])
        if self.mode == "noisy":
            self.counter[0] += 1
            return np.zeros(len(X)) + 1e-9 * self.counter[0]
        return np.zeros(len(X))


def spy_factory(mode: str):
    log: list = []
    counter = [0]

    def factory():
        return FakeEstimator(mode, log, counter)

    return factory, log


SENTINEL = 987654321.0


def _frozen_frame(s: pd.DataFrame, label_col: str) -> pd.DataFrame:
    fro = s[(s["split"].isin(["validation", "test"])) & (s["hotel_id"] != "hotel-unseen")][["hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date", "split", "current_price", label_col]].copy()
    fro["checkin_date"] = fro["checkin_date"].astype(str)
    fro["vn_observation_date"] = fro["vn_observation_date"].astype(str)
    fro = fro.rename(columns={label_col: "y_true"})
    fro["pred_pure"] = fro["current_price"]
    fro["pred_routed"] = fro["current_price"]
    return fro


def write_workspace(root, *, n_hotels: int = 12, with_unseen_val_hotel: bool = False, with_h3: bool = False):
    """Tao mot workspace gia: samples.parquet (co hang test mang nhan SENTINEL), data_dictionary.csv, du bao dong bang (co hang test) va cfg tro toi chung.
    with_h3: them nhan h3 that (y_price_h3 = y_price_h1 cho train/validation, SENTINEL cho test) + du bao dong bang h3 + horizon '3' trong cfg."""
    import copy
    from pathlib import Path

    import yaml

    root = Path(root)
    ds_dir = root / "outputs" / "datasets" / "ds_x"
    ds_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(11)
    days = [str(d.date()) for d in pd.date_range("2026-08-18", periods=26 + 2 + 4 + 3)]
    train_days, val_days, test_days = days[:26], days[28:32], days[32:]
    tr = make_frame(1, train_days, n_hotels, rng, id_prefix="tr")
    va = make_frame(1, val_days, n_hotels, rng, id_prefix="va", hotels=[f"hotel-{i:03d}" for i in range(n_hotels)] + (["hotel-unseen"] if with_unseen_val_hotel else []))
    te = make_frame(1, test_days, n_hotels, rng, id_prefix="te")
    parts = []
    for name, df in (("train", tr), ("validation", va), ("test", te)):
        d = df.copy()
        d["split"] = name
        parts.append(d)
    s = pd.concat(parts, ignore_index=True)
    s["checkin_date"] = pd.to_datetime(s["vn_observation_date"]).dt.date
    s["vn_observation_date"] = pd.to_datetime(s["vn_observation_date"]).dt.date
    s["canonical_series_id"] = [f"series-{i % 3}" for i in range(len(s))]
    s["warehouse_record_id"] = np.arange(len(s), dtype="int64")
    s["label_usable_h1"] = True
    s["y_price_h1"] = s["y_true"]
    s.loc[s["split"] == "test", "y_price_h1"] = SENTINEL                      # nhan test doc hai: khong duoc di vao RAM
    if with_h3:
        s["label_usable_h3"] = True
        s["y_price_h3"] = s["y_true"]
        s.loc[s["split"] == "test", "y_price_h3"] = SENTINEL
    else:
        s["y_price_h3"] = SENTINEL
    s = s.drop(columns=["y_true", "row_id"])
    s.to_parquet(ds_dir / "samples.parquet", index=False)
    labels = ["label_usable_h1", "y_price_h1", "y_price_h3"] + (["label_usable_h3"] if with_h3 else [])
    dictionary = pd.DataFrame({"column": ["x0", "x1", "current_price", "city", "lead_time_bucket", "inference_mode", "hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date",
                                          "warehouse_record_id", "split"] + labels,
                               "group": ["calendar", "calendar", "price", "calendar", "calendar", "calendar", "identifier", "identifier", "identifier", "identifier", "identifier", "identifier"]
                               + ["label"] * len(labels)})
    dictionary.to_csv(ds_dir / "data_dictionary.csv", index=False)
    fro_dir = root / "frozen"
    fro_dir.mkdir(exist_ok=True)
    _frozen_frame(s, "y_price_h1").to_parquet(fro_dir / "h1_predictions.parquet", index=False)
    if with_h3:
        _frozen_frame(s, "y_price_h3").to_parquet(fro_dir / "h3_predictions.parquet", index=False)
    real = yaml.safe_load((Path(__file__).resolve().parents[1] / "configs" / "weighted_v1.yaml").read_text(encoding="utf-8"))
    cfg = copy.deepcopy(real)
    cfg["config_sha256"] = "t" * 64
    cfg["samples_rows"] = None
    cfg["runtime"] = {"threads": 2, "low_priority": False}
    cfg["bootstrap"]["n"] = 200
    routing = {"cold_start": False, "history_enriched": True}
    cfg["horizons"] = {"1": {"dataset": "ds_x", "samples": "outputs/datasets/ds_x/samples.parquet", "model": "m", "matrix": "tree", "params": {"max_iter": 5}, "frozen_report": "frozen/h1_report.json",
                             "frozen_predictions": "frozen/h1_predictions.parquet", "frozen_columns": {"pure": "pred_pure", "routed": "pred_routed"}, "routing": dict(routing), "expected": None}}
    if with_h3:
        cfg["horizons"]["3"] = {**copy.deepcopy(cfg["horizons"]["1"]), "frozen_report": "frozen/h3_report.json", "frozen_predictions": "frozen/h3_predictions.parquet"}
    return root, cfg


def write_pinned_workspace(root, *, with_h3: bool = False):
    """Workspace gia CO DAY DU GHIM: protocol, input manifest (SHA cua tung tep), report dong bang, train_v3.yaml, ma + CODE_MANIFEST va tep config thuc thi.
    Tra (ws, config_path, code_root, code_manifest_path, pinned_files: dict ten -> Path)."""
    import json
    from pathlib import Path

    import yaml

    from wl_training import provenance as prov
    from wl_training.common import file_sha256

    ws, cfg = write_workspace(root, with_h3=with_h3)
    (ws / "protocol").mkdir(exist_ok=True)
    protocol = ws / "protocol" / "WL_PROTOCOL_v4.md"
    protocol.write_text("# synthetic protocol\n", encoding="utf-8")
    keys = sorted(cfg["horizons"])
    for k in keys:
        report = {"finalists": {"m": {"params": cfg["horizons"][k]["params"], "matrix": "tree"}},
                  "routing": {"policy_by_model": {"m": {mode: {"use_model": bool(v)} for mode, v in cfg["horizons"][k]["routing"].items()}}}}
        (ws / "frozen" / f"h{k}_report.json").write_text(json.dumps(report), encoding="utf-8")
    v3 = ws / "hotel-price-intelligence" / "ml" / "regression" / "configs"
    v3.mkdir(parents=True, exist_ok=True)
    (v3 / "train_v3.yaml").write_text(yaml.safe_dump({"tuning": {"families": {"hgb_l1": {"fixed": cfg["hgb_fixed"]}}}}), encoding="utf-8")
    pinned = {"samples": ws / "outputs" / "datasets" / "ds_x" / "samples.parquet", "dictionary": ws / "outputs" / "datasets" / "ds_x" / "data_dictionary.csv", "protocol": protocol,
              "train_v3": v3 / "train_v3.yaml"}
    for k in keys:
        pinned[f"report{k}"] = ws / "frozen" / f"h{k}_report.json"
        pinned[f"frozen{k}"] = ws / "frozen" / f"h{k}_predictions.parquet"
    files = {p.relative_to(ws).as_posix(): {"group": "pinned", "bytes": p.stat().st_size, "sha256": file_sha256(p)} for p in pinned.values()}
    manifest = ws / "input_manifest.json"
    manifest.write_text(json.dumps({"files": files, "library_versions": prov.current_library_versions()}), encoding="utf-8")
    pinned["input_manifest"] = manifest
    code_root = ws / "code_root"
    (code_root / "configs").mkdir(parents=True)
    (code_root / "mod.py").write_text("X = 1\n", encoding="utf-8")
    cfg["protocol_path"], cfg["protocol_sha256"] = "protocol/WL_PROTOCOL_v4.md", file_sha256(protocol)
    cfg["input_manifest_path"], cfg["input_manifest_sha256"] = "input_manifest.json", file_sha256(manifest)
    for key in ("config_sha256", "config_path"):
        cfg.pop(key, None)
    config_path = code_root / "configs" / "weighted_v1.yaml"
    config_path.write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), encoding="utf-8")
    code_manifest = ws / "CODE_MANIFEST.json"
    code_manifest.write_text(json.dumps(prov.build_code_manifest(code_root)), encoding="utf-8")
    pinned["mod"] = code_root / "mod.py"
    pinned["config"] = config_path
    return ws, config_path, code_root, code_manifest, pinned
