"""Test hop dong train-v4 (module thuan): cau hinh, luoi cuc bo, preflight dinh luong (so tham chieu cua GPT 26), donor, ket hop mode."""
from __future__ import annotations

import copy
import json

import numpy as np
import pandas as pd
import pytest
import yaml

from training.config import ConfigError, _with_hash

from reg_v4.contract import (DEFAULT_CONFIG_V4, apply_smoke_overrides_v4, donor_for, grid_candidates, load_config_v4, local_grid, preflight_horizon, sha256_json)


def _frame(days: int, hotels: int = 40, *, late_hotels: int = 0, start="2026-08-21") -> pd.DataFrame:
    base = pd.Timestamp(start)
    rows = []
    for t in range(days):
        for h in range(hotels):
            rows.append({"hotel_id": f"h{h:03d}", "vn_observation_date": (base + pd.Timedelta(days=t)).date().isoformat()})
        if t >= days - 4:                                                                            # hotel moi chi xuat hien o cac ngay cuoi (khong thuoc fit cua fold cuoi)
            for h in range(late_hotels):
                rows.append({"hotel_id": f"late{h:03d}", "vn_observation_date": (base + pd.Timedelta(days=t)).date().isoformat()})
    return pd.DataFrame(rows)


def test_config_loads_and_pins_contract_values():
    cfg = load_config_v4()
    assert cfg["version"] == "train-v4.0.0" and cfg["horizons"] == [1, 3, 14] and "14" not in cfg["cv"]["n_splits"] and cfg["cv"]["n_splits"] == {"1": 3, "3": 2, "7": 2}
    assert cfg["tuning"]["grid"]["max_configs"] == 81 and cfg["tuning"]["grid"]["center_arm"] == "A" and cfg["budget"]["time_budget_seconds"] == 10800
    assert cfg["controls"]["rf_l2"]["tuning"]["max_configs"] == 27 and len(cfg["controls"]["rf_l2"]["tuning"]["grid_axes"]) == 3
    assert cfg["fixed_branch"]["horizons"] == [14] and cfg["fixed_branch"]["donor_chain"] == {"14": [3]} and cfg["fixed_branch"]["ratio_block"] is False
    assert cfg["test_lock"]["hgb_pure_name"] == "hgb_pure" and cfg["config_sha256"] == _with_hash({k: v for k, v in cfg.items() if k != "config_sha256"})["config_sha256"]
    assert yaml.safe_load(DEFAULT_CONFIG_V4.read_text(encoding="utf-8"))["version"] == cfg["version"]


@pytest.mark.parametrize("mutate", [
    lambda c: c["horizons"].append(7),
    lambda c: c["cv"]["n_splits"].update({"14": 2}),
    lambda c: c["tuning"]["grid"].update({"max_configs": 82}),
    lambda c: c["controls"]["rf_l2"]["tuning"]["grid_axes"].append("n_estimators"),
    lambda c: c["controls"]["rf_l2"]["tuning"].update({"max_configs": 28}),
    lambda c: c["tuning"]["grid"]["families"]["hgb_l1"].append("nonexistent_axis"),
    lambda c: c.pop("fixed_branch"),
    lambda c: c.update({"version": "train-v3.0.0"}),
    lambda c: c["preflight"].update({"fit_rows_min": 0}),
    lambda c: c["environment"].update({"expected_versions": {}}),
])
def test_config_rejects_contract_violations(tmp_path, mutate):
    cfg = yaml.safe_load(DEFAULT_CONFIG_V4.read_text(encoding="utf-8"))
    mutate(cfg)
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config_v4(path)


def test_smoke_overrides_recompute_hash_and_mark_smoke():
    cfg = load_config_v4()
    smoke = apply_smoke_overrides_v4(cfg, families=["hgb_l1"], n_iter=2, null_n=1)
    assert smoke["smoke"] is True and smoke["config_sha256"] != cfg["config_sha256"] and list(smoke["tuning"]["families"]) == ["hgb_l1"] and smoke["null_test"]["n"] == 1


# --------------------------------------------------------------------------- luoi cuc bo
SPACE = {"a": [1, 2, 3, 4], "b": [10, 20, 30], "c": ["x", "y"], "d": [None, 5]}


def test_local_grid_neighbours_by_declared_order_and_edges():
    cells = local_grid(SPACE, {"a": 2, "b": 10, "c": "y", "d": None}, ["a", "b", "c"], 81)
    assert {c["a"] for c in cells} == {1, 2, 3} and {c["b"] for c in cells} == {10, 20} and {c["c"] for c in cells} == {"x", "y"}      # bien: b=10 chi co 2 gia tri
    assert len(cells) == 3 * 2 * 2 and all(c["d"] is None for c in cells)                         # truc khong khai bao giu nguyen gia tri thang
    assert cells[0] == {"a": 1, "b": 10, "c": "x", "d": None} and cells[-1] == {"a": 3, "b": 20, "c": "y", "d": None}      # thu tu product co dinh
    assert len({json.dumps(c, sort_keys=True) for c in cells}) == len(cells)


def test_local_grid_enforces_cap_and_winner_membership():
    with pytest.raises(ValueError):
        local_grid(SPACE, {"a": 2, "b": 20, "c": "x", "d": 5}, ["a", "b", "c", "d"], 10)           # 3*3*2*2=36 > 10
    with pytest.raises(ValueError):
        local_grid(SPACE, {"a": 99, "b": 20, "c": "x", "d": 5}, ["a"], 81)                         # gia tri thang ngoai space


def test_prod_grid_caps_hold_for_every_family_and_rf_control():
    cfg = load_config_v4()
    for fam, axes in cfg["tuning"]["grid"]["families"].items():
        space = cfg["tuning"]["families"][fam]["space"]
        mid = {k: v[len(v) // 2] for k, v in space.items()}
        assert len(local_grid(space, mid, axes, 81)) == 81
    rf = cfg["controls"]["rf_l2"]["tuning"]
    mid = {k: v[len(v) // 2] for k, v in rf["space"].items()}
    assert len(local_grid(rf["space"], mid, rf["grid_axes"], rf["max_configs"])) <= 27


def test_grid_candidates_reuse_pool_results_and_assign_stable_ids():
    pool = [{"candidate_id": "fam-00", "params": {"a": 2, "b": 20, "c": "x", "d": 5}}, {"candidate_id": "fam-01", "params": {"a": 1, "b": 20, "c": "x", "d": 5}}]
    new, meta = grid_candidates("fam", SPACE, {"a": 2, "b": 20, "c": "x", "d": 5}, ["a"], 81, pool)
    assert meta["n_cells"] == 3 and meta["reused_pool_ids"] == ["fam-01", "fam-00"] or sorted(meta["reused_pool_ids"]) == ["fam-00", "fam-01"]
    assert [c["candidate_id"] for c in new] == ["fam-g00"] and new[0]["params"]["a"] == 3 and meta["n_new"] == 1
    again, _ = grid_candidates("fam", SPACE, {"a": 2, "b": 20, "c": "x", "d": 5}, ["a"], 81, pool)
    assert again == new                                                                              # tat dinh


# --------------------------------------------------------------------------- preflight (so tham chieu cua GPT 26 cho dataset official off2)
def _fold_numbers(days: int, h: int, hotels: int = 200):
    cfg = load_config_v4()
    return preflight_horizon(_frame(days, hotels), h, cfg)


def test_preflight_reproduces_gpt_reference_fold_numbers_h1_h3_h7():
    h1 = _fold_numbers(31, 1)
    assert [f["fit_days"] for f in h1["folds"]] == [14, 20, 25] and [f["oof_days"] for f in h1["folds"]] == [6, 5, 5] and h1["status"] == "ok"
    h3 = _fold_numbers(29, 3)
    assert [f["fit_days"] for f in h3["folds"]] == [14, 20] and [f["oof_days"] for f in h3["folds"]] == [6, 6] and h3["status"] == "ok"
    h7 = _fold_numbers(25, 7)
    assert [f["fit_days"] for f in h7["folds"]] == [14, 16] and [f["oof_days"] for f in h7["folds"]] == [2, 2] and h7["status"] == "ok"
    for r in (h1, h3, h7):
        assert all(f["fit_max_target_date_lt_val_start"] for f in r["folds"]) and r["sha256"] and r["required_anchor_days"] == 14 + r["horizon"] + r["n_splits"]


def test_preflight_rows_and_hotels_counted_on_seen_hotels_only():
    cfg = load_config_v4()
    r = preflight_horizon(_frame(31, 40, late_hotels=5), 1, cfg)
    last = r["folds"][-1]                                                                            # hotel `late*` chi o 4 ngay cuoi -> khong nam trong fit => khong tinh vao OOF 'da thay'
    assert last["oof_hotels_seen"] == 40 and last["oof_rows_seen"] == 40 * last["oof_days"]


@pytest.mark.parametrize("days,hotels,key", [(15, 40, "anchor_days"), (31, 7, "oof_rows"), (31, 12, "oof_hotels")])
def test_preflight_marks_infeasible_with_reason(days, hotels, key):
    cfg = load_config_v4()
    r = preflight_horizon(_frame(days, hotels), 1, cfg)
    assert r["status"] == "infeasible" and r["reasons"] and any(key.split("_")[0] in reason or key in reason for reason in r["reasons"]), r["reasons"]


def test_preflight_each_threshold_blocks_independently():
    base = load_config_v4()
    frame = _frame(31, 40)
    for key, value, token in (("fit_days_min", 21, "fit_days"), ("fit_rows_min", 10 ** 6, "fit_rows"), ("oof_rows_min", 10 ** 6, "oof_rows"), ("oof_hotels_min", 41, "oof_hotels")):
        cfg = copy.deepcopy(base)
        cfg["preflight"][key] = value
        r = preflight_horizon(frame, 1, cfg)
        assert r["status"] == "infeasible" and any(token in reason for reason in r["reasons"]), (key, r["reasons"])
    cfg = copy.deepcopy(base)
    cfg["preflight"]["oof_days_min"]["1"] = 7
    assert preflight_horizon(frame, 1, cfg)["status"] == "infeasible"


def test_preflight_has_no_cv_for_h14_and_hash_is_deterministic():
    cfg = load_config_v4()
    r = preflight_horizon(_frame(18, 40), 14, cfg)
    assert r["status"] == "infeasible" and r["reasons"] == ["khong_cau_hinh_cv_cho_horizon_nay"]
    a, b = _fold_numbers(31, 1), _fold_numbers(31, 1)
    assert a["sha256"] == b["sha256"] == sha256_json({k: v for k, v in a.items() if k != "sha256"})


# --------------------------------------------------------------------------- donor
def test_donor_chain_requires_valid_cv_horizon_with_hgb_winner():
    cfg = load_config_v4()
    ok = {"branch": "cv", "status": "ok", "donor_payload": {"hgb_l1_params": {"max_depth": 3}, "controls": {}}}
    assert donor_for(14, cfg, {3: ok}) == {"source_horizon": 3, "hgb_l1_params": {"max_depth": 3}, "controls": {}}
    assert donor_for(14, cfg, {1: ok}) is None                                                       # chi h3 la donor dang ky (khong mac dinh sang h1)
    assert donor_for(14, cfg, {3: {**ok, "status": "not_evaluated"}}) is None
    assert donor_for(14, cfg, {3: {**ok, "branch": "fixed"}}) is None
    assert donor_for(14, cfg, {3: {**ok, "donor_payload": None}}) is None
    assert donor_for(14, cfg, {}) is None
    assert donor_for(3, cfg, {3: ok}) is None


def test_config_rejects_grid_axes_whose_bound_exceeds_the_cap(tmp_path):
    cfg = yaml.safe_load(DEFAULT_CONFIG_V4.read_text(encoding="utf-8"))
    cfg["tuning"]["grid"]["families"]["xgb_abs"].append("subsample")                       # 3*3*3*3*2 = 162 > 81 (max_configs van = 81)
    path = tmp_path / "bad_bound.yaml"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    with pytest.raises(ConfigError, match="can tren"):
        load_config_v4(path)
