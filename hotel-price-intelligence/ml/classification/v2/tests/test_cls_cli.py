"""CLI classification v2 tren upstream hoi quy THAT (smoke tong hop): 1,3,14 lien tiep (donor h3 -> h14), khoi phuc tu journal, mat phien sau marker => exit 5, tu choi smoke tren dataset ghim."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

from cls_fixtures import feature_dictionary, install_fake_xgb, make_cls_dataset
from reg_v4.locks import SplitAccess
from test_v4_cli import cli  # noqa: F401  (fixture)
from test_v4_verify_run import full_run  # noqa: F401
from v4_fixtures import FEATURES

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_classification_v2.py"


@pytest.fixture()
def synth_dir(tmp_path):
    d = tmp_path / "ds_synth"
    d.mkdir()
    make_cls_dataset(d / "samples.parquet")
    return d


@pytest.fixture()
def ccli(monkeypatch, synth_dir):
    install_fake_xgb(monkeypatch)
    spec = importlib.util.spec_from_file_location("run_classification_v2_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    n_rows = len(pd.read_parquet(synth_dir / "samples.parquet", columns=["dataset_version"]))
    meta = {"dataset_dir": str(synth_dir), "dataset_name": "ds_synth", "samples_file_sha256": "f" * 64, "samples_content_sha256": "c" * 64, "declared_rows": n_rows, "calendar_sha256": "d" * 64,
            "contract": {"evaluation_horizons": [1, 3, 14], "computed_label_horizons": [1, 3, 7, 14], "purpose": "dev", "sha256": "e" * 64}, "verified_file_sha256": {}}
    monkeypatch.setattr(mod, "verify_dataset", lambda d: meta)
    monkeypatch.setattr(mod, "read_dictionary", lambda d: feature_dictionary())
    monkeypatch.setattr(mod, "select_features", lambda dictionary, **k: list(FEATURES))
    monkeypatch.setattr(mod, "environment_manifest", lambda path: (Path(path).write_text("env", encoding="utf-8"), {"environment_sha256": "9" * 64})[1])
    return mod


def _args(synth_dir, run, tmp_path, run_id, jr, *extra):
    return ["--dataset-dir", str(synth_dir), "--regression-run-dir", str(run), "--reg-config", str(tmp_path / "cfg.yaml"), "--mode", "smoke", "--run-id", run_id,
            "--output-root", str(tmp_path / "cout"), "--allow-env-drift", "--journal-root", str(jr), *extra]


def test_smoke_cli_runs_h1_h3_h14_with_donor_and_marks_each_horizon_done_then_restores(ccli, full_run, synth_dir, tmp_path, monkeypatch, capsys):     # noqa: F811
    run, _ = full_run
    jr = tmp_path / "cjr"
    rc = ccli.main(_args(synth_dir, run, tmp_path, "smoke_c1", jr))
    out = capsys.readouterr().out
    assert rc == 0, out
    final = tmp_path / "cout" / "ds_synth" / "smoke_c1"
    reps = {h: json.loads((final / f"h{h}_report.json").read_text(encoding="utf-8")) for h in (1, 3, 14)}
    assert [reps[h]["status"] for h in (1, 3, 14)] == ["ok", "ok", "ok"] and reps[14]["branch"] == "fixed" and reps[14]["claims"]["claim_level"] == "fixed_not_tuned"
    tune14 = json.loads((final / "h14_tune_lock.json").read_text(encoding="utf-8"))
    assert tune14["donor"]["candidate_id"] == reps[3]["donor"]["candidate_id"]
    jdir = next(jr.iterdir())
    assert all((jdir / f"h{h}.done.json").is_file() and (jdir / f"h{h}.outcomes_opened.json").is_file() for h in (1, 3, 14))
    ran: list[int] = []
    real = ccli.run_horizon_cls
    monkeypatch.setattr(ccli, "run_horizon_cls", lambda *a, **k: ran.append(1) or real(*a, **k))
    capsys.readouterr()
    assert ccli.main(_args(synth_dir, run, tmp_path, "smoke_c2", jr)) == 0                                    # run-id moi, journal con => khoi phuc het, khong chay/cham lai
    assert ran == [] and capsys.readouterr().out.count("khoi phuc tu journal") == 3
    again = json.loads((tmp_path / "cout" / "ds_synth" / "smoke_c2" / "h14_report.json").read_text(encoding="utf-8"))
    assert again["claims"]["claim_level"] == "fixed_not_tuned"


def test_runtime_lost_after_marker_requires_audit_and_a_rerun_never_rescores(ccli, full_run, synth_dir, tmp_path, monkeypatch, capsys):             # noqa: F811
    run, _ = full_run
    jr = tmp_path / "cjr"
    original = SplitAccess.test_outcomes
    monkeypatch.setattr(SplitAccess, "test_outcomes", lambda self: (_ for _ in ()).throw(RuntimeError("runtime lost")))
    assert ccli.main(_args(synth_dir, run, tmp_path, "smoke_c3", jr, "--horizons", "1")) == 1
    jdir = next(jr.iterdir())
    assert (jdir / "h1.outcomes_opened.json").is_file() and not (jdir / "h1.done.json").exists()
    monkeypatch.setattr(SplitAccess, "test_outcomes", original)
    capsys.readouterr()
    assert ccli.main(_args(synth_dir, run, tmp_path, "smoke_c4", jr, "--horizons", "1")) == 5
    assert "AUDIT" in capsys.readouterr().err


def test_unusable_upstream_does_not_stop_the_run_and_cli_refuses_smoke_on_pinned_dataset(ccli, full_run, synth_dir, tmp_path, monkeypatch, capsys):    # noqa: F811
    run, _ = full_run
    assert ccli.main(_args(synth_dir, tmp_path / "nowhere", tmp_path, "smoke_c5", tmp_path / "cjr5", "--horizons", "1")) in (0, 2)
    monkeypatch.setattr(ccli, "verify_dataset", lambda d: {"dataset_name": "ds_20261201_off2", "samples_content_sha256": "c" * 64})
    assert ccli.main(_args(synth_dir, run, tmp_path, "smoke_c6", tmp_path / "cjr6", "--horizons", "1")) == 3
    assert ccli.main([*_args(synth_dir, run, tmp_path, "c7", tmp_path / "cjr7")]) == 2                        # run-id khong smoke_* o mode smoke
