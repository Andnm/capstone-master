"""Xac minh doc lap mot run classification v2 DA XONG (khong doc dataset/nhan): giao dich run, chuoi khoa tune->eval->test, pin upstream, ban ghi khoa (`verify_freeze`),
receipt + artifact xac suat (SHA byte, hop dong xac suat, pred_class == argmax, khoa hang), journal CHI DOC. Goi trong cell cuoi notebook va tren may sau khi tai ve."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from family_common.upstream_pin import pin_file_name, pin_sha256
from reg_v4.journal import Journal, JournalError
from reg_v4.locks import KEY_COLUMNS, row_key_hash
from training.run_transaction import verify_run_dir

from .artifacts import PROBA_COLUMNS, check_proba
from .selection import FreezeError, verify_freeze


class ClassificationVerificationError(RuntimeError):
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


def _artifacts(run: Path, rel_dir: str, receipt: dict[str, Any], keys_sha: str | None, problems: list[str], label: str, tol: float = 1e-5) -> list[str]:
    seen, roles = set(), []
    if keys_sha is not None and receipt.get("row_keys_sha256") != keys_sha:
        problems.append(f"{label}: row_keys_sha256 cua receipt khac gia tri da khoa")
    for e in receipt.get("roles", []):
        f = run / rel_dir / str(e.get("file", ""))
        seen.add(f.name)
        roles.append(e.get("role"))
        if not f.is_file() or _sha(f, problems, label) != e.get("sha256"):
            problems.append(f"{label}: artifact {e.get('file')!r} thieu/SHA khac receipt")
            continue
        try:
            frame = pd.read_parquet(f)
            check_proba(frame[PROBA_COLUMNS].to_numpy(float), len(frame), tol)
            if len(frame) != int(e["n"]) or row_key_hash(frame[[c for c in KEY_COLUMNS if c in frame.columns]]) != receipt.get("row_keys_sha256"):
                problems.append(f"{label}: {f.name} sai so hang/khoa hang")
            if not np.array_equal(frame["pred_class"].to_numpy(np.int64), np.argmax(frame[PROBA_COLUMNS].to_numpy(float), axis=1)):
                problems.append(f"{label}: {f.name} pred_class != argmax")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{label}: {f.name} khong hop le ({type(exc).__name__}: {exc})"[:220])
    extra = sorted(p.name for p in (run / rel_dir).glob("*") if p.is_file() and p.name not in seen) if (run / rel_dir).is_dir() else []
    if extra:
        problems.append(f"{label}: tep thua {extra[:3]}")
    return roles


def verify_classification_run(run_dir: Path | str, *, journal_root: Path | str | None = None, check_transaction: bool = True) -> dict[str, Any]:
    run, problems = Path(run_dir), []
    if check_transaction:
        problems += [f"run: {p}" for p in verify_run_dir(run)]
    manifest = _load(run / "run_manifest.json", problems, "run")
    horizons = [int(h) for h in (manifest.get("horizons_requested") or [])]
    if not horizons:
        problems.append("run: khong co horizons_requested")
    statuses: dict[int, Any] = {}
    claims: dict[int, Any] = {}
    opened: list[int] = []
    for h in horizons:
        rep = _load(run / f"h{h}_report.json", problems, f"h{h}")
        statuses[h], claims[h] = rep.get("status"), (rep.get("claims") or {}).get("claim_level")
        pin = _load(run / pin_file_name(h), problems, f"h{h}")
        up = (manifest.get("upstream") or {}).get(str(h)) or (manifest.get("upstream") or {}).get(h) or {}
        if (pin and pin_sha256(pin) != up.get("pin_sha256")) or (rep.get("panel") or {}).get("pin_sha256") != up.get("pin_sha256"):
            problems.append(f"h{h}: pin upstream khac run_manifest/report")
        if rep.get("status") != "ok":
            continue
        locks = rep.get("locks") or {}
        for name in ("tune_lock", "eval_lock", "test_lock"):
            if _sha(run / f"h{h}_{name}.json", problems, f"h{h}") != locks.get(name):
                problems.append(f"h{h}: SHA {name} khac report.locks")
        tl, el, xl = (_load(run / f"h{h}_{n}.json", problems, f"h{h}") for n in ("tune_lock", "eval_lock", "test_lock"))
        if el.get("tune_lock_sha256") != locks.get("tune_lock") or xl.get("eval_lock_sha256") != locks.get("eval_lock") or xl.get("tune_lock_sha256") != locks.get("tune_lock"):
            problems.append(f"h{h}: chuoi tune->eval->test-lock khong khop")
        if any(d.get("upstream_pin_sha256") != up.get("pin_sha256") for d in (tl, el, xl)):
            problems.append(f"h{h}: khoa khong gan voi pin upstream")
        if rep.get("branch") == "cv":
            try:
                roles_map = verify_freeze(el.get("freeze"))
                if sorted(roles_map) != sorted(xl.get("roles") or []) or el.get("champion") not in roles_map:
                    problems.append(f"h{h}: allowlist ban ghi khoa != vai tro test-lock")
            except FreezeError as exc:
                problems.append(f"h{h}: ban ghi khoa khong hop le ({exc})"[:200])
        else:
            if len(xl.get("roles") or []) != 1 or not str((xl.get("roles") or [""])[0]).startswith("cls_fixed:") or (rep.get("claims") or {}).get("claim_level") != "fixed_not_tuned":
                problems.append(f"h{h}: nhanh FIXED phai co dung 1 vai tro cls_fixed:* va claim fixed_not_tuned")
        if _sha(run / f"h{h}_val_pred_receipt.json", problems, f"h{h}") != rep.get("val_pred_receipt_sha256") or el.get("val_pred_receipt_sha256") != rep.get("val_pred_receipt_sha256"):
            problems.append(f"h{h}: SHA receipt validation khac report/eval-lock")
        if _sha(run / f"h{h}_test_pred_receipt.json", problems, f"h{h}") != rep.get("test_pred_receipt_sha256"):
            problems.append(f"h{h}: SHA receipt test khac report")
        vrec, trec = _load(run / f"h{h}_val_pred_receipt.json", problems, f"h{h}"), _load(run / f"h{h}_test_pred_receipt.json", problems, f"h{h}")
        if trec.get("test_lock_sha256") != locks.get("test_lock") or int(vrec.get("n_rows", -1)) != int((rep.get("rows") or {}).get("validation", -2)) or int(xl.get("n_rows", -1)) != int((rep.get("rows") or {}).get("test", -2)):
            problems.append(f"h{h}: receipt khong gan test-lock hoac so hang khac report.rows")
        _artifacts(run, f"val_pred/h{h}", vrec, el.get("val_row_keys_sha256"), problems, f"h{h} validation")
        troles = _artifacts(run, f"test_pred/h{h}", trec, xl.get("row_keys_sha256"), problems, f"h{h} test")
        if sorted(r for r in troles) != sorted(xl.get("roles") or []):
            problems.append(f"h{h}: vai tro receipt test != vai tro da khoa")
        if (rep.get("test") or {}).get("opened"):
            opened.append(h)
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
        raise ClassificationVerificationError("run classification KHONG qua xac minh: " + "; ".join(problems))
    return {"verified": True, "run_dir": str(run), "horizons": horizons, "statuses": statuses, "claim_levels": claims, "test_opened_horizons": opened}
