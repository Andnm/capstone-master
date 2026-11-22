"""T01, T06/T28, T07/T25, T09/T26, T10, T23(spy fit), T30, T32, T33 - pipeline mot horizon voi estimator gia va HGB that tren du lieu tong hop."""
import numpy as np
import pandas as pd
import pytest

import wl_training.pipeline as pl
from synth import cfg_small, hcfg_small, make_inputs, spy_factory
from wl_training.common import WLBudgetExceeded, WLFailed, WLReproducibilityFailed
from wl_training.fitting import FitLedger, make_estimator_factory
from wl_training.folds import eligible_masks, fold_table, make_folds, pooled_eligible_mask
from wl_training.ids import map_by_id


def _run(mode="weight_aware", inp=None, hcfg=None, cfg=None, ledger=None, frozen=None, enforce=False):
    inp = inp or make_inputs()
    cfg = cfg or cfg_small()
    ledger = ledger or FitLedger({1: 19, 3: 14})
    factory, log = spy_factory(mode)
    res = pl.run_horizon(inp, hcfg or hcfg_small(), cfg, ledger, factory, enforce_expected=enforce, frozen=frozen)
    return res, log, ledger


def test_T23_spy_fit_calls_alpha1_none_weighted_vector_and_explicit_ones():
    res, log, ledger = _run("weight_aware")
    cv_records = [r for r in ledger.records if r["kind"].startswith("cv_fold")]
    by_arm = {}
    for rec, call in zip(ledger.records, log):
        by_arm.setdefault((rec["arm"], rec["kind"].startswith("cv")), []).append(call)
    assert all(not c["kwarg_passed"] for c in by_arm[("alpha1", True)])                                 # alpha=1 CV: khong truyen sample_weight (None)
    for arm in ("alpha2", "alpha4", "alpha8"):
        for c in by_arm[(arm, True)]:
            sw = c["sample_weight"]
            assert c["kwarg_passed"] and sw.min() != sw.max() and sw.mean() == pytest.approx(1.0)         # vector chuan hoa theo trung binh fit
    for c in by_arm[("ones", True)] + by_arm[("ones", False)]:
        assert c["kwarg_passed"] and np.all(c["sample_weight"] == 1.0)                                   # ones TUONG MINH, khong qua canonicalizer
    assert len(cv_records) == 5 * 3 and {r["sample_weight_passed"] for r in cv_records} == {"None", "vector", "ones_vector"}


def test_T33_budget_winner_not_one_is_19_and_class_c2_with_weight_aware():
    res, log, ledger = _run("weight_aware")
    assert res["winner_alpha"] == 2.0 and res["verdict"]["class"] == "C2"
    assert ledger.count(1) == 19 == res["fits_used"]
    full = [r for r in ledger.records if r["kind"] in ("full_train", "determinism_probe")]
    assert sorted((r["arm"], r["kind"]) for r in full) == [("alpha1", "determinism_probe"), ("alpha1", "full_train"), ("alpha2", "full_train"), ("ones", "full_train")]
    assert res["stage1"]["eligible_alphas"] == [2.0, 4.0, 8.0] and res["stage1"]["tie_group"] == [2.0, 4.0, 8.0]


def test_T33_budget_winner_one_is_18_and_c0_oof():
    res, log, ledger = _run("ignore")
    assert res["winner_alpha"] == 1.0 and res["verdict"]["class"] == "C0-OOF" and ledger.count(1) == 18
    assert res["validation"]["stage2"] is None                                                 # khong giai doan 2, khong refit alpha>1
    assert not any(r["arm"] in ("alpha2", "alpha4", "alpha8") and r["kind"] == "full_train" for r in ledger.records)
    assert res["validation"]["summary_by_arm"]["alpha1"]["policy"]["n"] == len(make_inputs().val)        # validation van duoc doc/cham cho baseline/ones/probe


def test_T33_ledger_rejects_over_budget():
    with pytest.raises(WLBudgetExceeded):
        _run("weight_aware", ledger=FitLedger({1: 5}))


def test_T25_weights_fold_local_and_only_from_fit_rows(monkeypatch):
    calls = []
    real = pl.compute_event_weights

    def spy(y_fit, cur_fit, alpha, threshold=0.02):
        calls.append((np.asarray(y_fit).copy(), np.asarray(cur_fit).copy(), alpha))
        return real(y_fit, cur_fit, alpha, threshold)

    monkeypatch.setattr(pl, "compute_event_weights", spy)
    inp = make_inputs()
    _run("weight_aware", inp=inp)
    folds = make_folds(inp.train, 1, cfg_small())
    y_tr, cur_tr = inp.train["y_true"].to_numpy(float), inp.train["current_price"].to_numpy(float)
    cv_calls = calls[: 4 * len(folds)]
    for k, (fit_idx, score_idx) in enumerate(folds):
        for j in range(4):
            y_fit, cur_fit, _ = cv_calls[k * 4 + j]
            assert np.array_equal(y_fit, y_tr[fit_idx]) and np.array_equal(cur_fit, cur_tr[fit_idx])        # CHI hang fit cua dung fold
            assert len(y_fit) == len(fit_idx) and not set(fit_idx) & set(score_idx)
    full = calls[4 * len(folds):]
    assert full and all(len(c[0]) == len(y_tr) for c in full)                                                 # fit toan-train: trung binh tren toan train


def test_T26_T09_eligible_excludes_hotel_absent_from_fit_part():
    inp = make_inputs()
    tr = inp.train
    last_days = sorted(set(tr["vn_observation_date"]))[-3:]
    late = tr[tr["vn_observation_date"].isin(last_days)].iloc[:2].copy()
    late["hotel_id"] = "hotel-late"
    tr2 = pd.concat([tr[~tr.index.isin(late.index)], late]).sort_values(["vn_observation_date", "hotel_id"], kind="mergesort").reset_index(drop=True)
    folds = make_folds(tr2, 1, cfg_small())
    masks = eligible_masks(tr2, folds)
    table = fold_table(tr2, folds, masks)
    assert sum(t["n_score_all"] for t in table) - sum(t["n_score_eligible"] for t in table) == 2          # hotel-late chi co trong khoi cham cuoi
    elig, fold_id = pooled_eligible_mask(len(tr2), folds, masks)
    assert elig.sum() == sum(t["n_score_eligible"] for t in table)
    # purge CHAT (GPT file 08 R5): max(ngay fit) + h ngay lich < min(ngay cham) cho moi fold; oracle doc lap nam o test_r3_r4_r5_units.py (co kiem do nhay voi gap=0)
    dates = pd.to_datetime(tr2["vn_observation_date"]).to_numpy()
    for fit_idx, score_idx in folds:
        assert dates[fit_idx].max() + np.timedelta64(1, "D") < dates[score_idx].min()


def test_T10_policy_masking_and_shared_eligible_set():
    res, _, _ = _run("weight_aware")
    cold_share = (make_inputs().val["inference_mode"] == "cold_start").mean()
    assert 0.0 < cold_share < 1.0
    val = res["validation"]["summary_by_arm"]["winner"]
    pure, pol = val["pure"], val["policy"]
    assert pure["n"] == pol["n"] and pure["mae_all"] != pol["mae_all"]                  # routing doi du bao (cold -> persistence) nhung CUNG tap hang
    n_pol = {k: v["policy"]["n"] for k, v in res["stage1"]["summary_by_arm"].items()}
    assert len(set(n_pol.values())) == 1 and set(n_pol.values()) == {res["oof_eligible"]}                    # moi nhanh cham tren dung mot tap eligible chung


def test_unknown_inference_mode_fails():
    inp = make_inputs()
    inp.train.loc[inp.train.index[0], "inference_mode"] = "mystery"
    with pytest.raises(WLFailed):
        _run("weight_aware", inp=inp)


def test_T32_probe_nondeterminism_fails_reproducibility_not_a_class():
    with pytest.raises(WLReproducibilityFailed):
        _run("noisy")


def test_T28_failed_arm_fails_whole_horizon_and_records_attempt():
    inp, ledger = make_inputs(), FitLedger({1: 19})
    state = {"n": 0}
    from synth import FakeEstimator

    log, counter = [], [0]

    def factory():
        est = FakeEstimator("weight_aware", log, counter)
        real_fit = est.fit

        def fit(X, z, sample_weight=None):
            state["n"] += 1
            if state["n"] == 4:
                raise RuntimeError("boom")
            return real_fit(X, z, sample_weight)

        est.fit = fit
        return est

    with pytest.raises(WLFailed):
        pl.run_horizon(inp, hcfg_small(), cfg_small(), ledger, factory, enforce_expected=False)
    assert [r["status"] for r in ledger.records].count("failed") == 1 and ledger.records[-1]["status"] == "failed"       # khong bo qua nhanh, khong subset


def test_expected_oracle_mismatch_fails():
    hcfg = hcfg_small()
    hcfg["expected"] = {"train_rows": 1, "validation_all": 1, "validation_primary": 1, "oof_eligible": 1, "folds": [[1, 1, 1], [1, 1, 1], [1, 1, 1]]}
    with pytest.raises(WLFailed):
        _run("weight_aware", hcfg=hcfg, enforce=True)


def _frozen_from(inp, perturb=None, drop=False, tamper_current=False):
    va = inp.val
    cur = va["current_price"].to_numpy(float).copy()
    df = pd.DataFrame({"current_price": cur, "y_true": va["y_true"].to_numpy(float), "pred_pure": cur.copy(), "pred_routed": cur.copy()})
    if perturb:
        df["pred_pure"] = df["pred_pure"] + perturb
    if tamper_current:
        df["current_price"] = df["current_price"] + 1.0
    ids = va["row_id"].to_numpy(dtype=object).copy()
    df = df.iloc[::-1].reset_index(drop=True)                      # dao thu tu: cau noi phai theo ID, khong theo thu tu
    ids = ids[::-1].copy()
    if drop:
        df, ids = df.iloc[1:].reset_index(drop=True), ids[1:]
    return df, ids


def test_T30_replay_bridge_by_id_parity_and_mismatch_modes():
    inp = make_inputs()
    res, _, _ = _run("weight_aware", inp=inp, frozen=_frozen_from(inp))
    rep = res["validation"]["replay"]
    assert rep["n"] == len(inp.val) and rep["legacy_prediction_parity"] is True and rep["pure"]["max_abs_diff"] == 0.0
    res2, _, _ = _run("weight_aware", inp=inp, frozen=_frozen_from(inp, perturb=0.5))
    assert res2["validation"]["replay"]["legacy_prediction_parity"] is False                  # lech so hoc la chan doan, khong phai loi
    assert res2["validation"]["replay"]["pure"]["max_abs_diff"] == pytest.approx(0.5)
    with pytest.raises(WLFailed):
        _run("weight_aware", inp=inp, frozen=_frozen_from(inp, drop=True))                    # thieu hang => cau noi khong 1-1 => FAILED
    with pytest.raises(WLFailed):
        _run("weight_aware", inp=inp, frozen=_frozen_from(inp, tamper_current=True))          # current khac => FAILED (khong 'env drift' che)


def test_real_hgb_smoke_runs_and_probe_is_bitwise_equal():
    inp = make_inputs()
    factory = make_estimator_factory({"learning_rate": 0.1, "max_depth": 3, "max_iter": 8, "min_samples_leaf": 20},
                                     {"max_leaf_nodes": 31, "max_bins": 255, "l2_regularization": 0.0, "max_features": 1.0, "early_stopping": False, "warm_start": False,
                                      "categorical_features": None}, 20261008)
    ledger = FitLedger({1: 19})
    res = pl.run_horizon(inp, hcfg_small(), cfg_small(), ledger, factory, enforce_expected=False)
    assert res["reproducibility_probe"] == {"val_bitwise_equal": True, "train_bitwise_equal": True}
    assert res["verdict"]["class"] in {"C0-OOF", "C0-VAL", "C1", "C2"} and ledger.count(1) in (18, 19)
    tabs = res["_tables"]
    assert len(tabs["oof"]) == len(inp.train) and tabs["oof"]["eligible"].sum() == res["oof_eligible"] and len(tabs["validation"]) == len(inp.val)
    assert tabs["oof"]["row_id"].is_unique and map_by_id(tabs["validation"]["row_id"].to_numpy(dtype=object), inp.val["row_id"].to_numpy(dtype=object)).tolist() == list(range(len(inp.val)))


def test_T01_estimator_factory_kwargs_are_locked_hgb_l1():
    f = make_estimator_factory({"learning_rate": 0.1, "max_depth": 6, "max_iter": 100, "min_samples_leaf": 20}, {"max_leaf_nodes": 31, "max_bins": 255, "l2_regularization": 0.0, "max_features": 1.0,
                                                                                                                  "early_stopping": False, "warm_start": False, "categorical_features": None}, 20261008)
    k = f.kwargs
    assert k["loss"] == "absolute_error" and k["random_state"] == 20261008 and k["early_stopping"] is False and k["warm_start"] is False
    assert (k["learning_rate"], k["max_depth"], k["max_iter"], k["min_samples_leaf"]) == (0.1, 6, 100, 20)
    est = f()
    assert est.get_params()["loss"] == "absolute_error"
