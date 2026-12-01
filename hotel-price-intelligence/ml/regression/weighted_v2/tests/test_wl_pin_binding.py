"""GPT 54 (weighted_v2 r1): W1 pin rang buoc luc DOC (receipt+Parquet tu khop van bi tu choi), upstream = ban giao da ky + dung dataset; W2 audit pham vi rong + chi `done` khi chinh lan chay nay cham xong;
W3 baseline = hgb_pure upstream (khong phai control) va cham tu artifact da xac minh TRUOC marker; W4 bang chan doan da dang ky. Fixture: run hoi quy v4 THAT (khung tong hop)."""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import wl_v2.runner as runner_mod
from family_common.upstream_pin import PinError, build_pin, load_pinned_prediction
from reg_v4.journal import Journal, make_identity
from reg_v4.locks import KEY_COLUMNS, SplitAccess
from reg_v4.verify_run import verify_run_structure
from test_v4_cli import cli, synth_dir  # noqa: F401  (fixtures)
from test_v4_verify_run import _rewrite_pred, full_run  # noqa: F401
from test_wl_cli import _args, _force_c1, wcli  # noqa: F401  (fixtures + helper)
from test_wl_integration import _access, _force_winner, _go, env  # noqa: F401  (fixture env)
from v4_fixtures import FEATURES
from wl_v2.common import WLFailed
from wl_v2.diagnostics import day_cluster_bootstrap, diagnostic_bundle, group_table, strata_diagnostic
from wl_v2.runner import parity
from wl_v2.selection import compare_to_baseline
from wl_v2.upstream import UpstreamError, UpstreamHorizon, open_upstream
from wl_v2.weights import event_mask


def _keys(env, phase="validation"):
    f = env["run"] / ("val_pred" if phase == "validation" else "test_pred") / "h1" / "hgb_pure.parquet"
    return pd.read_parquet(f)[KEY_COLUMNS]


# ------------------------------------------------------------------------------------------------------------------------------------ W1
@pytest.mark.parametrize("phase", ["validation", "test"])
def test_self_consistent_receipt_and_parquet_replacement_is_rejected_by_the_pin_not_just_the_content_checks(env, phase):   # noqa: F811
    up = open_upstream(env["run"], 1, env["cfg"], FEATURES)
    keys = _keys(env, phase)
    getter = up.val_prices if phase == "validation" else up.test_prices
    base = getter(keys)
    _rewrite_pred(env["run"], phase, "hgb_pure", lambda f: f.assign(pred_price=f["pred_price"] + 1.0), h=1)               # receipt + Parquet CUNG hop le, nhung KHAC pin
    with pytest.raises(UpstreamError, match="khac pin"):
        getter(keys)
    assert base.shape[0] == len(keys)


def test_replacing_the_upstream_test_prediction_after_the_seal_fails_before_the_marker_and_never_opens_labels(env, monkeypatch):   # noqa: F811
    _force_winner(monkeypatch)
    real_seal = SplitAccess.seal_predictions

    def seal_then_swap(self, sha):
        real_seal(self, sha)
        _rewrite_pred(env["run"], "test", "hgb_pure", lambda f: f.assign(pred_price=f["pred_price"] + 1e-7), h=1)       # lech nho (trong dung sai parity!) nhung receipt+Parquet doi cung luc
    monkeypatch.setattr(SplitAccess, "seal_predictions", seal_then_swap)
    hook: list[int] = []
    rep, access, _ = _go(env, "w_swap", before_outcomes=lambda: hook.append(1))
    assert rep["status"] == "failed" and "khac pin" in rep["verdict"]["reason"] and hook == [] and "test:outcomes" not in [w for _, w in access.log]


def test_upstream_adapter_keeps_no_full_report_and_takes_routing_from_the_pinned_eval_lock(env, tmp_path):   # noqa: F811
    up = open_upstream(env["run"], 1, env["cfg"], FEATURES)
    assert not hasattr(up, "report")                                                                                         # khong giu bao cao upstream (co diem test)
    assert "h1_eval_lock.json" in up.pin["horizon_files"] and "h1_report.json" in up.pin["horizon_files"]
    assert up.routing_for_model() is None                                                                                    # fixture: khong co chinh sach routing cho hgb_pure => chi chan doan, khong suy dien
    structure = verify_run_structure(env["run"])
    run = tmp_path / "routing_run"
    shutil.copytree(env["run"], run)
    el_path = run / "h1_eval_lock.json"
    el = json.loads(el_path.read_text(encoding="utf-8"))
    el.setdefault("routing", {})[up.hgb_pure["model_name"]] = {"cold_start": False, "history_enriched": True}
    el_path.write_text(json.dumps(el), encoding="utf-8")                                                                      # pin duoc xay tren ban sao nay: routing doc tu eval-lock da ghim
    up2 = open_upstream(run, 1, env["cfg"], FEATURES, structure=structure)
    assert up2.routing_for_model() == {"cold_start": False, "history_enriched": True}


def test_any_byte_change_to_the_receipt_or_a_parquet_only_edit_or_a_tampered_pin_is_rejected(env):   # noqa: F811
    up = open_upstream(env["run"], 1, env["cfg"], FEATURES)
    keys = _keys(env, "validation")
    rec = env["run"] / "h1_val_pred_receipt.json"
    original = rec.read_bytes()
    d = json.loads(original.decode("utf-8"))
    d["ghi_chu_khong_lien_quan"] = 1                                                                                           # khong doi du lieu nao duoc dung, chi doi byte receipt
    rec.write_text(json.dumps(d), encoding="utf-8")
    with pytest.raises(UpstreamError, match="khac pin"):
        up.val_prices(keys)
    rec.write_bytes(original)
    up.val_prices(keys)                                                                                                         # khoi phuc dung byte => lai hop le
    f = env["run"] / "val_pred" / "h1" / "hgb_pure.parquet"
    frame = pd.read_parquet(f)
    frame["pred_price"] = frame["pred_price"] + 1.0
    saved = f.read_bytes()
    frame.to_parquet(f, index=False)                                                                                           # CHI Parquet (receipt giu nguyen)
    with pytest.raises(PinError, match="SHA byte"):
        load_pinned_prediction(env["run"], 1, "validation", "hgb_pure", up.pin, keys)
    f.write_bytes(saved)
    bad_pin = json.loads(json.dumps(up.pin))
    bad_pin["receipts"]["validation"]["hgb_pure"]["sha256"] = "0" * 64                                                         # pin tu mau thuan voi receipt (receipt_files van dung)
    with pytest.raises(PinError, match="muc receipt"):
        load_pinned_prediction(env["run"], 1, "validation", "hgb_pure", bad_pin, keys)


def test_content_checks_hold_even_when_the_pin_is_rebuilt_on_a_tampered_upstream(env):   # noqa: F811
    keys = _keys(env, "validation")
    _rewrite_pred(env["run"], "validation", "hgb_pure", lambda f: f.assign(pred_price=np.inf), h=1)
    with pytest.raises(PinError, match="huu han"):
        load_pinned_prediction(env["run"], 1, "validation", "hgb_pure", build_pin(env["run"], 1, ["hgb_pure"]), keys)         # pin moi khop upstream hong: noi dung van bi tu choi
    _rewrite_pred(env["run"], "validation", "hgb_pure", lambda f: f.assign(pred_price=1.0), h=1)
    _rewrite_pred(env["run"], "validation", "hgb_pure", lambda f: pd.concat([f.iloc[:1], f.iloc[:-1]], ignore_index=True), h=1)
    with pytest.raises(PinError, match="khoa trung"):
        load_pinned_prediction(env["run"], 1, "validation", "hgb_pure", build_pin(env["run"], 1, ["hgb_pure"]), keys)


def _signed_setup(env, tmp):   # noqa: F811
    run = tmp / "signed_run"
    shutil.copytree(env["run"], run)
    (run / "LINEAGE.json").write_text(json.dumps({"aggregate_sha256": "a" * 64}), encoding="utf-8")
    nb = tmp / "NOTEBOOK_MANIFEST.json"
    nb.write_text(json.dumps({"delivery_id": "d3_test"}), encoding="utf-8")
    rm = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))
    cfg = json.loads(json.dumps(env["cfg"]))
    cfg["upstream"].update(notebook_manifest_sha256=hashlib.sha256(nb.read_bytes()).hexdigest(), lineage_aggregate_sha256="a" * 64)
    meta = {"dataset_name": rm["dataset"]["dataset_name"], "samples_content_sha256": rm["dataset"]["samples_content_sha256"]}
    structure = verify_run_structure(env["run"])
    return run, nb, cfg, meta, structure


def test_official_upstream_must_be_the_signed_delivery_on_the_dataset_being_trained(env, tmp_path):   # noqa: F811
    run, nb, cfg, meta, structure = _signed_setup(env, tmp_path)
    ok = open_upstream(run, 1, cfg, FEATURES, structure=structure, notebook_manifest=nb, dataset_meta=meta)
    assert ok.h == 1
    with pytest.raises(UpstreamError, match="NOTEBOOK_MANIFEST"):
        open_upstream(run, 1, cfg, FEATURES, structure=structure, notebook_manifest=None, dataset_meta=meta)
    with pytest.raises(UpstreamError, match="dataset_meta"):
        open_upstream(run, 1, cfg, FEATURES, structure=structure, notebook_manifest=nb, dataset_meta=None)
    other = tmp_path / "OTHER_MANIFEST.json"
    other.write_text(json.dumps({"delivery_id": "d3_other"}), encoding="utf-8")                                             # manifest khac ban da ky
    with pytest.raises(UpstreamError, match="NOTEBOOK_MANIFEST"):
        open_upstream(run, 1, cfg, FEATURES, structure=structure, notebook_manifest=other, dataset_meta=meta)
    with pytest.raises(UpstreamError, match="dataset"):
        open_upstream(run, 1, cfg, FEATURES, structure=structure, notebook_manifest=nb, dataset_meta={**meta, "samples_content_sha256": "0" * 64})
    with pytest.raises(UpstreamError, match="dataset"):
        open_upstream(run, 1, cfg, FEATURES, structure=structure, notebook_manifest=nb, dataset_meta={**meta, "dataset_name": "ds_other"})
    bad_lineage = json.loads(json.dumps(cfg))
    bad_lineage["upstream"]["lineage_aggregate_sha256"] = "b" * 64
    with pytest.raises(UpstreamError, match="lineage"):
        open_upstream(run, 1, bad_lineage, FEATURES, structure=structure, notebook_manifest=nb, dataset_meta=meta)


def test_official_cli_without_the_signed_upstream_arguments_fails_before_any_work(wcli, full_run, synth_dir, tmp_path, capsys):   # noqa: F811
    run, _ = full_run
    args = ["--dataset-dir", str(synth_dir), "--regression-run-dir", str(run), "--mode", "official", "--run-id", "wl_run_x", "--output-root", str(tmp_path / "wout"),
            "--lineage", str(tmp_path / "lineage.json"), "--journal-root", str(tmp_path / "wjr")]
    assert wcli.main(args) == 2
    assert "regression-notebook-manifest" in capsys.readouterr().err and not (tmp_path / "wout").exists() and not (tmp_path / "wjr").exists()
    assert wcli.main([*args, "--regression-notebook-manifest", str(tmp_path / "nb.json")]) == 2                              # van thieu journal-root cua hoi quy
    assert not (tmp_path / "wout").exists()


def test_load_pinned_prediction_rejects_wrong_keys_columns_duplicates_and_nonpositive_prices(env, tmp_path):   # noqa: F811
    up = open_upstream(env["run"], 1, env["cfg"], FEATURES)
    keys = _keys(env, "validation")
    good = load_pinned_prediction(env["run"], 1, "validation", "hgb_pure", up.pin, keys)
    assert good.shape == (len(keys),) and np.isfinite(good).all()
    shuffled = keys.sample(frac=1.0, random_state=1).reset_index(drop=True)                                                  # thu tu khac: tra mang THEO thu tu `expected_keys`
    again = load_pinned_prediction(env["run"], 1, "validation", "hgb_pure", up.pin, shuffled)
    assert np.array_equal(pd.Series(good, index=keys["warehouse_record_id"].astype(str)).loc[shuffled["warehouse_record_id"].astype(str)].to_numpy(), again)
    with pytest.raises(PinError, match="khong khop khung|khoa"):
        load_pinned_prediction(env["run"], 1, "validation", "hgb_pure", up.pin, keys.iloc[:-1])                                # thieu hang so voi upstream: khong inner-join cat
    with pytest.raises(PinError, match="role"):
        load_pinned_prediction(env["run"], 1, "validation", "khong_co_vai_tro", up.pin, keys)
    with pytest.raises(PinError, match="phase"):
        load_pinned_prediction(env["run"], 1, "dev", "hgb_pure", up.pin, keys)


# ------------------------------------------------------------------------------------------------------------------------------------ W2
def _journal_for(wcli, jr, **over):   # noqa: F811
    cfg_sha = None
    ident = make_identity(mode="smoke", config_sha256=over.pop("config_sha256", cfg_sha), dataset_name="ds_synth", dataset_content_sha256="c" * 64, lineage_aggregate_sha256=None,
                          family=over.pop("family", "weighted_v2"))
    return Journal(jr, ident)


def test_sibling_identity_that_opened_the_test_blocks_a_changed_code_run_before_training(wcli, full_run, synth_dir, tmp_path, capsys):   # noqa: F811
    run, _ = full_run
    jr = tmp_path / "wjr"
    sibling = _journal_for(wcli, jr, config_sha256="f" * 64)                                                                  # code/config cu da mo nhan o horizon 1
    (sibling.dir / "h1.outcomes_opened.json").write_text("{}", encoding="utf-8")
    assert wcli.main(_args(synth_dir, run, tmp_path, "smoke_s1", jr)) == 5
    err = capsys.readouterr().err
    assert "AUDIT" in err and "identity khac" in err
    assert not list((tmp_path / "wout").glob("**/smoke_s1*"))                                                         # chua tao thu muc run, chua train


def test_a_sibling_of_another_family_or_without_an_opened_marker_does_not_block(wcli, full_run, synth_dir, tmp_path):   # noqa: F811
    run, _ = full_run
    jr = tmp_path / "wjr"
    other = _journal_for(wcli, jr, config_sha256="f" * 64, family="classification_v2")
    (other.dir / "h1.outcomes_opened.json").write_text("{}", encoding="utf-8")
    _journal_for(wcli, jr, config_sha256="e" * 64)                                                                             # cung ho nhung chua mo nhan
    assert wcli.main(_args(synth_dir, run, tmp_path, "smoke_s2", jr)) == 0


def test_error_after_the_outcome_read_keeps_opened_never_writes_done_and_the_next_run_is_audit_without_a_second_read(wcli, full_run, synth_dir, tmp_path, monkeypatch, capsys):   # noqa: F811
    _force_c1(monkeypatch)
    run, _ = full_run
    jr = tmp_path / "wjr"
    reads: list[int] = []
    real = SplitAccess.test_outcomes

    def read_then_fail(self):
        real(self)
        reads.append(1)
        raise WLFailed("loi sau khi da doc nhan TEST")
    monkeypatch.setattr(SplitAccess, "test_outcomes", read_then_fail)
    assert wcli.main(_args(synth_dir, run, tmp_path, "smoke_e1", jr)) == 5                                                     # report failed sau marker => AUDIT, khong lap done
    jdir = next(jr.iterdir())
    assert (jdir / "h1.outcomes_opened.json").is_file() and not (jdir / "h1.done.json").exists()
    failed_report = list((tmp_path / "wout" / "ds_synth").glob("smoke_e1.failed-*/h1_report.json"))
    capsys.readouterr()
    assert wcli.main(_args(synth_dir, run, tmp_path, "smoke_e2", jr)) == 5                                                     # lan sau: audit TRUOC khi train
    assert reads == [1] and not (tmp_path / "wout" / "ds_synth" / "smoke_e2").exists() and "AUDIT" in capsys.readouterr().err
    assert len(failed_report) == 1                                                                                             # bang chung bao cao that bai duoc giu
    rep = json.loads(failed_report[0].read_text(encoding="utf-8"))
    assert rep["test"]["outcomes_open_attempted"] is True and rep["test"]["opened"] is False and rep["status"] == "failed"


def test_c0_horizon_never_completes_a_journal_marker_and_a_failed_pre_marker_run_writes_nothing(wcli, full_run, synth_dir, tmp_path, monkeypatch):   # noqa: F811
    run, _ = full_run
    jr = tmp_path / "wjr"
    real = runner_mod.classify
    monkeypatch.setattr(runner_mod, "classify", lambda **k: {**real(**k), "class": "C0-VAL", "reason": "forced_c0"})
    assert wcli.main(_args(synth_dir, run, tmp_path, "smoke_c0", jr)) == 0
    assert not list(next(jr.iterdir()).glob("h1.*.json"))


# ------------------------------------------------------------------------------------------------------------------------------------ W3
def test_two_row_oracle_parity_passes_but_the_guard_depends_on_which_baseline_is_used():
    cur, y = np.array([100.0, 100.0]), np.array([100.0, 110.0])
    upstream = np.array([102.0, 100.0])
    control = np.array([np.nextafter(102.0, np.inf), 100.0])
    winner = np.array([np.nextafter(102.0, np.inf), 108.0])
    changed = event_mask(y, cur, 0.02)
    assert parity(control, upstream, {"atol": 1e-6, "rtol": 1e-10})["passed"]
    vs_up = compare_to_baseline(y, cur, upstream, winner, changed, tol_rel=1e-12, threshold=0.02)
    vs_ctrl = compare_to_baseline(y, cur, control, winner, changed, tol_rel=1e-12, threshold=0.02)
    assert vs_up["eligible"] != vs_ctrl["eligible"]                                                                            # thay baseline control cho hgb_pure doi ket qua guard


def test_test_guard_is_scored_against_the_pinned_upstream_array_not_the_control_and_from_loaded_artifacts(env, monkeypatch):   # noqa: F811
    _force_winner(monkeypatch)
    calls: list[tuple] = []
    real_cmp = runner_mod.compare_to_baseline
    monkeypatch.setattr(runner_mod, "compare_to_baseline", lambda *a, **k: (calls.append(a), real_cmp(*a, **k))[1])
    real_tp = UpstreamHorizon.test_prices
    shifted: dict = {}

    def tp(self, keys):
        shifted["v"] = real_tp(self, keys) + 1e-7                                                                              # lech trong dung sai parity nhung KHAC control
        return shifted["v"]
    monkeypatch.setattr(UpstreamHorizon, "test_prices", tp)
    rep, _, _ = _go(env, "w_base")
    assert rep["status"] == "ok" and rep["test"]["opened"] is True
    base_arg, arm_arg = calls[-1][2], calls[-1][3]
    pred = env["tmp"] / "w_base" / "test_pred" / "h1"
    ctrl = pd.read_parquet(pred / "control_alpha1.parquet")["pred_price"].to_numpy(float)
    win = pd.read_parquet(pred / "weighted_alpha_star.parquet")["pred_price"].to_numpy(float)
    assert np.array_equal(base_arg, shifted["v"]) and not np.array_equal(base_arg, ctrl) and np.array_equal(np.sort(arm_arg), np.sort(win))


@pytest.mark.parametrize("damage", ["garbage", "delete"])
def test_a_damaged_sealed_artifact_fails_before_the_marker_so_labels_stay_closed(env, monkeypatch, damage):   # noqa: F811
    _force_winner(monkeypatch)
    real_seal = SplitAccess.seal_predictions
    target = env["tmp"] / f"w_dmg_{damage}" / "test_pred" / "h1" / "weighted_alpha_star.parquet"

    def seal_then_damage(self, sha):
        real_seal(self, sha)
        target.write_bytes(b"garbage") if damage == "garbage" else target.unlink()
    monkeypatch.setattr(SplitAccess, "seal_predictions", seal_then_damage)
    hook: list[int] = []
    rep, access, _ = _go(env, f"w_dmg_{damage}", before_outcomes=lambda: hook.append(1))
    assert rep["status"] == "failed" and "artifact" in rep["verdict"]["reason"] and hook == []
    assert "test:outcomes" not in [w for _, w in access.log] and rep["test"]["opened"] is False


# ------------------------------------------------------------------------------------------------------------------------------------ W4
def _tables_sum_to_n(strata, n):
    for key, tab in strata.items():
        if isinstance(tab, list):
            assert sum(r["n"] for r in tab) == n, key


def test_oof_and_validation_diagnostics_are_registered_descriptive_and_never_part_of_the_locks(env, monkeypatch):   # noqa: F811
    _force_winner(monkeypatch)
    rep, _, _ = _go(env, "w_diag")
    oof = rep["stage1"]["diagnostics"]
    assert set(oof) == {"alpha2_vs_alpha1", "alpha4_vs_alpha1", "alpha8_vs_alpha1", "ones_vs_alpha1"}
    for b in oof.values():
        _tables_sum_to_n(b["strata"], rep["stage1"]["oof_eligible"])
        assert set(b["strata"]) >= {"price_change_kind", "extreme", "inference_mode", "lead_time_bucket", "city", "observation_day"}
        assert all("delta_leave_one_out" in r for r in b["per_day"]) and "net_error_reduction_total" in b["concentration"] and b["note"]
    val = rep["validation"]["diagnostics"]
    assert set(val) == {"ones_vs_alpha1", "winner_vs_alpha1"} and "n_clusters" in val["winner_vs_alpha1"]["day_cluster_iid_bootstrap"]
    _tables_sum_to_n(val["winner_vs_alpha1"]["strata"], rep["rows"]["validation"])
    assert "diagnostics" not in json.dumps(json.loads((env["tmp"] / "w_diag" / "h1_eval_lock.json").read_text(encoding="utf-8")))     # chan doan KHONG nam trong khoa/selector
    tst = rep["test"]["diagnostics"]["weighted_vs_hgb_pure"]
    _tables_sum_to_n(tst["strata"], rep["rows"]["test"])


def test_without_a_weighted_winner_only_real_arms_are_reported_and_test_stays_closed(env, monkeypatch):   # noqa: F811
    real = runner_mod.stage1_select
    monkeypatch.setattr(runner_mod, "stage1_select", lambda *a, **k: {**real(*a, **k), "winner": 1.0, "stage1_class": "C0-OOF", "eligible_alphas": []})
    rep, access, _ = _go(env, "w_c0diag")
    assert rep["verdict"]["class"] == "C0-OOF" and set(rep["validation"]["diagnostics"]) == {"ones_vs_alpha1"} and rep["test"]["opened"] is False
    assert not any(w.startswith("test") for _, w in access.log)


def test_diagnostic_helpers_report_n_and_undefined_clearly_and_fail_loudly_on_missing_columns():
    df = pd.DataFrame({"inference_mode": ["a", "a", "b"], "lead_time_bucket": ["x", "y", "x"], "city": ["c"] * 3, "vn_observation_date": ["2026-10-01"] * 3})
    y, cur = np.array([100.0, 110.0, 300.0]), np.array([100.0, 100.0, 100.0])
    pb, pa = np.array([100.0, 100.0, 100.0]), np.array([101.0, 105.0, 250.0])
    ch = event_mask(y, cur, 0.02)
    s = strata_diagnostic(df, y, cur, pb, pa, ch)
    assert {r["group"]: r["n"] for r in s["price_change_kind"]} == {"exact_unchanged": 1, "changed_gt_2pct": 2} and {r["group"]: r["n"] for r in s["extreme"]} == {"extreme": 1, "ordinary": 2}
    boot = day_cluster_bootstrap(df, pb, pa, y, {"n": 50, "seed": 1, "percentiles": [2.5, 97.5]})
    assert boot["status"] == "undefined" and boot["reason"] == "fewer_than_2_clusters" and boot["ci_lower"] is None                # 1 ngay: khong co CI, noi ro
    with pytest.raises(KeyError):
        strata_diagnostic(df.drop(columns=["city"]), y, cur, pb, pa, ch)
    with pytest.raises(ValueError):
        strata_diagnostic(df.iloc[:2], y, cur, pb, pa, ch)
    assert group_table(["g", "g"], np.array([1.0, 3.0]), np.array([2.0, 2.0]))[0] == {"group": "g", "n": 2, "mae_base": 2.0, "mae_arm": 2.0, "sum_ae_delta": 0.0}
    assert diagnostic_bundle(df, y, cur, pb, pa, ch, ["h1", "h1", "h2"])["n"] == 3


# ------------------------------------------------------------------------------------------------------------------------------------ GPT 56 M1
def test_sibling_without_identity_metadata_but_with_a_marker_blocks_before_any_fit_and_label_read(wcli, full_run, synth_dir, tmp_path, monkeypatch, capsys):   # noqa: F811
    run, _ = full_run
    jr = tmp_path / "wjr"
    sibling = _journal_for(wcli, jr, config_sha256="f" * 64)
    (sibling.dir / "identity.json").unlink()                                                                                   # mat metadata nhung con marker
    (sibling.dir / "h1.outcomes_opened.json").write_text("{}", encoding="utf-8")
    calls: list[int] = []
    monkeypatch.setattr(SplitAccess, "test_outcomes", lambda self: calls.append(1))
    fits: list[int] = []
    real_fit = runner_mod.fit_arm
    monkeypatch.setattr(runner_mod, "fit_arm", lambda *a, **k: fits.append(1) or real_fit(*a, **k))
    assert wcli.main(_args(synth_dir, run, tmp_path, "smoke_m1", jr)) == 5
    assert "AUDIT" in capsys.readouterr().err and calls == [] and fits == [] and not list((tmp_path / "wout").glob("**/smoke_m1*"))


def test_a_sibling_marker_created_after_the_preflight_but_before_the_hook_is_caught_in_the_hook(wcli, full_run, synth_dir, tmp_path, monkeypatch, capsys):   # noqa: F811
    _force_c1(monkeypatch)
    run, _ = full_run
    jr = tmp_path / "wjr"
    real_seal = SplitAccess.seal_predictions

    def seal_then_sibling(self, sha):
        real_seal(self, sha)
        sib = _journal_for(wcli, jr, config_sha256="f" * 64)
        (sib.dir / "h1.outcomes_opened.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(SplitAccess, "seal_predictions", seal_then_sibling)
    calls: list[int] = []
    real_out = SplitAccess.test_outcomes
    monkeypatch.setattr(SplitAccess, "test_outcomes", lambda self: calls.append(1) or real_out(self))
    assert wcli.main(_args(synth_dir, run, tmp_path, "smoke_m2", jr)) == 5
    assert "AUDIT" in capsys.readouterr().err and calls == []
    own = [d for d in jr.iterdir() if not (d / "h1.outcomes_opened.json").exists() or (d / "h1.done.json").exists()]
    assert all(not (d / "h1.outcomes_opened.json").exists() for d in own)                                                     # khong tao marker cua identity hien hanh
