"""Xuat baseline snapshot (doi chung dong bang) tu frozen predictions cua regression: validation co y_true, test KHONG co y_true; Arrow filter + projection (khong read-all roi drop).

Chay: python -B scripts/export_baseline_snapshot.py --frozen-root D:/MSE/CAPSTONE/hotel-price-intelligence/ml/regression/models/train_v3_nf --out-root <thu muc dich>/baseline_snapshot
Ghi `<out-root>/h1/` va `<out-root>/h3/` (khong ghi de neu da co tep).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

V1_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(V1_DIR))

FROZEN = {"1": "ds_20261010_nf1/run_20261010_152240/h1_predictions_v3.parquet", "3": "ds_20261010_nf3/run_20261010_152421/h3_predictions_v3.parquet"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--frozen-root", required=True)
    ap.add_argument("--out-root", required=True)
    ap.add_argument("--config", default=None)
    args = ap.parse_args()
    from dl_training import baseline as bl
    from dl_training.config import horizon_pin, load_config

    cfg = load_config(args.config)
    out = {}
    for h, rel in FROZEN.items():
        dest = Path(args.out_root) / f"h{h}"
        if dest.exists() and any(dest.iterdir()):
            print(f"{dest} da co du lieu (khong ghi de)", file=sys.stderr)
            return 4
        pin = horizon_pin(cfg, int(h))
        out[h] = bl.export_baseline_snapshot(Path(args.frozen_root) / rel, dest, pin["frozen"], horizon=int(h), expected_sha256=pin["frozen"]["predictions_sha256"])
    print(json.dumps({h: {"validation_rows": m["validation"]["rows"], "test_rows": m["test"]["rows"], "test_has_y_true": m["test"]["has_y_true"]} for h, m in out.items()}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
