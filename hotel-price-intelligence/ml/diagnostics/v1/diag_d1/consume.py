"""Duong doc cho cac buoc sau Phase D (mo phong, E0, chuong 5): chi tra artifact DUOC CAP trong manifest va con dung SHA.

Chay `verify_phase_d` truoc; cac ham o day chan viec doc nham artifact khong duoc cap (replay/tap con primary/nap lai truot, nhanh nghien cuu `not_evaluated`).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from .runner import MANIFEST, SCHEMA
from .upstream import sha256_file


class NotGranted(RuntimeError):
    pass


def _load(run: Path) -> dict[str, Any]:
    manifest = json.loads((run / MANIFEST).read_text(encoding="utf-8"))
    if manifest.get("schema") != SCHEMA or manifest.get("state") != "pass":
        raise NotGranted(f"{run}: manifest khong phai luot Phase D da pass")
    return manifest


def _entry(manifest: Mapping[str, Any], h: int) -> Mapping[str, Any]:
    key = str(int(h))
    if key in manifest["horizons"]:
        return manifest["horizons"][key]
    research = manifest.get("research", {}).get(key)
    if research and research.get("status") == "completed":
        return research
    raise NotGranted(f"h{h}: khong co ket qua duoc cap ({(research or {}).get('reason', 'khong co trong luot')})")


def _require(manifest: Mapping[str, Any], h: int, role: str, what: str) -> None:
    if not _entry(manifest, h).get("grants", {}).get(role, {}).get(what):
        raise NotGranted(f"h{h} {role}: khong duoc cap {what}")


def _checked(run: Path, manifest: Mapping[str, Any], rel: str) -> Path:
    declared, path = manifest["outputs"].get(rel), run / rel
    if not declared or not path.is_file() or sha256_file(path) != declared:
        raise NotGranted(f"{rel}: thieu hoac sai SHA")
    return path


def predictions(run: Path | str, h: int, role: str) -> pd.DataFrame:
    """Du doan validation toan hang cua mot vai tro da duoc cap; cot gia du doan ten `pred_price`."""
    run = Path(run)
    manifest = _load(run)
    _require(manifest, h, role, "predictions")
    frame = pd.read_parquet(_checked(run, manifest, f"h{int(h)}/allrows_val_pred.parquet"))
    keep = [c for c in frame.columns if not c.startswith("pred_")] + [f"pred_{role}"]
    return frame[keep].rename(columns={f"pred_{role}": "pred_price"})


def bundle(run: Path | str, h: int, role: str) -> tuple[Path, dict[str, Any]]:
    """(thu muc bundle, dac ta) cua mot vai tro da duoc cap bundle (qua ca nap lai)."""
    run = Path(run)
    manifest = _load(run)
    _require(manifest, h, role, "bundle")
    spec = json.loads(_checked(run, manifest, f"h{int(h)}/bundle/{role}.spec.json").read_text(encoding="utf-8"))
    _checked(run, manifest, f"h{int(h)}/bundle/{spec['model_file']}")
    return run / f"h{int(h)}" / "bundle", spec
