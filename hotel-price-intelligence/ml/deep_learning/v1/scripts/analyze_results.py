"""Phan tich lai run da mang ve tu Colab (KHONG fit, KHONG doc raw test): xac minh COMPLETE (toan ven), TINH LAI headline/paired CI/gate/claim tu bang danh gia theo ID da luu, doi chieu voi bao cao,
roi in Markdown. Co lech so/toan ven => dong `RECONCILE: THAT BAI` + danh sach lech; khong sua im lang.

Chay: python -B scripts/analyze_results.py --run-root <thu muc run co h1/ h3/> [--out tom_tat.md]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

V1_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(V1_DIR))


def _f(x, n=1):
    return "NA" if x is None else (f"{x:,.{n}f}" if isinstance(x, (int, float)) else str(x))


def _table(block: dict, title: str) -> list[str]:
    lines = ["", f"{title} primary n={block['n_primary']}:", "", "| mo hinh | MAE ensemble | lift | delta vs HGB [CI95] | seed MAE mean (std, ddof=1) | FCR delta pp vs persistence |", "|---|---:|---:|---|---|---:|"]
    for name, m in block["models"].items():
        ci, st = m["vs_hgb"], m["per_seed_stats"]
        lines.append(f"| {name} | {_f(m['ensemble']['mae_vnd'])} | {_f(m['ensemble']['lift'], 4)} | {_f(ci['observed'])} [{_f(ci.get('ci_lower'))}; {_f(ci.get('ci_upper'))}] | "
                     f"{_f(st['mean'])} ({_f(st['std'])}) | {_f(m['fcr_delta_pp_vs_persistence'], 3)} |")
    lines.append(f"\npersistence MAE {_f(block['baselines']['persistence']['mae_vnd'])}; HGB pure {_f(block['baselines']['hgb_pure']['mae_vnd'])}; HGB routed {_f(block['baselines']['hgb_routed']['mae_vnd'])}")
    return lines


def summarize(run_root: Path) -> tuple[str, bool]:
    from dl_training.analysis import analyze_horizon

    lines = ["# Tom tat ket qua DL-PROTO-v1 (tinh lai tu bang da luu, khong fit)", ""]
    all_ok = True
    for h in (1, 3):
        d = run_root / f"h{h}"
        lines.append(f"## h{h}")
        try:
            res = analyze_horizon(d, h)
        except Exception as exc:
            lines.append(f"- KHONG phan tich duoc: {type(exc).__name__}: {exc}")
            all_ok = False
            continue
        rep = json.loads((d / f"h{h}_report.json").read_text(encoding="utf-8"))
        lines.append(f"- COMPLETE hop le: {res['complete']['files']} tep; semantic = {res['complete']['semantic']}; stage = {res['complete']['stage']}")
        lines.append(f"- status = {rep['status']}; config {rep['config_sha256'][:12]}; code {rep['code_sha256'][:12]}; env_drift = {rep.get('env_drift')}; nhan = {rep.get('evidence_label')}")
        if res["reconciled"]:
            lines.append("- RECONCILE: DAT (tinh lai tu bang khop bao cao)")
        else:
            all_ok = False
            lines.append(f"- RECONCILE: THAT BAI ({len(res['problems'])} van de toan ven, {sum(len(v) for v in res['mismatches'].values())} lech so)")
            lines += [f"  - {p}" for p in res["problems"]]
            for split, mm in res["mismatches"].items():
                lines += [f"  - [{split}] {m['path']}: tinh lai={m['recomputed']!r} bao cao={m['reported']!r}" for m in mm[:20]]
        cv = rep.get("cv", {}).get("oof", {})
        if cv:
            lines += ["", f"OOF (n={cv['n']}, persistence MAE {_f(cv['persistence_mae'])}):", "", "| candidate | MAE OOF | params |", "|---|---:|---:|"]
            for s in sorted(cv["scores"], key=lambda s: s["mae"]):
                lines.append(f"| {s['id']} | {_f(s['mae'])} | {s['n_params']} |")
            ch = rep["cv"]["chosen"]
            finalists = ", ".join("{}={}".format(k, v["candidate"]) for k, v in ch["finalists"].items())
            lines.append(f"\nfinalists: {finalists}; nominee {ch['nominee']['candidate']}; sequence_nominee {ch['sequence_nominee']['candidate']}")
        if "validation" in res:
            lines += _table(res["validation"], "Validation")
            lines.append(f"claim (validation) = {res['validation']['claim_validation']['class']['class']}")
        if "test" in res:
            lines += _table(res["test"], "Test (artifact tu Colab sau EVAL_LOCK)")
            lines.append(f"claim cuoi = {res['test']['claim_final']['class']['class']}")
    return "\n".join(lines) + "\n", all_ok


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-root", required=True)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    text, ok = summarize(Path(args.run_root))
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8", newline="\n")
        print(f"da ghi {args.out}")
    else:
        print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
