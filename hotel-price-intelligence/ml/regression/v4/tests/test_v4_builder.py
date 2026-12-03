"""Test builder notebook Colab: cell hop le, mo phong `%%writefile` + verify lineage, doi mot byte => hong, khong lo duong dan may/secret, ghim khop config."""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from reg_v4.contract import load_config_v4
from reg_v4.lineage import LineageError, verify_lineage

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "build_colab_notebook.py"


@pytest.fixture(scope="module")
def builder():
    spec = importlib.util.spec_from_file_location("build_colab_notebook_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def built(builder):
    notebook, lineage = builder.build_notebook("d_test")
    return notebook, lineage


def _src(cell) -> str:
    return "".join(cell["source"])


def _simulate_writefile(notebook, root: Path, *, crlf: bool = False, mutate: dict | None = None) -> None:
    for cell in notebook["cells"]:
        src = _src(cell)
        if cell["cell_type"] != "code" or not src.startswith("%%writefile "):
            continue
        first, _, body = src.partition("\n")
        path = Path(first[len("%%writefile "):].strip().replace("/content/reg_v4_pkg", str(root)))
        if mutate and path.name in mutate:
            body = body.replace(*mutate[path.name])
        path.parent.mkdir(parents=True, exist_ok=True)
        data = body.encode("utf-8")
        path.write_bytes(data.replace(b"\n", b"\r\n") if crlf else data)


def test_notebook_structure_and_cell_order(built, builder):
    notebook, lineage = built
    cells = notebook["cells"]
    assert notebook["nbformat"] == 4 and cells[0]["cell_type"] == "markdown"
    codes = [_src(c) for c in cells if c["cell_type"] == "code"]
    assert "pip" in codes[0] and "os.kill(os.getpid(), 9)" in codes[0]                      # cell 1: cai ghim
    assert "md.version(n) != v" in codes[1] and "drive.mount" in codes[2]
    assert codes[3] == _src(builder.nvidia_gpu_info_cell())
    first_write = next(i for i, c in enumerate(codes) if c.startswith("%%writefile"))
    last_write = max(i for i, c in enumerate(codes) if c.startswith("%%writefile"))
    assert first_write > 3 and all(c.startswith("%%writefile") for c in codes[first_write:last_write + 1])
    assert codes[last_write].startswith("%%writefile /content/reg_v4_pkg/lineage.json")
    assert "verify_lineage" in codes[last_write + 1] and "train_models_v4.py" in codes[last_write + 2] and "--mode\", mode" in codes[last_write + 2]
    written = {c.split("\n", 1)[0].split()[1] for c in codes if c.startswith("%%writefile")}
    assert written == {f"/content/reg_v4_pkg/{rel}" for rel in lineage["code"]["files"]} | {"/content/reg_v4_pkg/lineage.json"}


def test_pins_come_from_config_and_install_cell_compiles(built):
    notebook, _ = built
    cfg = load_config_v4()
    install = _src(next(c for c in notebook["cells"] if c["cell_type"] == "code"))
    pins = json.loads(re.search(r"PINS = (\{.*\})", install).group(1))
    assert pins == cfg["environment"]["expected_versions"]
    for cell in notebook["cells"]:
        if cell["cell_type"] == "code" and not _src(cell).startswith("%%writefile"):
            src = _src(cell)
            compile(src, "<cell>", "exec")                                                    # moi cell thuong deu hop le cu phap
    for cell in notebook["cells"]:
        src = _src(cell)
        if cell["cell_type"] == "code" and src.startswith("%%writefile") and src.split("\n", 1)[0].endswith(".py"):
            compile(src.split("\n", 1)[1], "<writefile>", "exec")


@pytest.mark.parametrize(("stdout", "error", "expected"), [
    ("GPU 0: Tesla T4\n", None, "GPU 0: Tesla T4"),
    ("\n", None, "No GPU listed by nvidia-smi."),
    ("", FileNotFoundError(), "NVIDIA GPU check unavailable."),
    ("", subprocess.CalledProcessError(1, ["nvidia-smi", "-L"]), "NVIDIA GPU check unavailable."),
])
def test_nvidia_info_cell_is_optional(builder, monkeypatch, capsys, stdout, error, expected):
    def run(args, *, capture_output, text, check):
        assert args == ["nvidia-smi", "-L"] and capture_output and text and check
        if error is not None:
            raise error
        return subprocess.CompletedProcess(args, 0, stdout=stdout)

    monkeypatch.setattr(subprocess, "run", run)
    exec(_src(builder.nvidia_gpu_info_cell()), {})
    assert expected in capsys.readouterr().out


@pytest.mark.parametrize("crlf", [False, True])
def test_simulated_writefile_passes_lineage_verification(built, tmp_path, crlf):
    notebook, lineage = built
    _simulate_writefile(notebook, tmp_path, crlf=crlf)
    on_disk = json.loads((tmp_path / "lineage.json").read_text(encoding="utf-8"))
    assert on_disk == lineage
    info = verify_lineage(on_disk, code_root=tmp_path, expect_family="regression_v4", expect_config_sha256=load_config_v4()["config_sha256"], check_loaded_modules=False)
    assert info["verified"] and info["delivery_id"] == "d_test" and info["n_files"] == len(lineage["code"]["files"])


def test_one_byte_change_in_any_embedded_file_fails(built, tmp_path):
    notebook, lineage = built
    for name, edit in (("runner.py", ("def _stable(", "def _stablX(")), ("locks.py", ("AccessViolation", "AccessViolatioN")), ("train_v4.yaml", ("version: train-v4.0.0", "version: train-v4.0.1")),
                       ("v3_select.py", ("def champion(", "def champioN(")), ("feature_spec.py", ("\n", "\n#\n"))):
        root = tmp_path / name.replace(".", "_")
        _simulate_writefile(notebook, root, mutate={name: edit})
        with pytest.raises(LineageError):
            verify_lineage(lineage, code_root=root, check_loaded_modules=False)


def test_stray_extra_python_file_in_package_fails(built, tmp_path):
    notebook, lineage = built
    _simulate_writefile(notebook, tmp_path)
    (tmp_path / "reg_v4" / "extra_injected.py").write_bytes(b"X = 1\n")
    with pytest.raises(LineageError, match="ngoai manifest"):
        verify_lineage(lineage, code_root=tmp_path, check_loaded_modules=False)


def test_notebook_contains_no_local_paths_secrets_or_dataset_values(built):
    notebook, _ = built
    text = json.dumps(notebook, ensure_ascii=False)
    for needle in ("D:\\\\MSE", "C:\\\\Users", "ADMIN", "@fsb", "password", "api_key", "secret", "samples.parquet\"", ".env"):
        assert needle not in text, needle
    assert "/content/drive/MyDrive/CAPSTONE/Datasets" in text and "ds_20261201_off2" in text


def test_embedded_code_equals_repo_code_modulo_newlines(builder, built):
    notebook, lineage = built
    from reg_v4.lineage import sha256_lf
    for rel, path in builder.code_files().items():
        assert sha256_lf(path) == lineage["code"]["files"][rel], rel


def test_builder_refuses_non_empty_output_dir(builder, tmp_path, capsys):
    out = tmp_path / "delivery"
    out.mkdir()
    (out / "x.txt").write_text("x", encoding="utf-8")
    assert builder.main(["--out", str(out), "--delivery-id", "d1"]) == 2
    out2 = tmp_path / "delivery2"
    assert builder.main(["--out", str(out2), "--delivery-id", "d1"]) == 0
    manifest = json.loads((out2 / "NOTEBOOK_MANIFEST.json").read_text(encoding="utf-8"))
    nb = out2 / manifest["notebook"]
    import hashlib
    assert hashlib.sha256(nb.read_bytes()).hexdigest() == manifest["notebook_sha256"] and manifest["family"] == "regression_v4"


def test_handoff_pins_notebook_dataset_and_test_lock_rule(builder, tmp_path):
    out = tmp_path / "d"
    assert builder.main(["--out", str(out), "--delivery-id", "dh"]) == 0
    manifest = json.loads((out / "NOTEBOOK_MANIFEST.json").read_text(encoding="utf-8"))
    text = (out / "HANDOFF.md").read_text(encoding="utf-8")
    cfg = load_config_v4()
    for needle in (manifest["notebook_sha256"], manifest["lineage"]["code"]["aggregate_sha256"], cfg["config_sha256"], cfg["dataset_pin"]["output_checksums_sha256"], cfg["dataset_pin"]["content_sha256"],
                   "test_lock", "22 tep", "RUN_ID"):
        assert needle in text, needle


def test_notebook_verifies_locally_before_publishing_copies_atomically_and_verifies_the_drive_copy(built):
    notebook, lineage = built
    codes = ["".join(c["source"]) for c in notebook["cells"] if c["cell_type"] == "code"]
    assert "scripts/verify_regression_run.py" in lineage["code"]["files"] and "reg_v4/verify_run.py" in lineage["code"]["files"]
    copy_cell = next(c for c in codes if "shutil.copytree(src, stage)" in c)
    i_base = copy_cell.index("verify_regression_run(src, journal_root=JOURNAL_DRIVE)")                    # (1) baseline cuc bo gom journal TRUOC khi publish
    i_copy, i_stage = copy_cell.index("shutil.copytree(src, stage)"), copy_cell.index("verify_regression_run(stage, journal_root=JOURNAL_DRIVE)")
    assert i_base < i_copy < i_stage < copy_cell.index("os.rename(stage, OUT_DRIVE)")                    # (2) ban chep gom journal truoc khi doi ten
    assert copy_cell.count("lineage_matches(") == 3 and "assert not VERIFY_ONLY" in copy_cell              # LINEAGE doi chieu o baseline + ban chep
    assert "stage = f\"{stage_root}/{RUN_ID}\"" in copy_cell and ".partial-" in copy_cell                  # thu muc tam co ten == RUN_ID, doi ten sau khi kiem
    final = next(c for c in codes if "verify_regression_run(OUT_DRIVE, journal_root=JOURNAL_DRIVE)" in c)  # (3) ban Drive
    assert "lineage cua run khac goi notebook" in final and "RUN HOP LE" in final
    for c in (c for c in codes if not c.startswith("%%writefile")):                                         # KHONG do tim journal theo config+mode (GPT 40): identity tinh tu chinh run (chi cell dieu khien, khong phai ma nhung)
        assert "os.listdir(JOURNAL_DRIVE)" not in c and "len(mine)" not in c and "journal_dir=" not in c
    assert codes.index(final) > codes.index(copy_cell)
    for c in (copy_cell, final):
        compile(c, "<cell>", "exec")


def test_notebook_verify_only_flag_blocks_train_and_copy_and_relaxes_only_the_existing_dir_check(built):
    notebook, _ = built
    codes = ["".join(c["source"]) for c in notebook["cells"] if c["cell_type"] == "code"]
    decl = next(c for c in codes if "VERIFY_ONLY = False" in c)
    assert "assert not os.path.exists(OUT_DRIVE)" in decl and "if VERIFY_ONLY:" in decl and "os.path.isdir(OUT_DRIVE)" in decl
    train = next(c for c in codes if 'run("official", RUN_ID)' in c)
    assert train.index("assert not VERIFY_ONLY") < train.index('rc = run("official", RUN_ID)')


def test_handoff_explains_how_to_rerun_only_the_final_verification(builder, tmp_path):
    out = tmp_path / "dv"
    assert builder.main(["--out", str(out), "--delivery-id", "dv"]) == 0
    text = (out / "HANDOFF.md").read_text(encoding="utf-8")
    for needle in ("VERIFY_ONLY", "--journal-root", "khong tao thu muc", "KHONG chay lai train"):
        assert needle in text, needle
