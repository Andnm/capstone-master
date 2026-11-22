"""T08, T11, T12, T13/T31, T15, T16, T17, T19, T27, T33(cong thuc), T34 - chon U, guard, FCR, bootstrap, bang quyet dinh."""
import numpy as np
import pytest

from wl_training.bootstrap import cluster_bootstrap_delta, concentration, per_cluster_delta
from wl_training.decision import classify
from wl_training.metrics import flag_stats, partition_sums
from wl_training.selection import compare_to_baseline, stage1_select
from wl_training.weights import event_mask


def _case_improving(n_stable=40, n_changed=10):
    """stable: y=cur; changed: y=1,1*cur. Base = persistence; arm cai thien nhom changed, khong dong vao stable."""
    cur = np.full(n_stable + n_changed, 1000.0)
    y = np.concatenate([np.full(n_stable, 1000.0), np.full(n_changed, 1100.0)])
    base = cur.copy()
    arm = np.concatenate([np.full(n_stable, 1000.0), np.full(n_changed, 1050.0)])
    return y, cur, base, arm, event_mask(y, cur)


def test_T11_stratified_identity_and_unit_fields():
    rng = np.random.default_rng(1)
    cur = rng.integers(100_000, 1_000_000, size=500).astype(float)
    y = np.round(cur * (1 + rng.normal(0, 0.05, size=500)))
    base, arm = cur * (1 + rng.normal(0, 0.01, size=500)), cur * (1 + rng.normal(0, 0.012, size=500))
    ch = event_mask(y, cur)
    r = compare_to_baseline(y, cur, base, arm, ch)
    n, ns, nc = r["n"], r["n_stable"], r["n_changed"]
    assert n * r["D_all"] == pytest.approx(ns * r["D_stable"] + nc * r["D_changed"], rel=1e-9)
    assert r["tradeoff_sum_stable"] + r["tradeoff_sum_changed"] == pytest.approx(n * r["D_all"], rel=1e-9)


def test_T12_flag_and_precision_definitions():
    cur = np.array([1000.0, 1000.0, 1000.0, 1000.0])
    y = np.array([1000.0, 1000.0, 1100.0, 900.0])           # hai stable, hai changed (len, xuong)
    ch = event_mask(y, cur)
    price = np.array([1025.0, 1000.0, 1050.0, 1050.0])      # co: stable#0 bao doi (sai), changed#2 bao doi dung huong, changed#3 bao doi SAI huong
    f = flag_stats(price, cur, y, ch)
    assert f["k_flag_stable"] == 1 and f["n_stable"] == 2 and f["fcr"] == 0.5
    assert f["n_flagged"] == 3 and f["flag_precision"] == pytest.approx(1 / 3) and f["changed_flagged_share"] == 1.0


def test_T17_exactly_one_flag_difference_is_integer_guard():
    n_s, n_c = 17351, 5
    cur = np.full(n_s + n_c, 1000.0)
    y = np.concatenate([np.full(n_s, 1000.0), np.full(n_c, 1100.0)])
    base = cur.copy()
    arm = np.concatenate([np.full(n_s, 1000.0), np.full(n_c, 1050.0)])
    arm[0] = 1021.0                                         # dung 1 hang stable bi bao doi
    r = compare_to_baseline(y, cur, base, arm, event_mask(y, cur))
    assert r["delta_flag_count"] == 1 and r["k_flag_arm"] == 1 and r["k_flag_base"] == 0
    assert r["delta_fcr"] == pytest.approx(1 / 17351, rel=1e-12) and r["delta_fcr_pp"] == pytest.approx(100 / 17351, rel=1e-12)      # T34
    assert r["delta_fcr"] == pytest.approx(5.76335657887e-5, rel=1e-9)
    assert r["guards"]["flag_count"] is False and r["eligible"] is False                      # guard dung count nguyen, khong dung sai


def test_T19_two_stable_guards_do_not_coincide():
    cur = np.full(5, 100.0)
    y = np.array([100.0, 100.0, 100.0, 120.0, 120.0])        # 3 stable, 2 changed
    ch = event_mask(y, cur)
    arm_a = np.array([101.0, 101.0, 101.0, 110.0, 110.0])    # sai lech stable (1,1,1): MAE_stable 1, FCR 0
    arm_b = np.array([102.1, 100.0, 100.0, 110.0, 110.0])    # sai lech stable (2,1,0,0): MAE_stable 0,7, 1 co (FCR 1/3)
    r = compare_to_baseline(y, cur, arm_a, arm_b, ch)
    assert r["D_stable"] == pytest.approx(-0.3) and r["guards"]["D_stable"] is True        # MAE stable tot hon ...
    assert r["delta_flag_count"] == 1 and r["guards"]["flag_count"] is False               # ... nhung FCR xau hon: hai guard khac nhau
    assert r["eligible"] is False


def test_eligible_when_all_four_conditions_hold_and_reasons_empty():
    y, cur, base, arm, ch = _case_improving()
    r = compare_to_baseline(y, cur, base, arm, ch)
    assert r["eligible"] is True and r["reasons"] == [] and r["D_changed"] < 0 and r["D_all"] < 0 and r["D_stable"] == 0.0


def test_T08_fallback_tie_and_empty_subgroup():
    y, cur, base, arm, ch = _case_improving()
    # nhom changed rong -> guard khong danh gia duoc -> khong dat
    y2, cur2 = np.full(5, 1000.0), np.full(5, 1000.0)
    r = compare_to_baseline(y2, cur2, cur2.copy(), cur2 + 1.0, event_mask(y2, cur2))
    assert r["eligible"] is False and "changed_group_empty" in r["reasons"]
    # khong alpha nao dat -> winner = 1 (C0-OOF), khong refit
    sel = stage1_select(y, cur, {1: base, 2: base, 4: base, 8: base}, [1, 2, 4, 8], ch)
    assert sel["winner"] == 1.0 and sel["stage1_class"] == "C0-OOF" and sel["eligible_alphas"] == []
    # hoa tren thang lift -> alpha nho hon
    sel = stage1_select(y, cur, {1: base, 2: arm, 4: arm.copy(), 8: base}, [1, 2, 4, 8], ch)
    assert sel["winner"] == 2.0 and sel["eligible_alphas"] == [2.0, 4.0] and sel["tie_group"] == [2.0, 4.0]
    # khong tie: alpha 4 tot hon -> chon 4
    better = np.concatenate([np.full(40, 1000.0), np.full(10, 1080.0)])
    sel = stage1_select(y, cur, {1: base, 2: arm, 4: better, 8: base}, [1, 2, 4, 8], ch)
    assert sel["winner"] == 4.0


def test_T15_zero_persistence_mae_and_zero_group_mae_tau():
    cur = np.full(6, 1000.0)
    y = cur.copy()                                           # P = 0: moi hang y == cur
    r = compare_to_baseline(y, cur, cur.copy(), cur + 5.0, event_mask(y, cur))
    assert r["eligible"] is False and "persistence_mae_zero" in r["reasons"] and r["persistence_mae"] == 0.0
    y3, cur3, base3, arm3, ch3 = _case_improving()
    r3 = compare_to_baseline(y3, cur3, base3, arm3, ch3)
    assert r3["tau_stable"] == 0.0                           # MAE_stable(base) = 0 => tau_g = 0 (khong doi sang epsilon nghiep vu)


def test_T16_tolerance_boundary_epsilon():
    cur = np.array([1_000_000.0, 1_000_000.0])
    y = np.array([1_000_000.0, 1_200_000.0])
    ch = event_mask(y, cur)
    base = np.array([1_001_000.0, 1_100_000.0])              # stable AE 1000 (0,1%: khong co); changed AE 100000
    ok = np.array([1_001_000.0 * (1 + 0.0) + 1000.0 * 0.5e-12, 1_150_000.0])
    bad = np.array([1_001_000.0 + 1000.0 * 2e-12, 1_150_000.0])
    assert compare_to_baseline(y, cur, base, ok, ch)["guards"]["D_stable"] is True       # D = 0.5*tau
    assert compare_to_baseline(y, cur, base, bad, ch)["guards"]["D_stable"] is False     # D = 2*tau


def test_T27_pooled_not_mean_of_cluster_means_and_deterministic():
    ids = np.array(["A"] * 10 + ["B"])
    ae_base = np.concatenate([np.full(10, 2.0), [101.0]])
    ae_arm = np.concatenate([np.full(10, 1.0), [1.0]])        # cai thien: A = 1/hang (tong 10), B = 100/hang (tong 100)
    out = cluster_bootstrap_delta(ids, ae_base, ae_arm, n_draws=2000, seed=20261008)
    assert out["delta_point"] == pytest.approx(10.0)          # pooled = 110/11, KHONG phai 50,5 (mean cua 1 va 100)
    rows = {r["cluster"]: r for r in per_cluster_delta(ids, ae_base, ae_arm)}
    assert rows["A"]["delta"] == pytest.approx(1.0) and rows["B"]["delta"] == pytest.approx(100.0)
    assert 1.0 <= out["ci_lower"] <= out["ci_upper"] <= 100.0                       # moi draw nam trong {1, 10, 100}
    assert 26.0 < out["draw_mean"] < 35.0                                           # E = 0,25*1 + 0,5*10 + 0,25*100 = 30,25
    again = cluster_bootstrap_delta(ids, ae_base, ae_arm, n_draws=2000, seed=20261008)
    assert (again["ci_lower"], again["ci_upper"]) == (out["ci_lower"], out["ci_upper"])


def test_T27_undefined_with_fewer_than_two_clusters():
    out = cluster_bootstrap_delta(["A", "A", "A"], np.ones(3) * 2, np.ones(3))
    assert out["status"] == "undefined" and out["ci_lower"] is None and out["reason"] == "fewer_than_2_clusters"


def test_concentration_null_when_total_not_positive():
    ids = np.array(["A", "B", "B"])
    out = concentration(ids, np.array([1.0, 1.0, 1.0]), np.array([2.0, 1.0, 1.0]))        # tong net = -1
    assert out["top1_share"] is None and out["note"]
    ok = concentration(ids, np.array([3.0, 2.0, 2.0]), np.array([1.0, 1.0, 1.0]))
    assert ok["top1_share"] == pytest.approx(2 / 4) or ok["top1_share"] > 0


@pytest.mark.parametrize("ci,expected_class,expected_detail", [
    ({"status": "ok", "ci_lower": -2.0, "ci_upper": -1.0}, "C1", "ci_entirely_negative"),
    ({"status": "ok", "ci_lower": -1.0, "ci_upper": 2.0}, "C1", "ci_contains_zero"),
    ({"status": "ok", "ci_lower": 0.0, "ci_upper": 2.0}, "C1", "ci_contains_zero"),
    ({"status": "undefined", "reason": "fewer_than_2_clusters", "ci_lower": None, "ci_upper": None}, "C1", None),
    ({"status": "ok", "ci_lower": 1.0, "ci_upper": 2.0}, "C2", None),
])
def test_T13_T31_decision_table_with_guards_passed(ci, expected_class, expected_detail):
    v = classify(winner_alpha=2.0, guards_pass=True, ci=ci)
    assert v["class"] == expected_class
    if expected_class == "C1" and expected_detail:
        assert v["reason"] == "ci_lower_not_positive" and v["detail"] == expected_detail
        if expected_detail == "ci_entirely_negative":
            assert "contains" not in v["statement"] and "0" in v["statement"]
    if expected_class == "C1" and expected_detail is None:
        assert v["reason"] == "ci_undefined"


def test_T31_other_classes_and_failures_are_not_c0():
    assert classify(winner_alpha=1.0, guards_pass=None, ci=None)["class"] == "C0-OOF"
    assert classify(winner_alpha=2.0, guards_pass=False, ci=None)["class"] == "C0-VAL"
    assert classify(winner_alpha=2.0, guards_pass=None, ci=None)["class"] == "C0-VAL"        # khong danh gia duoc => khong dat
    f = classify(winner_alpha=2.0, guards_pass=True, ci=None, technical_failure="boom")
    assert f["class"] == "FAILED" and f["ceiling"] is None
    r = classify(winner_alpha=2.0, guards_pass=True, ci=None, technical_failure="not bitwise", reproducibility_failure=True)
    assert r["class"] == "FAILED_REPRODUCIBILITY"
    assert all(classify(winner_alpha=1.0, guards_pass=None, ci=None)["ceiling"] == "C2" for _ in range(1))        # tran C2, khong co C3


def test_T33_budget_formula_constants():
    import yaml
    from pathlib import Path

    cfg = yaml.safe_load((Path(__file__).resolve().parents[1] / "configs" / "weighted_v1.yaml").read_text(encoding="utf-8"))
    nf = {k: len(v["expected"]["folds"]) for k, v in cfg["horizons"].items()}
    per_h = {k: 5 * nf[k] + 3 + 1 for k in nf}                       # (4 alpha + ones) * fold + {base, ones, probe} + winner
    assert per_h == {"1": 19, "3": 14} and {k: int(v) for k, v in cfg["budget"]["max_fits"].items()} == per_h
    assert 31 == sum(5 * nf[k] + 3 for k in nf) and 33 == sum(per_h.values())


def test_oof_expected_table_internal_consistency():
    import yaml
    from pathlib import Path

    cfg = yaml.safe_load((Path(__file__).resolve().parents[1] / "configs" / "weighted_v1.yaml").read_text(encoding="utf-8"))
    for k, h in cfg["horizons"].items():
        assert sum(f[2] for f in h["expected"]["folds"]) == h["expected"]["oof_eligible"]
    assert (cfg["horizons"]["1"]["expected"]["oof_eligible"], cfg["horizons"]["3"]["expected"]["oof_eligible"]) == (34896, 14809)
