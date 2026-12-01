"""Tich hop weighted_v2 tren upstream hoi quy v4 THAT (khung tong hop): parity alpha=1, khoa theo giai doan, C0 khong mo nhan TEST, parity lech => khong mo nhan, pin upstream, poison."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import wl_v2.runner as runner_mod
from family_common.upstream_pin import check_pin
from reg_v4.contract import load_config_v4
from reg_v4.data import LazyHorizonData
from reg_v4.journal import AuditRequired, Journal, make_identity
from reg_v4.locks import SplitAccess
from test_v4_cli import cli, synth_dir  # noqa: F401  (fixtures)
from test_v4_verify_run import full_run  # noqa: F401  (fixture: hoi quy that h1,h3 -> h14 FIXED)
from v4_fixtures import FEATURES
from wl_v2.config import load_config
from wl_v2.upstream import UpstreamError, UpstreamHorizon, open_upstream


def _wl_cfg(reg_cfg, run):
    cfg = load_config()
    run_sha = json.loads((Path(run) / "run_manifest.json").read_text(encoding="utf-8"))["config_sha256"]                  # CLI ap dung override (smoke) => sha cua RUN, khong phai cua tep
    cfg["upstream"].update(mode="smoke", config_sha256=run_sha)
    cfg["upstream"].pop("notebook_manifest_sha256", None)                                                              # smoke: khong ban giao da ky (nhu CLI)
    cfg["upstream"].pop("lineage_aggregate_sha256", None)
    cfg["cv"] = {"min_train_days": reg_cfg["cv"]["min_train_days"], "n_splits": {str(k): v for k, v in reg_cfg["cv"]["n_splits"].items()}}
    cfg.pop("oracle", None)
    return cfg


@pytest.fixture()
def env(full_run, synth_dir, tmp_path):                                                                  # noqa: F811
    run, jr = full_run
    reg_cfg = load_config_v4(tmp_path / "cfg.yaml")
    return {"run": run, "jr": jr, "synth": synth_dir, "reg_cfg": reg_cfg, "cfg": _wl_cfg(reg_cfg, run), "tmp": tmp_path}


def _access(env, h=1, path=None):
    return SplitAccess(LazyHorizonData(Path(path or env["synth"] / "samples.parquet"), h, env["reg_cfg"]))


def _go(env, name="w1", h=1, **kw):
    up = open_upstream(env["run"], h, env["cfg"], FEATURES)
    access = _access(env, h, kw.pop("path", None))
    rep = runner_mod.run_horizon_wl(access, FEATURES, h, env["cfg"], env["reg_cfg"], up, env["tmp"] / name, **kw)
    return rep, access, up


def _force_winner(monkeypatch, cls="C1"):
    real = runner_mod.stage1_select
    monkeypatch.setattr(runner_mod, "stage1_select", lambda *a, **k: {**real(*a, **k), "winner": 2.0, "stage1_class": None, "eligible_alphas": [2.0]})
    monkeypatch.setattr(runner_mod, "classify", lambda **k: {"class": cls, "reason": "forced_for_plumbing_test", "ceiling": "C2"})


def test_alpha1_refit_reproduces_upstream_hgb_pure_and_class_c0_never_opens_test_labels(env):
    rep, access, _ = _go(env)
    assert rep["status"] == "ok" and rep["validation"]["parity"]["passed"] and rep["validation"]["parity"]["max_abs_diff"] <= 1e-6 + 1e-10 * 1e8
    assert rep["verdict"]["class"] in ("C0-OOF", "C0-VAL", "C1", "C2")
    if rep["verdict"]["class"].startswith("C0"):
        assert rep["test"]["opened"] is False and not any(w.startswith("test") for _, w in access.log)       # C0 => 0 lan mo nhan TEST (khong cham toi khoa hang test)
    assert rep["fits_used"] <= 19 and (Path(env["tmp"]) / "w1" / "h1_upstream_pin.json").is_file()


def test_forced_winner_runs_the_test_chain_in_order_with_parity_before_labels(env, monkeypatch):
    _force_winner(monkeypatch)
    calls: list[str] = []
    real_test_prices = UpstreamHorizon.test_prices
    holder: dict = {}

    def spy_test_prices(self, keys):
        calls.append("upstream_test_content")
        assert holder["access"].stage == "test_locked" and any(w == "test:sealed" for _, w in holder["access"].log)          # noi dung test upstream: SAU seal
        return real_test_prices(self, keys)
    monkeypatch.setattr(UpstreamHorizon, "test_prices", spy_test_prices)
    up = open_upstream(env["run"], 1, env["cfg"], FEATURES)
    access = _access(env)
    holder["access"] = access
    rep = runner_mod.run_horizon_wl(access, FEATURES, 1, env["cfg"], env["reg_cfg"], up, env["tmp"] / "w2", before_outcomes=lambda: calls.append("before_outcomes"))
    assert rep["status"] == "ok" and rep["verdict"]["class"] == "C1" and rep["test"]["opened"] is True and rep["test"]["parity_test"]["passed"]
    assert calls == ["upstream_test_content", "before_outcomes"]                                         # parity TEST (can noi dung upstream) TRUOC marker/nhan
    order = [w for _, w in access.log if w.startswith("test")]
    assert order == ["test:keys_only", "test:features", "test:sealed", "test:outcomes"]
    out = env["tmp"] / "w2"
    assert (out / "test_pred" / "h1" / "weighted_alpha_star.parquet").is_file() and (out / "test_pred" / "h1" / "control_alpha1.parquet").is_file()
    n_folds = int(env["cfg"]["cv"]["n_splits"]["1"])
    assert rep["fits_used"] == 5 * n_folds + 3 + 1                                                          # CV: (alpha 1,2,4,8 + ones) x fold; toan-TRAIN: alpha1, ones, probe; + winner
    assert rep["test"]["test_class"] in ("C3_if_confirmed", "C1_test_guard_pass_ci_not_positive", "test_guard_fail")


def test_validation_parity_mismatch_is_failed_reproducibility_with_no_test_access(env, monkeypatch):
    real = UpstreamHorizon.val_prices
    monkeypatch.setattr(UpstreamHorizon, "val_prices", lambda self, keys: real(self, keys) + 1.0)
    rep, access, _ = _go(env, "w3")
    assert rep["status"] == "failed" and rep["verdict"]["class"] == "FAILED_REPRODUCIBILITY" and rep["test"]["opened"] is False
    assert not any(w.startswith("test") for _, w in access.log)


def test_test_parity_mismatch_is_failed_reproducibility_and_the_outcomes_hook_is_never_called(env, monkeypatch):
    _force_winner(monkeypatch)
    real = UpstreamHorizon.test_prices
    monkeypatch.setattr(UpstreamHorizon, "test_prices", lambda self, keys: real(self, keys) * 1.001)
    hook: list[int] = []
    rep, access, _ = _go(env, "w4", before_outcomes=lambda: hook.append(1))
    assert rep["status"] == "failed" and rep["verdict"]["class"] == "FAILED_REPRODUCIBILITY" and rep["test"]["opened"] is False and hook == []
    assert "test:outcomes" not in [w for _, w in access.log] and "test:sealed" in [w for _, w in access.log]


def test_upstream_validation_content_is_read_only_after_tune_lock(env, monkeypatch):
    seen: dict = {}
    real = UpstreamHorizon.val_prices
    holder: dict = {}

    def spy(self, keys):
        seen["stage"], seen["tune_lock_on_disk"] = holder["access"].stage, (env["tmp"] / "w5" / "h1_tune_lock.json").is_file()
        return real(self, keys)
    monkeypatch.setattr(UpstreamHorizon, "val_prices", spy)
    up = open_upstream(env["run"], 1, env["cfg"], FEATURES)
    holder["access"] = _access(env)
    runner_mod.run_horizon_wl(holder["access"], FEATURES, 1, env["cfg"], env["reg_cfg"], up, env["tmp"] / "w5")
    assert seen == {"stage": "tune_locked", "tune_lock_on_disk": True}


def test_poisoned_validation_and_test_outcomes_do_not_change_the_tune_lock(env):
    rep1, _, _ = _go(env, "wp1")
    df = pd.read_parquet(env["synth"] / "samples.parquet")
    mask = df["split"].isin(["validation", "test"])
    df.loc[mask, "y_price_h1"] = df.loc[mask, "y_price_h1"].to_numpy(float) * np.exp(np.random.default_rng(3).uniform(-1.0, 1.0, size=int(mask.sum())))
    poisoned = env["tmp"] / "ds_poison"
    poisoned.mkdir()
    df.to_parquet(poisoned / "samples.parquet", index=False)
    rep2, _, _ = _go(env, "wp2", path=poisoned / "samples.parquet")
    assert rep1["locks"]["tune_lock"] == rep2["locks"]["tune_lock"]                                       # TUNE-LOCK chi phu thuoc TRAIN
    assert json.loads((env["tmp"] / "wp1" / "h1_tune_lock.json").read_text(encoding="utf-8")) == json.loads((env["tmp"] / "wp2" / "h1_tune_lock.json").read_text(encoding="utf-8"))


def test_open_upstream_rejects_wrong_mode_config_branch_or_features(env):
    cfg = env["cfg"]
    for key, val, token in (("mode", "official", "mode"), ("config_sha256", "0" * 64, "config_sha256")):
        bad = json.loads(json.dumps(cfg))
        bad["upstream"][key] = val
        with pytest.raises(UpstreamError, match=token):
            open_upstream(env["run"], 1, bad, FEATURES)
    with pytest.raises(UpstreamError, match="nhanh"):
        open_upstream(env["run"], 14, cfg, FEATURES)                                                      # h14 = FIXED: weighted khong nhan
    with pytest.raises(UpstreamError, match="ma tran/feature"):
        open_upstream(env["run"], 1, cfg, FEATURES[:-1])


def test_pin_and_journal_marker_integration_upstream_a_to_b(env, monkeypatch):
    _force_winner(monkeypatch)
    journal = Journal(env["tmp"] / "wj", make_identity(mode="smoke", config_sha256=env["cfg"]["config_sha256"], dataset_name="ds_synth", dataset_content_sha256="c" * 64,
                                                       lineage_aggregate_sha256=None, family="weighted_v2"))
    up = open_upstream(env["run"], 1, env["cfg"], FEATURES)
    out = env["tmp"] / "w6"

    def hook():
        assert check_pin(journal, 1, up.pin) == "none"
        journal.open_outcomes(out, 1)
    rep = runner_mod.run_horizon_wl(_access(env), FEATURES, 1, env["cfg"], env["reg_cfg"], up, out, before_outcomes=hook)
    assert rep["status"] == "ok" and journal.state(1) == "outcomes_opened"
    journal.complete(out, 1)
    assert check_pin(journal, 1, up.pin) == "done"
    pin_b = {**up.pin, "files": {**up.pin["files"], "run_manifest.json": "b" * 64}}
    with pytest.raises(AuditRequired):
        check_pin(journal, 1, pin_b)


def test_report_never_declares_claim_ready_and_records_upstream_contract_state_and_blocks(env):
    rep, _, up = _go(env, "w7")
    assert rep["claims"]["claim_ready"] is False and rep["claims"]["claim_ceiling"] == "C3_if_confirmed"
    assert rep["upstream"]["contract_complete"] is up.contract_complete and rep["upstream"]["pin_sha256"] == up.pin_sha256
    assert (rep["claims"]["claim_block_reasons"] == []) == up.contract_complete                              # contract hoi quy chua du => chan C3 (ghi ly do)


def test_nondeterministic_probe_is_failed_reproducibility_and_never_reaches_validation_or_test(env, monkeypatch):
    real_fit = runner_mod.fit_arm

    class Perturbed:
        def __init__(self, est):
            self.est = est

        def predict(self, X):
            return self.est.predict(X) + 1e-6

    monkeypatch.setattr(runner_mod, "fit_arm", lambda *a, **k: Perturbed(real_fit(*a, **k)) if k.get("kind") == "determinism_probe" else real_fit(*a, **k))
    rep, access, _ = _go(env, "w8")
    assert rep["status"] == "failed" and rep["verdict"]["class"] == "FAILED_REPRODUCIBILITY" and "probe" in rep["verdict"]["reason"]
    assert not any(w.startswith("test") for _, w in access.log) and "eval_lock" not in rep["locks"]


def test_upstream_content_is_verified_not_just_aligned_by_key(env):
    """Noi dung hgb_pure upstream bi ghi +inf (receipt SHA cap nhat hop le): `val_prices` phai tu choi bang xac minh noi dung (khong de parity xu ly)."""
    from test_v4_verify_run import _rewrite_pred
    from reg_v4.locks import KEY_COLUMNS
    up = open_upstream(env["run"], 1, env["cfg"], FEATURES)
    keys = pd.read_parquet(env["run"] / "val_pred" / "h1" / "hgb_pure.parquet")[KEY_COLUMNS]
    _rewrite_pred(env["run"], "validation", "hgb_pure", lambda f: f.assign(pred_price=np.inf), h=1)
    with pytest.raises(UpstreamError, match="validation hgb_pure"):
        up.val_prices(keys)


def test_oracle_mismatch_fails_before_any_fit_and_matching_oracle_passes(env):
    rep, _, _ = _go(env, "o0")
    folds = rep["stage1"]["folds"]
    good = {"1": {"train_rows": rep["rows"]["train"], "folds": [[f["n_fit"], f["n_score_all"], f["n_score_eligible"]] for f in folds], "oof_eligible": rep["stage1"]["oof_eligible"]}}
    cfg_ok = {**env["cfg"], "oracle": good}
    up = open_upstream(env["run"], 1, cfg_ok, FEATURES)
    rep_ok = runner_mod.run_horizon_wl(_access(env), FEATURES, 1, cfg_ok, env["reg_cfg"], up, env["tmp"] / "o1")
    assert rep_ok["status"] == "ok"
    bad = json.loads(json.dumps(good))
    bad["1"]["oof_eligible"] += 1
    cfg_bad = {**env["cfg"], "oracle": bad}
    rep_bad = runner_mod.run_horizon_wl(_access(env), FEATURES, 1, cfg_bad, env["reg_cfg"], up, env["tmp"] / "o2")
    assert rep_bad["status"] == "failed" and rep_bad["verdict"]["class"] == "FAILED" and "oracle" in rep_bad["verdict"]["reason"] and rep_bad["fits_used"] == 0
