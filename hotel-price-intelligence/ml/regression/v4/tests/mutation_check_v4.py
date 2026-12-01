"""Kiem tra dot bien thu cong cho train-v4 (khong phai test pytest): sua MOT dong ma nguon, chay bo test, ghi nhan KILLED/SURVIVED, luon phuc hoi tep goc.

    python tests/mutation_check_v4.py [--only substring] [--out report.json]

Dot bien tuong duong (khong doi hanh vi) duoc danh dau `equivalent=True` voi ly do; con lai phai bi bat. Chay tu `ml/` (cwd) de pytest dung `pytest.ini` goc.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

V4 = Path(__file__).resolve().parents[1]
ML = V4.parents[1]
PKG = V4 / "reg_v4"

MUTANTS = [
    # --- locks.py
    ("locks.py", 'allowed = {"train": ("train", "tune_locked", "eval_locked", "test_locked"), "validation": ("tune_locked", "eval_locked", "test_locked"), "test": ()}[split]',
     'allowed = {"train": ("train", "tune_locked", "eval_locked", "test_locked"), "validation": ("tune_locked", "eval_locked", "test_locked"), "test": ("test_locked",)}[split]', "get(test) mo o test_locked", False),
    ("locks.py", 'allowed = {"train": ("train", "tune_locked", "eval_locked", "test_locked"), "validation": ("tune_locked", "eval_locked", "test_locked"), "test": ()}[split]',
     'allowed = {"train": ("train", "tune_locked", "eval_locked", "test_locked"), "validation": ("train", "tune_locked", "eval_locked", "test_locked"), "test": ()}[split]', "validation mo truoc TUNE-LOCK", False),
    ("locks.py", 'out = frame[[c for c in frame.columns if not is_outcome_column(str(c))]].copy()', 'out = frame[[c for c in frame.columns]].copy()', "test_features khong loai cot nhan", False),
    ("locks.py", 'out = frame[[c for c in frame.columns if not is_outcome_column(str(c))]].copy()', 'out = frame[[c for c in frame.columns if c != "y_true"]].copy()', "test_features chi loai y_true", False),
    ("locks.py", '        if self.sealed_receipt_sha256 is None:\n            raise AccessViolation("test_outcomes truoc khi niem phong du doan test")\n', '', "test_outcomes khong can seal", False),
    ("locks.py", '        if any(s == "test:outcomes" for _, s in self.log):\n            raise AccessViolation("nhan test da duoc mo mot lan (khong cham lan 2)")\n', '', "nhan test mo nhieu lan", False),
    ("locks.py", '        if self.sealed_receipt_sha256 is not None:\n            raise AccessViolation("du doan test da niem phong (khong cham lan 2 / khong niem phong lai)")\n', '', "seal hai lan", False),
    ("locks.py", '        if self.sealed_receipt_sha256 is not None:\n            raise AccessViolation("du doan test da niem phong; khong mo lai feature de du doan")\n', '', "mo lai feature sau seal", False),
    ("locks.py", 'if order[to] != order[self.stage] + 1:', 'if False:', "advance khong ep thu tu", False),
    ("locks.py", 'with open(path, "xb") as fh:', 'with open(path, "wb") as fh:', "write_lock ghi de", False),
    ("locks.py", '    if sha256_file(path) != entry["sha256"]:\n        raise LockError(f"SHA artifact du doan {role!r} khac receipt")\n', '', "doc artifact khong xac minh SHA", False),
    ("locks.py", '    if row_key_hash(frame[cols]) != row_key_hash(expected_keys[cols]):\n        raise LockError(f"khoa hang cua du doan {role!r} khong khop khoa da khoa")\n', '', "doc artifact khong xac minh khoa hang", False),
    ("locks.py", 'frame = keys[cols].astype(str).sort_values(cols, kind="mergesort").reset_index(drop=True)', 'frame = keys[cols].astype(str).reset_index(drop=True)', "row_key_hash phu thuoc thu tu", False),
    ("locks.py", 'if path.exists():\n        raise LockError(f"du doan da ton tai (khong ghi de): {path}")\n', 'if False:\n        pass\n', "write_test_prediction ghi de", False),
    ("locks.py", 'if isinstance(obj, float) and not np.isfinite(obj):\n        return None', 'if isinstance(obj, float) and not np.isfinite(obj):\n        return obj', "NaN trong khoa khong ve null", False),
    # --- contract.py
    ("contract.py", 'per_axis.append([values[j] for j in range(max(0, i - 1), min(len(values), i + 2))])', 'per_axis.append([values[j] for j in range(max(0, i - 2), min(len(values), i + 3))])', "luoi +-2 hang xom", False),
    ("contract.py", 'mask = np.array([x in seen for x in hotels[va]], bool)', 'mask = np.array([True for x in hotels[va]], bool)', "OOF tinh ca hotel chua thay", True),
    ("contract.py", 'target_ok = bool((fit_dates + pd.Timedelta(days=h)).max() < val_dates.min())', 'target_ok = True', "preflight bo qua kiem tra nhan ro ri", True),
    ("contract.py", 'if rec["fit_days"] < int(pf["fit_days_min"]):', 'if False:', "bo nguong fit_days", False),
    ("contract.py", 'if oof_hotels < int(pf["oof_hotels_min"]):', 'if False:', "bo nguong oof_hotels", False),
    ("contract.py", 'r.get("branch") == "cv" and r.get("status") == "ok"', 'r.get("status") == "ok"', "donor chap nhan nhanh khong CV", False),
    ("contract.py", 'if 7 in hs:\n            raise ModeError("h7 khong duoc chay o mode official (Amendment 1); dung --mode research_h7")', 'if False:\n            pass', "official cho phep h7 (guard thua: kiem tap horizon ngay sau van tu choi)", True),
    ("contract.py", 'if _dataset_content_sha(meta) != pin["content_sha256"]:', 'if False:', "pin bo kiem tra content SHA", False),
    ("contract.py", 'if bound > int(grid["max_configs"]):', 'if False:', "bo kiem tra cap luoi", False),
    # --- data.py
    ("data.py", 'return (frame[frame["hotel_id"].isin(self._train_hotels)].copy() if self._primary() else frame)', 'return frame', "bo loc primary (validation)", False),
    ("data.py", 'keep = frame[f"label_usable_h{h}"].fillna(False).astype(bool) & frame[f"y_price_h{h}"].notna() & (frame["current_price"] > 0) & (frame[f"y_price_h{h}"] > 0)', 'keep = frame[f"y_price_h{h}"].notna()', "bo loc label_usable/gia duong", False),
    # --- campaign.py
    ("campaign.py", 'return [h for h in sorted(horizons) if h not in fixed] + [h for h in sorted(horizons) if h in fixed]', 'return sorted(horizons, reverse=True)', "FIXED chay truoc CV", False),
    # --- runner.py
    ("runner.py", 'price = read_test_prediction(pred_dir, role, te_keys, receipt)', 'price = price_from_z(cur_te, z_role[role], label="x")', "cham tu estimator thay vi artifact", False),
    ("runner.py", '    access.seal_predictions(receipt_sha)\n', '', "khong niem phong du doan", False),
    ("runner.py", 'te_feat = aligned_to(access.test_features(), te_keys)', 'te_feat = aligned_to(access.test_outcomes(), te_keys)', "du doan bang frame co nhan", False),
    ("runner.py", 'scores_a = {c["candidate_id"]: (c["pooled"]["lift_vnd"] if c["pooled"] else None) for c in entry["candidates"]}', 'scores_a = {c["candidate_id"]: (c["pooled"]["lift_log"] if c["pooled"] else None) for c in entry["candidates"]}', "tam luoi theo scorer B", False),
    ("runner.py", 'if index == 0 and not res.get("cache_hit"):', 'if False:', "bo du phong ngan sach pilot", True),
    ("runner.py", 'if ledger.over_budget():\n                    entry.update(status="incomplete", reason="time_budget_exceeded_in_grid")', 'if False:\n                    entry.update(status="incomplete", reason="time_budget_exceeded_in_grid")', "luoi bo qua ngan sach", True),
    ("runner.py", 'if entry["status"] == "pending":\n                pool = pool + new', 'pool = pool + new', "pool doi sang luoi khi incomplete", True),
    ("runner.py", 'report["locks"]["tune_lock"] = access.advance("tune_locked", "tune_lock", _stable(tune_payload), out_dir / f"h{h}_tune_lock.json")\n    report["families"]', 'report["locks"]["tune_lock"] = access.advance("tune_locked", "tune_lock", {"x": 1}, out_dir / f"h{h}_tune_lock.json")\n    report["families"]', "tune-lock khong ghim lua chon", False),
    ("runner.py", 'specs[cfg["test_lock"]["hgb_pure_name"]] = {"model": hgb_pure["model_name"], "routed": False}', 'pass', "thieu vai tro hgb_pure", False),
    ("runner.py", 'if hgb_cand is not None and hgb_cand.status == "ok" and hgb_cand.name in pool_models:', 'if False:', "hgb_pure luon None", False),
    ("runner.py", 'models[PIPELINE_FIXED] = _Model(PIPELINE_FIXED, "hgb_l1", (lambda p=donor["hgb_l1_params"]: build_estimator(hspec, p, seed=seed)), "tree", donor["hgb_l1_params"], "fixed_pipeline")', 'models[PIPELINE_FIXED] = _Model(PIPELINE_FIXED, "hgb_l1", (lambda p=donor["hgb_l1_params"]: build_estimator(hspec, p, seed=seed)), "tree_block", donor["hgb_l1_params"], "fixed_pipeline")', "FIXED dung khoi ty le", True),
    # --- moi (GPT 30): reader theo muc dich, quan the khoa, journal, cache, deadline, vai tro
    ("data.py", 'if c.startswith("y_") and c not in y_allowed:', 'if False:', "reader cho doc y_* ngoai muc dich", False),
    ("data.py", 'frame = self._read("test_features", "test", list(self._non_outcome))', 'frame = self._read("test_features", "test", list(self._non_outcome) + self._own)', "test_features doc them cot nhan", False),
    ("data.py", 'frame = self._read("test_keys", "test", self._test_population_columns())', 'frame = self._read("test_keys", "test", self._test_population_columns() + [f"y_price_h{self.h}"])', "test_keys doc gia dich", False),
    ("data.py", 'if not (np.isfinite(y).all() and (y > 0).all()):', 'if False:', "outcomes (reader) khong kiem gia dich huu han/duong", False),
    ("locks.py", 'if have != row_key_hash(self._locked_keys):', 'if False:', "outcomes khong doi chieu quan the voi khoa", False),
    ("locks.py", 'if self._locked_keys is not None:\n            raise AccessViolation("test_keys da duoc doc (khoa hang chi chot mot lan)")', 'if False:\n            pass', "test_keys doc nhieu lan", False),
    ("locks.py", 'if not (np.isfinite(y).all() and (y > 0).all()):', 'if False:', "SplitAccess khong kiem gia dich", False),
    ("locks.py", 'if self._locked_keys is None:\n            raise AccessViolation("test_features truoc test_keys (khoa hang chua chot)")', 'if False:\n            pass', "features truoc keys", False),
    ("journal.py", 'with open(path, "x", encoding="utf-8") as fh:\n                fh.write(json.dumps(payload', 'with open(path, "w", encoding="utf-8") as fh:\n                fh.write(json.dumps(payload', "marker journal ghi de", False),
    ("journal.py", 'if self.state(h) != "none":\n            raise AuditRequired', 'if False:\n            raise AuditRequired', "open_outcomes khong chan khi da co marker", False),
    ("journal.py", '            if want != got:\n                raise JournalError(f"dong bo journal that bai (SHA khac): {rel}")', '            if False:\n                pass', "journal khong xac minh SHA sau copy", False),
    ("campaign.py", 'if state == "outcomes_opened":\n            raise AuditRequired', 'if False:\n            raise AuditRequired', "campaign bo qua marker outcomes_opened", False),
    ("campaign.py", 'before_outcomes=((lambda hh=h: journal.open_outcomes(out_dir, hh)) if journal is not None else None))', 'before_outcomes=None)', "campaign khong goi hook journal", False),
    ("runner.py", 'and valid_cv_result(result, self.n_folds)', 'and True', "cache khong kiem schema", False),
    ("runner.py", 'payload.get("result_sha256") == sha256_json(result) and', 'True and', "cache khong kiem digest", False),
    ("runner.py", '"train_rows": rows["train"], "train_digest": train_digest,', '"train_rows": rows["train"], "train_digest": 0,', "cache khong gan train digest", False),
    ("runner.py", '"preflight_sha256": pf["sha256"], "train_digest": train_digest, "fold_digest": fold_digest,', '"preflight_sha256": pf["sha256"], "train_digest": 0, "fold_digest": fold_digest,', "tune-lock khong ghim train digest", False),
    ("runner.py", '"dataset_content_sha256": (dataset or {}).get("samples_content_sha256"),', '"dataset_content_sha256": None,', "cache khong gan dataset SHA", False),
    ("runner.py", '"lineage_aggregate": (provenance or {}).get("aggregate_sha256"), "env_fingerprint": (env_status or {}).get("fingerprint")}', '"lineage_aggregate": None, "env_fingerprint": None}', "cache khong gan lineage/env", False),
    ("runner.py", '    if ledger.over_budget():\n        m.status, m.reason = "skipped", "time_budget_exceeded"', '    if False:\n        m.status, m.reason = "skipped", "time_budget_exceeded"', "fit khong kiem deadline", False),
    ("runner.py", '    if ledger.over_budget():\n        out.update(status="incomplete", reason="time_budget_exceeded_after_last_candidate")\n        return out', '    if False:\n        out.update(status="incomplete", reason="time_budget_exceeded_after_last_candidate")\n        return out', "control khong kiem deadline sau ung vien cuoi", False),
    ("runner.py", '        if entry["status"] == "pending" and ledger.over_budget():\n            entry.update(status="incomplete", reason="time_budget_exceeded_after_last_candidate")', '        if False:\n            entry.update(status="incomplete", reason="time_budget_exceeded_after_last_candidate")', "ho khong kiem deadline sau ung vien cuoi", False),
    ("runner.py", '        if ledger.over_budget():                                                      # het ngan sach: khong fit them', '        if False:                                                      # het ngan sach: khong fit them', "null khong kiem deadline", False),
    ("runner.py", '                specs[f"finalist:{fam}:{arm}"] = {"model": n, "routed": False}', '                pass', "thieu vai tro finalist", False),
    ("runner.py", '            specs[f"control:{n}"] = {"model": n, "routed": False}', '            pass', "thieu vai tro control", False),
    ("runner.py", '        specs["ablation:ratio1"] = {"model": ablation_model.name, "routed": False}', '        pass', "thieu vai tro ablation", False),
    ("runner.py", '        for name in CONTROL_NAMES:\n            if name not in cfg["controls"]:\n                continue', '        for name in ("hgb_l2", "xgb_l2", "rf_l2"):\n            if name not in cfg["controls"]:\n                continue', "FIXED bo Ridge", False),
    ("campaign.py", 'roles = {f"champion_{a}": {"model": c, "validation": (r["comparator_scores_validation_only"].get(c) if c and c != "persistence" else {"lift_vnd": 0.0, "lift_log": 0.0})} for a, c in champs.items()}', 'roles = {f"champion_{a}": {"model": c, "validation": {"lift_vnd": 0.0, "lift_log": 0.0}} for a, c in champs.items()}', "snapshot khong dung diem validation", False),
    # --- GPT 32: journal attempt bat bien, marker tu kiem, hop dong theo danh sach dang ky, digest cache
    ("journal.py", 'attempt = uuid.uuid4().hex\n        shas = self._copy_attempt(run_dir, rels, self.dir / f"h{int(h)}" / "pre_outcomes" / attempt)', 'attempt = "fixed"\n        shas = self._copy_attempt(run_dir, rels, self.dir / f"h{int(h)}" / "pre_outcomes" / attempt)', "journal pre_outcomes dung thu muc co dinh", False),
    ("journal.py", 'attempt = uuid.uuid4().hex\n        shas = self._copy_attempt(run_dir, rels, self.dir / f"h{int(h)}" / "final" / attempt)', 'attempt = "fixed"\n        shas = self._copy_attempt(run_dir, rels, self.dir / f"h{int(h)}" / "final" / attempt)', "journal final dung thu muc co dinh", False),
    ("journal.py", 'attempt_dir = self._verify_attempt(marker, "final")\n        for rel in marker["files"]:', 'attempt_dir = self.dir / f"h{int(marker[\'horizon\'])}" / "final" / str(marker["attempt"])\n        for rel in marker["files"]:', "restore khong kiem attempt", False),
    ("journal.py", 'if payload.get("marker_sha256") != sha256_json(body):', 'if False:', "marker khong kiem self-hash", False),
    ("journal.py", 'if body.get("identity_sha256") != self.identity_sha256 or int(body.get("horizon", -1)) != int(h) or body.get("kind") != kind:', 'if False:', "marker khong kiem identity", False),
    ("runner.py", 'if undefined:                                                                                # da chay du cau hinh nhung KHONG co winner', 'if False:                                                                                # x', "ho hoan tat khi thieu winner", False),
    ("runner.py", 'if cfg["ablation"]["enabled"] and (report.get("ablation") or {}).get("status") != "evaluated":', 'if False:', "contract bo qua ablation", False),
    ("runner.py", 'if (report.get("deadline") or {}).get("exceeded_before_eval_lock"):', 'if False:', "contract bo qua qua-han cuoi", False),
    ("runner.py", 'expected = [PIPELINE_FIXED] + [n for n in CONTROL_NAMES if n in cfg["controls"]]', 'expected = [PIPELINE_FIXED]', "contract FIXED bo qua control", False),
    ("runner.py", 'train_digest = _array_digest(row_key_hash(tr_df), ytr, ctr, ztr, mats_tr["tree"])', 'train_digest = _array_digest(row_key_hash(tr_df))', "cache train digest yeu", False),
    ("runner.py", 'fold_digest = _array_digest(*[np.asarray(ix, dtype="<i8") for pair in folds for ix in pair])', 'fold_digest = _array_digest("x")', "cache fold digest yeu (tuong duong: chi so fold la ham cua ngay trong train_digest + config SHA + n_folds, deu da nam trong khoa)", True),
    ("verify_run.py", '            _hgb_pure_vs_tune_lock(h, rep.get("branch"), pure, tl, problems)\n', '            pass\n', "verifier bo kiem hgb_pure vs TUNE-LOCK", False),
    ("verify_run.py", 'if rows_rep.get("validation") is None or vrec.get("n_rows") is None or int(vrec["n_rows"]) != int(rows_rep["validation"]):', 'if False:', "verifier bo so n_rows validation voi report", False),
    ("verify_run.py", 'if rows_rep.get("test") is None or xl.get("n_rows") is None or int(xl["n_rows"]) != int(rows_rep["test"]):', 'if False:', "verifier bo so n_rows test voi report", False),
    ("verify_run.py", 'if journal_dir is not None and jd.name != identity_sha256_of(ident)[:20]:', 'if False:', "verifier nhan thu muc journal bat ky", False),
    ("verify_run.py", 'journal = Journal(jd.parent, ident, readonly=True)', 'journal = Journal(jd.parent, ident)', "verifier mo journal CO ghi (mkdir)", False),
    ("verify_run.py", 'if declared.get("identity") != ident or declared.get("identity_sha256") != identity_sha256_of(ident) or declared.get("dir_name") != identity_sha256_of(ident)[:20]:', 'if False:', "verifier bo doi chieu khoi journal cua run", False),
    ("verify_run.py", 'if (journal_dir is None) == (journal_root is None):', 'if False:', "verifier nhan ca hai/khong cai nao cua journal", False),
    ("verify_run.py", 'ident = make_identity(mode=run_manifest.get("mode"), config_sha256=run_manifest.get("config_sha256"), dataset_name=dataset.get("dataset_name"),', 'ident = make_identity(mode=run_manifest.get("mode"), config_sha256=None, dataset_name=dataset.get("dataset_name"),', "verifier identity bo config", False),
    ("verify_run.py", 'dataset_content_sha256=dataset.get("samples_content_sha256"), lineage_aggregate_sha256=agg, family=FAMILY_REGRESSION_V4)', 'dataset_content_sha256=dataset.get("samples_content_sha256"), lineage_aggregate_sha256=None, family=FAMILY_REGRESSION_V4)', "verifier identity bo lineage", False),
    ("verify_run.py", 'elif entry.get("params") != pure.get("params") or donor.get("hgb_l1_params") != pure.get("params"):', 'elif False:', "verifier FIXED khong so params voi khoa", False),
    ("verify_run.py", 'elif fin.get("family") != "hgb_l1" or fin.get("params") != pure.get("params"):', 'elif False:', "verifier cv khong so params voi finalist", False),
    ("verify_run.py", 'if not winner or fin is None or pure.get("model_name") != winner:', 'if False:', "verifier cv khong so ten voi winner A", False),
    ("journal.py", 'if not ident_path.is_file():\n                raise JournalError(f"journal khong ton tai (che do chi doc, khong tao): {self.dir}")', 'if False:\n                pass', "journal readonly khong yeu cau ton tai", False),
    ("journal.py", 'if self.readonly:\n            raise JournalError("journal chi doc: khong ghi attempt")\n', '', "journal readonly cho ghi attempt", False),
    ("journal.py", 'if self.readonly:\n            raise JournalError("journal chi doc: khong ghi marker")\n', '', "journal readonly cho ghi marker", False),
]


FAST_TESTS = {
    "locks.py": ["test_v4_locks.py", "test_v4_runner.py", "test_v4_campaign.py"],
    "contract.py": ["test_v4_contract.py", "test_v4_runner.py"],
    "data.py": ["test_v4_campaign.py", "test_v4_locks.py"],
    "journal.py": ["test_v4_journal.py", "test_v4_verify_run.py"],
    "campaign.py": ["test_v4_campaign.py", "test_v4_journal.py", "test_v4_roles_cache_deadline.py"],
    "runner.py": ["test_v4_runner.py", "test_v4_roles_cache_deadline.py", "test_v4_campaign.py", "test_v4_journal.py"],
    "verify_run.py": ["test_v4_verify_run.py"],
}


def run_tests(timeout: int, files: list[str] | None = None) -> tuple[bool, str]:
    targets = [f"regression/v4/tests/{f}" for f in files] if files else ["regression/v4/tests"]
    proc = subprocess.run([sys.executable, "-X", "utf8", "-B", "-m", "pytest", *targets, "-q", "-x", "-p", "no:cacheprovider", "--no-header"], cwd=str(ML), capture_output=True,
                          text=True, timeout=timeout, env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
    return proc.returncode == 0, (proc.stdout + proc.stderr)[-400:]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--fast", action="store_true", help="moi dot bien chay tap test lien quan truoc; chi khi song sot moi chay ca bo")
    ap.add_argument("--check", action="store_true", help="chi kiem moi mau dot bien khop dung 1 lan (khong chay test)")
    args = ap.parse_args()
    if args.check:
        bad = []
        for file, old, new, label, _ in MUTANTS:
            n = (PKG / file).read_bytes().decode("utf-8").replace("\r\n", "\n").count(old)
            if n != 1:
                bad.append((file, label, n))
        print("NOT_APPLIED:", bad if bad else "none", f"({len(MUTANTS)} mutants)")
        return 1 if bad else 0
    ok_base, tail = run_tests(args.timeout)
    if not ok_base:
        print("BASELINE FAIL (bo test phai xanh truoc khi dot bien):\n" + tail)
        return 2
    results = []
    for file, old, new, label, equivalent in MUTANTS:
        if args.only and not any(tok and (tok in label or tok in file) for tok in args.only.split("|")):
            continue
        path = PKG / file
        original = path.read_bytes()
        text = original.decode("utf-8").replace("\r\n", "\n")                                   # tep co the CRLF (Windows): so khop tren ban LF, phuc hoi dung byte goc
        if text.count(old) != 1:
            results.append({"file": file, "label": label, "status": "NOT_APPLIED", "count": text.count(old)})
            print(f"[NOT_APPLIED x{text.count(old)}] {file}: {label}")
            continue
        started = time.time()
        try:
            path.write_bytes(text.replace(old, new).encode("utf-8"))
            passed, tail = run_tests(args.timeout, FAST_TESTS.get(file) if args.fast else None)
            if passed and args.fast:                                                       # song sot o tap con => kiem lai voi TOAN BO bo test truoc khi ket luan
                passed, tail = run_tests(args.timeout)
        finally:
            path.write_bytes(original)
        status = "SURVIVED" if passed else "KILLED"
        results.append({"file": file, "label": label, "status": status, "equivalent": equivalent, "seconds": round(time.time() - started, 1), "evidence": "" if passed else tail[-160:]})
        print(f"[{status}{' (equiv)' if equivalent and passed else ''}] {file}: {label}", flush=True)
    summary = {"total": len(results), "killed": sum(r["status"] == "KILLED" for r in results), "survived": [r for r in results if r["status"] == "SURVIVED" and not r.get("equivalent")],
               "equivalent_survivors": [r for r in results if r["status"] == "SURVIVED" and r.get("equivalent")], "not_applied": [r for r in results if r["status"] == "NOT_APPLIED"], "results": results}
    if args.out:
        args.out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nKILLED {summary['killed']}/{summary['total']}; SURVIVED(non-equivalent) {len(summary['survived'])}; equivalent-survivors {len(summary['equivalent_survivors'])}; not_applied {len(summary['not_applied'])}")
    return 0 if not summary["survived"] and not summary["not_applied"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
