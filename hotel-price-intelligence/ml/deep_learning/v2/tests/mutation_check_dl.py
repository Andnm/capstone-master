"""Kiem tra dot bien thu cong cho deep_learning v2 (khong phai test pytest): sua MOT dong ma nguon, chay bo test, ghi nhan KILLED/SURVIVED, luon phuc hoi tep goc.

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

WV2 = Path(__file__).resolve().parents[1]                 # ml/deep_learning/v2
ML = WV2.parents[1]
PKG = WV2 / "dl_v2"

MUTANTS = [
    ("runner.py", 'if before_outcomes is not None:\n        before_outcomes()', 'if False:\n        before_outcomes()', "bo hook journal truoc nhan", False),
    ("runner.py", 'report["test"]["outcomes_open_attempted"] = True', 'pass', "bo ghi outcomes_open_attempted sau marker", False),
    ("runner.py", 'scored_roles = {r: read_test_prediction(out_dir / pred_rel, r, test_keys_aligned, receipt) for r in te_roles}', 'scored_roles = dict(te_roles)', "cham test khong tu artifact da xac minh truoc marker", False),
    ("runner.py", 'access.seal_predictions(receipt_sha)', 'pass', "bo seal", False),
    ("runner.py", 'if got != [list(map(int, r)) for r in exp["folds"]] or sum(r[2] for r in got) != int(exp["oof_eligible"]):', 'if False:', "oracle fold khong bat", False),
    ("runner.py", 'if budget.over_fit:', 'if False:', "bo kiem don vi vuot tran", False),
    ("runner.py", 'hd = extend_validation(hd, access, samples_path, cfg)', 'hd = hd', "khong mo rong validation", False),
    ("runner.py", 'report["locks"]["tune_lock"] = access.advance("tune_locked", "tune_lock", _stable(_clean(tune_payload)), out_dir / f"h{h}_tune_lock.json")', 'report["locks"]["tune_lock"] = "x"', "bo TUNE-LOCK", False),
    ("runner.py", 'if row_key_hash(_keys(te.frame)) != row_key_hash(te_keys):', 'if False:', "bo kiem tap hang test == khoa (tuong duong: `SplitAccess.test_features` da chan tap hang khac khoa bang AccessViolation; day la du phong)", True),
    ("runner.py", 'nominee_id = f"dl_fixed__{donor[\'candidate\']}"', 'nominee_id = "x"', "ten pipeline h14 khong gan donor", False),
    ("runner.py", 'models = _refit_fixed(hd, cfg, store, device, budget, code_sha, env_fp, donor, nominee_id, seeds, fit_clock)', 'models = pl.refit_models(hd, cfg, store, device, budget, code_sha, env_fp, chosen, seeds=seeds)', "h14 dung refit CV", False),
    ("runner.py", 'if hashlib.sha256(src.read_bytes()).hexdigest() != want:', 'if False:', "restore bo kiem SHA checkpoint", False),
    ("runner.py", 'if not src.is_file():', 'if False:', "restore bo kiem checkpoint thieu", False),
    ("../scripts/run_dl_v2.py", 'restore_registered_units(out_dir, h, units_root)', 'pass', "CLI khong khoi phuc checkpoint sau journal.restore", False),
    ("../../../regression/v4/family_common/upstream_pin.py", 'names = (f"h{int(h)}.outcomes_opened.json", f"h{int(h)}.done.json")', 'names = (f"h{int(h)}.outcomes_opened.json",)', "guard: chi xet outcomes_opened (bo done)", False),
    ("../../../regression/v4/family_common/upstream_pin.py", 'if undetermined:', 'if False:', "guard: khong audit khi pham vi khong xac dinh duoc", False),
    ("../../../regression/v4/family_common/upstream_pin.py", 'if not marked:\n            continue', 'if False:\n            continue', "guard: khong bo qua thu muc khong co marker", False),
    ("../scripts/run_dl_v2.py", '(guard_other_identities(args.journal_root, journal.identity, hh), journal.open_outcomes(out_dir, hh))', '(journal.open_outcomes(out_dir, hh),)', "CLI hook khong kiem lai guard truoc marker", False),
    ("pipeline.py", 'base.get("hgb_pure"), base.get("champion_A")', 'base.get("hgb_pure", base["persistence"]), base.get("champion_A", base["persistence"])', "HGB thieu bi thay bang persistence trong evaluate_models", False),
    ("runner.py", 'base_v = {"persistence": cur_v}', 'base_v = {"persistence": cur_v, "hgb_pure": cur_v, "champion_A": cur_v}', "validation: comparator vang bi thay bang persistence", False),
    ("runner.py", 'base_t = {"persistence": cur_t}', 'base_t = {"persistence": cur_t, "hgb_pure": cur_t, "champion_A": cur_t}', "test: comparator vang bi thay bang persistence", False),
    ("runner.py", 'if val_claim["class"] != "validation_gate_met":', 'if False:', "lop khong phai gate_met bi ha khi mat comparator test", False),
    ("runner.py", 'test_block["baselines"]["champion_A"]["alias_of"] = CONFIRM_ROLE', 'pass', "bo nhan alias tham chieu h14 o test", False),
    ("../../../regression/v4/family_common/upstream_pin.py", 'undetermined = other is None or any(not (isinstance(other.get(k), str) and other.get(k)) for k in _SCOPE_KEYS)', 'undetermined = other is None or any(k not in other for k in _SCOPE_KEYS)', "guard: bo kiem kieu/khong rong cua truong pham vi", False),
    ("../../../regression/v4/family_common/upstream_pin.py", 'if not undetermined and journal_dir_for(root, other).name != d.name:', 'if False:', "guard: bo kiem ten thu muc khop identity", False),
    ("runner.py", 'if not comparator_ok and cls["class"] == "C1":', 'if not comparator_ok:', "thieu HGB: moi lop deu thanh C1 (bo C0 khi G_pers sai)", False),
    ("claims.py", 'margin_evaluable = bool(mae_hgb is not None and math.isfinite(mae_hgb) and mae_hgb > 0 and math.isfinite(mae_nn))', 'margin_evaluable = bool(math.isfinite(mae_hgb) and mae_hgb > 0 and math.isfinite(mae_nn))', "gate khong nhan mae_hgb=None", False),
    ("data.py", 'if digest != hd.audit["train_digest"]:', 'if False:', "bo kiem TRAIN doi byte khi mo rong ngu canh", False),
    ("data.py", 'context = reader.read_context_frame(samples_path, cutoff_iso, kind="train", stage=access.stage)', 'context = reader.read_context_frame(samples_path, "2099-01-01", kind="train", stage=access.stage)', "ngu canh TRAIN khong gioi han cutoff", False),
    ("reader.py", 'if stage not in KIND_STAGES[kind]:', 'if False:', "reader khong kiem stage", False),
    ("reader.py", 'if kind != "test":\n        predicate = predicate &', 'if False:\n        predicate = predicate &', "ngu canh validation khong loai hang test o predicate", False),
    ("upstream.py", 'if summary.get("mode") != up_cfg["mode"]:', 'if False:', "upstream bo kiem mode", False),
    ("upstream.py", 'if summary.get("config_sha256") != up_cfg["config_sha256"]:', 'if False:', "upstream bo kiem config sha", False),
    ("upstream.py", '    if signed:\n        if dataset_meta is None:', '    if False:\n        if dataset_meta is None:', "upstream bo kiem ban giao da ky", False),
    ("upstream.py", 'if pure.get("matrix") != "tree" or pure.get("family") != "hgb_l1" or int(pure.get("n_features", -1)) != len(features) or pure.get("features_sha256") != feature_list_sha256(features):', 'if False:', "upstream bo kiem ma tran/feature", False),
    ("upstream.py", 'price = load_pinned_prediction(self.run_dir, self.h, phase, role, self.pin, keys[[c for c in KEY_COLUMNS if c in keys.columns]])', 'price = np.zeros(len(keys)) + 1.0', "prices khong qua pin", False),
    ("claims.py", 'if margin_ok and state == "lower_positive" and holdout_valid and contract_complete:', 'if margin_ok and state == "lower_positive" and contract_complete:', "C3 bo holdout_valid", False),
    ("claims.py", 'margin_ok = bool(gain_vs_hgb is not None and math.isfinite(gain_vs_hgb) and gain_vs_hgb >= margin)', 'margin_ok = bool(gain_vs_hgb is not None and math.isfinite(gain_vs_hgb) and gain_vs_hgb > 0)', "C3 margin > 0 thay vi >= 0.02", False),
    ("config.py", 'if got != want or sum(got.values()) != 402:', 'if False:', "config bo kiem so fit 402 (tuong duong: `LOCKED budget.fit_counts` da khoa dung {1:234, 3:162, 14:6}; kiem suy dien chi la du phong)", True),
    ("config.py", 'if actual != expected:', 'if False:', "config bo kiem gia tri khoa", False),
    ("trainer.py", 'if max_seconds is not None and float(clock()) - started > float(max_seconds):', 'if False:', "trainer khong cuong che tran", False),
    ("pipeline.py", 'max_seconds=float(cfg["budget"]["fit_seconds_cap"]), check_every=int(cfg["budget"]["check_every_batches"]), clock=fit_clock)', 'max_seconds=None, check_every=int(cfg["budget"]["check_every_batches"]), clock=fit_clock)', "fit khong nhan tran", False),
    ("verify_run.py", 'problems.append("h14: donor khong khop nominee/tune-lock cua h3")', 'pass', "verifier bo kiem donor h14 == nominee h3", False),
    ("verify_run.py", 'problems.append(f"h{h}: claim_ready phai la False (runner khong tu tuyen bo)")', 'pass', "verifier bo claim_ready", False),
    ("verify_run.py", 'problems.append(f"{label}: tep thua {extra[:3]}")', 'pass', "verifier bo tep thua", False),
    ("verify_run.py", 'problems.append(f"h{h}: checkpoint {rel} khac SHA da khoa")', 'pass', "verifier bo checkpoint", False),
    ("verify_run.py", 'problems.append(f"h{h}: pin upstream khac run_manifest/report")', 'pass', "verifier bo kiem pin", False),
    ("../../../regression/v4/family_common/upstream_pin.py", 'if _sha_bytes(rec_bytes) != want_receipt_sha:', 'if False:', "pin: bo SHA byte receipt", False),
    ("../../../regression/v4/family_common/upstream_pin.py", 'if _sha_bytes(data) != entry["sha256"]:', 'if False:', "pin: bo SHA byte Parquet", False),
    ("../scripts/run_dl_v2.py", 'if not smoke and (args.regression_notebook_manifest is None or args.regression_journal_root is None):', 'if False:', "CLI official khong bat buoc upstream da ky", False),
    ("../scripts/run_dl_v2.py", 'if not smoke and (args.device != "cuda" or args.allow_env_drift):', 'if False:', "CLI official cho CPU/drift", False),
    ("../scripts/run_dl_v2.py", '                guard_other_identities(args.journal_root, journal.identity, h)\n                if check_pin(journal, h, ups[h].pin) == "outcomes_opened":', '                if check_pin(journal, h, ups[h].pin) == "outcomes_opened":', "CLI bo guard pham vi tien kiem", False),
    ("../scripts/run_dl_v2.py", 'if report.get("status") == "ok" and (report.get("test") or {}).get("opened") is True:', 'if True:', "CLI ghi done du horizon khong cham thanh cong", False),
    ("../scripts/run_dl_v2.py", 'if journal is not None and journal.state(h) == "outcomes_opened":\n                    if report.get', 'if False:\n                    if report.get', "CLI khong audit khi marker mo ma khong cham xong", False),
]

FAST_TESTS = {
    "runner.py": ["test_runner_stages.py", "test_cli.py", "test_claims_and_seal.py"],
    "data.py": ["test_data_stages.py", "test_runner_stages.py"],
    "reader.py": ["test_data_stages.py"],
    "upstream.py": ["test_cap_config_upstream.py"],
    "claims.py": ["test_claims_and_seal.py", "test_metrics_selection_claims.py"],
    "config.py": ["test_cap_config_upstream.py"],
    "trainer.py": ["test_cap_config_upstream.py"],
    "pipeline.py": ["test_runner_stages.py"],
    "verify_run.py": ["test_verify.py"],
    "../../../regression/v4/family_common/upstream_pin.py": ["test_cap_config_upstream.py", "test_runner_stages.py", "../../../regression/v4/tests/test_family_pin.py"],
    "../scripts/run_dl_v2.py": ["test_cli.py"],
}


def run_tests(timeout: int, files: list[str] | None = None) -> tuple[bool, str]:
    targets = [f"deep_learning/v2/tests/{f}" for f in files] if files else ["deep_learning/v2/tests"]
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
