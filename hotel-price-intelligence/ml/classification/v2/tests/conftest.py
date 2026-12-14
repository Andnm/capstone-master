# Test import path setup for classification v2 and regression test helpers
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve()
V2 = HERE.parents[1]
REG = HERE.parents[3] / "regression"
for p in (V2, REG / "v4", REG / "v4" / "tests", REG, REG / "tests", HERE.parents[3] / "shared", HERE.parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
