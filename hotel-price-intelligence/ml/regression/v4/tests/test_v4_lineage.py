"""Test lineage notebook-native: tong hop tinh lai, doi MOT byte => hong, tep la, CRLF/LF, module nap ngoai manifest, config khop, delivery_id."""
from __future__ import annotations

import copy
import sys
import textwrap
from pathlib import Path

import pytest

from reg_v4.lineage import LineageError, aggregate_sha256, build_lineage, loaded_code_files, sha256_lf, verify_lineage


@pytest.fixture()
def code_root(tmp_path):
    root = tmp_path / "code"
    (root / "pkg_a").mkdir(parents=True)
    (root / "pkg_b").mkdir()
    (root / "pkg_a" / "__init__.py").write_bytes(b"")
    (root / "pkg_a" / "mod.py").write_bytes(b"X = 1\nY = 2\n")                                        # byte tuong minh (LF): write_text tren Windows doi sang CRLF
    (root / "pkg_b" / "__init__.py").write_bytes(b"")
    (root / "pkg_b" / "tool.py").write_bytes(b"def f():\n    return 3\n")
    return root


def _lineage(root, **kw):
    files = ["pkg_a/__init__.py", "pkg_a/mod.py", "pkg_b/__init__.py", "pkg_b/tool.py"]
    return build_lineage(code_root=root, relative_files=files, family="regression_v4", delivery_id="d1", config_sha256="a" * 64,
                         dataset_pin={"dataset_version": "ds"}, protocol={"eval_lock": "x"}, env_policy={"torch": "2.7.1"}, source={"git_head": "h", "dirty": False}, **kw)


def test_roundtrip_and_aggregate_recomputed(code_root):
    lin = _lineage(code_root)
    out = verify_lineage(lin, code_root=code_root, expect_family="regression_v4", expect_config_sha256="a" * 64, check_loaded_modules=False)
    assert out["verified"] and out["n_files"] == 4 and out["aggregate_sha256"] == aggregate_sha256(lin["code"]["files"]) and out["delivery_id"] == "d1"


def test_one_byte_change_is_detected(code_root):
    lin = _lineage(code_root)
    path = code_root / "pkg_a" / "mod.py"
    path.write_text("X = 1\nY = 3\n", encoding="utf-8")
    with pytest.raises(LineageError, match="pkg_a/mod.py"):
        verify_lineage(lin, code_root=code_root, check_loaded_modules=False)


def test_crlf_normalisation_does_not_change_hash(code_root):
    lin = _lineage(code_root)
    path = code_root / "pkg_b" / "tool.py"
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))                                  # %%writefile tren Windows
    assert sha256_lf(path) == lin["code"]["files"]["pkg_b/tool.py"]
    assert verify_lineage(lin, code_root=code_root, check_loaded_modules=False)["verified"]


def test_stray_py_file_in_pinned_package_is_rejected(code_root):
    lin = _lineage(code_root)
    (code_root / "pkg_a" / "extra.py").write_text("Z = 9\n", encoding="utf-8")
    with pytest.raises(LineageError, match="ngoai manifest"):
        verify_lineage(lin, code_root=code_root, check_loaded_modules=False)


def test_missing_file_and_forged_aggregate_and_bad_shapes(code_root):
    lin = _lineage(code_root)
    forged = copy.deepcopy(lin)
    forged["code"]["aggregate_sha256"] = "0" * 64
    with pytest.raises(LineageError, match="tong hop"):
        verify_lineage(forged, code_root=code_root, check_loaded_modules=False)
    for mutate, token in ((lambda l: l["code"]["files"].update({"../escape.py": "b" * 64}), "sai hinh dang"), (lambda l: l["code"]["files"].update({"pkg_a/mod.py": "zz"}), "sai hinh dang"),
                          (lambda l: l.update({"schema": "lineage-0"}), "schema"), (lambda l: l.update({"delivery_id": ""}), "delivery_id"), (lambda l: l.update({"family": "x"}), "family"),
                          (lambda l: l.update({"config_sha256": "b" * 64}), "config_sha256")):
        bad = _lineage(code_root)
        mutate(bad)
        if token == "sai hinh dang":                                                             # sua cap (files) phai tinh lai aggregate de chi ro loi hinh dang
            bad["code"]["aggregate_sha256"] = aggregate_sha256(bad["code"]["files"])
        with pytest.raises(LineageError, match=token):
            verify_lineage(bad, code_root=code_root, expect_family="regression_v4", expect_config_sha256="a" * 64, check_loaded_modules=False)
    (code_root / "pkg_b" / "tool.py").unlink()
    with pytest.raises(LineageError, match="khong ton tai"):
        verify_lineage(lin, code_root=code_root, check_loaded_modules=False)


def test_loaded_module_outside_manifest_is_detected(code_root, monkeypatch):
    lin = _lineage(code_root)
    sys_path = list(sys.path)
    monkeypatch.syspath_prepend(str(code_root))
    import importlib
    importlib.invalidate_caches()
    try:
        mod = importlib.import_module("pkg_a.mod")
        assert "pkg_a/mod.py" in loaded_code_files(code_root)
        assert verify_lineage(lin, code_root=code_root, check_loaded_modules=True)["verified"]         # moi thu da nap deu trong manifest
        (code_root / "pkg_b" / "late.py").write_text("W = 1\n", encoding="utf-8")
        monkeypatch.setitem(sys.modules, "pkg_b.late", importlib.import_module("pkg_b.late"))
        lin_missing = copy.deepcopy(lin)
        with pytest.raises(LineageError, match="ngoai manifest|khong thuoc manifest"):
            verify_lineage(lin_missing, code_root=code_root, check_loaded_modules=True)
    finally:
        for name in ("pkg_a", "pkg_a.mod", "pkg_b", "pkg_b.late", "pkg_b.tool"):
            sys.modules.pop(name, None)
        sys.path[:] = sys_path


def test_trailing_newline_variants_hash_equal_but_content_changes_do_not(code_root):
    lin = _lineage(code_root)
    path = code_root / "pkg_b" / "tool.py"
    for variant in (b"def f():\n    return 3", b"def f():\n    return 3\n\n\n", b"def f():\r\n    return 3\r\n"):
        path.write_bytes(variant)
        assert sha256_lf(path) == lin["code"]["files"]["pkg_b/tool.py"], variant
    for variant in (b"def f():\n    return 4\n", b"def f():\n  return 3\n", b"def f():\n    return 3 \n"):
        path.write_bytes(variant)
        assert sha256_lf(path) != lin["code"]["files"]["pkg_b/tool.py"], variant
