"""Chay Phase D (chan doan sau official) tren TRAIN/validation.

    python run_phase_d.py --dataset-dir <ds_20261201_off2> --upstream-run <Regression/run_1> [--research-run <Regression/run_1_h7>] --preflight-only
    python run_phase_d.py --dataset-dir ... --upstream-run ... [--research-run ...] --out-dir <moi> --lineage <pkg/diag_lineage.json> --code-root <pkg>

`--research-run` la tuy chon: thieu hoac khong khop ghim thi nhanh h7 ghi `not_evaluated`, loi h1/h3 van chay.

`--preflight-only` chi kiem ghim (dataset, luot upstream, khoa validation theo cot cau truc) — khong fit, khong doc nhan.
Ma thoat: 0 xong; 1 loi khi chay; 2 tham so; 3 dataset/upstream/lineage khong khop; 4 moi truong lech ghim.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
if (HERE.parents[1] / "reg_v4").is_dir():                       # trong goi: pkg/scripts/
    sys.path.insert(0, str(HERE.parents[1]))
else:                                                           # trong repo: ml/diagnostics/v1/scripts/
    _ML = HERE.parents[3]
    for _p in (_ML / "shared", _ML / "regression", _ML / "regression" / "v4", HERE.parents[1]):
        sys.path.insert(0, str(_p))

import pandas as pd  # noqa: E402

from diag_d1 import pins  # noqa: E402
from diag_d1.runner import run_phase_d  # noqa: E402
from diag_d1.upstream import Upstream, UpstreamError, sha256_file  # noqa: E402
from reg_v4.contract import check_dataset_pin, load_config_v4  # noqa: E402
from reg_v4.data import verify_samples_header  # noqa: E402
from reg_v4.dataset_check import DatasetTreeError, verify_dataset_tree  # noqa: E402
from reg_v4.lineage import LineageError, verify_lineage  # noqa: E402
from reg_v4.locks import KEY_COLUMNS, row_key_hash  # noqa: E402
from training.provenance import DatasetVerificationError, ProvenanceError, verify_dataset  # noqa: E402
from training.schema import read_dictionary, select_features  # noqa: E402
from training.v3_contract import stable_sort  # noqa: E402
from training.v3_runtime import EnvironmentDriftError, check_environment  # noqa: E402


def structural_validation_keys(samples_path: Path, horizon: int) -> pd.DataFrame:
    """Khoa validation primary dung tu cot cau truc (co label_usable, current_price > 0, hotel da thay o train); khong doc gia dich."""
    usable_column = f"label_usable_h{horizon}"
    columns = list(dict.fromkeys(list(KEY_COLUMNS) + ["split", "current_price", usable_column]))
    frame = pd.read_parquet(samples_path, columns=columns, filters=[("split", "in", ["train", "validation"])])
    usable = frame[frame[usable_column].fillna(False).astype(bool) & (frame["current_price"] > 0)]
    hotels = set(usable.loc[usable["split"] == "train", "hotel_id"])
    validation = usable[(usable["split"] == "validation") & usable["hotel_id"].isin(hotels)]
    return stable_sort(validation)[list(KEY_COLUMNS)].reset_index(drop=True)


def check_horizon_inputs(upstream: Upstream, h: int, cfg, features: list, samples: Path) -> dict:
    up = upstream.horizon(h, cfg)
    if up["features"] != list(features):
        raise UpstreamError(f"h{h}: feature cua dataset khac luot upstream")
    keys = structural_validation_keys(samples, h)
    if len(keys) != int(up["receipt"]["n_rows"]) or row_key_hash(keys) != up["receipt"]["row_keys_sha256"]:
        raise UpstreamError(f"h{h}: quan the validation cau truc ({len(keys)}) khong trung receipt ({up['receipt']['n_rows']})")
    return {"validation_rows": int(len(keys)), "keys_match_receipt": True, "models": {role: m["model"] for role, m in up["models"].items()}}


def preflight_research(run_dir: Path | None, cfg, features: list, samples: Path) -> tuple[Upstream | None, str, dict]:
    """(upstream | None, ly do bo qua, bao cao). Nhanh nghien cuu khong bao gio lam preflight cua loi truot."""
    if run_dir is None:
        note = "khong cap --research-run"
        return None, note, {"status": "not_evaluated", "reason": note}
    try:
        candidate = Upstream(run_dir, expected=pins.UPSTREAM_RESEARCH, mode=pins.RESEARCH_MODE)
        horizons = {str(h): check_horizon_inputs(candidate, h, cfg, features, samples) for h in pins.RESEARCH_HORIZONS}
    except (UpstreamError, OSError, ValueError, KeyError) as exc:
        note = f"preflight: {type(exc).__name__}: {exc}"[:500]
        return None, note, {"status": "not_evaluated", "reason": note}
    return candidate, "", {"status": "ready", "horizons": horizons, "upstream_files_verified": len(candidate.verified)}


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
    features = select_features(read_dictionary(args.dataset_dir))
    upstream = Upstream(args.upstream_run)
    populations = {str(h): check_horizon_inputs(upstream, h, cfg, list(features), samples) for h in pins.HORIZONS}
    research_upstream, research_note, research_report = preflight_research(args.research_run, cfg, list(features), samples)
    return {"cfg": cfg, "delivery": delivery, "features": list(features), "upstream": upstream, "samples": samples,
            "research_upstream": research_upstream, "research_note": research_note,
            "dataset": {"dataset_name": meta["dataset_name"], "samples_file_sha256": pins.SAMPLES_FILE_SHA256, "samples_content_sha256": meta["samples_content_sha256"]},
            "report": {"config_sha256": cfg["config_sha256"], "delivery": delivery, "dataset": meta["dataset_name"], "n_features": len(features), "horizons": populations,
                       "upstream_files_verified": len(upstream.verified), "research": research_report}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dataset-dir", required=True, type=Path)
    parser.add_argument("--upstream-run", required=True, type=Path)
    parser.add_argument("--research-run", type=Path)
    parser.add_argument("--out-dir", type=Path)
    parser.add_argument("--lineage", type=Path)
    parser.add_argument("--code-root", type=Path)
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
        manifest = run_phase_d(samples_path=state["samples"], upstream=state["upstream"], cfg=state["cfg"], features=state["features"], out_dir=args.out_dir,
                               research_upstream=state["research_upstream"], research_note=state["research_note"],
                               delivery=state["delivery"], environment=environment, dataset=state["dataset"], log=lambda s: print(s, flush=True))
    except Exception as exc:  # noqa: BLE001 - run_phase_d da luu thu muc .failed
        print(f"FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    status = {h: {k: v["status"] for k, v in item["steps"].items()} for h, item in manifest["horizons"].items()}
    gates = {h: {r: g["pass"] for r, g in item["replay"].items()} for h, item in manifest["horizons"].items()}
    grants = {h: item["grants"] for h, item in manifest["horizons"].items()}
    research = {h: {"status": item["status"], "grants": item.get("grants")} for h, item in manifest["research"].items()}
    print("PHASE_D_STATUS " + json.dumps({"state": manifest["state"], "replay_pass": gates, "steps": status, "grants": grants, "research": research},
                                         ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
