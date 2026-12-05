"""Ban giao Colab (dung tu ZIP d4 that, chi doc) va trinh chay Colab (tren du lieu tong hop, thay tien trinh con bang ham goi truc tiep)."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest

from diag_d1 import pins
from diag_d1.runner import run_phase_d
from diag_d1.upstream import Upstream
from diag_d1.verify_run import verify_phase_d
from diag_fixtures import FEATURES, build_upstream
from reg_v4.lineage import verify_lineage

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"{name}_under_test", SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def delivery(tmp_path_factory):
    builder = _load("build_colab_notebook")
    if not builder.D4_ZIP.is_file():
        pytest.skip("khong co ZIP d4 tren may nay")
    out = tmp_path_factory.mktemp("delivery") / "PhaseD_out"
    manifest = builder.build(out)
    return builder, out, manifest


def test_delivery_is_self_contained_and_reuses_d4_bytes(delivery, tmp_path):
    builder, out, manifest = delivery
    folder = out / "PhaseD"
    assert sorted(p.name for p in folder.iterdir()) == ["HANDOFF.md", "NOTEBOOK_MANIFEST.json", "PHASE_D_PROTOCOL.md", "PhaseD.ipynb", manifest["zip"]]
    with ZipFile(folder / manifest["zip"]) as archive, ZipFile(builder.D4_ZIP) as d4:
        names = set(archive.namelist())
        d4_pkg = [n for n in d4.namelist() if n.startswith("pkg/")]
        assert all(archive.read(n) == d4.read(n) for n in d4_pkg)
        assert {"install_deps.py", "requirements.txt", "package.json", "run_phase_d_colab.py", "pkg/diag_lineage.json", "pkg/scripts/run_phase_d.py",
                "pkg/diag_d1/runner.py", "pkg/diag_d1/consume.py"} <= names
        assert not any("test_lock" in n or n.endswith(".parquet") for n in names)
        archive.extractall(tmp_path / "bundle")
    lineage = json.loads((tmp_path / "bundle" / "pkg" / "diag_lineage.json").read_text(encoding="utf-8"))
    info = verify_lineage(lineage, code_root=tmp_path / "bundle" / "pkg", expect_family=pins.FAMILY, expect_config_sha256=pins.CONFIG_SHA256, check_loaded_modules=False)
    assert info["aggregate_sha256"] == manifest["lineage_aggregate_sha256"]
    assert lineage["protocol"]["upstream_research"] == pins.UPSTREAM_RESEARCH and manifest["delivery_id"] == builder.DELIVERY_ID
    notebook = json.loads((folder / "PhaseD.ipynb").read_text(encoding="utf-8"))
    assert "accelerator" not in notebook["metadata"]
    code = "".join("".join(c["source"]) for c in notebook["cells"] if c["cell_type"] == "code")
    assert manifest["zip_sha256"] in code and 'capstone / "PhaseD"' in code
    for cell in notebook["cells"]:
        if cell["cell_type"] == "code":
            compile("".join(cell["source"]), cell["id"], "exec")
    with pytest.raises(SystemExit):
        builder.build(out)


def test_builder_refuses_a_different_run_zip(tmp_path):
    builder = _load("build_colab_notebook")
    fake = tmp_path / "code_d4_20261202.zip"
    fake.write_bytes(b"not the run zip")
    with pytest.raises(SystemExit):
        builder.build(tmp_path / "out", fake)
    assert not (tmp_path / "out").exists()


@pytest.fixture(scope="module")
def synthetic(tmp_path_factory):
    return build_upstream(tmp_path_factory.mktemp("colab_src"))


def _fake_capstone(tmp_path: Path, env: dict) -> Path:
    import shutil

    capstone = tmp_path / "CAPSTONE"
    (capstone / "Datasets" / "ds_20261201_off2").mkdir(parents=True)
    shutil.copy2(env["samples"], capstone / "Datasets" / "ds_20261201_off2" / "samples.parquet")
    shutil.copytree(env["upstream_dir"], capstone / "FinalBuild" / "Regression" / "run_1")
    shutil.copytree(env["research_dir"], capstone / "FinalBuild" / "Regression" / "run_1_h7")
    return capstone


def _upstream(env: dict, path: Path) -> Upstream:
    return Upstream(path, expected=env["expected"], config_sha256=env["cfg"]["config_sha256"], samples_file_sha256=None)


def _research(env: dict, path: Path) -> Upstream:
    return Upstream(path, expected=env["research_expected"], config_sha256=env["cfg"]["config_sha256"], samples_file_sha256=None, mode=pins.RESEARCH_MODE)


def _runner(env: dict, calls: list):
    def run(command: list[str], log: Path) -> int:
        args = dict(zip(command[5::2], command[6::2]))
        calls.append(args)
        log.write_text("fake run\n", encoding="utf-8")
        assert not (Path(args["--upstream-run"]) / "test_pred").exists()
        research = None
        if "--research-run" in args:
            assert not (Path(args["--research-run"]) / "test_pred").exists()
            research = _research(env, Path(args["--research-run"]))
        run_phase_d(samples_path=Path(args["--dataset-dir"]) / "samples.parquet", upstream=_upstream(env, Path(args["--upstream-run"])), cfg=env["cfg"],
                    features=FEATURES, out_dir=Path(args["--out-dir"]), horizons=(1,), research_upstream=research, log=lambda s: None)
        return 0

    return run


def _verifier(env: dict, seen: list | None = None):
    def verify(run: Path, upstream: Path, research: Path | None, samples: Path, *, reload_bundles: bool = False) -> dict:
        if seen is not None:
            seen.append((run, reload_bundles))
        result = verify_phase_d(run, upstream=_upstream(env, upstream), cfg=env["cfg"], samples_path=samples,
                                research_upstream=None if research is None else _research(env, research), reload_bundles=reload_bundles)
        if not result["ok"]:
            raise RuntimeError(result["problems"])
        return result

    return verify


def test_cli_full_run_path_after_preflight(synthetic, tmp_path, monkeypatch, capsys):
    cli = _load("run_phase_d")
    state = {"cfg": synthetic["cfg"], "delivery": {"delivery_id": "t", "lineage_aggregate_sha256": "c" * 64}, "features": list(FEATURES),
             "upstream": _upstream(synthetic, synthetic["upstream_dir"]), "samples": synthetic["samples"], "dataset": {"dataset_name": "ds_synth"}, "report": {"x": 1},
             "research_upstream": _research(synthetic, synthetic["research_dir"]), "research_note": ""}
    monkeypatch.setattr(cli, "preflight", lambda args: state)
    monkeypatch.setattr(cli, "check_environment", lambda cfg, allow_drift: {"status": "pinned"})
    out = tmp_path / "cli_run"
    code = cli.main(["--dataset-dir", "d", "--upstream-run", "u", "--out-dir", str(out), "--lineage", "l.json", "--code-root", "c"])
    assert code == 0 and (out / "run_manifest.json").is_file() and "PHASE_D_STATUS" in capsys.readouterr().out
    assert cli.main(["--dataset-dir", "d", "--upstream-run", "u", "--out-dir", str(out), "--lineage", "l.json", "--code-root", "c"]) == 2   # khong ghi de
    assert cli.main(["--dataset-dir", "d", "--upstream-run", "u"]) == 2


def test_colab_wrapper_publishes_inside_its_own_folder_and_reverifies(synthetic, tmp_path):
    wrapper = _load("run_phase_d_colab")
    capstone, calls, seen = _fake_capstone(tmp_path, synthetic), [], []
    (tmp_path / "w1").mkdir()
    target = wrapper.execute(capstone, tmp_path / "w1", "phased_run_1", tmp_path / "bundle", run=_runner(synthetic, calls), verifier=_verifier(synthetic, seen))
    assert [flag for _, flag in seen] == [True, False]                                          # chi nap mo hinh cua dau ra cuc bo vua sinh
    assert seen[0][0] == tmp_path / "w1" / "out" / "phased_run_1" and capstone in seen[1][0].parents
    assert target == capstone / "PhaseD" / "phased_run_1" and (target / "run_manifest.json").is_file()
    assert (capstone / "PhaseD" / "phased_run_1.log").is_file() and not list((capstone / "PhaseD").glob(".partial-*"))
    assert sorted(p.name for p in (capstone / "FinalBuild").iterdir()) == ["Regression"]
    assert (capstone / "FinalBuild" / "Regression" / "run_1" / "test_pred").is_dir()          # nguon tren Drive khong bi doi
    (tmp_path / "w2").mkdir()
    seen.clear()
    wrapper.execute(capstone, tmp_path / "w2", "phased_run_1", tmp_path / "bundle", run=_runner(synthetic, calls), verifier=_verifier(synthetic, seen))
    assert len(calls) == 1 and seen == [(target, False)]                                       # lan hai chi kiem lai, khong nap mo hinh
    assert "--research-run" in calls[0]
    assert json.loads((target / "run_manifest.json").read_text(encoding="utf-8"))["research"]["7"]["status"] == "completed"


def test_colab_wrapper_without_the_h7_run_still_runs_the_core(synthetic, tmp_path):
    import shutil

    wrapper = _load("run_phase_d_colab")
    capstone, calls = _fake_capstone(tmp_path, synthetic), []
    shutil.rmtree(capstone / "FinalBuild" / "Regression" / "run_1_h7")
    (tmp_path / "w").mkdir()
    target = wrapper.execute(capstone, tmp_path / "w", "phased_run_1", tmp_path / "bundle", run=_runner(synthetic, calls), verifier=_verifier(synthetic))
    manifest = json.loads((target / "run_manifest.json").read_text(encoding="utf-8"))
    assert "--research-run" not in calls[0] and manifest["research"]["7"]["status"] == "not_evaluated" and manifest["horizons"]["1"]["grants"]


def test_package_verifier_used_in_colab_checks_both_branches(synthetic, tmp_path, monkeypatch):
    import diag_d1.upstream
    import reg_v4.contract

    wrapper = _load("run_phase_d_colab")
    run = tmp_path / "phased_run_1"
    run_phase_d(samples_path=synthetic["samples"], upstream=_upstream(synthetic, synthetic["upstream_dir"]), cfg=synthetic["cfg"], features=FEATURES, out_dir=run,
                horizons=(1,), research_upstream=_research(synthetic, synthetic["research_dir"]), delivery={"lineage_aggregate_sha256": "d" * 64}, log=lambda s: None)
    (tmp_path / "bundle" / "pkg").mkdir(parents=True)
    (tmp_path / "bundle" / "pkg" / "diag_lineage.json").write_text(json.dumps({"code": {"aggregate_sha256": "d" * 64}}), encoding="utf-8")

    def pinned(path, *, expected=pins.UPSTREAM, mode="official"):
        assert expected == (pins.UPSTREAM_RESEARCH if mode == pins.RESEARCH_MODE else pins.UPSTREAM)      # goi dung ghim that cho tung nhanh
        return _research(synthetic, path) if mode == pins.RESEARCH_MODE else _upstream(synthetic, path)

    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(diag_d1.upstream, "Upstream", pinned)
    monkeypatch.setattr(reg_v4.contract, "load_config_v4", lambda: synthetic["cfg"])
    verify = wrapper.package_verifier(tmp_path / "bundle")
    result = verify(run, synthetic["upstream_dir"], synthetic["research_dir"], synthetic["samples"])
    assert result["ok"] and not result["bundles_reloaded"] and result["research"] == {"7": "completed"}
    result = verify(run, synthetic["upstream_dir"], synthetic["research_dir"], synthetic["samples"], reload_bundles=True)
    assert result["ok"] and result["bundles_reloaded"]
    wrapper.report(run)
    with pytest.raises(RuntimeError):                                                                     # nhanh h7 co ket qua ma khong co luot de kiem
        verify(run, synthetic["upstream_dir"], None, synthetic["samples"])


def test_preflight_research_never_raises_and_checks_the_h7_population(synthetic, tmp_path):
    cli = _load("run_phase_d")
    upstream, note, report = cli.preflight_research(None, synthetic["cfg"], list(FEATURES), synthetic["samples"])
    assert upstream is None and report["status"] == "not_evaluated" and note
    upstream, note, report = cli.preflight_research(synthetic["research_dir"], synthetic["cfg"], list(FEATURES), synthetic["samples"])      # khong khop ghim that
    assert upstream is None and note.startswith("preflight: UpstreamError")
    upstream, note, report = cli.preflight_research(tmp_path / "missing", synthetic["cfg"], list(FEATURES), synthetic["samples"])
    assert upstream is None and report["status"] == "not_evaluated"
    checked = cli.check_horizon_inputs(_research(synthetic, synthetic["research_dir"]), 7, synthetic["cfg"], list(FEATURES), synthetic["samples"])
    assert checked["keys_match_receipt"] and set(checked["models"]) == {"champion_A", "hgb_pure"}


def test_colab_wrapper_keeps_a_failed_run_for_diagnosis(synthetic, tmp_path):
    wrapper = _load("run_phase_d_colab")
    capstone = _fake_capstone(tmp_path, synthetic)
    (tmp_path / "w").mkdir()

    def failing(command: list[str], log: Path) -> int:
        log.write_text("boom\n", encoding="utf-8")
        return 1

    with pytest.raises(RuntimeError):
        wrapper.execute(capstone, tmp_path / "w", "phased_run_1", tmp_path / "bundle", run=failing, verifier=_verifier(synthetic))
    assert not (capstone / "PhaseD" / "phased_run_1").exists()
    failed = list((capstone / "PhaseD" / "_failed").iterdir())
    assert len(failed) == 1 and (failed[0] / "run.log").read_text(encoding="utf-8") == "boom\n"
