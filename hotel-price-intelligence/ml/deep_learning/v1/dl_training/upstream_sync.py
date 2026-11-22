"""Sinh + kiem cac ban COPY toi thieu tu regression/shared (D10): copy co manifest, co kiem drift, KHONG import runtime tu `regression/`/`shared/`.

Pham vi + ten da khoa o `discuss/deep-learning-20261122/artifacts/plan/INPUT_MANIFEST_v1.json` (`upstream_planned`). Moi muc trong `SPECS`: file nguon (tuong doi `ml/`), cac ten top-level
duoc trich NGUYEN VAN (AST `get_source_segment`), dong import do ta tu viet, cac thay the chuoi duoc khai bao (hanh vi KHONG doi). Ban sinh ra co header ghi nguon + SHA-256 (chuan hoa LF).
`render(spec)` thuan (khong ghi); `verify_dev_sources()` so ban tren dia voi ban render lai tu nguon HIEN TAI => nguon doi (drift) hoac ban copy bi sua tay deu bi bat.
`verify_packaged()` di dong (khong can nguon): ban copy == UPSTREAM_MANIFEST.json.
"""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
from typing import Any

V1_DIR = Path(__file__).resolve().parents[1]
ML_DIR = V1_DIR.parents[1]
UPSTREAM_DIR = Path(__file__).resolve().parent / "upstream"
MANIFEST_PATH = V1_DIR / "UPSTREAM_MANIFEST.json"
PKG = "dl_training"

SPECS: list[dict[str, Any]] = [
    {"dest": "cv.py", "source": "regression/training/cv.py", "names": ["CVError", "PurgedExpandingWindowSplit"],
     "imports": ["from __future__ import annotations", "", "from typing import Iterator", "", "import numpy as np", "import pandas as pd"], "replace": []},
    {"dest": "feature_spec.py", "source": "shared/dataset_builder/feature_spec.py",
     "names": ["HORIZONS", "HOTEL_SEEN_COLUMNS", "AUDIT_MATCH_COLUMNS", "FORBIDDEN_FEATURES", "LEAD_TIME_BUCKETS", "CITIES", "INFERENCE_MODES", "CATEGORY_DOMAINS"],
     "imports": ["from __future__ import annotations"], "replace": []},
    {"dest": "schema.py", "source": "regression/training/schema.py", "names": ["NON_FEATURE_GROUPS", "CATEGORICAL_COLUMNS", "SchemaError", "read_dictionary", "select_features"],
     "imports": ["from __future__ import annotations", "", "from pathlib import Path", "", "import pandas as pd", "", "from .feature_spec import AUDIT_MATCH_COLUMNS, FORBIDDEN_FEATURES"], "replace": []},
    {"dest": "ratio.py", "source": "regression/training/v3_contract.py",
     "names": ["STABLE_SORT", "DATE_COLUMNS", "RATIO_BLOCK_COLUMNS", "RATIO_BLOCK_DEFINITION", "RATIO_BLOCK_SHA256", "stable_sort", "add_ratio_block",
               "_threshold_fraction", "strict_changed", "_strict_changed_exact", "strata_masks"],
     "imports": ["from __future__ import annotations", "", "import hashlib", "", "import numpy as np", "import pandas as pd"], "replace": []},
]


def _lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _read_source(rel: str) -> str:
    return _lf((ML_DIR / rel).read_text(encoding="utf-8"))


def sha256_lf(text: str) -> str:
    return hashlib.sha256(_lf(text).encode("utf-8")).hexdigest()


def _top_level_segments(source: str, names: list[str]) -> list[tuple[str, str]]:
    tree = ast.parse(source)
    found: dict[str, str] = {}
    for node in tree.body:
        targets: list[str] = []
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            targets = [node.name]
        elif isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            targets = [node.target.id]
        for name in targets:
            if name in names:
                segment = ast.get_source_segment(source, node)
                if segment is None:
                    raise RuntimeError(f"khong trich duoc {name}")
                found[name] = segment
    missing = [n for n in names if n not in found]
    if missing:
        raise RuntimeError(f"nguon thieu ten {missing}")
    ordered = sorted(found, key=lambda n: source.index(found[n]))
    return [(n, found[n]) for n in ordered]


def render(spec: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    source = _read_source(spec["source"])
    src_sha = sha256_lf(source)
    header = [f'BAN COPY NGUYEN VAN (khong sua tay) tu `ml/{spec["source"]}`.',
              f"SHA-256 (chuan hoa LF) cua nguon luc copy: {src_sha}",
              f"Sinh/kiem bang `{PKG}.upstream_sync` (UPSTREAM_MANIFEST.json). Sua nguon => `verify_dev_sources()` bao drift; muon cap nhat phai sinh lai co chu y.",
              "Pham vi: " + ", ".join(spec["names"]) + "."]
    body = "\n\n\n".join(seg for _, seg in _top_level_segments(source, list(spec["names"]))) + "\n"
    if spec["replace"]:
        header.append("Thay the khai bao (chi doi duong dan import): " + "; ".join(f"{a!r} -> {b!r}" for a, b in spec["replace"]) + ".")
    for old, new in spec["replace"]:
        if old not in body:
            raise RuntimeError(f"{spec['dest']}: chuoi thay the {old!r} khong co trong nguon")
        body = body.replace(old, new)
    comment = "\n".join("# " + h for h in header) + "\n"
    text = comment + "\n".join(spec["imports"]) + "\n\n\n" + body
    info = {"dest": f"{PKG}/upstream/{spec['dest']}", "source": f"ml/{spec['source']}", "scope": list(spec["names"]),
            "source_sha256_lf": src_sha, "replacements": [list(r) for r in spec["replace"]], "behavior_changed": False, "dest_sha256_lf": sha256_lf(text)}
    return text, info


def build_manifest() -> dict[str, Any]:
    entries = [render(spec)[1] for spec in SPECS]
    return {"manifest_version": 1, "note": "Ban copy toi thieu; khong import regression/shared luc chay. dest_sha256_lf/source_sha256_lf da chuan hoa xuong dong LF.", "entries": entries}


def write_all() -> None:
    UPSTREAM_DIR.mkdir(parents=True, exist_ok=True)
    (UPSTREAM_DIR / "__init__.py").write_text('"""Ban copy toi thieu tu regression/shared - xem UPSTREAM_MANIFEST.json."""\n', encoding="utf-8", newline="\n")
    for spec in SPECS:
        text, _ = render(spec)
        (UPSTREAM_DIR / spec["dest"]).write_text(text, encoding="utf-8", newline="\n")
    MANIFEST_PATH.write_text(json.dumps(build_manifest(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def manifest_sha256() -> str:
    return sha256_lf(MANIFEST_PATH.read_text(encoding="utf-8"))


def verify_packaged() -> list[str]:
    """Kiem DICH so voi UPSTREAM_MANIFEST.json (di dong, KHONG can nguon): moi file copy ton tai, hash LF == manifest, khong co .py la trong upstream/."""
    problems: list[str] = []
    try:
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"UPSTREAM_MANIFEST.json khong doc duoc: {exc}"]
    entries = manifest.get("entries")
    if not isinstance(entries, list) or not entries:
        return ["UPSTREAM_MANIFEST.json khong co entries"]
    names = [e.get("dest") for e in entries]
    if len(set(names)) != len(names):
        problems.append("manifest co dest trung")
    listed = set()
    for e in entries:
        dest = str(e.get("dest"))
        listed.add(Path(dest).name)
        path = UPSTREAM_DIR / Path(dest).name
        if not path.is_file():
            problems.append(f"{dest}: thieu file")
        elif sha256_lf(path.read_text(encoding="utf-8")) != e.get("dest_sha256_lf"):
            problems.append(f"{dest}: hash LF != manifest (file bi sua)")
    if UPSTREAM_DIR.is_dir():
        extra = sorted(p.name for p in UPSTREAM_DIR.glob("*.py") if p.name != "__init__.py" and p.name not in listed)
        if extra:
            problems.append(f"upstream/ co file .py ngoai manifest: {extra}")
    return problems


def verify_dev_sources() -> list[str]:
    """Chi o may chinh: ban copy tren dia == ban render lai tu nguon HIEN TAI va khop manifest (bat drift nguon + sua tay)."""
    problems: list[str] = []
    try:
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"UPSTREAM_MANIFEST.json khong doc duoc: {exc}"]
    declared = {e["dest"]: e for e in manifest.get("entries", [])}
    for spec in SPECS:
        dest = f"{PKG}/upstream/{spec['dest']}"
        text, info = render(spec)
        on_disk_path = UPSTREAM_DIR / spec["dest"]
        if not on_disk_path.exists():
            problems.append(f"{dest}: thieu file copy")
            continue
        if sha256_lf(on_disk_path.read_text(encoding="utf-8")) != info["dest_sha256_lf"]:
            problems.append(f"{dest}: file copy tren dia != ban render tu nguon hien tai (nguon drift hoac copy bi sua tay)")
        entry = declared.get(dest)
        if entry is None:
            problems.append(f"{dest}: khong co trong manifest")
        elif entry != info:
            problems.append(f"{dest}: manifest != render hien tai (source_sha256_lf manifest {str(entry.get('source_sha256_lf'))[:12]} vs nguon {info['source_sha256_lf'][:12]})")
    extra = set(declared) - {f"{PKG}/upstream/{s['dest']}" for s in SPECS}
    if extra:
        problems.append(f"manifest co muc thua: {sorted(extra)}")
    return problems


if __name__ == "__main__":
    import sys

    if "--write" in sys.argv:
        write_all()
        print("da sinh lai ban copy + UPSTREAM_MANIFEST.json")
    mode = "packaged" if "--packaged" in sys.argv else "dev"
    problems = verify_packaged() if mode == "packaged" else verify_dev_sources()
    print(f"UPSTREAM OK ({mode})" if not problems else f"UPSTREAM LECH ({mode}):\n  " + "\n  ".join(problems))
    sys.exit(1 if problems else 0)
