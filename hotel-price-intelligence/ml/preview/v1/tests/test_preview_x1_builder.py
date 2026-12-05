"""Ban giao preview_x1: notebook tu chua, mo phong `%%writefile`, lineage, ma trung nguon, chay thu tu chinh goi da giai ra, trinh chay Colab."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from preview_x1 import pins
from reg_v4.lineage import LineageError, normalized_bytes, verify_lineage

V1 = Path(__file__).resolve().parents[1]
ML = V1.parents[1]
SCRIPT = V1 / "scripts" / "build_colab_notebook.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def builder():
    module = _load("preview_builder_under_test", SCRIPT)
    if not module.D4_ZIP.is_file():
        pytest.skip("thieu ZIP d4 tren may")
    return module


@pytest.fixture(scope="module")
def delivery(builder, tmp_path_factory):
    out = tmp_path_factory.mktemp("delivery") / "ModelPreview_test"
    manifest = builder.build(out)
    notebook = json.loads((out / builder.FOLDER / builder.NOTEBOOK).read_text(encoding="utf-8"))
    return out, manifest, notebook


def _src(cell) -> str:
    return "".join(cell["source"])


def _materialize(builder, notebook, lineage, root: Path, *, crlf: bool = False, mutate: tuple | None = None) -> Path:
    """Chay cell tao thu muc roi mo phong `%%writefile`."""
    prepare = next(_src(c) for c in notebook["cells"] if c["id"] == "prepare")
    exec(prepare.replace(builder.PKG_ROOT, root.as_posix()), {})
    for cell in notebook["cells"]:
        src = _src(cell)
        if cell["cell_type"] != "code" or not src.startswith("%%writefile "):
            continue
        first, _, body = src.partition("\n")
        path = Path(first[len("%%writefile "):].replace(builder.PKG_ROOT, root.as_posix()))
        if mutate and path.as_posix().endswith("/" + mutate[0]):
            assert mutate[1] in body
            body = body.replace(mutate[1], mutate[2], 1)
        data = body.encode("utf-8")
        path.write_bytes(data.replace(b"\n", b"\r\n") if crlf else data)
    return root


@pytest.mark.parametrize("crlf", [False, True])
def test_simulated_writefile_matches_lineage(builder, delivery, tmp_path, crlf):
    _, manifest, notebook = delivery
    root = _materialize(builder, notebook, manifest["lineage"], tmp_path / "pkg", crlf=crlf)
    on_disk = json.loads((root / "preview_lineage.json").read_text(encoding="utf-8"))
    assert on_disk == manifest["lineage"]
    info = verify_lineage(on_disk, code_root=root, expect_family=pins.FAMILY, expect_config_sha256=pins.CONFIG_SHA256, check_loaded_modules=False)
    assert info["delivery_id"] == builder.DELIVERY_ID and info["n_files"] == manifest["n_code_files"]


@pytest.mark.parametrize(("name", "old"), [("preview_x1/runner.py", "def run_preview("), ("preview_x1/compare14.py", "def run_comparison("), ("preview_x1/upstream14.py", "ratio_block"),
                                           ("training/v3_models.py", "def build_estimator(")])
def test_changed_embedded_code_fails_lineage(builder, delivery, tmp_path, name, old):
    _, manifest, notebook = delivery
    targets = [c for c in notebook["cells"] if _src(c).startswith("%%writefile") and _src(c).split("\n", 1)[0].endswith("/" + name) and old in _src(c)]
    assert targets
    root = _materialize(builder, notebook, manifest["lineage"], tmp_path / "pkg", mutate=(name, old, old + " "))
    with pytest.raises(LineageError):
        verify_lineage(manifest["lineage"], code_root=root, check_loaded_modules=False)


def test_delivery_files_cells_and_pins(builder, delivery):
    out, manifest, notebook = delivery
    folder = out / builder.FOLDER
    assert sorted(p.name for p in folder.iterdir()) == ["HANDOFF.md", "ModelPreview.ipynb", "NOTEBOOK_MANIFEST.json"]
    assert hashlib.sha256((folder / builder.NOTEBOOK).read_bytes()).hexdigest() == manifest["notebook_sha256"]
    for cell in notebook["cells"]:
        src = _src(cell)
        if cell["cell_type"] != "code":
            continue
        if not src.startswith("%%writefile"):
            compile(src, cell["id"], "exec")
        elif src.split("\n", 1)[0].endswith(".py"):
            compile(src.split("\n", 1)[1], cell["id"], "exec")
    install = next(_src(c) for c in notebook["cells"] if c["id"] == "install")
    for name, version in manifest["lineage"]["env_policy"]["pinned"].items():
        assert f'"{name}=={version}"' in install
    assert len({c["id"] for c in notebook["cells"]}) == len(notebook["cells"])
    text = json.dumps(notebook, ensure_ascii=False)
    for needle in ("D:\\\\MSE", "C:\\\\Users", "ADMIN", "@fsb", "password", "api_key", ".env.", "zipfile", "ZipFile("):
        assert needle not in text, needle
    assert "MyDrive/CAPSTONE" in text


def test_embedded_code_equals_its_sources(builder, delivery):
    _, manifest, _ = delivery
    files = manifest["lineage"]["code"]["files"]
    for rel, path in builder.added_sources().items():
        assert hashlib.sha256(normalized_bytes(path.read_bytes())).hexdigest() == files[rel], rel
    d4, lineage = builder.read_d4(builder.D4_ZIP)
    for rel, digest in lineage["code"]["files"].items():
        assert files[rel] == digest, rel
    assert set(files) == set(lineage["code"]["files"]) | set(builder.added_sources())


def test_builder_never_overwrites(builder, delivery):
    with pytest.raises(SystemExit):
        builder.build(delivery[0])


PACKAGE_RUN = textwrap.dedent("""
    import json, sys
    from pathlib import Path
    pkg, ml, work = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    sys.path[:0] = [str(pkg), str(pkg / "scripts")]
    sys.path += [str(ml / "diagnostics" / "v1" / "tests"), str(ml / "regression" / "v4" / "tests"), str(ml / "regression" / "tests"), str(ml / "preview" / "v1" / "tests")]
    import run_preview_x1_colab as colab
    from diag_fixtures import FEATURES, write_manifest
    from preview_fixtures import FAMILIES, identity, samples_frame
    from preview_x1 import consume, pins
    from preview_x1.runner import run_preview
    from preview_x1.upstream14 import FixedUpstream
    from reg_v4.contract import donor_for
    from reg_v4.data import LazyHorizonData
    from reg_v4.lineage import verify_lineage
    from reg_v4.locks import SplitAccess
    from reg_v4.runner import run_horizon_v4
    from v4_fixtures import small_cfg_v4

    capstone = work / "capstone"
    dataset = capstone / "Datasets" / colab.DATASET
    dataset.mkdir(parents=True)
    samples_frame().to_parquet(dataset / "samples.parquet", index=False)
    cfg = small_cfg_v4(families=FAMILIES)
    run = capstone / "FinalBuild" / "Regression" / "run_1"
    run.mkdir(parents=True)
    h3 = run_horizon_v4(SplitAccess(LazyHorizonData(dataset / "samples.parquet", 3, cfg)), list(FEATURES), 3, cfg, mode="official", out_dir=run, device_request="cpu")
    h14 = run_horizon_v4(SplitAccess(LazyHorizonData(dataset / "samples.parquet", 14, cfg)), list(FEATURES), 14, cfg, mode="official", out_dir=run, device_request="cpu",
                         donor=donor_for(14, cfg, {3: {**h3, "branch": "cv"}}))
    assert h14["status"] == "ok", h14.get("reason")
    expected = write_manifest(run, cfg)
    (run / "test_pred").mkdir(exist_ok=True)
    (run / "test_pred" / "marker.txt").write_text("x", encoding="utf-8")
    meta, ids = identity(FixedUpstream(run, expected=expected, config_sha256=cfg["config_sha256"], samples_file_sha256=None), cfg, dataset / "samples.parquet")
    aggregate = json.loads((pkg / "preview_lineage.json").read_text(encoding="utf-8"))["code"]["aggregate_sha256"]
    verifier = lambda path: colab.verify_result(path, aggregate, ids)
    seen = {}

    def fake_cli(command, log):
        # thay cho tien trinh run_preview_x1.py (ghim dataset that): goi cung run_preview tren luot da chep ve
        args = dict(zip(command[5::2], command[6::2]))
        seen["upstream"] = sorted(p.relative_to(args["--upstream-run"]).as_posix() for p in Path(args["--upstream-run"]).rglob("*"))
        upstream = FixedUpstream(args["--upstream-run"], expected=expected, config_sha256=cfg["config_sha256"], samples_file_sha256=None)
        lineage = json.loads(Path(args["--lineage"]).read_text(encoding="utf-8"))
        run_preview(samples_path=Path(args["--dataset-dir"]) / "samples.parquet", upstream=upstream, cfg=cfg, features=list(FEATURES), out_dir=Path(args["--out-dir"]),
                    delivery={"delivery_id": lineage["delivery_id"], "lineage_aggregate_sha256": lineage["code"]["aggregate_sha256"]}, dataset=meta,
                    read_marker_dir=Path(args["--read-marker-dir"]))
        log.write_text("log", encoding="utf-8")
        return 0

    def never(*a):
        raise AssertionError("khong duoc chay lai")

    target = colab.execute(capstone, work / "w1", "preview_run_1", pkg, run=fake_cli, verifier=verifier)
    assert not [p for p in seen["upstream"] if "test_lock" in p or p.startswith("test_pred")], seen["upstream"]
    again = colab.execute(capstone, work / "w2", "preview_run_1", pkg, run=never, verifier=verifier)
    assert again == target and (target / "run_manifest.json").is_file() and (target.parent / "preview_run_1.log").is_file()
    assert len(list(target.parent.glob("validation_read_started-*.json"))) == 1
    assert json.loads((target / "run_manifest.json").read_text(encoding="utf-8"))["comparison"]["status"] == "ok"
    try:
        colab.execute(capstone, work / "w3", "preview_run_2", pkg, run=lambda command, log: 1, verifier=verifier)
    except RuntimeError:
        pass
    else:
        raise AssertionError("loi phai noi len")
    assert list((capstone / colab.FOLDER / "_failed").glob("preview_run_2-*/failure.json")) and not (capstone / colab.FOLDER / "preview_run_2").exists()

    # duong "ket qua da co" voi buoc kiem MAC DINH (gia tri cua luot that): thu muc chi co manifest gia bi tu choi, khong chay lai
    forged = capstone / colab.FOLDER / "preview_run_3"
    forged.mkdir()
    gate = {"n": 1, "rtol": pins.REPLAY_RTOL, "max_rel_diff": 0.0, "n_over": 0, "pass": True}
    fake = {"schema": pins.SCHEMA, "family": pins.FAMILY, "horizon": pins.HORIZON, "state": "pass", "delivery": {"lineage_aggregate_sha256": aggregate}, "outputs": {},
            "dataset": {k: pins.EXPECTED[k] for k in ("dataset_name", "samples_file_sha256")},
            "replay": {"gates": {r: gate for r in (pins.PERSISTENCE_ROLE, *pins.SEALED_ROLES)}, "reload": gate}, "grants": {pins.EXPORT_ROLE: {"bundle": True}}}
    (forged / "run_manifest.json").write_text(json.dumps(fake), encoding="utf-8")
    for name in ("preview_run_3", "preview_run_1"):                                   # manifest gia; va ket qua tong hop (khong phai dataset that)
        try:
            colab.execute(capstone, work / "w4", name, pkg, run=never)
        except consume.NotGranted:
            pass
        else:
            raise AssertionError(f"{name} phai bi tu choi")
    loaded = {Path(m.__file__).resolve() for m in list(sys.modules.values()) if getattr(m, "__file__", None)}
    assert any(pkg.resolve() in p.parents for p in loaded)
    assert not [p for p in loaded if (ml / "preview" / "v1" / "preview_x1") in p.parents or (ml / "regression" / "v4" / "reg_v4") in p.parents]
    verify_lineage(json.loads((pkg / "preview_lineage.json").read_text(encoding="utf-8")), code_root=pkg, check_loaded_modules=True)
    print("PACKAGE_RUN ok")
""")


def test_materialized_package_runs_end_to_end(builder, delivery, tmp_path):
    pytest.importorskip("xgboost")
    _, manifest, notebook = delivery
    pkg = _materialize(builder, notebook, manifest["lineage"], tmp_path / "pkg")
    script = tmp_path / "runner" / "package_run.py"
    script.parent.mkdir()
    script.write_text(PACKAGE_RUN, encoding="utf-8")
    done = subprocess.run([sys.executable, "-B", "-X", "utf8", str(script), str(pkg), str(ML), str(tmp_path / "work")], capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert done.returncode == 0 and "PACKAGE_RUN ok" in done.stdout, done.stdout[-3000:] + done.stderr[-3000:]
