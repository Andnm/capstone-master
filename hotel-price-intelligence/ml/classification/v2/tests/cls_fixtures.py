"""Fixture classification v2: dataset tong hop co `y_direction_hK`, cau hinh nho (giu hop dong), XGBoost gia (HGB bao device nhu booster), tu dien feature cho A1/A2."""
from __future__ import annotations

import copy
import json
import types
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier

from cls_v2 import candidates as C
from cls_v2.config import _with_hash, load_config
from cls_v2.labels import direction_from_pct, pct_change
from test_v4_campaign import _samples
from v4_fixtures import FEATURES


class FakeXGBClassifier(HistGradientBoostingClassifier):
    """Gia lap XGBClassifier (may test khong co xgboost): HGB bao `device` qua Booster.save_config nhu xgboost."""

    def __init__(self, device="cpu", max_iter=100, max_depth=None, learning_rate=0.1, random_state=None, early_stopping=False):
        super().__init__(max_iter=max_iter, max_depth=max_depth, learning_rate=learning_rate, random_state=random_state, early_stopping=early_stopping)
        self.device = device

    def get_booster(self):
        device = self.device
        return types.SimpleNamespace(save_config=lambda: json.dumps({"learner": {"generic_param": {"device": device}}}))


def fake_xgb_factory(params, fixed, *, seed, device, n_jobs):
    return FakeXGBClassifier(device=device, max_iter=int(params["n_estimators"]), max_depth=int(params["max_depth"]), learning_rate=float(params["learning_rate"]), random_state=seed)


def install_fake_xgb(monkeypatch) -> None:
    monkeypatch.setitem(C.ESTIMATOR_FACTORIES, "xgb", fake_xgb_factory)


def make_cls_dataset(path: Path) -> pd.DataFrame:
    s = _samples(path)
    for h in (1, 3, 7, 14):
        y, cur = s[f"y_price_h{h}"].to_numpy(float), s["current_price"].to_numpy(float)
        s[f"y_direction_h{h}"] = direction_from_pct(pct_change(y, cur))
    s.to_parquet(path, index=False)
    return s


def feature_dictionary() -> pd.DataFrame:
    groups = {"current_price": "price", "price_rolling_mean_14": "history", "price_max_trailing_14": "history", "price_min_trailing_14": "history", "price_rolling_mean_7": "history",
              "price_rolling_std_7": "history", "price_velocity": "history", "lead_time": "lead", "lead_time_bucket": "lead", "city": "static", "inference_mode": "mode"}
    return pd.DataFrame({"column": FEATURES, "group": [groups[c] for c in FEATURES]})


def small_cls_cfg(**over) -> dict:
    cfg = copy.deepcopy(load_config(validate=False))
    cfg["run"]["device"] = "cpu"
    cfg["run"]["wall_clock_soft_cap_seconds"] = {"1": 3600.0, "3": 3600.0, "14": 3600.0}
    cfg["cv"]["n_splits"] = {"1": 2, "3": 2}                                              # fixture 34 ngay train: 2 fold du ngay
    cfg["bootstrap"] = {"n": 80, "seed": 20261019, "min_valid_fraction": 0.5}
    cfg.pop("oracle", None)
    cfg["upstream"].update(mode="smoke")
    cfg["upstream"].pop("notebook_manifest_sha256", None)                                  # smoke: khong ban giao da ky (nhu CLI)
    cfg["upstream"].pop("lineage_aggregate_sha256", None)
    cfg.update(over)
    return _with_hash(cfg)
