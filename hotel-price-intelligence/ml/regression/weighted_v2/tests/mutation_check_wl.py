"""Kiem tra dot bien thu cong cho weighted_v2 (khong phai test pytest): sua MOT dong ma nguon, chay bo test, ghi nhan KILLED/SURVIVED, luon phuc hoi tep goc.

    python tests/mutation_check_wl.py [--only substring] [--out report.json] [--fast] [--check]

Dot bien tuong duong (khong doi hanh vi) duoc danh dau `equivalent=True` voi ly do. Chay tu goc `ml/` cua mirror (cwd) de pytest tim `regression/weighted_v2/tests`.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

WV2 = Path(__file__).resolve().parents[1]
ML = WV2.parents[1]
PKG = WV2 / "wl_v2"
V4 = WV2.parent / "v4"

MUTANTS = [
    ("runner.py", 'if not par_v["passed"]:', 'if False:', "parity validation khong bat", False),
    ("runner.py", 'if not par_t["passed"]:', 'if False:', "parity test khong bat", False),
    ("runner.py", 'test_roles = list(TEST_ROLES) if verdict["class"] in ("C1", "C2") else []', 'test_roles = list(TEST_ROLES)', "lop C0 van mo TEST", False),
    ("runner.py", 'if not all(repro.values()):', 'if False:', "probe tat dinh khong bat", False),
    ("runner.py", 'for a in alphas:                                                                 # alpha=1 cung la REFIT', 'for a in [x for x in alphas if x != 1.0]:                                          # alpha=1 cung la REFIT', "baseline OOF khong refit alpha=1 tung fold", False),
    ("runner.py", '"claim_ready": False', '"claim_ready": True', "claim_ready true", False),
    ("runner.py", 'report["locks"]["eval_lock"] = access.advance("eval_locked", "eval_lock", eval_payload, out_dir / f"h{h}_eval_lock.json")', 'report["locks"]["eval_lock"] = "x"', "bo EVAL-LOCK", False),
    ("runner.py", 'access.seal_predictions(receipt_sha)', 'pass', "bo seal", False),
    ("runner.py", 'price_win = read_test_prediction(pred_dir, "weighted_alpha_star", te_keys, receipt)', 'price_win = test_prices["weighted_alpha_star"]', "cham test khong tu artifact da xac minh truoc marker", False),
    ("runner.py", 'cmp_t = compare_to_baseline(y_te, cur_o_te, price_up_te, price_win, changed_te, tol_rel=tol_rel, threshold=thr)', 'cmp_t = compare_to_baseline(y_te, cur_o_te, price_ctrl, price_win, changed_te, tol_rel=tol_rel, threshold=thr)', "baseline test = control thay vi hgb_pure upstream", False),
    ("runner.py", 'report["test"] = {**report["test"], "outcomes_open_attempted": True}', 'pass', "bo ghi outcomes_open_attempted sau marker", False),
    ("runner.py", '"validation_status": {"guard_passed": guards_pass, "ci": (ci_hotel or {}).get("status") if ci_hotel else None}, "diagnostics": val_diagnostics}', '"validation_status": {"guard_passed": guards_pass, "ci": (ci_hotel or {}).get("status") if ci_hotel else None}, "diagnostics": {}}', "bo chan doan validation", False),
    ("runner.py", '"ones_vs_alpha1": ones_vs_alpha1,\n                        "diagnostics": oof_diagnostics}', '"ones_vs_alpha1": ones_vs_alpha1,\n                        "diagnostics": {}}', "bo chan doan OOF", False),
    ("runner.py", '"diagnostics": {"weighted_vs_hgb_pure": diagnostic_bundle(', '"diagnostics": {"weighted_vs_hgb_pure_x": diagnostic_bundle(', "bo chan doan TEST", False),
    ("runner.py", 'if before_outcomes is not None:\n        before_outcomes()', 'if False:\n        before_outcomes()', "bo hook journal truoc nhan", False),
    ("upstream.py", 'if summary.get("mode") != up_cfg["mode"]:', 'if False:', "upstream bo kiem mode", False),
    ("upstream.py", 'if summary.get("config_sha256") != up_cfg["config_sha256"]:', 'if False:', "upstream bo kiem config sha", False),
    ("upstream.py", 'if branch != up_cfg["required_branch"] or not pure:', 'if not pure:', "upstream bo kiem nhanh cv", False),
    ("upstream.py", 'if pure.get("matrix") != up_cfg["matrix"] or pure.get("family") != "hgb_l1" or int(pure.get("n_features", -1)) != len(features) or pure.get("features_sha256") != feature_list_sha256(features):', 'if False:', "upstream bo kiem ma tran/feature", False),
    ("upstream.py", 'verify_prediction_content(self.run_dir, self.h, phase, roles=[ROLE])', 'pass', "upstream bo xac minh noi dung (tuong duong: `load_pinned_prediction` da lam dung cac kiem tra noi dung cua `verify_prediction_content`: cot/huu han>0/trung khoa/n/row_keys; lenh goi con lai la du phong)", True),
    ("../../v4/family_common/upstream_pin.py", 'names = (f"h{int(h)}.outcomes_opened.json", f"h{int(h)}.done.json")', 'names = (f"h{int(h)}.outcomes_opened.json",)', "guard: chi xet outcomes_opened (bo done)", False),
    ("../../v4/family_common/upstream_pin.py", 'if undetermined:', 'if False:', "guard: khong audit khi pham vi khong xac dinh duoc", False),
    ("../../v4/family_common/upstream_pin.py", 'if not marked:\n            continue', 'if False:\n            continue', "guard: khong bo qua thu muc khong co marker", False),
    ("../scripts/run_weighted_v2.py", '(guard_other_identities(args.journal_root, journal.identity, hh), journal.open_outcomes(out_dir, hh))', '(journal.open_outcomes(out_dir, hh),)', "CLI hook khong kiem lai guard truoc marker", False),
    ("../../v4/family_common/upstream_pin.py", 'undetermined = other is None or any(not (isinstance(other.get(k), str) and other.get(k)) for k in _SCOPE_KEYS)', 'undetermined = other is None or any(k not in other for k in _SCOPE_KEYS)', "guard: bo kiem kieu/khong rong cua truong pham vi", False),
    ("../../v4/family_common/upstream_pin.py", 'if not undetermined and journal_dir_for(root, other).name != d.name:', 'if False:', "guard: bo kiem ten thu muc khop identity", False),
    ("upstream.py", 'if up_cfg.get("notebook_manifest_sha256") is not None:', 'if False:', "upstream bo kiem ban giao da ky", False),
    ("upstream.py", 'policy = (eval_lock.get("routing") or {}).get(pure["model_name"])', 'policy = None', "routing khong doc tu eval-lock da ghim", False),
    ("../../v4/family_common/upstream_pin.py", 'if _sha_bytes(rec_bytes) != want_receipt_sha:', 'if False:', "pin: bo SHA byte receipt", False),
    ("../../v4/family_common/upstream_pin.py", 'if entry is None or {k: entry.get(k) for k in ("file", "sha256", "n")} != {k: want_entry.get(k) for k in ("file", "sha256", "n")}:', 'if entry is None:', "pin: bo doi chieu muc receipt voi pin", False),
    ("../../v4/family_common/upstream_pin.py", 'if _sha_bytes(data) != entry["sha256"]:', 'if False:', "pin: bo SHA byte Parquet", False),
    ("../../v4/family_common/upstream_pin.py", 'if frame[cols].duplicated().any() or len(frame) != int(entry["n"]) or row_key_hash(frame[cols]) != receipt.get("row_keys_sha256"):', 'if False:', "pin: bo kiem trung khoa/so hang/khoa receipt", False),
    ("../../v4/family_common/upstream_pin.py", 'if not np.issubdtype(frame["pred_price"].dtype, np.number) or not (np.isfinite(price).all() and (price > 0).all()):', 'if False:', "pin: bo kiem gia huu han duong", False),
    ("../../v4/family_common/upstream_pin.py", 'if row_key_hash(frame[cols]) != row_key_hash(ek):', 'if False:', "pin: bo kiem khoa 1:1 voi khung dang chay", False),
    ("../../v4/family_common/upstream_pin.py", 'if merged["pred_price"].isna().any():', 'if False:', "pin: bo kiem thieu hang sau ghep (du phong sau kiem khoa 1:1)", True),
    ("../../v4/family_common/upstream_pin.py", 'if _sha_bytes(nb_bytes) != expected.get("notebook_manifest_sha256"):', 'if False:', "ky: bo SHA NOTEBOOK_MANIFEST", False),
    ("../../v4/family_common/upstream_pin.py", 'if lineage.get("aggregate_sha256") != expected.get("lineage_aggregate_sha256"):', 'if False:', "ky: bo lineage aggregate", False),
    ("../../v4/family_common/upstream_pin.py", 'if ds.get("dataset_name") != dataset_meta.get("dataset_name") or ds.get("samples_content_sha256") != dataset_meta.get("samples_content_sha256"):', 'if False:', "ky: bo kiem dataset upstream == dataset dang train", False),
    ("../../v4/family_common/upstream_pin.py", 'if any(other.get(k) != identity.get(k) for k in _SCOPE_KEYS):', 'if True:', "guard: khong bao gio audit sibling cung pham vi", False),
    ("../../v4/family_common/upstream_pin.py", 'if any(other.get(k) != identity.get(k) for k in _SCOPE_KEYS):', 'if False:', "guard: bo gioi han pham vi (audit ca sibling khac ho/mode/dataset)", False),
    ("../scripts/run_weighted_v2.py", 'if not smoke and (args.regression_notebook_manifest is None or args.regression_journal_root is None):', 'if False:', "CLI official khong bat buoc upstream da ky", False),
    ("../scripts/run_weighted_v2.py", '                guard_other_identities(args.journal_root, journal.identity, h)\n                if check_pin(journal, h, ups[h].pin) == "outcomes_opened":', '                if check_pin(journal, h, ups[h].pin) == "outcomes_opened":', "CLI bo guard pham vi tien kiem", False),
    ("../scripts/run_weighted_v2.py", 'if report.get("status") == "ok" and (report.get("test") or {}).get("opened") is True:', 'if True:', "CLI ghi done du horizon khong cham thanh cong", False),
    ("../scripts/run_weighted_v2.py", 'if journal is not None and journal.state(h) == "outcomes_opened":\n                if report.get', 'if False:\n                if report.get', "CLI khong audit khi marker mo ma khong cham xong", False),
    ("verify_run.py", 'problems.append(f"h{h}: pin upstream khac run_manifest/report")', 'pass', "verifier bo kiem pin", False),
    ("verify_run.py", 'problems.append(f"{label}: tep thua {extra[:3]}")', 'pass', "verifier bo tep thua", False),
    ("verify_run.py", 'problems.append(f"h{h}: test_roles trong eval-lock ({roles}) khong khop test.opened ({test.get(\'opened\')})")', 'pass', "verifier bo kiem test_roles vs opened", False),
    ("verify_run.py", 'problems.append(f"h{h}: co test-lock du khi lop {classes[h]} khong mo test")', 'pass', "verifier bo test-lock du", False),
    ("verify_run.py", 'problems.append(f"journal h{h}: marker {kind} khong ghim dung {pin_file_name(h)}")', 'pass', "verifier bo kiem marker ghim pin", False),
    ("config.py", 'if alphas != [1.0, 2.0, 4.0, 8.0]:', 'if False:', "config bo kiem alphas", False),
    ("config.py", 'if {str(k): int(v) for k, v in cfg["budget"]["fit_limits"].items()} != {"1": 19, "3": 14}:', 'if False:', "config bo kiem fit_limits", False),
    ("fitting.py", 'if limit is not None and self.count(h) + 1 > limit:', 'if False:', "ledger khong chan vuot ngan sach", False),
]

FAST_TESTS = {
    "runner.py": ["test_wl_integration.py", "test_wl_cli.py", "test_wl_pin_binding.py"],
    "upstream.py": ["test_wl_integration.py", "test_wl_pin_binding.py"],
    "verify_run.py": ["test_wl_verify.py"],
    "config.py": ["test_wl_config_and_factory.py"],
    "../../v4/family_common/upstream_pin.py": ["test_wl_pin_binding.py", "test_wl_integration.py", "../../v4/tests/test_family_pin.py"],
    "../scripts/run_weighted_v2.py": ["test_wl_pin_binding.py", "test_wl_cli.py"],
    "fitting.py": ["test_wl_config_and_factory.py"],
}


def run_tests(timeout: int, files: list[str] | None = None) -> tuple[bool, str]:
    targets = [f"regression/weighted_v2/tests/{f}" for f in files] if files else ["regression/weighted_v2/tests"]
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
