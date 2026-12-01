"""weighted_v2 (WL-PROTO-v5): HGB-L1 trong so su kien, h1/h3 CV (h14 `not_evaluated`), tren dataset official + run hoi quy v4 da xac minh.

    python run_weighted_v2.py --dataset-dir <ds_20261201_off2> --regression-run-dir <.../Regression/run_1> --mode official --run-id wl_run_1 --lineage lineage.json --journal-root <Drive/_journal>

Thu tu: xac minh dataset + lineage + moi truong -> upstream CAU TRUC (khong doc Parquet) -> tung horizon: [journal: check pin upstream -> restore/AuditRequired/chay] -> TRAIN -> TUNE-LOCK -> validation
(noi dung hgb_pure sau TUNE-LOCK) -> EVAL-LOCK -> [chi C1/C2] TEST. Ma thoat: 0 ok, 1 loi luc chay, 2 tham so/run ton tai/journal, 3 dataset/lineage/upstream, 4 moi truong lech, 5 can audit (journal).
Moi horizon failed/FAILED_REPRODUCIBILITY => ma thoat 1 (bao cao van duoc giu). `smoke`: dataset KHAC dataset official ghim; run-id `smoke_*`; khong phai ket qua.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PKG_DIR))
for _cand in (PKG_DIR, PKG_DIR.parent / "v4", PKG_DIR.parent, PKG_DIR.parent.parent / "shared"):             # goi Colab phang: moi thu o PKG_DIR; repo: v4 + regression + shared
    if _cand.is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

from family_common.upstream_pin import check_pin, guard_other_identities  # noqa: E402
from training.config import ConfigError, _with_hash  # noqa: E402
from training.provenance import DatasetVerificationError, ProvenanceError, environment_manifest, verify_dataset  # noqa: E402
from training.run_transaction import ArgumentError, RunExistsError, RunTransaction, parse_selection, validate_run_id  # noqa: E402
from training.schema import read_dictionary, select_features  # noqa: E402
from training.v3_runtime import EnvironmentDriftError, check_environment  # noqa: E402

from reg_v4.contract import DEFAULT_CONFIG_V4, check_dataset_pin, load_config_v4  # noqa: E402
from reg_v4.data import LazyHorizonData, verify_samples_header  # noqa: E402
from reg_v4.dataset_check import DatasetTreeError, verify_dataset_tree  # noqa: E402
from reg_v4.journal import AuditRequired, Journal, JournalError, identity_sha256_of, make_identity  # noqa: E402
from reg_v4.lineage import LineageError, verify_lineage  # noqa: E402
from reg_v4.locks import SplitAccess  # noqa: E402
from reg_v4.verify_run import RunVerificationError, verify_run_structure  # noqa: E402
from wl_v2.common import FAMILY, WLInvalidInput  # noqa: E402
from wl_v2.config import DEFAULT_CONFIG, load_config  # noqa: E402
from wl_v2.runner import run_horizon_wl  # noqa: E402
from wl_v2.upstream import UpstreamError, open_upstream  # noqa: E402

DEFAULT_OUTPUT_ROOT = PKG_DIR / "models"


def _smoke_cfg(cfg: dict, reg_cfg: dict, run_dir: Path) -> dict:
    """Smoke: upstream smoke + cau hinh CV cua hoi quy (khong oracle). Khong dung cho official."""
    manifest = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    cfg = json.loads(json.dumps(cfg))
    cfg["upstream"].update(mode="smoke", config_sha256=manifest["config_sha256"])
    cfg["upstream"].pop("notebook_manifest_sha256", None)                               # smoke: khong co ban giao da ky (official bat buoc)
    cfg["upstream"].pop("lineage_aggregate_sha256", None)
    cfg["cv"] = {"min_train_days": reg_cfg["cv"]["min_train_days"], "n_splits": {str(k): v for k, v in reg_cfg["cv"]["n_splits"].items()}}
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
    parser.add_argument("--horizons", default="1,3")
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--run-id", default=time.strftime("wl_%Y%m%d_%H%M%S"))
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
        horizons = parse_selection(args.horizons, name="horizons", allowed=(1, 3), default=[1, 3], cast=int)
    except (ArgumentError, ConfigError, ValueError, OSError, WLInvalidInput) as exc:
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
        features = select_features(read_dictionary(args.dataset_dir))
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
    try:                                                                                 # upstream: CAU TRUC mot lan (khong doc Parquet du doan)
        structure = verify_run_structure(args.regression_run_dir, notebook_manifest=args.regression_notebook_manifest, journal_root=args.regression_journal_root)
        ups = {h: open_upstream(args.regression_run_dir, h, cfg, features, structure=structure, notebook_manifest=args.regression_notebook_manifest, dataset_meta=meta) for h in horizons}
    except (UpstreamError, RunVerificationError, OSError) as exc:
        print(f"FAIL: upstream: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3
    if journal is not None:                                                              # tien kiem audit TRUOC khi train/tao thu muc run (nhan da mo o identity khac hoac chua hoan tat)
        try:
            for h in horizons:
                guard_other_identities(args.journal_root, journal.identity, h)
                if check_pin(journal, h, ups[h].pin) == "outcomes_opened":
                    raise AuditRequired(f"h{h}: journal ghi nhan nhan TEST da duoc mo nhung chua hoan tat")
        except AuditRequired as exc:
            print(f"AUDIT: {exc}. KHONG chay lai de cham test.", file=sys.stderr)
            return 5
    base = {"protocol": cfg["protocol"], "mode": args.mode, "smoke": smoke, "config_sha256": cfg["config_sha256"], "environment_status": env_status["status"],
            "environment_fingerprint": env_status["fingerprint"], "lineage": lineage_info, "dataset": {k: v for k, v in meta.items() if k != "verified_file_sha256"}, "horizons_requested": horizons,
            "horizons_not_evaluated": {str(h): "not_evaluated" for h in cfg["horizons"]["not_evaluated"]},
            "upstream": {h: {"pin_sha256": u.pin_sha256, "contract_complete": u.contract_complete, "run_dir_name": u.run_dir.name} for h, u in ups.items()},
            "journal": ({"identity": journal.identity, "identity_sha256": journal.identity_sha256, "dir_name": identity_sha256_of(journal.identity)[:20]} if journal is not None else None)}
    transaction = RunTransaction(dataset_root, run_id, base, horizons)
    try:
        out_dir = transaction.start()
    except RunExistsError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2
    bad = False
    try:
        resolved = environment_manifest(out_dir / "environment_resolved.txt")
        (out_dir / "LINEAGE.json").write_text(json.dumps(lineage_info, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        for h in horizons:
            up = ups[h]
            if journal is not None:
                guard_other_identities(args.journal_root, journal.identity, h)             # nhan da mo o identity khac (doi code/config) => AuditRequired TRUOC train/mo nhan
            state = check_pin(journal, h, up.pin) if journal is not None else "none"       # pin upstream so voi marker TRUOC restore/mo nhan (erratum 1)
            if state == "done":
                report = journal.restore(h, out_dir)
                print(f"h{h}: khoi phuc tu journal (khong cham lai) status={report.get('status')}", flush=True)
                transaction.record_horizon({"horizon": h, "status": report.get("status"), "restored": True})
                bad = bad or report.get("status") != "ok"
                continue
            if state == "outcomes_opened":
                raise AuditRequired(f"h{h}: journal ghi nhan nhan TEST da duoc mo nhung chua hoan tat")
            access = SplitAccess(LazyHorizonData(args.dataset_dir / "samples.parquet", h, reg_cfg))
            hook = (lambda hh=h: (guard_other_identities(args.journal_root, journal.identity, hh), journal.open_outcomes(out_dir, hh))) if journal is not None else None      # kiem lai ngay truoc marker (sibling co the xuat hien SAU tien kiem)
            report = run_horizon_wl(access, features, h, cfg, reg_cfg, up, out_dir, before_outcomes=hook)
            if journal is not None and journal.state(h) == "outcomes_opened":
                if report.get("status") == "ok" and (report.get("test") or {}).get("opened") is True:
                    journal.complete(out_dir, h)                                           # CHINH lan chay nay da cham thanh cong horizon: danh dau DONE (khong cham lai)
                else:                                                                      # marker da ghi nhung khong cham duoc: giu `outcomes_opened` (khong lap done)
                    raise AuditRequired(f"h{h}: marker outcomes_opened da ghi nhung horizon khong cham thanh cong trong lan chay nay (status={report.get('status')}); can audit")
            print(f"h{h}: status={report['status']} class={(report.get('verdict') or {}).get('class')} fits={report.get('fits_used')}", flush=True)
            transaction.record_horizon({"horizon": h, "status": report["status"], "class": (report.get("verdict") or {}).get("class"), "contract_complete": report.get("contract_complete")})
            bad = bad or report["status"] != "ok"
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
