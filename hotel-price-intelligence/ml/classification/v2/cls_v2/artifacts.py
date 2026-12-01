"""Artifact du doan XAC SUAT cua classification (validation/test): khoa hang + p_down,p_stable,p_up + pred_class, kem receipt (SHA byte, `row_keys_sha256`, so hang, parent lock SHA).

Hop dong xac suat (EVAL_PROTOCOL §6): huu han, trong [0,1], tong hang = 1 (dung sai), `pred_class == argmax` (hoa => chi so nho nhat). Moi metric/CI/claim tinh TU artifact da niem phong.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pandas as pd

from reg_v4.locks import KEY_COLUMNS, LockError, row_key_hash

PROBA_COLUMNS = ["p_down", "p_stable", "p_up"]


def _sha_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def check_proba(proba: Any, n: int, tol: float) -> np.ndarray:
    arr = np.asarray(proba, dtype=float)
    if arr.shape != (n, 3) or not np.isfinite(arr).all() or (arr < 0).any() or (arr > 1).any() or np.abs(arr.sum(axis=1) - 1.0).max(initial=0.0) > tol:
        raise LockError(f"xac suat khong hop le (shape {arr.shape}, huu han/[0,1]/tong hang 1 +-{tol})")
    return arr


def write_proba(dir_: Path, role: str, keys: pd.DataFrame, proba: Any, *, tol: float = 1e-5) -> dict[str, Any]:
    dir_ = Path(dir_)
    dir_.mkdir(parents=True, exist_ok=True)
    arr = check_proba(proba, len(keys), tol)
    out = keys[[c for c in KEY_COLUMNS if c in keys.columns]].copy().reset_index(drop=True)
    for i, c in enumerate(PROBA_COLUMNS):
        out[c] = arr[:, i]
    out["pred_class"] = np.argmax(arr, axis=1).astype(np.int8)                          # hoa => chi so nho nhat (np.argmax)
    path = dir_ / (role.replace(":", "__") + ".parquet")
    if path.exists():
        raise LockError(f"du doan da ton tai (khong ghi de): {path}")
    out.to_parquet(path, index=False)
    return {"role": role, "file": path.name, "sha256": _sha_file(path), "n": int(len(out))}


def read_proba(dir_: Path, role: str, expected_keys: pd.DataFrame, receipt: Mapping[str, Any], *, tol: float = 1e-5) -> np.ndarray:
    """Doc lai: SHA == receipt, khoa hang == expected (1:1, khong cat), xac suat hop le, pred_class == argmax. Tra mang (n, 3) theo thu tu `expected_keys`."""
    entry = next((e for e in receipt["roles"] if e["role"] == role), None)
    if entry is None:
        raise LockError(f"role {role!r} khong co trong receipt")
    path = Path(dir_) / entry["file"]
    if _sha_file(path) != entry["sha256"]:
        raise LockError(f"SHA artifact {role!r} khac receipt")
    frame = pd.read_parquet(path)
    cols = [c for c in KEY_COLUMNS if c in expected_keys.columns]
    if row_key_hash(frame[cols]) != row_key_hash(expected_keys[cols]) or len(frame) != int(entry["n"]):
        raise LockError(f"khoa hang cua {role!r} khong khop khoa da khoa")
    merged = expected_keys[cols].astype(str).merge(frame.astype({c: str for c in cols}), on=cols, how="left", validate="one_to_one")
    if merged[PROBA_COLUMNS + ["pred_class"]].isna().any().any():
        raise LockError(f"du doan {role!r} thieu hang")
    arr = check_proba(merged[PROBA_COLUMNS].to_numpy(float), len(expected_keys), tol)
    if not np.array_equal(merged["pred_class"].to_numpy(np.int64), np.argmax(arr, axis=1)):
        raise LockError(f"pred_class cua {role!r} khac argmax(xac suat)")
    return arr
