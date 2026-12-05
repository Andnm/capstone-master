"""Chay preview_x1: fit lai mo hinh h14 FIXED cua luot official, qua cong replay roi xuat bundle; so them XGBoost absolute error tren validation h14.

    python run_preview_x1.py --dataset-dir <ds_20261201_off2> --upstream-run <Regression/run_1> --preflight-only
    python run_preview_x1.py --dataset-dir ... --upstream-run ... --out-dir <moi> --lineage <pkg/preview_lineage.json> --code-root <pkg>

`--preflight-only` chi kiem ghim (dataset, luot upstream, khoa validation) — khong fit.
Ma thoat: 0 xong (ke ca khi replay truot); 1 loi khi chay; 2 tham so; 3 dataset/upstream/lineage khong khop; 4 moi truong lech ghim.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
if (HERE.parents[1] / "reg_v4").is_dir():                       # trong goi: pkg/scripts/
    sys.path.insert(0, str(HERE.parents[1]))
else:                                                           # trong repo: ml/preview/v1/scripts/
    _ML = HERE.parents[3]
    for _p in (_ML / "shared", _ML / "regression", _ML / "regression" / "v4", _ML / "diagnostics" / "v1", HERE.parents[1]):
        sys.path.insert(0, str(_p))

import pandas as pd  # noqa: E402

from diag_d1.upstream import UpstreamError, sha256_file  # noqa: E402
from preview_x1 import pins  # noqa: E402
from preview_x1.runner import run_preview  # noqa: E402
from preview_x1.upstream14 import FixedUpstream  # noqa: E402
from reg_v4.contract import check_dataset_pin, load_config_v4  # noqa: E402
from reg_v4.data import verify_samples_header  # noqa: E402
from reg_v4.dataset_check import DatasetTreeError, verify_dataset_tree  # noqa: E402
from reg_v4.lineage import LineageError, verify_lineage  # noqa: E402
from reg_v4.locks import KEY_COLUMNS, row_key_hash  # noqa: E402
from training.provenance import DatasetVerificationError, ProvenanceError, verify_dataset  # noqa: E402
from training.schema import read_dictionary, select_features  # noqa: E402
from training.v3_runtime import EnvironmentDriftError, check_environment  # noqa: E402


def preflight(args: argparse.Namespace) -> dict:
    cfg = load_config_v4()
    if cfg["config_sha256"] != pins.CONFIG_SHA256:
        raise DatasetVerificationError(f"config_sha256 {cfg['config_sha256'][:16]}… khac ghim cua luot d4")
    delivery = None
    if args.lineage is not None:
        lineage = json.loads(args.lineage.read_text(encoding="utf-8"))
        info = verify_lineage(lineage, code_root=args.code_root, expect_family=pins.FAMILY, expect_config_sha256=cfg["config_sha256"], check_loaded_modules=True)
        delivery = {"delivery_id": info["delivery_id"], "lineage_aggregate_sha256": info["aggregate_sha256"], "n_files": info["n_files"]}
    meta = verify_dataset(args.dataset_dir)
    check_dataset_pin(meta, cfg)
    verify_dataset_tree(args.dataset_dir, expected_output_checksums_sha256=cfg["dataset_pin"]["output_checksums_sha256"], expected_file_count=int(cfg["dataset_pin"]["file_count"]))
    samples = args.dataset_dir / "samples.parquet"
    if sha256_file(samples) != pins.SAMPLES_FILE_SHA256:
        raise DatasetVerificationError("samples.parquet khac SHA da ghim")
    verify_samples_header(samples, meta)
    features = list(select_features(read_dictionary(args.dataset_dir)))
    upstream = FixedUpstream(args.upstream_run)
    up = upstream.fixed_horizon(cfg)
    if up["features"] != features:
        raise UpstreamError("feature cua dataset khac luot upstream")
    keys = pd.read_parquet(up["sealed"][pins.SEALED_ROLES[0]], columns=list(KEY_COLUMNS))
    if len(keys) != int(up["receipt"]["n_rows"]) or row_key_hash(keys) != up["receipt"]["row_keys_sha256"]:
        raise UpstreamError("khoa validation niem phong khong trung receipt")
    try:                                                              # phan so sanh: khong lay duoc donor thi van xuat duoc mo hinh chinh
        donor = upstream.xgb_donor(cfg)
        comparison = {"donor": donor["model"], "params": donor["params"]}
    except (UpstreamError, OSError, ValueError, KeyError) as exc:
        comparison = {"error": f"{type(exc).__name__}: {exc}"}
    report = {"config_sha256": cfg["config_sha256"], "delivery": delivery, "dataset": meta["dataset_name"], "n_features": len(features), "horizon": pins.HORIZON,
              "model": up["model"]["model"], "params": up["model"]["params"], "train_rows": up["train_rows"], "validation_rows": int(len(keys)),
              "comparison": comparison, "upstream_files_verified": len(upstream.verified)}
    return {"cfg": cfg, "delivery": delivery, "features": features, "upstream": upstream, "samples": samples, "report": report,
            "dataset": {"dataset_name": meta["dataset_name"], "samples_file_sha256": pins.SAMPLES_FILE_SHA256, "samples_content_sha256": meta["samples_content_sha256"]}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dataset-dir", required=True, type=Path)
    parser.add_argument("--upstream-run", required=True, type=Path)
    parser.add_argument("--out-dir", type=Path)
    parser.add_argument("--lineage", type=Path)
    parser.add_argument("--code-root", type=Path)
    parser.add_argument("--read-marker-dir", type=Path, help="noi ghi them mot ban dau moc truoc khi mo nhan validation (ngoai thu muc ket qua)")
    parser.add_argument("--preflight-only", action="store_true")
    args = parser.parse_args(argv)
    if not args.preflight_only and (args.out_dir is None or args.lineage is None or args.code_root is None):
        print("FAIL: chay that can --out-dir, --lineage, --code-root", file=sys.stderr)
        return 2
    if args.lineage is not None and args.code_root is None:
        print("FAIL: --lineage can --code-root", file=sys.stderr)
        return 2
    if args.out_dir is not None and args.out_dir.exists():
        print(f"FAIL: thu muc ket qua da ton tai: {args.out_dir}", file=sys.stderr)
        return 2
    try:
        state = preflight(args)
    except (DatasetVerificationError, ProvenanceError, DatasetTreeError, UpstreamError, LineageError, OSError, ValueError, KeyError) as exc:
        print(f"FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3
    if args.preflight_only:
        print(json.dumps(state["report"], ensure_ascii=False, indent=2))
        print("PREFLIGHT pass")
        return 0
    try:
        environment = check_environment(state["cfg"], allow_drift=False)
    except EnvironmentDriftError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 4
    print(json.dumps(state["report"], ensure_ascii=False, indent=2), flush=True)
    try:
        manifest = run_preview(samples_path=state["samples"], upstream=state["upstream"], cfg=state["cfg"], features=state["features"], out_dir=args.out_dir,
                               delivery=state["delivery"], environment=environment, dataset=state["dataset"], read_marker_dir=args.read_marker_dir,
                               log=lambda s: print(s, flush=True))
    except Exception as exc:  # noqa: BLE001 - run_preview da luu thu muc .failed
        print(f"FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print("PREVIEW_STATUS " + json.dumps({"state": manifest["state"], "gates": {k: v["pass"] for k, v in manifest["replay"]["gates"].items()},
                                          "reload": (manifest["replay"]["reload"] or {}).get("pass"), "comparison": manifest["comparison"]["status"],
                                          "grants": manifest["grants"]}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
