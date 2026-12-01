"""classification v2 (CLS-PROTO-v2): up/down/stable, h1/h3 CV (22 ung vien v1), h14 FIXED (donor h3 TRAIN/OOF), tren dataset official + run hoi quy v4 (panel C2).

    python run_classification_v2.py --dataset-dir <ds_20261201_off2> --regression-run-dir <.../Regression/run_1> --mode official --run-id cls_run_1 --lineage lineage.json --journal-root <Drive/_journal>

Thu tu: dataset + lineage + moi truong -> panel upstream CAU TRUC (khong doc Parquet; hong => panel khong dung duoc, KHONG dung run) -> tung horizon (1, 3, 14): [journal: check pin upstream ->
restore/AuditRequired/chay] -> TRAIN CV -> TUNE-LOCK -> validation (+ noi dung panel sau TUNE-LOCK) -> EVAL-LOCK -> TEST mot lan. Ma thoat: 0 ok, 1 co horizon FAILED/loi luc chay,
2 tham so/run ton tai/journal, 3 dataset/lineage, 4 moi truong lech, 5 can audit (journal). `smoke`: dataset KHAC dataset official ghim; run-id `smoke_*`; khong phai ket qua.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PKG_DIR))
for _cand in (PKG_DIR, PKG_DIR.parent.parent / "regression" / "v4", PKG_DIR.parent.parent / "regression", PKG_DIR.parent.parent / "shared"):             # goi Colab phang vs bo cuc repo
    if _cand.is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

from family_common.upstream_pin import check_pin, guard_other_identities  # noqa: E402
from training.provenance import DatasetVerificationError, ProvenanceError, environment_manifest, verify_dataset  # noqa: E402
from training.run_transaction import ArgumentError, RunExistsError, RunTransaction, parse_selection, validate_run_id  # noqa: E402
from training.schema import read_dictionary, select_features  # noqa: E402
from training.v3_runtime import EnvironmentDriftError, check_environment  # noqa: E402

from cls_v2.config import DEFAULT_CONFIG, ConfigError, _with_hash, load_config  # noqa: E402
from cls_v2.data import ClsLazyHorizonData  # noqa: E402
from cls_v2.panel import open_panel  # noqa: E402
from cls_v2.runner import run_horizon_cls  # noqa: E402
from reg_v4.contract import DEFAULT_CONFIG_V4, check_dataset_pin, load_config_v4  # noqa: E402
from reg_v4.data import verify_samples_header  # noqa: E402
from reg_v4.dataset_check import DatasetTreeError, verify_dataset_tree  # noqa: E402
from reg_v4.journal import AuditRequired, Journal, JournalError, identity_sha256_of, make_identity  # noqa: E402
from reg_v4.lineage import LineageError, verify_lineage  # noqa: E402
from reg_v4.locks import SplitAccess  # noqa: E402
from reg_v4.verify_run import RunVerificationError, verify_run_structure  # noqa: E402

FAMILY = "classification_v2"
DEFAULT_OUTPUT_ROOT = PKG_DIR / "models"


def _smoke_cfg(cfg: dict, reg_cfg: dict, run_dir: Path) -> dict:
    manifest = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    cfg = json.loads(json.dumps(cfg))
    cfg["upstream"].update(mode="smoke", config_sha256=manifest["config_sha256"])
    cfg["upstream"].pop("notebook_manifest_sha256", None)                               # smoke: khong co ban giao da ky (official bat buoc)
    cfg["upstream"].pop("lineage_aggregate_sha256", None)
    cfg["cv"]["n_splits"] = {"1": 2, "3": 2}
    cfg["run"]["device"] = "cpu"
    cfg.pop("oracle", None)
    return _with_hash(cfg)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dataset-dir", required=True, type=Path)
    parser.add_argument("--regression-run-dir", required=True, type=Path)
    parser.add_argument("--regression-journal-root", type=Path, default=None)
    parser.add_argument("--regression-notebook-manifest", type=Path, default=None)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--reg-config", type=Path, default=DEFAULT_CONFIG_V4)
    parser.add_argument("--mode", choices=["official", "smoke"], default="official")
    parser.add_argument("--horizons", default="1,3,14")
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--run-id", default=time.strftime("cls_%Y%m%d_%H%M%S"))
    parser.add_argument("--allow-env-drift", action="store_true")
    parser.add_argument("--lineage", type=Path, default=None)
    parser.add_argument("--code-root", type=Path, default=PKG_DIR)
    parser.add_argument("--journal-root", type=Path, default=None)
    args = parser.parse_args(argv)
    smoke = args.mode == "smoke"
    if not smoke and (args.regression_notebook_manifest is None or args.regression_journal_root is None):
        print("FAIL: official bat buoc --regression-notebook-manifest va --regression-journal-root (upstream phai la ban giao hoi quy da ky, xac minh ca journal).", file=sys.stderr)
        return 2
    try:
        reg_cfg = load_config_v4(args.reg_config)
        cfg = load_config(args.config, reg_cfg=None if smoke else reg_cfg)
        if smoke:
            cfg = _smoke_cfg(cfg, reg_cfg, args.regression_run_dir)
        run_id = validate_run_id(args.run_id)
        if smoke != run_id.startswith("smoke_"):
            raise ArgumentError("run-id 'smoke_*' danh rieng cho --mode smoke (va nguoc lai)")
        horizons = sorted(parse_selection(args.horizons, name="horizons", allowed=(1, 3, 14), default=[1, 3, 14], cast=int))
    except (ArgumentError, ConfigError, ValueError, OSError) as exc:
        print(f"FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    try:
        meta = verify_dataset(args.dataset_dir)
        pinned = reg_cfg["dataset_pin"]
        if smoke:
            if meta["dataset_name"] == pinned["dataset_version"]:
                raise DatasetVerificationError("--mode smoke KHONG duoc chay tren dataset official da ghim")
        else:
            check_dataset_pin(meta, reg_cfg)
            verify_dataset_tree(args.dataset_dir, expected_output_checksums_sha256=pinned["output_checksums_sha256"], expected_file_count=int(pinned["file_count"]))
        verify_samples_header(args.dataset_dir / "samples.parquet", meta)
        dictionary = read_dictionary(args.dataset_dir)
        features = select_features(dictionary)
    except (DatasetVerificationError, ProvenanceError, DatasetTreeError, OSError, ValueError) as exc:
        print(f"FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3
    lineage_info = None
    if not smoke or args.lineage is not None:
        if args.lineage is None:
            print("FAIL: --lineage bat buoc o mode official", file=sys.stderr)
            return 3
        try:
            lineage_info = verify_lineage(json.loads(args.lineage.read_text(encoding="utf-8")), code_root=args.code_root, expect_family=FAMILY,
                                          expect_config_sha256=cfg["config_sha256"] if not smoke else None, check_loaded_modules=True)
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
    if not smoke and args.journal_root is None:
        print("FAIL: --journal-root bat buoc o mode official (journal ben vung chong cham test lan hai).", file=sys.stderr)
        return 2
    journal = None
    if args.journal_root is not None:
        identity = make_identity(mode=args.mode, config_sha256=cfg["config_sha256"], dataset_name=meta["dataset_name"], dataset_content_sha256=meta["samples_content_sha256"],
                                 lineage_aggregate_sha256=(lineage_info or {}).get("aggregate_sha256"), family=FAMILY)
        try:
            journal = Journal(args.journal_root, identity)
        except (JournalError, OSError) as exc:
            print(f"FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 2
    try:                                                                                 # panel upstream: CAU TRUC mot lan; hong => panel khong dung duoc (khong dung run)
        structure = verify_run_structure(args.regression_run_dir, notebook_manifest=args.regression_notebook_manifest, journal_root=args.regression_journal_root)
    except (RunVerificationError, OSError):
        structure = None
    panels = {h: (open_panel(args.regression_run_dir, h, cfg, structure=structure, notebook_manifest=args.regression_notebook_manifest, dataset_meta=meta) if structure is not None
                  else open_panel(args.regression_run_dir / "__missing__", h, cfg)) for h in horizons}
    if journal is not None:                                                              # tien kiem audit TRUOC khi train/tao thu muc run (nhan da mo o identity khac hoac chua hoan tat)
        try:
            for h in horizons:
                guard_other_identities(args.journal_root, journal.identity, h)
                if check_pin(journal, h, panels[h].pin) == "outcomes_opened":
                    raise AuditRequired(f"h{h}: journal ghi nhan nhan TEST da duoc mo nhung chua hoan tat")
        except AuditRequired as exc:
            print(f"AUDIT: {exc}. KHONG chay lai de cham test.", file=sys.stderr)
            return 5
    base = {"protocol": cfg["protocol"], "mode": args.mode, "smoke": smoke, "config_sha256": cfg["config_sha256"], "environment_status": env_status["status"],
            "environment_fingerprint": env_status["fingerprint"], "lineage": lineage_info, "dataset": {k: v for k, v in meta.items() if k != "verified_file_sha256"}, "horizons_requested": horizons,
            "upstream": {h: {"pin_sha256": p.pin_sha256, "usable": p.usable, "reason": p.reason, "contract_complete": p.contract_complete} for h, p in panels.items()},
            "journal": ({"identity": journal.identity, "identity_sha256": journal.identity_sha256, "dir_name": identity_sha256_of(journal.identity)[:20]} if journal is not None else None)}
    transaction = RunTransaction(dataset_root, run_id, base, horizons)
    try:
        out_dir = transaction.start()
    except RunExistsError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2
    bad = False
    donor = None
    try:
        resolved = environment_manifest(out_dir / "environment_resolved.txt")
        (out_dir / "LINEAGE.json").write_text(json.dumps(lineage_info, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        for h in horizons:
            panel = panels[h]
            if journal is not None:
                guard_other_identities(args.journal_root, journal.identity, h)             # nhan da mo o identity khac (doi code/config) => AuditRequired TRUOC train/mo nhan
            state = check_pin(journal, h, panel.pin) if journal is not None else "none"
            if state == "done":
                report = journal.restore(h, out_dir)
                print(f"h{h}: khoi phuc tu journal (khong cham lai) status={report.get('status')}", flush=True)
                transaction.record_horizon({"horizon": h, "status": report.get("status"), "restored": True})
                bad = bad or report.get("status") != "ok"
            elif state == "outcomes_opened":
                raise AuditRequired(f"h{h}: journal ghi nhan nhan TEST da duoc mo nhung chua hoan tat")
            else:
                access = SplitAccess(ClsLazyHorizonData(args.dataset_dir / "samples.parquet", h, reg_cfg))
                hook = (lambda hh=h: (guard_other_identities(args.journal_root, journal.identity, hh), journal.open_outcomes(out_dir, hh))) if journal is not None else None      # kiem lai ngay truoc marker (sibling co the xuat hien SAU tien kiem)
                report = run_horizon_cls(access, features, h, cfg, panel, out_dir, dictionary=dictionary, donor=donor if h == 14 else None, before_outcomes=hook)
                if journal is not None and journal.state(h) == "outcomes_opened":
                    if report.get("status") == "ok" and (report.get("test") or {}).get("opened") is True:
                        journal.complete(out_dir, h)                                       # CHINH lan chay nay da cham thanh cong horizon: danh dau DONE (khong cham lai)
                    else:                                                                  # marker da ghi nhung khong cham duoc: giu `outcomes_opened` (khong lap done)
                        raise AuditRequired(f"h{h}: marker outcomes_opened da ghi nhung horizon khong cham thanh cong trong lan chay nay (status={report.get('status')}); can audit")
                print(f"h{h}: status={report['status']} claim={(report.get('claims') or {}).get('claim_level')} panel={(report.get('validation') or {}).get('panel', {}).get('state')}", flush=True)
                transaction.record_horizon({"horizon": h, "status": report["status"], "claim_level": (report.get("claims") or {}).get("claim_level"), "contract_complete": report.get("contract_complete")})
                bad = bad or report["status"] != "ok"
            if h == 3 and report.get("donor"):                                           # donor tu TUNE-LOCK h3 (TRAIN/OOF), ke ca khi h3 duoc khoi phuc tu journal
                donor = {**report["donor"], "source_horizon": 3, "source_tune_lock_sha256": (report.get("locks") or {}).get("tune_lock")}
        final = transaction.commit()
        print(f"ket qua: {final}\nenvironment_sha256 {resolved['environment_sha256']}", flush=True)
    except AuditRequired as exc:
        failed = transaction.fail(f"AuditRequired: {exc}")
        print(f"AUDIT: {exc}; giu bang chung o {failed}. KHONG chay lai de cham test.", file=sys.stderr)
        return 5
    except BaseException as exc:  # noqa: BLE001
        failed = transaction.fail(f"{type(exc).__name__}: {exc}")
        print(f"FAIL: run loi giua chung ({type(exc).__name__}: {exc}); giu bang chung o {failed}", file=sys.stderr)
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        return 1
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
