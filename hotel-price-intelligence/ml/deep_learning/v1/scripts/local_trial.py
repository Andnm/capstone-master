"""Thu nghiem tam CUC BO (protocol muc 10). Chay: python -B scripts/local_trial.py --datasets-root D:/MSE/CAPSTONE/outputs/datasets --out-dir <thu muc moi> [--ledger <tep .jsonl>]

CHI chay SAU KHI GPT PASS CODE (khong co co chong chay som trong script: nguoi goi chiu trach nhiem; ledger ghi moi luot ke ca hong).
Che do CHA (mac dinh): dat + doc lai BELOW_NORMAL cho chinh no, tinh HAN TUYET DOI = luc bat dau luot + trial.deadline_seconds (gom khoi dong, doc du lieu, fit; KHONG cong them), sinh tien trinh CON
voi creationflags BELOW_NORMAL, doc lai class cua CON, watchdog CAY con (tong RSS + han); sai => giet DUNG cay con. KHONG import torch o cha.
Che do CON (`--child`): CPU-only (CUDA_VISIBLE_DEVICES=-1), luong intra <=6 + inter-op 1 + BLAS env DOC LAI (sai => dung truoc khi doc du lieu), preflight tai nguyen, watchdog RSS+han tuyet doi KHOI DONG TRUOC
khi doc du lieu; chay DUNG 8 fit that (tap con tat dinh) roi kiem CHUC NANG tren fixture synthetic (4 fit, KHONG dung hang that) - hai bao cao/ledger rieng. Functionality that bai => khong 'complete'.
Khong ghi de: `--out-dir` phai chua ton tai hoac rong; ledger chi them dong.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

V1_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(V1_DIR))

EXIT_FUNCTIONALITY_FAILED = 5


def _child_env(threads: int) -> dict[str, str]:
    env = dict(os.environ)
    env.update({"CUDA_VISIBLE_DEVICES": "-1", "OMP_NUM_THREADS": str(threads), "MKL_NUM_THREADS": str(threads), "OPENBLAS_NUM_THREADS": str(threads), "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONIOENCODING": "utf-8"})
    return env


def _ledger(path: str | None, entry: dict) -> None:
    if not path:
        return
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "ab") as handle:
        handle.write((json.dumps(entry, ensure_ascii=False, sort_keys=True, default=str) + "\n").encode("utf-8"))


def run_child(args: argparse.Namespace) -> int:
    t_start = time.monotonic()
    import torch

    from dl_training import runtime
    from dl_training.common import DLFailed, atomic_write_json, utc_now
    from dl_training.config import load_config
    from dl_training.trial import run_functionality_check, run_trial

    cfg = load_config(args.config)
    out_dir = Path(args.out_dir)
    deadline_epoch = float(args.deadline_epoch)
    receipt = {"at_utc": utc_now(), "role": "child", "pid": os.getpid(), "deadline_epoch": deadline_epoch, "status": "started"}
    watchdog = None
    code = 2
    try:
        remaining = deadline_epoch - time.time()
        if remaining <= 0:
            raise DLFailed("han tuyet doi da qua truoc khi child bat dau")
        prio = runtime.set_below_normal()
        if runtime.IS_WINDOWS and not prio["ok"]:
            raise DLFailed(f"child khong dat BELOW_NORMAL: {prio}")
        threads = runtime.set_threads(int(cfg["trial"]["threads"]), int(cfg["trial"]["interop_threads"]))
        rt = runtime.apply_runtime(cfg["runtime"], device="cpu")
        receipt.update({"priority": prio, "threads": threads, "runtime_readback": rt})
        receipt["preflight"] = runtime.preflight_resources(cfg["trial"])                 # luong/inter-op/BLAS/CUDA/RSS/RAM/priority: sai => dung TRUOC khi doc du lieu
        watchdog = runtime.Watchdog(int(cfg["trial"]["rss_limit_bytes"]), deadline_epoch - time.time())
        watchdog.start()                                                                  # TRUOC khi doc du lieu / fit
        report = run_trial(cfg, args.datasets_root, torch.device("cpu"), watchdog=watchdog, deadline_epoch=deadline_epoch)
        report["resources"] = {"preflight": receipt["preflight"], "priority": prio, "threads": threads, "peak_rss": watchdog.peak_rss, "wall_seconds": time.monotonic() - t_start}
        report["config_sha256"] = cfg["config_sha256"]
        atomic_write_json(out_dir / "trial_report.json", report)
        if time.time() > deadline_epoch:
            raise DLFailed("vuot han tuyet doi sau trial that")
        func = run_functionality_check(cfg, torch.device("cpu"))
        func["config_sha256"] = cfg["config_sha256"]
        atomic_write_json(out_dir / "functionality_report.json", func)
        receipt["functionality_ok"] = bool(func["ok"])
        receipt["status"] = "complete" if func["ok"] else "functionality_failed"
        code = 0 if func["ok"] else EXIT_FUNCTIONALITY_FAILED
    except BaseException as exc:
        receipt.update({"status": "failed", "error": f"{type(exc).__name__}: {exc}"})
        code = 2
    finally:
        if watchdog is not None:
            watchdog.stop()
            receipt["peak_rss"] = watchdog.peak_rss
            receipt["watchdog_violation"] = watchdog.violation
        receipt["wall_seconds"] = time.monotonic() - t_start
        atomic_write_json(out_dir / "child_receipt.json", receipt)
    return code


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--datasets-root", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--ledger", default=None)
    ap.add_argument("--config", default=None)
    ap.add_argument("--child", action="store_true")
    ap.add_argument("--deadline-epoch", type=float, default=None, help="(noi bo, che do child) han tuyet doi time.time()")
    args = ap.parse_args()
    out_dir = Path(args.out_dir)
    if not args.child:
        if out_dir.exists() and any(out_dir.iterdir()):
            print(f"--out-dir da co du lieu: {out_dir} (khong ghi de)", file=sys.stderr)
            return 4
        start_epoch = time.time()
        out_dir.mkdir(parents=True, exist_ok=True)
        from dl_training import runtime
        from dl_training.common import utc_now
        from dl_training.config import load_config

        cfg = load_config(args.config)
        trial = cfg["trial"]
        deadline_epoch = start_epoch + float(trial["deadline_seconds"])
        argv = [sys.executable, "-B", str(Path(__file__).resolve()), "--child", "--datasets-root", args.datasets_root, "--out-dir", str(out_dir), "--deadline-epoch", repr(deadline_epoch)]
        if args.config:
            argv += ["--config", args.config]
        t0 = time.monotonic()
        entry = {"at_utc": utc_now(), "kind": "local_trial_real", "out_dir": str(out_dir), "argv": argv, "deadline_epoch": deadline_epoch, "config_sha256": cfg["config_sha256"]}
        try:
            res = runtime.launch_guarded_child(argv, env=_child_env(int(trial["threads"])), cwd=str(V1_DIR), timeout=max(1.0, deadline_epoch - time.time()),
                                               rss_limit_bytes=int(trial["rss_limit_bytes"]))
            ok = res.get("returncode") == 0 and not res.get("watchdog_violation")
            entry.update({"launch": res, "wall_seconds": time.monotonic() - t0, "outcome": "ok" if ok else ("functionality_failed" if res.get("returncode") == EXIT_FUNCTIONALITY_FAILED else "failed")})
            code = 0 if ok else 1
        except BaseException as exc:
            entry.update({"outcome": "launch_failed", "error": f"{type(exc).__name__}: {exc}"})
            code = 3
        (out_dir / "parent_receipt.json").write_text(json.dumps(entry, ensure_ascii=False, sort_keys=True, indent=2, default=str) + "\n", encoding="utf-8")
        _ledger(args.ledger, entry)
        func_path = out_dir / "functionality_report.json"
        if func_path.is_file():                                                           # ledger RIENG cho kiem chuc nang synthetic (4 fit, khong du lieu that)
            func = json.loads(func_path.read_text(encoding="utf-8"))
            _ledger(args.ledger, {"at_utc": utc_now(), "kind": "synthetic_functionality", "out_dir": str(out_dir), "fits_total": func.get("fits_total"), "ok": func.get("ok"),
                                  "status": func.get("status"), "seconds": func.get("seconds"), "data": func.get("data")})
        print(json.dumps({k: entry.get(k) for k in ("outcome", "launch", "wall_seconds", "error")}, ensure_ascii=False, default=str))
        return code
    if args.deadline_epoch is None:
        print("--child can --deadline-epoch", file=sys.stderr)
        return 2
    return run_child(args)


if __name__ == "__main__":
    sys.exit(main())
