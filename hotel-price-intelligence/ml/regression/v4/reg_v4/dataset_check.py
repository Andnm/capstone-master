"""Kiem cay thu muc dataset truoc khi notebook doc Parquet (GPT 28 muc B5): SHA `output_checksums.json` ghim ben ngoai + SHA tung muc + bao cao + dung so tep (khong thua/thieu)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping


class DatasetTreeError(RuntimeError):
    pass


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_dataset_tree(dataset_dir: Path | str, *, expected_output_checksums_sha256: str, expected_file_count: int) -> dict[str, Any]:
    root = Path(dataset_dir)
    problems: list[str] = []
    manifest_path = root / "output_checksums.json"
    if not manifest_path.is_file():
        raise DatasetTreeError("thieu output_checksums.json")
    manifest_sha = _sha256(manifest_path)
    if manifest_sha != expected_output_checksums_sha256:
        problems.append(f"SHA output_checksums.json {manifest_sha[:12]}… khac ghim ben ngoai {expected_output_checksums_sha256[:12]}…")
    declared: Mapping[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
    pinned: dict[str, str] = {}
    for name, entry in declared.items():
        sha = (entry or {}).get("file_sha256") if isinstance(entry, dict) else None
        if not isinstance(sha, str) or len(sha) != 64:
            problems.append(f"{name}: thieu file_sha256 hop le")
            continue
        pinned[name] = sha
    reports_manifest = root / "reports" / "REPORTS_MANIFEST.json"
    if reports_manifest.is_file():
        rm = json.loads(reports_manifest.read_text(encoding="utf-8"))
        for name, entry in (rm.get("reports") or {}).items():
            sha = (entry or {}).get("file_sha256") if isinstance(entry, dict) else None
            if not isinstance(sha, str) or len(sha) != 64:
                problems.append(f"reports/{name}: thieu file_sha256 hop le")
            else:
                pinned[f"reports/{name}"] = sha
        pinned["reports/REPORTS_MANIFEST.json"] = _sha256(reports_manifest)                         # tu manifest bao cao: ghim bang SHA thuc (DB manifest ghim ben ngoai)
    else:
        problems.append("thieu reports/REPORTS_MANIFEST.json")
    for name, sha in sorted(pinned.items()):
        path = root / name
        if not path.is_file():
            problems.append(f"{name}: khong ton tai")
        elif name != "reports/REPORTS_MANIFEST.json" and _sha256(path) != sha:
            problems.append(f"{name}: SHA khac manifest")
    present = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    expected_names = set(pinned) | {"output_checksums.json"}
    extra, missing = sorted(set(present) - expected_names), sorted(expected_names - set(present))
    if extra:
        problems.append(f"tep ngoai manifest: {extra[:6]}")
    if missing:
        problems.append(f"tep thieu: {missing[:6]}")
    if len(present) != int(expected_file_count):
        problems.append(f"so tep {len(present)} != {expected_file_count}")
    if problems:
        raise DatasetTreeError("cay dataset KHONG qua kiem: " + "; ".join(problems))
    return {"verified": True, "n_files": len(present), "output_checksums_sha256": manifest_sha, "n_pinned_entries": len(pinned)}
