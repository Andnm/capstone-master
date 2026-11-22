"""Huan luyen DL-PROTO-v1 (Colab GPU Linux; may chinh Windows TU CHOI chay that). Khong pip/tai trong script nay.

Vi du (Colab, Drive da mount):
  python -B scripts/train_dl.py --datasets-root /content/dl_v1/datasets --snapshot-root /content/dl_v1/baseline_snapshot \
      --out-root /content/drive/MyDrive/CAPSTONE/DeepLearning/v1/<delivery> --run-id <run_id> --device cuda
Co: --dry-plan (in ke hoach fit, khong chay) | --verify (kiem COMPLETE cua run dir: can --snapshot-root de doi chieu provenance, hoac --integrity-only = chi kiem toan ven, KHONG kiem nguon goc)
    | --selftest-only. Chay lai CUNG run_id => resume theo don vi fit hop le; horizon da COMPLETE (khop identity + stage) duoc xac minh roi bo qua.
Ma thoat: 0 xong; 1 horizon INCOMPLETE/TECH_FAIL; 2 tham so/duong dan; 3 self-test/moi truong/uu tien khong dat (khong CPU fallback); 4 chay that bi tu choi (test_mode, Windows may chinh...).
May chinh Windows (dang chay crawler): chay that bi TU CHOI; fixture CPU (--allow-test-mode) chi duoc chay duoi launcher co bao ve (BELOW_NORMAL doc lai) voi luong gioi han.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

V1_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(V1_DIR))


def _plan(cfg: dict, horizons: list[int]) -> dict:
    from dl_training.config import candidate_table

    n_cand = len(candidate_table(cfg))
    seeds = len(cfg["seeds"])
    plan = {"candidates": n_cand, "seeds": seeds, "per_horizon": {}}
    total = 0
    for h in horizons:
        folds = cfg["horizons"][str(h)]["cv"]["n_splits"]
        cv = n_cand * seeds * folds
        refit = 4 * seeds
        controls = 2 * seeds
        plan["per_horizon"][str(h)] = {"cv_fits": cv, "refit_fits": refit, "control_fits": controls, "total": cv + refit + controls, "folds": folds}
        total += cv + refit + controls
    plan["total_fits"] = total
    return plan


def _verify(cfg: dict, args: argparse.Namespace, out_root: Path) -> int:
    from dl_training import runner, verify

    if not args.integrity_only and not args.snapshot_root:
        print("--verify can --snapshot-root (doi chieu provenance + semantic) hoac --integrity-only (chi toan ven byte, KHONG semantic)", file=sys.stderr)
        return 2
    rc = 0
    for h in args.horizons:
        try:
            if args.integrity_only:
                res = verify.verify_run(out_root / f"h{h}", horizon=h, level="integrity")
                print(f"h{h}: COMPLETE hop le ({res['n_files']} tep; stage={res['stage']}) - INTEGRITY-ONLY (byte/schema; semantic KHONG duoc kiem, khong doi chieu nguon goc/identity)")
            else:
                expected = runner.provenance_identity(cfg, h, Path(args.snapshot_root) / f"h{h}")
                res = verify.verify_run(out_root / f"h{h}", expected_identity=expected, required_stage=runner.STAGE_NAMES[args.stage], horizon=h, level="semantic")
                print(f"h{h}: COMPLETE hop le ({res['n_files']} tep; stage={res['stage']}; {len(res['models'])} mo hinh x {len(res['seeds'])} seed; {res['cv_units']} unit CV; claim={res['claim_final']}) "
                      f"- SEMANTIC verified + provenance khop (stage>={runner.STAGE_NAMES[args.stage]})")
        except Exception as exc:
            print(f"h{h}: KHONG hop le: {exc}")
            rc = 1
    return rc


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--datasets-root", default=None)
    ap.add_argument("--snapshot-root", default=None)
    ap.add_argument("--out-root", required=True)
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--horizons", type=int, nargs="+", default=[1, 3])
    ap.add_argument("--device", choices=["cuda", "cpu"], default="cuda")
    ap.add_argument("--stage", choices=["all", "validation"], default="all")
    ap.add_argument("--config", default=None)
    ap.add_argument("--dry-plan", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--integrity-only", action="store_true", help="voi --verify: chi kiem toan ven (khong doi chieu identity)")
    ap.add_argument("--selftest-only", action="store_true")
    ap.add_argument("--allow-test-mode", action="store_true")
    ap.add_argument("--allow-ephemeral", action="store_true", help="cho phep out-root o /content khong phai Drive (chi de thu)")
    args = ap.parse_args()

    from dl_training import codeid, runtime, upstream_sync
    from dl_training.common import DLFailed, atomic_write_json, utc_now
    from dl_training.config import load_config

    cfg = load_config(args.config)
    if cfg.get("test_mode") and not args.allow_test_mode:
        print("cau hinh test_mode bi tu choi", file=sys.stderr)
        return 4
    out_root = Path(args.out_root) / args.run_id
    if str(args.out_root).replace("\\", "/").startswith("/content") and "/drive/" not in str(args.out_root).replace("\\", "/") and not args.allow_ephemeral:
        print("out-root nam o dia tam Colab (/content) khong phai Drive: dung --allow-ephemeral neu chi de thu", file=sys.stderr)
        return 2
    if args.dry_plan:
        print(json.dumps({"plan": _plan(cfg, args.horizons), "config_sha256": cfg["config_sha256"], "runtime_code_sha256": codeid.runtime_code_sha256()}, indent=2))
        return 0
    if args.verify:
        return _verify(cfg, args, out_root)
    if not args.datasets_root or not args.snapshot_root:
        print("can --datasets-root va --snapshot-root", file=sys.stderr)
        return 2
    if runtime.IS_WINDOWS and not cfg.get("test_mode"):
        print("chay that bi TU CHOI tren Windows (may chinh dang chay crawler); dung Colab Linux GPU. Fixture CPU: cau hinh test_mode + --allow-test-mode + launcher co bao ve", file=sys.stderr)
        return 4
    if runtime.IS_WINDOWS and args.device != "cpu":
        print("tren Windows chi cho phep --device cpu (fixture)", file=sys.stderr)
        return 4
    import torch

    problems = upstream_sync.verify_packaged()
    if problems:
        print("UPSTREAM lech:", problems, file=sys.stderr)
        return 3
    if args.device == "cuda" and not torch.cuda.is_available():
        print("khong co CUDA: dung lai (khong CPU fallback)", file=sys.stderr)
        return 3
    if runtime.IS_WINDOWS:                                                         # fixture CPU tren may chinh: tu cuong buc BELOW_NORMAL + luong, doc lai, roi preflight (BLAS env/CUDA an do nguoi goi dat)
        try:
            prio = runtime.set_below_normal()
            if not prio["ok"]:
                raise DLFailed(f"khong dat duoc BELOW_NORMAL: {prio}")
            runtime.set_threads(int(cfg["trial"]["threads"]), int(cfg["trial"]["interop_threads"]))
            runtime.preflight_resources(cfg["trial"], require_cpu_only=True)
        except Exception as exc:
            print(f"preflight tai nguyen that bai (chay duoi scripts/run_tests_guarded.py hoac launcher co bao ve; can OMP/MKL/OPENBLAS_NUM_THREADS<=6 va CUDA_VISIBLE_DEVICES=-1): {exc}", file=sys.stderr)
            return 3
        runtime.Watchdog(int(cfg["trial"]["rss_limit_bytes"]), 1800.0).start()                # fixture CPU tren may chinh: RSS + han thoi gian (thoat 3 khi vi pham)
    device = torch.device(args.device)
    out_root.mkdir(parents=True, exist_ok=True)
    try:
        readback = runtime.apply_runtime(cfg["runtime"], device=args.device)
    except Exception as exc:
        print(f"apply_runtime that bai: {exc}", file=sys.stderr)
        return 3
    env = runtime.environment_record(args.device)
    atomic_write_json(out_root / "environment_resolved.json", {"environment": env, "runtime_readback": readback})
    from dl_training.selftest import run_selftest

    st = run_selftest(cfg, device)
    atomic_write_json(out_root / "selftest.json", st)
    if not st["passed"]:
        print("SELFTEST KHONG DAT - dung truoc khi nap dataset (gui nguyen selftest.json va log)", file=sys.stderr)
        return 3
    if args.selftest_only:
        print("SELFTEST DAT")
        return 0
    atomic_write_json(out_root / "run_manifest.json", {"run_id": args.run_id, "at_utc": utc_now(), "config_sha256": cfg["config_sha256"], "runtime_code_sha256": codeid.runtime_code_sha256(),
                                                       "protocol": cfg["protocol"], "horizons": args.horizons, "stage": args.stage, "device": args.device, "plan": _plan(cfg, args.horizons)})
    from dl_training.runner import run_horizon

    rc = 0
    for h in args.horizons:
        run_dir = out_root / f"h{h}"
        print(f"h{h}: bat dau/tiep tuc -> {run_dir}")
        report = run_horizon(cfg, h, args.datasets_root, Path(args.snapshot_root) / f"h{h}", run_dir, device, stage=args.stage, selftest=st)
        claim = (report.get("claim_final") or {}).get("class")
        print(f"h{h}: status={report['status']} claim={claim.get('class') if isinstance(claim, dict) else claim}")
        if report["status"] != "complete":
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
