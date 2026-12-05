"""Kiem lai mot luot Phase D tu tep: SHA, cong replay tinh lai tu du doan, bang cap artifact (`grants`), do phu du doan toan hang theo cot quan sat cua dataset,
SHAP cong tinh, nhanh full cua ablation so voi refit, va (tuy chon) nap lai bundle / tinh lai metric ablation. Khong fit mo hinh.

`with_labels=True` doc nhan TRAIN/validation => lan kiem do phai ghi so exposure. `reload_bundles=True` nap tep mo hinh (gom pickle cua HGB): chi bat voi ket qua
do chinh tien trinh vua sinh ra.

Fail-closed: sai danh muc tep, SHA hoac lineage => tra loi truoc khi doc dataset, du doan hay bundle. Mo hinh chi duoc nap sau khi MOI phep kiem khong-nap deu dat va
tung don vi bundle (dac ta + tep mo hinh dung ten, dung SHA trong manifest) da duoc kiem.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from reg_v4.locks import KEY_COLUMNS, is_outcome_column, row_key_hash
from training.encoder import TreeEncoder
from training.v3_contract import price_from_z

from . import pins
from .ablation import evaluate_arms
from .bundle import load_predict
from .data import DiagData
from .replay import relative_diff, sealed_price
from .runner import MANIFEST, SCHEMA
from .shap_tree import additivity_error
from .upstream import Upstream, sha256_file


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _close(a: Any, b: Any, atol: float = 1e-6) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) <= atol


def _validation_population(samples_path: Path) -> pd.DataFrame:
    """Moi hang split=validation co gia hien tai duong, chi cot khong-nhan: mau so gom ca hang thieu nhan va khach san chua thay o train."""
    columns = [c for c in pq.ParquetFile(samples_path).schema_arrow.names if not is_outcome_column(c)]
    frame = pd.read_parquet(samples_path, columns=columns, filters=[("split", "in", ["validation"])])
    return frame[(frame["split"] == "validation") & (frame["current_price"] > 0)].reset_index(drop=True)


def _text_keys(frame: pd.DataFrame, names: list[str]) -> pd.DataFrame:
    return frame[names].astype(str).reset_index(drop=True)


def _by_key(keys: pd.DataFrame, frame: pd.DataFrame, column: str) -> np.ndarray:
    names = list(keys.columns)
    right = _text_keys(frame, names)
    right["_value"] = frame[column].to_numpy(float)
    return _text_keys(keys, names).merge(right, on=names, how="left", validate="one_to_one")["_value"].to_numpy(float)


def _covers(allrows: pd.DataFrame, population: pd.DataFrame, names: list[str]) -> bool:
    sides = []
    for frame in (allrows, population):
        side = _text_keys(frame, names)
        side["current_price"] = frame["current_price"].to_numpy(float)
        sides.append(side.sort_values(names).reset_index(drop=True))
    return len(sides[0]) == len(sides[1]) and sides[0].equals(sides[1])


def _check_shap(horizon_dir: Path, features: list[str], problems: list[str]) -> None:
    summary = _json(horizon_dir / "shap" / "summary.json")
    sample = pd.read_parquet(horizon_dir / "shap" / "sample_phi.parquet")
    phi = sample[[f"phi_{f}" for f in features]].to_numpy(float)
    error = additivity_error(phi, sample["bias"].to_numpy(float), sample["margin"].to_numpy(float))
    if len(sample) != summary["sample"]["n"] or not _close(error, summary["additivity_max_abs"], 1e-12) or summary["additivity_pass"] != (error <= pins.SHAP_ADDITIVITY_ATOL):
        problems.append(f"{horizon_dir.name}: SHAP so hang/cong tinh khong khop summary")
    mean_abs = np.abs(phi).mean(axis=0)
    order = np.argsort(-mean_abs, kind="stable")[: len(summary["top"])]
    if [features[j] for j in order] != [t["feature"] for t in summary["top"]] or not all(_close(mean_abs[j], t["mean_abs_phi"], 1e-12) for j, t in zip(order, summary["top"])):
        problems.append(f"{horizon_dir.name}: SHAP top-{len(summary['top'])} tinh lai khac summary")


def _check_ablation_metrics(horizon_dir: Path, data: DiagData, cfg: Mapping[str, Any], problems: list[str]) -> None:
    result = _json(horizon_dir / "ablation" / "ablation.json")
    for name, table_file, frame in (("validation", "val_pred.parquet", data.validation()), ("oof", "oof.parquet", data.train())):
        table = pd.read_parquet(horizon_dir / "ablation" / table_file)
        keys = [c for c in KEY_COLUMNS if c in table.columns]
        labels = frame.astype({c: str for c in keys})[keys + ["y_true"]]
        merged = table.astype({c: str for c in keys}).merge(labels, on=keys, how="left", validate="one_to_one")
        if len(merged) != len(table) or merged["y_true"].isna().any() or (name == "validation" and len(table) != len(frame)):
            problems.append(f"{horizon_dir.name}: ablation {name} khong khop quan the nhan")
            continue
        prices = {arm: merged[f"pred_{arm}"].to_numpy(float) for arm in pins.ARMS}
        _, again = evaluate_arms(merged, prices, cfg)
        for arm in pins.ARMS:
            for key in ("n", "mae_arm", "delta_mae_vnd"):
                if not _close(again[arm]["overall"][key], result[name][arm]["overall"][key]):
                    problems.append(f"{horizon_dir.name}: ablation {name} {arm} {key} tinh lai khac")
            ci_a, ci_b = again[arm]["overall"]["ci95_hotel"], result[name][arm]["overall"]["ci95_hotel"]
            if (ci_a is None) != (ci_b is None) or (ci_a is not None and not (_close(ci_a[0], ci_b[0]) and _close(ci_a[1], ci_b[1]))):
                problems.append(f"{horizon_dir.name}: ablation {name} {arm} CI tinh lai khac")


def _check_replay(horizon_dir: Path, item: Mapping[str, Any], up: Mapping[str, Any], problems: list[str]) -> tuple[pd.DataFrame, pd.DataFrame, list[str]]:
    name = horizon_dir.name
    table = pd.read_parquet(horizon_dir / "replay_val_pred.parquet")
    keys = table[[c for c in KEY_COLUMNS if c in table.columns]]
    if row_key_hash(keys) != up["receipt"]["row_keys_sha256"]:
        problems.append(f"{name}: khoa replay khac receipt official")
    replay = _json(horizon_dir / "replay.json")
    passed = []
    for role in pins.REPLAY_ROLES:
        sealed = sealed_price(up["sealed"][role], keys)
        gate = relative_diff(table[f"refit_{role}"].to_numpy(float), sealed, pins.REPLAY_RTOL[up["models"][role]["kind"]])
        recorded = replay["roles"][role]["gate"]
        if gate["pass"] != recorded["pass"] or gate["n_over"] != recorded["n_over"] or item["replay"][role]["pass"] != gate["pass"]:
            problems.append(f"{name}: cong replay {role} tinh lai khac ghi nhan")
        if not np.array_equal(table[f"sealed_{role}"].to_numpy(float), sealed):
            problems.append(f"{name}: cot sealed_{role} khac tep niem phong")
        if gate["pass"]:
            passed.append(role)
    return table, keys, passed


def _check_diagnostics(horizon_dir: Path, item: Mapping[str, Any], up: Mapping[str, Any], table: pd.DataFrame, keys: pd.DataFrame, cfg: Mapping[str, Any],
                       samples_path: Path, with_labels: bool, problems: list[str]) -> None:
    name = horizon_dir.name
    if up["models"]["champion_A"]["kind"] == "xgb":
        _check_shap(horizon_dir, up["features"], problems)
    val = pd.read_parquet(horizon_dir / "ablation" / "val_pred.parquet")
    # nhanh `full` duoc so voi du doan REFIT cua chinh luot nay (cung doi chung voi runner), khong so voi tep niem phong
    gap = relative_diff(_by_key(keys, val, "pred_full"), table["refit_champion_A"].to_numpy(float), pins.REPLAY_RTOL[up["models"]["champion_A"]["kind"]])
    step = item["steps"]["ablation"]
    if len(val) != len(keys) or gap["pass"] != step["parity"]["full_validation_vs_replay"]["pass"] or (step["status"] == "ok") != gap["pass"]:
        problems.append(f"{name}: nhanh full cua ablation tinh lai khac ghi nhan")
    if with_labels:
        _check_ablation_metrics(horizon_dir, DiagData(samples_path, int(name[1:]), cfg), cfg, problems)


def bundle_unit_problems(horizon_dir: Path, role: str, up: Mapping[str, Any], declared: Mapping[str, str]) -> list[str]:
    """Kiem mot don vi bundle ma KHONG nap mo hinh: dac ta va tep mo hinh dung ten da xuat, nam trong `bundle/`, SHA trung manifest cua luot."""
    name = horizon_dir.name
    if role not in up["models"]:
        return [f"{name}: bundle ngoai danh sach vai tro: {role}"]
    kind = up["models"][role]["kind"]
    model_file = f"{role}.booster.json" if kind == "xgb" else f"{role}.joblib"
    spec_rel, model_rel = f"{name}/bundle/{role}.spec.json", f"{name}/bundle/{model_file}"
    spec_path, model_path = horizon_dir / "bundle" / f"{role}.spec.json", horizon_dir / "bundle" / model_file
    if declared.get(spec_rel) is None or sha256_file(spec_path) != declared[spec_rel]:
        return [f"{name}: dac ta bundle {role} khong khop manifest"]
    spec = _json(spec_path)
    if spec.get("role") != role or spec.get("kind") != kind or spec.get("model_file") != model_file or list(spec.get("features", [])) != list(up["features"]):
        return [f"{name}: dac ta bundle {role} khong dung don vi da xuat (vai tro/loai/ten tep/feature)"]
    if declared.get(model_rel) is None or not model_path.is_file() or not (sha256_file(model_path) == declared[model_rel] == spec.get("model_sha256")):
        return [f"{name}: bundle {role} sai SHA mo hinh"]
    return []


def _reload_check(horizon_dir: Path, role: str, up: Mapping[str, Any], table: pd.DataFrame, keys: pd.DataFrame, population: pd.DataFrame, problems: list[str]) -> None:
    name, names = horizon_dir.name, list(keys.columns)
    full = pd.read_parquet(horizon_dir / "allrows_val_pred.parquet").reset_index(drop=True)
    rows = _text_keys(full, names).merge(population.astype({c: str for c in names}), on=names, how="left", validate="one_to_one")
    encoder = TreeEncoder(up["features"])
    z = load_predict(horizon_dir / "bundle", role, encoder.transform(rows).to_numpy(float))
    price = price_from_z(rows["current_price"].to_numpy(float), z, label=f"{name} {role}")
    if not relative_diff(price, full[f"pred_{role}"].to_numpy(float), pins.RELOAD_RTOL)["pass"]:
        problems.append(f"{name}: bundle {role} nap lai khong tai tao du doan toan hang")
    if not relative_diff(_by_key(keys, full.assign(_reloaded=price), "_reloaded"), table[f"refit_{role}"].to_numpy(float), pins.RELOAD_RTOL)["pass"]:
        problems.append(f"{name}: bundle {role} nap lai khac du doan refit")


def _check_artifacts(horizon_dir: Path, item: Mapping[str, Any], up: Mapping[str, Any], table: pd.DataFrame, keys: pd.DataFrame, passed: list[str],
                     population: pd.DataFrame, declared: Mapping[str, str], reload_jobs: list, problems: list[str]) -> dict[str, dict[str, bool]]:
    """Tinh lai bang cap artifact: du doan = replay + tap con primary + phu du quan the validation; bundle = du doan + nap lai.

    Khong nap mo hinh o day: don vi bundle hop le duoc dua vao `reload_jobs`, chi chay khi toan bo phep kiem khong-nap da dat."""
    name, names = horizon_dir.name, list(keys.columns)
    expected = {r: {"predictions": False, "bundle": False} for r in pins.REPLAY_ROLES}
    allrows_path = horizon_dir / "allrows_val_pred.parquet"
    allrows = pd.read_parquet(allrows_path) if allrows_path.exists() else None
    columns = [] if allrows is None else [c for c in allrows.columns if c.startswith("pred_")]
    if set(columns) - {f"pred_{r}" for r in passed}:
        problems.append(f"{name}: co cot du doan toan hang cho vai tro khong qua cong replay")
    covered = allrows is not None and _covers(allrows, population, names)
    if allrows is not None and not covered:
        problems.append(f"{name}: du doan toan hang khong phu dung quan the validation theo cot quan sat cua dataset")
    recorded = item["steps"].get("allrows", {}).get("primary_subset_vs_sealed", {})
    for role in passed:
        if f"pred_{role}" not in columns:
            if recorded.get(role, {}).get("pass") is not False:
                problems.append(f"{name}: vai tro {role} qua replay, thieu cot du doan ma khong ghi truot tap con primary")
            continue
        subset = relative_diff(_by_key(keys, allrows, f"pred_{role}"), sealed_price(up["sealed"][role], keys), pins.REPLAY_RTOL[up["models"][role]["kind"]])
        if not subset["pass"] or not recorded.get(role, {}).get("pass"):
            problems.append(f"{name}: tap con primary cua du doan toan hang ({role}) khong dat hoac khac ghi nhan")
        expected[role]["predictions"] = bool(subset["pass"] and covered)
    reload_path, bundle_dir = horizon_dir / "bundle_reload.json", horizon_dir / "bundle"
    reload = _json(reload_path) if reload_path.exists() else {}
    for role in pins.REPLAY_ROLES:
        if expected[role]["predictions"]:
            if role not in reload:
                problems.append(f"{name}: thieu ket qua nap lai cua {role}")
            expected[role]["bundle"] = bool(reload.get(role, {}).get("pass"))
    published = sorted(p.name.removesuffix(".spec.json") for p in bundle_dir.glob("*.spec.json"))
    if published != sorted(r for r in expected if expected[r]["bundle"]):
        problems.append(f"{name}: bundle cong bo ({published}) khac cac vai tro duoc cap")
    for role in published:
        unit = bundle_unit_problems(horizon_dir, role, up, declared)
        problems.extend(unit)
        if not unit and expected[role]["bundle"]:
            reload_jobs.append((horizon_dir, role, up, table, keys, population))
    if item.get("grants") != expected:
        problems.append(f"{name}: bang cap artifact trong manifest khac tinh lai")
    return expected


def verify_phase_d(run_dir: Path | str, *, upstream: Upstream, cfg: Mapping[str, Any], samples_path: Path | str, research_upstream: Upstream | None = None,
                   expected_aggregate: str | None = None, with_labels: bool = False, reload_bundles: bool = False) -> dict[str, Any]:
    run, samples_path = Path(run_dir), Path(samples_path)
    problems: list[str] = []
    manifest = _json(run / MANIFEST)
    if manifest.get("schema") != SCHEMA or manifest.get("state") != "pass" or manifest.get("family") != pins.FAMILY:
        return {"ok": False, "problems": [f"manifest: schema/state/family khong hop le ({manifest.get('state')!r})"], "horizons": []}
    if expected_aggregate is not None and (manifest.get("delivery") or {}).get("lineage_aggregate_sha256") != expected_aggregate:
        problems.append("manifest: lineage cua goi khac ky vong")
    declared = manifest.get("outputs") or {}
    present = {p.relative_to(run).as_posix() for p in run.rglob("*") if p.is_file() and p.name != MANIFEST}
    if present != set(declared):
        problems.append(f"tep khac manifest: thua {sorted(present - set(declared))[:5]}, thieu {sorted(set(declared) - present)[:5]}")
    problems += [f"{rel}: sai SHA" for rel, sha in declared.items() if rel in present and sha256_file(run / rel) != sha]
    if any("test" in r.get("splits", ()) for r in manifest.get("reads", [])) or not manifest.get("reads"):
        problems.append("nhat ky doc thieu hoac co split test")
    horizons = sorted(int(h) for h in manifest.get("horizons", {}))
    if horizons != sorted(int(h) for h in manifest.get("horizons_requested", [])):
        problems.append("thieu horizon so voi yeu cau")
    research = manifest.get("research") or {}
    if sorted(research) != sorted(str(h) for h in manifest.get("research_horizons_requested", [])):
        problems.append("nhanh nghien cuu: thieu trang thai so voi yeu cau")
    allowed = {f"h{h}" for h in horizons} | {f"h{k}" if v.get("status") == "completed" else f"h{k}_partial" for k, v in research.items()}
    unexpected = sorted(p.name for p in run.iterdir() if p.is_dir() and p.name not in allowed)
    if unexpected:
        problems.append(f"thu muc ket qua ngoai khai bao: {unexpected}")
    research_summary = {k: v.get("status") for k, v in research.items()}
    if problems:    # fail-closed: khong doc dataset, du doan hay bundle cua mot luot sai toan ven
        return {"ok": False, "problems": problems, "horizons": horizons, "research": research_summary, "grants": {}, "with_labels": False,
                "bundles_reloaded": False, "step_status": {}}

    population = _validation_population(samples_path)
    targets: list[tuple[int, Mapping[str, Any], Upstream, bool]] = [(h, manifest["horizons"][str(h)], upstream, True) for h in horizons]
    for key, item in sorted(research.items()):
        if item.get("status") != "completed":
            if item.get("grants"):
                problems.append(f"h{key}: nhanh not_evaluated nhung co bang cap artifact")
        elif research_upstream is None:
            problems.append(f"h{key}: nhanh nghien cuu co ket qua nhung khong co luot nghien cuu de kiem")
        else:
            targets.append((int(key), item, research_upstream, False))

    grants: dict[str, Any] = {}
    reload_jobs: list = []
    for h, item, source, core in targets:
        horizon_dir = run / f"h{h}"
        try:
            up = source.horizon(h, cfg)
            table, keys, passed = _check_replay(horizon_dir, item, up, problems)
            if core and "champion_A" in passed:
                _check_diagnostics(horizon_dir, item, up, table, keys, cfg, samples_path, with_labels, problems)
            elif (horizon_dir / "shap").exists() or (horizon_dir / "ablation").exists():
                problems.append(f"h{h}: co SHAP/ablation du khong duoc phep (champion_A truot cong hoac nhanh nghien cuu)")
            grants[str(h)] = _check_artifacts(horizon_dir, item, up, table, keys, passed, population, declared, reload_jobs, problems)
        except (OSError, KeyError, ValueError, RuntimeError) as exc:
            problems.append(f"h{h}: khong kiem duoc ({type(exc).__name__}: {exc})")
    reloaded = False
    if reload_bundles and not problems:
        for job in reload_jobs:
            try:
                _reload_check(*job, problems)
            except (OSError, KeyError, ValueError, RuntimeError) as exc:
                problems.append(f"{job[0].name}: khong nap lai duoc bundle {job[1]} ({type(exc).__name__}: {exc})")
        reloaded = True
    steps = {str(h): {k: v["status"] for k, v in item["steps"].items()} for h, item, _, _ in targets}
    return {"ok": not problems, "problems": problems, "horizons": horizons, "research": research_summary, "grants": grants, "with_labels": with_labels,
            "bundles_reloaded": reloaded, "step_status": steps}
