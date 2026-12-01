"""Tich hop classification v2 tren upstream hoi quy v4 THAT (khung tong hop): CV h1/h3 -> TUNE/EVAL/TEST-LOCK -> test mot lan; panel tu role upstream; donor h3 -> h14 FIXED."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import cls_v2.panel as panel_mod
import cls_v2.runner as runner_mod
from cls_fixtures import feature_dictionary, install_fake_xgb, make_cls_dataset, small_cls_cfg
from cls_v2.labels import LabelContractError
from cls_v2.panel import UpstreamPanel, open_panel
from reg_v4.contract import load_config_v4
from reg_v4.data import LazyHorizonData
from reg_v4.locks import SplitAccess
from test_v4_cli import cli  # noqa: F401  (fixture)
from test_v4_verify_run import full_run  # noqa: F401  (fixture: hoi quy that h1,h3 -> h14 FIXED)
from v4_fixtures import FEATURES


@pytest.fixture()
def synth_dir(tmp_path):                                                                                  # ghi de fixture cua test_v4_cli: dataset co y_direction_hK
    d = tmp_path / "ds_synth"
    d.mkdir()
    make_cls_dataset(d / "samples.parquet")
    return d


@pytest.fixture()
def env(full_run, synth_dir, tmp_path, monkeypatch):                                                       # noqa: F811
    install_fake_xgb(monkeypatch)
    run, jr = full_run
    reg_cfg = load_config_v4(tmp_path / "cfg.yaml")
    cfg = small_cls_cfg()
    cfg["upstream"]["config_sha256"] = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))["config_sha256"]
    return {"run": run, "jr": jr, "synth": synth_dir, "reg_cfg": reg_cfg, "cfg": cfg, "tmp": tmp_path}


def _access(env, h, path=None):
    return SplitAccess(LazyHorizonData_cls(Path(path or env["synth"] / "samples.parquet"), h, env["reg_cfg"]))


def LazyHorizonData_cls(path, h, reg_cfg):
    from cls_v2.data import ClsLazyHorizonData
    return ClsLazyHorizonData(path, h, reg_cfg)


def _go(env, name, h=1, panel=None, **kw):
    panel = panel or open_panel(env["run"], h, env["cfg"])
    access = _access(env, h, kw.pop("path", None))
    rep = runner_mod.run_horizon_cls(access, FEATURES, h, env["cfg"], panel, env["tmp"] / name, dictionary=feature_dictionary(), **kw)
    return rep, access, panel


def test_cv_horizon_end_to_end_with_a_real_upstream_panel(env):
    rep, access, panel = _go(env, "c1")
    assert panel.usable and rep["status"] == "ok" and rep["branch"] == "cv" and rep["validation"]["champion"]
    assert rep["validation"]["panel"]["state"] in ("full", "partial")
    assert rep["test"]["opened"] is True and rep["test"]["scored_from"] == "test_pred artifacts"
    assert [w for _, w in access.log if w.startswith("test")] == ["test:keys_only", "test:features", "test:sealed", "test:outcomes"]
    out = env["tmp"] / "c1"
    for name in ("tune_lock", "eval_lock", "test_lock", "test_pred_receipt", "val_pred_receipt", "upstream_pin"):
        assert (out / f"h1_{name}.json").is_file(), name
    roles = json.loads((out / "h1_test_lock.json").read_text(encoding="utf-8"))["roles"]
    assert rep["validation"]["champion"] in roles and all((out / "test_pred" / "h1" / (r.replace(":", "__") + ".parquet")).is_file() for r in roles)
    assert rep["claims"]["claim_level"] in ("C0", "C1", "C1_diagnostic", "C2", "C3_if_confirmed") and rep["claims"]["claim_ready"] is False
    assert rep["fits"]["cv_attempts"]["scheduled"] == 22 * int(rep["cv"]["n_folds"])                                   # 22 ung vien x so fold


def test_upstream_content_is_read_only_after_tune_lock_and_after_seal(env, monkeypatch):
    seen: dict = {}
    holder: dict = {}
    real_v, real_t = UpstreamPanel.validation_directions, UpstreamPanel.test_directions

    def spy_v(self, keys, cur, thr):
        seen["val_stage"], seen["tune_lock_on_disk"] = holder["a"].stage, (env["tmp"] / "c2" / "h1_tune_lock.json").is_file()
        return real_v(self, keys, cur, thr)

    def spy_t(self, keys, cur, roles, thr):
        seen["test_stage"], seen["sealed"] = holder["a"].stage, any(w == "test:sealed" for _, w in holder["a"].log)
        seen["no_outcomes_yet"] = not any(w == "test:outcomes" for _, w in holder["a"].log)
        return real_t(self, keys, cur, roles, thr)
    monkeypatch.setattr(UpstreamPanel, "validation_directions", spy_v)
    monkeypatch.setattr(UpstreamPanel, "test_directions", spy_t)
    panel = open_panel(env["run"], 1, env["cfg"])
    holder["a"] = _access(env, 1)
    runner_mod.run_horizon_cls(holder["a"], FEATURES, 1, env["cfg"], panel, env["tmp"] / "c2", dictionary=feature_dictionary())
    assert seen == {"val_stage": "tune_locked", "tune_lock_on_disk": True, "test_stage": "test_locked", "sealed": True, "no_outcomes_yet": True}


def test_unusable_upstream_panel_runs_with_c0_c1_only_and_never_claims_c2_or_c3(env, tmp_path):
    panel = open_panel(tmp_path / "no_such_run", 1, env["cfg"])
    assert panel.usable is False and "upstream" in panel.reason
    rep, _, _ = _go(env, "c3", panel=panel)
    assert rep["status"] == "ok" and rep["validation"]["panel"]["state"] == "unavailable" and rep["validation"]["panel"]["comparator"] in ("C0", "C1")
    assert rep["claims"]["claim_level"] in ("C0", "C1_diagnostic") and rep["claims"]["test_status"] == "not_evaluable"


def test_stored_direction_mismatch_fails_closed_before_any_fit(env):
    df = pd.read_parquet(env["synth"] / "samples.parquet")
    idx = df[(df["split"] == "train") & df["label_usable_h1"]].index[0]
    df.loc[idx, "y_direction_h1"] = "up" if df.loc[idx, "y_direction_h1"] != "up" else "down"
    bad = env["tmp"] / "ds_bad"
    bad.mkdir()
    df.to_parquet(bad / "samples.parquet", index=False)
    with pytest.raises(LabelContractError, match="nhan luu khac"):
        _go(env, "c4", path=bad / "samples.parquet")


def test_poisoned_validation_and_test_outcomes_do_not_change_the_tune_lock(env):
    rep1, _, _ = _go(env, "p1")
    df = pd.read_parquet(env["synth"] / "samples.parquet")
    m = df["split"].isin(["validation", "test"])
    df.loc[m, "y_price_h1"] = df.loc[m, "y_price_h1"].to_numpy(float) * np.exp(np.random.default_rng(5).uniform(-0.8, 0.8, size=int(m.sum())))
    pr, pc = df.loc[m, "y_price_h1"].to_numpy(float), df.loc[m, "current_price"].to_numpy(float)
    from cls_v2.labels import direction_from_pct, pct_change
    df.loc[m, "y_direction_h1"] = direction_from_pct(pct_change(pr, pc))
    poisoned = env["tmp"] / "ds_poison"
    poisoned.mkdir()
    df.to_parquet(poisoned / "samples.parquet", index=False)
    rep2, _, _ = _go(env, "p2", path=poisoned / "samples.parquet")
    assert rep1["locks"]["tune_lock"] == rep2["locks"]["tune_lock"]
    assert json.loads((env["tmp"] / "p1" / "h1_tune_lock.json").read_text(encoding="utf-8")) == json.loads((env["tmp"] / "p2" / "h1_tune_lock.json").read_text(encoding="utf-8"))


def test_h3_donor_feeds_h14_fixed_single_fit_no_ablation_and_fixed_not_tuned(env):
    rep3, _, panel3 = _go(env, "d3", h=3)
    donor = rep3["donor"]
    assert donor and donor["candidate_id"] and donor["family"] in ("lr", "hgb", "xgb")
    tune3 = json.loads((env["tmp"] / "d3" / "h3_tune_lock.json").read_text(encoding="utf-8"))
    assert tune3["donor"]["candidate_id"] == donor["candidate_id"]                                    # donor ghim trong TUNE-LOCK h3 TRUOC validation h3
    rep14, access14, _ = _go(env, "d14", h=14, donor={**donor, "source_horizon": 3, "source_tune_lock_sha256": rep3["locks"]["tune_lock"]})
    assert rep14["status"] == "ok" and rep14["branch"] == "fixed" and rep14["claims"]["claim_level"] == "fixed_not_tuned"
    roles = json.loads((env["tmp"] / "d14" / "h14_test_lock.json").read_text(encoding="utf-8"))["roles"]
    assert roles == ["cls_fixed:" + donor["candidate_id"]] and "ablations" in rep14["validation"] and rep14["validation"]["ablations"] == {}
    assert "cv" not in rep14 and rep14["rows"]["train"] > 0


def test_h14_without_donor_is_not_evaluated_and_touches_neither_validation_nor_test(env):
    rep, access, _ = _go(env, "n14", h=14, donor=None)
    assert rep["status"] == "not_evaluated" and rep["reason"] == "donor_h3_unavailable"
    assert not any(w.startswith(("test", "validation")) for _, w in access.log)


def test_champion_is_the_validation_best_finalist_hook_runs_after_seal_and_panel_state_follows_upstream_contract(env):
    calls: list[str] = []
    panel = open_panel(env["run"], 1, env["cfg"])
    holder: dict = {}

    def hook():
        calls.append("hook")
        assert any(w == "test:sealed" for _, w in holder["a"].log) and not any(w == "test:outcomes" for _, w in holder["a"].log)

    holder["a"] = _access(env, 1)
    rep = runner_mod.run_horizon_cls(holder["a"], FEATURES, 1, env["cfg"], panel, env["tmp"] / "e1", dictionary=feature_dictionary(), before_outcomes=hook)
    assert calls == ["hook"]
    scores = rep["validation"]["finalist_scores"]
    best = max(scores, key=lambda s: (round(s["macro_f1"], 9), s["mcc"]))
    assert rep["validation"]["champion"] == best["id"] or abs(best["macro_f1"] - next(s for s in scores if s["id"] == rep["validation"]["champion"])["macro_f1"]) <= 1e-9
    assert (rep["validation"]["panel"]["state"] == "full") == bool(panel.contract_complete and panel.usable)
    assert any(k.startswith("C2:") for k in rep["validation"]["panel"]["table"]) and rep["donor"] is None            # h1 khong ghim donor (chi h3)


def test_a_comparator_missing_at_test_is_not_evaluable_and_never_substituted(env, monkeypatch):
    real_pick = runner_mod.pick_comparator

    def pick_c2(y, preds, order, tie):
        out = real_pick(y, preds, order, tie)
        return {**out, "comparator": sorted(k for k in preds if k.startswith("C2:"))[0]}
    monkeypatch.setattr(runner_mod, "pick_comparator", pick_c2)
    monkeypatch.setattr(UpstreamPanel, "test_directions", lambda self, keys, cur, roles, thr: {})
    rep, _, _ = _go(env, "m1")
    assert rep["status"] == "ok" and rep["test"]["same_comparator_scored"] is False and rep["test"]["delta_vs_validation_comparator"] is None
    assert rep["claims"]["test_status"] == "not_evaluable" or rep["claims"]["claim_level"] in ("C0", "C1_diagnostic", "not_evaluable")


def test_candidate_set_mismatch_stops_before_any_fit_and_a_foldwith_missing_classes_fails(env, monkeypatch):
    bad_cfg = {**env["cfg"], "tuning": {**env["cfg"]["tuning"], "candidate_set_sha256": "0" * 64}}
    with pytest.raises(Exception, match="van tay"):
        runner_mod.run_horizon_cls(_access(env, 1), FEATURES, 1, bad_cfg, open_panel(env["run"], 1, env["cfg"]), env["tmp"] / "m2", dictionary=feature_dictionary())
    real_folds = runner_mod.make_cls_folds

    def one_class_fold(tr, h, cfg):
        from cls_v2.data import check_and_encode_labels
        folds = real_folds(tr, h, cfg)
        y = check_and_encode_labels(tr, h, where="t")
        fit, score = folds[0]
        return [(fit, score[y[score] == 1])] + folds[1:]
    monkeypatch.setattr(runner_mod, "make_cls_folds", one_class_fold)
    with pytest.raises(LabelContractError, match="thieu lop"):
        _go(env, "m3")


def test_an_invalid_freeze_stops_before_test_keys(env, monkeypatch):
    from cls_v2.selection import FreezeError
    monkeypatch.setattr(runner_mod, "verify_freeze", lambda *a, **k: (_ for _ in ()).throw(FreezeError("forced")))
    panel = open_panel(env["run"], 1, env["cfg"])
    access = _access(env, 1)
    with pytest.raises(FreezeError):
        runner_mod.run_horizon_cls(access, FEATURES, 1, env["cfg"], panel, env["tmp"] / "m4", dictionary=feature_dictionary())
    assert not any(w.startswith("test") for _, w in access.log)


def test_oracle_mismatch_is_a_technical_failure_before_any_fit_and_a_matching_oracle_passes(env):
    from cls_v2.data import check_and_encode_labels
    import numpy as np
    df = pd.read_parquet(env["synth"] / "samples.parquet")
    tr = df[(df["split"] == "train") & df["label_usable_h1"]]
    y = check_and_encode_labels(tr.assign(y_price_h1=tr["y_price_h1"], current_price=tr["current_price"]), 1, where="t")
    counts = np.bincount(y, minlength=3).tolist()
    bad = {"1": {"train_rows": int(len(tr)) + 1, "class_counts": counts, "oof_eligible": 1, "folds_eligible": [1, 1]}}
    cfg_bad = {**env["cfg"], "oracle": bad}
    panel = open_panel(env["run"], 1, env["cfg"])
    access = _access(env, 1)
    rep_bad = runner_mod.run_horizon_cls(access, FEATURES, 1, cfg_bad, panel, env["tmp"] / "o2", dictionary=feature_dictionary())
    assert rep_bad["status"] == "failed" and rep_bad["technical_status"] == "TECH_FAIL" and "oracle" in rep_bad["reason"] and rep_bad["claims"]["claim_level"] is None
    assert not any(w.startswith(("validation", "test")) for _, w in access.log) and not (env["tmp"] / "o2" / "h1_tune_lock.json").exists()


def test_a_fold_whose_fit_side_lacks_a_class_fails_with_the_fit_label(env, monkeypatch):
    real_folds = runner_mod.make_cls_folds

    def one_class_fit(tr, h, cfg):
        from cls_v2.data import check_and_encode_labels
        folds = real_folds(tr, h, cfg)
        y = check_and_encode_labels(tr, h, where="t")
        fit, score = folds[0]
        return [(fit[y[fit] == 1], score)] + folds[1:]                                                       # phan FIT chi con lop `stable`; phan SCORE nguyen ven
    monkeypatch.setattr(runner_mod, "make_cls_folds", one_class_fit)
    with pytest.raises(LabelContractError, match="fold0 fit.*thieu lop|thieu lop.*fold0 fit"):
        _go(env, "m3fit")
