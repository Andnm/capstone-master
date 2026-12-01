"""Xac minh doc lap mot run DL v2 DA XONG (khong doc dataset/nhan): giao dich run, chuoi khoa tune->eval->test, pin upstream, receipt/du doan SHA byte + tep thua, checkpoint dang ky (SHA tung weights/preprocess),
moi horizon `ok` phai co test `opened`, journal CHI DOC (marker ghim pin; `done` cho horizon da cham).

Goi trong cell cuoi notebook va tren may sau khi tai ve: `python scripts/verify_dl_run.py --run-dir <...> [--journal-root <...>]` (thoat 0 = dat).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from family_common.upstream_pin import pin_file_name, pin_sha256
from reg_v4.journal import Journal, JournalError
from training.run_transaction import verify_run_dir


class DLVerificationError(RuntimeError):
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


def verify_dl_run(run_dir: Path | str, *, journal_root: Path | str | None = None, check_transaction: bool = True) -> dict[str, Any]:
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
        up_manifest = (manifest.get("upstream") or {}).get(str(h)) or (manifest.get("upstream") or {}).get(h) or {}
        if pin and pin_sha256(pin) != up_manifest.get("pin_sha256") or ((rep.get("upstream") or {}).get("pin_sha256") != up_manifest.get("pin_sha256") and rep.get("status") in ("ok", "failed", "incomplete")):
            problems.append(f"h{h}: pin upstream khac run_manifest/report")
        if rep.get("status") == "not_evaluated":
            if (run / f"h{h}_test_lock.json").exists():
                problems.append(f"h{h}: not_evaluated nhung co test-lock")
            continue
        if rep.get("status") != "ok":
            continue
        locks = rep.get("locks") or {}
        for name in ("tune_lock", "eval_lock", "test_lock"):
            if _sha(run / f"h{h}_{name}.json", problems, f"h{h}") != locks.get(name):
                problems.append(f"h{h}: SHA {name} khac report.locks")
        el, xl = _load(run / f"h{h}_eval_lock.json", problems, f"h{h}"), _load(run / f"h{h}_test_lock.json", problems, f"h{h}")
        if el.get("tune_lock_sha256") != locks.get("tune_lock") or xl.get("eval_lock_sha256") != locks.get("eval_lock") or xl.get("tune_lock_sha256") != locks.get("tune_lock"):
            problems.append(f"h{h}: chuoi tune->eval->test-lock khong khop")
        if el.get("upstream_pin_sha256") != up_manifest.get("pin_sha256") or xl.get("upstream_pin_sha256") != up_manifest.get("pin_sha256"):
            problems.append(f"h{h}: khoa khong gan voi pin upstream")
        for kind, rec_name, field in (("val", f"h{h}_val_pred_receipt.json", "val_pred_receipt_sha256"), ("test", f"h{h}_test_pred_receipt.json", "test_pred_receipt_sha256")):
            if _sha(run / rec_name, problems, f"h{h}") != rep.get(field):
                problems.append(f"h{h}: SHA receipt {kind} khac report")
        if el.get("val_pred_receipt_sha256") != rep.get("val_pred_receipt_sha256"):
            problems.append(f"h{h}: SHA receipt validation khac eval-lock")
        _receipt_files(run, f"val_pred/h{h}", _load(run / f"h{h}_val_pred_receipt.json", problems, f"h{h}"), problems, f"h{h} validation")
        trec = _load(run / f"h{h}_test_pred_receipt.json", problems, f"h{h}")
        if trec.get("test_lock_sha256") != locks.get("test_lock"):
            problems.append(f"h{h}: receipt test khong gan voi test-lock")
        _receipt_files(run, f"test_pred/h{h}", trec, problems, f"h{h} test")
        registered = el.get("registered_models") or {}
        if sorted(xl.get("models") or []) != sorted(registered):
            problems.append(f"h{h}: mo hinh trong test-lock khac eval-lock")
        roles = {e.get("role") for e in trec.get("roles", [])}
        want_roles = {f"ens:{m}" for m in registered} | {f"seed{s}:{m}" for m in registered for s in (el.get("seeds") or [])}
        if roles != want_roles:
            problems.append(f"h{h}: vai tro du doan test {sorted(roles ^ want_roles)[:3]} khac mo hinh/seed da dang ky")
        for m, spec in registered.items():
            for rel, sha in (spec.get("checkpoints") or {}).items():
                if _sha(run / rel, problems, f"h{h}") != sha:
                    problems.append(f"h{h}: checkpoint {rel} khac SHA da khoa")
            if not spec.get("checkpoints"):
                problems.append(f"h{h}: mo hinh {m} khong co checkpoint ghim")
        test = rep.get("test") or {}
        if test.get("opened") is not True or test.get("scored_from") != "test_pred artifacts":
            problems.append(f"h{h}: horizon ok nhung test khong `opened` tu artifact")
        else:
            opened.append(h)
        if (rep.get("claims") or {}).get("claim_ready") is not False:
            problems.append(f"h{h}: claim_ready phai la False (runner khong tu tuyen bo)")
    if 3 in horizons and 14 in horizons and statuses.get(14) == "ok":                                      # donor h14 = nominee h3 chon bang OOF TRAIN, ghim trong tune-lock h3 TRUOC validation
        t3, t14 = _load(run / "h3_tune_lock.json", problems, "h3"), _load(run / "h14_tune_lock.json", problems, "h14")
        donor = t14.get("donor") or {}
        if donor.get("candidate") != (t3.get("nominee") or {}).get("candidate") or donor.get("source_tune_lock_sha256") != _sha(run / "h3_tune_lock.json", problems, "h3"):
            problems.append("h14: donor khong khop nominee/tune-lock cua h3")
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
        raise DLVerificationError("run DL KHONG qua xac minh: " + "; ".join(problems))
    return {"verified": True, "run_dir": str(run), "horizons": horizons, "statuses": statuses, "claims": claims, "test_opened_horizons": opened}
