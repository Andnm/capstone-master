"""Preflight du lieu that (CHI DOC, KHONG fit, KHONG doc nhan test): kiem pin dataset, so hang, kich thuoc ma tran tinh, cua so, ke hoach fold, ID duy nhat.

Chay (tu `ml/deep_learning/v1`): python -B scripts/preflight_real_data.py --datasets-root D:/MSE/CAPSTONE/outputs/datasets [--out bao_cao.json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

V1_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(V1_DIR))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--datasets-root", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--config", default=None)
    args = ap.parse_args()
    from dl_training import codeid, reader, upstream_sync
    from dl_training.config import candidate_table, load_config
    from dl_training.data import prepare_horizon
    from dl_training.pipeline import fold_plan

    cfg = load_config(args.config)
    report = {"config_sha256": cfg["config_sha256"], "runtime_code_sha256": codeid.runtime_code_sha256(), "upstream_problems": upstream_sync.verify_packaged(), "horizons": {},
              "n_candidates": len(candidate_table(cfg))}
    for h in (1, 3):
        hd = prepare_horizon(cfg, h, args.datasets_root)
        folds = fold_plan(hd, cfg)
        report["horizons"][str(h)] = {"n_train": hd.audit["n_train"], "n_validation": hd.audit["n_validation"], "n_validation_primary": hd.audit["n_validation_primary"],
                                      "static_dim": len(hd.parts.names), "lineage_sha256": hd.lineage["sha256"], "windows": hd.audit["windows"], "pins": hd.audit["pins"],
                                      "folds": [{"fold": f.fold, "n_fit": int(len(f.fit_idx)), "n_score": int(len(f.score_idx)), "n_primary": int(f.primary.sum())} for f in folds],
                                      "static_diagnostics": hd.audit["static_diagnostics"]}
    report["reader_audit"] = reader.AUDIT
    report["test_rows_materialized"] = int(sum(a["test_rows_materialized"] for a in reader.AUDIT))
    text = json.dumps(report, ensure_ascii=False, indent=2, default=str)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text if not args.out else f"da ghi {args.out}; test_rows_materialized={report['test_rows_materialized']}; upstream_problems={report['upstream_problems']}")
    return 0 if not report["upstream_problems"] and report["test_rows_materialized"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
