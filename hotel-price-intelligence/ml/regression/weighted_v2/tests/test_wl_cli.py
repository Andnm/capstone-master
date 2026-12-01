"""CLI weighted_v2 tren upstream hoi quy THAT (smoke tong hop): C0 khong mo nhan, C1 ep buoc -> marker + done, chay lai khoi phuc, mat phien sau marker => AuditRequired (exit 5)."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

import wl_v2.runner as runner_mod
from reg_v4.journal import Journal
from reg_v4.locks import SplitAccess
from test_v4_cli import cli, synth_dir  # noqa: F401  (fixtures)
from test_v4_verify_run import full_run  # noqa: F401
from v4_fixtures import FEATURES

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_weighted_v2.py"


@pytest.fixture()
def wcli(monkeypatch, synth_dir):                                                                         # noqa: F811
    spec = importlib.util.spec_from_file_location("run_weighted_v2_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    n_rows = len(pd.read_parquet(synth_dir / "samples.parquet", columns=["dataset_version"]))
    meta = {"dataset_dir": str(synth_dir), "dataset_name": "ds_synth", "samples_file_sha256": "f" * 64, "samples_content_sha256": "c" * 64, "declared_rows": n_rows, "calendar_sha256": "d" * 64,
            "contract": {"evaluation_horizons": [1, 3, 14], "computed_label_horizons": [1, 3, 7, 14], "purpose": "dev", "sha256": "e" * 64}, "verified_file_sha256": {}}
    monkeypatch.setattr(mod, "verify_dataset", lambda d: meta)
    monkeypatch.setattr(mod, "read_dictionary", lambda d: pd.DataFrame({"column": FEATURES, "group": ["x"] * len(FEATURES)}))
    monkeypatch.setattr(mod, "select_features", lambda dictionary, **k: list(FEATURES))
    monkeypatch.setattr(mod, "environment_manifest", lambda path: (Path(path).write_text("env", encoding="utf-8"), {"environment_sha256": "9" * 64})[1])
    return mod


def _args(env_dir, run, tmp_path, run_id, jr, *extra):
    reg_cfg = tmp_path / "cfg.yaml"
    return ["--dataset-dir", str(env_dir), "--regression-run-dir", str(run), "--reg-config", str(reg_cfg), "--mode", "smoke", "--run-id", run_id, "--output-root", str(tmp_path / "wout"),
            "--allow-env-drift", "--journal-root", str(jr), "--horizons", "1", *extra]


def _force_c1(monkeypatch):
    real = runner_mod.stage1_select
    monkeypatch.setattr(runner_mod, "stage1_select", lambda *a, **k: {**real(*a, **k), "winner": 2.0, "stage1_class": None, "eligible_alphas": [2.0]})
    monkeypatch.setattr(runner_mod, "classify", lambda **k: {"class": "C1", "reason": "forced", "ceiling": "C2"})


def test_smoke_cli_c0_commits_a_run_without_opening_test_labels_and_leaves_no_journal_marker(wcli, full_run, synth_dir, tmp_path, capsys):   # noqa: F811
    run, _ = full_run
    jr = tmp_path / "wjr"
    rc = wcli.main(_args(synth_dir, run, tmp_path, "smoke_w1", jr))
    out = capsys.readouterr().out
    assert rc == 0, out
    final = tmp_path / "wout" / "ds_synth" / "smoke_w1"
    rep = json.loads((final / "h1_report.json").read_text(encoding="utf-8"))
    assert rep["status"] == "ok" and rep["validation"]["parity"]["passed"] and (final / "h1_upstream_pin.json").is_file()
    if rep["verdict"]["class"].startswith("C0"):
        assert rep["test"]["opened"] is False and not list(next(jr.iterdir()).glob("h1.*.json"))


def test_forced_c1_marks_journal_done_and_a_rerun_restores_without_refitting(wcli, full_run, synth_dir, tmp_path, monkeypatch, capsys):          # noqa: F811
    _force_c1(monkeypatch)
    run, _ = full_run
    jr = tmp_path / "wjr"
    assert wcli.main(_args(synth_dir, run, tmp_path, "smoke_w2", jr)) == 0
    jdir = next(jr.iterdir())
    assert (jdir / "h1.outcomes_opened.json").is_file() and (jdir / "h1.done.json").is_file()
    ran: list[int] = []
    real = wcli.run_horizon_wl
    monkeypatch.setattr(wcli, "run_horizon_wl", lambda *a, **k: ran.append(1) or real(*a, **k))
    capsys.readouterr()
    assert wcli.main(_args(synth_dir, run, tmp_path, "smoke_w3", jr)) == 0                               # run-id moi, journal con => khoi phuc, KHONG chay/cham lai
    assert ran == [] and "khoi phuc tu journal" in capsys.readouterr().out
    rest = json.loads((tmp_path / "wout" / "ds_synth" / "smoke_w3" / "h1_report.json").read_text(encoding="utf-8"))
    assert rest["status"] == "ok" and rest["test"]["opened"] is True


def test_runtime_lost_after_the_marker_requires_audit_and_a_rerun_never_rescores(wcli, full_run, synth_dir, tmp_path, monkeypatch, capsys):    # noqa: F811
    _force_c1(monkeypatch)
    run, _ = full_run
    jr = tmp_path / "wjr"
    original = SplitAccess.test_outcomes
    monkeypatch.setattr(SplitAccess, "test_outcomes", lambda self: (_ for _ in ()).throw(RuntimeError("runtime lost")))
    assert wcli.main(_args(synth_dir, run, tmp_path, "smoke_w4", jr)) == 1                              # mat phien SAU marker
    assert (next(jr.iterdir()) / "h1.outcomes_opened.json").is_file() and not (next(jr.iterdir()) / "h1.done.json").exists()
    monkeypatch.setattr(SplitAccess, "test_outcomes", original)
    capsys.readouterr()
    assert wcli.main(_args(synth_dir, run, tmp_path, "smoke_w5", jr)) == 5                              # chay lai: AuditRequired, khong cham lai
    assert "AUDIT" in capsys.readouterr().err


def test_cli_refuses_official_without_lineage_or_journal_and_smoke_on_pinned_name(wcli, full_run, synth_dir, tmp_path, monkeypatch, capsys):   # noqa: F811
    run, _ = full_run
    args = _args(synth_dir, run, tmp_path, "smoke_w6", tmp_path / "wjr")
    bad_id = [a if a != "smoke_w6" else "w6" for a in args]
    assert wcli.main(bad_id) == 2                                                                        # run-id khong smoke_* o mode smoke
    monkeypatch.setattr(wcli, "verify_dataset", lambda d: {"dataset_name": "ds_20261201_off2", "samples_content_sha256": "c" * 64})
    assert wcli.main(args) == 3                                                                          # smoke tren dataset official da ghim bi tu choi
