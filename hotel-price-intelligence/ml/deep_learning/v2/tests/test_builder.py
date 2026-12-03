"""Builder notebook DL v2: cell hop le, mo phong `%%writefile` + verify lineage, doi mot byte => hong, ghim goi hoi quy, khong lo duong dan may/secret, thu tu cell xac minh/chep."""
from __future__ import annotations

import importlib.util
import base64
import hashlib
import json
import sys
from pathlib import Path

import pytest

from reg_v4.contract import load_config_v4
from dl_v2.config import with_hash
from reg_v4.lineage import LineageError, sha256_lf, verify_lineage

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "build_colab_notebook.py"


def _up_manifest(cfg_sha: str) -> bytes:
    data = {"delivery_id": "dREG", "notebook_sha256": "9" * 64, "lineage": {"code": {"aggregate_sha256": "a" * 64}, "config_sha256": cfg_sha}}
    return (json.dumps(data, indent=2).replace("\n", "\r\n") + "\r\n").encode("utf-8")


@pytest.fixture(scope="module")
def builder():
    spec = importlib.util.spec_from_file_location("build_dl_notebook_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    load_config = mod.load_config

    def fixture_config(*args, **kwargs):
        cfg = load_config(*args, **kwargs)
        raw = _up_manifest(cfg["upstream"]["config_sha256"])
        cfg["upstream"].update(notebook_manifest_sha256=hashlib.sha256(raw).hexdigest(), lineage_aggregate_sha256="a" * 64)
        return with_hash(cfg)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(mod, "load_config", fixture_config)
        yield mod


@pytest.fixture(scope="module")
def built(builder):
    return builder.build_notebook("dd_test", _up_manifest(load_config_v4()["config_sha256"]))


def _src(cell) -> str:
    return "".join(cell["source"])


def _simulate(notebook, root: Path, *, mutate: dict | None = None) -> None:
    for cell in notebook["cells"]:
        src = _src(cell)
        if cell["cell_type"] != "code" or not src.startswith("%%writefile "):
            continue
        first, _, body = src.partition("\n")
        path = Path(first[len("%%writefile "):].strip().replace("/content/dl_v2_pkg", str(root)))
        if mutate and path.name in mutate:
            body = body.replace(*mutate[path.name])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body.encode("utf-8"))


def test_structure_and_cell_order(built, builder):
    notebook, _ = built
    codes = [_src(c) for c in notebook["cells"] if c["cell_type"] == "code"]
    assert notebook["cells"][0]["cell_type"] == "markdown" and "deep learning" in _src(notebook["cells"][0]).lower()
    first_wf = next(i for i, c in enumerate(codes) if c.startswith("%%writefile"))
    assert "pip" in codes[0] and "download.pytorch.org/whl/" in codes[0] and "Lech phien ban ghim" in codes[1] and "drive.mount" in codes[3] and first_wf > 4
    assert codes[2] == _src(builder.RB.nvidia_gpu_info_cell())
    idx = {k: next(i for i, c in enumerate(codes) if k in c) for k in ("verify_lineage(lineage", 'run_dl_v2.py", "--dataset-dir"', "baseline = verify_dl_run", "RUN HOP LE")}
    assert idx["verify_lineage(lineage"] < idx['run_dl_v2.py", "--dataset-dir"'] < idx["baseline = verify_dl_run"] < idx["RUN HOP LE"]
    for c in codes:
        if not c.startswith("%%writefile") and not c.startswith("import os\nfor d in"):
            compile(c.replace("%%writefile", "#"), "<cell>", "exec")


def test_pins_come_from_config_and_binds_the_regression_delivery(builder, built, tmp_path):
    notebook, lineage = built
    cfg = builder.load_config(reg_cfg=load_config_v4())
    install = _src(notebook["cells"][1])
    for name, ver in cfg["environment"]["expected_versions"].items():
        assert f'"{name}": "{ver}"' in install
    assert lineage["protocol"]["upstream_delivery"]["delivery_id"] == "dREG" and lineage["family"] == "dl_v2" and lineage["config_sha256"] == cfg["config_sha256"]
    up = next(_src(c) for c in notebook["cells"] if "upstream_notebook_manifest.json" in _src(c)[:120] and _src(c).startswith("%%writefile"))
    raw = _up_manifest(cfg["upstream"]["config_sha256"])
    assert base64.b64decode(up.partition("\n")[2].strip(), validate=True) == raw
    (tmp_path / "upstream_notebook_manifest.json.b64").write_bytes(up.partition("\n")[2].encode("ascii"))
    exec(builder.RB.UPSTREAM_MANIFEST_SETUP, {"PKG": str(tmp_path)})
    assert (tmp_path / "upstream_notebook_manifest.json").read_bytes() == raw
    with pytest.raises(ValueError, match="upstream.config_sha256"):
        builder.build_notebook("dd_x", _up_manifest("0" * 64))
    with pytest.raises(ValueError, match="upstream.notebook_manifest_sha256"):
        builder.build_notebook("dd_x", raw + b" ")


def test_simulated_writefile_passes_lineage_and_any_one_byte_change_fails(built, tmp_path):
    notebook, lineage = built
    _simulate(notebook, tmp_path / "ok")
    on_disk = json.loads((tmp_path / "ok" / "lineage.json").read_text(encoding="utf-8"))
    assert on_disk == lineage
    info = verify_lineage(on_disk, code_root=tmp_path / "ok", expect_family="dl_v2", check_loaded_modules=False)
    assert info["verified"] and info["n_files"] == len(lineage["code"]["files"])
    for name, edit in (("runner.py", ("def publish_units(", "def publish_units_(")), ("upstream_pin.py", ("AuditRequired", "AuditRequireD")), ("dl_v2.yaml", ("DL-PROTO-v2", "DL-PROTO-v3")), ("journal.py", ("readonly", "readonlY"))):
        root = tmp_path / name.replace(".", "_")
        _simulate(notebook, root, mutate={name: edit})
        with pytest.raises(LineageError):
            verify_lineage(lineage, code_root=root, check_loaded_modules=False)
    (tmp_path / "ok" / "dl_v2" / "injected.py").write_bytes(b"X = 1\n")
    with pytest.raises(LineageError, match="ngoai manifest"):
        verify_lineage(lineage, code_root=tmp_path / "ok", check_loaded_modules=False)


def test_embedded_code_equals_repo_code_and_has_no_local_paths_or_secrets(builder, built):
    notebook, lineage = built
    for rel, path in builder.code_files().items():
        assert sha256_lf(path) == lineage["code"]["files"][rel], rel
    text = json.dumps(notebook, ensure_ascii=False)
    for needle in ("D:\\\\MSE", "C:\\\\Users", "ADMIN", "@fsb", "password", "api_key", "secret"):
        assert needle not in text, needle
    assert "/content/drive/MyDrive/CAPSTONE/Regression" in text and "/content/drive/MyDrive/CAPSTONE/DeepLearning" in text


def test_copy_and_verify_flow_uses_readonly_journal_root_and_verify_only_flag(built):
    notebook, _ = built
    codes = [_src(c) for c in notebook["cells"] if c["cell_type"] == "code" and not _src(c).startswith("%%writefile")]
    copy_cell = next(c for c in codes if "shutil.copytree(src, stage)" in c)
    assert copy_cell.index("verify_dl_run(src, journal_root=JOURNAL_DRIVE)") < copy_cell.index("shutil.copytree(src, stage)") < copy_cell.index("verify_dl_run(stage, journal_root=JOURNAL_DRIVE)") < copy_cell.index("os.rename(stage, OUT_DRIVE)")
    decl = next(c for c in codes if "VERIFY_ONLY = False" in c)
    assert "assert not os.path.exists(OUT_DRIVE)" in decl and "if VERIFY_ONLY:" in decl
    run_cell = next(c for c in codes if 'run_dl_v2.py", "--dataset-dir"' in c)
    assert run_cell.index("assert not VERIFY_ONLY") < run_cell.index("Popen") and "rc != 5" in run_cell and "--regression-notebook-manifest" in run_cell
    for c in codes:
        assert "os.listdir(JOURNAL_DRIVE)" not in c and "journal_dir=" not in c


def test_handoff_pins_notebook_upstream_and_explains_verify_only(builder, tmp_path):
    out = tmp_path / "dd"
    mf = tmp_path / "up.json"
    mf.write_bytes(_up_manifest(load_config_v4()["config_sha256"]))
    assert builder.main(["--out", str(out), "--delivery-id", "dd_h", "--upstream-manifest", str(mf)]) == 0
    manifest = json.loads((out / "NOTEBOOK_MANIFEST.json").read_text(encoding="utf-8"))
    text = (out / "HANDOFF.md").read_text(encoding="utf-8")
    for needle in (manifest["notebook_sha256"], manifest["lineage"]["code"]["aggregate_sha256"], "dREG", "a" * 64, "VERIFY_ONLY", "--journal-root", "REG_RUN_ID", "exit 5"):
        assert needle in text, needle
    assert builder.main(["--out", str(out), "--delivery-id", "dd_h2", "--upstream-manifest", str(mf)]) == 2          # khong ghi de thu muc giao hang
