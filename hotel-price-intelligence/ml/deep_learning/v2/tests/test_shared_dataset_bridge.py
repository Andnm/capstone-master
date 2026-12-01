"""Duong noi THAT hoi quy v4 -> DL v2 tren CUNG dataset tong hop (GPT 56): run hoi quy that (smoke, 36 feature DL) sinh `val_pred`/`test_pred`/khoa/pin that; DL doc comparator qua pin tren dung tap hang cua no
(khoa 1:1 chinh xac), ca validation (sau TUNE-LOCK) lan test (sau SEAL). Fit DL nho (1 epoch)."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import torch

import dl_v2.runner as runner_mod
import reg_v4.campaign as campaign_mod
from dl_fixtures import tiny_cfg
from dl_v2.config import with_hash
from dl_v2.data import DlLazyHorizonData
from dl_v2.features import BASE_FEATURES
from dl_v2.upstream import open_upstream
from dl_v2.verify_run import verify_dl_run
from reg_v4.locks import SplitAccess
from reg_v4.verify_run import verify_regression_run, verify_run_structure
from synth import write_synth
from test_v4_cli import _base_args, _patch, cli  # noqa: F401  (fixture)
from tests_helpers import write_small_cfg

REG_CFG = {"primary_requires_seen_hotel": True}


@pytest.fixture()
def bridge(cli, monkeypatch, tmp_path):                                                                                       # noqa: F811
    ds = tmp_path / "ds_synth"
    write_synth(ds, (1, 3, 14), n_hotels=40, n_days=110, seed=0, offsets=(30, 60, 100), bounds=(29, 44, 66, 74))   # >= 20 hotel OOF moi fold (preflight hoi quy)
    _patch(cli, monkeypatch, ds)
    monkeypatch.setattr(cli, "read_dictionary", lambda d: pd.DataFrame({"column": list(BASE_FEATURES), "group": ["x"] * len(BASE_FEATURES)}))
    monkeypatch.setattr(cli, "select_features", lambda dictionary, **k: list(BASE_FEATURES))
    monkeypatch.setattr(campaign_mod, "_dataset_summary", lambda meta, d, h: {"dataset_name": "ds_synth", "evaluation_horizons": [1, 3, 14], "sufficiency_status": "primary_eligible"})
    cfg_path = tmp_path / "cfg.yaml"
    write_small_cfg(cfg_path)
    rc = cli.main(_base_args(ds, tmp_path, "--mode", "smoke", "--run-id", "smoke_bridge", "--device", "cpu", "--config", str(cfg_path), "--horizons", "1,3,14", "--journal-root", str(tmp_path / "rjr")))
    assert rc == 0
    run = tmp_path / "out" / "ds_synth" / "smoke_bridge"
    return {"ds": ds, "samples": ds / "samples.parquet", "run": run, "tmp": tmp_path, "rm": json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))}


def _cfg(bridge):
    cfg = copy.deepcopy(tiny_cfg())
    cfg["upstream"].update(mode="smoke", config_sha256=bridge["rm"]["config_sha256"])
    cfg["upstream"].pop("notebook_manifest_sha256", None)
    cfg["upstream"].pop("lineage_aggregate_sha256", None)
    return with_hash(cfg)


def test_real_regression_run_on_the_same_dataset_gives_dl_a_one_to_one_comparator_at_validation_and_test(bridge):
    verify_regression_run(bridge["run"], journal_root=bridge["tmp"] / "rjr")
    cfg = _cfg(bridge)
    up = open_upstream(bridge["run"], 1, cfg, list(BASE_FEATURES), signed=False)
    assert set(up.roles) == {"hgb_pure", "champion_A"} and up.branch == "cv"
    access = SplitAccess(DlLazyHorizonData(bridge["samples"], 1, REG_CFG))
    calls: list[tuple[str, str]] = []
    real = up.prices

    class Spy:
        def __getattr__(self, name):
            return getattr(up, name)

        def prices(self, phase, role, keys):
            calls.append((phase, role))
            out = real(phase, role, keys)
            assert len(out) == len(keys)                                                                                       # 1:1 CHINH XAC voi tap hang cua DL
            return out
    rep = runner_mod.run_horizon_dl(access, bridge["samples"], list(BASE_FEATURES), 1, cfg, Spy(), bridge["tmp"] / "dl1", bridge["tmp"] / "dl_units", torch.device("cpu"), samples_id="s" * 64,
                                    code_sha="c" * 64, env_fp="e" * 64)
    assert rep["status"] == "ok" and rep["validation_comparator"]["evaluable"] is True and rep["test_comparator"]["evaluable"] is True
    assert ("validation", "hgb_pure") in calls and ("test", "hgb_pure") in calls and ("validation", "champion_A") in calls
    for block in (rep["validation"], rep["test"]):
        assert block["baselines"]["hgb_pure"]["mae_vnd"] > 0 and all(m["vs_hgb"] is not None for m in block["models"].values())
    assert rep["validation"]["claim_validation"]["class"] in ("C0", "C1", "validation_gate_met", "TECH_FAIL")
    assert (bridge["tmp"] / "dl1" / "h1_upstream_pin.json").is_file()


def test_h14_fixed_uses_the_real_fixed_upstream_with_a_labelled_reference_alias(bridge):
    cfg = _cfg(bridge)
    access3 = SplitAccess(DlLazyHorizonData(bridge["samples"], 3, REG_CFG))
    up3 = open_upstream(bridge["run"], 3, cfg, list(BASE_FEATURES), signed=False)
    rep3 = runner_mod.run_horizon_dl(access3, bridge["samples"], list(BASE_FEATURES), 3, cfg, up3, bridge["tmp"] / "dl3", bridge["tmp"] / "dl_units", torch.device("cpu"), samples_id="s" * 64,
                                     code_sha="c" * 64, env_fp="e" * 64)
    assert rep3["status"] == "ok"
    donor = {**rep3["donor"], "source_horizon": 3, "source_tune_lock_sha256": rep3["locks"]["tune_lock"]}
    up14 = open_upstream(bridge["run"], 14, cfg, list(BASE_FEATURES), signed=False)
    assert up14.branch == "fixed" and up14.roles == ["hgb_pure"]
    access14 = SplitAccess(DlLazyHorizonData(bridge["samples"], 14, REG_CFG))
    rep14 = runner_mod.run_horizon_dl(access14, bridge["samples"], list(BASE_FEATURES), 14, cfg, up14, bridge["tmp"] / "dl14", bridge["tmp"] / "dl_units", torch.device("cpu"), samples_id="s" * 64,
                                      code_sha="c" * 64, env_fp="e" * 64, donor=donor)
    assert rep14["status"] == "ok" and rep14["validation_comparator"]["evaluable"] is True and rep14["validation"]["baselines"]["champion_A"]["alias_of"] == "hgb_pure"
    assert rep14["test"]["baselines"]["hgb_pure"]["mae_vnd"] > 0


def test_a_tampered_real_upstream_makes_the_comparator_not_evaluable_without_substituting_numbers(bridge):
    cfg = _cfg(bridge)
    up = open_upstream(bridge["run"], 1, cfg, list(BASE_FEATURES), signed=False)
    from test_v4_verify_run import _rewrite_pred
    _rewrite_pred(bridge["run"], "validation", "hgb_pure", lambda f: f.assign(pred_price=f["pred_price"] * 2.0), h=1)           # receipt + Parquet tu khop nhung KHAC pin
    access = SplitAccess(DlLazyHorizonData(bridge["samples"], 1, REG_CFG))
    rep = runner_mod.run_horizon_dl(access, bridge["samples"], list(BASE_FEATURES), 1, cfg, up, bridge["tmp"] / "dl_t", bridge["tmp"] / "dl_units_t", torch.device("cpu"), samples_id="s" * 64,
                                    code_sha="c" * 64, env_fp="e" * 64)
    assert rep["validation_comparator"]["evaluable"] is False and "khac pin" in rep["validation_comparator"]["upstream_error"]
    assert rep["validation"]["baselines"]["hgb_pure"]["mae_vnd"] is None and all(m["vs_hgb"] is None for m in rep["validation"]["models"].values())
