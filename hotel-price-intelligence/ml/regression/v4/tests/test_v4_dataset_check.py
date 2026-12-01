"""Test kiem cay dataset (B5): ghim SHA ben ngoai, SHA tung muc, bao cao, so tep; thu muc dataset official that (chi bam byte) phai qua."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from reg_v4.contract import load_config_v4
from reg_v4.dataset_check import DatasetTreeError, verify_dataset_tree

REAL = Path(__file__).resolve().parents[5] / "outputs" / "datasets" / "ds_20261201_off2"


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _tree(root: Path) -> tuple[Path, str]:
    (root / "inputs").mkdir(parents=True)
    (root / "reports").mkdir()
    files = {"samples.parquet": b"PAR1data", "data_dictionary.csv": b"column,group\n", "inputs/x.json": b"{}"}
    for name, data in files.items():
        (root / name).write_bytes(data)
    reports = {"split.json": b"{}", "validation.json": b"{\"a\":1}"}
    for name, data in reports.items():
        (root / "reports" / name).write_bytes(data)
    (root / "reports" / "REPORTS_MANIFEST.json").write_text(json.dumps({"reports": {n: {"file_sha256": _sha(d)} for n, d in reports.items()}}), encoding="utf-8")
    (root / "output_checksums.json").write_text(json.dumps({n: {"file_sha256": _sha(d)} for n, d in files.items()}), encoding="utf-8")
    return root, _sha((root / "output_checksums.json").read_bytes())


def test_valid_tree_passes(tmp_path):
    root, pin = _tree(tmp_path / "ds")
    out = verify_dataset_tree(root, expected_output_checksums_sha256=pin, expected_file_count=7)
    assert out["verified"] and out["n_files"] == 7 and out["n_pinned_entries"] == 3 + 2 + 1


@pytest.mark.parametrize("break_it,token", [
    (lambda r: (r / "samples.parquet").write_bytes(b"PAR1datX"), "samples.parquet"),
    (lambda r: (r / "reports" / "split.json").write_bytes(b"[]"), "reports/split.json"),
    (lambda r: (r / "extra.txt").write_bytes(b"x"), "ngoai manifest"),
    (lambda r: (r / "inputs" / "x.json").unlink(), "khong ton tai"),
    (lambda r: (r / "reports" / "REPORTS_MANIFEST.json").unlink(), "REPORTS_MANIFEST"),
])
def test_tamper_extra_or_missing_is_rejected(tmp_path, break_it, token):
    root, pin = _tree(tmp_path / "ds")
    break_it(root)
    with pytest.raises(DatasetTreeError, match=token):
        verify_dataset_tree(root, expected_output_checksums_sha256=pin, expected_file_count=7)


def test_external_pin_and_count_mismatch_are_rejected(tmp_path):
    root, pin = _tree(tmp_path / "ds")
    with pytest.raises(DatasetTreeError, match="ghim ben ngoai"):
        verify_dataset_tree(root, expected_output_checksums_sha256="0" * 64, expected_file_count=7)
    with pytest.raises(DatasetTreeError, match="so tep"):
        verify_dataset_tree(root, expected_output_checksums_sha256=pin, expected_file_count=8)
    manifest = json.loads((root / "output_checksums.json").read_text(encoding="utf-8"))
    manifest["samples.parquet"]["file_sha256"] = "1" * 64                                                # sua manifest => SHA manifest doi => khong khop ghim
    (root / "output_checksums.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(DatasetTreeError):
        verify_dataset_tree(root, expected_output_checksums_sha256=pin, expected_file_count=7)


@pytest.mark.skipif(not REAL.is_dir(), reason="dataset official khong co tren may nay")
def test_real_official_dataset_tree_passes_the_pinned_check():
    pin = load_config_v4()["dataset_pin"]
    out = verify_dataset_tree(REAL, expected_output_checksums_sha256=pin["output_checksums_sha256"], expected_file_count=pin["file_count"])
    assert out["n_files"] == 22 and out["n_pinned_entries"] == 14 + 6 + 1
