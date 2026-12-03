"""Tich hop wx tren upstream hoi quy v4 THAT (khung tong hop): h14 FIXED (alpha=2 dang ky truoc, 3 fit, parity) va h7 CV (research, 14 fit), khoa theo giai doan, C0 khong mo nhan TEST,
parity lech => khong mo nhan, khong C3, poison validation/TEST khong doi TUNE-LOCK, upstream sai mode/nhanh/thieu hgb_pure => tu choi."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import wx_v1.runner_ext as rx
from reg_v4.data import LazyHorizonData
from reg_v4.locks import SplitAccess
from wl_v2.upstream import UpstreamError, UpstreamHorizon, open_upstream
from wx_v1.common import TEST_CLASSES
from wx_fixtures import FEATURES, cli, renv, synth_dir, wenv, _run_regression  # noqa: F401  (fixtures)


def _access(env, h, path=None):
    return SplitAccess(LazyHorizonData(Path(path or env["synth"] / "samples.parquet"), h, env["reg_cfg"]))


def _go(env, h, name, **kw):
    up = open_upstream(env["run"], h, env["h"](h), FEATURES)
    access = _access(env, h, kw.pop("path", None))
    rep = rx.run_horizon_wx(access, FEATURES, h, env["h"](h), env["reg_cfg"], up, env["tmp"] / name, **kw)
    return rep, access, up


def _force(monkeypatch, cls="C1", h7_winner=None):
    monkeypatch.setattr(rx, "classify", lambda **k: {"class": cls, "reason": "forced_for_plumbing_test", "ceiling": "C2"})
    if h7_winner is not None:
        real = rx.stage1_select
        monkeypatch.setattr(rx, "stage1_select", lambda *a, **k: {**real(*a, **k), "winner": float(h7_winner), "stage1_class": None, "eligible_alphas": [float(h7_winner)]})


# ------------------------------------------------------------------------------------------------------------------------------------ h14 FIXED
def test_h14_fixed_runs_three_fits_no_cv_no_probe_and_reproduces_upstream_hgb_pure(wenv):
    rep, access, _ = _go(wenv, 14, "w14")
    assert rep["status"] == "ok" and rep["wx"] == {"kind": "fixed", "alpha_fixed": 2.0, "research": False} and rep["claim_ceiling"] == "fixed_not_tuned"
    assert rep["fits_used"] == 3 and rep["validation"]["parity"]["passed"] and "skipped" in rep["validation"]["reproducibility_probe"]                  # alpha1, ones, alpha2; 0 CV; 0 probe
    assert rep["stage1"]["selector"] == "fixed_preregistered" and "folds" not in rep["stage1"] and rep["stage1"]["alpha"] == 2.0
    tl = json.loads((wenv["tmp"] / "w14" / "h14_tune_lock.json").read_text(encoding="utf-8"))
    assert tl["mode"] == "fixed" and tl["winner_alpha"] == 2.0 and tl["protocol"] == "WX-PROTO-v1" and "folds" not in tl
    assert rep["verdict"]["class"] in ("C0-VAL", "C1", "C2") and rep["verdict"]["claim_ceiling"] == "fixed_not_tuned"
    if rep["verdict"]["class"] == "C0-VAL":
        assert rep["test"]["opened"] is False and not any(w.startswith("test") for _, w in access.log)
    assert set(rep["validation"]["summary_by_arm"]) == {"control_alpha1", "ones", "weighted_alpha_star"} and "per_day" in rep["validation"]["stage2"]


def test_h14_forced_c1_runs_the_test_chain_in_order_with_parity_before_labels_and_reports_per_day(wenv, monkeypatch):
    _force(monkeypatch, "C1")
    calls: list[str] = []
    real_test_prices = UpstreamHorizon.test_prices
    holder: dict = {}

    def spy(self, keys):
        calls.append("upstream_test_content")
        assert holder["access"].stage == "test_locked" and any(w == "test:sealed" for _, w in holder["access"].log)
        return real_test_prices(self, keys)
    monkeypatch.setattr(UpstreamHorizon, "test_prices", spy)
    up = open_upstream(wenv["run"], 14, wenv["h"](14), FEATURES)
    access = _access(wenv, 14)
    holder["access"] = access
    rep = rx.run_horizon_wx(access, FEATURES, 14, wenv["h"](14), wenv["reg_cfg"], up, wenv["tmp"] / "w14c1", before_outcomes=lambda: calls.append("before_outcomes"))
    assert rep["status"] == "ok" and rep["verdict"]["class"] == "C1" and rep["test"]["opened"] is True and rep["test"]["parity_test"]["passed"]
    assert calls == ["upstream_test_content", "before_outcomes"] and rep["fits_used"] == 3
    assert [w for _, w in access.log if w.startswith("test")] == ["test:keys_only", "test:features", "test:sealed", "test:outcomes"]
    assert rep["test"]["test_class"] in TEST_CLASSES
    pd_ = rep["test"]["per_day"]
    assert pd_["n_days"] >= 1 and len(pd_["days"]) == pd_["n_days"] and "pooled_delta_mae" in pd_ and (len(pd_["leave_one_day_out"]) == pd_["n_days"] if pd_["n_days"] > 1 else True)
    out = wenv["tmp"] / "w14c1"
    assert (out / "test_pred" / "h14" / "weighted_alpha_star.parquet").is_file() and (out / "test_pred" / "h14" / "control_alpha1.parquet").is_file()


def test_h14_c0_val_never_touches_test_and_writes_no_test_artifacts(wenv, monkeypatch):
    _force(monkeypatch, "C0-VAL")
    rep, access, _ = _go(wenv, 14, "w14c0")
    assert rep["verdict"]["class"] == "C0-VAL" and rep["test"]["opened"] is False and not any(w.startswith("test") for _, w in access.log)
    out = wenv["tmp"] / "w14c0"
    assert not (out / "test_pred").exists() and not (out / "h14_test_lock.json").exists() and rep["claims"]["claim_ready"] is False


def test_h14_validation_parity_mismatch_is_failed_reproducibility_with_no_test_access(wenv, monkeypatch):
    real = UpstreamHorizon.val_prices
    monkeypatch.setattr(UpstreamHorizon, "val_prices", lambda self, keys: real(self, keys) * 1.01)
    rep, access, _ = _go(wenv, 14, "w14p")
    assert rep["status"] == "failed" and rep["verdict"]["class"] == "FAILED_REPRODUCIBILITY" and not any(w.startswith("test") for _, w in access.log)


def test_h14_test_parity_mismatch_never_opens_labels_and_never_calls_the_journal_hook(wenv, monkeypatch):
    _force(monkeypatch, "C1")
    real = UpstreamHorizon.test_prices
    monkeypatch.setattr(UpstreamHorizon, "test_prices", lambda self, keys: real(self, keys) * 1.01)
    called: list[int] = []
    rep, access, _ = _go(wenv, 14, "w14t", before_outcomes=lambda: called.append(1))
    assert rep["status"] == "failed" and rep["verdict"]["class"] == "FAILED_REPRODUCIBILITY" and called == [] and "test:outcomes" not in [w for _, w in access.log]


def test_h14_poisoned_validation_and_test_outcomes_change_neither_alpha_nor_tune_lock_nor_train_fits(wenv):
    rep1, _, _ = _go(wenv, 14, "wp1")
    df = pd.read_parquet(wenv["synth"] / "samples.parquet")
    mask = df["split"].isin(["validation", "test"])
    df.loc[mask, "y_price_h14"] = df.loc[mask, "y_price_h14"].to_numpy(float) * np.exp(np.random.default_rng(3).uniform(-1.0, 1.0, size=int(mask.sum())))
    poisoned = wenv["tmp"] / "ds_poison"
    poisoned.mkdir()
    df.to_parquet(poisoned / "samples.parquet", index=False)
    rep2, _, _ = _go(wenv, 14, "wp2", path=poisoned / "samples.parquet")
    assert rep1["locks"]["tune_lock"] == rep2["locks"]["tune_lock"] and rep1["stage1"]["alpha"] == rep2["stage1"]["alpha"] == 2.0 and rep1["fits_used"] == rep2["fits_used"] == 3
    assert (wenv["tmp"] / "wp1" / "h14_tune_lock.json").read_text(encoding="utf-8") == (wenv["tmp"] / "wp2" / "h14_tune_lock.json").read_text(encoding="utf-8")


# ------------------------------------------------------------------------------------------------------------------------------------ h7 CV research
def test_h7_cv_branch_selects_on_oof_within_the_fit_cap_and_keeps_the_research_ceiling(renv):
    wenv = renv
    rep, access, _ = _go(wenv, 7, "w7")
    n_folds = int(wenv["cfg"]["cv"]["n_splits"]["7"])
    winner = rep["verdict"]["winner_alpha"] if "winner_alpha" in rep["verdict"] else rep["validation"]["stage2"]["winner_alpha"]
    assert rep["status"] == "ok" and rep["claim_ceiling"] == "C2_exploratory" and rep["wx"] == {"kind": "cv", "alpha_fixed": None, "research": True}
    assert rep["fits_used"] == 5 * n_folds + 3 + (1 if winner != 1.0 else 0) and rep["fits_used"] <= 14                                              # (4 alpha + ones) x fold; alpha1/ones/probe; + winner
    assert rep["validation"]["reproducibility_probe"] == {"val_bitwise_equal": True, "train_bitwise_equal": True} and len(rep["stage1"]["folds"]) == n_folds
    tl = json.loads((wenv["tmp"] / "w7" / "h7_tune_lock.json").read_text(encoding="utf-8"))
    assert tl["mode"] == "cv" and tl["protocol"] == "WX-PROTO-v1" and rep["verdict"]["claim_ceiling"] == "C2_exploratory"


def test_h7_forced_winner_runs_the_test_chain_within_14_fits(renv, monkeypatch):
    wenv = renv
    _force(monkeypatch, "C1", h7_winner=2.0)
    rep, access, _ = _go(wenv, 7, "w7c1")
    assert rep["status"] == "ok" and rep["test"]["opened"] is True and rep["fits_used"] == 5 * 2 + 3 + 1 == 14 and rep["test"]["test_class"] in TEST_CLASSES
    assert [w for _, w in access.log if w.startswith("test")] == ["test:keys_only", "test:features", "test:sealed", "test:outcomes"]


def test_h7_c0_oof_never_calls_the_journal_hook_never_touches_test_and_writes_no_test_artifacts(renv, monkeypatch):
    real = rx.stage1_select
    monkeypatch.setattr(rx, "stage1_select", lambda *a, **k: {**real(*a, **k), "winner": 1.0, "stage1_class": "C0-OOF", "eligible_alphas": []})
    called: list[int] = []
    rep, access, _ = _go(renv, 7, "w7c0", before_outcomes=lambda: called.append(1))
    assert rep["status"] == "ok" and rep["verdict"]["class"] == "C0-OOF" and rep["test"]["opened"] is False and called == [] and rep["fits_used"] == 5 * 2 + 3 == 13
    assert not any(w.startswith("test") for _, w in access.log)
    out = renv["tmp"] / "w7c0"
    assert not (out / "test_pred").exists() and not (out / "h7_test_lock.json").exists()


def test_no_report_ever_contains_the_string_c3_in_any_class_or_ceiling(wenv, renv, monkeypatch):
    import re
    c3 = re.compile(r"(?<![A-Za-z0-9])C3(?![A-Za-z0-9])")
    for env, h, name in ((wenv, 14, "wc3a"), (renv, 7, "wc3b")):
        _force(monkeypatch, "C2", h7_winner=2.0 if h == 7 else None)
        rep, _, _ = _go(env, h, name)
        assert not c3.search(json.dumps(rep, ensure_ascii=False, default=str)), h
        for p in (env["tmp"] / name).glob("h*_*.json"):
            assert not c3.search(p.read_text(encoding="utf-8")), p.name


# ------------------------------------------------------------------------------------------------------------------------------------ upstream
def test_open_upstream_rejects_wrong_mode_branch_or_a_run_without_the_required_hgb_pure(wenv, renv):
    c14 = wenv["h"](14)
    bad = json.loads(json.dumps(c14))
    bad["upstream"]["mode"] = "research_h7"                                                                       # run la mode smoke; doi ten mode => tu choi
    with pytest.raises(UpstreamError, match="mode"):
        open_upstream(wenv["run"], 14, bad, FEATURES)
    with pytest.raises(UpstreamError, match="nhanh"):
        open_upstream(wenv["run"], 14, wenv["h"](7), FEATURES)                                                    # h14 la FIXED: cau hinh h7 (cv) bi tu choi
    fixed_for_research = json.loads(json.dumps(renv["h"](14)))
    fixed_for_research["upstream"]["mode"] = "research_h7"                                                          # chi de cham toi kiem nhanh (mode da dung)
    with pytest.raises(UpstreamError, match="nhanh"):
        open_upstream(renv["run"], 7, fixed_for_research, FEATURES)                                               # h7 (research) la CV: yeu cau nhanh fixed bi tu choi
    with pytest.raises(UpstreamError, match="ma tran/feature"):
        open_upstream(wenv["run"], 14, c14, FEATURES[:-1])
    assert open_upstream(wenv["run"], 7, wenv["h"](7), FEATURES).h == 7                                          # run smoke rong co h7 CV `ok`


def test_h7_upstream_must_really_be_a_research_h7_run_and_a_changed_mode_is_refused(renv):
    up = open_upstream(renv["run"], 7, renv["h"](7), FEATURES)                                                     # run research THAT + cau hinh mode research_h7 => nhan
    assert up.h == 7 and up.hgb_pure["model_name"] and json.loads((renv["run"] / "run_manifest.json").read_text(encoding="utf-8"))["mode"] == "research_h7"
    for wrong in ("official", "smoke"):
        bad = json.loads(json.dumps(renv["h"](7)))
        bad["upstream"]["mode"] = wrong
        with pytest.raises(UpstreamError, match="mode"):
            open_upstream(renv["run"], 7, bad, FEATURES)                                                          # doi mode trong cau hinh => bi tu choi (khong the "nhan" run research nhu official)
    manifest_path = renv["run"] / "run_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    from reg_v4.verify_run import RunVerificationError, verify_run_structure
    assert verify_run_structure(renv["run"])["mode"] == "research_h7"
    manifest["mode"] = "official"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")                                                # thay mode trong chinh run => giao dich/identity/verifier khong con khop
    with pytest.raises((UpstreamError, RunVerificationError)):
        open_upstream(renv["run"], 7, renv["h"](7), FEATURES)


def test_h14_with_a_persistence_only_upstream_is_refused_and_never_replaced(cli, monkeypatch, synth_dir, tmp_path, wenv):                          # noqa: F811
    run14, _ = _run_regression(cli, monkeypatch, synth_dir, tmp_path, "smoke_p14", "14", journal="jr14")                                           # khong co donor h3 => persistence-only
    rep = json.loads((run14 / "h14_report.json").read_text(encoding="utf-8"))
    assert rep.get("hgb_pure") in (None, {}) or rep.get("branch") == "fixed"
    with pytest.raises(UpstreamError, match="hgb_pure"):
        open_upstream(run14, 14, wenv["h"](14), FEATURES)


def test_h7_poisoned_validation_and_test_outcomes_do_not_change_the_oof_selection_or_tune_lock(renv):
    rep1, _, _ = _go(renv, 7, "wp71")
    df = pd.read_parquet(renv["synth"] / "samples.parquet")
    mask = df["split"].isin(["validation", "test"])
    df.loc[mask, "y_price_h7"] = df.loc[mask, "y_price_h7"].to_numpy(float) * np.exp(np.random.default_rng(5).uniform(-1.0, 1.0, size=int(mask.sum())))
    poisoned = renv["tmp"] / "ds_poison7"
    poisoned.mkdir()
    df.to_parquet(poisoned / "samples.parquet", index=False)
    rep2, _, _ = _go(renv, 7, "wp72", path=poisoned / "samples.parquet")
    assert rep1["locks"]["tune_lock"] == rep2["locks"]["tune_lock"] and rep1["stage1"]["selection"] == rep2["stage1"]["selection"]
    assert (renv["tmp"] / "wp71" / "h7_tune_lock.json").read_text(encoding="utf-8") == (renv["tmp"] / "wp72" / "h7_tune_lock.json").read_text(encoding="utf-8")


def test_an_unreadable_or_altered_upstream_test_artifact_fails_the_horizon_before_any_label_is_opened(wenv, monkeypatch):
    _force(monkeypatch, "C1")
    monkeypatch.setattr(UpstreamHorizon, "test_prices", lambda self, keys: (_ for _ in ()).throw(UpstreamError("artifact upstream khac pin (gia lap)")))
    called: list[int] = []
    rep, access, _ = _go(wenv, 14, "w14u", before_outcomes=lambda: called.append(1))
    assert rep["status"] == "failed" and rep["verdict"]["class"] == "FAILED" and called == [] and "test:outcomes" not in [w for _, w in access.log] and rep["test"].get("opened") is False


def test_ones_control_never_enters_the_guard_or_the_verdict(wenv, monkeypatch):
    seen: dict = {}
    real = rx.compare_to_baseline

    def spy(y, cur, base, arm, changed, **k):
        seen.setdefault("calls", []).append((np.asarray(base).copy(), np.asarray(arm).copy()))
        return real(y, cur, base, arm, changed, **k)
    monkeypatch.setattr(rx, "compare_to_baseline", spy)
    rep, _, _ = _go(wenv, 14, "w14o")
    summary_arms = rep["validation"]["summary_by_arm"]
    assert "ones" in summary_arms and len(seen["calls"]) == 1                                                       # chi so sanh control_alpha1 vs weighted_alpha_star (validation); khong co cap `ones`
    val_prices = pd.read_parquet(wenv["tmp"] / "w14o" / "val_pred" / "h14" / "control_alpha1.parquet")
    assert len(seen["calls"][0][0]) == len(val_prices)


def test_h7_determinism_probe_that_differs_by_any_bit_is_failed_reproducibility_with_no_validation_labels(renv, monkeypatch):
    real = rx.predict_z

    def drift(est, X, *, label):
        z = real(est, X, label=label)
        return z + 1e-9 if "probe val" in label else z                                                           # chi probe validation lech 1e-9: khong bang tung bit
    monkeypatch.setattr(rx, "predict_z", drift)
    rep, access, _ = _go(renv, 7, "w7probe")
    assert rep["status"] == "failed" and rep["verdict"]["class"] == "FAILED_REPRODUCIBILITY" and "probe" in rep["verdict"]["reason"] and rep["test"]["opened"] is False
    assert not any(w.startswith("test") for _, w in access.log)


@pytest.mark.parametrize("h,env_name", [(14, "wenv"), (7, "renv")])
@pytest.mark.parametrize("eligible,lower,expected", [(True, 3.0, "test_guard_pass_ci_positive"), (True, -3.0, "test_guard_pass_ci_not_positive"), (False, 3.0, "test_guard_fail")])
def test_test_class_follows_the_test_guard_and_the_ci_lower_bound_and_never_names_c3(request, monkeypatch, h, env_name, eligible, lower, expected):
    env = request.getfixturevalue(env_name)
    _force(monkeypatch, "C1", h7_winner=2.0 if h == 7 else None)
    real_cmp, real_ci = rx.compare_to_baseline, rx.cluster_bootstrap_delta
    state = {"n": 0}

    def cmp_(*a, **k):
        out = real_cmp(*a, **k)
        state["n"] += 1
        return {**out, "eligible": True} if state["n"] == 1 else {**out, "eligible": eligible}                      # lan 1 = validation (cho di tiep), lan 2 = TEST
    monkeypatch.setattr(rx, "compare_to_baseline", cmp_)
    monkeypatch.setattr(rx, "cluster_bootstrap_delta", lambda *a, **k: {**real_ci(*a, **k), "status": "ok", "ci_lower": lower, "ci_upper": lower + 6.0, "delta_point": lower + 1.0})
    rep, _, _ = _go(env, h, f"wcls{h}_{expected[-12:]}")
    assert rep["status"] == "ok" and rep["test"]["opened"] is True and rep["test"]["test_class"] == expected and "C3" not in json.dumps(rep["test"]["test_class"])


def test_per_day_delta_matches_a_hand_computed_oracle():
    dates = np.array(["2026-11-10", "2026-11-10", "2026-11-11", "2026-11-12"])
    base, new = np.array([10.0, 20.0, 30.0, 40.0]), np.array([8.0, 22.0, 20.0, 40.0])
    out = rx.per_day_delta(dates, base, new)
    assert out["n_days"] == 3 and out["pooled_delta_mae"] == pytest.approx(25.0 - 22.5)                          # MAE base 25, MAE new 22,5 => cai thien +2,5
    d = {r["day"]: r for r in out["days"]}
    assert d["2026-11-10"]["delta_mae"] == pytest.approx(15.0 - 15.0) and d["2026-11-10"]["n"] == 2 and d["2026-11-11"]["delta_mae"] == pytest.approx(10.0) and d["2026-11-12"]["delta_mae"] == 0.0
    assert out["days_with_improvement"] == 1
    loo = {r["left_out_day"]: r for r in out["leave_one_day_out"]}
    assert loo["2026-11-11"]["delta_mae"] == pytest.approx((10 + 20 + 40) / 3 - (8 + 22 + 40) / 3) and loo["2026-11-10"]["n"] == 2 and loo["2026-11-10"]["delta_mae"] == pytest.approx((30 + 40) / 2 - (20 + 40) / 2)
    with pytest.raises(rx.WLFailed):
        rx.per_day_delta(dates[:2], base, new)


@pytest.mark.parametrize("h,env_name", [(14, "wenv"), (7, "renv")])
def test_a_train_oracle_mismatch_fails_the_horizon_before_any_lock_or_validation_read(request, h, env_name):
    env = request.getfixturevalue(env_name)
    cfg = json.loads(json.dumps(env["h"](h)))
    cfg["oracle"] = {str(h): {"train_rows": 1, "folds": [[1, 1, 1]], "oof_eligible": 1}}
    up = open_upstream(env["run"], h, cfg, FEATURES)
    access = _access(env, h)
    rep = rx.run_horizon_wx(access, FEATURES, h, cfg, env["reg_cfg"], up, env["tmp"] / f"wor{h}")
    assert rep["status"] == "failed" and rep["verdict"]["class"] == "FAILED" and "oracle" in rep["verdict"]["reason"] and not any(w.startswith(("validation", "test")) for _, w in access.log)
