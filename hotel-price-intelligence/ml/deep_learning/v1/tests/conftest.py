"""Bootstrap rieng cua `deep_learning/v1` (khong dua vao `ml/conftest.py`, khong them `dl_training` vao pythonpath chung).

Chay (tu `ml/`): python -B -m pytest deep_learning/v1/tests -q -p no:cacheprovider
Test du lieu THAT tu skip neu thieu `outputs/datasets`; chung chi DOC, khong fit tren du lieu that, khong doc nhan test.
"""
from __future__ import annotations

import os

os.environ["CUDA_VISIBLE_DEVICES"] = "-1"           # (rong "" KHONG an GPU tren Windows: is_available() van True) test CHI CPU: GPU cuc bo khong dung (torch cu118 khong co sm_120; may chinh chay crawler); GPU that chi o Colab
for _key in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ[_key] = "4"                          # CUONG BUC (khong setdefault): test <=4 luong tinh toan

import sys
from pathlib import Path

import pytest
import torch

try:
    torch.set_num_interop_threads(1)                # phai TRUOC moi cong viec song song; doc lai o fixture phien
except RuntimeError:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dltestenv import DATASETS_ROOT, V1_DIR, needs_real_data  # noqa: E402,F401

if str(V1_DIR) not in sys.path:
    sys.path.insert(0, str(V1_DIR))
for stale in [m for m in sys.modules if m == "dl_training" or m.startswith("dl_training.")]:
    del sys.modules[stale]                    # module cache sach


@pytest.fixture(scope="session")
def synth_h1(tmp_path_factory):
    import synth
    return synth.make_synthetic(tmp_path_factory.mktemp("synth_h1"), 1)


@pytest.fixture(scope="session")
def synth_h3(tmp_path_factory):
    import synth
    return synth.make_synthetic(tmp_path_factory.mktemp("synth_h3"), 3)


@pytest.fixture(scope="session")
def prepared_h1(synth_h1):
    from dl_training.data import prepare_horizon
    return prepare_horizon(synth_h1["cfg"], 1, synth_h1["datasets_root"])


@pytest.fixture(scope="session")
def prepared_h3(synth_h3):
    from dl_training.data import prepare_horizon
    return prepare_horizon(synth_h3["cfg"], 3, synth_h3["datasets_root"])


@pytest.fixture(scope="session")
def run_h1(synth_h1, tmp_path_factory):
    """Mot run day du (stage all) tren du lieu tong hop h1: dung chung cho moi test doc/sao chep (khong ghi vao no)."""
    import torch
    from dl_training import runner, runtime
    runtime.apply_runtime(synth_h1["cfg"]["runtime"], device="cpu")
    d = tmp_path_factory.mktemp("run_h1") / "h1"
    rep = runner.run_horizon(synth_h1["cfg"], 1, synth_h1["datasets_root"], synth_h1["snapshot_dir"], d, torch.device("cpu"), stage="all")
    return {"dir": d, "report": rep, "s": synth_h1}


@pytest.fixture(scope="session")
def run_h3(synth_h3, tmp_path_factory):
    import torch
    from dl_training import runner, runtime
    runtime.apply_runtime(synth_h3["cfg"]["runtime"], device="cpu")
    d = tmp_path_factory.mktemp("run_h3") / "h3"
    rep = runner.run_horizon(synth_h3["cfg"], 3, synth_h3["datasets_root"], synth_h3["snapshot_dir"], d, torch.device("cpu"), stage="all")
    return {"dir": d, "report": rep, "s": synth_h3}


@pytest.fixture(scope="session", autouse=True)
def _cpu_only_session():
    """Phien test chi duoc chay trong moi truong CO BAO VE (doc lai that, khong tin tu khai): CPU-only, <=4 luong, inter-op 1, BLAS env <=4, BELOW_NORMAL tren Windows."""
    from dl_training import runtime
    assert not torch.cuda.is_available(), "test phai chay CPU-only (CUDA_VISIBLE_DEVICES=-1)"
    assert not torch.cuda.is_initialized()
    torch.set_num_threads(4)
    assert torch.get_num_threads() == 4
    assert torch.get_num_interop_threads() == 1, "inter-op phai = 1 (chay qua scripts/run_tests_guarded.py)"
    assert not runtime.blas_env_problems(4), runtime.blas_env_problems(4)
    if runtime.IS_WINDOWS:
        assert runtime.get_priority_class() == runtime.BELOW_NORMAL, "test phai chay BELOW_NORMAL (scripts/run_tests_guarded.py)"
    yield


@pytest.fixture(autouse=True)
def _cpu_strict_runtime(synth_h1):
    """Moi test chay duoi tat dinh strict tren CPU (khong khoi tao CUDA)."""
    from dl_training import runtime
    runtime.apply_runtime(synth_h1["cfg"]["runtime"], device="cpu")
    yield
