"""Chay pytest cua deep_learning/v1 trong tien trinh CON BELOW_NORMAL (doc lai class), CPU-only (CUDA an), <=4 luong (intra + BLAS env; inter-op 1 do conftest cuong buc va doc lai),
voi watchdog CAY con (tong RSS <= 3 GiB, han thoi gian 1800 s) giet dung cay con khi vi pham. May chinh chay crawler hang ngay.

Chay (tu bat ky dau): python -B scripts/run_tests_guarded.py [doi so pytest...]   (mac dinh: toan bo test, -q).
Ma thoat: 0 dat; 1 test that bai / vi pham watchdog.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

V1_DIR = Path(__file__).resolve().parents[1]
ML_DIR = V1_DIR.parents[1]
sys.path.insert(0, str(V1_DIR))

RSS_LIMIT_BYTES = 3 * 1024 ** 3
TIMEOUT_SECONDS = 1800.0


def main() -> int:
    from dl_training import runtime

    env = dict(os.environ)
    env.update({"CUDA_VISIBLE_DEVICES": "-1", "OMP_NUM_THREADS": "4", "MKL_NUM_THREADS": "4", "OPENBLAS_NUM_THREADS": "4", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"})
    args = sys.argv[1:] or ["-q"]
    argv = [sys.executable, "-B", "-m", "pytest", "deep_learning/v1/tests", "-p", "no:cacheprovider", *args]
    res = runtime.launch_guarded_child(argv, env=env, cwd=str(ML_DIR), timeout=TIMEOUT_SECONDS, rss_limit_bytes=RSS_LIMIT_BYTES)
    print({k: res.get(k) for k in ("returncode", "timeout", "child_priority", "watchdog_violation", "peak_tree_rss")})
    return 0 if res.get("returncode") == 0 and not res.get("watchdog_violation") else 1


if __name__ == "__main__":
    sys.exit(main())
