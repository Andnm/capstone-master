"""Lop sau test cua DL v2 (PLAN-LOCK r1 §6, ham toan phan) + artifact du doan niem phong bi hong truoc marker => nhan khong mo; hook sau seal."""
from __future__ import annotations

import numpy as np
import pytest

import dl_v2.runner as runner_mod
from dl_v2 import claims
from dl_v2.data import DlLazyHorizonData
from dl_v2.features import BASE_FEATURES
from dl_fixtures import StubUpstream, tiny_cfg
from reg_v4.locks import SplitAccess
from synth import write_synth
import torch

MET = {"class": "validation_gate_met", "stage": "pending_test", "reasons": []}
CI_POS = {"ci_lower": 0.5, "ci_upper": 2.0, "observed": 1.0}
CI_ZERO = {"ci_lower": -0.5, "ci_upper": 2.0, "observed": 1.0}


def test_c3_needs_margin_ci_holdout_and_contract_complete_else_c2_else_c1():
    ok = claims.finalize_after_test_v2(MET, gain_vs_hgb=0.03, delta_ci=CI_POS, delta_point=1.0)
    assert ok["class"] == "C3_if_confirmed"
    assert claims.finalize_after_test_v2(MET, gain_vs_hgb=0.0199999, delta_ci=CI_POS, delta_point=1.0)["class"] == "C2"          # thieu bien (so chua lam tron)
    assert claims.finalize_after_test_v2(MET, gain_vs_hgb=0.03, delta_ci=CI_ZERO, delta_point=1.0)["class"] == "C2"               # CI chua 0
    assert claims.finalize_after_test_v2(MET, gain_vs_hgb=0.03, delta_ci=None, delta_point=1.0)["class"] == "C2"                  # CI undefined
    c2 = claims.finalize_after_test_v2(MET, gain_vs_hgb=0.03, delta_ci=CI_POS, delta_point=1.0, holdout_valid=False)
    assert c2["class"] == "C2" and "holdout_not_valid" in c2["reasons"]
    c2b = claims.finalize_after_test_v2(MET, gain_vs_hgb=0.03, delta_ci=CI_POS, delta_point=1.0, contract_complete=False)
    assert c2b["class"] == "C2" and "contract_incomplete" in c2b["reasons"]
    c1 = claims.finalize_after_test_v2(MET, gain_vs_hgb=-0.1, delta_ci=CI_ZERO, delta_point=-1.0)
    assert c1["class"] == "C1" and c1["reasons"] == ["test_guard_fail"]
    for cls in ("C0", "C1", "TECH_FAIL", "INCOMPLETE"):                                                                           # lop khac giu nguyen
        v = {"class": cls, "stage": "final", "reasons": ["x"]}
        assert claims.finalize_after_test_v2(v, gain_vs_hgb=0.5, delta_ci=CI_POS, delta_point=9.0) == v


def test_nan_gain_or_point_never_yields_c3_or_c2():
    assert claims.finalize_after_test_v2(MET, gain_vs_hgb=float("nan"), delta_ci=CI_POS, delta_point=float("nan"))["class"] == "C1"
    with pytest.raises(Exception):
        claims.finalize_after_test_v2(MET, gain_vs_hgb=0.05, delta_ci={"ci_lower": 3.0, "ci_upper": 1.0, "observed": 2.0}, delta_point=2.0)       # CI dao nguoc => loi, khong im lang


@pytest.fixture(scope="module")
def samples(tmp_path_factory):
    return write_synth(tmp_path_factory.mktemp("dsseal") / "ds", (1,), n_hotels=10, n_days=40, seed=0)


@pytest.mark.parametrize("damage", ["garbage", "delete"])
def test_a_damaged_sealed_artifact_fails_before_the_marker_so_labels_stay_closed(samples, tmp_path, monkeypatch, damage):
    real_seal = SplitAccess.seal_predictions
    out = tmp_path / f"seal_{damage}"

    def seal_then_damage(self, sha):
        real_seal(self, sha)
        target = next((out / "test_pred" / "h1").glob("ens__*.parquet"))
        target.write_bytes(b"garbage") if damage == "garbage" else target.unlink()
    monkeypatch.setattr(SplitAccess, "seal_predictions", seal_then_damage)
    hook: list[int] = []
    access = SplitAccess(DlLazyHorizonData(samples, 1, {"primary_requires_seen_hotel": True}))
    rep = runner_mod.run_horizon_dl(access, samples, list(BASE_FEATURES), 1, tiny_cfg(), StubUpstream(samples, 1), out, tmp_path / "units", torch.device("cpu"), samples_id="s" * 64, code_sha="c" * 64,
                                    env_fp="e" * 64, before_outcomes=lambda: hook.append(1))
    assert rep["status"] == "failed" and "artifact" in rep["reason"] and hook == [] and "test:outcomes" not in [w for _, w in access.log]
    assert rep["test"]["opened"] is False and rep["test"]["outcomes_open_attempted"] is False
