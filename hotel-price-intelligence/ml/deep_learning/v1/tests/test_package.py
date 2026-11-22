"""T21 (GPT 14 §4): goi Colab - safe_extract (traversal/tuyet doi/o dia/symlink/thiet bi/trung ten/CRC), runtime hash khong import, notebook, build + verify fail-closed (zip/payload/config/code/snapshot sai).

Cac test build/verify dung DU LIEU THAT (chi doc dataset nf1/nf3 + snapshot) - skip neu thieu; khong fit, khong doc nhan test.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from dltestenv import DATASETS_ROOT, REAL_AVAILABLE, V1_DIR

sys.path.insert(0, str(V1_DIR / "scripts"))
import package_for_colab as pk  # noqa: E402
from dl_training import baseline as bl  # noqa: E402
from dl_training import codeid  # noqa: E402

ML_DIR = V1_DIR.parents[1]
SNAPSHOT_ROOT = ML_DIR / "deep_learning" / "results" / "baseline_snapshot"
needs_package_inputs = pytest.mark.skipif(not (REAL_AVAILABLE and (SNAPSHOT_ROOT / "h1" / bl.MANIFEST_FILE).is_file() and (SNAPSHOT_ROOT / "h3" / bl.MANIFEST_FILE).is_file()),
                                          reason="can dataset nf1/nf3 + baseline snapshot (chi doc)")


def make_zip(path: Path, members: list[tuple[str, bytes, int]]) -> Path:
    """members: (ten, bytes, external_attr>>16 mode)."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data, mode in members:
            info = zipfile.ZipInfo(name, date_time=(2026, 11, 22, 0, 0, 0))
            info.external_attr = (mode or 0o100644) << 16
            zf.writestr(info, data)
    return path


# ------------------------------------------------------------------ ten giao hang
@pytest.mark.parametrize("bad", ["", "..", "../x", "a/b", "a\\b", "C:x", "/abs", "-x", ".hidden", "a" * 65, "x..y", "ten co dau cach"])
def test_T21_delivery_name_must_be_a_safe_basename(bad):
    with pytest.raises(pk.PackageError):
        pk.safe_delivery_name(bad)
    assert pk.safe_delivery_name("20261122_d1") == "20261122_d1"


@needs_package_inputs
def test_T21_bad_delivery_name_rejected_before_anything_is_created(tmp_path):
    out = tmp_path / "colab"
    with pytest.raises(pk.PackageError):
        pk.build("../escape", out, DATASETS_ROOT, SNAPSHOT_ROOT)
    assert not out.exists()


# ------------------------------------------------------------------ safe_extract
UNSAFE = [("traversal", "../evil.txt", 0), ("deep_traversal", "a/../../evil.txt", 0), ("absolute", "/etc/evil.txt", 0), ("drive_letter", "C:/evil.txt", 0), ("drive_relative", "C:evil.txt", 0),
          ("dot_component", "a/./b.txt", 0), ("empty_component", "a//b.txt", 0), ("colon_stream", "a.txt:stream", 0),
          ("symlink", "link", 0o120777), ("device", "dev", 0o020644), ("fifo", "fifo", 0o010644)]


@pytest.mark.parametrize("label,name,mode", UNSAFE)
def test_T21_safe_extract_rejects_unsafe_member_before_writing_anything(tmp_path, label, name, mode):
    z = make_zip(tmp_path / "bad.zip", [("ok.txt", b"hello", 0), (name, b"x", mode)])
    dest = tmp_path / "dest"
    with pytest.raises(ValueError):
        pk.safe_extract(z, dest)
    assert not any(dest.rglob("*")) and not (tmp_path / "evil.txt").exists()                      # KHONG ghi tep nao (ke ca 'ok.txt' hop le dung truoc thanh vien xau)


@pytest.mark.skipif(os.sep == "\\", reason="tren Windows zipfile doi backslash thanh '/' khi doc; ten co backslash chi ton tai tren Linux (Colab)")
def test_T21_safe_extract_rejects_backslash_member_on_posix(tmp_path):
    z = make_zip(tmp_path / "bs.zip", [("a\\evil.txt", b"x", 0)])
    with pytest.raises(ValueError):
        pk.safe_extract(z, tmp_path / "d")


def test_T21_safe_extract_rejects_duplicates_case_collisions_limits_and_crc(tmp_path):
    dup = make_zip(tmp_path / "dup.zip", [("a.txt", b"1", 0), ("a.txt", b"2", 0)])
    with pytest.raises(ValueError, match="trung"):
        pk.safe_extract(dup, tmp_path / "d1")
    case = make_zip(tmp_path / "case.zip", [("A.txt", b"1", 0), ("a.txt", b"2", 0)])
    with pytest.raises(ValueError, match="trung"):
        pk.safe_extract(case, tmp_path / "d2")
    big = make_zip(tmp_path / "big.zip", [("a.txt", b"x" * 100, 0)])
    with pytest.raises(ValueError, match="kich thuoc"):
        pk.safe_extract(big, tmp_path / "d3", max_total_bytes=10)
    with pytest.raises(ValueError, match="so thanh vien"):
        pk.safe_extract(big, tmp_path / "d4", max_members=0)
    good = tmp_path / "crc.zip"
    with zipfile.ZipFile(good, "w", zipfile.ZIP_STORED) as zf:                                    # STORED: byte du lieu nam nguyen van => lam hong tat dinh
        zf.writestr("a.txt", b"hello world" * 50)
    raw = bytearray(good.read_bytes())
    raw[raw.index(b"hello world") + 3] ^= 0xFF
    good.write_bytes(bytes(raw))
    with pytest.raises(ValueError, match="hong"):
        pk.safe_extract(good, tmp_path / "d5")
    assert not any((tmp_path / "d5").rglob("*"))
    garbage = tmp_path / "garbage.zip"
    with zipfile.ZipFile(garbage, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("a.txt", b"hello world" * 500)
    g = bytearray(garbage.read_bytes())
    g[40] ^= 0xFF                                                                                 # lam hong luong nen (zlib.error) => van la ValueError
    garbage.write_bytes(bytes(g))
    with pytest.raises(ValueError):
        pk.safe_extract(garbage, tmp_path / "d5b")
    empty = tmp_path / "empty.zip"
    zipfile.ZipFile(empty, "w").close()
    with pytest.raises(ValueError, match="so thanh vien"):
        pk.safe_extract(empty, tmp_path / "d6")


def test_T21_safe_extract_extracts_good_zip_refuses_nonempty_dest_and_never_overwrites(tmp_path):
    z = make_zip(tmp_path / "good.zip", [("dir/a.txt", b"A", 0), ("b.txt", b"B", 0)])
    dest = tmp_path / "dest"
    assert sorted(pk.safe_extract(z, dest)) == ["b.txt", "dir/a.txt"] and (dest / "dir" / "a.txt").read_bytes() == b"A"
    with pytest.raises(ValueError, match="da ton tai"):
        pk.safe_extract(z, dest)                                                                  # dich da ton tai (ke ca rong / thu muc/junction co san) => tu choi
    pre = tmp_path / "pre"
    pre.mkdir()
    (pre / "b.txt").write_bytes(b"OLD")
    with pytest.raises(ValueError):
        pk.safe_extract(z, pre)
    assert (pre / "b.txt").read_bytes() == b"OLD"


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="khong co symlink")
def test_T21_safe_extract_refuses_dest_that_contains_symlink_or_reparse(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    dest = tmp_path / "dest"
    dest.mkdir()
    try:
        os.symlink(outside, dest / "sub", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("khong du quyen tao symlink/junction")
    z = make_zip(tmp_path / "z.zip", [("sub/x.txt", b"x", 0)])
    with pytest.raises(ValueError, match="da ton tai"):
        pk.safe_extract(z, dest)
    assert not (outside / "x.txt").exists()


# ------------------------------------------------------------------ runtime hash khong import + notebook
def test_T21_inline_runtime_hash_equals_codeid_on_live_tree_and_changes_with_content(tmp_path):
    assert pk.runtime_hash(V1_DIR) == codeid.runtime_code_sha256()
    copy = tmp_path / "v1"
    shutil.copytree(V1_DIR / "dl_training", copy / "dl_training", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(V1_DIR / "configs", copy / "configs")
    shutil.copy2(V1_DIR / "UPSTREAM_MANIFEST.json", copy / "UPSTREAM_MANIFEST.json")
    base = pk.runtime_hash(copy)
    assert base == codeid.runtime_code_sha256()
    (copy / "dl_training" / "trainer.py").write_bytes((copy / "dl_training" / "trainer.py").read_bytes() + b"\n# x\n")
    assert pk.runtime_hash(copy) != base
    crlf = tmp_path / "v1crlf"
    shutil.copytree(copy, crlf)
    f = crlf / "dl_training" / "common.py"
    f.write_bytes(f.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert pk.runtime_hash(crlf) == pk.runtime_hash(copy)                                         # chuan hoa LF: CRLF khong doi bam


def _cell_text(nb, index):
    return "".join(nb["cells"][index]["source"])


def test_T21_notebook_structure_embeds_exact_helpers_logs_to_drive_and_never_installs_or_falls_back():
    nb = pk.notebook("t21_d1")
    assert nb["nbformat"] == 4 and [c["cell_type"] for c in nb["cells"]] == ["markdown", "code", "code", "code", "code", "code", "markdown"]
    ids = [c["id"] for c in nb["cells"]]
    assert len(set(ids)) == len(ids) and nb == pk.notebook("t21_d1") and nb != pk.notebook("t21_d2")      # ID xac dinh, tai lap; Drive mac dinh THEO DELIVERY
    code = "\n".join(_cell_text(nb, i) for i in (1, 2, 3, 4, 5))
    cell2 = _cell_text(nb, 2)
    for fn in (pk.safe_extract, pk.runtime_hash, pk.file_inventory, pk.verify_package):
        assert pk.inspect.getsource(fn) in cell2                                                   # nhung NGUYEN VAN: test thu chinh doan ma Colab chay; cung ham voi verifier cuc bo
    assert f"PIN_PROBE = {pk.PIN_PROBE!r}" in cell2 and pk.CALL_MARKER in cell2
    for forbidden in ("pip ", "!pip", "curl", "wget", "extractall", "rmtree", "--device cpu", "allow-test-mode", "regression", "mysql", "load_dotenv", "/content/dl_v1\"", "/content/datasets", "/content/snapshot"):
        assert forbidden not in code.replace("# Giải nén vào thư mục staging MỚI (mkdtemp) — KHÔNG xóa/ghi đè bất kỳ thư mục có sẵn nào (kể cả /content/datasets, /content/snapshot, /content/dl_v1 của việc khác).", ""), forbidden
    assert 'DRIVE_DIR = "/content/drive/MyDrive/CAPSTONE/DeepLearning/v1/t21_d1"' in _cell_text(nb, 1)
    assert code.count("--device") == 0 or '"cuda"' in code
    assert 'tee([sys.executable' in code and "/logs/" in _cell_text(nb, 1) and "runs" in code and "assert rc == 0" in _cell_text(nb, 3)                     # self-test CUDA phai dat truoc khi chay tiep
    assert 'tempfile.mkdtemp(prefix="dl_v1_", dir="/content")' in cell2 and "verify_package(DRIVE_DIR, STAGING)" in cell2
    assert all(v in code for v in ("CODE_DIR", "DATA_DIR", "SNAP_DIR")) and "{CODE_DIR}/scripts/train_dl.py" in code and "{CODE_DIR}/scripts/analyze_results.py" in code
    assert "THẤT BẠI" in cell2 and "package_verify_" in cell2 and cell2.index("verify_package(DRIVE_DIR, STAGING)") < cell2.index("CODE_DIR, DATA_DIR, SNAP_DIR =")   # bien nhan FAIL ghi truoc khi raise; CODE_DIR chi dat khi dat
    compile("\n".join(l for l in cell2.splitlines() if not l.startswith("!")), "cell2", "exec")


def test_T21_notebook_helpers_run_as_embedded_text(tmp_path):
    """exec dung doan ma dinh nghia trong o 2 cua notebook (khong dung ham trong module) tren zip that/hong."""
    text = _cell_text(pk.notebook("t21_d1"), 2)
    defs = text[text.index("def safe_extract"):text.index(pk.CALL_MARKER)]
    ns: dict = {}
    exec(compile(defs, "notebook_cell2", "exec"), ns)
    z = make_zip(tmp_path / "ok.zip", [("dl_training/x.py", b"x=1\n", 0)])
    assert ns["safe_extract"](z, tmp_path / "ok") == ["dl_training/x.py"]
    bad = make_zip(tmp_path / "bad.zip", [("../x", b"x", 0)])
    with pytest.raises(ValueError):
        ns["safe_extract"](bad, tmp_path / "bad")
    assert ns["runtime_hash"](V1_DIR) == codeid.runtime_code_sha256()
    assert set(ns["file_inventory"](V1_DIR / "configs")) == {p.name for p in (V1_DIR / "configs").iterdir() if p.is_file()}
    assert callable(ns["verify_package"]) and ns["PIN_PROBE"] == pk.PIN_PROBE


# ------------------------------------------------------------------ build + verify (du lieu that, chi doc)
@pytest.fixture(scope="module")
def delivery(tmp_path_factory):
    if not (REAL_AVAILABLE and (SNAPSHOT_ROOT / "h1" / bl.MANIFEST_FILE).is_file()):
        pytest.skip("can dataset nf1/nf3 + baseline snapshot")
    out = tmp_path_factory.mktemp("colab")
    final = pk.build("t21_d1", out, DATASETS_ROOT, SNAPSHOT_ROOT)
    return final


def _tamper_copy(delivery, tmp_path):
    d = tmp_path / "t21_copy"
    shutil.copytree(delivery, d)
    return d


def _read_zip(path):
    with zipfile.ZipFile(path) as zf:
        return {i.filename: zf.read(i) for i in zf.infolist()}


def _resign(d, zipname, entries):
    """Ke tan cong co nang luc: dong goi lai zip, cap nhat manifest (bam/bytes/n_entries) + SHA256SUMS de moi tang BAM deu khop; chi tang noi dung phai bat."""
    pk.write_zip(d / zipname, entries)
    man = json.loads((d / "PACKAGE_MANIFEST.json").read_text(encoding="utf-8"))
    man["files"][zipname] = {"sha256": pk.sha256_file(d / zipname), "bytes": (d / zipname).stat().st_size, "n_entries": len(entries)}
    (d / "PACKAGE_MANIFEST.json").write_bytes((pk.canonical_json(man) + "\n").encode("utf-8"))
    (d / "SHA256SUMS.txt").write_text(pk.sha256sums_text(d), encoding="utf-8", newline="\n")


@needs_package_inputs
def test_T21_built_delivery_exact_inventory_and_verified_as_colab_would(delivery):
    names = sorted(p.relative_to(delivery).as_posix() for p in delivery.rglob("*") if p.is_file())
    assert names == sorted(["HANDOFF.md", "PACKAGE_MANIFEST.json", "SHA256SUMS.txt", "dl_v1_colab.ipynb", *pk.PACKAGE_FILES])
    rep = pk.verify_delivery(delivery)
    man = json.loads((delivery / "PACKAGE_MANIFEST.json").read_text(encoding="utf-8"))
    assert rep["verified"] and man["schema"] == "dl-package-1" and man["identity"]["runtime_code_sha256"] == codeid.runtime_code_sha256()
    code = _read_zip(delivery / "upload" / "dl_v1_code.zip")
    allowed_files = set(pk.CODE_ALLOWLIST_FILES)
    assert all(n in allowed_files or n.startswith("dl_training/") for n in code) and not any("tests/" in n or n.endswith(".pyc") or "__pycache__" in n or n.endswith(".env") for n in code)
    import ast
    mods = set()
    for k, v in code.items():
        if k.endswith(".py"):
            for node in ast.walk(ast.parse(v.decode("utf-8"))):
                if isinstance(node, ast.Import):
                    mods |= {a.name.split(".")[0] for a in node.names}
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    mods.add(node.module.split(".")[0])
    unexpected = mods - {"numpy", "pandas", "pyarrow", "torch", "yaml", "psutil", "dl_training"} - set(sys.stdlib_module_names)
    assert not unexpected, unexpected                                                              # khong import regression/shared/classification/DB/mang ngoai closure
    snap = _read_zip(delivery / "upload" / "baseline_snapshot.zip")
    assert sorted(snap) == sorted(f"h{h}/{n}" for h in (1, 3) for n in pk.SNAPSHOT_FILES)
    import pyarrow.parquet as pq
    for h in (1, 3):
        assert "y_true" not in pq.ParquetFile(io.BytesIO(snap[f"h{h}/{bl.TEST_FILE}"])).schema_arrow.names and "y_true" in pq.ParquetFile(io.BytesIO(snap[f"h{h}/{bl.VALIDATION_FILE}"])).schema_arrow.names
    again = pk.verify_delivery(delivery)
    assert again == rep                                                                           # tat dinh


@needs_package_inputs
@pytest.mark.parametrize("case", ["zip_bytes", "missing_zip", "extra_file", "sums_missing", "sums_wrong", "manifest_edited", "notebook_edited", "handoff_edited"])
def test_T21_outer_layer_tamper_fails_closed(delivery, tmp_path, case):
    d = _tamper_copy(delivery, tmp_path)
    if case == "zip_bytes":
        z = d / "upload" / "dl_v1_code.zip"
        z.write_bytes(z.read_bytes() + b"x")
    elif case == "missing_zip":
        (d / "upload" / "datasets.zip").unlink()
    elif case == "extra_file":
        (d / "upload" / "extra.txt").write_text("x", encoding="utf-8")
    elif case == "sums_missing":
        (d / "SHA256SUMS.txt").unlink()
    elif case == "sums_wrong":
        (d / "SHA256SUMS.txt").write_text("0" * 64 + "  PACKAGE_MANIFEST.json\n", encoding="utf-8")
    elif case == "manifest_edited":
        m = json.loads((d / "PACKAGE_MANIFEST.json").read_text(encoding="utf-8"))
        m["identity"]["config_sha256"] = "0" * 64
        (d / "PACKAGE_MANIFEST.json").write_bytes((pk.canonical_json(m) + "\n").encode("utf-8"))
    elif case == "notebook_edited":
        (d / "dl_v1_colab.ipynb").write_bytes((d / "dl_v1_colab.ipynb").read_bytes() + b" ")
    else:
        (d / "HANDOFF.md").write_bytes((d / "HANDOFF.md").read_bytes() + b" ")
    with pytest.raises(pk.PackageError):
        pk.verify_delivery(d)


INNER_CASES = ["code_changed", "config_changed", "test_file_added", "env_file_added", "pycache_added", "member_missing", "traversal_member", "symlink_member", "dataset_payload",
               "dataset_extra_dir", "snapshot_ytrue", "snapshot_payload", "snapshot_extra", "code_extra_script", "dataset_extra_file", "cli_resigned_only_zip_sha", "cli_removed",
               "file_dir_conflict"]
OUTER_CASES = ["zip_bytes", "missing_zip", "extra_upload_file", "manifest_identity_edited", "extra_zip_key"]


def _repack_symlink(d, zname, entries):
    with zipfile.ZipFile(d / zname, "w", zipfile.ZIP_DEFLATED) as zf:
        for n, data in sorted(entries.items()):
            info = zipfile.ZipInfo(n, date_time=pk.ZIP_TIME)
            info.external_attr = (0o120777 if n.endswith("link.py") else 0o100644) << 16
            zf.writestr(info, data)
    m = json.loads((d / "PACKAGE_MANIFEST.json").read_text(encoding="utf-8"))
    m["files"][zname] = {"sha256": pk.sha256_file(d / zname), "bytes": (d / zname).stat().st_size, "n_entries": len(entries)}
    (d / "PACKAGE_MANIFEST.json").write_bytes((pk.canonical_json(m) + "\n").encode("utf-8"))
    (d / "SHA256SUMS.txt").write_text(pk.sha256sums_text(d), encoding="utf-8", newline="\n")


def _apply_inner_case(d, case):
    """Sua BAN SAO delivery `d` (manifest + upload/ + SHA256SUMS): dong goi lai zip va KY LAI bam zip trong manifest + SHA256SUMS, GIU NGUYEN identity/kiem ke/pin goc (ke tan cong co nang luc)."""
    code_cases = {"code_changed", "config_changed", "test_file_added", "env_file_added", "pycache_added", "member_missing", "traversal_member", "symlink_member", "code_extra_script",
                  "cli_resigned_only_zip_sha", "cli_removed", "file_dir_conflict"}
    if case in code_cases:
        zname, entries = "upload/dl_v1_code.zip", _read_zip(d / "upload" / "dl_v1_code.zip")
        if case == "code_changed":
            entries["dl_training/trainer.py"] += b"\n# tamper\n"
        elif case == "config_changed":
            entries["configs/train.yaml"] = entries["configs/train.yaml"].replace(b"batch_size: 512", b"batch_size: 256")
        elif case == "test_file_added":
            entries["tests/test_x.py"] = b"x=1\n"
        elif case == "env_file_added":
            entries[".env"] = b"SECRET=1\n"
        elif case == "pycache_added":
            entries["dl_training/__pycache__/x.cpython-313.pyc"] = b"\x00"
        elif case == "member_missing":
            del entries["dl_training/metrics.py"]
        elif case == "traversal_member":
            entries["../evil.py"] = b"x=1\n"
        elif case == "code_extra_script":                                                         # tep script THEM (khong thuoc bam runtime): chi kiem ke code bat duoc
            entries["scripts/extra_tool.py"] = b"x = 1\n"
        elif case == "cli_resigned_only_zip_sha":                                                 # phan vi du GPT m16: comment vo hai vao CLI; manifest chi doi SHA/bytes cua ZIP, giu identity/code_inventory
            entries["scripts/train_dl.py"] += b"\n# harmless comment\n"
        elif case == "cli_removed":
            del entries["scripts/analyze_results.py"]
        elif case == "file_dir_conflict":
            entries["dl_training/common.py/x.py"] = b"x=1\n"
        else:
            entries["dl_training/link.py"] = b"x"
        if case == "symlink_member":
            _repack_symlink(d, zname, entries)
        else:
            _resign(d, zname, entries)
    elif case in ("dataset_payload", "dataset_extra_dir", "dataset_extra_file"):
        entries = _read_zip(d / "upload" / "datasets.zip")
        if case == "dataset_payload":
            k = next(n for n in entries if n.endswith("samples.parquet"))
            entries[k] = entries[k][:-8] + b"\x00" * 8
        elif case == "dataset_extra_dir":
            entries["ds_other/samples.parquet"] = b"x"
        else:                                                                                     # tep THEM vao ben trong thu muc dataset da ghim: chi kiem ke toan cay bat duoc
            entries["ds_20261010_nf1/extra_note.json"] = b"{}"
        _resign(d, "upload/datasets.zip", entries)
    else:
        entries = _read_zip(d / "upload" / "baseline_snapshot.zip")
        if case == "snapshot_ytrue":
            import pyarrow.parquet as pq
            t = pq.read_table(io.BytesIO(entries["h1/" + bl.TEST_FILE]))
            t = t.append_column("y_true", t["current_price"])
            buf = io.BytesIO()
            pq.write_table(t, buf)
            entries["h1/" + bl.TEST_FILE] = buf.getvalue()
        elif case == "snapshot_payload":
            entries["h3/" + bl.VALIDATION_FILE] = entries["h3/" + bl.VALIDATION_FILE][:-8] + b"\x00" * 8
        else:
            entries["h1/extra.bin"] = b"x"
        _resign(d, "upload/baseline_snapshot.zip", entries)


def _apply_outer_case(d, case):
    if case == "zip_bytes":
        z = d / "upload" / "dl_v1_code.zip"
        z.write_bytes(z.read_bytes() + b"x")
    elif case == "missing_zip":
        (d / "upload" / "datasets.zip").unlink()
    elif case == "extra_upload_file":
        (d / "upload" / "extra.txt").write_text("x", encoding="utf-8")
    elif case == "manifest_identity_edited":
        m = json.loads((d / "PACKAGE_MANIFEST.json").read_text(encoding="utf-8"))
        m["identity"]["config_sha256"] = "0" * 64
        (d / "PACKAGE_MANIFEST.json").write_bytes((pk.canonical_json(m) + "\n").encode("utf-8"))
    else:
        m = json.loads((d / "PACKAGE_MANIFEST.json").read_text(encoding="utf-8"))
        m["files"]["upload/extra.zip"] = {"sha256": "0" * 64, "bytes": 1, "n_entries": 1}
        (d / "PACKAGE_MANIFEST.json").write_bytes((pk.canonical_json(m) + "\n").encode("utf-8"))


@needs_package_inputs
@pytest.mark.parametrize("case", INNER_CASES)
def test_T21_inner_payload_tamper_fails_closed_even_when_hashes_are_re_signed(delivery, tmp_path, case):
    d = _tamper_copy(delivery, tmp_path)
    _apply_inner_case(d, case)
    with pytest.raises(pk.PackageError):
        pk.verify_delivery(d)


@needs_package_inputs
def test_T21_delivery_never_overwritten_and_leftover_building_dir_is_not_ours(delivery, tmp_path):
    with pytest.raises(pk.PackageError, match="da ton tai"):
        pk.build("t21_d1", delivery.parent, DATASETS_ROOT, SNAPSHOT_ROOT)
    out = tmp_path / "root"
    (out / ".building_x1").mkdir(parents=True)
    with pytest.raises(pk.PackageError, match="da ton tai"):
        pk.build("x1", out, DATASETS_ROOT, SNAPSHOT_ROOT)
    assert (out / ".building_x1").is_dir() and not (out / "x1").exists()                          # khong xoa thu muc khong phai cua minh


@needs_package_inputs
def test_T21_cpu_selftest_runs_from_the_extracted_package_without_repo_on_path(delivery, tmp_path):
    """Giai nen bang safe_extract nhu Colab roi chay self-test CPU (khong CUDA) trong tien trinh `-I` voi cwd = thu muc giai nen: bang chung goi tu du, khong phu thuoc cay repo."""
    code = tmp_path / "dl_v1"
    pk.safe_extract(delivery / "upload" / "dl_v1_code.zip", code)
    probe = ("import sys, json; sys.path.insert(0, sys.argv[1]); import torch; from dl_training import runtime, codeid; from dl_training.config import load_config; from dl_training.selftest import run_selftest\n"
             "cfg = load_config(); runtime.set_threads(4, 1); runtime.apply_runtime(cfg['runtime'], device='cpu'); st = run_selftest(cfg, torch.device('cpu'))\n"
             "print(json.dumps({'passed': st['passed'], 'families': {k: v['ok'] for k, v in st['families'].items()}, 'codeid_root': str(codeid.V1_DIR), 'cuda': torch.cuda.is_available()}))")
    env = {**os.environ, "CUDA_VISIBLE_DEVICES": "-1", "OMP_NUM_THREADS": "4", "MKL_NUM_THREADS": "4", "OPENBLAS_NUM_THREADS": "4", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}
    r = subprocess.run([sys.executable, "-I", "-B", "-c", probe, str(code)], capture_output=True, text=True, cwd=str(code), env=env, timeout=600)
    assert r.returncode == 0, r.stderr[-1500:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["passed"] is True and all(out["families"].values()) and out["cuda"] is False and Path(out["codeid_root"]).resolve() == code.resolve()


# ------------------------------------------------------------------ P3 (GPT 16): dich/cha la junction/symlink
def _make_dir_link(link: Path, target: Path) -> None:
    """symlink thu truoc; Windows khong du quyen => junction (mklink /J, khong can admin). Skip CHI khi that su khong tao duoc loai nao."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return
    except (OSError, NotImplementedError):
        pass
    if os.name == "nt":
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True)
        if r.returncode == 0 and os.path.lexists(link):
            return
    pytest.skip("khong tao duoc symlink lan junction")


def test_T21_safe_extract_refuses_dest_that_is_itself_an_empty_link_and_writes_nothing(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    _make_dir_link(link, target)
    z = make_zip(tmp_path / "ok.zip", [("probe.txt", b"x", 0)])
    with pytest.raises(ValueError, match="da ton tai"):                                           # lexists(link) = True: khong di theo lien ket
        pk.safe_extract(z, link)
    assert list(target.iterdir()) == []


def test_T21_safe_extract_refuses_parent_that_is_a_link_and_writes_nothing(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    plink = tmp_path / "plink"
    _make_dir_link(plink, real)
    z = make_zip(tmp_path / "ok.zip", [("probe.txt", b"x", 0)])
    with pytest.raises(ValueError, match="trusted_parent"):
        pk.safe_extract(z, plink / "dest", trusted_parent=plink)
    with pytest.raises(ValueError, match="trusted_parent"):
        pk.safe_extract(z, plink / "dest2")                                                       # mac dinh trusted_parent = cha cua dest (la lien ket)
    assert list(real.iterdir()) == []


def test_T21_safe_extract_dest_must_be_direct_child_of_trusted_parent_and_conflicting_members_rejected(tmp_path):
    z = make_zip(tmp_path / "ok.zip", [("probe.txt", b"x", 0)])
    with pytest.raises(ValueError, match="con truc tiep"):
        pk.safe_extract(z, tmp_path / "a" / "b", trusted_parent=tmp_path)
    with pytest.raises(ValueError, match="trusted_parent"):
        pk.safe_extract(z, tmp_path / "nope" / "x")                                               # cha mac dinh khong ton tai
    conflict = make_zip(tmp_path / "conflict.zip", [("a", b"x", 0), ("a/b", b"y", 0)])
    with pytest.raises(ValueError, match="xung dot"):
        pk.safe_extract(conflict, tmp_path / "dc")
    assert not (tmp_path / "dc").exists()                                                         # loi phat hien TRUOC khi tao bat cu gi


# ------------------------------------------------------------------ chay thu NGUYEN VAN cac o notebook (stub Colab) - loi truoc train cung len "Drive"
NB_DELIVERY = "t21_nb"


def _run_cells(tmp_path, delivery, upto, tamper=None):
    """Thuc thi NGUYEN VAN ma cac o code cua notebook (chi doi Drive/`/content` sang thu muc tam, thay nvidia-smi bang lenh gia) voi google.colab gia. Dung chung filesystem gia `tmp_path/fs` qua nhieu lan goi."""
    import types
    nb = pk.notebook(NB_DELIVERY)
    cells = ["".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code"]
    fs = tmp_path / "fs"
    content = fs / "content"
    content.mkdir(parents=True, exist_ok=True)
    drive_dir = fs / "drive" / "MyDrive" / "CAPSTONE" / "DeepLearning" / "v1" / NB_DELIVERY
    if drive_dir.exists():
        shutil.rmtree(drive_dir)                                                                  # (thu muc test tu tao)
    shutil.copytree(delivery / "upload", drive_dir / "upload")
    shutil.copy2(delivery / "PACKAGE_MANIFEST.json", drive_dir / "PACKAGE_MANIFEST.json")
    if tamper:
        tamper(drive_dir)

    def localize(src: str) -> str:
        src = src.replace(f'"/content/drive/MyDrive/CAPSTONE/DeepLearning/v1/{NB_DELIVERY}"', repr(str(drive_dir)))
        src = src.replace('["nvidia-smi", "-L"]', '[sys.executable, "-c", "print(\'GPU stub\')"]')
        return src.replace('dir="/content"', f"dir={str(content)!r}")
    stub = types.ModuleType("google.colab")
    stub.drive = types.SimpleNamespace(mount=lambda path: None)
    saved = {k: sys.modules.get(k) for k in ("google", "google.colab")}
    sys.modules["google"] = types.ModuleType("google")
    sys.modules["google.colab"] = stub
    ns: dict = {"__name__": "notebook"}
    try:
        for i in range(upto):
            exec(compile(localize(cells[i]), f"cell{i + 1}", "exec"), ns)
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    return ns, drive_dir


def _receipts(drive_dir):
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((drive_dir / "logs").glob("package_verify_*.json"))]


@needs_package_inputs
def test_T21_notebook_cells_1_2_run_locally_run_full_preflight_and_log_pass_receipt_to_drive(delivery, tmp_path):
    ns, drive_dir = _run_cells(tmp_path, delivery, upto=2)
    assert any(p.name.startswith("nvidia_smi_") for p in (drive_dir / "logs").iterdir())             # tee ghi len Drive ngay tu o 1
    rec = _receipts(drive_dir)
    manifest = json.loads((delivery / "PACKAGE_MANIFEST.json").read_text(encoding="utf-8"))
    assert len(rec) == 1 and rec[0]["status"] == "pass" and rec[0]["runtime_code_sha256"] == manifest["identity"]["runtime_code_sha256"]
    code_dir = Path(ns["CODE_DIR"])
    assert (code_dir / "dl_training" / "runner.py").is_file() and code_dir.parent == Path(ns["STAGING"]) and Path(ns["STAGING"]).parent == tmp_path / "fs" / "content"
    assert Path(ns["DATA_DIR"]).parent == Path(ns["STAGING"]) and Path(ns["SNAP_DIR"]).parent == Path(ns["STAGING"])


@needs_package_inputs
@pytest.mark.parametrize("case", [*INNER_CASES, *OUTER_CASES])
def test_T21_notebook_cell2_and_local_verifier_make_the_same_decision_and_log_before_cell3(delivery, tmp_path, case):
    """Cung mot tep da bi sua (bam zip ky lai, identity/kiem ke/pin goc giu nguyen): verifier cuc bo VA o 2 cua notebook thuc te DEU tu choi; o 2 ghi bien nhan FAIL len Drive; khong chay o 3."""
    d = _tamper_copy(delivery, tmp_path)
    (_apply_inner_case if case in INNER_CASES else _apply_outer_case)(d, case)
    with pytest.raises(pk.PackageError):
        pk.verify_delivery(d)
    with pytest.raises(Exception) as err:
        _run_cells(tmp_path / "nb", d, upto=2)
    drive_dir = tmp_path / "nb" / "fs" / "drive" / "MyDrive" / "CAPSTONE" / "DeepLearning" / "v1" / NB_DELIVERY
    rec = _receipts(drive_dir)
    assert len(rec) == 1 and rec[0]["status"] == "fail" and rec[0]["error"]
    assert any("THẤT BẠI" in p.read_text(encoding="utf-8") for p in (drive_dir / "logs").glob("package_verify_*.log"))
    assert not any((drive_dir / "runs").rglob("*")) if (drive_dir / "runs").exists() else True       # chua train


@needs_package_inputs
def test_T21_notebook_cell3_selftest_failure_stops_and_leaves_logs_on_drive(delivery, tmp_path):
    """Self-test CUDA khong dat (may chinh: CLI tu choi) => o 3 DUNG (AssertionError), log self-test nam tren Drive; khong CPU fallback."""
    with pytest.raises(AssertionError, match="self-test"):
        _run_cells(tmp_path, delivery, upto=3)
    drive_dir = tmp_path / "fs" / "drive" / "MyDrive" / "CAPSTONE" / "DeepLearning" / "v1" / NB_DELIVERY
    logs = [p for p in (drive_dir / "logs").iterdir() if p.name.startswith("selftest_")]
    assert len(logs) == 1 and "exit=" in logs[0].read_text(encoding="utf-8") and "--device" in logs[0].read_text(encoding="utf-8")
    assert [r["status"] for r in _receipts(drive_dir)] == ["pass"]                                    # kiem goi da dat truoc o 3
    assert not (drive_dir / "runs").exists() or not any((drive_dir / "runs").rglob("h1"))             # chua train


@needs_package_inputs
def test_T21_P2_cell2_never_deletes_or_overwrites_preexisting_content_dirs_and_uses_fresh_staging(delivery, tmp_path):
    content = tmp_path / "fs" / "content"
    sentinels = {}
    for name in ("dl_v1", "datasets", "snapshot"):                                                    # ba ten CHUNG ma ban cu cua notebook da rmtree
        d = content / name
        d.mkdir(parents=True)
        f = d / "UNRELATED_KEEP.txt"
        f.write_text(f"du lieu cua viec khac trong {name}", encoding="utf-8")
        sentinels[f] = f.read_bytes()
    ns1, drive_dir = _run_cells(tmp_path, delivery, upto=2)
    ns2, _ = _run_cells(tmp_path, delivery, upto=2)                                                  # chay lai o 2 (reset/rerun)
    assert ns1["STAGING"] != ns2["STAGING"] and Path(ns1["STAGING"]).is_dir() and Path(ns2["STAGING"]).is_dir()
    assert (Path(ns1["CODE_DIR"]) / "dl_training" / "runner.py").is_file() and (Path(ns2["CODE_DIR"]) / "dl_training" / "runner.py").is_file()   # lan 1 khong bi xoa boi lan 2
    for f, data in sentinels.items():
        assert f.read_bytes() == data and sorted(p.name for p in f.parent.iterdir()) == ["UNRELATED_KEEP.txt"]
    assert not any(p.name in ("dl_training",) for name in ("dl_v1", "datasets", "snapshot") for p in (content / name).iterdir())
    # loi GIUA luc giai nen (zip co thanh vien xau): sentinel van nguyen, khong tep nao ghi ra ngoai staging
    def tamper(dd):
        z = dd / "upload" / "dl_v1_code.zip"
        entries = _read_zip(z)
        entries["../evil.py"] = b"x"
        pk.write_zip(z, entries)
        m = json.loads((dd / "PACKAGE_MANIFEST.json").read_text(encoding="utf-8"))
        m["files"]["upload/dl_v1_code.zip"].update(sha256=pk.sha256_file(z), bytes=z.stat().st_size)
        (dd / "PACKAGE_MANIFEST.json").write_bytes((pk.canonical_json(m) + "\n").encode("utf-8"))
    with pytest.raises(ValueError):
        _run_cells(tmp_path, delivery, upto=2, tamper=tamper)
    for f, data in sentinels.items():
        assert f.read_bytes() == data
    assert not (content / "evil.py").exists() and not (tmp_path / "fs" / "evil.py").exists()
    assert [r["status"] for r in _receipts(drive_dir)] == ["fail"]                                    # lan chay cuoi (thu muc Drive gia duoc dung lai moi lan): bien nhan FAIL
