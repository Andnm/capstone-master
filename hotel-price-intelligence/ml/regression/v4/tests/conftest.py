"""Duong dan import cho test v4: `reg_v4` (ml/regression/v4), `training` (ml/regression, v3 giu nguyen), `v3_fixtures` (ml/regression/tests), `dataset_builder` (ml/shared)."""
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
    """Mac dinh gia lap MAY KHONG CO xgboost (ket qua khong phu thuoc moi truong); test xgboost goi `install_fake_xgboost` de ghi de."""
    monkeypatch.setitem(sys.modules, "xgboost", None)


@pytest.fixture(scope="module", autouse=True)
def _xgboost_absent_for_module_fixtures():
    """Fixture muc module (vd ) chay NGOAI fixture muc ham: cung gia lap may khong co xgboost de ket qua khong phu thuoc moi truong that (test can xgboost that tu go bo)."""
    mp = pytest.MonkeyPatch()
    mp.setitem(sys.modules, "xgboost", None)
    yield
    mp.undo()
