"""Hang so/marker dung chung cho test deep_learning/v1."""
from __future__ import annotations

from pathlib import Path

import pytest

V1_DIR = Path(__file__).resolve().parents[1]
ML_DIR = V1_DIR.parents[1]
WORKSPACE = ML_DIR.parents[1]
DATASETS_ROOT = WORKSPACE / "outputs" / "datasets"
REAL_AVAILABLE = (DATASETS_ROOT / "ds_20261010_nf1" / "samples.parquet").is_file() and (DATASETS_ROOT / "ds_20261010_nf3" / "samples.parquet").is_file()
needs_real_data = pytest.mark.skipif(not REAL_AVAILABLE, reason="can outputs/datasets/ds_20261010_nf{1,3} (chi doc)")
