# CLI that rebuilds full-history references for an existing warehouse batch
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.warehouse.errors import WarehouseError
from app.warehouse.rebuild_references import rebuild_full_history_references


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Rebuild full-history reference (fail-closed).")
    parser.add_argument("--database", required=True)
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--mode", required=True, choices=["full-history"])
    args = parser.parse_args()
    try:
        result = rebuild_full_history_references(args.database, args.batch_id)
    except WarehouseError as exc:
        print(f"FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
