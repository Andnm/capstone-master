"""Moi truong chay: tat dinh STRICT-FAIL, luong, uu tien BELOW_NORMAL (doc lai sau khi dat), watchdog RSS/thoi gian chi cho tien trinh do run tao, ban ghi moi truong.

- `apply_runtime` dat co tat dinh theo cau hinh (CUBLAS_WORKSPACE_CONFIG truoc khoi tao CUDA; `use_deterministic_algorithms(True)` KHONG warn_only; TF32/AMP tat; mha fastpath tat) roi DOC LAI va so khop.
- Windows: `set_below_normal` dung ctypes voi chu ky 64-bit DUNG (HANDLE/DWORD) va DOC LAI `GetPriorityClass`; `ok` chi True khi doc lai == 0x4000 (bai hoc loi `set_low_priority` 10/11).
- Watchdog khong giet tien trinh nao khac ngoai tien trinh cua chinh run (thoat `os._exit(3)`), tru tien trinh con do `launch_guarded_child` tao ra.
"""
from __future__ import annotations

import importlib.metadata as md
import importlib.util
import os
import subprocess
import sys
import threading
import time
from typing import Any, Callable

from .common import DLFailed, utc_now

BELOW_NORMAL = 0x4000
IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.GetCurrentProcess.restype = wintypes.HANDLE
    _k32.GetCurrentProcess.argtypes = []
    _k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.SetPriorityClass.restype = wintypes.BOOL
    _k32.GetPriorityClass.argtypes = [wintypes.HANDLE]
    _k32.GetPriorityClass.restype = wintypes.DWORD
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def get_priority_class(pid: int | None = None) -> int | None:
    """Priority class cua tien trinh (Windows); None neu khong doc duoc/khong phai Windows."""
    if not IS_WINDOWS:
        return None
    if pid is None:
        value = _k32.GetPriorityClass(_k32.GetCurrentProcess())
        return int(value) if value else None
    handle = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        value = _k32.GetPriorityClass(handle)
        return int(value) if value else None
    finally:
        _k32.CloseHandle(handle)


def set_below_normal() -> dict[str, Any]:
    """Dat BELOW_NORMAL cho CHINH tien trinh va doc lai. `ok` chi True khi SetPriorityClass thanh cong VA doc lai == 0x4000."""
    if not IS_WINDOWS:
        return {"ok": None, "platform": sys.platform, "note": "khong phai Windows"}
    ok_call = bool(_k32.SetPriorityClass(_k32.GetCurrentProcess(), BELOW_NORMAL))
    readback = get_priority_class()
    return {"ok": bool(ok_call and readback == BELOW_NORMAL), "set_call": ok_call, "readback": readback, "requested": BELOW_NORMAL}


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


BLAS_ENV = ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS")


def set_threads(n_threads: int, interop: int) -> dict[str, Any]:
    """Dat luong torch roi DOC LAI; luong intra khac yeu cau hoac inter-op khac yeu cau (ke ca khi da song song nen khong dat duoc) => DLFailed (khong ghi chu im lang)."""
    import torch

    torch.set_num_threads(int(n_threads))
    note = None
    try:
        torch.set_num_interop_threads(int(interop))
    except RuntimeError as exc:           # da bat dau song song: doc lai gia tri that, khong tin loi/khong loi
        note = f"interop khong dat duoc: {exc}"
    got = {"num_threads": int(torch.get_num_threads()), "num_interop_threads": int(torch.get_num_interop_threads()), "note": note,
           "env": {k: os.environ.get(k) for k in (*BLAS_ENV, "CUDA_VISIBLE_DEVICES")}}
    if got["num_threads"] != int(n_threads) or got["num_interop_threads"] != int(interop):
        raise DLFailed(f"luong doc lai khac yeu cau: intra {got['num_threads']} (can {n_threads}), inter-op {got['num_interop_threads']} (can {interop}); {note}")
    return got


def blas_env_problems(max_threads: int) -> list[str]:
    """Bien moi truong BLAS/OpenMP PHAI co mat va <= gioi han (vang mat = thu vien dung toan bo nhan)."""
    problems = []
    for key in BLAS_ENV:
        raw = os.environ.get(key)
        if raw is None or not raw.isdigit() or not (1 <= int(raw) <= int(max_threads)):
            problems.append(f"{key}={raw!r} (can so nguyen 1..{max_threads})")
    return problems


def cpu_only_problems() -> list[str]:
    """CUDA PHAI bi an va chua khoi tao; tensor mac dinh phai nam tren CPU."""
    import torch

    problems = []
    if os.environ.get("CUDA_VISIBLE_DEVICES") != "-1":
        problems.append(f"CUDA_VISIBLE_DEVICES={os.environ.get('CUDA_VISIBLE_DEVICES')!r} (can '-1'; gia tri rong KHONG an GPU tren Windows)")
    if torch.cuda.is_available():
        problems.append("CUDA van hien: torch.cuda.is_available() = True")
    if torch.cuda.is_initialized():
        problems.append("CUDA da khoi tao")
    if torch.zeros(1).device.type != "cpu":
        problems.append("tensor mac dinh khong nam tren CPU")
    return problems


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


def env_drift(environment: dict[str, Any], reference: dict[str, Any]) -> dict[str, Any]:
    """So `environment_record` (phien ban IMPORT that) voi tham chieu: {khoa: {reference, actual}} cho cac khoa khac nhau. Khac => nhan `exploratory_env_drift` (khong tu dong la loi)."""
    mapping = {"python": "python", "torch": "torch", "numpy": "numpy", "pandas": "pandas", "pyarrow": "pyarrow"}
    out = {}
    for key, env_key in mapping.items():
        ref, act = str(reference.get(key)), str(environment.get(env_key))
        if ref != act:
            out[key] = {"reference": ref, "actual": act}
    return out


class Watchdog(threading.Thread):
    """Giam sat RSS + thoi han cua CHINH tien trinh; vi pham => `on_violation(reason)` (mac dinh `os._exit(3)`)."""

    def __init__(self, rss_limit_bytes: int, deadline_seconds: float, *, on_violation: Callable[[str], None] | None = None, interval: float = 0.25):
        super().__init__(daemon=True)
        import psutil

        self._proc = psutil.Process(os.getpid())
        self.rss_limit = int(rss_limit_bytes)
        self.deadline = time.monotonic() + float(deadline_seconds)
        self.interval = interval
        self.on_violation = on_violation or self._default_violation
        self.peak_rss = 0
        self.violation: str | None = None
        self._stop_evt = threading.Event()

    @staticmethod
    def _default_violation(reason: str) -> None:       # pragma: no cover - thoat that
        sys.stderr.write(f"WATCHDOG: {reason}\n")
        sys.stderr.flush()
        os._exit(3)

    def run(self) -> None:
        while not self._stop_evt.wait(self.interval):
            rss = int(self._proc.memory_info().rss)
            self.peak_rss = max(self.peak_rss, rss)
            if rss > self.rss_limit:
                self.violation = f"RSS {rss} > gioi han {self.rss_limit}"
            elif time.monotonic() > self.deadline:
                self.violation = "vuot han thoi gian"
            if self.violation:
                self.on_violation(self.violation)
                return

    def stop(self) -> None:
        self._stop_evt.set()


def preflight_resources(trial_cfg: dict[str, Any], *, require_cpu_only: bool = True, min_free_ram_bytes: int = 2 * 1024 ** 3) -> dict[str, Any]:
    """Kiem TRUOC khi doc du lieu/fit (fail-fast): uu tien, luong, CUDA an, RSS hien tai, RAM trong. Doc lai thuc te, khong tin gia tri tu khai."""
    import psutil
    import torch

    problems: list[str] = []
    prio = get_priority_class()
    if IS_WINDOWS and prio != BELOW_NORMAL:
        problems.append(f"uu tien tien trinh = {prio}, can {BELOW_NORMAL} (BELOW_NORMAL)")
    threads = int(torch.get_num_threads())
    interop = int(torch.get_num_interop_threads())
    if threads > int(trial_cfg["threads"]):
        problems.append(f"torch threads {threads} > {trial_cfg['threads']}")
    if interop != int(trial_cfg["interop_threads"]):
        problems.append(f"torch inter-op threads {interop} != {trial_cfg['interop_threads']}")
    problems += blas_env_problems(int(trial_cfg["threads"]))
    if require_cpu_only:
        problems += cpu_only_problems()
    rss = int(psutil.Process(os.getpid()).memory_info().rss)
    if rss > int(trial_cfg["rss_limit_bytes"]):
        problems.append(f"RSS hien tai {rss} vuot gioi han")
    free = int(psutil.virtual_memory().available)
    if free < min_free_ram_bytes:
        problems.append(f"RAM trong {free} < {min_free_ram_bytes}")
    record = {"priority_class": prio, "threads": threads, "interop_threads": interop, "blas_env": {k: os.environ.get(k) for k in BLAS_ENV}, "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"),
              "cuda_available": bool(torch.cuda.is_available()), "cuda_initialized": bool(torch.cuda.is_initialized()), "rss": rss, "free_ram": free, "problems": problems}
    if problems:
        raise DLFailed("preflight tai nguyen that bai: " + "; ".join(problems))
    return record


class ChildTreeWatchdog(threading.Thread):
    """Giam sat CAY tien trinh con (tong RSS + han thoi gian); vi pham => giet DUNG cay do (con truoc, goc sau), ghi ly do + RSS dinh. Khong dung tien trinh nao khac."""

    def __init__(self, pid: int, rss_limit_bytes: int, deadline_seconds: float, *, interval: float = 0.25):
        super().__init__(daemon=True)
        self.pid = int(pid)
        self.rss_limit = int(rss_limit_bytes)
        self.deadline = time.monotonic() + float(deadline_seconds)
        self.interval = interval
        self.peak_tree_rss = 0
        self.violation: str | None = None
        self._stop_evt = threading.Event()

    def _tree(self):
        import psutil

        try:
            root = psutil.Process(self.pid)
            return [root] + root.children(recursive=True)
        except psutil.NoSuchProcess:
            return []

    def run(self) -> None:
        import psutil

        while not self._stop_evt.wait(self.interval):
            procs = self._tree()
            if not procs:
                return
            total = 0
            for p in procs:
                try:
                    total += int(p.memory_info().rss)
                except psutil.Error:
                    pass
            self.peak_tree_rss = max(self.peak_tree_rss, total)
            if total > self.rss_limit:
                self.violation = f"tong RSS cay {total} > gioi han {self.rss_limit}"
            elif time.monotonic() > self.deadline:
                self.violation = "vuot han thoi gian"
            if self.violation:
                for p in reversed(procs):
                    try:
                        p.kill()
                    except psutil.Error:
                        pass
                return

    def stop(self) -> None:
        self._stop_evt.set()


def launch_guarded_child(argv: list[str], *, env: dict[str, str] | None = None, cwd: str | None = None, timeout: float = 600.0, rss_limit_bytes: int | None = None) -> dict[str, Any]:
    """Cha dat + doc lai BELOW_NORMAL cho chinh no, sinh con voi creationflags BELOW_NORMAL, doc lai class cua CON; sai => giet DUNG con vua tao va bao loi. Neu co `rss_limit_bytes`: watchdog CAY con
    (tong RSS + han `timeout`) giet dung cay do khi vi pham va ghi `watchdog_violation`/`peak_tree_rss`. Khong co watchdog thi chi cho toi `timeout` roi giet con."""
    parent = set_below_normal()
    if IS_WINDOWS and not parent["ok"]:
        raise DLFailed(f"cha khong dat duoc BELOW_NORMAL: {parent}")
    flags = BELOW_NORMAL if IS_WINDOWS else 0
    proc = subprocess.Popen(argv, env=env, cwd=cwd, creationflags=flags) if IS_WINDOWS else subprocess.Popen(argv, env=env, cwd=cwd)
    wd: ChildTreeWatchdog | None = None
    try:
        child_class = None
        if IS_WINDOWS:
            for _ in range(40):
                child_class = get_priority_class(proc.pid)
                if child_class is not None:
                    break
                time.sleep(0.05)
            if child_class != BELOW_NORMAL:
                proc.kill()
                proc.wait(timeout=10)
                raise DLFailed(f"con co priority {child_class}, can {BELOW_NORMAL}")
        if rss_limit_bytes is not None:
            wd = ChildTreeWatchdog(proc.pid, int(rss_limit_bytes), float(timeout))
            wd.start()
        extra = {"parent": parent, "child_priority": child_class, "pid": proc.pid}
        try:
            code = proc.wait(timeout=float(timeout) + (5.0 if wd is not None else 0.0))
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
            return {"returncode": None, "timeout": True, "watchdog_violation": wd.violation if wd else None, "peak_tree_rss": wd.peak_tree_rss if wd else None, **extra}
        violation = wd.violation if wd else None
        return {"returncode": int(code), "timeout": bool(violation == "vuot han thoi gian"), "watchdog_violation": violation, "peak_tree_rss": wd.peak_tree_rss if wd else None, **extra}
    except BaseException:
        if proc.poll() is None:
            proc.kill()
        raise
    finally:
        if wd is not None:
            wd.stop()
