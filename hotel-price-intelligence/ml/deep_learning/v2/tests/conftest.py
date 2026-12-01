"""Duong dan import cho test DL v2: `dl_v2` (deep_learning/v2), `reg_v4`/`family_common` (regression/v4), `training` (regression), `dataset_builder` (shared); torch CPU (khong GPU)."""
from __future__ import annotations

import os

os.environ["CUDA_VISIBLE_DEVICES"] = "-1"           # test CHI CPU (GPU cuc bo khong dung); GPU that chi o Colab
for _key in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ[_key] = "4"

import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve()
ML = HERE.parents[3]
for p in (HERE.parents[1], ML / "regression" / "v4", ML / "regression" / "v4" / "tests", ML / "regression", ML / "regression" / "tests", ML / "shared", HERE.parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))


@pytest.fixture(autouse=True)
def xgboost_absent_by_default(monkeypatch):
    monkeypatch.setitem(sys.modules, "xgboost", None)


@pytest.fixture(autouse=True)
def _cpu_strict_runtime():
    """Moi test chay duoi tat dinh strict tren CPU (khong khoi tao CUDA)."""
    from dl_v2 import runtime
    from dl_v2.config import load_config
    runtime.apply_runtime(load_config(validate_locked=False)["runtime"], device="cpu")
    yield


def _prepared(tmp_path_factory, h):
    from dl_v2.config import load_config
    from dl_v2.data import DlLazyHorizonData, extend_validation, prepare_train
    from dl_v2.features import BASE_FEATURES
    from reg_v4.locks import SplitAccess
    from synth import write_synth
    samples = write_synth(tmp_path_factory.mktemp(f"prep_h{h}") / "ds", (1, 3), n_hotels=14, n_days=40, seed=0)
    cfg = load_config(validate_locked=False)
    access = SplitAccess(DlLazyHorizonData(samples, h, {"primary_requires_seen_hotel": True}))
    hd = prepare_train(access, samples, cfg, h, samples_id="s" * 64, features=list(BASE_FEATURES))
    access.advance("tune_locked", "tune_lock", {"x": 1}, None)
    return extend_validation(hd, access, samples, cfg)


@pytest.fixture(scope="session")
def prepared_h1(tmp_path_factory):
    return _prepared(tmp_path_factory, 1)


@pytest.fixture(scope="session")
def prepared_h3(tmp_path_factory):
    return _prepared(tmp_path_factory, 3)
