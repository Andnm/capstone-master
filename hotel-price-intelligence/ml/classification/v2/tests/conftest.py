"""Duong dan import cho test classification v2: `cls_v2` (v2), `reg_v4`/`family_common` (ml/regression/v4), `training` (ml/regression), fixture hoi quy (v4/tests, regression/tests), `dataset_builder` (ml/shared)."""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve()
V2 = HERE.parents[1]
REG = HERE.parents[3] / "regression"
for p in (V2, REG / "v4", REG / "v4" / "tests", REG, REG / "tests", HERE.parents[3] / "shared", HERE.parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
