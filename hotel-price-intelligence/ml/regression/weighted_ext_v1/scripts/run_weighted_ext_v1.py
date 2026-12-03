"""weighted_ext_v1 (WX-PROTO-v1): HGB-L1 trong so su kien cho h7 (research CV, tran C2_exploratory) va h14 (FIXED, alpha=2 dang ky truoc, tran fixed_not_tuned), tren dataset official + run hoi quy d3.

    python run_weighted_ext_v1.py --dataset-dir <ds_20261201_off2> --regression-run-dir <.../Regression/run_1> --regression-h7-run-dir <.../Regression/run_1_h7> --mode wx_official \
        --run-id wx_run_1 --lineage lineage.json --journal-root <Drive/Weighted/_journal> --regression-journal-root <Drive/Regression/_journal> --regression-notebook-manifest <...>

Thu tu: dataset + lineage + moi truong -> upstream CAU TRUC theo horizon (khong doc Parquet; thieu/hong => horizon `dependency_unverified`, 0 lan mo nhan, KHONG thay bang persistence) -> tien kiem audit
(guard xuyen identity/mode) -> tung horizon: [journal: restore/AuditRequired/chay] -> TRAIN -> TUNE-LOCK -> validation -> EVAL-LOCK -> [chi C1/C2] TEST.
Ma thoat: 0 ok, 1 co horizon failed/dependency_unverified/FAILED_REPRODUCIBILITY (bao cao van duoc giu), 2 tham so/run ton tai/journal, 3 dataset/lineage, 4 moi truong lech, 5 can audit (journal).
`smoke`: dataset KHAC dataset official ghim; run-id `smoke_*`; khong phai ket qua.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PKG_DIR))
for _cand in (PKG_DIR, PKG_DIR.parent / "v4", PKG_DIR.parent / "weighted_v2", PKG_DIR.parent, PKG_DIR.parent.parent / "shared"):    # goi Colab phang: moi thu o PKG_DIR; repo: v4 + weighted_v2 + regression + shared
    if _cand.is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

from family_common.upstream_pin import check_pin  # noqa: E402
from training.config import ConfigError  # noqa: E402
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
from reg_v4.runner import _write_json  # noqa: E402
from reg_v4.verify_run import RunVerificationError, verify_run_structure  # noqa: E402
from wl_v2.common import WLInvalidInput  # noqa: E402
from wl_v2.upstream import UpstreamError, open_upstream  # noqa: E402
from wx_v1.common import CEILING, FAMILY, HORIZONS, MODE_OFFICIAL, MODE_SMOKE, MODES, PROTOCOL_ID, DependencyUnverified  # noqa: E402
from wx_v1.config import DEFAULT_CONFIG, horizon_cfg, load_config, smoke_cfg  # noqa: E402
from wx_v1.guard_ext import guard_scope  # noqa: E402
from wx_v1.runner_ext import run_horizon_wx  # noqa: E402

DEFAULT_OUTPUT_ROOT = PKG_DIR / "models"


def _dependency_report(out_dir: Path, h: int, reason: str) -> dict:
    report = {"protocol": PROTOCOL_ID, "horizon": h, "claim_ceiling": CEILING[h], "status": "failed", "contract_complete": False,
              "verdict": {"class": "dependency_unverified", "reason": reason[:500]}, "test": {"opened": False, "reason": "dependency_unverified"},
              "claims": {"claim_ceiling": CEILING[h], "claim_ready": False, "claim_block_reasons": ["dependency_unverified"]}, "locks": {}}
    _write_json(out_dir, f"h{h}_report.json", report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dataset-dir", required=True, type=Path)
    parser.add_argument("--regression-run-dir", required=True, type=Path, help="run hoi quy official d3 (cho h14)")
    parser.add_argument("--regression-h7-run-dir", type=Path, default=None, help="run hoi quy research_h7 cua d3 (cho h7); thieu => h7 dependency_unverified")
    parser.add_argument("--regression-journal-root", type=Path, default=None)
    parser.add_argument("--regression-notebook-manifest", type=Path, default=None)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--reg-config", type=Path, default=DEFAULT_CONFIG_V4)
    parser.add_argument("--mode", choices=list(MODES), default=MODE_OFFICIAL)
    parser.add_argument("--horizons", default="7,14")
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--run-id", default=time.strftime("wx_%Y%m%d_%H%M%S"))
    parser.add_argument("--allow-env-drift", action="store_true")
    parser.add_argument("--lineage", type=Path, default=None)
    parser.add_argument("--code-root", type=Path, default=PKG_DIR)
    parser.add_argument("--journal-root", type=Path, default=None)
    args = parser.parse_args(argv)
    smoke = args.mode == MODE_SMOKE
    if not smoke and (args.regression_notebook_manifest is None or args.regression_journal_root is None):
        print("FAIL: wx_official bat buoc --regression-notebook-manifest va --regression-journal-root (upstream phai la ban giao hoi quy da ky, xac minh ca journal).", file=sys.stderr)
        return 2
    try:
        reg_cfg = load_config_v4(args.reg_config)
        cfg = load_config(args.config, reg_cfg=None if smoke else reg_cfg)
        run_id = validate_run_id(args.run_id)
        if smoke != run_id.startswith("smoke_"):
            raise ArgumentError("run-id 'smoke_*' danh rieng cho --mode smoke (va nguoc lai)")
        horizons = parse_selection(args.horizons, name="horizons", allowed=HORIZONS, default=list(HORIZONS), cast=int)
        run_dirs = {7: args.regression_h7_run_dir, 14: args.regression_run_dir}
        if smoke:
            manifests = {h: json.loads((run_dirs[h] / "run_manifest.json").read_text(encoding="utf-8")) for h in horizons if run_dirs.get(h) is not None and (run_dirs[h] / "run_manifest.json").is_file()}
            if not manifests:
                raise ArgumentError("smoke can it nhat mot run hoi quy co run_manifest.json")
            cfg = smoke_cfg(cfg, reg_cfg, manifests)
    except (ArgumentError, ConfigError, ValueError, OSError, WLInvalidInput, KeyError) as exc:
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
            print("FAIL: --lineage bat buoc o mode wx_official", file=sys.stderr)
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
        print("FAIL: --journal-root bat buoc o mode wx_official (journal ben vung chong cham test lan hai).", file=sys.stderr)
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
    # upstream: CAU TRUC mot lan moi run dir (khong doc Parquet du doan). Thieu/hong => horizon dependency_unverified (KHONG thay the, khong dung ca run).
    cfgs = {h: horizon_cfg(cfg, h) for h in horizons}
    ups, deps = {}, {}
    structures: dict[str, object] = {}
    for h in horizons:
        run = run_dirs[h]
        try:
            if run is None or not Path(run).is_dir():
                raise DependencyUnverified(f"h{h}: khong co thu muc run hoi quy upstream ({'chua truyen --regression-h7-run-dir' if run is None else run}); h7 can d3 chay voi RUN_RESEARCH_H7=True")
            key = str(Path(run).resolve())
            if key not in structures:
                structures[key] = verify_run_structure(run, notebook_manifest=args.regression_notebook_manifest, journal_root=args.regression_journal_root)
            ups[h] = open_upstream(run, h, cfgs[h], features, structure=structures[key], notebook_manifest=args.regression_notebook_manifest, dataset_meta=meta)
        except (UpstreamError, RunVerificationError, DependencyUnverified, OSError) as exc:
            deps[h] = f"{type(exc).__name__}: {exc}"
            print(f"CANH BAO: h{h} dependency_unverified: {deps[h][:300]}", file=sys.stderr)
    if journal is not None:                                                              # tien kiem audit TRUOC khi train/tao thu muc run (marker xuyen identity/mode hoac chua hoan tat)
        try:
            for h in ups:
                guard_scope(args.journal_root, journal.identity, h)
                if check_pin(journal, h, ups[h].pin) == "outcomes_opened":
                    raise AuditRequired(f"h{h}: journal ghi nhan nhan TEST da duoc mo nhung chua hoan tat")
        except AuditRequired as exc:
            print(f"AUDIT: {exc}. KHONG chay lai de cham test.", file=sys.stderr)
            return 5
    base = {"protocol": cfg["protocol"], "mode": args.mode, "smoke": smoke, "config_sha256": cfg["config_sha256"], "environment_status": env_status["status"],
            "environment_fingerprint": env_status["fingerprint"], "lineage": lineage_info, "dataset": {k: v for k, v in meta.items() if k != "verified_file_sha256"}, "horizons_requested": horizons,
            "upstream": {**{h: {"pin_sha256": u.pin_sha256, "contract_complete": u.contract_complete, "run_dir_name": u.run_dir.name} for h, u in ups.items()},
                         **{h: {"dependency_unverified": reason} for h, reason in deps.items()}},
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
            if h in deps:
                rep = _dependency_report(out_dir, h, deps[h])
                print(f"h{h}: status=failed class=dependency_unverified", flush=True)
                transaction.record_horizon({"horizon": h, "status": "failed", "class": "dependency_unverified", "contract_complete": False})
                bad = True
                continue
            up = ups[h]
            if journal is not None:
                guard_scope(args.journal_root, journal.identity, h)                        # nhan da mo o identity khac (doi code/config/mode) => AuditRequired TRUOC train/mo nhan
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
            hook = (lambda hh=h: (guard_scope(args.journal_root, journal.identity, hh), journal.open_outcomes(out_dir, hh))) if journal is not None else None      # kiem lai ngay truoc marker
            report = run_horizon_wx(access, features, h, cfgs[h], reg_cfg, up, out_dir, before_outcomes=hook)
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
