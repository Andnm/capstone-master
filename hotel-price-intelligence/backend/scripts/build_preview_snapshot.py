"""Dựng snapshot XEM THỬ mô hình cho dashboard (offline; chỉ suy luận). Snapshot chính (giữ nguyên giá) không đổi.

    python -B scripts/build_preview_snapshot.py            # ghi data/serving/preview/<previewId> + CURRENT.json
    python -B scripts/build_preview_snapshot.py --dry-run  # chạy đủ kiểm + replay + nạp thử bằng store của API (thư mục tạm), không ghi vào chỗ phục vụ
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from app.dashboard.preview_store import load_preview                        # noqa: E402
from app.dashboard.store import load_store                                  # noqa: E402
from app.ml_serving import preview                                            # noqa: E402
from app.ml_serving.registry import sha256_file                               # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=BACKEND_DIR.parent / "data" / "serving" / "v2")
    parser.add_argument("--out", type=Path, default=BACKEND_DIR.parent / "data" / "serving" / "preview")
    parser.add_argument("--registry", type=Path, default=preview.REGISTRY_PATH)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    registry = preview.load_preview_registry(args.registry)
    payload = preview.build_preview_payload(registry, preview.load_base(args.base))
    manifest = payload["manifest"]
    summary = {"previewId": manifest["previewId"], "baseSnapshotId": manifest["baseSnapshotId"], "counts": manifest["counts"],
               "replay": {f"h{m['horizon']}": {k: m["replay"][k] for k in ("rows", "maxAbsDiffVnd", "rowsOverTolerance", "validationDays")} for m in manifest["models"]},
               "loadWarnings": {f"h{m['horizon']}": m["loadWarnings"] for m in manifest["models"]}, "declaredDrift": manifest["compatibility"]["declaredDrift"]}
    registry_sha = sha256_file(args.registry)
    with tempfile.TemporaryDirectory() as scratch:                              # API phải nạp được đúng nội dung này trước khi ghi ra chỗ phục vụ
        preview.publish_preview(Path(scratch), payload, registry_sha256=registry_sha)
        load_preview(Path(scratch), load_store(args.base))
    summary["storeAccepts"] = True
    summary["signalFrequency"] = payload["evaluation"]["signalFrequency"]
    if not args.dry_run:
        final = preview.publish_preview(args.out, payload, registry_sha256=registry_sha)
        summary["published"] = str(final)
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
