"""CLI DL v2 (smoke tong hop, CPU): 1,3,14 lien tiep (donor h3 -> h14), journal done + khoi phuc, mat phien sau marker => exit 5, audit pham vi rong, official thieu tham so => exit 2."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pandas as pd
import pytest
import yaml

from dl_fixtures import tiny_cfg
from dl_v2.common import DLFailed
from dl_v2.features import BASE_FEATURES
from reg_v4.journal import Journal, make_identity
from reg_v4.locks import SplitAccess
from synth import write_synth

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_dl_v2.py"


@pytest.fixture(scope="module")
def ds_dir(tmp_path_factory):
    d = tmp_path_factory.mktemp("dscli") / "ds_synth"
    write_synth(d, (1, 3, 14), n_hotels=8, n_days=110, seed=0, offsets=(30, 60, 100), bounds=(29, 44, 66, 74))
    return d


@pytest.fixture()
def cfg_file(tmp_path):
    cfg = tiny_cfg()
    p = tmp_path / "tiny.yaml"
    p.write_text(yaml.safe_dump({k: v for k, v in cfg.items() if k != "config_sha256"}), encoding="utf-8")
    return p


@pytest.fixture()
def dcli(monkeypatch, ds_dir):
    spec = importlib.util.spec_from_file_location("run_dl_v2_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    n_rows = len(pd.read_parquet(ds_dir / "samples.parquet", columns=["dataset_version"]))
    meta = {"dataset_dir": str(ds_dir), "dataset_name": "ds_synth", "samples_file_sha256": "f" * 64, "samples_content_sha256": "c" * 64, "declared_rows": n_rows, "calendar_sha256": "d" * 64,
            "contract": {"evaluation_horizons": [1, 3, 14], "computed_label_horizons": [1, 3, 7, 14], "purpose": "dev", "sha256": "e" * 64}, "verified_file_sha256": {}}
    monkeypatch.setattr(mod, "verify_dataset", lambda d: meta)
    monkeypatch.setattr(mod, "read_dictionary", lambda d: pd.DataFrame({"column": list(BASE_FEATURES), "group": ["x"] * len(BASE_FEATURES)}))
    monkeypatch.setattr(mod, "select_features", lambda dictionary, **k: list(BASE_FEATURES))
    monkeypatch.setattr(mod, "environment_manifest", lambda path: (Path(path).write_text("env", encoding="utf-8"), {"environment_sha256": "9" * 64})[1])
    monkeypatch.setattr(mod.selftest, "run_selftest", lambda cfg, device, static_dim=80: {"passed": True, "families": {}})        # self-test that duoc test rieng (test_selftest)
    return mod


def _args(ds_dir, tmp_path, cfg_file, run_id, jr, *extra):
    run = tmp_path / "no_regression_run"                                                                                          # upstream khong co => comparator not_evaluable (khong chan chay)
    return ["--dataset-dir", str(ds_dir), "--regression-run-dir", str(run), "--config", str(cfg_file), "--reg-config", str(tmp_path / "cfg.yaml"), "--mode", "smoke", "--run-id", run_id,
            "--output-root", str(tmp_path / "dout"), "--device", "cpu", "--journal-root", str(jr), "--units-root", str(tmp_path / "units"), *extra]


@pytest.fixture()
def reg_cfg_file(tmp_path):
    from tests_helpers import write_small_cfg
    write_small_cfg(tmp_path / "cfg.yaml")


def test_smoke_cli_runs_h1_h3_h14_with_donor_marks_done_then_restores_without_refitting(dcli, ds_dir, cfg_file, reg_cfg_file, tmp_path, monkeypatch, capsys):
    jr = tmp_path / "djr"
    rc = dcli.main(_args(ds_dir, tmp_path, cfg_file, "smoke_d1", jr))
    cap = capsys.readouterr()
    final = tmp_path / "dout" / "ds_synth" / "smoke_d1"
    assert rc in (0, 1) and final.exists(), (rc, cap.out[-800:], cap.err[-1500:])                                                   # upstream khong co => contract_complete=false nhung status ok
    reps = {h: json.loads((final / f"h{h}_report.json").read_text(encoding="utf-8")) for h in (1, 3, 14)}
    assert [reps[h]["status"] for h in (1, 3, 14)] == ["ok", "ok", "ok"] and reps[14]["branch"] == "fixed" and reps[14]["claims"]["claim_level"] == "fixed_not_tuned"
    tune14 = json.loads((final / "h14_tune_lock.json").read_text(encoding="utf-8"))
    assert tune14["donor"]["candidate"] == reps[3]["donor"]["candidate"]
    assert all(r["validation_comparator"]["evaluable"] is False for r in reps.values())                                              # khong thay the comparator
    jdir = next(jr.iterdir())
    assert all((jdir / f"h{h}.done.json").is_file() and (jdir / f"h{h}.outcomes_opened.json").is_file() for h in (1, 3, 14))
    ran: list[int] = []
    real = dcli.run_horizon_dl
    monkeypatch.setattr(dcli, "run_horizon_dl", lambda *a, **k: ran.append(1) or real(*a, **k))
    capsys.readouterr()
    dcli.main(_args(ds_dir, tmp_path, cfg_file, "smoke_d2", jr))
    assert ran == [] and capsys.readouterr().out.count("khoi phuc tu journal") == 3
    from dl_v2.verify_run import verify_dl_run
    restored = tmp_path / "dout" / "ds_synth" / "smoke_d2"
    assert verify_dl_run(restored, journal_root=jr)["statuses"] == {1: "ok", 3: "ok", 14: "ok"}                                    # run khoi phuc van TU XAC MINH duoc (checkpoint lay lai tu kho don vi)


def test_runtime_lost_after_the_marker_requires_audit_and_a_rerun_never_rescores(dcli, ds_dir, cfg_file, reg_cfg_file, tmp_path, monkeypatch, capsys):
    jr = tmp_path / "djr"
    original = SplitAccess.test_outcomes
    monkeypatch.setattr(SplitAccess, "test_outcomes", lambda self: (_ for _ in ()).throw(RuntimeError("runtime lost")))
    assert dcli.main(_args(ds_dir, tmp_path, cfg_file, "smoke_d3", jr, "--horizons", "1")) == 1
    jdir = next(jr.iterdir())
    assert (jdir / "h1.outcomes_opened.json").is_file() and not (jdir / "h1.done.json").exists()
    monkeypatch.setattr(SplitAccess, "test_outcomes", original)
    capsys.readouterr()
    assert dcli.main(_args(ds_dir, tmp_path, cfg_file, "smoke_d4", jr, "--horizons", "1")) == 5
    assert "AUDIT" in capsys.readouterr().err


def test_failure_after_the_outcome_read_keeps_opened_never_writes_done_and_next_run_is_audit_without_a_second_read(dcli, ds_dir, cfg_file, reg_cfg_file, tmp_path, monkeypatch, capsys):
    jr = tmp_path / "djr"
    reads: list[int] = []
    real = SplitAccess.test_outcomes

    def read_then_fail(self):
        real(self)
        reads.append(1)
        raise DLFailed("loi sau khi da doc nhan TEST")
    monkeypatch.setattr(SplitAccess, "test_outcomes", read_then_fail)
    assert dcli.main(_args(ds_dir, tmp_path, cfg_file, "smoke_d5", jr, "--horizons", "1")) == 5
    jdir = next(jr.iterdir())
    assert (jdir / "h1.outcomes_opened.json").is_file() and not (jdir / "h1.done.json").exists()
    failed = list((tmp_path / "dout" / "ds_synth").glob("smoke_d5.failed-*/h1_report.json"))
    capsys.readouterr()
    assert dcli.main(_args(ds_dir, tmp_path, cfg_file, "smoke_d6", jr, "--horizons", "1")) == 5
    assert reads == [1] and not (tmp_path / "dout" / "ds_synth" / "smoke_d6").exists() and "AUDIT" in capsys.readouterr().err
    assert len(failed) == 1
    rep = json.loads(failed[0].read_text(encoding="utf-8"))
    assert rep["status"] == "failed" and rep["test"]["outcomes_open_attempted"] is True and rep["test"]["opened"] is False


def test_sibling_identity_that_opened_the_test_blocks_a_changed_code_run_before_training(dcli, ds_dir, cfg_file, reg_cfg_file, tmp_path, capsys):
    jr = tmp_path / "djr"
    sib = Journal(jr, make_identity(mode="smoke", config_sha256="f" * 64, dataset_name="ds_synth", dataset_content_sha256="c" * 64, lineage_aggregate_sha256=None, family="dl_v2"))
    (sib.dir / "h3.outcomes_opened.json").write_text("{}", encoding="utf-8")
    assert dcli.main(_args(ds_dir, tmp_path, cfg_file, "smoke_s1", jr, "--horizons", "1,3")) == 5
    err = capsys.readouterr().err
    assert "AUDIT" in err and "identity khac" in err and not list((tmp_path / "dout").glob("**/smoke_s1*"))


def test_official_cli_without_the_signed_upstream_arguments_or_with_cpu_fails_before_any_work(dcli, ds_dir, tmp_path, capsys):
    args = ["--dataset-dir", str(ds_dir), "--regression-run-dir", str(tmp_path / "r"), "--mode", "official", "--run-id", "dl_run_x", "--output-root", str(tmp_path / "dout"),
            "--lineage", str(tmp_path / "lineage.json"), "--journal-root", str(tmp_path / "djr")]
    assert dcli.main(args) == 2 and "regression-notebook-manifest" in capsys.readouterr().err and not (tmp_path / "dout").exists()
    full = [*args, "--regression-notebook-manifest", str(tmp_path / "nb.json"), "--regression-journal-root", str(tmp_path / "rjr")]
    assert dcli.main([*full, "--device", "cpu"]) == 2                                                                                # official bat buoc GPU
    assert dcli.main([*full, "--allow-env-drift"]) == 2                                                                              # official khong cho phep drift


def test_smoke_refuses_the_pinned_official_dataset_and_dry_plan_prints_402(dcli, ds_dir, cfg_file, reg_cfg_file, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(dcli, "verify_dataset", lambda d: {"dataset_name": "ds_20261201_off2", "samples_content_sha256": "c" * 64})
    assert dcli.main(_args(ds_dir, tmp_path, cfg_file, "smoke_p1", tmp_path / "djr")) == 3
    capsys.readouterr()
    assert dcli.main(["--dry-plan"]) == 0
    assert json.loads(capsys.readouterr().out)["total"] == 402


def test_restore_fails_closed_when_a_registered_checkpoint_is_missing_or_changed_in_the_unit_store(dcli, ds_dir, cfg_file, reg_cfg_file, tmp_path, capsys):
    jr = tmp_path / "djr"
    assert dcli.main(_args(ds_dir, tmp_path, cfg_file, "smoke_r1", jr, "--horizons", "1")) in (0, 1)
    ckpt = next((tmp_path / "units" / "units" / "h1").rglob("weights.pt"))
    saved = ckpt.read_bytes()
    ckpt.write_bytes(b"x" + saved[1:])                                                                                             # doi byte trong kho don vi
    capsys.readouterr()
    assert dcli.main(_args(ds_dir, tmp_path, cfg_file, "smoke_r2", jr, "--horizons", "1")) == 1
    assert "khac SHA da khoa" in capsys.readouterr().err
    ckpt.unlink()
    assert dcli.main(_args(ds_dir, tmp_path, cfg_file, "smoke_r3", jr, "--horizons", "1")) == 1
    assert "thieu trong kho don vi" in capsys.readouterr().err


# ------------------------------------------------------------------------------------------------------------------------------------ GPT 56 M1
def test_sibling_without_identity_metadata_but_with_a_marker_blocks_before_any_fit_and_label_read(dcli, ds_dir, cfg_file, reg_cfg_file, tmp_path, monkeypatch, capsys):
    jr = tmp_path / "djr"
    sib = Journal(jr, make_identity(mode="smoke", config_sha256="f" * 64, dataset_name="ds_synth", dataset_content_sha256="c" * 64, lineage_aggregate_sha256=None, family="dl_v2"))
    (sib.dir / "identity.json").unlink()
    (sib.dir / "h1.outcomes_opened.json").write_text("{}", encoding="utf-8")
    calls: list[int] = []
    monkeypatch.setattr(SplitAccess, "test_outcomes", lambda self: calls.append(1))
    assert dcli.main(_args(ds_dir, tmp_path, cfg_file, "smoke_m1", jr, "--horizons", "1")) == 5
    assert "AUDIT" in capsys.readouterr().err and calls == [] and not list((tmp_path / "dout").glob("**/smoke_m1*"))


def test_a_sibling_marker_created_after_the_preflight_but_before_the_hook_is_caught_in_the_hook(dcli, ds_dir, cfg_file, reg_cfg_file, tmp_path, monkeypatch, capsys):
    jr = tmp_path / "djr"
    real_seal = SplitAccess.seal_predictions

    def seal_then_sibling(self, sha):
        real_seal(self, sha)
        sib = Journal(jr, make_identity(mode="smoke", config_sha256="f" * 64, dataset_name="ds_synth", dataset_content_sha256="c" * 64, lineage_aggregate_sha256=None, family="dl_v2"))
        (sib.dir / "h1.outcomes_opened.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(SplitAccess, "seal_predictions", seal_then_sibling)
    calls: list[int] = []
    real_out = SplitAccess.test_outcomes
    monkeypatch.setattr(SplitAccess, "test_outcomes", lambda self: calls.append(1) or real_out(self))
    assert dcli.main(_args(ds_dir, tmp_path, cfg_file, "smoke_m2", jr, "--horizons", "1")) == 5
    assert "AUDIT" in capsys.readouterr().err and calls == []
