"""Provenance, manifest, moi truong, snapshot tiep xuc (protocol muc 11-12, 14).

- `verify_input_manifest`: SHA cua chinh manifest == ghim trong config; moi tep trong manifest dung bytes + SHA; phien ban thu vien khop; lech => WLFailed.
- `build_code_manifest` / `verify_code_manifest`: SHA toan bo ma `weighted_v1/` (khong __pycache__, results, CODE_MANIFEST.json).
- `runtime_limits`: threadpool_limits(4) + uu tien Windows 'below normal' cho CHINH tien trinh chay thi nghiem (khong cham tien trinh van hanh).
- `exposure_snapshot`: ghi truoc fit: tep dau vao, nhat ky doc (reader.AUDIT), tuyen bo khong doc nhan test.
"""
from __future__ import annotations

import contextlib
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Mapping

from . import common
from .common import WLFailed, canonical_json, file_sha256, json_sha256

_LIBS = ("sklearn", "numpy", "pandas", "pyarrow", "scipy", "yaml", "joblib", "threadpoolctl")


def current_library_versions() -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for name in _LIBS:
        try:
            mod = __import__(name)
            out[name] = getattr(mod, "__version__", None)
        except Exception:  # noqa: BLE001
            out[name] = None
    return out


def verify_input_manifest(manifest_path: Path | str, expected_sha256: str, workspace_root: Path | str, *, check_runtime: bool = True) -> dict[str, Any]:
    manifest_path = Path(manifest_path)
    actual = file_sha256(manifest_path)
    if actual != expected_sha256:
        raise WLFailed(f"INPUT_MANIFEST sha {actual} != ghim {expected_sha256}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    root = Path(workspace_root)
    bad: list[str] = []
    for rel, meta in sorted(manifest["files"].items()):
        path = Path(rel) if meta.get("group") == "runtime_source" else root / rel
        if not path.is_file():
            bad.append(f"thieu: {rel}")
            continue
        if path.stat().st_size != meta["bytes"] or file_sha256(path) != meta["sha256"]:
            bad.append(f"lech: {rel}")
    if bad:
        raise WLFailed(f"{len(bad)} tep trong INPUT_MANIFEST khong khop: {bad[:5]}")
    versions = current_library_versions()
    if check_runtime and versions != manifest.get("library_versions"):
        raise WLFailed(f"phien ban thu vien lech manifest: hien tai {versions} != manifest {manifest.get('library_versions')}")
    return {"manifest_sha256": actual, "n_files_verified": len(manifest["files"]), "library_versions": versions, "runtime_checked": bool(check_runtime)}


_CODE_EXCLUDE_DIRS = {"__pycache__", ".pytest_cache", "results", "models"}
_CODE_EXCLUDE_FILES = {"CODE_MANIFEST.json"}


def build_code_manifest(root: Path | str) -> dict[str, Any]:
    root = Path(root).resolve()
    files: dict[str, dict[str, Any]] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        parts = set(path.relative_to(root).parts)
        if parts & _CODE_EXCLUDE_DIRS or path.name in _CODE_EXCLUDE_FILES or path.suffix in {".pyc", ".pyo"}:
            continue
        files[path.relative_to(root).as_posix()] = {"bytes": path.stat().st_size, "sha256": file_sha256(path)}
    return {"manifest_version": 1, "code_version": common.CODE_VERSION, "protocol": common.PROTOCOL_ID, "files": files, "code_sha256": json_sha256(files)}


def verify_code_manifest(manifest_path: Path | str, root: Path | str) -> dict[str, Any]:
    recorded = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    current = build_code_manifest(root)
    if recorded.get("files") != current["files"]:
        raise WLFailed("ma weighted_v1 khac CODE_MANIFEST")
    return {"code_sha256": current["code_sha256"], "n_files": len(current["files"]), "manifest_sha256": file_sha256(manifest_path)}


def git_state() -> dict[str, Any]:
    try:
        repo = common.ML_DIR.parents[0]
        head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=20, check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all", "--", "ml/regression/weighted_v1"], capture_output=True, text=True,
                               timeout=20, check=True).stdout.strip()
        return {"source": "git", "head": head, "weighted_v1_dirty": bool(dirty), "weighted_v1_dirty_files": len(dirty.splitlines()) if dirty else 0}
    except Exception as exc:  # noqa: BLE001
        return {"source": "unknown", "error": f"{type(exc).__name__}: {exc}"}


def environment_fingerprint() -> dict[str, Any]:
    try:
        from threadpoolctl import threadpool_info  # noqa: PLC0415

        tp = [{k: d.get(k) for k in ("user_api", "internal_api", "num_threads", "version")} for d in threadpool_info()]
    except Exception:  # noqa: BLE001
        tp = []
    return {"python": sys.version, "executable": sys.executable, "platform": platform.platform(), "libraries": current_library_versions(), "threadpool": tp,
            "cpu_count": os.cpu_count(), "git": git_state()}


def set_low_priority() -> dict[str, Any]:
    """Ha uu tien CHINH tien trinh nay xuong 'below normal' (Windows). Khong phai loi neu khong lam duoc; ghi lai ket qua."""
    if os.name != "nt":
        try:
            os.nice(5)
            return {"priority": "nice+5", "ok": True}
        except Exception as exc:  # noqa: BLE001
            return {"priority": "unchanged", "ok": False, "error": f"{type(exc).__name__}: {exc}"}
    try:
        import ctypes  # noqa: PLC0415

        BELOW_NORMAL = 0x00004000
        handle = ctypes.windll.kernel32.GetCurrentProcess()
        ok = bool(ctypes.windll.kernel32.SetPriorityClass(handle, BELOW_NORMAL))
        return {"priority": "below_normal" if ok else "unchanged", "ok": ok}
    except Exception as exc:  # noqa: BLE001
        return {"priority": "unchanged", "ok": False, "error": f"{type(exc).__name__}: {exc}"}


@contextlib.contextmanager
def runtime_limits(threads: int):
    """threadpool_limits(threads) quanh moi fit; yield thong tin gioi han."""
    from threadpoolctl import threadpool_limits  # noqa: PLC0415

    with threadpool_limits(limits=int(threads)):
        yield {"threads": int(threads)}


RUN_ROLES = ("primary_dev", "independent_replication", "preflight", "synthetic_fixture")


def build_prior_exposure(notes: list[str] | None = None, files: list[Path | str] | None = None) -> list[dict[str, Any]]:
    """Khai bao TIEP XUC TRUOC DO (ket qua da thay): ghi chu tu do va/hoac tep (duong dan + bytes + SHA-256 luc ghi). Khong tham gia mo hinh/selector."""
    out: list[dict[str, Any]] = []
    for note in notes or []:
        if not str(note).strip():
            raise WLFailed("prior_exposure: ghi chu rong")
        out.append({"note": str(note)})
    for f in files or []:
        p = Path(f)
        if not p.is_file():
            raise WLFailed(f"prior_exposure: khong thay tep {p}")
        out.append({"path": str(p), "bytes": p.stat().st_size, "sha256": file_sha256(p)})
    return out


def exposure_snapshot(*, config_sha256: str, protocol_sha256: str, input_manifest: Mapping[str, Any], reader_audit: list[dict[str, Any]], code: Mapping[str, Any] | None,
                      run_role: str, prior_exposure: list[dict[str, Any]] | None = None, extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Snapshot GHI TRUOC fit dau tien cua lan thuc thi nay. Chi khang dinh dieu kiem duoc (thu tu thao tac), KHONG khang dinh toan cuc 'chua ai thay ket qua':
    ket qua da thay truoc do duoc khai bao rieng trong `prior_exposure` (bat buoc khong rong cho `independent_replication`)."""
    if run_role not in RUN_ROLES:
        raise WLFailed(f"run_role {run_role!r} khong hop le (cho phep {RUN_ROLES})")
    prior = list(prior_exposure or [])
    if run_role == "independent_replication" and not prior:
        raise WLFailed("independent_replication phai khai bao prior_exposure (ket qua da doc) - khong duoc de trong")
    snap = {"snapshot_version": 2, "taken_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "protocol": common.PROTOCOL_ID, "protocol_sha256": protocol_sha256,
            "config_sha256": config_sha256, "input_manifest": dict(input_manifest), "code": dict(code) if code else None,
            "run_role": run_role, "prior_exposure": prior, "prior_exposure_declared": bool(prior),
            "reader_audit": list(reader_audit),
            "test_label_rows_materialized": int(sum(a.get("test_rows_materialized", 0) for a in reader_audit)),
            "statements": ["this snapshot was written before the first model fit of this execution (order of operations); it does not assert that no result had been seen by anyone beforehand",
                           "results seen before this execution, if any, are declared in prior_exposure; they must not be used to change the locked protocol, config, grid, guards or code",
                           "test split labels of nf1/nf3 were exposed in the earlier v3 development and are not read by this run",
                           "development validation was used in v3 champion selection (exposed)"], **dict(extra or {})}
    snap["snapshot_sha256"] = json_sha256({k: v for k, v in snap.items() if k != "snapshot_sha256"})
    return snap
