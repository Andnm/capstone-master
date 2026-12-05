"""Proof lien moi truong (GPT 48): artifact upstream SINH o moi truong hoi quy (scikit-learn 1.6.1/pandas 2.2.3, venv ghim) duoc DOC + XAC MINH + dung lam panel trong moi truong classification
(scikit-learn 1.7.2/pandas 2.3.3). Fixture sinh bang `GEN_UPSTREAM_FIXTURE=1 <venv ghim>/python -m pytest tests/test_cls_upstream_crossenv.py -k generate` (khong chay mac dinh)."""
from __future__ import annotations

import importlib.metadata as md
import json
import os
import shutil
from pathlib import Path

import pandas as pd
import pytest

import cls_v2.runner as runner_mod
from cls_fixtures import feature_dictionary, install_fake_xgb, make_cls_dataset, small_cls_cfg
from cls_v2.data import ClsLazyHorizonData
from cls_v2.panel import open_panel
from reg_v4.contract import load_config_v4
from reg_v4.locks import SplitAccess
from reg_v4.verify_run import verify_regression_run
from test_v4_cli import cli  # noqa: F401
from test_v4_verify_run import full_run  # noqa: F401
from v4_fixtures import FEATURES

# `upstream_regpin` (cu) sinh khi `row_key_hash` con dung xuong dong cua Windows nen khoa hang khong con khop; test lien moi truong doc ban sinh lai voi LF.
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "upstream_regpin_lf"
RUN_NAME = "smoke_full"


@pytest.fixture()
def synth_dir(tmp_path):
    d = tmp_path / "ds_synth"
    d.mkdir()
    make_cls_dataset(d / "samples.parquet")
    return d


@pytest.mark.skipif(os.environ.get("GEN_UPSTREAM_FIXTURE") != "1", reason="chi sinh fixture khi duoc yeu cau (moi truong hoi quy ghim)")
def test_generate_upstream_fixture_in_the_regression_environment(full_run, tmp_path):                       # noqa: F811
    run, jr = full_run
    if FIXTURE.exists():
        shutil.rmtree(FIXTURE)
    (FIXTURE).mkdir(parents=True)
    shutil.copytree(run, FIXTURE / RUN_NAME)
    shutil.copytree(jr, FIXTURE / "_journal")
    shutil.copy(tmp_path / "cfg.yaml", FIXTURE / "cfg.yaml")
    env = {n: md.version(n) for n in ("scikit-learn", "pandas", "numpy", "pyarrow")}
    (FIXTURE / "ENV.json").write_text(json.dumps(env, indent=1), encoding="utf-8")


@pytest.mark.skipif(not (FIXTURE / "ENV.json").is_file(), reason="chua co fixture upstream sinh o moi truong hoi quy")
def test_upstream_generated_in_regression_env_is_verified_and_used_as_panel_in_classification_env(synth_dir, tmp_path, monkeypatch):
    env_gen = json.loads((FIXTURE / "ENV.json").read_text(encoding="utf-8"))
    env_now = {n: md.version(n) for n in env_gen}
    assert env_gen["scikit-learn"] == "1.6.1" and env_gen["pandas"] == "2.2.3"                              # fixture THAT su sinh o moi truong hoi quy ghim
    assert env_now["scikit-learn"] != env_gen["scikit-learn"] and env_now["pandas"] != env_gen["pandas"]    # va dang duoc doc o moi truong khac (classification)
    run = FIXTURE / RUN_NAME
    assert verify_regression_run(run, journal_root=FIXTURE / "_journal")["verified"]
    install_fake_xgb(monkeypatch)
    cfg = small_cls_cfg()
    cfg["upstream"]["config_sha256"] = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))["config_sha256"]
    panel = open_panel(run, 1, cfg)
    assert panel.usable and panel.members and panel.pin["receipts"]["validation"]
    reg_cfg = load_config_v4(FIXTURE / "cfg.yaml")
    access = SplitAccess(ClsLazyHorizonData(synth_dir / "samples.parquet", 1, reg_cfg))
    rep = runner_mod.run_horizon_cls(access, FEATURES, 1, cfg, panel, tmp_path / "x1", dictionary=feature_dictionary())
    table = rep["validation"]["panel"]["table"]
    assert rep["status"] == "ok" and rep["validation"]["panel"]["state"] in ("full", "partial") and any(k.startswith("C2:") for k in table)      # noi dung upstream DOC DUOC (khong "unavailable")
    assert rep["test"]["opened"] is True and any(k.startswith("C2:") for k in rep["test"]["comparators"])
