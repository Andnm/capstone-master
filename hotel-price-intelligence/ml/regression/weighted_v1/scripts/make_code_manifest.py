"""Sinh CODE_MANIFEST.json (SHA-256 day du cho toan bo ma weighted_v1/, khong __pycache__/results/models). Ghi MOT tep moi (mode x); khong ghi de.

    C:\\Users\\ADMIN\\anaconda3\\python.exe -B hotel-price-intelligence/ml/regression/weighted_v1/scripts/make_code_manifest.py --out <duong dan tep moi>
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

WV1 = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WV1))

from wl_training.provenance import build_code_manifest  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    manifest = build_code_manifest(WV1)
    with open(args.out, "x", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=1, sort_keys=True)
    print(f"wrote {args.out}: {len(manifest['files'])} files, code_sha256={manifest['code_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
