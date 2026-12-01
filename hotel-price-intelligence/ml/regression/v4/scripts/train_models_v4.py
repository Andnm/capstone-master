"""Huan luyen/danh gia hoi quy v4 (PLAN-LOCK GPT 26): h1/h3 CV (Randomized -> Grid cuc bo), h14 FIXED (donor h3), TEST khoa + du doan artifact tach, hgb_pure + comparator snapshot.

    python train_models_v4.py --dataset-dir <ds_20261201_off2> --mode official --run-id run_1 --device auto --lineage lineage.json

Che do: `official` ([1,3,14], dataset PHAI khop ghim), `research_h7` ([7] hoac [1,3,7,14], tran C2, dataset PHAI khop ghim amendment), `smoke` (kiem cuc bo/Colab: dataset PHAI KHAC dataset
official da ghim - khong bao gio chay smoke tren dataset official; run-id `smoke_*`; khong phai ket qua). Ket qua -> `<output-root>/<dataset_version>/<run_id>/` trong giao dich
(thu muc tam -> doi ten nguyen tu khi PASS; loi => `<run_id>.failed-...`). Ma thoat: 0 ok, 1 loi luc chay, 2 tham so/run ton tai/journal, 3 dataset/lineage, 4 moi truong lech phien ban, 5 can audit (journal: nhan TEST da mo).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

V4_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(V4_DIR))
if not (V4_DIR / "training").is_dir():                              # bo cuc repo: ml/regression/v4/scripts -> training o ml/regression, dataset_builder o ml/shared
    sys.path.insert(0, str(V4_DIR.parent))
    if (V4_DIR.parent.parent / "shared").is_dir():
        sys.path.insert(0, str(V4_DIR.parent.parent / "shared"))

from training.config import ConfigError  # noqa: E402
from training.provenance import DatasetVerificationError, ProvenanceError, environment_manifest, verify_dataset  # noqa: E402
from training.run_transaction import ArgumentError, RunExistsError, RunTransaction, parse_selection, validate_run_id  # noqa: E402
from training.schema import read_dictionary, select_features  # noqa: E402
from training.v3_runtime import EnvironmentDriftError, check_environment  # noqa: E402

from reg_v4.campaign import run_campaign  # noqa: E402
from reg_v4.contract import (DEFAULT_CONFIG_V4, MODE_OFFICIAL, MODE_RESEARCH_H7, OFFICIAL_HORIZONS, TRAINING_VERSION_V4, ModeError, apply_smoke_overrides_v4,  # noqa: E402
                             check_dataset_pin, check_mode, load_config_v4)
from reg_v4.data import verify_samples_header  # noqa: E402
from reg_v4.dataset_check import DatasetTreeError, verify_dataset_tree  # noqa: E402
from reg_v4.journal import AuditRequired, Journal, JournalError, identity_sha256_of, make_identity  # noqa: E402
from reg_v4.lineage import LineageError, verify_lineage  # noqa: E402

MODE_SMOKE = "smoke"
DEFAULT_OUTPUT_ROOT = V4_DIR / "models"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dataset-dir", required=True, type=Path)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_V4)
    parser.add_argument("--mode", choices=[MODE_OFFICIAL, MODE_RESEARCH_H7, MODE_SMOKE], default=MODE_OFFICIAL)
    parser.add_argument("--horizons", default="", help="mac dinh: official=1,3,14; research_h7=7; smoke=cac horizon trong whitelist cua dataset")
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--run-id", default=time.strftime("run_%Y%m%d_%H%M%S"))
    parser.add_argument("--device", choices=["auto", "cuda", "cpu"], default="auto")
    parser.add_argument("--allow-env-drift", action="store_true")
    parser.add_argument("--lineage", type=Path, default=None, help="manifest lineage notebook-native (bat buoc o official/research_h7)")
    parser.add_argument("--code-root", type=Path, default=V4_DIR, help="goc chua cac goi code da ghim trong lineage")
    parser.add_argument("--cache-root", type=Path, default=None, help="cache CV (resume); mac dinh <output-root>/<dataset>/.cvcache")
    parser.add_argument("--journal-root", type=Path, default=None, help="journal BEN VUNG (nen tren Drive): bat buoc o official/research_h7; identity khong phu thuoc run-id")
    parser.add_argument("--smoke-families", default="")
    parser.add_argument("--smoke-n-iter", type=int, default=None)
    parser.add_argument("--smoke-null-n", type=int, default=None)
    args = parser.parse_args(argv)
    smoke = args.mode == MODE_SMOKE
    try:
        cfg = load_config_v4(args.config)
        if smoke:
            fams = [f.strip() for f in args.smoke_families.split(",") if f.strip()] or None
            cfg = apply_smoke_overrides_v4(cfg, families=fams, n_iter=args.smoke_n_iter, null_n=args.smoke_null_n)
        elif args.smoke_families or args.smoke_n_iter is not None or args.smoke_null_n is not None:
            raise ArgumentError("--smoke-* chi hop le voi --mode smoke")
        run_id = validate_run_id(args.run_id)
        if smoke != run_id.startswith("smoke_"):
            raise ArgumentError("run-id 'smoke_*' danh rieng cho --mode smoke (va --mode smoke yeu cau run-id smoke_*)")
        default_h = {MODE_OFFICIAL: list(OFFICIAL_HORIZONS), MODE_RESEARCH_H7: [7], MODE_SMOKE: None}[args.mode]
        horizons = parse_selection(args.horizons, name="horizons", allowed=(1, 3, 7, 14), default=default_h, cast=int) if (default_h is not None or args.horizons.strip()) else None
    except (ArgumentError, ConfigError, ValueError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2
    try:
        meta = verify_dataset(args.dataset_dir)
        pinned = cfg["dataset_pin"]
        is_pinned = meta["dataset_name"] == pinned["dataset_version"] and meta["samples_content_sha256"] == pinned["content_sha256"]
        if smoke:
            if is_pinned or meta["dataset_name"] == pinned["dataset_version"]:
                raise ModeError("--mode smoke KHONG duoc chay tren dataset official da ghim (de khong lo test)")
            whitelist = [int(h) for h in meta["contract"]["evaluation_horizons"]]
            horizons = horizons if horizons is not None else [h for h in whitelist if h in (1, 3, 7, 14)]
            horizons = sorted(horizons)
        else:
            check_dataset_pin(meta, cfg) if args.mode == MODE_OFFICIAL else None
            horizons = check_mode(args.mode, horizons, meta, cfg)
            verify_dataset_tree(args.dataset_dir, expected_output_checksums_sha256=cfg["dataset_pin"]["output_checksums_sha256"], expected_file_count=int(cfg["dataset_pin"]["file_count"]))
    except (DatasetVerificationError, ProvenanceError, ModeError, DatasetTreeError, OSError, ValueError) as exc:
        print(f"FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3
    lineage_info = None
    if not smoke or args.lineage is not None:
        if args.lineage is None:
            print("FAIL: --lineage bat buoc o mode official/research_h7 (ma phai co manifest lineage da ghim).", file=sys.stderr)
            return 3
        try:
            lineage = json.loads(args.lineage.read_text(encoding="utf-8"))
            lineage_info = verify_lineage(lineage, code_root=args.code_root, expect_family="regression_v4", expect_config_sha256=cfg["config_sha256"] if not smoke else None,
                                          check_loaded_modules=True)
        except (OSError, ValueError, LineageError) as exc:
            print(f"FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 3
    try:
        env_status = check_environment(cfg, allow_drift=args.allow_env_drift)
    except EnvironmentDriftError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 4
    dataset_root = args.output_root / args.dataset_dir.name
    if (dataset_root / run_id).exists():
        print(f"FAIL: thu muc run da ton tai: {dataset_root / run_id}", file=sys.stderr)
        return 2
    journal = None
    if not smoke and args.journal_root is None:
        print("FAIL: --journal-root bat buoc o mode official/research_h7 (journal ben vung chong cham test lan hai).", file=sys.stderr)
        return 2
    if args.journal_root is not None:
        identity = make_identity(mode=args.mode, config_sha256=cfg["config_sha256"], dataset_name=meta["dataset_name"], dataset_content_sha256=meta["samples_content_sha256"],
                                 lineage_aggregate_sha256=(lineage_info or {}).get("aggregate_sha256"))
        try:
            journal = Journal(args.journal_root, identity)
        except (JournalError, OSError) as exc:
            print(f"FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 2
    samples_path = args.dataset_dir / "samples.parquet"
    try:
        verify_samples_header(samples_path, meta)
        features = select_features(read_dictionary(args.dataset_dir))
    except (DatasetVerificationError, OSError, ValueError) as exc:
        print(f"FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3
    base = {"training_version": TRAINING_VERSION_V4, "mode": args.mode, "official": False, "smoke": smoke, "config_sha256": cfg["config_sha256"], "config_version": cfg["version"],
            "claim_level": "smoke_not_results" if smoke else ("research_h7_C2" if args.mode == MODE_RESEARCH_H7 else "official_candidate_pending_audit"),
            "environment_status": env_status["status"], "environment_fingerprint": env_status["fingerprint"], "lineage": lineage_info,
            "dataset": {k: v for k, v in meta.items() if k != "verified_file_sha256"}, "horizons_requested": horizons,
            "journal": ({"identity": journal.identity, "identity_sha256": journal.identity_sha256, "dir_name": identity_sha256_of(journal.identity)[:20]} if journal is not None else None)}
    transaction = RunTransaction(dataset_root, run_id, base, horizons)
    try:
        out_dir = transaction.start()
    except RunExistsError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2
    cache_root = args.cache_root if args.cache_root is not None else dataset_root / ".cvcache" / cfg["config_sha256"][:16]
    try:
        resolved = environment_manifest(out_dir / "environment_resolved.txt")
        (out_dir / "LINEAGE.json").write_text(json.dumps(lineage_info, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

        def progress(h, report):
            line = f"h{h}: status={report['status']} branch={report.get('branch')}"
            if report["status"] == "ok":
                line += f" contract_complete={report['contract_complete']} fits={report['ledger']['total_fits']}"
                if report.get("champions"):
                    line += f" champion_A={report['champions']['A']['winner']} champion_B={report['champions']['B']['winner']}"
                if report.get("branch_mode"):
                    line += f" mode={report['branch_mode']}"
            elif report.get("reason"):
                line += f" reason={report['reason']}"
            print(line, flush=True)
            transaction.record_horizon({"horizon": h, "status": report["status"], "branch": report.get("branch"), "contract_complete": report.get("contract_complete"),
                                        "claim_ceiling": report.get("claim_ceiling")})

        campaign = run_campaign(cfg=cfg, mode=args.mode, horizons=horizons, samples_path=samples_path, features=features, meta=meta, dataset_dir=args.dataset_dir, out_dir=out_dir,
                                device=args.device, env_status=env_status, provenance=lineage_info, colab_manifest=None, cache_root=cache_root, on_horizon=progress,
                                journal=journal)
        final = transaction.commit()
        print(f"ket qua: {final}", flush=True)
        print(f"environment_sha256 {resolved['environment_sha256']}", flush=True)
    except AuditRequired as exc:
        failed = transaction.fail(f"AuditRequired: {exc}")
        print(f"AUDIT: {exc}; giu bang chung o {failed}. KHONG chay lai de cham test.", file=sys.stderr)
        return 5
    except BaseException as exc:  # noqa: BLE001 - ke ca Ctrl+C: danh dau fail, giu bang chung (cache CV giu de resume)
        failed = transaction.fail(f"{type(exc).__name__}: {exc}")
        print(f"FAIL: run loi giua chung ({type(exc).__name__}: {exc}); giu bang chung o {failed}", file=sys.stderr)
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
