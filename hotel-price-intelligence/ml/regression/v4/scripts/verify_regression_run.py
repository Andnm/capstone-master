"""Xac minh doc lap mot run hoi quy v4 (sau Colab hoac sau khi tai ve) — khong doc dataset/nhan.

    python verify_regression_run.py --run-dir <.../ds_20261201_off2/run_1> [--notebook-manifest NOTEBOOK_MANIFEST.json] [--journal-root <.../_journal> | --journal-dir <.../_journal/<identity>>]

Ma thoat: 0 dat (in tom tat), 1 khong dat (in tung van de). Cac ho sau (weighted/classification/DL) goi cung ham de kiem artifact thuong nguon truoc khi dung.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

V4_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(V4_DIR))
if not (V4_DIR / "training").is_dir():
    sys.path.insert(0, str(V4_DIR.parent))
    if (V4_DIR.parent.parent / "shared").is_dir():
        sys.path.insert(0, str(V4_DIR.parent.parent / "shared"))

from reg_v4.verify_run import RunVerificationError, verify_regression_run, verify_run_structure  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--notebook-manifest", type=Path, default=None)
    parser.add_argument("--journal-dir", type=Path, default=None, help="thu muc journal cu the (phai dung ten identity cua run)")
    parser.add_argument("--journal-root", type=Path, default=None, help="goc journal (vd MyDrive/CAPSTONE/Regression/_journal): duong dan journal tinh tu identity cua run, KHONG tao/ghi gi")
    parser.add_argument("--structure-only", action="store_true", help="chi kiem cau truc (SHA byte), KHONG doc noi dung Parquet du doan")
    args = parser.parse_args(argv)
    if args.journal_dir is not None and args.journal_root is not None:
        parser.error("chi dung MOT trong --journal-dir / --journal-root")
    try:
        fn = verify_run_structure if args.structure_only else verify_regression_run
        summary = fn(args.run_dir, notebook_manifest=args.notebook_manifest, journal_dir=args.journal_dir, journal_root=args.journal_root)
    except RunVerificationError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
