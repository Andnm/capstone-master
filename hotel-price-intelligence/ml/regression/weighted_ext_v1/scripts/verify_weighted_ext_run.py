"""Xac minh doc lap mot run weighted_ext_v1 (khong doc dataset/nhan).

    python verify_weighted_ext_run.py --run-dir <.../ds_20261201_off2/wx_run_1> [--journal-root <.../Weighted/_journal>]   (thoat 0 = dat)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parents[1]
for _cand in (PKG_DIR, PKG_DIR.parent / "v4", PKG_DIR.parent / "weighted_v2", PKG_DIR.parent, PKG_DIR.parent.parent / "shared"):
    if _cand.is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

from wx_v1.verify_run import WeightedExtVerificationError, verify_weighted_ext_run  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--journal-root", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        summary = verify_weighted_ext_run(args.run_dir, journal_root=args.journal_root)
    except WeightedExtVerificationError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
