"""Classification v2 — cung hop dong voi weighted (GPT 54 W1/W2/W3): pin rang buoc luc DOC du doan upstream (receipt+Parquet tu khop van bi tu choi), upstream = ban giao da ky + dung dataset,
audit pham vi rong tren journal root, chi `done` khi chinh lan chay nay cham xong, artifact du doan niem phong duoc nap + xac minh TRUOC marker. Fixture: run hoi quy v4 THAT (khung tong hop)."""
from __future__ import annotations

import hashlib
import json
import shutil

import numpy as np
import pandas as pd
import pytest

import cls_v2.runner as runner_mod
from cls_fixtures import feature_dictionary
from cls_v2.panel import open_panel
from reg_v4.journal import Journal, make_identity
from reg_v4.locks import KEY_COLUMNS, SplitAccess
from reg_v4.verify_run import verify_run_structure
from test_cls_cli import _args, ccli, synth_dir  # noqa: F401  (fixtures + helper)
from test_cls_integration import _access, _go, env  # noqa: F401  (fixture env)
from test_v4_cli import cli  # noqa: F401
from test_v4_verify_run import _rewrite_pred, full_run  # noqa: F401
from v4_fixtures import FEATURES


def _first_role_keys(env, panel, phase="validation"):   # noqa: F811
    role = panel.representative_roles[0]
    f = env["run"] / ("val_pred" if phase == "validation" else "test_pred") / "h1" / (role.replace(":", "__") + ".parquet")
    keys = pd.read_parquet(f)[KEY_COLUMNS]
    return role, keys, np.full(len(keys), 1.0e6)


# ------------------------------------------------------------------------------------------------------------------------------------ W1
@pytest.mark.parametrize("phase", ["validation", "test"])
def test_self_consistent_receipt_and_parquet_replacement_makes_the_panel_unusable_not_silently_different(env, phase):   # noqa: F811
    panel = open_panel(env["run"], 1, env["cfg"])
    assert panel.usable
    role, keys, cur = _first_role_keys(env, panel, phase)
    getter = (lambda: panel.validation_directions(keys, cur, 0.02)) if phase == "validation" else (lambda: panel.test_directions(keys, cur, [role], 0.02))
    assert getter()                                                                                                          # truoc khi doi: doc duoc
    _rewrite_pred(env["run"], phase, role, lambda f: f.assign(pred_price=f["pred_price"] * 1.5), h=1)                       # receipt + Parquet CUNG hop le, nhung KHAC pin
    assert getter() == {} and panel.usable is False and "khac pin" in panel.reason


def test_replacement_after_the_seal_never_changes_the_scored_comparator_and_labels_stay_unread_by_the_swap(env, monkeypatch):   # noqa: F811
    real_seal = SplitAccess.seal_predictions

    def seal_then_swap(self, sha):
        real_seal(self, sha)
        panel = open_panel(env["run"], 1, env["cfg"])
        role = panel.representative_roles[0]
        _rewrite_pred(env["run"], "test", role, lambda f: f.assign(pred_price=f["pred_price"] * 2.0), h=1)
    monkeypatch.setattr(SplitAccess, "seal_predictions", seal_then_swap)
    panel = open_panel(env["run"], 1, env["cfg"])                                                                             # pin xay TRUOC khi bi doi
    rep = runner_mod.run_horizon_cls(_access(env, 1), FEATURES, 1, env["cfg"], panel, env["tmp"] / "swap", dictionary=feature_dictionary())
    assert rep["status"] == "ok" and panel.usable is False and "khac pin" in panel.reason                                     # panel mat dieu kien (C2 khong dung), khong doc gia tri la
    assert rep["claims"]["claim_level"] in ("C0", "C1", "C1_diagnostic", "not_evaluable")


@pytest.mark.parametrize("name", ["report", "eval_lock"])
def test_report_or_eval_lock_changed_between_pin_and_read_makes_the_panel_unusable(env, monkeypatch, name):   # noqa: F811
    import cls_v2.panel as panel_mod
    real = panel_mod.build_pin

    def tamper(run, h, roles):
        pin = real(run, h, roles)
        f = run / f"h{h}_{name}.json"
        d = json.loads(f.read_text(encoding="utf-8"))
        d["ghi_chu_khong_lien_quan"] = 1
        f.write_text(json.dumps(d), encoding="utf-8")                                                                          # doi SAU khi pin da tinh, TRUOC khi doc lai
        return pin
    monkeypatch.setattr(panel_mod, "build_pin", tamper)
    panel = open_panel(env["run"], 1, env["cfg"])
    assert not panel.usable and "upstream_pin_unavailable" in panel.reason and "khac pin" in panel.reason


def test_any_byte_change_to_the_upstream_receipt_makes_the_panel_unusable(env):   # noqa: F811
    panel = open_panel(env["run"], 1, env["cfg"])
    role, keys, cur = _first_role_keys(env, panel, "validation")
    rec = env["run"] / "h1_val_pred_receipt.json"
    d = json.loads(rec.read_text(encoding="utf-8"))
    d["ghi_chu_khong_lien_quan"] = 1                                                                                           # khong doi du lieu nao duoc dung, chi doi byte receipt
    rec.write_text(json.dumps(d), encoding="utf-8")
    assert panel.validation_directions(keys, cur, 0.02) == {} and panel.usable is False and "khac pin" in panel.reason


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
    return run, nb, cfg, meta, verify_run_structure(env["run"])


def test_official_panel_requires_the_signed_delivery_on_the_dataset_being_trained(env, tmp_path):   # noqa: F811
    run, nb, cfg, meta, structure = _signed_setup(env, tmp_path)
    assert open_panel(run, 1, cfg, structure=structure, notebook_manifest=nb, dataset_meta=meta).usable
    assert open_panel(run, 1, cfg, structure=structure, notebook_manifest=nb, dataset_meta=None).reason == "official_missing_dataset_meta"
    for kw, token in ((dict(notebook_manifest=None, dataset_meta=meta), "NOTEBOOK_MANIFEST"), (dict(notebook_manifest=nb, dataset_meta={**meta, "dataset_name": "ds_other"}), "dataset"),
                      (dict(notebook_manifest=nb, dataset_meta={**meta, "samples_content_sha256": "0" * 64}), "dataset")):
        panel = open_panel(run, 1, cfg, structure=structure, **kw)
        assert not panel.usable and panel.reason.startswith("upstream_not_signed_delivery") and token in panel.reason
    bad = json.loads(json.dumps(cfg))
    bad["upstream"]["lineage_aggregate_sha256"] = "b" * 64
    p = open_panel(run, 1, bad, structure=structure, notebook_manifest=nb, dataset_meta=meta)
    assert not p.usable and "lineage" in p.reason


def test_panel_keeps_only_locked_role_specs_and_no_upstream_report(env):   # noqa: F811
    panel = open_panel(env["run"], 1, env["cfg"])
    el = json.loads((env["run"] / "h1_eval_lock.json").read_text(encoding="utf-8"))
    assert panel.role_specs == el["role_specs"] and not hasattr(panel, "report")
    assert "h1_eval_lock.json" in panel.pin["horizon_files"] and "h1_report.json" in panel.pin["horizon_files"]


def test_official_cli_without_the_signed_upstream_arguments_fails_before_any_work(ccli, full_run, synth_dir, tmp_path, capsys):   # noqa: F811
    run, _ = full_run
    args = ["--dataset-dir", str(synth_dir), "--regression-run-dir", str(run), "--mode", "official", "--run-id", "cls_run_x", "--output-root", str(tmp_path / "cout"),
            "--lineage", str(tmp_path / "lineage.json"), "--journal-root", str(tmp_path / "cjr")]
    assert ccli.main(args) == 2
    assert "regression-notebook-manifest" in capsys.readouterr().err and not (tmp_path / "cout").exists() and not (tmp_path / "cjr").exists()
    assert ccli.main([*args, "--regression-notebook-manifest", str(tmp_path / "nb.json")]) == 2


# ------------------------------------------------------------------------------------------------------------------------------------ W2
def _journal(jr, **over):
    ident = make_identity(mode="smoke", config_sha256=over.pop("config_sha256", None), dataset_name="ds_synth", dataset_content_sha256="c" * 64, lineage_aggregate_sha256=None,
                          family=over.pop("family", "classification_v2"))
    return Journal(jr, ident)


def test_sibling_identity_that_opened_the_test_blocks_a_changed_code_run_before_training(ccli, full_run, synth_dir, tmp_path, capsys):   # noqa: F811
    run, _ = full_run
    jr = tmp_path / "cjr"
    sibling = _journal(jr, config_sha256="f" * 64)
    (sibling.dir / "h3.outcomes_opened.json").write_text("{}", encoding="utf-8")
    assert ccli.main(_args(synth_dir, run, tmp_path, "smoke_s1", jr, "--horizons", "1,3")) == 5
    err = capsys.readouterr().err
    assert "AUDIT" in err and "identity khac" in err and not list((tmp_path / "cout").glob("**/smoke_s1*"))


def test_sibling_of_another_family_or_unopened_does_not_block(ccli, full_run, synth_dir, tmp_path):   # noqa: F811
    run, _ = full_run
    jr = tmp_path / "cjr"
    other = _journal(jr, config_sha256="f" * 64, family="weighted_v2")
    (other.dir / "h1.outcomes_opened.json").write_text("{}", encoding="utf-8")
    _journal(jr, config_sha256="e" * 64)
    assert ccli.main(_args(synth_dir, run, tmp_path, "smoke_s2", jr, "--horizons", "1")) == 0


def test_failure_after_the_outcome_read_keeps_opened_never_writes_done_and_next_run_is_audit_without_a_second_read(ccli, full_run, synth_dir, tmp_path, monkeypatch, capsys):   # noqa: F811
    run, _ = full_run
    jr = tmp_path / "cjr"
    reads: list[int] = []
    real = SplitAccess.test_outcomes

    def read_then_fail(self):
        real(self)
        reads.append(1)
        raise runner_mod.ClsFailed("loi sau khi da doc nhan TEST")
    monkeypatch.setattr(SplitAccess, "test_outcomes", read_then_fail)
    assert ccli.main(_args(synth_dir, run, tmp_path, "smoke_e1", jr, "--horizons", "1")) == 5                                # report failed sau marker => AUDIT, khong lap done
    jdir = next(jr.iterdir())
    assert (jdir / "h1.outcomes_opened.json").is_file() and not (jdir / "h1.done.json").exists()
    failed = list((tmp_path / "cout" / "ds_synth").glob("smoke_e1.failed-*/h1_report.json"))
    capsys.readouterr()
    assert ccli.main(_args(synth_dir, run, tmp_path, "smoke_e2", jr, "--horizons", "1")) == 5
    assert reads == [1] and not (tmp_path / "cout" / "ds_synth" / "smoke_e2").exists() and "AUDIT" in capsys.readouterr().err
    assert len(failed) == 1
    rep = json.loads(failed[0].read_text(encoding="utf-8"))
    assert rep["status"] == "failed" and rep["test"]["outcomes_open_attempted"] is True and rep["test"]["opened"] is False


# ------------------------------------------------------------------------------------------------------------------------------------ W3
@pytest.mark.parametrize("damage", ["garbage", "delete"])
def test_a_damaged_sealed_artifact_fails_before_the_marker_so_labels_stay_closed(env, monkeypatch, damage):   # noqa: F811
    real_seal = SplitAccess.seal_predictions
    out = env["tmp"] / f"c_dmg_{damage}"

    def seal_then_damage(self, sha):
        real_seal(self, sha)
        target = next((out / "test_pred" / "h1").glob("*.parquet"))
        target.write_bytes(b"garbage") if damage == "garbage" else target.unlink()
    monkeypatch.setattr(SplitAccess, "seal_predictions", seal_then_damage)
    hook: list[int] = []
    rep, access, _ = _go(env, f"c_dmg_{damage}", before_outcomes=lambda: hook.append(1))
    assert rep["status"] == "failed" and "artifact" in rep["reason"] and hook == [] and "test:outcomes" not in [w for _, w in access.log]


def test_parquet_only_edit_and_a_key_subset_make_the_panel_unusable(env):   # noqa: F811
    panel = open_panel(env["run"], 1, env["cfg"])
    role, keys, cur = _first_role_keys(env, panel, "validation")
    f = env["run"] / "val_pred" / "h1" / (role.replace(":", "__") + ".parquet")
    saved = f.read_bytes()
    frame = pd.read_parquet(f)
    frame["pred_price"] = frame["pred_price"] + 1.0
    frame.to_parquet(f, index=False)                                                                                              # CHI Parquet (receipt giu nguyen)
    assert panel.validation_directions(keys, cur, 0.02) == {} and panel.usable is False and "SHA byte" in panel.reason
    f.write_bytes(saved)
    panel2 = open_panel(env["run"], 1, env["cfg"])
    assert panel2.validation_directions(keys.iloc[:-1], cur[:-1], 0.02) == {} and panel2.usable is False                          # thieu hang so voi upstream: khong inner-join cat


# ------------------------------------------------------------------------------------------------------------------------------------ GPT 56 M1
def test_sibling_without_identity_metadata_but_with_a_marker_blocks_before_any_fit_and_label_read(ccli, full_run, synth_dir, tmp_path, monkeypatch, capsys):   # noqa: F811
    run, _ = full_run
    jr = tmp_path / "cjr"
    sibling = _journal(jr, config_sha256="f" * 64)
    (sibling.dir / "identity.json").unlink()
    (sibling.dir / "h1.outcomes_opened.json").write_text("{}", encoding="utf-8")
    calls: list[int] = []
    monkeypatch.setattr(SplitAccess, "test_outcomes", lambda self: calls.append(1))
    assert ccli.main(_args(synth_dir, run, tmp_path, "smoke_m1", jr, "--horizons", "1")) == 5
    assert "AUDIT" in capsys.readouterr().err and calls == [] and not list((tmp_path / "cout").glob("**/smoke_m1*"))


def test_a_sibling_marker_created_after_the_preflight_but_before_the_hook_is_caught_in_the_hook(ccli, full_run, synth_dir, tmp_path, monkeypatch, capsys):   # noqa: F811
    run, _ = full_run
    jr = tmp_path / "cjr"
    real_seal = SplitAccess.seal_predictions

    def seal_then_sibling(self, sha):
        real_seal(self, sha)
        sib = _journal(jr, config_sha256="f" * 64)
        (sib.dir / "h1.outcomes_opened.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(SplitAccess, "seal_predictions", seal_then_sibling)
    calls: list[int] = []
    real_out = SplitAccess.test_outcomes
    monkeypatch.setattr(SplitAccess, "test_outcomes", lambda self: calls.append(1) or real_out(self))
    assert ccli.main(_args(synth_dir, run, tmp_path, "smoke_m2", jr, "--horizons", "1")) == 5
    assert "AUDIT" in capsys.readouterr().err and calls == []
