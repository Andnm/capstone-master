"""Duong dan import: `preview_x1`, `diag_d1` + `diag_fixtures`, `reg_v4` + `v4_fixtures`, `training` + `v3_fixtures`, `dataset_builder`."""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve()
ML = HERE.parents[3]
for p in (HERE.parents[1], HERE.parents[1] / "scripts", ML / "diagnostics" / "v1", ML / "diagnostics" / "v1" / "tests", ML / "regression" / "v4", ML / "regression" / "v4" / "tests",
          ML / "regression", ML / "regression" / "tests", ML / "shared"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
