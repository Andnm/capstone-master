"""Kiem tra dot bien thu cong cho weighted_ext_v1 (khong phai test pytest): sua MOT dong ma nguon, chay bo test, ghi nhan KILLED/SURVIVED, luon phuc hoi tep goc.

    python tests/mutation_check_wx.py [--only substring|substring] [--out report.json] [--fast] [--check] [--timeout N]

Dot bien tuong duong (khong doi hanh vi) duoc danh dau `equivalent=True` voi ly do. Chay tu goc `ml/` cua mirror (cwd) de pytest tim `regression/weighted_ext_v1/tests`.
Duong dan tep trong MUTANTS la tuong doi so voi `wx_v1/` (dung `../scripts/...` cho CLI).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

WX = Path(__file__).resolve().parents[1]
ML = WX.parents[1]
PKG = WX / "wx_v1"

MUTANTS = [
    ("runner_ext.py", 'if not par_v["passed"]:', 'if False:', "parity validation khong bat", False),
    ("runner_ext.py", 'if not par_t["passed"]:', 'if False:', "parity test khong bat", False),
    ("runner_ext.py", 'test_roles = list(TEST_ROLES) if verdict["class"] in ("C1", "C2") else []', 'test_roles = list(TEST_ROLES)', "lop C0 van mo TEST", False),
    ("runner_ext.py", 'if not all(repro.values()):', 'if False:', "probe tat dinh h7 khong bat", False),
    ("runner_ext.py", 'winner = float(wx["alpha_fixed"])', 'winner = 1.0', "h14 khong dung alpha dang ky truoc", False),
    ("runner_ext.py", 'if kind == "cv":\n        est_probe = fit_arm(', 'if True:\n        est_probe = fit_arm(', "h14 van fit probe (4 fit)", False),
    ("runner_ext.py", 'test_class = ("test_guard_pass_ci_positive" if', 'test_class = ("C3_if_confirmed" if', "lop TEST dung ten C3", False),
    ("runner_ext.py", 'verdict["claim_ceiling"] = ceiling', 'verdict["claim_ceiling"] = "C3_if_confirmed"', "tran claim C3", False),
    ("runner_ext.py", 'report["claims"] = {"claim_ceiling": ceiling, "claim_ready": False,', 'report["claims"] = {"claim_ceiling": ceiling, "claim_ready": True,', "claim_ready True", False),
    ("runner_ext.py", 'if before_outcomes is not None:\n        before_outcomes()', 'if False:\n        before_outcomes()', "bo hook journal truoc nhan", False),
    ("runner_ext.py", '"protocol": PROTOCOL_ID, "mode": "fixed",', '"protocol": PROTOCOL_ID, "mode": "cv",', "TUNE-LOCK h14 ghi mode cv", False),
    ("runner_ext.py", 'if exp and int(len(tr)) != int(exp["train_rows"]):', 'if False:', "oracle h14 khong kiem", False),
    ("runner_ext.py", 'if int(len(tr)) != int(exp["train_rows"]) or got != [list(map(int, r)) for r in exp["folds"]] or int(elig.sum()) != int(exp["oof_eligible"]):', 'if False:', "oracle h7 khong kiem", False),
    ("runner_ext.py", '"delta_mae": float(eb[m].mean() - en[m].mean())})', '"delta_mae": float(en[m].mean() - eb[m].mean())})', "per-day dao dau", False),
    ("runner_ext.py", 'float((sb - eb[m].sum()) / rest - (sn - en[m].sum()) / rest)', 'float((sb - eb[m].sum()) / rest + (sn - en[m].sum()) / rest)', "leave-one-day-out sai cong thuc", False),
    ("runner_ext.py", '"pooled_delta_mae": float(sb / total - sn / total)', '"pooled_delta_mae": float(sn / total - sb / total)', "pooled delta dao dau", False),
    ("guard_ext.py", 'if h not in HORIZONS:\n        return', 'if False:\n        return', "guard: h1/h3 cung bi chan", False),
    ("guard_ext.py", 'names = (f"h{h}.outcomes_opened.json", f"h{h}.done.json")', 'names = (f"h{h}.outcomes_opened.json",)', "guard: chi xet outcomes_opened (bo done)", False),
    ("guard_ext.py", 'other["family"] in SCOPE_FAMILIES', 'other["family"] in ("weighted_ext_v1",)', "guard: bo family weighted_v2", False),
    ("guard_ext.py", ' and other["dataset_name"] == identity.get("dataset_name")', '', "guard: bo so ten dataset", False),
    ("guard_ext.py", ' and other["dataset_content_sha256"] == identity.get("dataset_content_sha256")', '', "guard: bo so content SHA", False),
    ("guard_ext.py", 'other["dataset_name"] == identity.get("dataset_name")', 'other["mode"] == identity.get("mode") and other["dataset_name"] == identity.get("dataset_name")', "guard: gioi han theo mode (khong xuyen mode)", False),
    ("guard_ext.py", 'if undetermined:', 'if False:', "guard: khong audit khi pham vi khong xac dinh", False),
    ("guard_ext.py", 'undetermined = journal_dir_for(root, other).name != d.name', 'undetermined = False', "guard: bo kiem ten thu muc khop identity", False),
    ("guard_ext.py", 'undetermined = other is None or any(not (isinstance(other.get(k), str) and other.get(k)) for k in _STR_KEYS)', 'undetermined = other is None or any(k not in other for k in _STR_KEYS)', "guard: bo kiem kieu/khong rong", False),
    ("guard_ext.py", 'if d.name == own_name or not any(', 'if not any(', "guard: khong bo qua thu muc cua chinh minh", False),
    ("config.py", 'if float(cfg["alpha_h14_preregistered"]) != 2.0:', 'if False:', "config: alpha h14 khong khoa", False),
    ("config.py", 'if {str(k): int(v) for k, v in cfg["budget"]["fit_limits"].items()} != {"7": 14, "14": 3}:', 'if False:', "config: cap fit khong khoa", False),
    ("config.py", 'blk.get("mode") != mode or ', '', "config: upstream mode khong khoa", False),
    ("config.py", 'else [1.0, alpha_fixed]', 'else [1.0, 4.0]', "config: alphas h14 sai", False),
    ("verify_run.py", 'if _C3.search(json.dumps(rep, ensure_ascii=False)):', 'if False:', "verifier: khong bat C3", False),
    ("verify_run.py", 'if rep.get("claim_ceiling") != CEILING.get(h) or (rep.get("claims") or {}).get("claim_ceiling") != CEILING.get(h) or (rep.get("claims") or {}).get("claim_ready") is not False:', 'if False:', "verifier: khong kiem tran claim", False),
    ("verify_run.py", 'tl.get("mode") != KIND.get(h) or ', '', "verifier: khong kiem mode tune-lock", False),
    ("verify_run.py", '(KIND.get(h) == "fixed" and float(tl.get("winner_alpha", -1)) != 2.0)', 'False', "verifier: khong kiem alpha h14 trong tune-lock", False),
    ("verify_run.py", 'if stray or (rep.get("test") or {}).get("opened") or "dependency_unverified" not in up_manifest:', 'if False:', "verifier: dependency_unverified co tep thua", False),
    ("verify_run.py", 'if test.get("test_class") not in TEST_CLASSES:', 'if False:', "verifier: test_class ngoai danh sach", False),
    ("verify_run.py", 'if (rep.get("wx") or {}).get("kind") != KIND.get(h):', 'if False:', "verifier: wx.kind", False),
    ("../scripts/run_weighted_ext_v1.py", '(guard_scope(args.journal_root, journal.identity, hh), journal.open_outcomes(out_dir, hh))', '(journal.open_outcomes(out_dir, hh),)', "CLI hook khong kiem lai guard truoc marker", False),
    ("../scripts/run_weighted_ext_v1.py", 'for h in ups:\n                guard_scope(args.journal_root, journal.identity, h)\n                if check_pin(', 'for h in ups:\n                if check_pin(', "CLI tien kiem khong guard", False),
    ("../scripts/run_weighted_ext_v1.py", 'if report.get("status") == "ok" and (report.get("test") or {}).get("opened") is True:', 'if True:', "CLI ghi done du horizon khong cham thanh cong", False),
    ("../scripts/run_weighted_ext_v1.py", 'if h in deps:\n                rep = _dependency_report', 'if False:\n                rep = _dependency_report', "CLI khong xu ly dependency_unverified", False),
    ("../scripts/run_weighted_ext_v1.py", 'if smoke != run_id.startswith("smoke_"):', 'if False:', "CLI run-id smoke_ khong kiem", False),
    ("../scripts/run_weighted_ext_v1.py", 'if meta["dataset_name"] == pinned["dataset_version"]:', 'if False:', "CLI smoke tren dataset official duoc phep", False),
    ("../scripts/run_weighted_ext_v1.py", 'choices=list(MODES)', 'choices=["wx_official", "smoke", "official"]', "CLI mode ngoai whitelist", False),
]

FAST_TESTS = {
    "runner_ext.py": ["test_wx_runner.py", "test_wx_cli.py"],
    "guard_ext.py": ["test_wx_config_guard.py", "test_wx_cli.py"],
    "config.py": ["test_wx_config_guard.py"],
    "verify_run.py": ["test_wx_verify.py"],
    "../scripts/run_weighted_ext_v1.py": ["test_wx_cli.py"],
}


def run_tests(timeout: int, files: list[str] | None = None) -> tuple[bool, str]:
    targets = [f"regression/weighted_ext_v1/tests/{f}" for f in files] if files else ["regression/weighted_ext_v1/tests"]
    proc = subprocess.run([sys.executable, "-X", "utf8", "-B", "-m", "pytest", *targets, "-q", "-x", "-p", "no:cacheprovider", "--no-header"], cwd=str(ML), capture_output=True,
                          text=True, timeout=timeout, env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
    return proc.returncode == 0, (proc.stdout + proc.stderr)[-400:]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--timeout", type=int, default=1800)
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
        text = original.decode("utf-8").replace("\r\n", "\n")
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
