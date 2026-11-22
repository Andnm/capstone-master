"""T26, T27, T32, T33, T34: bootstrap co dinh, quy tac hoa, cong claim ham toan phan."""
from __future__ import annotations

import numpy as np
import pytest

from dl_training import claims, metrics, selection
from dl_training.common import DLInvalid


# ---------------------------------------------------------------- bootstrap (T27, T34)
def _setup(seed=0, n=200, h=10):
    rng = np.random.default_rng(seed)
    clusters = np.array([f"h{int(i):02d}" for i in rng.integers(0, h, n)])
    a = np.abs(rng.normal(100, 30, n))
    b = np.abs(rng.normal(90, 30, n))
    return a, b, clusters


def test_T34_bootstrap_matches_manual_pooled_record_linear_percentile():
    a, b, clusters = _setup()
    ci = metrics.paired_delta_ci(a, b, clusters, draws=500, seed=20261122)
    uniq = sorted(set(clusters))
    codes = np.array([uniq.index(c) for c in clusters])
    H = len(uniq)
    idx = np.random.default_rng(20261122).integers(0, H, size=(500, H))
    sa, sb, cnt = (np.bincount(codes, weights=a, minlength=H), np.bincount(codes, weights=b, minlength=H), np.bincount(codes, minlength=H).astype(float))
    delta = sa[idx].sum(1) / cnt[idx].sum(1) - sb[idx].sum(1) / cnt[idx].sum(1)
    lo, hi = np.percentile(delta, [2.5, 97.5], method="linear")
    assert ci["ci_lower"] == pytest.approx(lo) and ci["ci_upper"] == pytest.approx(hi) and ci["observed"] == pytest.approx(a.mean() - b.mean())
    assert ci["n_clusters"] == H and not ci["undefined"] and ci["percentile_method"] == "linear"


def test_T34_bootstrap_is_pooled_record_not_mean_of_cluster_means():
    # cum khong can bang (9 hang cum a, 1 hang cum b): pooled = tong/dem, KHONG phai trung binh cac trung binh cum
    clusters = np.array(["a"] * 9 + ["b"])
    a = np.array([10.0] * 9 + [100.0])
    b = np.zeros(10)
    ci = metrics.paired_delta_ci(a, b, clusters, draws=50, seed=1)
    assert ci["observed"] == pytest.approx(19.0)                       # pooled MAE_a = (90+100)/10
    idx = metrics.make_draws(2, 50, 1)
    sa, cnt = np.array([90.0, 100.0]), np.array([9.0, 1.0])
    expect = sa[idx].sum(axis=1) / cnt[idx].sum(axis=1)                  # draw (a,a)=10, (b,b)=100, (a,b)=95/5=... tong/dem
    lo, hi = np.percentile(expect, [2.5, 97.5], method="linear")
    assert ci["ci_lower"] == pytest.approx(lo) and ci["ci_upper"] == pytest.approx(hi)
    mean_of_means = np.where(idx[:, 0] == idx[:, 1], np.where(idx[:, 0] == 0, 10.0, 100.0), 55.0)
    assert not np.allclose(expect, mean_of_means)


def test_T34_same_draws_for_paired_branches_and_row_order_invariance():
    a, b, clusters = _setup(1)
    d1 = metrics.make_draws(10, 100, 5)
    d2 = metrics.make_draws(10, 100, 5)
    assert np.array_equal(d1, d2) and d1.shape == (100, 10)
    ci1 = metrics.paired_delta_ci(a, b, clusters, draws=300, seed=7)
    perm = np.random.default_rng(3).permutation(len(a))
    ci2 = metrics.paired_delta_ci(a[perm], b[perm], clusters[perm], draws=300, seed=7)
    assert ci1["ci_lower"] == pytest.approx(ci2["ci_lower"]) and ci1["ci_upper"] == pytest.approx(ci2["ci_upper"])
    # hai nhanh paired cung draw: delta(ref=a, cand=b) = -delta(ref=b, cand=a)
    ci_rev = metrics.paired_delta_ci(b, a, clusters, draws=300, seed=7)
    assert ci_rev["ci_lower"] == pytest.approx(-ci1["ci_upper"]) and ci_rev["ci_upper"] == pytest.approx(-ci1["ci_lower"])


def test_T27_fewer_than_two_clusters_undefined_and_shape_errors():
    a = np.array([1.0, 2.0, 3.0])
    ci = metrics.paired_delta_ci(a, a * 0.5, np.array(["x", "x", "x"]), draws=10, seed=1)
    assert ci["undefined"] and ci["ci_lower"] is None and ci["n_clusters"] == 1
    with pytest.raises(DLInvalid):
        metrics.paired_delta_ci(a, a[:2], np.array(["x", "y", "z"]), draws=10, seed=1)
    with pytest.raises(DLInvalid):
        metrics.paired_delta_ci(np.array([]), np.array([]), np.array([]), draws=10, seed=1)


def test_T27_lift_ci_counts_zero_denominator_draws_not_dropping_silently():
    clusters = np.array(["a", "a", "b", "b", "c", "c"])
    err_pers = np.array([0.0, 0.0, 0.0, 0.0, 10.0, 10.0])               # hotel a, b: persistence hoan hao
    err_model = np.array([1.0, 1.0, 1.0, 1.0, 2.0, 2.0])
    out = metrics.lift_ci(err_pers, err_model, clusters, draws=400, seed=11)
    idx = metrics.make_draws(3, 400, 11)
    expect_bad = int(((idx == 2).sum(axis=1) == 0).sum())                 # draw khong lay cum c => MAE_pers = 0
    assert out["undefined_bootstrap_denominators"] == expect_bad and expect_bad > 0
    assert out["observed"] == pytest.approx(1 - err_model.mean() / err_pers.mean())


def test_summary_metrics_strata_fcr_concentration_and_modes():
    rng = np.random.default_rng(0)
    n = 300
    cur = rng.integers(500, 3000, n) * 1000.0
    y = np.where(rng.random(n) < 0.25, cur * rng.choice([0.9, 1.1, 1.3], n), cur)
    pred = np.where(rng.random(n) < 0.2, cur * 1.05, cur)
    hotels = np.array([f"h{i % 12}" for i in range(n)])
    modes = np.where(np.arange(n) % 3 == 0, "cold_start", "history_enriched")
    s = metrics.summary_metrics(pred, y, cur, hotels, modes)
    assert s["n"] == n and s["lift"] is not None and set(s["by_inference_mode"]) == {"cold_start", "history_enriched"}
    assert s["strata"]["all"]["n"] == n and s["strata"]["exact_unchanged"]["n"] == int((y == cur).sum())
    assert s["fcr"]["stable_rows"] > 0 and 0 <= s["fcr"]["fraction"] <= 1
    c = s["concentration"]
    assert c["n_hotels"] == 12 and "top1_share_of_net" in c and "lift_without_top5" in c
    assert metrics.lift(5.0, 0.0) is None and metrics.lift(5.0, 10.0) == 0.5
    with pytest.raises(DLInvalid):
        metrics.mae(np.array([1.0]), np.array([1.0, 2.0]))


# ---------------------------------------------------------------- selection (T32)
def C(cid, order, n_params, mae):
    return {"id": cid, "order": order, "n_params": n_params, "mae": mae, "family": cid.split("-")[0]}


def test_T32_tie_is_against_global_best_not_pairwise_chain():
    P, atol = 100000.0, 1e-12
    best = 40000.0
    cands = [C("a-1", 0, 900, best), C("b-1", 1, 500, best + 0.6e-12 * P), C("c-1", 2, 100, best + 1.2e-12 * P)]
    r = selection.select_best(cands, P, atol)
    assert r["mode"] == "lift"
    assert set(r["tie_group"]) == {"a-1", "b-1"}                                      # c khong hoa voi best (1.2e-12 > 1e-12) dù hoa voi b
    assert r["winner"] == "b-1"                                                       # it tham so hon trong nhom hoa
    # hoa hoan toan va cung tham so => ID/thu tu nho hon thang
    r2 = selection.select_best([C("x-2", 3, 10, 5.0), C("x-1", 1, 10, 5.0)], 10.0, atol)
    assert r2["winner"] == "x-1"


def test_T32_persistence_mae_zero_uses_mae_exact_without_division():
    r = selection.select_best([C("a", 0, 10, 5.0), C("b", 1, 5, 5.000000000001), C("c", 2, 7, 5.0)], 0.0, 1e-12)
    assert r["mode"] == "mae_exact" and r["best_lift"] is None and r["tie_group"] == ["c", "a"] and r["winner"] == "c"
    assert all(v is None for v in r["lifts"].values())
    with pytest.raises(DLInvalid):
        selection.select_best([C("a", 0, 10, float("nan"))], 10.0, 1e-12)
    with pytest.raises(DLInvalid):
        selection.select_best([], 10.0, 1e-12)


def test_finalists_and_nominees_by_family_and_sequence_scope():
    scores = [C("mlp_static-S-e30", 0, 100, 50.0), C("mlp_static-L-e30", 1, 200, 45.0), C("mlp_flat-S-e30", 2, 300, 44.0), C("lstm-S-e30", 3, 400, 43.0), C("lstm-L-e30", 4, 500, 44.0),
              C("transformer-S-e30", 5, 600, 46.0)]
    for s in scores:
        s["family"] = s["id"].split("-")[0] if not s["id"].startswith("mlp") else "_".join(s["id"].split("-")[0].split("_")[:2])
    fin = selection.family_finalists(scores, 100.0, 1e-12)
    assert fin["mlp_static"]["candidate"] == "mlp_static-L-e30" and fin["lstm"]["candidate"] == "lstm-S-e30"
    nom = selection.nominee(fin, scores, 100.0, 1e-12)
    seq = selection.nominee(fin, scores, 100.0, 1e-12, families=selection.SEQUENCE_FAMILIES)
    assert nom["candidate"] == "lstm-S-e30" and seq["candidate"] == "lstm-S-e30"
    # neu MLP la tot nhat thi nominee toan cuc la MLP nhung sequence_nominee van la ung vien chuoi
    scores2 = [dict(s, mae=(40.0 if s["id"] == "mlp_flat-S-e30" else s["mae"])) for s in scores]
    fin2 = selection.family_finalists(scores2, 100.0, 1e-12)
    assert selection.nominee(fin2, scores2, 100.0, 1e-12)["candidate"] == "mlp_flat-S-e30"
    assert selection.nominee(fin2, scores2, 100.0, 1e-12, families=selection.SEQUENCE_FAMILIES)["candidate"] == "lstm-S-e30"


# ---------------------------------------------------------------- claims (T26, T33)
def CI(observed, lo, hi):
    return {"observed": observed, "ci_lower": lo, "ci_upper": hi, "undefined": lo is None}


def gate(**over):
    base = dict(mae_nn=90.0, mae_hgb=100.0, mae_pers=120.0, delta_pers_ci=CI(30.0, 5.0, 50.0), delta_hgb_ci=CI(10.0, 2.0, 18.0), seed_maes=[91.0, 90.0, 92.0], run_ok=True)
    base.update(over)
    return claims.validation_gate(**base)


def test_T26_claim_function_is_total_with_precedence_and_reason_codes():
    assert claims.classify_validation(tech_status="TECH_FAIL", gate=gate())["class"] == "TECH_FAIL"
    assert claims.classify_validation(tech_status="INCOMPLETE", gate=None)["class"] == "INCOMPLETE"
    assert claims.classify_validation(tech_status="weird", gate=None)["class"] == "INCOMPLETE"
    assert claims.classify_validation(tech_status="ok", gate=gate(run_ok=False))["class"] == "TECH_FAIL"
    # C0: khong hon persistence phan biet duoc
    for ci, reason in ((CI(-1.0, -5.0, 3.0), "point_not_positive"), (CI(2.0, -1.0, 5.0), "ci_lower_not_positive"), (CI(2.0, None, None), "undefined_support")):
        c0 = claims.classify_validation(tech_status="ok", gate=gate(delta_pers_ci=ci))
        assert c0["class"] == "C0" and reason in c0["reasons"]
    # validation_gate_met (pending_test)
    ok = claims.classify_validation(tech_status="ok", gate=gate())
    assert ok == {"class": "validation_gate_met", "stage": "pending_test", "reasons": []}
    # C1 voi tung ma ly do
    cases = [({"mae_nn": 100.0}, "no_point_gain_vs_hgb"), ({"mae_nn": 99.0}, "gain_below_margin"), ({"delta_hgb_ci": CI(2.0, -1.0, 5.0)}, "ci_lower_not_positive_contains0"),
             ({"delta_hgb_ci": CI(-4.0, -9.0, -1.0)}, "ci_entirely_negative"), ({"delta_hgb_ci": CI(1.0, None, None)}, "undefined_support"), ({"seed_maes": [91.0, 101.0, 92.0]}, "seed_instability"),
             ({"mae_hgb": 0.0}, "undefined_support")]
    for over, reason in cases:
        r = claims.classify_validation(tech_status="ok", gate=gate(**over))
        assert r["class"] == "C1" and reason in r["reasons"], (over, r)
    # nhieu ly do cung luc deu duoc liet ke day du
    many = claims.classify_validation(tech_status="ok", gate=gate(mae_nn=100.0, delta_hgb_ci=CI(-4.0, -9.0, -1.0), seed_maes=[101.0, 99.0, 100.0]))
    assert {"no_point_gain_vs_hgb", "ci_entirely_negative", "seed_instability"} <= set(many["reasons"])


def test_T26_after_test_c2_or_c1_test_guard_fail_and_other_classes_unchanged():
    met = claims.classify_validation(tech_status="ok", gate=gate())
    assert claims.finalize_after_test(met, 5.0)["class"] == "C2"
    f = claims.finalize_after_test(met, -5.0)
    assert f["class"] == "C1" and f["reasons"] == ["test_guard_fail"]
    assert claims.finalize_after_test(met, None)["class"] == "C1"
    assert claims.finalize_after_test(met, float("nan"))["class"] == "C1"
    c0 = claims.classify_validation(tech_status="ok", gate=gate(delta_pers_ci=CI(-1.0, -5.0, 3.0)))
    assert claims.finalize_after_test(c0, 99.0) == c0
    assert claims.trial_class()["class"] == "trial_only/not_evaluated"


def test_T33_margin_uses_unrounded_numbers_and_hgb_zero_not_evaluable():
    exact = gate(mae_nn=98000.0, mae_hgb=100000.0)
    assert exact["gates"]["G_margin"] and exact["gain_vs_hgb"] >= 0.02
    just_below = gate(mae_nn=98000.01, mae_hgb=100000.0)
    assert not just_below["gates"]["G_margin"] and "gain_below_margin" in just_below["hgb_reasons"]
    # so VND lam tron (1.196) KHONG la nguong cung: 59.823,18 * 0,02 = 1.196,46
    hgb = 59823.180906991
    assert gate(mae_nn=hgb - 1196.0, mae_hgb=hgb)["gates"]["G_margin"] is False           # 1.196 < 1.196,46
    assert gate(mae_nn=hgb - 1196.47, mae_hgb=hgb)["gates"]["G_margin"] is True
    zero = gate(mae_hgb=0.0)
    assert zero["gain_vs_hgb"] is None and not zero["gates"]["G_margin"] and "undefined_support" in zero["hgb_reasons"]
    assert gate(mae_hgb=float("nan"))["gain_vs_hgb"] is None
