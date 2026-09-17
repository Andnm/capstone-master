# Pytest setup for EDA tests: sys.path, MySQL opt-in skip and shared fixture warehouses
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

EDA_DIR = SRC_DIR.parent
if str(EDA_DIR) not in sys.path:
    sys.path.insert(0, str(EDA_DIR))


def pytest_collection_modifyitems(config, items):
    if os.environ.get("EDA_SMOKE") == "1":
        return
    skip_mysql = pytest.mark.skip(reason="can MySQL that - dat EDA_SMOKE=1 de chay")
    for item in items:
        if "mysql" in item.keywords:
            item.add_marker(skip_mysql)
