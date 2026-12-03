"""Duong dan import cho test weighted_ext_v1: `wx_v1` (weighted_ext_v1), `wl_v2` (weighted_v2, byte-identical voi wd2), `reg_v4`/`family_common` (ml/regression/v4), `training` (ml/regression),
`v4 tests` (fixture hoi quy), `dataset_builder` (ml/shared)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve()
V4 = HERE.parents[2] / "v4"
for p in (HERE.parents[1], HERE.parents[2] / "weighted_v2", V4, V4 / "tests", HERE.parents[2], HERE.parents[2] / "tests", HERE.parents[3] / "shared"):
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
