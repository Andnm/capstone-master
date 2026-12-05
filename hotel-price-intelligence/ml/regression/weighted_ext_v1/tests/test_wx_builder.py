"""Bo giao FinalBuild_v2 cua weighted_ext_v1: cay dung ba tep, ZIP co lineage + manifest d4 dung byte, builder fail-closed khi manifest/ma chung lech, notebook mac dinh chi tien kiem, va vo
`run_finalbuild_wx.py`: tien kiem 0 ghi (ca duong loi), can ca hai upstream, chu ky that, journal cu/moi, ket qua da co chi xac minh, AUDIT khi exit 5."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import reg_v4.contract
import reg_v4.data
import reg_v4.dataset_check
import training.provenance
import training.schema
import training.v3_runtime
import wl_v2.upstream
import wx_v1.verify_run  # noqa: F401  (nap tu repo truoc khi vo chen duong dan ZIP)
from family_common.upstream_pin import pin_sha256
from reg_v4.journal import AuditRequired, Journal, make_identity
from reg_v4.lineage import sha256_lf, verify_lineage

PKG = Path(__file__).resolve().parents[1]
REG = PKG.parent
SCRIPT = PKG / "scripts" / "build_colab_notebook.py"
D4 = REG / "colab" / "v4" / "d4_20261202" / "NOTEBOOK_MANIFEST.json"
WX2 = REG / "colab" / "weighted_ext_v1" / "wx2_20261202" / "NOTEBOOK_MANIFEST.json"
DS = "ds_20261201_off2"
WRAPPERS = {"install_deps.py", "run_finalbuild.py", "recover_regression.py", "run_finalbuild_wx.py"}


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# Tep ma chung doi SAU luot d4 (sua hau kiem Windows: `row_key_hash` ghi LF). Builder wx dung phai tu choi cay hien tai (test rieng ben duoi);
# cac test dung goi nap dung byte d4 cua tep do, SHA kiem theo manifest d4.
CHANGED_AFTER_RUN = {"reg_v4/locks.py": PKG / "tests" / "fixtures" / "d4_reg_v4_locks.py.txt"}


@pytest.fixture(scope="module")
def builder():
    mod = _load("build_wx_delivery_under_test", SCRIPT)
    shared = json.loads(D4.read_bytes())["lineage"]["code"]["files"]
    for rel, path in CHANGED_AFTER_RUN.items():
        assert sha256_lf(path) == shared[rel], f"tai san test khac byte d4: {rel}"
    real = mod.code_files
    mod.code_files = lambda: {**real(), **CHANGED_AFTER_RUN}
    return mod


def test_builder_refuses_the_current_tree_that_moved_past_the_run(tmp_path):
    current = _load("build_wx_delivery_current_tree", SCRIPT)
    with pytest.raises(SystemExit, match="reg_v4/locks.py"):
        current.build(tmp_path / "FinalBuild_v2", "wx_x")
    assert list(tmp_path.iterdir()) == []


@pytest.fixture(scope="module")
def delivery(builder, tmp_path_factory):
    out = tmp_path_factory.mktemp("delivery") / "FinalBuild_v2"
    return out, builder.build(out, "wx_test")


@pytest.fixture(scope="module")
def bundle(delivery, tmp_path_factory):
    out, _ = delivery
    root = tmp_path_factory.mktemp("bundle")
    with zipfile.ZipFile(out / "Weighted_h7_h14" / "code_wx_test.zip") as z:
        z.extractall(root)
    return root


@pytest.fixture(scope="module")
def wrapper(bundle):
    before = list(sys.path)
    mod = _load("run_finalbuild_wx_under_test", bundle / "run_finalbuild_wx.py")
    sys.path[:] = before
    return mod


def _notebook(delivery):
    out, _ = delivery
    return json.loads((out / "Weighted_h7_h14" / "Weighted_h7_h14.ipynb").read_text(encoding="utf-8"))


def _cell(notebook, cell_id: str) -> str:
    return "".join(next(c for c in notebook["cells"] if c["id"] == cell_id)["source"])


# ------------------------------------------------------------------------------------------------ goi giao
def test_delivery_tree_is_exactly_three_files_deterministic_and_never_overwritten(builder, delivery, tmp_path):
    out, result = delivery
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*")) == [
        "README.md", "Weighted_h7_h14", "Weighted_h7_h14/Weighted_h7_h14.ipynb", "Weighted_h7_h14/code_wx_test.zip"]
    again = builder.build(tmp_path / "FinalBuild_v2", "wx_test")
    assert again == result
    with pytest.raises(FileExistsError):
        builder.build(out, "wx_test")
    assert builder.main(["--out", str(out), "--delivery-id", "wx_test"]) == 2
    readme = (out / "README.md").read_text(encoding="utf-8")
    for needle in (result["zip"], result["notebook"], result["lineage_aggregate"], result["config"], "PREFLIGHT_ONLY", "AUDIT", "C2_exploratory", "fixed_not_tuned", "run_1_h7",
                   "700d8d6c44fbd66186665115461b5723b91e0baa1f19dbeaccf57076005b4d66", "một phiên"):
        assert needle in readme, needle


def test_zip_holds_only_lineaged_code_the_raw_d4_manifest_and_the_wrappers(builder, delivery, bundle):
    out, result = delivery
    with zipfile.ZipFile(out / "Weighted_h7_h14" / "code_wx_test.zip") as z:
        names = set(z.namelist())
    lineage = json.loads((bundle / "pkg" / "lineage.json").read_text(encoding="utf-8"))
    code = set(lineage["code"]["files"])
    assert names == {f"pkg/{n}" for n in code | {"lineage.json", "upstream_notebook_manifest.json"}} | {"package.json", "requirements.txt"} | WRAPPERS
    info = verify_lineage(lineage, code_root=bundle / "pkg", expect_family="weighted_ext_v1", check_loaded_modules=False)
    assert info["aggregate_sha256"] == result["lineage_aggregate"] and info["config_sha256"] == result["config"] and info["delivery_id"] == "wx_test"
    assert (bundle / "pkg" / "upstream_notebook_manifest.json").read_bytes() == D4.read_bytes()
    assert (bundle / "requirements.txt").read_text() == "scikit-learn==1.6.1\nnumpy==2.1.3\npandas==2.2.3\npyarrow>=14\npyyaml>=6\njoblib>=1.3\n"
    assert json.loads((bundle / "package.json").read_text(encoding="utf-8"))["verifier"] == "wx_v1.verify_run.verify_weighted_ext_run"
    for rel, path in builder.code_files().items():
        assert sha256_lf(path) == lineage["code"]["files"][rel], rel


def test_embedded_code_matches_d4_on_shared_files_and_differs_from_wx2_only_in_the_config(delivery, bundle):
    files = json.loads((bundle / "pkg" / "lineage.json").read_text(encoding="utf-8"))["code"]["files"]
    d4 = json.loads(D4.read_text(encoding="utf-8"))["lineage"]["code"]["files"]
    shared = set(files) & set(d4)
    assert len(shared) == 35 and all(files[r] == d4[r] for r in shared)
    wx2 = json.loads(WX2.read_text(encoding="utf-8"))["lineage"]["code"]["files"]
    assert set(files) == set(wx2) and sorted(r for r in files if files[r] != wx2[r]) == ["configs/wx_v1.yaml"]


def test_builder_refuses_a_changed_upstream_manifest_or_drifted_shared_code(builder, monkeypatch, tmp_path):
    changed = tmp_path / "NOTEBOOK_MANIFEST.json"
    changed.write_bytes(D4.read_bytes() + b"\n")
    monkeypatch.setattr(builder, "D4_MANIFEST", changed)
    with pytest.raises(SystemExit, match="notebook_manifest_sha256"):
        builder.build(tmp_path / "FinalBuild_v2", "wx_x")
    monkeypatch.setattr(builder, "D4_MANIFEST", D4)
    drifted = tmp_path / "locks.py"
    drifted.write_bytes((REG / "v4" / "reg_v4" / "locks.py").read_bytes() + b"X = 1\n")
    real = builder.code_files()
    monkeypatch.setattr(builder, "code_files", lambda: {**real, "reg_v4/locks.py": drifted})
    with pytest.raises(SystemExit, match="reg_v4/locks.py"):
        builder.build(tmp_path / "FinalBuild_v2", "wx_x")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["NOTEBOOK_MANIFEST.json", "locks.py"]


def test_notebook_cells_pin_the_zip_default_to_preflight_only_and_carry_no_local_paths_or_secrets(delivery, bundle):
    out, result = delivery
    notebook = _notebook(delivery)
    assert [c["id"] for c in notebook["cells"]] == ["instructions", "configure", "mount-and-check", "install-deps", "preflight", "train-and-save"]
    for c in notebook["cells"][1:]:
        compile("".join(c["source"]), c["id"], "exec")
    assert "PREFLIGHT_ONLY = True # @param" in _cell(notebook, "configure")
    mount = _cell(notebook, "mount-and-check")
    assert result["zip"] == _sha(out / "Weighted_h7_h14" / "code_wx_test.zip") and result["zip"] in mount and '"FinalBuild_v2" / "Weighted_h7_h14"' in mount
    assert "allow-env-drift" not in json.dumps(notebook) and "accelerator" not in notebook["metadata"]
    text = json.dumps(notebook, ensure_ascii=False) + (out / "README.md").read_text(encoding="utf-8")
    text += "".join(p.read_text(encoding="utf-8") for p in bundle.rglob("*") if p.is_file())
    for needle in ("D:\\MSE", "D:\\\\MSE", "C:\\Users", "C:\\\\Users", "ADMIN", "@fsb", "api_key"):
        assert needle not in text, needle


@pytest.mark.parametrize("passed,only,expected", [(True, True, []), (True, False, ["train"]), (False, False, None)])
def test_train_cell_needs_a_passed_preflight_and_the_flag_switched_off(delivery, passed, only, expected, capsys):
    calls: list[str] = []
    ns = {"preflight_passed": passed, "PREFLIGHT_ONLY": only, "run_wx": calls.append}
    source = _cell(_notebook(delivery), "train-and-save")
    if expected is None:
        with pytest.raises(RuntimeError):
            exec(source, ns)
        assert calls == []
        return
    exec(source, ns)
    assert calls == expected and ("CHƯA train" in capsys.readouterr().out) == only


# ------------------------------------------------------------------------------------------------ vo chay
def _tree(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): (_sha(p) if p.is_file() else "dir") for p in sorted(root.rglob("*"))}


@pytest.fixture()
def drive(tmp_path, monkeypatch):
    """Ban sao bo cuc Drive; chi gia lap phan doc dataset/moi truong (khong phai du lieu that)."""
    capstone = tmp_path / "CAPSTONE"
    (capstone / "Datasets" / DS).mkdir(parents=True)
    (capstone / "Datasets" / DS / "samples.parquet").write_bytes(b"fake")
    for name in ("run_1", "run_1_h7", "_journal"):
        (capstone / "FinalBuild" / "Regression" / name).mkdir(parents=True)
    (capstone / "FinalBuild" / "Weighted" / "_journal").mkdir(parents=True)
    meta = {"dataset_name": DS, "samples_content_sha256": "073c7de7eee94721afddbf2b5aaf80aa60899dece34f7904ec20b738220b9394"}
    monkeypatch.setattr(training.provenance, "verify_dataset", lambda d: meta)
    monkeypatch.setattr(reg_v4.contract, "check_dataset_pin", lambda *a, **k: None)
    monkeypatch.setattr(reg_v4.dataset_check, "verify_dataset_tree", lambda *a, **k: None)
    monkeypatch.setattr(reg_v4.data, "verify_samples_header", lambda *a, **k: None)
    monkeypatch.setattr(training.schema, "read_dictionary", lambda d: pd.DataFrame())
    monkeypatch.setattr(training.schema, "select_features", lambda *a, **k: ["f"])
    monkeypatch.setattr(training.v3_runtime, "check_environment", lambda *a, **k: {"status": "pinned"})
    return {"capstone": capstone, "work": tmp_path / "work", "meta": meta, "tmp": tmp_path}


@pytest.fixture()
def upstream_ok(monkeypatch):
    seen: list[tuple[int, str]] = []

    def fake(run, h, cfg, features, **k):
        seen.append((h, Path(run).name))
        pin = {"horizon": h, "run": Path(run).name}
        return SimpleNamespace(pin=pin, pin_sha256=pin_sha256(pin), hgb_pure={"model_name": f"m{h}"}, contract_complete=True)

    monkeypatch.setattr(wl_v2.upstream, "open_upstream", fake)
    return seen


def _no_runner(wrapper, monkeypatch):
    monkeypatch.setattr(wrapper, "run_logged", lambda *a, **k: pytest.fail("runner khong duoc goi"))


def _preflight(wrapper, drive, **k):
    return wrapper.preflight(drive["capstone"], drive["work"], "wx_run_1", **k)


def test_preflight_opens_both_upstreams_from_the_finalbuild_paths_and_writes_nothing_on_drive(wrapper, drive, upstream_ok, monkeypatch):
    _no_runner(wrapper, monkeypatch)
    before = _tree(drive["capstone"])
    summary, ctx = _preflight(wrapper, drive)
    assert upstream_ok == [(7, "run_1_h7"), (14, "run_1")] and _tree(drive["capstone"]) == before
    assert summary["journal"]["states"] == {7: "none", 14: "none"} and summary["result"] == "chua co"
    assert ctx["dataset"] == drive["work"] / "dataset" / DS and ctx["target"] == drive["capstone"] / "FinalBuild_v2" / "Weighted_h7_h14" / "wx_run_1"
    assert not (drive["capstone"] / "FinalBuild_v2").exists()


@pytest.mark.parametrize("relative_path,watched", [
    ("FinalBuild_v2/Weighted_h7_h14/Weighted_h7_h14.ipynb", None),
    ("FinalBuild_v2/Weighted_h7_h14/wx_run_1/run_manifest.json", "run_output"),
    ("FinalBuild/Weighted/_journal/status.json", "journal"),
    ("FinalBuild/Regression/run_1/h14_eval_lock.json", "regression_h14"),
])
def test_preflight_ignores_notebook_autosave_and_detects_changes_to_watched_artifacts(
    wrapper, drive, upstream_ok, monkeypatch, relative_path, watched,
):
    _no_runner(wrapper, monkeypatch)
    path = drive["capstone"] / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("old", encoding="utf-8")

    def verify_and_update_file(dataset):
        path.write_text("updated while preflight was running", encoding="utf-8")
        return drive["meta"]

    monkeypatch.setattr(training.provenance, "verify_dataset", verify_and_update_file)
    if watched is None:
        assert _preflight(wrapper, drive)[0]["result"] == "chua co"
    else:
        with pytest.raises(wrapper.PreflightError, match=watched):
            _preflight(wrapper, drive)


@pytest.mark.parametrize("stage", ["preflight", "train"])
@pytest.mark.parametrize("missing", ["run_1_h7", "run_1"])
def test_one_missing_upstream_stops_both_stages_before_the_runner_with_the_path_in_the_error(wrapper, drive, upstream_ok, monkeypatch, stage, missing):
    _no_runner(wrapper, monkeypatch)
    (drive["capstone"] / "FinalBuild" / "Regression" / missing).rmdir()
    before = _tree(drive["capstone"])
    with pytest.raises(wrapper.PreflightError) as exc:
        wrapper.main(["--capstone-dir", str(drive["capstone"]), "--work-dir", str(drive["work"]), "--stage", stage])
    assert missing in str(exc.value) and _tree(drive["capstone"]) == before


def test_an_unsigned_upstream_is_refused_by_the_real_signature_check_for_both_horizons(wrapper, drive, monkeypatch):
    _no_runner(wrapper, monkeypatch)
    for name in ("run_1", "run_1_h7"):
        run = drive["capstone"] / "FinalBuild" / "Regression" / name
        (run / "run_manifest.json").write_text(json.dumps({"config_sha256": "0" * 64, "dataset": drive["meta"]}), encoding="utf-8")
        (run / "LINEAGE.json").write_text(json.dumps({"aggregate_sha256": "0" * 64}), encoding="utf-8")
    before = _tree(drive["capstone"])
    with pytest.raises(wrapper.PreflightError) as exc:
        _preflight(wrapper, drive)
    message = str(exc.value)
    assert message.count("lineage aggregate cua run khac ban giao da ky") == 2 and "h7:" in message and "h14:" in message
    assert "SHA NOTEBOOK_MANIFEST" not in message                                      # manifest trong ZIP la dung byte d4
    assert _tree(drive["capstone"]) == before


def _marker_dir(root: Path, identity: dict, marker: str) -> None:
    journal = Journal(root, identity)
    (journal.dir / marker).write_text("{}", encoding="utf-8")


def _identity(lineage_sha: str, config_sha: str, family: str = "weighted_ext_v1", mode: str = "wx_official") -> dict:
    return make_identity(mode=mode, config_sha256=config_sha, dataset_name=DS, dataset_content_sha256="073c7de7eee94721afddbf2b5aaf80aa60899dece34f7904ec20b738220b9394",
                         lineage_aggregate_sha256=lineage_sha, family=family)


@pytest.mark.parametrize("marker,blocked", [("khong_co_identity/h14.done.json", True), ("khong_co_identity/h7.outcomes_opened.json", True), ("h7.outcomes_opened.json", True),
                                            ("a/b/c/h14.done.json", True), ("khong_co_identity/h1.done.json", False), ("h3.outcomes_opened.json", False)])
def test_old_path_weighted_journal_blocks_on_h7_or_h14_markers_at_any_depth(wrapper, drive, upstream_ok, monkeypatch, marker, blocked):
    _no_runner(wrapper, monkeypatch)
    old = drive["capstone"] / "Weighted" / "_journal" / marker
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text("{}", encoding="utf-8")
    before = _tree(drive["capstone"])
    if blocked:
        with pytest.raises(AuditRequired, match="duong dan cu"):
            _preflight(wrapper, drive)
    else:
        assert _preflight(wrapper, drive)[0]["journal"]["states"] == {7: "none", 14: "none"}
    assert _tree(drive["capstone"]) == before


@pytest.mark.parametrize("marker,blocked", [("h7.done.json", True), ("h14.outcomes_opened.json", True), ("x/y/h7.outcomes_opened.json", True), ("h1.done.json", False)])
def test_misplaced_markers_in_the_active_journal_are_an_audit_for_h7_h14_only(wrapper, drive, upstream_ok, monkeypatch, marker, blocked):
    _no_runner(wrapper, monkeypatch)
    path = drive["capstone"] / "FinalBuild" / "Weighted" / "_journal" / marker
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}", encoding="utf-8")
    before = _tree(drive["capstone"])
    if blocked:
        with pytest.raises(AuditRequired, match="sai vi tri"):
            _preflight(wrapper, drive)
    else:
        _preflight(wrapper, drive)
    assert _tree(drive["capstone"]) == before


@pytest.mark.parametrize("marker,blocked", [("h7.done.json", True), ("h14.outcomes_opened.json", True), ("h3.done.json", False)])
def test_a_sibling_identity_in_the_active_journal_blocks_h7_h14_but_not_h3(wrapper, drive, upstream_ok, monkeypatch, marker, blocked):
    _no_runner(wrapper, monkeypatch)
    _marker_dir(drive["capstone"] / "FinalBuild" / "Weighted" / "_journal", _identity("4" * 64, "3" * 64, family="weighted_v2", mode="official"), marker)
    before = _tree(drive["capstone"])
    if blocked:
        with pytest.raises(AuditRequired):
            _preflight(wrapper, drive)
    else:
        _preflight(wrapper, drive)
    assert _tree(drive["capstone"]) == before


@pytest.mark.parametrize("kinds,same_pin,expected", [(("outcomes_opened",), True, None), (("outcomes_opened", "done"), True, "done"), (("outcomes_opened", "done"), False, None)])
def test_own_identity_markers_opened_without_done_or_with_another_pin_are_an_audit(wrapper, drive, upstream_ok, delivery, monkeypatch, kinds, same_pin, expected):
    _no_runner(wrapper, monkeypatch)
    _, result = delivery
    journal = Journal(drive["capstone"] / "FinalBuild" / "Weighted" / "_journal", _identity(result["lineage_aggregate"], result["config"]))
    pin = {"horizon": 14, "run": "run_1" if same_pin else "khac"}
    for kind in kinds:
        journal._exclusive_marker(14, kind, "a" * 32, {"h14_upstream_pin.json": pin_sha256(pin)})
    before = _tree(drive["capstone"])
    if expected is None:
        with pytest.raises(AuditRequired):
            _preflight(wrapper, drive)
    else:
        summary = _preflight(wrapper, drive)[0]
        assert summary["journal"]["states"] == {7: "none", 14: expected} and summary["journal"]["identity_dir"] == journal.dir.name
    assert _tree(drive["capstone"]) == before


def test_an_existing_result_is_only_verified_and_never_rewritten(wrapper, drive, upstream_ok, monkeypatch, capsys):
    _no_runner(wrapper, monkeypatch)
    target = drive["capstone"] / "FinalBuild_v2" / "Weighted_h7_h14" / "wx_run_1"
    target.mkdir(parents=True)
    (target / "run_manifest.json").write_text("{}", encoding="utf-8")
    checked: list[Path] = []
    monkeypatch.setattr(wrapper, "verify_result", lambda path, *a: checked.append(path) or {"statuses": {7: "ok", 14: "ok"}})
    before = _tree(drive["capstone"])
    wrapper.train(drive["capstone"], drive["work"], "wx_run_1")
    assert checked == [target] and _tree(drive["capstone"]) == before and "khong chay lai" in capsys.readouterr().out


def test_an_existing_result_that_does_not_match_the_delivery_is_refused(wrapper, drive, upstream_ok, monkeypatch):
    _no_runner(wrapper, monkeypatch)
    target = drive["capstone"] / "FinalBuild_v2" / "Weighted_h7_h14" / "wx_run_1"
    target.mkdir(parents=True)
    (target / "run_manifest.json").write_text(json.dumps({"mode": "wx_official", "config_sha256": "0" * 64}), encoding="utf-8")
    (target / "LINEAGE.json").write_text("{}", encoding="utf-8")
    before = _tree(drive["capstone"])
    with pytest.raises(RuntimeError, match="khớp"):
        wrapper.train(drive["capstone"], drive["work"], "wx_run_1")
    assert _tree(drive["capstone"]) == before


@pytest.mark.parametrize("statuses", [{7: "ok"}, {14: "ok"}])
def test_a_result_that_lacks_a_horizon_is_never_accepted_or_published(wrapper, drive, upstream_ok, monkeypatch, statuses):
    monkeypatch.setattr(wrapper, "verify_result", lambda path, *a: {"statuses": statuses})
    target = drive["capstone"] / "FinalBuild_v2" / "Weighted_h7_h14" / "wx_run_1"

    def fake_run(command, log):                                                          # runner "thanh cong" nhung chi mot horizon
        value = {command[i]: command[i + 1] for i in range(len(command) - 1) if command[i].startswith("--")}
        source = Path(value["--output-root"]) / DS / "wx_run_1"
        source.mkdir(parents=True)
        (source / "run_manifest.json").write_text("{}", encoding="utf-8")
        log.write_text("log", encoding="utf-8")
        return 0

    monkeypatch.setattr(wrapper, "run_logged", fake_run)
    with pytest.raises(RuntimeError, match="can du"):
        wrapper.train(drive["capstone"], drive["work"], "wx_run_1")
    assert not target.exists() and len(list((target.parent / "_failed").iterdir())) == 1
    target.mkdir()                                                                       # ket qua mot horizon da nam san o dich => cung khong duoc nhan
    before = _tree(drive["capstone"])
    _no_runner(wrapper, monkeypatch)
    with pytest.raises(RuntimeError, match="can du"):
        wrapper.train(drive["capstone"], drive["work"], "wx_run_1")
    assert _tree(drive["capstone"]) == before


def test_train_passes_the_fixed_drive_paths_and_exit_5_is_an_audit_with_a_saved_diagnostic(wrapper, drive, upstream_ok, monkeypatch):
    commands: list[list[str]] = []
    monkeypatch.setattr(wrapper, "run_logged", lambda command, log: commands.append(command) or 5)
    with pytest.raises(RuntimeError, match="AUDIT"):
        wrapper.train(drive["capstone"], drive["work"], "wx_run_1")
    (command,) = commands
    value = {command[i]: command[i + 1] for i in range(len(command) - 1) if command[i].startswith("--")}
    base = drive["capstone"] / "FinalBuild"
    assert value["--mode"] == "wx_official" and value["--journal-root"] == str(base / "Weighted" / "_journal")
    assert value["--regression-run-dir"] == str(base / "Regression" / "run_1") and value["--regression-h7-run-dir"] == str(base / "Regression" / "run_1_h7")
    assert value["--regression-journal-root"] == str(base / "Regression" / "_journal") and "--allow-env-drift" not in command
    assert Path(value["--regression-notebook-manifest"]).read_bytes() == D4.read_bytes()
    root = drive["capstone"] / "FinalBuild_v2" / "Weighted_h7_h14"
    (failed,) = (root / "_failed").iterdir()
    assert json.loads((failed / "failure.json").read_text(encoding="utf-8"))["exit_code"] == 5 and not (root / "wx_run_1").exists()


def test_env_drift_is_only_accepted_by_the_preflight_stage(wrapper, drive):
    with pytest.raises(SystemExit) as exc:
        wrapper.main(["--capstone-dir", str(drive["capstone"]), "--work-dir", str(drive["work"]), "--stage", "train", "--allow-env-drift"])
    assert exc.value.code == 2 and not (drive["capstone"] / "FinalBuild_v2").exists()
