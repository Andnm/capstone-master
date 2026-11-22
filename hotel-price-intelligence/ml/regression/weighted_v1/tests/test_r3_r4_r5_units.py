"""Test don vi cho cac sua cua GPT file 08: R3 (MAE log-ratio, macro-F1 huong, validate CI), R4 (run-id, horizon, ID thieu, JSON khong NaN), R5 (oracle purge chat, T33)."""
import math

import numpy as np
import pandas as pd
import pytest

from synth import cfg_small, make_inputs
from training.cv import PurgedExpandingWindowSplit
from wl_training.bootstrap import cluster_bootstrap_delta, validate_ci
from wl_training.common import WLFailed, WLInvalidInput, validate_horizon_keys, validate_run_id
from wl_training.folds import make_folds
from wl_training.ids import build_row_ids
from wl_training.metrics import arm_summary, direction_labels, macro_f1_fixed3
from wl_training.runner import RunTransaction
from wl_training.weights import event_mask


# ---------------------------------------------------------------------------------------------- R3: chi so dang ky co oracle tay

def test_R3_macro_f1_fixed_three_classes_hand_oracle():
    true = np.array([1, 1, 0, 0, -1, -1])
    pred = np.array([1, 0, 0, 0, -1, 1])
    out = macro_f1_fixed3(true, pred)
    pc = out["per_class"]
    assert (pc["up"]["tp"], pc["up"]["fp"], pc["up"]["fn"]) == (1, 1, 1) and pc["up"]["f1"] == pytest.approx(0.5)
    assert (pc["stable"]["tp"], pc["stable"]["fp"], pc["stable"]["fn"]) == (2, 1, 0) and pc["stable"]["f1"] == pytest.approx(0.8)
    assert (pc["down"]["tp"], pc["down"]["fp"], pc["down"]["fn"]) == (1, 0, 1) and pc["down"]["f1"] == pytest.approx(2 / 3)
    assert out["macro_f1"] == pytest.approx((0.5 + 0.8 + 2 / 3) / 3) and out["zero_division"] == 0


def test_R3_macro_f1_absent_classes_count_as_zero_not_skipped():
    out = macro_f1_fixed3(np.array([0, 0, 0]), np.array([0, 0, 0]))
    assert out["per_class"]["stable"]["f1"] == 1.0 and out["per_class"]["up"]["f1"] == 0.0 and out["per_class"]["down"]["f1"] == 0.0
    assert out["macro_f1"] == pytest.approx(1 / 3)                              # ba lop co dinh, zero_division = 0 (khong chia cho so lop xuat hien)


def test_R3_direction_labels_use_exact_strict_changed():
    y = np.array([1020.0, 1021.0, 980.0, 979.0, 1000.0])
    cur = np.full(5, 1000.0)
    assert direction_labels(y, cur).tolist() == [0, 1, 0, -1, 0]                # +-2,0% dung bien la stable; vuot 1 don vi moi la up/down


def test_R3_mae_log_ratio_and_direction_inside_arm_summary_hand_oracle():
    y = np.array([1100.0, 900.0])
    cur = np.array([1000.0, 1000.0])
    z_pred = np.array([0.0, 0.05])
    price = cur * np.exp(z_pred)
    s = arm_summary(y, cur, price, event_mask(y, cur), z_pred=z_pred)
    expected = (abs(0.0 - math.log(1.1)) + abs(0.05 - math.log(0.9))) / 2
    assert s["mae_log_ratio"] == pytest.approx(expected, rel=1e-12) and s["persistence_mae_log_ratio"] == pytest.approx((math.log(1.1) + abs(math.log(0.9))) / 2)
    # nhan that: [up, down]; du bao: row0 z=0 -> stable, row1 z=0.05 -> +5,1% -> up  => up: tp 0 fp 1 fn 1 ; down: tp 0 fn 1 ; stable: fp... macro tinh tay
    assert s["direction_macro_f1"]["per_class"]["up"]["fp"] == 1 and s["direction_macro_f1"]["per_class"]["down"]["fn"] == 1 and s["direction_macro_f1"]["macro_f1"] == 0.0
    assert s["acc20"] is not None and s["persistence_acc20"] is not None                       # Acc@20% giu mau so cu, luon kem persistence


def test_R4_validate_ci_rejects_nonfinite_and_inverted_not_converted_to_c1():
    validate_ci({"status": "ok", "ci_lower": -1.0, "ci_upper": 2.0, "delta_point": 0.5})                      # hop le
    validate_ci({"status": "undefined", "reason": "fewer_than_2_clusters", "ci_lower": None, "ci_upper": None})   # undefined hop le
    for bad in ({"status": "ok", "ci_lower": float("nan"), "ci_upper": 1.0, "delta_point": 0.1}, {"status": "ok", "ci_lower": 2.0, "ci_upper": 1.0, "delta_point": 0.1},
                {"status": "ok", "ci_lower": None, "ci_upper": 1.0, "delta_point": 0.1}, {"status": "ok", "ci_lower": 0.0, "ci_upper": 1.0, "delta_point": float("inf")}):
        with pytest.raises(WLFailed):
            validate_ci(bad)


def test_R4_bootstrap_nonfinite_input_is_technical_error():
    with pytest.raises(WLInvalidInput):
        cluster_bootstrap_delta(["A", "B"], np.array([1.0, np.nan]), np.array([1.0, 1.0]))


# ---------------------------------------------------------------------------------------------- R4: ranh gioi van hanh

@pytest.mark.parametrize("good", ["wl_dev_20261110", "r1", "A.b-c_1", "x" * 64])
def test_R4_run_id_accepts_single_component_names(good):
    assert validate_run_id(good) == good


@pytest.mark.parametrize("bad", ["../escaped", "a/b", "a\\b", "c:x", "", ".", "..", "x.", "CON", "con", "nul.txt", "COM1", "LPT9.log", "a b", "x" * 65, "-lead", ".hidden", None, 7])
def test_R4_run_id_rejects(bad):
    with pytest.raises(WLInvalidInput):
        validate_run_id(bad)


def test_R4_transaction_with_bad_run_id_creates_nothing(tmp_path):
    root = tmp_path / "root"
    with pytest.raises(WLInvalidInput):
        RunTransaction(root, "../escaped")
    assert not root.exists() and not (tmp_path / "escaped.tmp").exists()


def test_R4_horizon_keys_validation():
    assert validate_horizon_keys([" 1", "3 "], ["1", "3"]) == ["1", "3"]
    for bad in ([], [""], ["1", "1"], ["7"], ["1", ""], ["3", "3", "1"]):
        with pytest.raises(WLInvalidInput):
            validate_horizon_keys(bad, ["1", "3"])


def _grain_frame(**over):
    base = {"hotel_id": ["h1"], "checkin_date": ["2026-09-05"], "canonical_series_id": ["s1"], "vn_observation_date": ["2026-09-05"]}
    base.update(over)
    return pd.DataFrame(base)


@pytest.mark.parametrize("col,value", [("hotel_id", None), ("hotel_id", np.nan), ("hotel_id", ""), ("hotel_id", "   "), ("canonical_series_id", None), ("canonical_series_id", ""),
                                       ("checkin_date", None), ("vn_observation_date", pd.NaT)])
def test_R4_missing_or_empty_grain_value_rejected_before_str_conversion(col, value):
    with pytest.raises(WLInvalidInput):
        build_row_ids("a" * 64, 1, _grain_frame(**{col: [value]}))
    ok = build_row_ids("a" * 64, 1, _grain_frame())                                    # chuoi chu 'None' that duoc phep (khong phai thieu): khac nhau
    none_text = build_row_ids("a" * 64, 1, _grain_frame(hotel_id=["None"]))
    assert ok[0] != none_text[0]


def test_R4_json_output_refuses_nan_and_inf(tmp_path):
    tx = RunTransaction(tmp_path, "r1")
    for bad in (float("nan"), float("inf"), -float("inf")):
        with pytest.raises(WLFailed):
            tx.write_json(f"bad_{bad}.json", {"x": bad})
    tx.write_json("ok.json", {"x": None, "y": 1.5})                                    # undefined hop le la None kem ly do, khong phai NaN


# ---------------------------------------------------------------------------------------------- R5: oracle purge chat

def assert_purge(train: pd.DataFrame, folds, h: int) -> None:
    """Oracle DOC LAP chat: voi MOI fold, ngay quan sat lon nhat cua phan fit + h ngay LICH phai < ngay cham nho nhat (khong co nhanh OR yeu hon)."""
    dates = pd.to_datetime(train["vn_observation_date"]).to_numpy()
    for fit_idx, score_idx in folds:
        assert dates[fit_idx].max() + np.timedelta64(int(h), "D") < dates[score_idx].min(), f"purge h={h} bi vi pham"


@pytest.mark.parametrize("h", [1, 3])
def test_R5_purge_holds_for_calendar_days_h1_and_h3(h):
    inp = make_inputs(h=h)
    folds = make_folds(inp.train, h, cfg_small())
    assert len(folds) == (3 if h == 1 else 2)
    assert_purge(inp.train, folds, h)
    for fit_idx, score_idx in folds:
        assert not set(fit_idx) & set(score_idx)


@pytest.mark.parametrize("h", [1, 3])
def test_R5_oracle_is_sensitive_gap_zero_splitter_violates_it(h):
    inp = make_inputs(h=h)
    bad = [(np.asarray(f), np.asarray(s)) for f, s in PurgedExpandingWindowSplit(2, gap_days=0, min_train_days=14).split(inp.train["vn_observation_date"])]
    with pytest.raises(AssertionError):
        assert_purge(inp.train, bad, h)                                              # chung minh assertion bat duoc viec bo purge (GPT: monkeypatch gap=0 van qua test cu)
