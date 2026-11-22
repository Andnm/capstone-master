"""Launcher weighted_runtime_v1: ha uu tien CHINH tien trinh nay xuong BELOW_NORMAL, XAC MINH bang GetPriorityClass == 0x4000, roi moi giao cho CLI weighted_v1 (r3).

Vi sao co launcher: `weighted_v1.provenance.set_low_priority` goi ctypes voi chu ky mac dinh (handle gia -1 truyen nhu c_int) nen SetPriorityClass tra 0 (GetLastError 6) va loi bi nuot
thanh `ok:false` - lan chay dev `wl_dev_20261110` do do chay o uu tien binh thuong. weighted_v1 da PASS CODE (CODE_MANIFEST_r3) nen KHONG sua; launcher nay la phien ban rieng.

Hanh vi (fail-fast, TRUOC khi doc du lieu/fit):
  1. kiem LAUNCHER_MANIFEST (SHA-256 cac tep cua thu muc nay)            -> sai: thoat 5
  2. dat BELOW_NORMAL bang ctypes co argtypes/restype 64-bit + doc lai GetPriorityClass == 0x4000 -> khong dat: thoat 4, KHONG giao cho CLI
  3. (tuy chon) ghi bien nhan --priority-receipt (tep MOI, mode x)
  4. giao phan sau `--` cho `weighted_v1/scripts/run_weighted_v1.py::main` TRONG CUNG tien trinh (uu tien ap dung cho ca lan chay); tra ma thoat cua CLI (0/1/2/3)
Luu y: `environment.json` cua CLI r3 van ghi `priority: unchanged` (setter cu van loi); bang chung la bien nhan cua launcher.

    python -B run_with_priority.py --launcher-manifest <LAUNCHER_MANIFEST.json> --priority-receipt <tep-moi.json> -- --run-id ... --code-manifest ... --run-role ...
    python -B run_with_priority.py --make-manifest <tep-moi.json>        # sinh LAUNCHER_MANIFEST (khong can --launcher-manifest)
Ma thoat: 0..3 cua CLI; 4 uu tien khong dat; 5 manifest launcher sai/thieu; 2 tham so.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Sequence

LAUNCHER_VERSION = "weighted_runtime_v1.0.0"
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
HERE = Path(__file__).resolve().parent
DEFAULT_DELEGATE_PATH = HERE.parent / "weighted_v1" / "scripts" / "run_weighted_v1.py"
_EXCLUDE_DIRS = {"__pycache__", ".pytest_cache"}
_EXCLUDE_FILES = {"LAUNCHER_MANIFEST.json"}


class PriorityError(RuntimeError):
    """Khong dat/khong xac minh duoc BELOW_NORMAL."""


class ManifestError(RuntimeError):
    """LAUNCHER_MANIFEST thieu hoac khong khop."""


# ------------------------------------------------------------------------------------------------ priority

def _kernel32():
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.GetCurrentProcess.argtypes = []
    k.GetCurrentProcess.restype = wintypes.HANDLE
    k.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.SetPriorityClass.restype = wintypes.BOOL
    k.GetPriorityClass.argtypes = [wintypes.HANDLE]
    k.GetPriorityClass.restype = wintypes.DWORD
    return k


def set_and_verify_below_normal(kernel32: Any = None) -> dict[str, Any]:
    """Dat BELOW_NORMAL cho tien trinh hien tai roi DOC LAI; khac 0x4000 => PriorityError. `kernel32` chi de test tiem doi tuong gia."""
    if kernel32 is None:
        if os.name != "nt":
            raise PriorityError(f"launcher chi ho tro Windows (os.name={os.name!r})")
        kernel32 = _kernel32()
    handle = kernel32.GetCurrentProcess()
    if not kernel32.SetPriorityClass(handle, BELOW_NORMAL_PRIORITY_CLASS):
        err = None
        try:
            import ctypes

            err = ctypes.get_last_error()
        except Exception:  # noqa: BLE001
            pass
        raise PriorityError(f"SetPriorityClass that bai (last_error={err})")
    got = int(kernel32.GetPriorityClass(handle))
    if got != BELOW_NORMAL_PRIORITY_CLASS:
        raise PriorityError(f"GetPriorityClass = {hex(got)} != {hex(BELOW_NORMAL_PRIORITY_CLASS)} sau khi dat")
    return {"pid": os.getpid(), "priority_class": hex(got), "verified": True}


# ------------------------------------------------------------------------------------------------ manifest

def build_launcher_manifest(root: Path | str = HERE) -> dict[str, Any]:
    root = Path(root).resolve()
    files: dict[str, dict[str, Any]] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or set(path.relative_to(root).parts) & _EXCLUDE_DIRS or path.name in _EXCLUDE_FILES or path.suffix in {".pyc", ".pyo"}:
            continue
        files[path.relative_to(root).as_posix()] = {"bytes": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    agg = hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return {"manifest_version": 1, "launcher_version": LAUNCHER_VERSION, "files": files, "launcher_sha256": agg}


def verify_launcher_manifest(manifest_path: Path | str, root: Path | str = HERE) -> dict[str, Any]:
    path = Path(manifest_path)
    if not path.is_file():
        raise ManifestError(f"khong thay LAUNCHER_MANIFEST: {path}")
    recorded = json.loads(path.read_text(encoding="utf-8"))
    current = build_launcher_manifest(root)
    if recorded.get("files") != current["files"]:
        diff = sorted(k for k in set(recorded.get("files", {})) | set(current["files"]) if recorded.get("files", {}).get(k) != current["files"].get(k))
        raise ManifestError(f"ma launcher khac LAUNCHER_MANIFEST o: {diff}")
    return {"launcher_sha256": current["launcher_sha256"], "n_files": len(current["files"]), "manifest_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


# ------------------------------------------------------------------------------------------------ delegate

def _default_delegate(args: list[str]) -> int:
    spec = importlib.util.spec_from_file_location("weighted_v1_cli_r3", DEFAULT_DELEGATE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return int(mod.main(args))


def main(argv: Sequence[str] | None = None, *, delegate: Callable[[list[str]], int] | None = None, kernel32: Any = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--" in argv:
        i = argv.index("--")
        own, delegated = argv[:i], argv[i + 1:]
    else:
        own, delegated = argv, None
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--launcher-manifest", type=Path, default=None)
    ap.add_argument("--priority-receipt", type=Path, default=None)
    ap.add_argument("--make-manifest", type=Path, default=None, help="ghi LAUNCHER_MANIFEST (tep moi) roi thoat")
    args = ap.parse_args(own)
    if args.make_manifest is not None:
        manifest = build_launcher_manifest()
        with open(args.make_manifest, "x", encoding="utf-8") as fh:
            json.dump(manifest, fh, indent=1, sort_keys=True)
        print(f"wrote {args.make_manifest}: {len(manifest['files'])} files, launcher_sha256={manifest['launcher_sha256']}")
        return 0
    if args.launcher_manifest is None or not delegated:
        print("FAIL: can --launcher-manifest va cac doi so CLI sau `--`", file=sys.stderr)
        return 2
    try:
        verified = verify_launcher_manifest(args.launcher_manifest)
    except ManifestError as exc:
        print(f"FAIL (launcher manifest): {exc}", file=sys.stderr)
        return 5
    try:
        prio = set_and_verify_below_normal(kernel32)
    except PriorityError as exc:
        print(f"FAIL (priority, khong giao cho CLI): {exc}", file=sys.stderr)
        return 4
    receipt = {"launcher_version": LAUNCHER_VERSION, **prio, "set_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "launcher": verified,
               "delegate": str(DEFAULT_DELEGATE_PATH) if delegate is None else "injected", "delegated_argv": delegated}
    if args.priority_receipt is not None:
        with open(args.priority_receipt, "x", encoding="utf-8") as fh:
            json.dump(receipt, fh, indent=1, sort_keys=True)
    print(json.dumps({"launcher_priority": prio["priority_class"], "verified": True, "pid": prio["pid"]}), flush=True)
    return int((delegate or _default_delegate)(delegated))


if __name__ == "__main__":
    raise SystemExit(main())
