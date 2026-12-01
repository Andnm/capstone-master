"""Cau hinh weighted_v2 fail-closed + factory HGB-L1 == v4 build_estimator + ngan sach fit khoa (31 + I(h1) + I(h3))."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from training.config import ConfigError
from training.v3_models import build_estimator

from reg_v4.contract import load_config_v4
from wl_v2.config import DEFAULT_CONFIG, load_config
from wl_v2.fitting import FitLedger, hgb_kwargs, make_estimator_factory
from wl_v2.common import WLBudgetExceeded
from wl_v2.runner import make_factory


def _write(tmp_path, mutate):
    cfg = yaml.safe_load(Path(DEFAULT_CONFIG).read_text(encoding="utf-8"))
    mutate(cfg)
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return path


def test_official_config_loads_and_binds_to_the_regression_config_and_dataset_pin():
    reg = load_config_v4()
    cfg = load_config(reg_cfg=reg)
    assert cfg["upstream"]["config_sha256"] == reg["config_sha256"] and cfg["dataset_pin"]["dataset_version"] == reg["dataset_pin"]["dataset_version"] and len(cfg["config_sha256"]) == 64
    assert cfg["oracle"]["1"]["oof_eligible"] == 49493 and cfg["oracle"]["3"]["oof_eligible"] == 34294 and int(cfg["seed"]) == int(reg["seed"])


@pytest.mark.parametrize("mut,token", [
    (lambda c: c.__setitem__("alphas", [1, 2, 4]), "alphas"),
    (lambda c: c.__setitem__("event_threshold", 0.03), "event_threshold"),
    (lambda c: c["horizons"].__setitem__("evaluated", [1, 3, 14]), "horizons"),
    (lambda c: c["budget"]["fit_limits"].__setitem__("1", 20), "fit_limits"),
    (lambda c: c.__setitem__("protocol", "X"), "protocol"),
    (lambda c: c["upstream"].__setitem__("config_sha256", "0" * 64), "upstream.config_sha256"),
    (lambda c: c["dataset_pin"].__setitem__("content_sha256", "0" * 64), "dataset_pin"),
    (lambda c: c.__setitem__("seed", 1), "seed"),
    (lambda c: c.pop("parity"), "thieu khoa"),
])
def test_config_is_fail_closed(tmp_path, mut, token):
    path = _write(tmp_path, mut)
    with pytest.raises(ConfigError, match=token):
        load_config(path, reg_cfg=load_config_v4())


def test_config_hash_changes_with_any_value(tmp_path):
    a = load_config()["config_sha256"]
    b = load_config(_write(tmp_path, lambda c: c["parity"].__setitem__("atol", 2.0e-6)))["config_sha256"]
    assert a != b


def test_factory_equals_v4_build_estimator_kwargs_and_v1_factory():
    reg = load_config_v4()
    params = {"max_depth": 6, "learning_rate": 0.1, "max_iter": 50, "min_samples_leaf": 20}
    est = make_factory(reg, params)()
    ref = build_estimator(reg["tuning"]["families"]["hgb_l1"], params, seed=int(reg["seed"]))
    assert est.get_params() == ref.get_params() and est.loss == "absolute_error" and est.random_state == int(reg["seed"])
    legacy = make_estimator_factory(params, reg["tuning"]["families"]["hgb_l1"]["fixed"], int(reg["seed"]))()
    assert legacy.get_params() == est.get_params()
    assert hgb_kwargs(params, reg["tuning"]["families"]["hgb_l1"]["fixed"], 7)["random_state"] == 7


def test_fit_budget_is_31_plus_winner_refits_and_is_enforced_per_horizon():
    cfg = load_config()
    limits = {int(k): int(v) for k, v in cfg["budget"]["fit_limits"].items()}
    folds = {1: 3, 3: 2}
    nominal = {h: 5 * folds[h] + 3 for h in (1, 3)}                                                    # CV (alpha 1,2,4,8 + ones) x fold + toan-TRAIN (alpha1, ones, probe)
    assert sum(nominal.values()) == 31 and limits[1] == nominal[1] + 1 and limits[3] == nominal[3] + 1
    ledger = FitLedger(limits)
    for _ in range(limits[3]):
        ledger.reserve(3)
        ledger.record(horizon=3, status="ok")
    with pytest.raises(WLBudgetExceeded):
        ledger.reserve(3)
