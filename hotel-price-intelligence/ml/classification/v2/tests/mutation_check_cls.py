"""Kiem tra dot bien thu cong cho classification v2 (khong phai test pytest): sua MOT dong ma nguon, chay bo test, ghi nhan KILLED/SURVIVED, luon phuc hoi tep goc.

    python tests/mutation_check_cls.py [--only substring] [--out report.json] [--fast] [--check]   (chay tu goc `ml/` cua mirror)

Dot bien tuong duong (khong doi hanh vi) duoc danh dau `equivalent=True` voi ly do.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

WV2 = Path(__file__).resolve().parents[1]                 # ml/classification/v2
ML = WV2.parents[1]
PKG = WV2 / "cls_v2"

MUTANTS = [
    ("runner.py", 'if branch == "cv":\n        verify_candidate_set(cfg)', 'if branch == "cv":\n        pass', "bo kiem tap ung vien", False),
    ("runner.py", 'assert_all_classes(y_tr[fit], where=f"h{h} fold{k} fit")', 'pass', "bo kiem du lop fit", False),
    ("runner.py", 'complete = {f for f, info in selection["families"].items() if info.get("status") == "complete"}', 'complete = {f for f, info in selection["families"].items()}', "donor chap nhan ho incomplete", False),
    ("runner.py", 'donor_out = pick_donor(cv, selection, cfg) if h == 3 else None', 'donor_out = None', "khong ghim donor trong tune-lock h3", False),
    ("runner.py", 'panel_full = bool(panel.usable and panel.contract_complete and set(c2_v) == set(panel.members) and branch == "cv")', 'panel_full = bool(panel.usable and set(c2_v) == set(panel.members) and branch == "cv")', "panel full bo contract_complete", False),
    ("runner.py", 'roles_locked = verify_freeze(freeze, cfg) if freeze is not None else {champ_id: "champion"}', 'roles_locked = {a["model_id"]: a["role"] for a in allowlist}', "bo verify_freeze truoc test", False),
    ("runner.py", 'access.seal_predictions(receipt_sha)', 'pass', "bo seal", False),
    ("runner.py", 'if before_outcomes is not None:\n        before_outcomes()', 'if False:\n        before_outcomes()', "bo hook journal truoc nhan", False),
    ("runner.py", 'scored = {mid: read_proba(out_dir / pred_rel, mid, te_keys, receipt, tol=tol) for mid in sorted(roles_locked)}', 'scored = {mid: te_proba[mid] for mid in sorted(roles_locked)}', "cham test khong tu artifact da xac minh truoc marker", False),
    ("runner.py", 'report["test"] = {"opened": False, "outcomes_open_attempted": True}', 'report["test"] = {"opened": False}', "bo ghi outcomes_open_attempted sau marker", False),
    ("runner.py", 'same = comp_id in preds_te', 'same = True', "comparator vang o test van coi la same", False),
    ("runner.py", 'if h == 3 else None', 'if h in (1, 3) else None', "donor tinh o ca h1", False),
    ("runner.py", 'c2_v = panel.validation_directions(va, cur_v, thr)', 'c2_v = {}', "bo panel C2 validation", False),
    ("runner.py", 'champion = choose_champion(scores, cfg) if branch == "cv" else (scores[0] if scores else None)', 'champion = scores[0] if scores else None', "champion khong chon theo validation", False),
    ("../../../regression/v4/family_common/upstream_pin.py", 'names = (f"h{int(h)}.outcomes_opened.json", f"h{int(h)}.done.json")', 'names = (f"h{int(h)}.outcomes_opened.json",)', "guard: chi xet outcomes_opened (bo done)", False),
    ("../../../regression/v4/family_common/upstream_pin.py", 'if undetermined:', 'if False:', "guard: khong audit khi pham vi khong xac dinh duoc", False),
    ("../../../regression/v4/family_common/upstream_pin.py", 'if not marked:\n            continue', 'if False:\n            continue', "guard: khong bo qua thu muc khong co marker", False),
    ("../scripts/run_classification_v2.py", '(guard_other_identities(args.journal_root, journal.identity, hh), journal.open_outcomes(out_dir, hh))', '(journal.open_outcomes(out_dir, hh),)', "CLI hook khong kiem lai guard truoc marker", False),
    ("../../../regression/v4/family_common/upstream_pin.py", 'undetermined = other is None or any(not (isinstance(other.get(k), str) and other.get(k)) for k in _SCOPE_KEYS)', 'undetermined = other is None or any(k not in other for k in _SCOPE_KEYS)', "guard: bo kiem kieu/khong rong cua truong pham vi", False),
    ("../../../regression/v4/family_common/upstream_pin.py", 'if not undetermined and journal_dir_for(root, other).name != d.name:', 'if False:', "guard: bo kiem ten thu muc khop identity", False),
    ("panel.py", 'if up.get("notebook_manifest_sha256") is not None:', 'if False:', "panel bo kiem ban giao da ky", False),
    ("panel.py", 'except (PinError, RunVerificationError, OSError, ValueError, KeyError) as exc:\n            self.usable', 'except (RunVerificationError, OSError, ValueError, KeyError) as exc:\n            self.usable', "panel khong bat loi pin khi doc du doan", False),
    ("panel.py", 'report = load_pinned_json(run, h, f"h{h}_report.json", pin)', 'report = json.loads((run / f"h{h}_report.json").read_text(encoding="utf-8"))', "panel doc bao cao khong qua pin", False),
    ("panel.py", 'dict(eval_lock.get("role_specs") or {})', '{}', "panel khong lay role_specs tu eval-lock", False),
    ("panel.py", 'eval_lock = load_pinned_json(run, h, f"h{h}_eval_lock.json", pin)', 'eval_lock = json.loads((run / f"h{h}_eval_lock.json").read_text(encoding="utf-8"))', "panel doc eval-lock khong qua pin", False),
    ("../../../regression/v4/family_common/upstream_pin.py", 'if _sha_bytes(rec_bytes) != want_receipt_sha:', 'if False:', "pin: bo SHA byte receipt", False),
    ("../../../regression/v4/family_common/upstream_pin.py", 'if _sha_bytes(data) != entry["sha256"]:', 'if False:', "pin: bo SHA byte Parquet", False),
    ("../../../regression/v4/family_common/upstream_pin.py", 'if row_key_hash(frame[cols]) != row_key_hash(ek):', 'if False:', "pin: bo kiem khoa 1:1 voi khung dang chay", False),
    ("../scripts/run_classification_v2.py", 'if not smoke and (args.regression_notebook_manifest is None or args.regression_journal_root is None):', 'if False:', "CLI official khong bat buoc upstream da ky", False),
    ("../scripts/run_classification_v2.py", '                guard_other_identities(args.journal_root, journal.identity, h)\n                if check_pin(journal, h, panels[h].pin) == "outcomes_opened":', '                if check_pin(journal, h, panels[h].pin) == "outcomes_opened":', "CLI bo guard pham vi tien kiem", False),
    ("../scripts/run_classification_v2.py", 'if report.get("status") == "ok" and (report.get("test") or {}).get("opened") is True:', 'if True:', "CLI ghi done du horizon khong cham thanh cong", False),
    ("../scripts/run_classification_v2.py", 'if journal is not None and journal.state(h) == "outcomes_opened":\n                    if report.get', 'if False:\n                    if report.get', "CLI khong audit khi marker mo ma khong cham xong", False),
    ("data.py", 'allowed = {f"y_price_h{self.h}", f"y_direction_h{self.h}"} if purpose in ("train", "validation", "test_outcomes") else set()', 'allowed = {f"y_price_h{self.h}", f"y_direction_h{self.h}"}', "reader cho doc nhan o moi muc dich", False),
    ("data.py", 'if mismatch.any():', 'if False:', "bo doi chieu nhan luu", False),
    ("decision.py", 'elif delta < practical:', 'elif delta < 0:', "gate bo ngung 0.02", False),
    ("decision.py", 'elif not (ci95[0] > 0):', 'elif False:', "gate bo can duoi CI", False),
    ("decision.py", 'if tgate["passed"] and _recalls_ok(test.get("champion_summary_val")):', 'if tgate["passed"]:', "C3 bo recall validation", False),
    ("decision.py", 'if panel_state != "full":', 'if False:', "panel khong day du van cho C2/C3", False),
    ("panel.py", 'out[arr > threshold] = 2', 'out[arr >= threshold] = 2', "momentum khong strict", False),
    ("panel.py", 'if model is None and not routed:', 'if model is None:', "alias persistence gom routed", False),
    ("panel.py", 'tied.sort(key=lambda m: (-table[m]["mcc"], order.index(m)))', 'tied.sort(key=lambda m: (-table[m]["mcc"], -order.index(m)))', "comparator hoa khong theo thu tu panel", False),
    ("artifacts.py", 'if not np.array_equal(merged["pred_class"].to_numpy(np.int64), np.argmax(arr, axis=1)):', 'if False:', "artifact bo kiem argmax", False),
    ("artifacts.py", 'if _sha_file(path) != entry["sha256"]:', 'if False:', "artifact bo kiem SHA", False),
    ("verify_run.py", 'problems.append(f"h{h}: pin upstream khac run_manifest/report")', 'pass', "verifier bo kiem pin", False),
    ("verify_run.py", 'problems.append(f"{label}: tep thua {extra[:3]}")', 'pass', "verifier bo tep thua", False),
    ("verify_run.py", 'problems.append(f"{label}: {f.name} pred_class != argmax")', 'pass', "verifier bo argmax", False),
    ("verify_run.py", 'problems.append(f"journal h{h}: marker {kind} khong ghim dung {pin_file_name(h)}")', 'pass', "verifier bo marker ghim pin", False),
    ("config.py", 'if cfg["tuning"].get("sampling_strategy") != "paired_weight":', 'if False:', "config bo paired_weight", False),
    ("config.py", 'if {str(k): int(v) for k, v in cfg["budget"]["max_fits"].items()} != {"1": 71, "3": 49, "14": 1}:', 'if False:', "config bo max_fits", False),
    ("../scripts/build_colab_notebook.py", '{PurePosixPath(rel).parent.as_posix() for rel in files}', '{str(Path(rel).parent) for rel in files}', "builder: thu muc ma bang Path() (separator cua may build, loi cd2)", False),
    ("../scripts/build_colab_notebook.py", r'baseline[\"statuses\"], baseline[\"claim_levels\"]', r'baseline[\"statuses\"], baseline[\"classes\"]', "builder: cell chep doc khoa `classes` khong co trong ket qua verifier (loi cd2)", False),
]

FAST_TESTS = {
    "runner.py": ["test_cls_integration.py", "test_cls_cli.py", "test_cls_pin_binding.py"],
    "../../../regression/v4/family_common/upstream_pin.py": ["test_cls_pin_binding.py", "../../../regression/v4/tests/test_family_pin.py"],
    "../scripts/run_classification_v2.py": ["test_cls_pin_binding.py", "test_cls_cli.py"],
    "data.py": ["test_cls_units.py", "test_cls_integration.py"],
    "decision.py": ["test_cls_units.py"],
    "panel.py": ["test_cls_units.py", "test_cls_integration.py", "test_cls_pin_binding.py"],
    "artifacts.py": ["test_cls_units.py", "test_cls_verify.py"],
    "verify_run.py": ["test_cls_verify.py"],
    "config.py": ["test_cls_units.py"],
    "../scripts/build_colab_notebook.py": ["test_cls_builder.py"],
}


def run_tests(timeout: int, files: list[str] | None = None) -> tuple[bool, str]:
    targets = [f"classification/v2/tests/{f}" for f in files] if files else ["classification/v2/tests"]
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
