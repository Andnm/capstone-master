"""Fixture dung chung cho test wx: run hoi quy SMOKE THAT tren khung tong hop gom h7 (CV) va h14 (FIXED, donor h3) + cau hinh wx smoke."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import reg_v4.campaign as campaign_mod
import pandas as pd
from reg_v4.contract import load_config_v4
from test_v4_cli import _base_args, _patch, cli, synth_dir  # noqa: F401  (fixtures + helpers)
from tests_helpers import write_small_cfg
from v4_fixtures import FEATURES  # noqa: F401
from wx_v1.config import horizon_cfg, load_config, smoke_cfg


def _run_regression(cli, monkeypatch, synth_dir, tmp_path, run_id, horizons, journal="jr"):
    _patch(cli, monkeypatch, synth_dir, horizons=(1, 3, 7, 14))
    monkeypatch.setattr(campaign_mod, "_dataset_summary", lambda meta, d, h: {"dataset_name": "ds_synth", "evaluation_horizons": [1, 3, 7, 14], "sufficiency_status": "primary_eligible"})
    cfg_path = tmp_path / "cfg.yaml"
    if not cfg_path.exists():
        write_small_cfg(cfg_path)
    rc = cli.main(_base_args(synth_dir, tmp_path, "--mode", "smoke", "--run-id", run_id, "--device", "cpu", "--config", str(cfg_path), "--horizons", horizons, "--journal-root", str(tmp_path / journal)))
    assert rc == 0
    return tmp_path / "out" / "ds_synth" / run_id, tmp_path / journal


@pytest.fixture()
def wenv(cli, monkeypatch, tmp_path):                                                                              # noqa: F811
    """run hoi quy smoke h1,h3,h7(CV),h14(FIXED donor h3) tren khung tong hop RONG (90 hotel => preflight h7 ok) + cau hinh wx smoke tuong ung."""
    from test_v4_campaign import _samples
    d = tmp_path / "wide" / "ds_synth"
    d.mkdir(parents=True)
    _samples(d / "samples.parquet", n_hotels=90)
    run, jr = _run_regression(cli, monkeypatch, d, tmp_path, "smoke_full7", "1,3,7,14")
    reg_cfg = load_config_v4(tmp_path / "cfg.yaml")
    manifest = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))
    cfg = smoke_cfg(load_config(), reg_cfg, {7: manifest, 14: manifest})
    return {"run": run, "jr": jr, "synth": d, "reg_cfg": reg_cfg, "cfg": cfg, "tmp": tmp_path, "h": lambda h: horizon_cfg(cfg, h)}


@pytest.fixture()
def renv(cli, monkeypatch, tmp_path):                                                                              # noqa: F811
    """run hoi quy THAT o mode `research_h7` (CLI that, lineage/moi truong gia lap nhu test official cua hoi quy) tren khung tong hop RONG (90 hotel, de qua preflight h7); h7 = CV research,
    `status ok`, mode `research_h7` trong run_manifest. Cau hinh wx cho h7 mang `upstream.mode = research_h7` (khong phai smoke)."""
    from test_v4_campaign import _samples
    pinned = load_config_v4()
    d = tmp_path / "datasets" / pinned["dataset_pin"]["dataset_version"]
    d.mkdir(parents=True)
    wide = _samples(d / "samples.parquet", n_hotels=90)
    wide["dataset_version"] = pinned["dataset_pin"]["dataset_version"]                                              # ten trong du lieu phai khop ten thu muc/ghim (verify_samples_header)
    wide.to_parquet(d / "samples.parquet", index=False)
    _patch(cli, monkeypatch, d, name=pinned["dataset_pin"]["dataset_version"], content=pinned["research"]["h7"]["requires"]["content_sha256"], purpose="official", horizons=(1, 3, 14),
           computed=(1, 3, 7, 14))
    monkeypatch.setattr(campaign_mod, "_dataset_summary", lambda meta, dd, h: {"dataset_name": pinned["dataset_pin"]["dataset_version"], "evaluation_horizons": [1, 3, 14], "sufficiency_status": "primary_eligible"})
    monkeypatch.setattr(cli, "verify_lineage", lambda *a, **k: {"verified": True, "aggregate_sha256": "a" * 64})
    monkeypatch.setattr(cli, "check_environment", lambda *a, **k: {"status": "pinned", "fingerprint": "f"})
    lin = tmp_path / "lineage.json"
    lin.write_text("{}", encoding="utf-8")
    cfg_path = tmp_path / "cfg.yaml"
    write_small_cfg(cfg_path)
    jr = tmp_path / "jr_reg"
    rc = cli.main(["--dataset-dir", str(d), "--output-root", str(tmp_path / "out"), "--allow-env-drift", "--mode", "research_h7", "--run-id", "r7", "--device", "cpu", "--config", str(cfg_path),
                   "--horizons", "7", "--lineage", str(lin), "--code-root", str(tmp_path), "--journal-root", str(jr)])
    assert rc == 0
    run = tmp_path / "out" / pinned["dataset_pin"]["dataset_version"] / "r7"
    reg_cfg = load_config_v4(cfg_path)
    manifest = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))
    assert manifest["mode"] == "research_h7"
    cfg = smoke_cfg(load_config(), reg_cfg, {7: manifest, 14: manifest})
    cfg["upstream"]["h7"]["mode"] = "research_h7"                                                                 # chi doi mode cua h7: run la research THAT
    return {"run": run, "jr": jr, "synth": d, "reg_cfg": reg_cfg, "cfg": cfg, "tmp": tmp_path, "h": lambda h: horizon_cfg(cfg, h)}
