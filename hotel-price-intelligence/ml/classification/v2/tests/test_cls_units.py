"""Don vi classification v2: bang quyet dinh claim (bon ca + C0..C3), nhan strict tai bien, artifact xac suat, alias panel theo danh tinh, comparator, reader (cot/horizon/split), cau hinh fail-closed."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from cls_fixtures import make_cls_dataset, small_cls_cfg
from cls_v2.artifacts import PROBA_COLUMNS, read_proba, write_proba
from cls_v2.candidates import sample_candidates, verify_candidate_set
from cls_v2.config import DEFAULT_CONFIG, ConfigError, load_config
from cls_v2.data import ClsLazyHorizonData, check_and_encode_labels
from cls_v2.decision import classify_claim, delta_gate
from cls_v2.labels import LabelContractError, direction_from_pct
from cls_v2.panel import alias_groups, momentum_class, pick_comparator
from reg_v4.contract import load_config_v4
from reg_v4.data import ReaderViolation
from reg_v4.locks import KEY_COLUMNS, LockError

GOOD_SUM = {"support": {"down": 10, "stable": 80, "up": 10}, "per_class": {"down": {"recall": 0.3}, "stable": {"recall": 0.9}, "up": {"recall": 0.2}}}
ZERO_UP = {"support": {"down": 10, "stable": 80, "up": 10}, "per_class": {"down": {"recall": 0.3}, "stable": {"recall": 0.9}, "up": {"recall": 0.0}}}


# ------------------------------------------------------------------ decision table
def test_delta_gate_needs_effect_ci_and_all_class_recalls():
    assert delta_gate(0.03, [0.01, 0.05], 0.02, champion_summary=GOOD_SUM)["passed"]
    assert "delta_below_practical" in delta_gate(0.0199, [0.01, 0.05], 0.02, champion_summary=GOOD_SUM)["reasons"]
    assert "ci_lower_not_positive" in delta_gate(0.03, [0.0, 0.05], 0.02, champion_summary=GOOD_SUM)["reasons"]
    assert "ci_undefined" in delta_gate(0.03, None, 0.02, champion_summary=GOOD_SUM)["reasons"]
    assert "class_support_or_recall_not_positive" in delta_gate(0.03, [0.01, 0.05], 0.02, champion_summary=ZERO_UP)["reasons"]
    assert "delta_not_computable" in delta_gate(None, [0.01, 0.05], 0.02, champion_summary=GOOD_SUM)["reasons"]


def test_four_cases_when_panel_is_not_full_technical_c1_diagnostic_c0_and_not_evaluable():
    assert classify_claim(technical_status="TECH_FAIL", branch="cv", panel_state="full", val_delta=0.5, val_gate={"passed": True}, test=None)["claim_level"] is None
    assert classify_claim(technical_status="INCOMPLETE", branch="cv", panel_state="full", val_delta=0.5, val_gate={"passed": True}, test=None)["status"] == "INCOMPLETE"
    pos = classify_claim(technical_status=None, branch="cv", panel_state="partial", val_delta=0.05, val_gate={"passed": True}, test=None)
    assert pos["claim_level"] == "C1_diagnostic" and pos["test_status"] == "not_evaluable"                    # upstream thieu: tran C1 chan doan, KHONG C2 du Delta dat
    neg = classify_claim(technical_status=None, branch="cv", panel_state="unavailable", val_delta=-0.01, val_gate={"passed": False}, test=None)
    assert neg["claim_level"] == "C0"
    assert classify_claim(technical_status=None, branch="cv", panel_state="partial", val_delta=None, val_gate=None, test=None)["claim_level"] == "not_evaluable"


def test_full_panel_levels_c0_c1_c2_and_c3_with_the_same_locked_comparator():
    gate_ok = {"passed": True, "reasons": []}
    assert classify_claim(technical_status=None, branch="cv", panel_state="full", val_delta=-0.02, val_gate={"passed": False, "reasons": ["delta_below_practical"]}, test=None)["claim_level"] == "C0"
    assert classify_claim(technical_status=None, branch="cv", panel_state="full", val_delta=0.01, val_gate={"passed": False, "reasons": ["delta_below_practical"]}, test=None)["claim_level"] == "C1"
    assert classify_claim(technical_status=None, branch="cv", panel_state="full", val_delta=0.03, val_gate=gate_ok, test=None)["claim_level"] == "C2"
    t_ok = {"computed": True, "same_comparator": True, "delta": 0.03, "ci95": [0.01, 0.05], "champion_summary_test": GOOD_SUM, "champion_summary_val": GOOD_SUM}
    assert classify_claim(technical_status=None, branch="cv", panel_state="full", val_delta=0.03, val_gate=gate_ok, test=t_ok)["claim_level"] == "C3_if_confirmed"
    below = classify_claim(technical_status=None, branch="cv", panel_state="full", val_delta=0.03, val_gate=gate_ok, test={**t_ok, "delta": 0.01})
    assert below["claim_level"] == "C2" and below["test_status"] == "positive_on_holdout_below_gate"
    neg = classify_claim(technical_status=None, branch="cv", panel_state="full", val_delta=0.03, val_gate=gate_ok, test={**t_ok, "delta": -0.01, "ci95": [-0.03, 0.01]})
    assert neg["claim_level"] == "C2" and neg["test_status"] == "not_reproduced_on_holdout"
    assert classify_claim(technical_status=None, branch="cv", panel_state="full", val_delta=0.03, val_gate=gate_ok, test={**t_ok, "same_comparator": False})["test_status"] == "not_evaluable"
    zero_recall_test = classify_claim(technical_status=None, branch="cv", panel_state="full", val_delta=0.03, val_gate=gate_ok, test={**t_ok, "champion_summary_test": ZERO_UP})
    assert zero_recall_test["claim_level"] == "C2"                                                                  # C3 can recall > 0 o CA test
    zero_recall_val = classify_claim(technical_status=None, branch="cv", panel_state="full", val_delta=0.03, val_gate=gate_ok, test={**t_ok, "champion_summary_val": ZERO_UP})
    assert zero_recall_val["claim_level"] == "C2"                                                                   # ... va validation
    assert classify_claim(technical_status=None, branch="fixed", panel_state="full", val_delta=0.5, val_gate=gate_ok, test=t_ok)["claim_level"] == "fixed_not_tuned"


# ------------------------------------------------------------------ nhan strict
def test_direction_labels_are_strict_at_exactly_two_percent_both_ways():
    pct = np.array([0.02, np.nextafter(0.02, 1.0), -0.02, np.nextafter(-0.02, -1.0), 0.0])
    assert direction_from_pct(pct).tolist() == ["stable", "up", "stable", "down", "stable"]


def test_check_and_encode_labels_rejects_null_wrong_or_naive_ratio_labels():
    frame = pd.DataFrame({"y_price_h1": [100.0, 103.0, 97.0], "current_price": [100.0, 100.0, 100.0], "y_direction_h1": ["stable", "up", "down"]})
    assert check_and_encode_labels(frame, 1, where="t").tolist() == [1, 2, 0]
    for bad in (["stable", "stable", "down"], ["stable", None, "down"], ["stable", "UP", "down"]):
        with pytest.raises(LabelContractError):
            check_and_encode_labels(frame.assign(y_direction_h1=bad), 1, where="t")
    with pytest.raises(LabelContractError, match="khong huu han"):
        check_and_encode_labels(frame.assign(y_price_h1=[100.0, -1.0, 97.0]), 1, where="t")
    found = None                                                                       # tim ca (y, c) ma (y-c)/c va y/c-1 cho nhan KHAC nhau o dung bien (sai so cham dong)
    for c in np.arange(100000.0, 100400.0, 1.0):
        for f in (1.02, 0.98):
            y = c * f
            if direction_from_pct((y - c) / c).tolist() != direction_from_pct(np.array([y / c - 1.0])).tolist():
                found = (y, c)
                break
        if found:
            break
    if found is None:
        pytest.skip("khong tim thay ca lech ulp tren luoi nay")
    y, c = found
    good = direction_from_pct(np.array([(y - c) / c]))[0]
    naive = direction_from_pct(np.array([y / c - 1.0]))[0]
    row = pd.DataFrame({"y_price_h1": [y], "current_price": [c]})
    assert check_and_encode_labels(row.assign(y_direction_h1=[good]), 1, where="t").shape == (1,)
    with pytest.raises(LabelContractError):
        check_and_encode_labels(row.assign(y_direction_h1=[naive]), 1, where="t")


# ------------------------------------------------------------------ artifact xac suat
def _keys(n=4):
    return pd.DataFrame({"hotel_id": [f"h{i}" for i in range(n)], "checkin_date": ["2026-10-01"] * n, "canonical_series_id": [f"s{i}" for i in range(n)],
                         "vn_observation_date": ["2026-09-30"] * n, "warehouse_record_id": list(range(n))})


def test_proba_artifact_roundtrip_and_every_tamper_is_rejected(tmp_path):
    keys, proba = _keys(), np.array([[0.2, 0.7, 0.1], [0.1, 0.1, 0.8], [0.6, 0.3, 0.1], [0.3, 0.3, 0.4]])
    entry = write_proba(tmp_path, "m1", keys, proba)
    receipt = {"roles": [entry]}
    assert np.allclose(read_proba(tmp_path, "m1", keys, receipt), proba)
    for bad in (proba * 2, proba[:, :2], np.where(proba > 0.5, np.nan, proba), proba - 0.5):
        with pytest.raises(LockError):
            write_proba(tmp_path / "bad", "x", keys, bad)
    rev = keys.iloc[::-1].reset_index(drop=True)
    assert np.allclose(read_proba(tmp_path, "m1", rev, receipt), proba[::-1])                                         # cung tap khoa, thu tu khac => gia tri THEO thu tu expected
    other = keys.copy()
    other.loc[0, "hotel_id"] = "zzz"
    with pytest.raises(LockError, match="khong khop khoa"):
        read_proba(tmp_path, "m1", other, receipt)
    (tmp_path / entry["file"]).write_bytes((tmp_path / entry["file"]).read_bytes() + b"x")
    with pytest.raises(LockError, match="SHA"):
        read_proba(tmp_path, "m1", keys, receipt)
    entry2 = write_proba(tmp_path, "m2", keys, proba)
    frame = pd.read_parquet(tmp_path / entry2["file"])
    frame["pred_class"] = (frame["pred_class"] + 1) % 3
    frame.to_parquet(tmp_path / entry2["file"], index=False)
    import hashlib
    entry2["sha256"] = hashlib.sha256((tmp_path / entry2["file"]).read_bytes()).hexdigest()
    with pytest.raises(LockError, match="argmax"):
        read_proba(tmp_path, "m2", keys, {"roles": [entry2]})
    with pytest.raises(LockError, match="da ton tai"):
        write_proba(tmp_path, "m1", keys, proba)


# ------------------------------------------------------------------ panel
def test_aliases_follow_role_identity_not_prediction_values_and_persistence_is_c0():
    specs = {"persistence": {"model": None, "routed": False}, "champion_A": {"model": "hgb_l1-08", "routed": False}, "champion_B": {"model": "hgb_l1-08", "routed": False},
             "finalist:hgb_l1:A": {"model": "hgb_l1-08", "routed": False}, "routed_A": {"model": "hgb_l1-08", "routed": True}, "routed_B": {"model": None, "routed": False},
             "control:ridge": {"model": "ridge", "routed": False}, "hgb_pure": {"model": "hgb_l1-08", "routed": False}}
    members, c0 = alias_groups(specs)
    assert c0 == ["persistence", "routed_B"]                                                                         # (None, False) => alias C0
    assert members["C2:champion_A"] == ["champion_A", "champion_B", "finalist:hgb_l1:A", "hgb_pure"] and members["C2:routed_A"] == ["routed_A"] and members["C2:control:ridge"] == ["control:ridge"]
    assert set(members) == {"C2:champion_A", "C2:routed_A", "C2:control:ridge"}


def test_momentum_nan_is_stable_and_comparator_ties_break_by_mcc_then_panel_order():
    assert momentum_class([0.03, -0.03, 0.02, -0.02, np.nan, 0.0], 0.02).tolist() == [2, 0, 1, 1, 1, 1]
    y = np.array([0, 1, 1, 2, 1, 1, 0, 2])
    preds = {"C0": np.ones(8, dtype=int), "C1": y.copy(), "C2:a": y.copy()}
    pick = pick_comparator(y, preds, ["C0", "C1", "C2:a"], 1e-9)
    assert pick["comparator"] == "C1"                                                                                # C1 va C2:a hoa hoan toan => thu tu panel
    assert pick_comparator(y, {"C0": preds["C0"]}, ["C0", "C1"], 1e-9)["comparator"] == "C0"
    assert pick_comparator(y, {}, ["C0"], 1e-9)["comparator"] is None


# ------------------------------------------------------------------ reader
def test_reader_allows_direction_only_for_label_purposes_and_only_the_own_horizon(tmp_path):
    make_cls_dataset(tmp_path / "samples.parquet")
    reg = load_config_v4()
    reader = ClsLazyHorizonData(tmp_path / "samples.parquet", 1, reg)
    reader._read("train", "train", ["hotel_id", "y_price_h1", "y_direction_h1"])
    reader._read("validation", "validation", ["hotel_id", "y_direction_h1"])
    reader._read("test_outcomes", "test", ["hotel_id", "y_direction_h1"])
    for purpose, split in (("test_keys", "test"), ("test_features", "test")):
        with pytest.raises(ReaderViolation):
            reader._read(purpose, split, ["hotel_id", "y_direction_h1"])
    for col in ("y_direction_h3", "y_price_h3", "has_label_h1", "label_source_record_id_h1"):
        with pytest.raises(ReaderViolation):
            reader._read("train", "train", ["hotel_id", col])
    assert "y_direction_h1" not in reader._non_outcome and "y_direction_h1" in reader._own
    keys = reader.test_keys()
    assert not any(c.startswith("y_") for c in reader.test_features(keys).columns)                                   # cot huong khong bao gio vao feature TEST
    assert not any(r["purpose"] in ("test_keys", "test_features") and any(str(c).startswith("y_") for c in r["columns"]) for r in reader.reads)


def test_reader_requires_the_direction_column_to_exist(tmp_path):
    s = make_cls_dataset(tmp_path / "samples.parquet").drop(columns=["y_direction_h1"])
    s.to_parquet(tmp_path / "s2.parquet", index=False)
    with pytest.raises(ReaderViolation, match="y_direction_h1"):
        ClsLazyHorizonData(tmp_path / "s2.parquet", 1, load_config_v4())


# ------------------------------------------------------------------ cau hinh / ung vien
def test_official_config_validates_against_the_regression_config_and_candidate_set_is_pinned():
    reg = load_config_v4()
    cfg = load_config(reg_cfg=reg)
    assert verify_candidate_set(cfg) == cfg["tuning"]["candidate_set_sha256"] == "63de924cdd2536f65d5081ecb0e139d70bcb0037122b82abe7b32d772e404723" and len(sample_candidates(cfg)) == 22
    assert cfg["oracle"]["1"]["oof_eligible"] == 49493 and cfg["oracle"]["3"]["oof_eligible"] == 34294 and cfg["oracle"]["14"]["train_rows"] == 25454
    assert cfg["environment"]["expected_versions"]["scikit-learn"] == "1.7.2" and cfg["environment"]["expected_versions"]["pandas"] == "2.3.3"


@pytest.mark.parametrize("mut,token", [
    (lambda c: c["horizons"].__setitem__("research", [7]), "horizons"),
    (lambda c: c["tuning"]["families"]["lr"].__setitem__("n_candidates", 8), "quota"),
    (lambda c: c["tuning"].__setitem__("sampling_strategy", "random"), "paired_weight"),
    (lambda c: c["cv"]["n_splits"].__setitem__("1", 2), "cv"),
    (lambda c: c["budget"]["max_fits"].__setitem__("1", 72), "max_fits"),
    (lambda c: c["panel"].__setitem__("practical_gain_macro_f1", 0.01), "practical"),
    (lambda c: c["upstream"].__setitem__("config_sha256", "0" * 64), "upstream.config_sha256"),
    (lambda c: c["dataset_pin"].__setitem__("content_sha256", "0" * 64), "dataset_pin"),
    (lambda c: c.__setitem__("protocol", "X"), "protocol"),
    (lambda c: c["labels"].__setitem__("threshold", 0.03), "labels"),
])
def test_config_is_fail_closed(tmp_path, mut, token):
    cfg = yaml.safe_load(Path(DEFAULT_CONFIG).read_text(encoding="utf-8"))
    mut(cfg)
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    with pytest.raises(ConfigError, match=token):
        load_config(path, reg_cfg=load_config_v4())
    assert load_config(DEFAULT_CONFIG)["config_sha256"] != load_config(path, validate=False)["config_sha256"]


def test_donor_is_the_best_oof_candidate_among_complete_families_only():
    from cls_v2.runner import pick_donor
    cfg = small_cls_cfg()

    def row(i, fam, order, f1, status="ok"):
        return {"id": i, "family": fam, "order": order, "params": {"weight": "none"}, "status": status, "pooled": None if status != "ok" else {"macro_f1": f1, "mcc": 0.1}}
    cv = {"candidates": [row("lr-00", "lr", 0, 0.40), row("lr-01", "lr", 1, 0.42), row("hgb-00", "hgb", 6, 0.90), row("hgb-01", "hgb", 7, 0.0, "aborted"), row("xgb-00", "xgb", 14, 0.30)]}
    selection = {"families": {"lr": {"status": "complete"}, "hgb": {"status": "incomplete"}, "xgb": {"status": "complete"}}}
    assert pick_donor(cv, selection, cfg)["candidate_id"] == "lr-01"                                                 # hgb incomplete (0.90) KHONG duoc lam donor
    tie = {"candidates": [row("lr-00", "lr", 0, 0.5), row("hgb-00", "hgb", 6, 0.5), row("xgb-00", "xgb", 14, 0.5)]}
    assert pick_donor(tie, {"families": {f: {"status": "complete"} for f in ("lr", "hgb", "xgb")}}, cfg)["candidate_id"] == "lr-00"      # hoa MCC => ho don gian
    assert pick_donor(cv, {"families": {f: {"status": "incomplete"} for f in ("lr", "hgb", "xgb")}}, cfg) is None


def test_routed_with_no_base_model_is_its_own_member_not_a_c0_alias():
    members, c0 = alias_groups({"persistence": {"model": None, "routed": False}, "routed_X": {"model": None, "routed": True}, "champion_A": {"model": "m", "routed": False}})
    assert c0 == ["persistence"] and "C2:routed_X" in members
