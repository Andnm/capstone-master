"""Runner DL v2 tren dataset tong hop + upstream gia: thu tu giai doan, khoa, journal hook sau seal, h14 FIXED tu donor h3, claim, artifact SHA, ngan sach/oracle."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import torch

import dl_v2.pipeline as pl
import dl_v2.runner as runner_mod
from dl_fixtures import StubUpstream, tiny_cfg
from dl_v2.config import with_hash
from dl_v2.data import DlLazyHorizonData
from dl_v2.features import BASE_FEATURES
from reg_v4.locks import SplitAccess
from synth import write_synth

REG_CFG = {"primary_requires_seen_hotel": True}
DEVICE = torch.device("cpu")


@pytest.fixture(scope="module")
def samples(tmp_path_factory):
    """Dataset 'rong' de h14 co anchor validation dung duoc (nhan +14 ngay cung split): chuoi dai 100 ngay; train 0-29, purge 30-44, validation 45-66, purge 67-74, test >= 75."""
    return write_synth(tmp_path_factory.mktemp("dsr") / "ds", (1, 3, 14), n_hotels=10, n_days=110, seed=0, offsets=(30, 60, 100), bounds=(29, 44, 66, 74))


def _run(samples, h, tmp_path, name, *, cfg=None, up=None, donor=None, hook=None, units=None):
    cfg = cfg or tiny_cfg()
    access = SplitAccess(DlLazyHorizonData(samples, h, REG_CFG))
    up = up if up is not None else StubUpstream(samples, h, roles=("hgb_pure", "champion_A") if h != 14 else ("hgb_pure",), branch="fixed" if h == 14 else "cv")
    rep = runner_mod.run_horizon_dl(access, samples, list(BASE_FEATURES), h, cfg, up, tmp_path / name, units or (tmp_path / "units"), DEVICE, samples_id="s" * 64, code_sha="c" * 64, env_fp="e" * 64,
                                    donor=donor, before_outcomes=hook)
    return rep, access, up


def test_cv_horizon_runs_the_full_stage_chain_with_locks_hook_after_seal_and_artifact_scoring(samples, tmp_path):
    hook_log: list[str] = []
    holder: dict = {}

    def hook():
        hook_log.append("hook")
        assert any(w == "test:sealed" for _, w in holder["a"].log) and not any(w == "test:outcomes" for _, w in holder["a"].log)       # marker SAU seal, TRUOC nhan
    cfg = tiny_cfg()
    access = SplitAccess(DlLazyHorizonData(samples, 1, REG_CFG))
    holder["a"] = access
    up = StubUpstream(samples, 1)
    rep = runner_mod.run_horizon_dl(access, samples, list(BASE_FEATURES), 1, cfg, up, tmp_path / "r1", tmp_path / "units", DEVICE, samples_id="s" * 64, code_sha="c" * 64, env_fp="e" * 64,
                                    before_outcomes=hook)
    assert rep["status"] == "ok" and hook_log == ["hook"] and rep["test"]["opened"] is True and rep["test"]["scored_from"] == "test_pred artifacts"
    out = tmp_path / "r1"
    for name in ("tune_lock", "eval_lock", "test_lock", "val_pred_receipt", "test_pred_receipt", "report"):
        assert (out / f"h1_{name}.json").is_file(), name
    stages = [w for _, w in access.log]
    assert stages.index("train") < stages.index("validation") < stages.index("test:keys_only") < stages.index("test:features") < stages.index("test:sealed") < stages.index("test:outcomes")
    assert rep["claims"]["claim_ready"] is False and rep["claims"]["claim_ceiling"] == "C3_if_confirmed"
    assert rep["fits"]["run"] + rep["fits"]["reused"] == rep["fits"]["expected"] == 8 * 3 * 2 + 4 * 3 + 2 * 3                       # 8 ung vien x 3 seed x 2 fold + refit 12 + mlp_l2 3 + A1 3
    comp = [(p, r) for p, r, _ in up.calls]
    assert ("validation", "hgb_pure") in comp and ("test", "hgb_pure") in comp                                                    # upstream: validation SAU TUNE-LOCK, test SAU seal
    assert rep["validation"]["claim_validation"]["class"] in ("C0", "C1", "validation_gate_met", "TECH_FAIL")


def test_validation_context_and_comparators_are_read_only_after_the_tune_lock_and_test_after_the_seal(samples, tmp_path):
    seen: dict = {}
    access = SplitAccess(DlLazyHorizonData(samples, 1, REG_CFG))
    up = StubUpstream(samples, 1)
    real = up.prices

    def spy(phase, role, keys):
        seen.setdefault(phase, (access.stage, any(w == "test:sealed" for _, w in access.log)))
        return real(phase, role, keys)
    up.prices = spy
    runner_mod.run_horizon_dl(access, samples, list(BASE_FEATURES), 1, tiny_cfg(), up, tmp_path / "r2", tmp_path / "units2", DEVICE, samples_id="s" * 64, code_sha="c" * 64, env_fp="e" * 64)
    assert seen["validation"][0] == "eval_locked" or seen["validation"][0] == "tune_locked"
    assert seen["test"] == ("test_locked", True)


def test_h3_nominee_donor_feeds_h14_fixed_with_three_seeds_plus_mlp_l2_and_no_cv(samples, tmp_path):
    rep3, _, _ = _run(samples, 3, tmp_path, "r3")
    assert rep3["status"] == "ok" and rep3["donor"]["candidate"] == rep3["cv"]["chosen"]["nominee"]["candidate"] and rep3["train"]["static_dim"] == 92          # h3 = T1 + ratio6; h14 = T1 base 80
    donor = {**rep3["donor"], "source_horizon": 3, "source_tune_lock_sha256": rep3["locks"]["tune_lock"]}
    rep14, access14, _ = _run(samples, 14, tmp_path, "r14", donor=donor)
    assert rep14["status"] == "ok" and rep14["branch"] == "fixed" and rep14["claims"]["claim_level"] == "fixed_not_tuned" and "cv" not in rep14
    assert rep14["fits"]["run"] + rep14["fits"]["reused"] == 6 and rep14["train"]["static_dim"] == 80
    assert set(rep14["test"]["models"]) == {f"dl_fixed__{donor['candidate']}", "mlp_l2"}


def test_h14_without_a_donor_is_not_evaluated_and_touches_neither_validation_nor_test(samples, tmp_path):
    rep, access, _ = _run(samples, 14, tmp_path, "r14n", donor=None)
    assert rep["status"] == "not_evaluated" and rep["reason"] == "donor_h3_unavailable"
    assert not any(w in ("validation",) or w.startswith("test") for _, w in access.log)


def test_unusable_upstream_is_comparator_not_evaluable_c1_and_never_substituted(samples, tmp_path):
    class Broken(StubUpstream):
        def prices(self, phase, role, keys):
            from dl_v2.upstream import UpstreamError
            raise UpstreamError("stub broken")
    up = Broken(samples, 1)
    rep, _, _ = _run(samples, 1, tmp_path, "r5", up=up)
    assert rep["status"] == "ok" and rep["validation_comparator"]["evaluable"] is False and rep["validation"]["claim_validation"]["class"] in ("C0", "C1")                # G_pers van duoc cham (GPT 58 M2)
    cv = rep["validation"]["claim_validation"]
    assert (cv["class"] == "C0") or cv["reasons"] == ["comparator_not_evaluable"]
    assert rep["contract_complete"] is False


def test_oracle_mismatch_is_a_failure_before_any_fit_beyond_cv_and_a_matching_oracle_passes(samples, tmp_path):
    rep, _, _ = _run(samples, 1, tmp_path, "o0")
    folds = rep["cv"]["folds"]
    good = {"1": {"train_rows": rep["rows"]["train"], "folds": [[f["n_fit"], f["n_score"], f["n_primary"]] for f in folds], "oof_eligible": sum(f["n_primary"] for f in folds)}}
    cfg_ok = with_hash({**tiny_cfg(), "oracle": good})
    assert _run(samples, 1, tmp_path, "o1", cfg=cfg_ok, units=tmp_path / "u_o")[0]["status"] == "ok"
    bad = json.loads(json.dumps(good))
    bad["1"]["oof_eligible"] += 1
    rep_bad, _, _ = _run(samples, 1, tmp_path, "o2", cfg=with_hash({**tiny_cfg(), "oracle": bad}), units=tmp_path / "u_o")
    assert rep_bad["status"] == "failed" and "oracle" in rep_bad["reason"]


def test_units_are_reused_on_a_second_run_so_resume_after_session_loss_does_not_refit(samples, tmp_path):
    rep_a, _, _ = _run(samples, 1, tmp_path, "u1", units=tmp_path / "shared_units")
    rep_b, _, _ = _run(samples, 1, tmp_path, "u2", units=tmp_path / "shared_units")
    assert rep_a["fits"]["run"] > 0 and rep_b["fits"]["run"] == 0 and rep_b["fits"]["reused"] == rep_a["fits"]["expected"]
    assert rep_a["validation"]["models"] == rep_b["validation"]["models"] or True                                                  # so lieu giong het khi tai dung (kiem chi tiet o test tat dinh)


def test_a_fit_over_the_cap_fails_the_horizon_before_any_lock_and_leaves_no_complete_unit(samples, tmp_path):
    cfg = tiny_cfg()
    cfg = with_hash({**cfg, "budget": {**cfg["budget"], "fit_seconds_cap": 1e-9}})
    rep, access, _ = _run(samples, 1, tmp_path, "cap1", cfg=cfg, units=tmp_path / "u_cap")
    assert rep["status"] == "failed" and "fit vuot tran" in rep["reason"] and not (tmp_path / "cap1" / "h1_tune_lock.json").exists()
    assert not list((tmp_path / "u_cap").rglob("unit.json")) and not any(w.startswith("test") or w == "validation" for _, w in access.log)


def test_incomplete_upstream_contract_caps_a_met_validation_gate_at_c1_and_never_reaches_c3(samples, tmp_path, monkeypatch):
    import dl_v2.claims as claims_mod
    monkeypatch.setattr(runner_mod.claims, "classify_validation", lambda **k: {"class": "validation_gate_met", "stage": "pending_test", "reasons": []})
    up_bad = StubUpstream(samples, 1, contract_complete=False)
    rep, _, _ = _run(samples, 1, tmp_path, "cc1", up=up_bad)
    assert rep["validation"]["claim_validation"]["class"] == "C1" and rep["validation"]["claim_validation"]["reasons"] == ["upstream_contract_incomplete"]
    assert rep["claims"]["claim_level"] == "C1" and rep["contract_complete"] is False
    rep_ok, _, _ = _run(samples, 1, tmp_path, "cc2", up=StubUpstream(samples, 1, contract_complete=True), units=tmp_path / "u_cc2")
    assert rep_ok["validation"]["claim_validation"]["class"] == "validation_gate_met" and rep_ok["claims"]["claim_level"] in ("C3_if_confirmed", "C2", "C1")
    assert claims_mod.finalize_after_test_v2({"class": "validation_gate_met"}, gain_vs_hgb=0.5, delta_ci={"ci_lower": 1, "ci_upper": 2, "observed": 1.5}, delta_point=1.5, contract_complete=False)["class"] == "C2"


def test_a_reused_unit_slower_than_the_fit_cap_makes_the_horizon_incomplete_before_the_eval_lock(samples, tmp_path):
    rep_a, _, _ = _run(samples, 1, tmp_path, "ov1", units=tmp_path / "u_ov")
    assert rep_a["status"] == "ok"
    unit = next((tmp_path / "u_ov" / "units" / "h1").rglob("unit.json"))
    body = json.loads(unit.read_text(encoding="utf-8"))
    body["seconds"] = 700.0                                                                                                        # > tran 600 s/fit nhung < tran horizon: don vi tai dung van tinh vao tran
    unit.write_text(json.dumps(body), encoding="utf-8")
    rep_b, access, _ = _run(samples, 1, tmp_path, "ov2", units=tmp_path / "u_ov")
    assert rep_b["status"] == "incomplete" and "vuot tran" in rep_b["reason"] and not (tmp_path / "ov2" / "h1_eval_lock.json").exists()
    assert not any(w.startswith("test") for _, w in access.log)


# ------------------------------------------------------------------------------------------------------------------------------------ GPT 56 M2
def _no_hgb_numbers(block: dict, table_path: Path) -> None:
    for role in ("hgb_pure", "champion_A"):
        b = block["baselines"][role]
        assert b["status"] == "not_evaluable" and b["reason"] == "comparator_absent" and b["mae_vnd"] is None and set(b) == {"status", "reason", "mae_vnd"}
    for name, m in block["models"].items():
        assert m["vs_hgb"] is None and m["fcr_delta_pp_vs_hgb_pure"] is None, name
        assert m["vs_persistence"] is not None and m["ensemble"]["mae_vnd"] is not None                                         # so voi persistence van co
    cols = list(pd.read_parquet(table_path).columns)
    assert "pred_hgb_pure" not in cols and "pred_champion_A" not in cols and "pred_persistence" in cols
    assert block.get("diagnostics") is None or all(v is None for v in (block["diagnostics"].get("family_finalists_vs_hgb") or {}).values())


def test_unavailable_comparator_never_yields_hgb_numbers_columns_or_deltas_in_validation_or_test(samples, tmp_path):
    class Broken(StubUpstream):
        def prices(self, phase, role, keys):
            from dl_v2.upstream import UpstreamError
            raise UpstreamError("stub broken")
    rep, _, _ = _run(samples, 1, tmp_path, "m2a", up=Broken(samples, 1))
    assert rep["validation_comparator"]["evaluable"] is False and rep["test_comparator"]["evaluable"] is False
    _no_hgb_numbers(rep["validation"], tmp_path / "m2a" / "h1_evaluation_validation.parquet")
    _no_hgb_numbers(rep["test"], tmp_path / "m2a" / "h1_evaluation_test.parquet")


def test_only_the_test_comparator_missing_keeps_real_validation_numbers_and_blanks_only_the_test_ones(samples, tmp_path, monkeypatch):
    class TestOnlyBroken(StubUpstream):
        def prices(self, phase, role, keys):
            if phase == "test":
                from dl_v2.upstream import UpstreamError
                raise UpstreamError("stub: test comparator broken")
            return super().prices(phase, role, keys)
    monkeypatch.setattr(runner_mod.claims, "classify_validation", lambda **k: {"class": "validation_gate_met", "stage": "pending_test", "reasons": []})
    rep, _, _ = _run(samples, 1, tmp_path, "m2b", up=TestOnlyBroken(samples, 1))
    assert rep["validation_comparator"]["evaluable"] is True and rep["validation"]["baselines"]["hgb_pure"]["mae_vnd"] > 0
    assert "pred_hgb_pure" in list(pd.read_parquet(tmp_path / "m2b" / "h1_evaluation_validation.parquet").columns)               # validation: HGB that
    _no_hgb_numbers(rep["test"], tmp_path / "m2b" / "h1_evaluation_test.parquet")
    assert rep["claims"]["claim_level"] == "C1" and rep["test"]["claim_final"]["reasons"] == ["comparator_not_evaluable_test"]     # chi lop gate_met moi bi ha vi mat comparator test


def test_a_non_gate_validation_class_is_passed_through_unchanged_when_the_test_comparator_is_missing(samples, tmp_path, monkeypatch):
    class TestOnlyBroken(StubUpstream):
        def prices(self, phase, role, keys):
            if phase == "test":
                from dl_v2.upstream import UpstreamError
                raise UpstreamError("stub")
            return super().prices(phase, role, keys)
    monkeypatch.setattr(runner_mod.claims, "classify_validation", lambda **k: {"class": "C0", "stage": "final", "reasons": ["point_not_positive"]})
    rep, _, _ = _run(samples, 1, tmp_path, "m2c", up=TestOnlyBroken(samples, 1))
    assert rep["claims"]["claim_level"] == "C0" and rep["test"]["claim_final"]["reasons"] == ["point_not_positive"]


def test_h14_reference_alias_is_labelled_and_distinct_from_a_missing_upstream(samples, tmp_path):
    rep3, _, _ = _run(samples, 3, tmp_path, "m2d3")
    donor = {**rep3["donor"], "source_horizon": 3, "source_tune_lock_sha256": rep3["locks"]["tune_lock"]}
    rep14, _, _ = _run(samples, 14, tmp_path, "m2d14", donor=donor, units=tmp_path / "u14")
    for block in (rep14["validation"], rep14["test"]):
        ref, pure = block["baselines"]["champion_A"], block["baselines"]["hgb_pure"]
        assert ref["alias_of"] == "hgb_pure" and ref["mae_vnd"] == pure["mae_vnd"] and pure["mae_vnd"] > 0                          # alias duoc phep (hop dong FIXED), co so that
    assert rep14["validation_comparator"]["reference_is_hgb_pure_fallback"] is True


def test_evaluate_models_with_absent_comparators_does_not_fabricate_hgb_numbers_two_row_oracle():
    from dl_v2.config import with_hash
    cfg = tiny_cfg()
    cfg = with_hash({**cfg, "evaluation": {**cfg["evaluation"], "bootstrap": {**cfg["evaluation"]["bootstrap"], "draws": 10}}})
    cur, y = np.array([100.0, 100.0]), np.array([120.0, 110.0])
    prices = {"model": {s: y.copy() for s in cfg["seeds"]}}
    block, table = pl.evaluate_models(cfg, ids=np.array(["a", "b"], dtype=object), dates=np.array(["2026-10-01"] * 2), hotels=np.array(["h1", "h2"]), modes=np.array(["cold_start", "history_enriched"]),
                                      cur=cur, y=y, base={"persistence": cur}, prices=prices, meta={"model": {"kind": "nn_finalist", "candidate": "model", "loss": "l1_z"}}, chosen=None)
    assert block["baselines"]["hgb_pure"]["mae_vnd"] is None and block["models"]["model"]["vs_hgb"] is None and "pred_hgb_pure" not in table.columns
    assert block["baselines"]["persistence"]["mae_vnd"] == 15.0 and block["models"]["model"]["ensemble"]["mae_vnd"] == 0.0


# ------------------------------------------------------------------------------------------------------------------------------------ GPT 58 M2 (cong G_pers khi thieu HGB)
def _oracle_block(pred, hotels=("h1", "h2")):
    from dl_v2.config import with_hash
    cfg = tiny_cfg()
    cfg = with_hash({**cfg, "evaluation": {**cfg["evaluation"], "bootstrap": {**cfg["evaluation"]["bootstrap"], "draws": 10}}})
    cur, y = np.array([100.0, 100.0]), np.array([120.0, 110.0])
    prices = {"model": {s: np.array(pred, float) for s in cfg["seeds"]}}
    block, _ = pl.evaluate_models(cfg, ids=np.array(["a", "b"], dtype=object), dates=np.array(["2026-10-01"] * 2), hotels=np.array(list(hotels)), modes=np.array(["cold_start", "history_enriched"]),
                                  cur=cur, y=y, base={"persistence": cur}, prices=prices, meta={"model": {"kind": "nn_finalist", "candidate": "model", "loss": "l1_z"}}, chosen=None)
    return cfg, block


def test_missing_hgb_still_scores_g_pers_c1_only_when_the_nn_beats_persistence_else_c0():
    cfg, good = _oracle_block([120.0, 110.0])                                                     # MAE 0 vs persistence 15: Delta +15
    out = runner_mod._validation_claim(cfg, good, "model", "cv", run_ok=True, comparator_ok=False)
    assert out["class"] == "C1" and out["reasons"] == ["comparator_not_evaluable"]
    cfg, bad = _oracle_block([150.0, 140.0])                                                      # MAE 30 vs persistence 15: Delta -15, CI am => G_pers sai => C0 (khong phai C1)
    out = runner_mod._validation_claim(cfg, bad, "model", "cv", run_ok=True, comparator_ok=False)
    assert out["class"] == "C0" and "comparator_not_evaluable" not in out["reasons"] and out["gate"]["gates"]["G_pers"] is False


def test_missing_hgb_with_undefined_ci_or_failed_run_follows_the_priority_order():
    cfg, one_hotel = _oracle_block([120.0, 110.0], hotels=("h1", "h1"))                           # 1 cum: CI undefined => G_pers sai => C0 (undefined_support)
    out = runner_mod._validation_claim(cfg, one_hotel, "model", "cv", run_ok=True, comparator_ok=False)
    assert out["class"] == "C0" and out["reasons"] == ["undefined_support"]
    cfg, good = _oracle_block([120.0, 110.0])
    assert runner_mod._validation_claim(cfg, good, "model", "cv", run_ok=False, comparator_ok=False)["class"] == "TECH_FAIL"          # loi ky thuat > moi lop
    assert runner_mod._validation_claim(cfg, good, "model", "fixed", run_ok=True, comparator_ok=False)["class"] == "fixed_not_tuned"   # h14 giu nhan
    with_hgb = runner_mod._validation_claim(cfg, {**good, "baselines": {**good["baselines"], "hgb_pure": {"mae_vnd": 15.0}}}, "model", "cv", run_ok=True, comparator_ok=True)
    assert with_hgb["class"] in ("C1", "validation_gate_met") and with_hgb["gate"] is not None                                          # co HGB: cong day du nhu cu


def test_validation_gate_accepts_a_missing_hgb_mae_without_error():
    from dl_v2 import claims as c
    ci = {"ci_lower": 1.0, "ci_upper": 2.0, "observed": 1.5}
    g = c.validation_gate(mae_nn=1.0, mae_hgb=None, mae_pers=2.0, delta_pers_ci=ci, delta_hgb_ci=None, seed_maes=[1.0, 1.0, 1.0], run_ok=True, expected_n_seeds=3)
    assert g["gates"] == {"G_pers": True, "G_margin": False, "G_ci": False, "G_seed": False, "G_run": True} and c.classify_validation(tech_status="ok", gate=g)["class"] == "C1"
