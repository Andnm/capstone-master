"""CLI weighted_ext_v1 tren upstream hoi quy THAT (smoke tong hop): C0 khong mo nhan, C1 ep buoc -> marker + done, chay lai khoi phuc, mat phien sau marker => AuditRequired (exit 5), thieu upstream =>
`dependency_unverified`, guard xuyen identity/mode (tien kiem + ngay truoc marker), tu choi mode/run-id/dataset sai, verifier chap nhan run that."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

import wx_v1.runner_ext as rx
from reg_v4.journal import journal_dir_for, make_identity
from reg_v4.locks import SplitAccess
from wx_fixtures import FEATURES, cli, synth_dir, wenv  # noqa: F401  (fixtures)
from wx_v1.verify_run import verify_weighted_ext_run

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_weighted_ext_v1.py"


@pytest.fixture()
def wcli(monkeypatch, wenv):                                                                                       # noqa: F811
    spec = importlib.util.spec_from_file_location("run_weighted_ext_v1_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    n_rows = len(pd.read_parquet(wenv["synth"] / "samples.parquet", columns=["dataset_version"]))
    meta = {"dataset_dir": str(wenv["synth"]), "dataset_name": "ds_synth", "samples_file_sha256": "f" * 64, "samples_content_sha256": "c" * 64, "declared_rows": n_rows, "calendar_sha256": "d" * 64,
            "contract": {"evaluation_horizons": [1, 3, 7, 14], "computed_label_horizons": [1, 3, 7, 14], "purpose": "dev", "sha256": "e" * 64}, "verified_file_sha256": {}}
    monkeypatch.setattr(mod, "verify_dataset", lambda d: meta)
    monkeypatch.setattr(mod, "read_dictionary", lambda d: pd.DataFrame({"column": FEATURES, "group": ["x"] * len(FEATURES)}))
    monkeypatch.setattr(mod, "select_features", lambda dictionary, **k: list(FEATURES))
    monkeypatch.setattr(mod, "environment_manifest", lambda path: (Path(path).write_text("env", encoding="utf-8"), {"environment_sha256": "9" * 64})[1])
    return mod


def _args(env, run_id, jr, *extra, h7=True, run=None):
    r = run or env["run"]
    a = ["--dataset-dir", str(env["synth"]), "--regression-run-dir", str(r), "--reg-config", str(env["tmp"] / "cfg.yaml"), "--mode", "smoke", "--run-id", run_id,
         "--output-root", str(env["tmp"] / "wout"), "--allow-env-drift", "--journal-root", str(jr)]
    if h7:
        a += ["--regression-h7-run-dir", str(r)]
    return a + list(extra)


def _final(env, run_id):
    return env["tmp"] / "wout" / "ds_synth" / run_id


def _force_c1(monkeypatch):
    real = rx.stage1_select
    monkeypatch.setattr(rx, "stage1_select", lambda *a, **k: {**real(*a, **k), "winner": 2.0, "stage1_class": None, "eligible_alphas": [2.0]})
    monkeypatch.setattr(rx, "classify", lambda **k: {"class": "C1", "reason": "forced", "ceiling": "C2"})


def test_smoke_cli_commits_both_horizons_and_the_verifier_accepts_the_real_run(wcli, wenv, capsys):
    jr = wenv["tmp"] / "wjr"
    rc = wcli.main(_args(wenv, "smoke_wx1", jr))
    out = capsys.readouterr().out
    assert rc == 0, out
    final = _final(wenv, "smoke_wx1")
    summary = verify_weighted_ext_run(final, journal_root=jr)
    assert summary["verified"] and summary["horizons"] == [7, 14] and set(summary["statuses"].values()) == {"ok"}
    man = json.loads((final / "run_manifest.json").read_text(encoding="utf-8"))
    assert man["protocol"] == "WX-PROTO-v1" and man["mode"] == "smoke" and man["journal"]["identity"]["family"] == "weighted_ext_v1"
    for h in (7, 14):
        rep = json.loads((final / f"h{h}_report.json").read_text(encoding="utf-8"))
        assert rep["validation"]["parity"]["passed"] and (final / f"h{h}_upstream_pin.json").is_file()
        if rep["verdict"]["class"].startswith("C0"):
            assert rep["test"]["opened"] is False and not (final / f"h{h}_test_lock.json").exists()


def test_forced_c1_marks_both_horizons_done_and_a_rerun_restores_without_refitting(wcli, wenv, monkeypatch, capsys):
    _force_c1(monkeypatch)
    jr = wenv["tmp"] / "wjr"
    assert wcli.main(_args(wenv, "smoke_wx2", jr)) == 0
    jdir = next(jr.iterdir())
    for h in (7, 14):
        assert (jdir / f"h{h}.outcomes_opened.json").is_file() and (jdir / f"h{h}.done.json").is_file()
    ran: list[int] = []
    real = wcli.run_horizon_wx
    monkeypatch.setattr(wcli, "run_horizon_wx", lambda *a, **k: ran.append(1) or real(*a, **k))
    capsys.readouterr()
    assert wcli.main(_args(wenv, "smoke_wx3", jr)) == 0                                                          # run-id moi, journal con => khoi phuc, KHONG chay/cham lai
    assert ran == [] and capsys.readouterr().out.count("khoi phuc tu journal") == 2
    rest = _final(wenv, "smoke_wx3")
    for h in (7, 14):
        assert json.loads((rest / f"h{h}_report.json").read_text(encoding="utf-8"))["test"]["opened"] is True
    assert verify_weighted_ext_run(rest, journal_root=jr)["test_opened_horizons"] == [7, 14]


def test_runtime_lost_after_the_marker_requires_audit_and_a_rerun_never_rescores(wcli, wenv, monkeypatch, capsys):
    _force_c1(monkeypatch)
    jr = wenv["tmp"] / "wjr"
    original = SplitAccess.test_outcomes
    monkeypatch.setattr(SplitAccess, "test_outcomes", lambda self: (_ for _ in ()).throw(RuntimeError("runtime lost")))
    assert wcli.main(_args(wenv, "smoke_wx4", jr, "--horizons", "14")) == 1                                       # mat phien SAU marker
    jdir = next(jr.iterdir())
    assert (jdir / "h14.outcomes_opened.json").is_file() and not (jdir / "h14.done.json").exists()
    monkeypatch.setattr(SplitAccess, "test_outcomes", original)
    capsys.readouterr()
    assert wcli.main(_args(wenv, "smoke_wx5", jr, "--horizons", "14")) == 5                                       # chay lai: AuditRequired, khong cham lai
    assert "AUDIT" in capsys.readouterr().err


def test_a_technical_failure_after_the_marker_is_an_audit_and_never_marks_the_horizon_done(wcli, wenv, monkeypatch, capsys):
    from wx_v1.common import WLFailed
    _force_c1(monkeypatch)
    jr = wenv["tmp"] / "wjr"
    monkeypatch.setattr(SplitAccess, "test_outcomes", lambda self: (_ for _ in ()).throw(WLFailed("loi ky thuat sau marker (bi bat o runner => bao cao failed)")))
    assert wcli.main(_args(wenv, "smoke_wxf1", jr, "--horizons", "14")) == 5                                       # marker da ghi, horizon KHONG cham thanh cong => AuditRequired (khong lap `done`)
    jdir = next(jr.iterdir())
    assert (jdir / "h14.outcomes_opened.json").is_file() and not (jdir / "h14.done.json").exists() and "AUDIT" in capsys.readouterr().err


@pytest.mark.parametrize("variant", ["no_h7_arg", "missing_dir"])
def test_missing_h7_upstream_is_dependency_unverified_h14_still_runs_and_nothing_is_substituted(wcli, wenv, capsys, variant):
    jr = wenv["tmp"] / "wjr"
    extra = ["--regression-h7-run-dir", str(wenv["tmp"] / "khong_co_run_h7")] if variant == "missing_dir" else []
    rc = wcli.main(_args(wenv, "smoke_wx6", jr, *extra, h7=False))
    err = capsys.readouterr().err
    assert rc == 1 and "dependency_unverified" in err and "RUN_RESEARCH_H7" in err
    final = _final(wenv, "smoke_wx6")
    rep7 = json.loads((final / "h7_report.json").read_text(encoding="utf-8"))
    assert rep7["verdict"]["class"] == "dependency_unverified" and rep7["status"] == "failed" and rep7["test"]["opened"] is False and rep7["claims"]["claim_ready"] is False
    assert not any((final / n).exists() for n in ("h7_tune_lock.json", "h7_eval_lock.json", "h7_test_lock.json", "h7_upstream_pin.json", "val_pred/h7", "test_pred/h7"))
    assert json.loads((final / "h14_report.json").read_text(encoding="utf-8"))["status"] == "ok"
    summary = verify_weighted_ext_run(final, journal_root=jr)                                                       # toan ven != contract_complete: run van `verified`
    assert summary["classes"][7] == "dependency_unverified" and summary["statuses"][14] == "ok"


def test_wx_guard_blocks_a_marker_of_another_identity_and_mode_before_any_training(wcli, wenv, capsys):
    jr = wenv["tmp"] / "wjr"
    other = make_identity(mode="wx_official", config_sha256="3" * 64, dataset_name="ds_synth", dataset_content_sha256="c" * 64, lineage_aggregate_sha256="4" * 64, family="weighted_ext_v1")
    d = journal_dir_for(jr, other)
    d.mkdir(parents=True)
    (d / "identity.json").write_text(json.dumps(other), encoding="utf-8")
    (d / "h14.done.json").write_text("{}", encoding="utf-8")                                                       # identity khac (config/lineage/mode khac) da chot h14 cung dataset
    assert wcli.main(_args(wenv, "smoke_wx7", jr)) == 5
    assert "AUDIT" in capsys.readouterr().err and not _final(wenv, "smoke_wx7").exists() and not list((wenv["tmp"] / "wout").glob("**/smoke_wx7*"))


def test_a_marker_at_h3_does_not_block_h7_or_h14(wcli, wenv, capsys):
    jr = wenv["tmp"] / "wjr"
    other = make_identity(mode="official", config_sha256="3" * 64, dataset_name="ds_synth", dataset_content_sha256="c" * 64, lineage_aggregate_sha256="4" * 64, family="weighted_v2")
    d = journal_dir_for(jr, other)
    d.mkdir(parents=True)
    (d / "identity.json").write_text(json.dumps(other), encoding="utf-8")
    (d / "h3.done.json").write_text("{}", encoding="utf-8")                                                        # wd2 da chot h3
    assert wcli.main(_args(wenv, "smoke_wx8", jr)) == 0


def test_a_sibling_marker_appearing_after_the_preflight_and_before_the_hook_is_an_audit_with_no_own_marker(wcli, wenv, monkeypatch, capsys):
    _force_c1(monkeypatch)
    jr = wenv["tmp"] / "wjr"
    other = make_identity(mode="smoke", config_sha256="5" * 64, dataset_name="ds_synth", dataset_content_sha256="c" * 64, lineage_aggregate_sha256="6" * 64, family="weighted_ext_v1")
    real = SplitAccess.seal_predictions

    def seal_then_sibling(self, *a, **k):
        d = journal_dir_for(jr, other)
        d.mkdir(parents=True, exist_ok=True)
        (d / "identity.json").write_text(json.dumps(other), encoding="utf-8")
        (d / "h14.outcomes_opened.json").write_text("{}", encoding="utf-8")                                       # xuat hien SAU tien kiem, TRUOC marker cua identity hien hanh
        return real(self, *a, **k)
    monkeypatch.setattr(SplitAccess, "seal_predictions", seal_then_sibling)
    outcomes: list[int] = []
    real_out = SplitAccess.test_outcomes
    monkeypatch.setattr(SplitAccess, "test_outcomes", lambda self: outcomes.append(1) or real_out(self))
    assert wcli.main(_args(wenv, "smoke_wx9", jr, "--horizons", "14")) == 5
    assert outcomes == [] and not any(p.name.startswith("h14.outcomes_opened") for p in jr.glob("*/h14.outcomes_opened.json") if p.parent.name != journal_dir_for(jr, other).name)


def test_cli_refuses_bad_mode_run_id_dataset_and_horizons(wcli, wenv, monkeypatch, capsys):
    jr = wenv["tmp"] / "wjr"
    with pytest.raises(SystemExit) as exc:
        wcli.main(_args(wenv, "smoke_x", jr, "--mode", "official"))                                                 # argparse: `official` khong thuoc {wx_official, smoke}
    assert exc.value.code == 2
    assert wcli.main([a if a != "smoke_wx10" else "wx10" for a in _args(wenv, "smoke_wx10", jr)]) == 2             # run-id khong smoke_* o mode smoke
    assert wcli.main(_args(wenv, "smoke_wx11", jr, "--horizons", "3")) == 2                                         # horizon ngoai {7,14}
    assert wcli.main(_args(wenv, "smoke_wx12", jr, "--mode", "wx_official")) == 2                                   # wx_official thieu manifest/journal hoi quy ghim
    monkeypatch.setattr(wcli, "verify_dataset", lambda d: {"dataset_name": "ds_20261201_off2", "samples_content_sha256": "c" * 64})
    assert wcli.main(_args(wenv, "smoke_wx13", jr)) == 3                                                           # smoke tren dataset official da ghim bi tu choi
