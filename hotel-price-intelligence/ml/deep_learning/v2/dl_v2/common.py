# Shared deep learning constants: errors, hashing, canonical JSON, atomic writes
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

import numpy as np


class DLError(RuntimeError):
    pass


class DLInvalid(DLError):
    pass


class DLFailed(DLError):
    pass


_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path | str, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def _json_default(obj: Any) -> Any:
    if isinstance(obj, np.generic):
        return obj.item()
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, (set, frozenset)):
        return sorted(obj)
    raise TypeError(f"khong tuan tu hoa duoc {type(obj).__name__}")


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=_json_default, allow_nan=False)


def sha256_json(obj: Any) -> str:
    return sha256_bytes(canonical_json(obj).encode("utf-8"))


def iso_date(value: Any) -> str:
    if value is None:
        raise DLInvalid("ngay None")
    if isinstance(value, str):
        if not _ISO_RE.match(value):
            raise DLInvalid(f"ngay khong theo YYYY-MM-DD: {value!r}")
        _dt.date.fromisoformat(value)
        return value
    if isinstance(value, np.datetime64):
        if np.isnat(value):
            raise DLInvalid("ngay NaT")
        return str(value.astype("datetime64[D]"))
    if isinstance(value, _dt.datetime):
        return value.date().isoformat()
    if isinstance(value, _dt.date):
        return value.isoformat()
    try:
        import pandas as pd
        if isinstance(value, pd.Timestamp):
            if pd.isna(value):
                raise DLInvalid("ngay NaT")
            return value.date().isoformat()
    except ImportError:  # pragma: no cover
        pass
    raise DLInvalid(f"kieu ngay khong ho tro: {type(value).__name__}")


def iso_dates(values: Any) -> np.ndarray:
    return np.array([iso_date(v) for v in values], dtype=object)


def atomic_write_bytes(path: Path | str, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path | str, obj: Any) -> str:
    data = (json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2, default=_json_default, allow_nan=False) + "\n").encode("utf-8")
    atomic_write_bytes(path, data)
    return sha256_bytes(data)


def utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
