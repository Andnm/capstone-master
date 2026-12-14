# Shared constants, error types and hashing helpers for weighted_v2
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

PROTOCOL_ID = "WL-PROTO-v5"
CODE_VERSION = "weighted_v2.0.0"
FAMILY = "weighted_v2"


class WLError(Exception):
    pass


class WLInvalidInput(WLError):
    pass


class WLFailed(WLError):
    pass


class WLReproducibilityFailed(WLFailed):
    pass


class WLBudgetExceeded(WLFailed):
    pass


def file_sha256(path: Path | str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def bytes_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def json_sha256(obj: Any) -> str:
    return bytes_sha256(canonical_json(obj).encode("utf-8"))


_RESERVED_WINDOWS = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def validate_run_id(run_id: str) -> str:
    if not isinstance(run_id, str) or not _RUN_ID_RE.match(run_id) or run_id in (".", "..") or run_id.endswith("."):
        raise WLInvalidInput(f"run-id khong hop le: {run_id!r}")
    if run_id.split(".")[0].upper() in _RESERVED_WINDOWS:
        raise WLInvalidInput(f"run-id {run_id!r} trung ten thiet bi Windows")
    return run_id
