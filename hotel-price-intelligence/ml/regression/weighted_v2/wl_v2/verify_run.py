"""Xac minh doc lap mot run weighted_v2 DA XONG (khong doc dataset/nhan): giao dich run, chuoi khoa tune->eval->test, pin upstream, receipt/du doan SHA byte, journal CHI DOC.

Goi trong cell cuoi notebook va tren may sau khi tai ve: `python scripts/verify_weighted_run.py --run-dir <...> [--journal-root <...>]` (thoat 0 = dat).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from family_common.upstream_pin import pin_file_name, pin_sha256
from reg_v4.journal import Journal, JournalError
from training.run_transaction import verify_run_dir


class WeightedVerificationError(RuntimeError):
    pass


def _sha(path: Path, problems: list[str], label: str) -> str | None:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError as exc:
        problems.append(f"{label}: khong doc duoc {Path(path).name} ({type(exc).__name__})")
        return None


def _load(path: Path, problems: list[str], label: str) -> dict[str, Any]:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problems.append(f"{label}: khong doc duoc JSON {Path(path).name} ({type(exc).__name__})")
        return {}


def verify_weighted_run(run_dir: Path | str, *, journal_root: Path | str | None = None, check_transaction: bool = True) -> dict[str, Any]:
    run, problems = Path(run_dir), []
    if check_transaction:
        problems += [f"run: {p}" for p in verify_run_dir(run)]
    manifest = _load(run / "run_manifest.json", problems, "run")
    horizons = [int(h) for h in (manifest.get("horizons_requested") or [])]
    if not horizons:
        problems.append("run: khong co horizons_requested")
    statuses: dict[int, Any] = {}
    classes: dict[int, Any] = {}
    opened: list[int] = []
    for h in horizons:
        rep = _load(run / f"h{h}_report.json", problems, f"h{h}")
        statuses[h], classes[h] = rep.get("status"), (rep.get("verdict") or {}).get("class")
        pin_path = run / pin_file_name(h)
        pin = _load(pin_path, problems, f"h{h}")
        up_manifest = (manifest.get("upstream") or {}).get(str(h)) or (manifest.get("upstream") or {}).get(h) or {}
        if pin and pin_sha256(pin) != up_manifest.get("pin_sha256") or (rep.get("upstream") or {}).get("pin_sha256") != up_manifest.get("pin_sha256"):
            problems.append(f"h{h}: pin upstream khac run_manifest/report")
        if rep.get("status") != "ok":
            continue
        locks = rep.get("locks") or {}
        for name in ("tune_lock", "eval_lock"):
            if _sha(run / f"h{h}_{name}.json", problems, f"h{h}") != locks.get(name):
                problems.append(f"h{h}: SHA {name} khac report.locks")
        el = _load(run / f"h{h}_eval_lock.json", problems, f"h{h}")
        if el.get("tune_lock_sha256") != locks.get("tune_lock") or el.get("upstream_pin_sha256") != up_manifest.get("pin_sha256"):
            problems.append(f"h{h}: eval-lock khong gan voi tune-lock/pin upstream")
        if _sha(run / f"h{h}_val_pred_receipt.json", problems, f"h{h}") != rep.get("val_pred_receipt_sha256") or el.get("val_pred_receipt_sha256") != rep.get("val_pred_receipt_sha256"):
            problems.append(f"h{h}: SHA receipt validation khac report/eval-lock")
        vrec = _load(run / f"h{h}_val_pred_receipt.json", problems, f"h{h}")
        _receipt_files(run, f"val_pred/h{h}", vrec, problems, f"h{h} validation")
        roles = list(el.get("test_roles") or [])
        test = rep.get("test") or {}
        if bool(roles) != bool(test.get("opened")):
            problems.append(f"h{h}: test_roles trong eval-lock ({roles}) khong khop test.opened ({test.get('opened')})")
        if roles:
            opened.append(h)
            xl = _load(run / f"h{h}_test_lock.json", problems, f"h{h}")
            if _sha(run / f"h{h}_test_lock.json", problems, f"h{h}") != locks.get("test_lock") or xl.get("eval_lock_sha256") != locks.get("eval_lock") or sorted(xl.get("roles") or []) != sorted(roles):
                problems.append(f"h{h}: test-lock khong khop chuoi khoa/vai tro")
            if _sha(run / f"h{h}_test_pred_receipt.json", problems, f"h{h}") != rep.get("test_pred_receipt_sha256"):
                problems.append(f"h{h}: SHA receipt test khac report")
            trec = _load(run / f"h{h}_test_pred_receipt.json", problems, f"h{h}")
            if trec.get("test_lock_sha256") != locks.get("test_lock") or sorted(e.get("role") for e in trec.get("roles", [])) != sorted(roles):
                problems.append(f"h{h}: receipt test khong gan voi test-lock/vai tro")
            _receipt_files(run, f"test_pred/h{h}", trec, problems, f"h{h} test")
        elif (run / f"h{h}_test_lock.json").exists():
            problems.append(f"h{h}: co test-lock du khi lop {classes[h]} khong mo test")
    journal_info = manifest.get("journal")
    if journal_root is not None:
        if not isinstance(journal_info, dict):
            problems.append("journal: run_manifest khong khai khoi `journal`")
        else:
            try:
                journal = Journal(Path(journal_root), journal_info["identity"], readonly=True)
                if journal.identity_sha256 != journal_info.get("identity_sha256") or journal.dir.name != journal_info.get("dir_name"):
                    problems.append("journal: identity/dir_name khac khoi journal cua run_manifest")
                for h in opened:
                    for kind in ("outcomes_opened", "done"):
                        marker = journal._read_marker(h, kind)
                        if (marker.get("files") or {}).get(pin_file_name(h)) != _sha(run / pin_file_name(h), problems, f"journal h{h}"):
                            problems.append(f"journal h{h}: marker {kind} khong ghim dung {pin_file_name(h)}")
            except (JournalError, KeyError, OSError) as exc:
                problems.append(f"journal: {type(exc).__name__}: {exc}"[:240])
    if problems:
        raise WeightedVerificationError("run weighted KHONG qua xac minh: " + "; ".join(problems))
    return {"verified": True, "run_dir": str(run), "horizons": horizons, "statuses": statuses, "classes": classes, "test_opened_horizons": opened}


def _receipt_files(run: Path, rel_dir: str, receipt: dict[str, Any], problems: list[str], label: str) -> None:
    seen = set()
    for e in receipt.get("roles", []):
        f = run / rel_dir / str(e.get("file", ""))
        seen.add(f.name)
        if not f.is_file() or _sha(f, problems, label) != e.get("sha256"):
            problems.append(f"{label}: tep du doan {e.get('file')!r} thieu/SHA khac receipt")
    extra = sorted(p.name for p in (run / rel_dir).glob("*") if p.is_file() and p.name not in seen) if (run / rel_dir).is_dir() else []
    if extra:
        problems.append(f"{label}: tep thua {extra[:3]}")
