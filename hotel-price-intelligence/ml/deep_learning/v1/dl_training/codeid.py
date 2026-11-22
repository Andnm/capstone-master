"""Dinh danh ma runtime: bam (chuan hoa LF) cua moi .py/.yaml/.json trong dl_training + configs (khong tests/README/artifact). Doi 1 byte runtime => bam doi => phai dong goi/review lai."""
from __future__ import annotations

import hashlib
from pathlib import Path

from .common import sha256_json

V1_DIR = Path(__file__).resolve().parents[1]
PKG_DIR = Path(__file__).resolve().parent
RUNTIME_SUFFIXES = (".py", ".yaml", ".json")


def runtime_files() -> list[Path]:
    files = [p for p in sorted(PKG_DIR.rglob("*")) if p.is_file() and p.suffix in RUNTIME_SUFFIXES and "__pycache__" not in p.parts]
    files += [p for p in sorted((V1_DIR / "configs").glob("*")) if p.is_file() and p.suffix in RUNTIME_SUFFIXES]
    manifest = V1_DIR / "UPSTREAM_MANIFEST.json"
    if manifest.is_file():
        files.append(manifest)
    return files


def _lf_bytes(path: Path) -> bytes:
    return path.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def runtime_code_sha256() -> str:
    entries = {str(p.relative_to(V1_DIR)).replace("\\", "/"): hashlib.sha256(_lf_bytes(p)).hexdigest() for p in runtime_files()}
    return sha256_json(entries)


def runtime_code_listing() -> dict[str, str]:
    return {str(p.relative_to(V1_DIR)).replace("\\", "/"): hashlib.sha256(_lf_bytes(p)).hexdigest() for p in runtime_files()}
