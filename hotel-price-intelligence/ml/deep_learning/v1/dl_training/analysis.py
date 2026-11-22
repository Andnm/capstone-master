"""Phan tich lai run da mang ve tu Colab (KHONG fit, KHONG doc raw test o may chinh): tinh lai headline/paired CI/gate/claim TU BANG DANH GIA da luu (parquet theo ID) roi doi chieu voi bao cao.

Bang danh gia (`h{h}_evaluation_validation.parquet`, `h{h}_evaluation_test.parquet`): id, date, hotel_id, mode, current, y, pred_persistence, pred_hgb_pure, pred_hgb_routed, `ens::<mo hinh>`,
`seed<k>::<mo hinh>`. Tep test (co nhan) la artifact hop le do Colab tra ve sau EVAL_LOCK - doc no o day KHONG phai doc raw nhan test. Moi lech so voi bao cao duoc liet ke (duong dan + hai gia tri).
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from . import pipeline as pl
from . import verify
from .common import DLInvalid, _json_default
from .config import effective_hash
from .ids import ids_ordered_sha256

RTOL = 1e-9
ATOL = 1e-12


def _jsonable(obj: Any) -> Any:
    return json.loads(json.dumps(obj, default=_json_default, allow_nan=False))


def deep_compare(a: Any, b: Any, path: str = "") -> list[dict[str, Any]]:
    """Liet ke moi khac biet (kieu/khoa/gia tri); so thuc: isclose(rtol, atol); so nguyen/chuoi/None: bang tuyet doi."""
    out: list[dict[str, Any]] = []
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                out.append({"path": f"{path}/{k}", "recomputed": a.get(k, "<thieu>"), "reported": b.get(k, "<thieu>")})
            else:
                out += deep_compare(a[k], b[k], f"{path}/{k}")
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append({"path": path, "recomputed": f"len {len(a)}", "reported": f"len {len(b)}"})
        else:
            for i, (x, y) in enumerate(zip(a, b)):
                out += deep_compare(x, y, f"{path}[{i}]")
    elif isinstance(a, bool) or isinstance(b, bool) or a is None or b is None or isinstance(a, str) or isinstance(b, str):
        if a != b:
            out.append({"path": path, "recomputed": a, "reported": b})
    elif isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if isinstance(a, int) and isinstance(b, int):
            if a != b:
                out.append({"path": path, "recomputed": a, "reported": b})
        elif not math.isclose(float(a), float(b), rel_tol=RTOL, abs_tol=ATOL):
            out.append({"path": path, "recomputed": a, "reported": b})
    elif a != b:
        out.append({"path": path, "recomputed": a, "reported": b})
    return out


def _models_from_table(table: pd.DataFrame, cfg: dict[str, Any], report_models: dict[str, Any]) -> tuple[dict[str, dict[int, np.ndarray]], dict[str, dict[str, Any]], list[str]]:
    seeds = [int(s) for s in cfg["seeds"]]
    problems: list[str] = []
    prices: dict[str, dict[int, np.ndarray]] = {}
    meta: dict[str, dict[str, Any]] = {}
    for name, rep in report_models.items():
        per_seed = {}
        for s in seeds:
            col = f"seed{s}::{name}"
            if col not in table.columns:
                raise DLInvalid(f"bang danh gia thieu cot {col}")
            per_seed[s] = table[col].to_numpy(float)
        extra_cols = [c for c in table.columns if c.startswith("seed") and c.endswith(f"::{name}") and int(c[4:].split("::")[0]) not in seeds]
        if extra_cols:
            raise DLInvalid(f"bang danh gia co cot seed la cho {name}: {extra_cols}")
        ens = pl.ensemble_price(per_seed)
        if f"ens::{name}" not in table.columns or not np.array_equal(ens, table[f"ens::{name}"].to_numpy(float)):
            problems.append(f"ens::{name} khong bang trung binh gia {len(seeds)} seed")
        prices[name] = per_seed
        meta[name] = {"kind": rep["kind"], "candidate": rep["candidate"], "loss": rep["loss"]}
    return prices, meta, problems


def recompute_block(cfg: dict[str, Any], table: pd.DataFrame, report_block: dict[str, Any], chosen: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Tinh lai khoi danh gia tu bang. Tra (khoi tinh lai, cac van de toan ven bang)."""
    problems: list[str] = []
    if ids_ordered_sha256(list(table["id"])) != report_block["ids_ordered_sha256"]:
        problems.append("bam ID co thu tu cua bang != bao cao")
    if table["id"].duplicated().any():
        problems.append("ID trung trong bang")
    prices, meta, p2 = _models_from_table(table, cfg, report_block["models"])
    problems += p2
    base = {"persistence": table["pred_persistence"].to_numpy(float), "hgb_pure": table["pred_hgb_pure"].to_numpy(float), "hgb_routed": table["pred_hgb_routed"].to_numpy(float)}
    if not np.array_equal(base["persistence"], table["current"].to_numpy(float)):
        problems.append("pred_persistence != current")
    block, _ = pl.evaluate_models(cfg, ids=table["id"].to_numpy(), dates=table["date"].to_numpy(), hotels=table["hotel_id"].to_numpy(), modes=table["mode"].to_numpy(),
                                  cur=table["current"].to_numpy(float), y=table["y"].to_numpy(float), base=base, prices=prices, meta=meta, chosen=chosen)
    return block, problems


def analyze_horizon(run_dir: Path | str, h: int) -> dict[str, Any]:
    """Xac minh COMPLETE (chi toan ven) + tinh lai validation (va test neu co) + doi chieu. Khong fit, khong doc raw test."""
    run_dir = Path(run_dir)
    out: dict[str, Any] = {"horizon": int(h), "run_dir": str(run_dir), "problems": [], "mismatches": {}}
    sem = verify.verify_run(run_dir, horizon=h, level="semantic")                                   # tu nhat quan: report/lock/unit/receipt/dependency closure (khong can snapshot)
    body = json.loads((run_dir / "COMPLETE").read_text(encoding="utf-8"))
    out["complete"] = {"files": len(body["files"]), "semantic": body["extra"]["semantic_status"], "stage": body["extra"].get("stage"), "verified_level": sem["level"],
                       "models": sem["models"], "cv_units": sem["cv_units"]}
    cfg = json.loads((run_dir / "config_resolved.json").read_text(encoding="utf-8"))
    if effective_hash(cfg) != cfg.get("config_sha256"):
        raise DLInvalid("config_resolved.json: bam hieu luc khong khop config_sha256")
    report = json.loads((run_dir / f"h{h}_report.json").read_text(encoding="utf-8"))
    chosen = report["cv"]["chosen"]
    val_table = pd.read_parquet(run_dir / f"h{h}_evaluation_validation.parquet")
    block, problems = recompute_block(cfg, val_table, report["validation"], chosen)
    pl.add_validation_claim(cfg, block, chosen, run_ok=True)
    out["problems"] += [f"validation: {p}" for p in problems]
    out["mismatches"]["validation"] = deep_compare(_jsonable(block), report["validation"])
    out["validation"] = _jsonable(block)
    test_path = run_dir / f"h{h}_evaluation_test.parquet"
    if report.get("test") is not None:
        if not test_path.is_file():
            out["problems"].append("bao cao co test nhung thieu bang danh gia test")
        else:
            test_table = pd.read_parquet(test_path)
            tblock, tproblems = recompute_block(cfg, test_table, report["test"], chosen)
            exp = cfg["horizons"][str(h)]["expected_rows"]
            tblock["n_anchors"] = int(exp["test_usable"])                                           # tinh lai tu PIN (khong chep tu report); runtime da chan so anchor/primary theo pin truoc khi doc nhan
            if int(report["test"]["n_primary"]) != int(exp["test_primary"]) or len(test_table) != int(exp["test_primary"]):
                out["problems"].append(f"test: n_primary {report['test']['n_primary']}/{len(test_table)} != PIN expected_rows.test_primary {exp['test_primary']}")
            pl.add_test_claim(tblock, report["validation"], chosen)
            out["problems"] += [f"test: {p}" for p in tproblems]
            out["mismatches"]["test"] = deep_compare(_jsonable(tblock), report["test"])
            out["test"] = _jsonable(tblock)
    out["reconciled"] = not out["problems"] and not any(out["mismatches"].values())
    return out
