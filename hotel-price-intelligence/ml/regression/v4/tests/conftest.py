# Pytest import paths and fake-XGBoost fixtures for the v4 tests
from __future__ import annotations

import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve()
for p in (HERE.parents[1], HERE.parents[2], HERE.parents[2] / "tests", HERE.parents[3] / "shared"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))


@pytest.fixture(autouse=True)
def xgboost_absent_by_default(monkeypatch):
    monkeypatch.setitem(sys.modules, "xgboost", None)


@pytest.fixture(scope="module", autouse=True)
def _xgboost_absent_for_module_fixtures():
    mp = pytest.MonkeyPatch()
    mp.setitem(sys.modules, "xgboost", None)
    yield
    mp.undo()
