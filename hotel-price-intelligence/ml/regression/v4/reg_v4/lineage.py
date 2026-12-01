"""Lineage notebook-native (GPT 06 muc 6): ma duoc `%%writefile` tu notebook; ghim bang SHA-256 (CRLF->LF) tung tep + tong hop; config; dataset; delivery ID cap ben ngoai.

- `build_lineage(...)` (luc dung notebook, chay o may nguoi dung/repo): ghi manifest nhung trong notebook.
- `verify_lineage(...)` (luc chay tren Colab, fail-closed): tinh lai SHA tung tep tren dia, tong hop, tap tep `.py` duoi `code_root` == manifest (khong tep la), moi module da nap
  thuoc code_root deu co trong manifest, config SHA khop. Khong tin `aggregate_sha256` khai bao: tinh lai.
Notebook SHA va delivery ID do ben ngoai cap (HANDOFF); ben trong chi GHI delivery_id vao run manifest, khong tu chung minh.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Mapping

LINEAGE_SCHEMA = "lineage-1"
_HEX64 = set("0123456789abcdef")


class LineageError(RuntimeError):
    pass


def sha256_lf(path: Path) -> str:
    """SHA-256 cua noi dung da chuan hoa xuong dong (CRLF/CR -> LF): `%%writefile` tren Windows doi LF thanh CRLF, tren Colab giu nguyen."""
    return hashlib.sha256(normalized_bytes(Path(path).read_bytes())).hexdigest()


def normalized_bytes(data: bytes) -> bytes:
    """Chuan hoa de so sanh: CRLF/CR -> LF va dung MOT xuong dong cuoi (`%%writefile` doi LF thanh CRLF tren Windows va co the them/giu xuong dong cuoi). Moi thay doi khac => SHA doi."""
    data = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return data.rstrip(b"\n") + b"\n" if data.strip(b"\n") else b""


def aggregate_sha256(files: Mapping[str, str]) -> str:
    return hashlib.sha256(json.dumps(dict(files), sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _is_hex64(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and set(value) <= _HEX64


def build_lineage(*, code_root: Path, relative_files: list[str], family: str, delivery_id: str, config_sha256: str, dataset_pin: Mapping[str, Any], protocol: Mapping[str, Any],
                  env_policy: Mapping[str, Any], source: Mapping[str, Any]) -> dict[str, Any]:
    files = {rel: sha256_lf(Path(code_root) / rel) for rel in sorted(relative_files)}
    return {"schema": LINEAGE_SCHEMA, "family": family, "delivery_id": delivery_id, "code": {"files": files, "aggregate_sha256": aggregate_sha256(files)},
            "config_sha256": config_sha256, "dataset_pin": dict(dataset_pin), "protocol": dict(protocol), "env_policy": dict(env_policy), "source": dict(source)}


def loaded_code_files(code_root: Path) -> list[str]:
    """Duong dan tuong doi cua moi module Python da nap tu duoi `code_root` (kiem khong co ma la chay ngoai manifest)."""
    root = Path(code_root).resolve()
    out: set[str] = set()
    for module in list(sys.modules.values()):
        file = getattr(module, "__file__", None)
        if not file:
            continue
        try:
            rel = Path(file).resolve().relative_to(root)
        except (ValueError, OSError):
            continue
        if rel.suffix == ".py":
            out.add(rel.as_posix())
    return sorted(out)


def verify_lineage(lineage: Mapping[str, Any], *, code_root: Path, expect_family: str | None = None, expect_config_sha256: str | None = None,
                   check_loaded_modules: bool = True) -> dict[str, Any]:
    problems: list[str] = []
    if lineage.get("schema") != LINEAGE_SCHEMA:
        problems.append(f"schema={lineage.get('schema')!r} != {LINEAGE_SCHEMA!r}")
    if expect_family is not None and lineage.get("family") != expect_family:
        problems.append(f"family={lineage.get('family')!r} != {expect_family!r}")
    if not isinstance(lineage.get("delivery_id"), str) or not lineage.get("delivery_id"):
        problems.append("thieu delivery_id")
    code = lineage.get("code") or {}
    files = code.get("files")
    if not isinstance(files, dict) or not files:
        problems.append("code.files rong/khong hop le")
        files = {}
    bad_shape = [k for k, v in files.items() if not _is_hex64(v) or k.startswith(("/", "..")) or ".." in Path(k).parts or "\\" in k]
    if bad_shape:
        problems.append(f"code.files co muc sai hinh dang: {bad_shape[:5]}")
    if code.get("aggregate_sha256") != aggregate_sha256(files):
        problems.append("code.aggregate_sha256 khong khop tong hop tinh lai")
    root = Path(code_root).resolve()
    on_disk: dict[str, str] = {}
    for rel in sorted(files):
        path = root / rel
        try:
            path.resolve().relative_to(root)
        except ValueError:
            problems.append(f"{rel}: thoat khoi code_root")
            continue
        if not path.is_file():
            problems.append(f"{rel}: khong ton tai")
            continue
        on_disk[rel] = sha256_lf(path)
        if on_disk[rel] != files[rel]:
            problems.append(f"{rel}: SHA tren dia {on_disk[rel][:12]}… khac manifest {files[rel][:12]}…")
    packages = sorted({Path(k).parts[0] for k in files if len(Path(k).parts) > 1})
    stray = []
    for pkg in packages:
        for path in (root / pkg).rglob("*.py"):
            rel = path.relative_to(root).as_posix()
            if rel not in files and "__pycache__" not in path.parts:
                stray.append(rel)
    if stray:
        problems.append(f"tep .py ngoai manifest trong goi {packages}: {sorted(stray)[:8]}")
    if check_loaded_modules:
        unlisted = [rel for rel in loaded_code_files(root) if rel not in files]
        if unlisted:
            problems.append(f"module da nap khong thuoc manifest: {unlisted[:8]}")
    if expect_config_sha256 is not None and lineage.get("config_sha256") != expect_config_sha256:
        problems.append("config_sha256 trong lineage khac config dang dung")
    if not _is_hex64(lineage.get("config_sha256")):
        problems.append("config_sha256 khong hop le")
    if problems:
        raise LineageError("lineage KHONG qua xac minh: " + "; ".join(problems))
    return {"verified": True, "family": lineage.get("family"), "delivery_id": lineage["delivery_id"], "aggregate_sha256": code["aggregate_sha256"], "n_files": len(files),
            "config_sha256": lineage["config_sha256"], "dataset_pin": lineage.get("dataset_pin"), "protocol": lineage.get("protocol"), "env_policy": lineage.get("env_policy"),
            "source": lineage.get("source")}
