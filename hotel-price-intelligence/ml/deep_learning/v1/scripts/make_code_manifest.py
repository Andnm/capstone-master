"""Sinh CODE_MANIFEST (khoa ma sau viet code): bam raw + LF tung tep trong v1 (tru __pycache__), runtime_code_sha256, UPSTREAM manifest, so test. Khong ghi de tep dich da ton tai.

Chay: python -B scripts/make_code_manifest.py --out <tep .json moi> [--protocol <DL_PROTOCOL_v1.md>] [--input-manifest <INPUT_MANIFEST_v1.json>] [--tests-passed N --tests-skipped M]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

V1_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(V1_DIR))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--protocol", default=None)
    ap.add_argument("--input-manifest", default=None)
    ap.add_argument("--tests-passed", type=int, default=None)
    ap.add_argument("--tests-skipped", type=int, default=None)
    args = ap.parse_args()
    out = Path(args.out)
    if out.exists():
        print(f"{out} da ton tai (khong ghi de)", file=sys.stderr)
        return 4
    from dl_training import codeid, upstream_sync
    from dl_training.common import utc_now

    files = {}
    for p in sorted(V1_DIR.rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts or p.suffix == ".pyc":
            continue
        raw = p.read_bytes()
        files[str(p.relative_to(V1_DIR)).replace("\\", "/")] = {"sha256_raw": _sha(raw), "sha256_lf": _sha(raw.replace(b"\r\n", b"\n")), "bytes": len(raw)}
    body = {"manifest_version": 1, "created_at_utc": utc_now(), "root": "hotel-price-intelligence/ml/deep_learning/v1", "n_files": len(files), "files": files,
            "runtime_code_sha256": codeid.runtime_code_sha256(), "runtime_files": codeid.runtime_code_listing(), "upstream_manifest_sha256_lf": upstream_sync.manifest_sha256(),
            "upstream_problems_packaged": upstream_sync.verify_packaged(), "upstream_problems_dev": upstream_sync.verify_dev_sources(), "tests": {"passed": args.tests_passed, "skipped": args.tests_skipped}}
    for key, path in (("protocol", args.protocol), ("input_manifest", args.input_manifest)):
        if path:
            raw = Path(path).read_bytes()
            body[key] = {"path": str(path), "sha256": _sha(raw), "bytes": len(raw)}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(body, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    print(f"da ghi {out}; n_files={len(files)}; runtime_code_sha256={body['runtime_code_sha256']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
