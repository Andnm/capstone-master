"""Moi truong chay DL v2: tat dinh STRICT-FAIL (doc lai sau khi dat), ban ghi moi truong (phien ban IMPORT that + CUDA/GPU) va KIEM GHIM fail-closed (PLAN-LOCK r1 §1).

`check_environment`: torch/numpy/pandas/pyarrow/scikit-learn lech ghim => `DLFailed` (khong `exploratory_env_drift`, khong CPU fallback tren Colab: `require_cuda`); Python/yaml CHI ghi nhan.
Khong co watchdog/uu tien tien trinh cua ban cuc bo v1 (khong can tren Colab).
"""
from __future__ import annotations

import importlib.metadata as md
import os
import sys
from typing import Any

from .common import DLFailed, utc_now


def apply_runtime(rt: dict[str, Any], *, device: str) -> dict[str, Any]:
    """Dat co tat dinh/so hoc theo cau hinh `runtime` roi doc lai; lech => DLFailed. Goi TRUOC khoi tao CUDA."""
    import torch

    if device == "cuda":
        if torch.cuda.is_initialized() and os.environ.get("CUBLAS_WORKSPACE_CONFIG") != rt["cublas_workspace_config"]:
            raise DLFailed("CUDA da khoi tao truoc khi dat CUBLAS_WORKSPACE_CONFIG")
        os.environ["CUBLAS_WORKSPACE_CONFIG"] = rt["cublas_workspace_config"]
    if rt["deterministic"] != "strict":
        raise DLFailed("chi ho tro deterministic=strict (khong ha warn_only)")
    torch.use_deterministic_algorithms(True)
    torch.backends.cudnn.deterministic = bool(rt["cudnn_deterministic"])
    torch.backends.cudnn.benchmark = bool(rt["cudnn_benchmark"])
    torch.backends.cudnn.allow_tf32 = bool(rt["tf32"])
    torch.backends.cuda.matmul.allow_tf32 = bool(rt["tf32"])
    torch.set_float32_matmul_precision(rt["matmul_precision"])
    if hasattr(torch.backends, "mha") and hasattr(torch.backends.mha, "set_fastpath_enabled"):
        torch.backends.mha.set_fastpath_enabled(bool(rt["mha_fastpath"]))
    readback = {"deterministic_algorithms": bool(torch.are_deterministic_algorithms_enabled()), "deterministic_warn_only": bool(torch.is_deterministic_algorithms_warn_only_enabled()),
                "cudnn_deterministic": bool(torch.backends.cudnn.deterministic), "cudnn_benchmark": bool(torch.backends.cudnn.benchmark),
                "cudnn_allow_tf32": bool(torch.backends.cudnn.allow_tf32), "matmul_allow_tf32": bool(torch.backends.cuda.matmul.allow_tf32),
                "float32_matmul_precision": torch.get_float32_matmul_precision(), "cublas_workspace_config": os.environ.get("CUBLAS_WORKSPACE_CONFIG"),
                "mha_fastpath": bool(torch.backends.mha.get_fastpath_enabled()) if hasattr(torch.backends, "mha") else None, "sdpa_backend": rt["sdpa_backend"], "pooling": rt["pooling"],
                "amp": False, "dtype": "float32", "device": device}
    problems = []
    if not readback["deterministic_algorithms"] or readback["deterministic_warn_only"]:
        problems.append("use_deterministic_algorithms khong o che do strict")
    if readback["cudnn_deterministic"] != bool(rt["cudnn_deterministic"]) or readback["cudnn_benchmark"] != bool(rt["cudnn_benchmark"]):
        problems.append("co cudnn doc lai khac cau hinh")
    if readback["cudnn_allow_tf32"] or readback["matmul_allow_tf32"] or readback["float32_matmul_precision"] != rt["matmul_precision"]:
        problems.append("TF32/precision doc lai khac cau hinh")
    if rt["sdpa_backend"] != "math" or rt["pooling"] != "mask_sum":
        problems.append("sdpa/pooling khac dang ky")
    if readback["mha_fastpath"] is not None and readback["mha_fastpath"] != bool(rt["mha_fastpath"]):
        problems.append("mha fastpath doc lai khac cau hinh")
    if device == "cuda" and readback["cublas_workspace_config"] != rt["cublas_workspace_config"]:
        problems.append("CUBLAS_WORKSPACE_CONFIG khac cau hinh")
    if problems:
        raise DLFailed("apply_runtime: " + "; ".join(problems))
    return readback


def environment_record(device: str) -> dict[str, Any]:
    """Phien ban IMPORT that + duong module (khong chi pip list) + CUDA/GPU neu `device == cuda`."""
    import numpy
    import pandas
    import pyarrow
    import torch

    rec: dict[str, Any] = {"at_utc": utc_now(), "python": sys.version.split()[0], "platform": sys.platform, "executable": sys.executable,
                           "torch": torch.__version__, "torch_file": getattr(torch, "__file__", None), "numpy": numpy.__version__, "numpy_file": getattr(numpy, "__file__", None),
                           "pandas": pandas.__version__, "pyarrow": pyarrow.__version__, "torch_cuda_build": torch.version.cuda, "cudnn_version": torch.backends.cudnn.version()}
    for dist in ("PyYAML", "scikit-learn", "joblib", "psutil"):
        try:
            rec[dist] = md.version(dist)
        except md.PackageNotFoundError:
            rec[dist] = None
    numpy_dists = []
    for name in ("numpy",):
        try:
            numpy_dists.append(md.version(name))
        except md.PackageNotFoundError:
            pass
    rec["numpy_distributions"] = numpy_dists
    if device == "cuda":
        rec["cuda_available"] = bool(torch.cuda.is_available())
        if rec["cuda_available"]:
            rec["gpu_name"] = torch.cuda.get_device_name(0)
            rec["gpu_capability"] = list(torch.cuda.get_device_capability(0))
            rec["gpu_total_memory"] = int(torch.cuda.get_device_properties(0).total_memory)
            rec["arch_list"] = list(torch.cuda.get_arch_list())
    else:
        rec["cuda_available"] = bool(torch.cuda.is_available())
    return rec


def check_environment(cfg: dict[str, Any], record: dict[str, Any], *, require_cuda: bool, allow_drift: bool = False) -> dict[str, Any]:
    """So `environment_record` voi `cfg['environment']['expected_versions']` (torch, numpy, pandas, pyarrow, scikit-learn): lech => DLFailed (tru `allow_drift` cho smoke cuc bo, danh dau drift).
    `require_cuda`: Colab official bat buoc GPU that (khong thay bang CPU). Tra {status, drift, record_only}."""
    expected = cfg["environment"]["expected_versions"]
    key_map = {"torch": "torch", "numpy": "numpy", "pandas": "pandas", "pyarrow": "pyarrow", "scikit-learn": "scikit-learn"}
    drift = {}
    for name, want in expected.items():
        got = record.get(key_map.get(name, name))
        if str(got) != str(want):
            drift[name] = {"expected": str(want), "actual": str(got)}
    if require_cuda and not record.get("cuda_available"):
        raise DLFailed("official can GPU CUDA that (khong CPU fallback): cuda khong kha dung")
    if drift and not allow_drift:
        raise DLFailed("moi truong lech ghim: " + "; ".join(f"{k}: {v['actual']} != {v['expected']}" for k, v in sorted(drift.items())))
    return {"status": "drift" if drift else "pinned", "drift": drift, "record_only": {k: record.get(k) for k in cfg["environment"]["record_only"]}}
