"""Xac minh doc lap mot run hoi quy v4 da hoan tat — dung chung cho cac ho sau (GPT 34/36): KHONG doc dataset, KHONG doc nhan.

API THEO GIAI DOAN (de ho sau khong mo noi dung du doan test truoc luc duoc phep):
- `verify_run_structure(run_dir, ...)`: giao dich run (checksum byte), khoa tune->eval->test, `role_specs` toan phan (role->model->routed) giua eval/test/report, receipt (parent SHA, horizon, so hang,
  tep dung role/duong dan, SHA BYTE), `hgb_pure_manifest`/`comparator_snapshot` doi chieu voi bao cao + receipt that + gia tri validation da niem phong, lineage/journal. **KHONG doc noi dung Parquet.**
- `verify_prediction_content(run_dir, h, phase, roles=None)`: doc noi dung du doan `validation` (sau TUNE-LOCK cua ho nhan) HOAC `test` (chi cac role da khoa, sau seal cua ho nhan): du cot khoa, `pred_price` so huu han > 0,
  khong trung khoa, so hang, `row_key_hash` == khoa da khoa.
- `verify_regression_run(run_dir, ...)`: structure + moi noi dung (cell cuoi notebook / nguoi dung). Tinh toan ven (integrity) TACH khoi `contract_complete` (tra rieng).
Thieu/trung/lech => `RunVerificationError` liet ke tung van de (khong inner-join cat; khong OSError tho).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping

import numpy as np
import pandas as pd

from training.run_transaction import verify_run_dir
from training.v3_contract import feature_list_sha256

from .contract import PIPELINE_FIXED, sha256_json
from .journal import FAMILY_REGRESSION_V4, Journal, JournalError, identity_sha256_of, journal_dir_for, make_identity
from .locks import KEY_COLUMNS, row_key_hash

PHASES = {"validation": ("val_pred", "val_pred_receipt"), "test": ("test_pred", "test_pred_receipt")}


class RunVerificationError(RuntimeError):
    pass


def _sha(path: Path, problems: list[str], label: str) -> str | None:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError as exc:
        problems.append(f"{label}: khong doc duoc {Path(path).name} ({type(exc).__name__})")
        return None


def _load(path: Path, problems: list[str], label: str) -> dict[str, Any] | None:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problems.append(f"{label}: khong doc duoc JSON {Path(path).name} ({type(exc).__name__})")
        return None


def _safe_name(role: str) -> str:
    return role.replace(":", "__") + ".parquet"


def _receipt_checks(run: Path, h: int, phase: str, receipt: Mapping[str, Any], roles: list[str], keys_sha: str | None, n_rows: int | None, parent_sha: str | None,
                    problems: list[str]) -> dict[str, dict[str, Any]]:
    """Kiem receipt (khong doc Parquet): horizon, role duy nhat == role da khoa, ten tep dung role/duong dan hop le, SHA BYTE, parent SHA, so hang. Tra {role: entry}."""
    rel_dir, receipt_file = PHASES[phase][0] + f"/h{h}", f"h{h}_{PHASES[phase][1]}.json"
    label = f"h{h} {phase}"
    if int(receipt.get("horizon", -1)) != h:
        problems.append(f"{label}: horizon cua receipt khac")
    entries = receipt.get("roles") or []
    names = [e.get("role") for e in entries if isinstance(e, dict)]
    if len(set(names)) != len(names) or len(names) != len(entries):
        problems.append(f"{label}: vai tro trung lap/khong hop le trong receipt")
    if sorted(names) != sorted(roles):
        problems.append(f"{label}: vai tro receipt != vai tro da khoa")
    if keys_sha is not None and receipt.get("row_keys_sha256") != keys_sha:
        problems.append(f"{label}: row_keys_sha256 cua receipt khac gia tri da khoa")
    if parent_sha is not None and receipt.get("test_lock_sha256") != parent_sha:
        problems.append(f"{label}: SHA test_lock cha trong receipt khac")
    out: dict[str, dict[str, Any]] = {}
    for e in entries:
        if not isinstance(e, dict) or not {"role", "file", "sha256", "n"} <= set(e):
            problems.append(f"{label}: muc receipt thieu khoa bat buoc: {e!r}"[:200])
            continue
        if e["file"] != _safe_name(e["role"]) or "/" in e["file"] or "\\" in e["file"] or e["file"].startswith("."):
            problems.append(f"{label}: tep {e['file']!r} khong dung role {e['role']!r}/duong dan khong hop le")
            continue
        f = run / rel_dir / e["file"]
        if not f.is_file():
            problems.append(f"{label}: thieu {rel_dir}/{e['file']}")
            continue
        if _sha(f, problems, label) != e["sha256"]:
            problems.append(f"{label}: SHA {rel_dir}/{e['file']} khac receipt")
        if n_rows is not None and int(e["n"]) != int(n_rows):
            problems.append(f"{label}: so hang cua {e['file']} ({e['n']}) != so hang da khoa ({n_rows})")
        out[e["role"]] = e
    extra = sorted(p.name for p in (run / rel_dir).glob("*") if p.is_file() and p.name not in {_safe_name(r) for r in roles}) if (run / rel_dir).is_dir() else []
    if extra:
        problems.append(f"{label}: tep thua trong {rel_dir}: {extra[:4]}")
    return out


def _hgb_pure_vs_tune_lock(h: int, branch: Any, pure: Mapping[str, Any], tl: Mapping[str, Any], problems: list[str]) -> None:
    """`hgb_pure` phai LA winner A cua ho HGB-L1 (nhanh cv) hoac mo hinh FIXED (nhanh fixed) theo TUNE-LOCK: ten + tham so == khoa (khong tin chuoi tu khai)."""
    if branch == "cv":
        winner = (((tl.get("families") or {}).get("hgb_l1") or {}).get("winner_A") or {}).get("candidate_id")
        fin = (tl.get("finalists") or {}).get(winner) if winner else None
        if not winner or fin is None or pure.get("model_name") != winner:
            problems.append(f"h{h}: hgb_pure.model_name ({pure.get('model_name')!r}) != winner A cua ho hgb_l1 trong TUNE-LOCK ({winner!r})")
        elif fin.get("family") != "hgb_l1" or fin.get("params") != pure.get("params"):
            problems.append(f"h{h}: hgb_pure.params khac tham so cua finalist {winner!r} trong TUNE-LOCK")
        if pure.get("matrix") != "tree":
            problems.append(f"h{h}: hgb_pure.matrix != 'tree'")
    elif branch == "fixed":
        models = tl.get("models") or {}
        donor = tl.get("donor") or {}
        entry = models.get(PIPELINE_FIXED)
        if tl.get("pipeline") != PIPELINE_FIXED or pure.get("model_name") != PIPELINE_FIXED or entry is None:
            problems.append(f"h{h}: hgb_pure (FIXED) khong khop mo hinh FIXED trong TUNE-LOCK")
        elif entry.get("params") != pure.get("params") or donor.get("hgb_l1_params") != pure.get("params"):
            problems.append(f"h{h}: hgb_pure.params (FIXED) khac tham so mo hinh FIXED/donor trong TUNE-LOCK")
        if pure.get("donor_horizon") != donor.get("source_horizon"):
            problems.append(f"h{h}: hgb_pure.donor_horizon khac donor.source_horizon trong TUNE-LOCK")
    else:
        problems.append(f"h{h}: nhanh bao cao khong biet ({branch!r}) khi kiem hgb_pure")


def _expected_journal_identity(run_manifest: Mapping[str, Any], run: Path, problems: list[str]) -> dict[str, Any] | None:
    """Identity DUNG cua run: tinh bang HAM CHUAN (`make_identity`) tu cac truong cua chinh run; doi chieu khoi `journal` da ghi trong run manifest (CLI)."""
    dataset = run_manifest.get("dataset") or {}
    lineage = run_manifest.get("lineage") or {}
    agg = lineage.get("aggregate_sha256")
    lin_file = run / "LINEAGE.json"
    if lin_file.is_file():
        agg_file = (_load(lin_file, problems, "journal") or {}).get("aggregate_sha256")
        if agg is not None and agg_file is not None and agg != agg_file:
            problems.append("journal: lineage aggregate trong run_manifest khac LINEAGE.json")
        agg = agg if agg is not None else agg_file
    ident = make_identity(mode=run_manifest.get("mode"), config_sha256=run_manifest.get("config_sha256"), dataset_name=dataset.get("dataset_name"),
                          dataset_content_sha256=dataset.get("samples_content_sha256"), lineage_aggregate_sha256=agg, family=FAMILY_REGRESSION_V4)
    declared = run_manifest.get("journal")
    if not isinstance(declared, dict):
        problems.append("journal: run_manifest khong khai khoi `journal` (khong biet journal nao thuoc run nay)")
        return None
    if declared.get("identity") != ident or declared.get("identity_sha256") != identity_sha256_of(ident) or declared.get("dir_name") != identity_sha256_of(ident)[:20]:
        problems.append("journal: khoi `journal` cua run_manifest khong khop identity tinh tu chinh run (mode/config/dataset/lineage/family)")
        return None
    return ident


def _journal_checks(journal_dir: Path | None, journal_root: Path | None, run: Path, horizons: list[int], reports: Mapping[int, Mapping[str, Any]], run_manifest: Mapping[str, Any],
                    problems: list[str]) -> None:
    """Xac minh journal CHI DOC: identity tinh bang ham chuan tu run, duong dan tinh truoc (khong mkdir/ghi), toan bo identity (gom lineage aggregate/family) phai khop."""
    if (journal_dir is None) == (journal_root is None):
        problems.append("journal: chi truyen DUNG MOT trong journal_dir / journal_root")
        return
    ident = _expected_journal_identity(run_manifest, run, problems)
    if ident is None:
        return
    jd = journal_dir_for(journal_root, ident) if journal_root is not None else Path(journal_dir)
    if journal_dir is not None and jd.name != identity_sha256_of(ident)[:20]:
        problems.append(f"journal: thu muc {jd.name!r} khong phai journal cua run ({identity_sha256_of(ident)[:20]!r})")
        return
    try:
        journal = Journal(jd.parent, ident, readonly=True)
    except (OSError, ValueError, JournalError) as exc:
        problems.append(f"journal: khong mo duoc journal cua run ({type(exc).__name__}: {exc})"[:260])
        return
    for h in horizons:
        rep = reports.get(h) or {}
        try:
            done = journal._read_marker(h, "done")
            journal._verify_attempt(done, "final")
        except (JournalError, KeyError, OSError) as exc:
            problems.append(f"journal h{h}: marker done khong hop le/thieu ({type(exc).__name__})")
            continue
        if done.get("report_sha256") != _sha(run / f"h{h}_report.json", problems, f"journal h{h}"):
            problems.append(f"journal h{h}: report_sha256 khac bao cao cua run")
        if rep.get("status") == "ok":
            try:
                opened = journal._read_marker(h, "outcomes_opened")
                journal._verify_attempt(opened, "pre_outcomes")
            except (JournalError, KeyError, OSError) as exc:
                problems.append(f"journal h{h}: marker outcomes_opened khong hop le/thieu ({type(exc).__name__})")
                continue
            for name in ("tune_lock", "eval_lock", "test_lock", "test_pred_receipt"):
                if opened["files"].get(f"h{h}_{name}.json") != _sha(run / f"h{h}_{name}.json", problems, f"journal h{h}"):
                    problems.append(f"journal h{h}: pre_outcomes {name} khac tep cua run")


def verify_run_structure(run_dir: Path | str, *, check_transaction: bool = True, notebook_manifest: Path | str | None = None, journal_dir: Path | str | None = None,
                         journal_root: Path | str | None = None) -> dict[str, Any]:
    run = Path(run_dir)
    problems: list[str] = []
    if check_transaction:
        problems += [f"run: {p}" for p in verify_run_dir(run)]
    run_manifest = _load(run / "run_manifest.json", problems, "run") or {}
    horizons = [int(h) for h in (run_manifest.get("expected_horizons") or [])]
    if not horizons:
        problems.append("run: khong co expected_horizons trong run_manifest")
    lineage = _load(run / "LINEAGE.json", problems, "run") if (run / "LINEAGE.json").is_file() else None
    if notebook_manifest is not None:
        nb = _load(Path(notebook_manifest), problems, "notebook") or {}
        if not lineage or lineage.get("aggregate_sha256") != (nb.get("lineage") or {}).get("code", {}).get("aggregate_sha256") or lineage.get("delivery_id") != nb.get("delivery_id"):
            problems.append("lineage cua run khac NOTEBOOK_MANIFEST (aggregate/delivery_id)")
        if run_manifest.get("config_sha256") != (nb.get("lineage") or {}).get("config_sha256"):
            problems.append("config_sha256 cua run khac NOTEBOOK_MANIFEST")
    reports: dict[int, dict[str, Any]] = {}
    pure_receipts: dict[int, dict[str, Any]] = {}
    for h in horizons:
        rep = _load(run / f"h{h}_report.json", problems, f"h{h}")
        if rep is None:
            continue
        reports[h] = rep
        if rep.get("status") != "ok":
            continue
        locks = rep.get("locks") or {}
        loaded: dict[str, dict[str, Any]] = {}
        for name in ("tune_lock", "eval_lock", "test_lock"):
            f = run / f"h{h}_{name}.json"
            if _sha(f, problems, f"h{h}") != locks.get(name):
                problems.append(f"h{h}: SHA {name} khac report.locks")
            data = _load(f, problems, f"h{h}")
            if data is not None:
                loaded[name] = data
        if len(loaded) < 3:
            continue
        tl, el, xl = loaded["tune_lock"], loaded["eval_lock"], loaded["test_lock"]
        if xl.get("eval_lock_sha256") != locks.get("eval_lock") or xl.get("tune_lock_sha256") != locks.get("tune_lock") or el.get("tune_lock_sha256") != locks.get("tune_lock"):
            problems.append(f"h{h}: chuoi tune->eval->test-lock khong khop")
        if int(tl.get("horizon", -1)) != h or int(el.get("horizon", -1)) != h or int(xl.get("horizon", -1)) != h:
            problems.append(f"h{h}: horizon cua khoa khac")
        specs_e, specs_x, specs_r = el.get("role_specs"), xl.get("role_specs"), rep.get("role_specs")
        roles = list(xl.get("roles") or [])
        if specs_e != specs_x or specs_e != specs_r or sorted(roles) != sorted(specs_x or {}) or len(set(roles)) != len(roles):
            problems.append(f"h{h}: role_specs (role->model->routed) khong khop giua eval-lock/test-lock/report hoac vai tro trung lap")
        if xl.get("pred_dir") != f"test_pred/h{h}":
            problems.append(f"h{h}: pred_dir cua test_lock khong dung")
        test_receipt_sha = _sha(run / f"h{h}_test_pred_receipt.json", problems, f"h{h}")
        val_receipt_sha = _sha(run / f"h{h}_val_pred_receipt.json", problems, f"h{h}")
        if test_receipt_sha != rep.get("test_pred_receipt_sha256"):
            problems.append(f"h{h}: SHA receipt test khac report")
        if val_receipt_sha != rep.get("val_pred_receipt_sha256") or val_receipt_sha != el.get("val_pred_receipt_sha256"):
            problems.append(f"h{h}: SHA receipt validation khac report/eval-lock")
        trec = _load(run / f"h{h}_test_pred_receipt.json", problems, f"h{h}") or {}
        vrec = _load(run / f"h{h}_val_pred_receipt.json", problems, f"h{h}") or {}
        rows_rep = rep.get("rows") or {}
        if rows_rep.get("validation") is None or vrec.get("n_rows") is None or int(vrec["n_rows"]) != int(rows_rep["validation"]):
            problems.append(f"h{h}: n_rows cua receipt validation ({vrec.get('n_rows')}) != report.rows.validation ({rows_rep.get('validation')})")
        if rows_rep.get("test") is None or xl.get("n_rows") is None or int(xl["n_rows"]) != int(rows_rep["test"]):
            problems.append(f"h{h}: n_rows cua test-lock ({xl.get('n_rows')}) != report.rows.test ({rows_rep.get('test')})")
        t_entries = _receipt_checks(run, h, "test", trec, roles, xl.get("row_keys_sha256"), xl.get("n_rows"), locks.get("test_lock"), problems)
        v_entries = _receipt_checks(run, h, "validation", vrec, roles, el.get("val_row_keys_sha256"), rows_rep.get("validation"), None, problems)
        pure = rep.get("hgb_pure")
        if pure is None:
            if "hgb_pure" in (specs_r or {}):
                problems.append(f"h{h}: co vai tro hgb_pure nhung bao cao hgb_pure=None")
        else:
            if sha256_json(pure["params"]) != pure["params_sha256"] or feature_list_sha256(pure["features"]) != pure["features_sha256"] or len(pure["features"]) != pure["n_features"]:
                problems.append(f"h{h}: hgb_pure digest tham so/feature khong khop")
            if pure.get("tune_lock_sha256") != locks.get("tune_lock") or (specs_r or {}).get("hgb_pure", {}).get("model") != pure.get("model_name"):
                problems.append(f"h{h}: hgb_pure khong gan voi tune-lock/role->model da khoa")
            if pure.get("family") != "hgb_l1" or not (str(pure.get("model_name", "")).startswith("hgb_l1") or pure.get("model_name") == PIPELINE_FIXED):
                problems.append(f"h{h}: hgb_pure khong thuoc ho HGB-L1")
            _hgb_pure_vs_tune_lock(h, rep.get("branch"), pure, tl, problems)
            pure_receipts[h] = {"val": v_entries.get("hgb_pure"), "test": t_entries.get("hgb_pure"), "val_keys": vrec.get("row_keys_sha256"), "test_keys": trec.get("row_keys_sha256")}
        if rep.get("branch") == "cv":
            for arm in ("A", "B"):
                winner = ((el.get("champions") or {}).get(arm) or {}).get("winner")
                want = None if winner == "persistence" else winner
                if (specs_r or {}).get(f"champion_{arm}", {}).get("model") != want or (rep.get("champions") or {}).get(arm, {}).get("winner") != winner:
                    problems.append(f"h{h}: champion_{arm} khong khop eval-lock/report")
    # ---- manifests
    hp = _load(run / "hgb_pure_manifest.json", problems, "hgb_pure_manifest") if (run / "hgb_pure_manifest.json").is_file() else None
    snap = _load(run / "comparator_snapshot.json", problems, "comparator_snapshot") if (run / "comparator_snapshot.json").is_file() else None
    if hp is None or snap is None:
        problems.append("thieu hgb_pure_manifest.json hoac comparator_snapshot.json")
    else:
        want_h = sorted(str(h) for h in horizons)
        for nm, doc in (("hgb_pure_manifest", hp), ("comparator_snapshot", snap)):
            if sorted(doc.get("horizons", {})) != want_h:
                problems.append(f"{nm}: tap horizon {sorted(doc.get('horizons', {}))} != {want_h}")
            if doc.get("config_sha256") != run_manifest.get("config_sha256") or doc.get("dataset_name") != (run_manifest.get("dataset") or {}).get("dataset_name"):
                problems.append(f"{nm}: config/dataset khac run")
        for hs, entry in hp.get("horizons", {}).items():
            rep = reports.get(int(hs))
            if rep is None:
                continue
            if entry.get("status") != rep.get("status") or entry.get("hgb_pure") != rep.get("hgb_pure") or entry.get("branch") != rep.get("branch"):
                problems.append(f"h{hs}: hgb_pure_manifest khac bao cao (status/hgb_pure/branch)")
                continue
            locks = rep.get("locks") or {}
            if rep.get("status") == "ok" and (entry.get("tune_lock_sha256") != locks.get("tune_lock") or entry.get("eval_lock_sha256") != locks.get("eval_lock") or entry.get("test_lock_sha256") != locks.get("test_lock")):
                problems.append(f"h{hs}: hgb_pure_manifest khac khoa cua run")
            if rep.get("status") == "ok" and rep.get("hgb_pure") is not None:
                pr = pure_receipts.get(int(hs)) or {}
                for key, kind in (("val_pred_receipt_entry", "val"), ("test_pred_receipt_entry", "test")):
                    e, actual = entry.get(key), pr.get(kind)
                    base = "val_pred" if kind == "val" else "test_pred"
                    if not e or not actual or e.get("sha256") != actual.get("sha256") or e.get("role") != "hgb_pure" or e.get("path") != f"{base}/h{hs}/hgb_pure.parquet" or e.get("row_keys_sha256") != pr.get(f"{kind}_keys"):
                        problems.append(f"h{hs}: {key} khong khop receipt/tep that cua vai tro hgb_pure")
            elif entry.get("val_pred_receipt_entry") or entry.get("test_pred_receipt_entry"):
                problems.append(f"h{hs}: hgb_pure_manifest co receipt entry du cho horizon khong co hgb_pure")
        for hs, entry in snap.get("horizons", {}).items():
            rep = reports.get(int(hs))
            if rep is None:
                continue
            locks = rep.get("locks") or {}
            if (entry.get("status") == "ok") != (rep.get("status") == "ok" and not entry.get("missing_roles")) and rep.get("status") == "ok":
                problems.append(f"h{hs}: comparator_snapshot trang thai khac bao cao")
            if rep.get("status") != "ok":
                if entry.get("status") != "not_evaluable":
                    problems.append(f"h{hs}: horizon khong ok phai la not_evaluable trong snapshot")
                continue
            if entry.get("eval_lock_sha256") != locks.get("eval_lock") or entry.get("test_lock_sha256") != locks.get("test_lock") or entry.get("val_pred_receipt_sha256") != rep.get("val_pred_receipt_sha256"):
                problems.append(f"h{hs}: comparator_snapshot khac khoa/receipt cua run")
            if entry.get("scores_validation_only") != rep.get("comparator_scores_validation_only"):
                problems.append(f"h{hs}: scores_validation_only khac bao cao")
            if rep.get("branch") == "cv":
                el = _load(run / f"h{hs}_eval_lock.json", problems, f"h{hs}") or {}
                for arm in ("A", "B"):
                    role = (entry.get("roles") or {}).get(f"champion_{arm}")
                    winner = ((el.get("champions") or {}).get(arm) or {}).get("winner")
                    best = ((el.get("champions") or {}).get(arm) or {}).get("best")
                    key = "lift_vnd" if arm == "A" else "lift_log"
                    want_val = {"lift_vnd": 0.0, "lift_log": 0.0} if winner == "persistence" else (rep.get("comparator_scores_validation_only") or {}).get(winner)
                    if not role or role.get("model") != winner or role.get("validation") != want_val:
                        problems.append(f"h{hs}: comparator_snapshot champion_{arm} khac eval-lock/gia tri validation da niem phong")
                    elif winner != "persistence" and best is not None and not np.isclose(float(role["validation"][key]), float(best), rtol=1e-6, atol=1e-8):
                        problems.append(f"h{hs}: comparator_snapshot champion_{arm}.{key} khac gia tri khoa trong eval-lock")
        dumped = json.dumps(snap)
        if any(tok in dumped for tok in ("pred_price", "scored_from", '"test":')):
            problems.append("comparator_snapshot chua so lieu/tham chieu test")
    if journal_dir is not None or journal_root is not None:
        _journal_checks(Path(journal_dir) if journal_dir is not None else None, Path(journal_root) if journal_root is not None else None, run, horizons, reports, run_manifest, problems)
    if problems:
        raise RunVerificationError("run KHONG qua xac minh (cau truc): " + "; ".join(problems))
    return {"verified": True, "stage": "structure", "run_dir": str(run), "horizons": horizons, "statuses": {h: reports[h].get("status") for h in reports},
            "contract_complete": {h: reports[h].get("contract_complete") for h in reports}, "mode": run_manifest.get("mode"), "config_sha256": run_manifest.get("config_sha256")}


def verify_prediction_content(run_dir: Path | str, h: int, phase: str, roles: Iterable[str] | None = None) -> dict[str, Any]:
    """Doc NOI DUNG du doan cua cac role chi dinh (mac dinh moi role) o `phase` ('validation'|'test'). Goi `validation` chi sau TUNE-LOCK cua ho nhan; `test` chi sau seal cua ho nhan va chi role da khoa."""
    if phase not in PHASES:
        raise ValueError(f"phase khong biet: {phase!r}")
    run, problems = Path(run_dir), []
    rel_dir, receipt_file = PHASES[phase][0] + f"/h{h}", f"h{h}_{PHASES[phase][1]}.json"
    receipt = _load(run / receipt_file, problems, f"h{h} {phase}") or {"roles": []}
    wanted = list(roles) if roles is not None else [e["role"] for e in receipt["roles"]]
    by_role = {e["role"]: e for e in receipt["roles"] if isinstance(e, dict) and "role" in e}
    checked = []
    for role in wanted:
        e = by_role.get(role)
        if e is None:
            problems.append(f"h{h} {phase}: vai tro {role!r} khong co trong receipt")
            continue
        f = run / rel_dir / e["file"]
        if _sha(f, problems, f"h{h} {phase}") != e["sha256"]:
            problems.append(f"h{h} {phase}: SHA {e['file']} khac receipt")
            continue
        frame = pd.read_parquet(f)
        missing = [c for c in KEY_COLUMNS if c not in frame.columns]
        if missing or list(frame.columns) != [c for c in KEY_COLUMNS if c in frame.columns] + ["pred_price"]:
            problems.append(f"h{h} {phase}: {e['file']} sai cot (thieu khoa {missing}; cot {list(frame.columns)})")
            continue
        price = pd.to_numeric(frame["pred_price"], errors="coerce").to_numpy(float)
        if not np.issubdtype(frame["pred_price"].dtype, np.number) or not (np.isfinite(price).all() and (price > 0).all()):
            problems.append(f"h{h} {phase}: {e['file']} co pred_price khong huu han/khong duong")
        elif frame[KEY_COLUMNS].duplicated().any() or len(frame) != int(e["n"]):
            problems.append(f"h{h} {phase}: {e['file']} khoa trung hoac sai so hang")
        elif row_key_hash(frame[KEY_COLUMNS]) != receipt.get("row_keys_sha256"):
            problems.append(f"h{h} {phase}: khoa hang cua {e['file']} khac receipt")
        checked.append(role)
    if problems:
        raise RunVerificationError("noi dung du doan KHONG qua xac minh: " + "; ".join(problems))
    return {"verified": True, "horizon": h, "phase": phase, "roles": checked}


def verify_regression_run(run_dir: Path | str, *, check_transaction: bool = True, notebook_manifest: Path | str | None = None, journal_dir: Path | str | None = None,
                          journal_root: Path | str | None = None) -> dict[str, Any]:
    """structure + noi dung moi vai tro (validation VA test). Tra `verified` (toan ven) TACH khoi `contract_complete` (theo horizon)."""
    out = verify_run_structure(run_dir, check_transaction=check_transaction, notebook_manifest=notebook_manifest, journal_dir=journal_dir, journal_root=journal_root)
    for h, status in out["statuses"].items():
        if status == "ok":
            for phase in ("validation", "test"):
                verify_prediction_content(run_dir, h, phase)
    return {**out, "stage": "full"}
