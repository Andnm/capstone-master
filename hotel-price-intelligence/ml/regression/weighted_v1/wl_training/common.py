"""Nen chung cua weighted_v1 (protocol WL-PROTO-v4): duong dan, loi, bam SHA-256, JSON chuan hoa.

Import mo-dun nay TRUOC khi import `training.*` / `dataset_builder.*`: no them `ml/regression` va `ml/shared` vao sys.path (giong CLI v3). weighted_v1 KHONG sua tep nao
trong `training/`; chi import 5 mo-dun da ghim (cv, encoder, schema, target, v3_contract) va bao dong cua chung (config, feature_spec).
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

PKG_DIR = Path(__file__).resolve().parent            # .../weighted_v1/wl_training
WV1_DIR = PKG_DIR.parent                              # .../weighted_v1
REG_DIR = WV1_DIR.parent                              # .../ml/regression
ML_DIR = REG_DIR.parent                               # .../ml
SHARED_DIR = ML_DIR / "shared"
WORKSPACE_ROOT = Path(__file__).resolve().parents[5]  # .../CAPSTONE (cac duong dan trong manifest tinh tu day)

for _p in (REG_DIR, SHARED_DIR):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

PROTOCOL_ID = "WL-PROTO-v4"
CODE_VERSION = "weighted_v1.0.0"
CLAIM_LEVEL = "dev_exploratory"


class WLError(Exception):
    """Goc moi loi cua weighted_v1."""


class WLInvalidInput(WLError):
    """Dau vao khong hop le (shape/finite/duong/alpha...). Trong run that => FAILED, khong bien thanh 'stable' gia."""


class WLFailed(WLError):
    """Loi KY THUAT lam ca run FAILED (khong gan lop C; loi ky thuat != C0)."""


class WLReproducibilityFailed(WLFailed):
    """Probe tat dinh khong bang tung bit => FAILED_REPRODUCIBILITY."""


class WLBudgetExceeded(WLFailed):
    """Vuot ngan sach fit da khoa (h1 <= 19, h3 <= 14)."""


def file_sha256(path: Path | str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def bytes_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json(obj: Any) -> str:
    """JSON chuan hoa: khoa sap tang dan, separators gon, khong ep ASCII (UTF-8)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def json_sha256(obj: Any) -> str:
    return bytes_sha256(canonical_json(obj).encode("utf-8"))


_RESERVED_WINDOWS = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def validate_run_id(run_id: str) -> str:
    """Run-id la MOT thanh phan ten (khong '/', '\', ':', khoang trang; khong rong/'.'/'..'; khong ten thiet bi Windows; khong ket thuc bang '.'). Sai => WLInvalidInput TRUOC khi tao thu muc."""
    if not isinstance(run_id, str) or not _RUN_ID_RE.match(run_id) or run_id in (".", "..") or run_id.endswith("."):
        raise WLInvalidInput(f"run-id khong hop le: {run_id!r} (chi [A-Za-z0-9._-], <=64 ky tu, bat dau bang chu/so, khong ket thuc bang '.')")
    if run_id.split(".")[0].upper() in _RESERVED_WINDOWS:
        raise WLInvalidInput(f"run-id {run_id!r} trung ten thiet bi Windows")
    return run_id


def validate_horizon_keys(keys, supported) -> list[str]:
    """Danh sach horizon khong rong, khong trung, thuoc tap duoc ho tro; tra danh sach (giu thu tu). Sai => WLInvalidInput truoc moi fit."""
    keys = [str(k).strip() for k in keys]
    if not keys or any(k == "" for k in keys):
        raise WLInvalidInput(f"danh sach horizon rong/co phan tu rong: {keys!r}")
    if len(set(keys)) != len(keys):
        raise WLInvalidInput(f"horizon lap: {keys!r}")
    unsupported = [k for k in keys if k not in set(map(str, supported))]
    if unsupported:
        raise WLInvalidInput(f"horizon khong duoc ho tro: {unsupported} (ho tro: {sorted(map(str, supported))})")
    return keys
