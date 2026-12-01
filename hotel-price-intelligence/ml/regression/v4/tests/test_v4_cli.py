"""Test CLI train_models_v4 (smoke tren dataset tong hop, tu choi smoke tren dataset da ghim, official can lineage, run-id/mode guard, giao dich run)."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

from training.run_transaction import verify_run_dir

from reg_v4.contract import load_config_v4
from reg_v4.lineage import build_lineage
from test_v4_campaign import _samples
from v4_fixtures import FEATURES

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "train_models_v4.py"


@pytest.fixture(scope="module")
def cli():
    spec = importlib.util.spec_from_file_location("train_models_v4_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def synth_dir(tmp_path):
    d = tmp_path / "ds_synth"
    d.mkdir()
    _samples(d / "samples.parquet")
    return d


def _patch(cli, monkeypatch, synth_dir, *, name="ds_synth", content="c" * 64, purpose="dev", horizons=(1, 3, 14), computed=(1, 3, 7, 14)):
    n_rows = len(pd.read_parquet(synth_dir / "samples.parquet", columns=["dataset_version"]))
    meta = {"dataset_dir": str(synth_dir), "dataset_name": name, "samples_file_sha256": "f" * 64, "samples_content_sha256": content, "declared_rows": n_rows, "calendar_sha256": "d" * 64,
            "contract": {"evaluation_horizons": list(horizons), "computed_label_horizons": list(computed), "purpose": purpose, "sha256": "e" * 64}, "verified_file_sha256": {}}
    monkeypatch.setattr(cli, "verify_dataset", lambda d: meta)
    monkeypatch.setattr(cli, "verify_dataset_tree", lambda d, **k: {"verified": True})        # cay dataset co test rieng (test_v4_dataset_check)
    monkeypatch.setattr(cli, "read_dictionary", lambda d: pd.DataFrame({"column": FEATURES, "group": ["x"] * len(FEATURES)}))
    monkeypatch.setattr(cli, "select_features", lambda dictionary, **k: list(FEATURES))
    monkeypatch.setattr(cli, "environment_manifest", lambda path: (Path(path).write_text("env", encoding="utf-8"), {"environment_sha256": "9" * 64})[1])
    return meta


def _base_args(synth_dir, tmp_path, *extra):
    return ["--dataset-dir", str(synth_dir), "--output-root", str(tmp_path / "out"), "--allow-env-drift", *extra]


def test_smoke_run_on_synthetic_dataset_commits_a_verified_run(cli, monkeypatch, synth_dir, tmp_path, capsys):
    _patch(cli, monkeypatch, synth_dir)
    import reg_v4.campaign as campaign_mod
    monkeypatch.setattr(campaign_mod, "_dataset_summary", lambda meta, d, h: {"dataset_name": "ds_synth", "evaluation_horizons": [1, 3, 14], "sufficiency_status": "primary_eligible"})
    cfg_path = tmp_path / "cfg.yaml"
    from tests_helpers import write_small_cfg
    write_small_cfg(cfg_path)
    rc = cli.main(_base_args(synth_dir, tmp_path, "--mode", "smoke", "--run-id", "smoke_a", "--device", "cpu", "--config", str(cfg_path)))
    out = capsys.readouterr()
    assert rc == 0, out.err
    run = tmp_path / "out" / "ds_synth" / "smoke_a"
    assert verify_run_dir(run) == []
    manifest = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))
    assert manifest["state"] == "pass" and manifest["smoke"] is True and manifest["claim_level"] == "smoke_not_results" and manifest["horizons_requested"] == [1, 3, 14]
    assert {"hgb_pure_manifest.json", "comparator_snapshot.json", "LINEAGE.json", "h1_report.json", "h14_report.json"} <= {p.name for p in run.iterdir()}
    assert "h1: status=ok" in out.out and "h14: status=ok branch=fixed" in out.out


def test_smoke_refuses_the_pinned_official_dataset(cli, monkeypatch, synth_dir, tmp_path, capsys):
    cfg = load_config_v4()
    _patch(cli, monkeypatch, synth_dir, name=cfg["dataset_pin"]["dataset_version"], content=cfg["dataset_pin"]["content_sha256"], purpose="official", horizons=(1, 3, 14))
    rc = cli.main(_base_args(synth_dir, tmp_path, "--mode", "smoke", "--run-id", "smoke_x"))
    assert rc == 3 and "KHONG duoc chay tren dataset official" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("args,code,token", [(["--mode", "smoke", "--run-id", "run_1"], 2, "smoke_"), (["--mode", "official", "--run-id", "smoke_1"], 2, "smoke_"),
                                             (["--mode", "official", "--run-id", "r1", "--smoke-n-iter", "2"], 2, "--smoke"), (["--mode", "official", "--run-id", "r1", "--horizons", "9"], 2, "horizons")])
def test_argument_guards(cli, monkeypatch, synth_dir, tmp_path, capsys, args, code, token):
    _patch(cli, monkeypatch, synth_dir)
    assert cli.main(_base_args(synth_dir, tmp_path, *args)) == code
    assert token in capsys.readouterr().err


def test_official_requires_pinned_dataset_and_lineage(cli, monkeypatch, synth_dir, tmp_path, capsys):
    cfg = load_config_v4()
    _patch(cli, monkeypatch, synth_dir)                                                                    # ten dataset khong khop ghim
    assert cli.main(_base_args(synth_dir, tmp_path, "--mode", "official", "--run-id", "r1")) == 3
    assert "khong khop ghim" in capsys.readouterr().err
    _patch(cli, monkeypatch, synth_dir, name=cfg["dataset_pin"]["dataset_version"], content=cfg["dataset_pin"]["content_sha256"], purpose="official", horizons=(1, 3, 14))
    assert cli.main(_base_args(synth_dir, tmp_path, "--mode", "official", "--run-id", "r2")) == 3         # dung dataset nhung thieu lineage
    assert "--lineage bat buoc" in capsys.readouterr().err
    code_root = tmp_path / "code"
    (code_root / "pkgx").mkdir(parents=True)
    (code_root / "pkgx" / "a.py").write_text("A = 1\n", encoding="utf-8")
    lin = build_lineage(code_root=code_root, relative_files=["pkgx/a.py"], family="regression_v4", delivery_id="dlv", config_sha256="0" * 64, dataset_pin={}, protocol={}, env_policy={}, source={})
    lpath = tmp_path / "lineage.json"
    lpath.write_text(json.dumps(lin), encoding="utf-8")
    rc = cli.main(_base_args(synth_dir, tmp_path, "--mode", "official", "--run-id", "r3", "--lineage", str(lpath), "--code-root", str(code_root)))
    assert rc == 3 and "config_sha256" in capsys.readouterr().err                                         # lineage ghim config khac config dang dung
    assert not (tmp_path / "out" / cfg["dataset_pin"]["dataset_version"]).exists()


def test_existing_run_dir_is_refused(cli, monkeypatch, synth_dir, tmp_path, capsys):
    _patch(cli, monkeypatch, synth_dir)
    (tmp_path / "out" / "ds_synth" / "smoke_dup").mkdir(parents=True)
    assert cli.main(_base_args(synth_dir, tmp_path, "--mode", "smoke", "--run-id", "smoke_dup")) == 2
    assert "da ton tai" in capsys.readouterr().err


def test_smoke_cli_with_real_dataset_verification_on_a_valid_synthetic_dataset(cli, tmp_path, capsys):
    from v3_fixtures import make_v3_dataset
    from tests_helpers import write_small_cfg
    ds = make_v3_dataset(tmp_path / "datasets", version="ds_v4smoke", n_hotels=30, evaluation_horizons=(1,))
    cfg_path = tmp_path / "cfg.yaml"
    write_small_cfg(cfg_path)
    rc = cli.main(["--dataset-dir", str(ds), "--output-root", str(tmp_path / "out"), "--allow-env-drift", "--mode", "smoke", "--run-id", "smoke_real", "--device", "cpu",
                   "--config", str(cfg_path), "--horizons", "1"])
    out = capsys.readouterr()
    assert rc == 0, out.err
    run = tmp_path / "out" / "ds_v4smoke" / "smoke_real"
    assert verify_run_dir(run) == []
    rep = json.loads((run / "h1_report.json").read_text(encoding="utf-8"))
    assert rep["status"] == "ok" and rep["dataset"]["contract_purpose"] == "dev" and rep["primary_selection"]["primary_requires_seen_hotel"] is True
    assert rep["features"]["n"] == len(FEATURES) and len(rep["test"]["table"]) >= 3


def test_cli_journal_wiring_restores_on_a_new_run_id_and_exit_5_on_audit(cli, monkeypatch, synth_dir, tmp_path, capsys):
    import reg_v4.campaign as campaign_mod
    from tests_helpers import write_small_cfg
    _patch(cli, monkeypatch, synth_dir)
    monkeypatch.setattr(campaign_mod, "_dataset_summary", lambda meta, d, h: {"dataset_name": "ds_synth", "evaluation_horizons": [1, 3, 14], "sufficiency_status": "primary_eligible"})
    cfg_path = tmp_path / "cfg.yaml"
    write_small_cfg(cfg_path)
    common = ["--mode", "smoke", "--device", "cpu", "--config", str(cfg_path), "--horizons", "1,14", "--journal-root", str(tmp_path / "drive_journal")]
    assert cli.main(_base_args(synth_dir, tmp_path, "--run-id", "smoke_j1", *common)) == 0
    capsys.readouterr()
    assert cli.main(_base_args(synth_dir, tmp_path, "--run-id", "smoke_j2", *common)) == 0                  # RUN_ID moi, cung journal => khoi phuc
    run2 = tmp_path / "out" / "ds_synth" / "smoke_j2"
    assert verify_run_dir(run2) == [] and (run2 / "test_pred" / "h1" / "hgb_pure.parquet").is_file()
    journals = list((tmp_path / "drive_journal").iterdir())
    assert len(journals) == 1
    (journals[0] / "h14.done.json").rename(journals[0] / "h14.done.json.bak")
    (journals[0] / "h14.outcomes_opened.json").write_text("{}", encoding="utf-8")                           # gia lap: da mo nhan nhung khong hoan tat
    rc = cli.main(_base_args(synth_dir, tmp_path, "--run-id", "smoke_j3", *common))
    assert rc == 5 and "AUDIT" in capsys.readouterr().err
    failed = [p for p in (tmp_path / "out" / "ds_synth").iterdir() if p.name.startswith("smoke_j3.failed")]
    assert failed


def test_official_modes_require_a_journal_root(cli, monkeypatch, synth_dir, tmp_path, capsys):
    cfg = load_config_v4()
    _patch(cli, monkeypatch, synth_dir, name=cfg["dataset_pin"]["dataset_version"], content=cfg["dataset_pin"]["content_sha256"], purpose="official", horizons=(1, 3, 14))
    monkeypatch.setattr(cli, "verify_lineage", lambda *a, **k: {"verified": True, "aggregate_sha256": "a" * 64})
    lin = tmp_path / "lineage.json"
    lin.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(cli, "check_environment", lambda *a, **k: {"status": "pinned", "fingerprint": "f"})
    rc = cli.main(["--dataset-dir", str(synth_dir), "--output-root", str(tmp_path / "out"), "--mode", "official", "--run-id", "r1", "--lineage", str(lin)])
    assert rc == 2 and "--journal-root bat buoc" in capsys.readouterr().err
