"""Dieu phoi Phase D: moi horizon replay -> SHAP -> ablation -> du doan validation toan hang -> bundle; ghi qua thu muc tam roi doi ten (khong ghi de).

Artifact dung cho buoc sau chi duoc CAP khi qua du cong (`grants`): du doan toan hang can replay + tap con primary; bundle can them nap lai. Cot du doan cua vai tro
truot khong duoc ghi, bundle truot nap lai nam o `bundle_rejected/`. Nhanh nghien cuu (h7) co cong rieng: loi o do khong lam hong loi h1/h3.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import platform
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pandas as pd

from reg_v4.locks import KEY_COLUMNS, row_key_hash
from training.encoder import TreeEncoder
from training.target import to_target
from training.v3_contract import feature_list_sha256, price_from_z
from training.v3_cv import describe_folds, make_folds

from . import pins
from .ablation import check_partition, run_ablation
from .bundle import export_bundle, verify_reload
from .data import DiagData
from .peer import peer_features, peer_table
from .replay import ReplayDataError, build, fit, predict_price, relative_diff, sealed_price
from .shap_tree import additivity_error, sample_rows, summarize, tree_shap
from .upstream import Upstream, sha256_file

SCHEMA = "phase-d-run-1"
PROTOCOL = "PHASE-D-PROTO v2"
MANIFEST = "run_manifest.json"


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False, default=_default), encoding="utf-8")
    os.replace(tmp, path)


def _default(value: Any) -> Any:
    if hasattr(value, "item"):
        return value.item()
    if isinstance(value, (set, tuple)):
        return list(value)
    return str(value)


def _gate_text(gate: Mapping[str, Any]) -> str:
    return f"{'ĐẠT' if gate['pass'] else 'TRƯỢT'} (max {gate['max_rel_diff']:.3g}, vượt {gate['n_over']}/{gate['n']})"


def _price_on_keys(keys: pd.DataFrame, rows: pd.DataFrame, price: np.ndarray) -> np.ndarray:
    """Gia du doan tren `rows` (toan hang) sap theo thu tu khoa `keys` (primary), doi chieu 1-1."""
    names = list(keys.columns)
    frame = rows[names].astype(str).reset_index(drop=True)
    frame["_price"] = price
    return keys.astype(str).merge(frame, on=names, how="left", validate="one_to_one")["_price"].to_numpy(float)


def _publish_bundle(candidates: Path, horizon_dir: Path, role: str, passed: bool) -> None:
    spec = json.loads((candidates / f"{role}.spec.json").read_text(encoding="utf-8"))
    target = horizon_dir / ("bundle" if passed else "bundle_rejected")
    target.mkdir(parents=True, exist_ok=True)
    for name in (spec["model_file"], f"{role}.spec.json"):
        os.replace(candidates / name, target / name)


def run_horizon(h: int, *, samples_path: Path, upstream: Upstream, cfg: Mapping[str, Any], features: Sequence[str], out: Path, diagnostics: bool = True,
                data: DiagData | None = None, log: Callable[[str], None] = print) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    started = time.time()
    up = upstream.horizon(h, cfg)
    features = list(features)
    if up["features"] != features or up["features_sha256"] != feature_list_sha256(features):
        raise ReplayDataError(f"h{h}: danh sach feature cua dataset khac luot d4")
    check_partition(features)
    seed = int(cfg["seed"])
    data = data or DiagData(samples_path, h, cfg)
    t0 = time.perf_counter()
    tr, va = data.train(), data.validation()
    read_seconds = time.perf_counter() - t0
    keys = va[[c for c in KEY_COLUMNS if c in va.columns]].reset_index(drop=True)
    receipt = up["receipt"]
    if len(keys) != int(receipt["n_rows"]) or row_key_hash(keys) != receipt["row_keys_sha256"]:
        raise ReplayDataError(f"h{h}: quan the validation ({len(keys)} hang) khong trung receipt cua luot official ({receipt['n_rows']})")
    t0 = time.perf_counter()
    encoder = TreeEncoder(features)
    Xtr, Xva = encoder.transform(tr).to_numpy(float), encoder.transform(va).to_numpy(float)
    encode_seconds = time.perf_counter() - t0
    ztr = to_target(tr["y_true"], tr["current_price"], "log_ratio")
    cur_va = va["current_price"].to_numpy(float)
    log(f"h{h}: train {len(tr)} · validation {len(va)} hang (khop receipt) · {Xtr.shape[1]} feature")

    horizon_dir = out / f"h{h}"
    replay: dict[str, Any] = {"n_validation": int(len(va)), "row_keys_sha256": receipt["row_keys_sha256"], "roles": {}}
    timing: dict[str, Any] = {"repeats": pins.TIMING_REPEATS, "read_seconds": read_seconds, "encode_train_validation_seconds": encode_seconds,
                              "n_train": int(len(tr)), "roles": {}}
    estimators: dict[str, Any] = {}
    refit: dict[str, np.ndarray] = {}
    sealed: dict[str, np.ndarray] = {}
    for role in pins.REPLAY_ROLES:
        info = up["models"][role]
        seconds: list[float] = []
        repeat_max = 0.0
        for k in range(pins.TIMING_REPEATS):
            est, took = fit(info, seed, Xtr, ztr)
            price = predict_price(est, Xva, cur_va, f"h{h} {role}")
            seconds.append(took)
            if k == 0:
                estimators[role], refit[role] = est, price
            else:
                repeat_max = max(repeat_max, float((np.abs(price - refit[role]) / refit[role]).max()))
        sealed[role] = sealed_price(up["sealed"][role], keys)
        gate = relative_diff(refit[role], sealed[role], pins.REPLAY_RTOL[info["kind"]])
        replay["roles"][role] = {"model": info["model"], "family": info["family"], "kind": info["kind"], "params": info["params"], "gate": gate,
                                 "refit_repeat_max_rel_diff": repeat_max}
        timing["roles"][role] = {"model": info["model"], "fit_seconds": seconds, "fit_seconds_median": float(np.median(seconds))}
        log(f"h{h} replay {role} ({info['model']}): {_gate_text(gate)} · fit trung vi {np.median(seconds):.2f}s")
    persistence = sealed_price(up["sealed"]["persistence"], keys)
    routed = sealed_price(up["sealed"]["routed_A"], keys)
    replay["consistency"] = {"persistence_equals_current_price": relative_diff(persistence, cur_va, pins.ROUTED_RTOL),
                             "routed_A_equals_persistence": relative_diff(routed, persistence, pins.ROUTED_RTOL),
                             "routing_use_model": up["routing_use_model"]}
    write_json(horizon_dir / "replay.json", replay)
    write_json(horizon_dir / "timing.json", timing)
    table = keys.copy()
    table["current_price"] = cur_va
    for role in pins.REPLAY_ROLES:
        table[f"sealed_{role}"], table[f"refit_{role}"] = sealed[role], refit[role]
    table.to_parquet(horizon_dir / "replay_val_pred.parquet", index=False)

    passed = [r for r in pins.REPLAY_ROLES if replay["roles"][r]["gate"]["pass"]]
    steps: dict[str, Any] = {}
    champion = up["models"]["champion_A"]

    # ---------------- SHAP + ablation (chi khi champion_A qua cong)
    if not diagnostics:
        steps["shap"] = steps["ablation"] = {"status": "not_planned", "reason": "nhanh nghien cuu: chi replay, du doan validation toan hang va bundle"}
    elif "champion_A" not in passed:
        steps["shap"] = steps["ablation"] = {"status": "skipped", "reason": "champion_A truot cong replay"}
    else:
        if champion["kind"] != "xgb":
            steps["shap"] = {"status": "skipped", "reason": f"champion_A khong phai XGBoost ({champion['kind']})"}
        else:
            ix = sample_rows(len(tr))
            phi, bias, margin = tree_shap(estimators["champion_A"], Xtr[ix])
            error = additivity_error(phi, bias, margin)
            margin_gap = float(np.abs(margin - np.asarray(estimators["champion_A"].predict(Xtr[ix]), float)).max())
            city = tr["city"].astype(str).to_numpy()[ix]
            summary = summarize(phi, Xtr[ix], features, encoder.categories, city)
            summary.update(model=champion["model"], sample={"n": int(len(ix)), "seed": pins.SHAP_SEED, "population": "TRAIN co nhan, sap on dinh"},
                           additivity_max_abs=error, additivity_atol=pins.SHAP_ADDITIVITY_ATOL, margin_vs_predict_max_abs=margin_gap,
                           additivity_pass=bool(error <= pins.SHAP_ADDITIVITY_ATOL),
                           note="giai thich champion_A; du doan dang phuc vu o h1/h3 la persistence")
            sample = tr.iloc[ix][[c for c in KEY_COLUMNS if c in tr.columns] + ["city", "lead_time", "inference_mode"]].reset_index(drop=True)
            sample = pd.concat([sample, pd.DataFrame(phi, columns=[f"phi_{f}" for f in features])], axis=1)
            sample["bias"], sample["margin"] = bias, margin
            (horizon_dir / "shap").mkdir(parents=True, exist_ok=True)
            sample.to_parquet(horizon_dir / "shap" / "sample_phi.parquet", index=False)
            write_json(horizon_dir / "shap" / "summary.json", summary)
            steps["shap"] = {"status": "ok" if summary["additivity_pass"] else "additivity_failed", "n": int(len(ix)), "additivity_max_abs": error}
            log(f"h{h} SHAP {len(ix)} hang · cong tinh max {error:.2g} · top: " + ", ".join(t["feature"] for t in summary["top"][:5]))
        folds = make_folds(tr, h, cfg)
        peers = peer_table(data.peer_pool())
        result, oof, val = run_ablation(lambda: build(champion, seed), features, tr, va, folds, peer_features(tr, peers), peer_features(va, peers), cfg, log)
        full_gap = relative_diff(val["pred_full"].to_numpy(float), refit["champion_A"], pins.REPLAY_RTOL[champion["kind"]])
        described = describe_folds(tr, folds)
        d4_folds, d4_cv = up["d4_folds"], up["d4_champion_cv_per_fold"]
        parity = {"full_validation_vs_replay": full_gap,
                  "folds_match_d4": None if d4_folds is None else [(a["n_train"], a["n_val"], a["val_start"], a["val_end"]) for a in described]
                  == [(b["n_train"], b["n_val"], b["val_start"], b["val_end"]) for b in d4_folds],
                  "full_oof_mae_rel_diff_vs_d4_cv": None if d4_cv is None else
                  [abs(a["mae_vnd"] - b["mae_vnd"]) / b["mae_vnd"] for a, b in zip(result["oof"]["full"]["per_fold"], d4_cv)]}
        result.update(model=champion["model"], params=champion["params"], folds=described, parity=parity)
        (horizon_dir / "ablation").mkdir(parents=True, exist_ok=True)
        oof.to_parquet(horizon_dir / "ablation" / "oof.parquet", index=False)
        val.to_parquet(horizon_dir / "ablation" / "val_pred.parquet", index=False)
        write_json(horizon_dir / "ablation" / "ablation.json", result)
        steps["ablation"] = {"status": "ok" if full_gap["pass"] else "full_arm_differs_from_replay", "parity": parity}
        for arm in pins.ARMS[1:]:
            o = result["validation"][arm]["overall"]
            log(f"h{h} ablation {arm}: ΔMAE validation {o['delta_mae_vnd']:+.0f} VND, CI95 hotel {o['ci95_hotel']}")

    # ---------------- du doan toan hang validation + bundle (chi cap cho vai tro qua du cong)
    grants = {r: {"predictions": False, "bundle": False} for r in pins.REPLAY_ROLES}
    population = {"validation_primary": int(len(va))}
    if not passed:
        steps["allrows"] = steps["bundle"] = {"status": "skipped", "reason": "khong vai tro nao qua cong replay"}
    else:
        allrows, dropped = data.validation_all_rows()
        X_all = encoder.transform(allrows).to_numpy(float)
        cur_all = allrows["current_price"].to_numpy(float)
        keep = [c for c in KEY_COLUMNS if c in allrows.columns] + ["current_price", "lead_time", "inference_mode", "city", "hotel_seen_in_train"]
        output = allrows[keep].copy().reset_index(drop=True)
        population.update(validation_all_rows=int(len(output)), dropped_nonpositive_price=dropped)
        subset: dict[str, Any] = {}
        for role in passed:
            price = predict_price(estimators[role], X_all, cur_all, f"h{h} allrows {role}")
            subset[role] = relative_diff(_price_on_keys(keys, allrows, price), sealed_price(up["sealed"][role], keys), pins.REPLAY_RTOL[up["models"][role]["kind"]])
            if subset[role]["pass"]:
                output[f"pred_{role}"] = price
                grants[role]["predictions"] = True
        granted = [r for r in passed if grants[r]["predictions"]]
        if granted:
            output.to_parquet(horizon_dir / "allrows_val_pred.parquet", index=False)
        steps["allrows"] = {"status": "ok" if granted == passed else "primary_subset_differs", "rows": int(len(output)), "dropped_nonpositive_price": dropped,
                            "roles": granted, "rejected": [r for r in passed if r not in granted], "primary_subset_vs_sealed": subset}
        if not granted:
            steps["bundle"] = {"status": "skipped", "reason": "khong vai tro nao duoc cap du doan toan hang"}
        else:
            candidates = horizon_dir / "bundle_candidates"
            reload: dict[str, Any] = {}
            for role in granted:
                export_bundle(estimators[role], role, up["models"][role], features, seed, candidates)
                reload[role] = verify_reload(candidates, role, Xva, cur_va, refit[role])
                grants[role]["bundle"] = bool(reload[role]["pass"])
                _publish_bundle(candidates, horizon_dir, role, grants[role]["bundle"])
            candidates.rmdir()
            write_json(horizon_dir / "bundle_reload.json", reload)
            steps["bundle"] = {"status": "ok" if all(b["pass"] for b in reload.values()) else "reload_differs", "reload": reload}
            log(f"h{h} validation toan hang {len(output)} · bundle " + ", ".join(f"{r}: {_gate_text(g)}" for r, g in reload.items()))

    summary = {"horizon": h, "replay": {r: replay["roles"][r]["gate"] for r in pins.REPLAY_ROLES}, "steps": steps, "grants": grants, "population": population,
               "seconds": round(time.time() - started, 1)}
    return summary, data.reads()


def _markdown(manifest: Mapping[str, Any]) -> str:
    completed = {h: item for h, item in manifest["research"].items() if item["status"] == "completed"}
    items = [(h, "lõi", item) for h, item in manifest["horizons"].items()] + [(h, "nghiên cứu", item) for h, item in completed.items()]
    lines = ["# Phase D — tóm tắt lượt chạy", "", "Mô tả trên TRAIN/validation; không đọc hàng TEST. Không đổi champion, routing hay mức claim.",
             "Bước sau chỉ được dùng artifact có chữ **cấp** ở bảng cuối.", "", "| h | nhánh | vai trò | cổng replay | max sai số tương đối |", "|---|---|---|---|---|"]
    for h, branch, item in items:
        for role, gate in item["replay"].items():
            lines.append(f"| {h} | {branch} | {role} | {'đạt' if gate['pass'] else 'trượt'} | {gate['max_rel_diff']:.3g} |")
    lines += ["", "| h | bước | trạng thái |", "|---|---|---|"]
    for h, _, item in items:
        for step, value in item["steps"].items():
            lines.append(f"| {h} | {step} | {value['status']} |")
    for h, item in manifest["research"].items():
        if item["status"] != "completed":
            lines.append(f"| {h} | nhánh nghiên cứu | not_evaluated: {item['reason']} |")
    lines += ["", "| h | vai trò | dự đoán validation toàn hàng | bundle |", "|---|---|---|---|"]
    for h, _, item in items:
        for role, grant in item["grants"].items():
            lines.append(f"| {h} | {role} | {'cấp' if grant['predictions'] else 'không cấp'} | {'cấp' if grant['bundle'] else 'không cấp'} |")
    return "\n".join(lines) + "\n"


def _run_research(h: int, *, samples_path: Path, upstream: Upstream | None, note: str, cfg: Mapping[str, Any], features: Sequence[str], out: Path,
                  log: Callable[[str], None]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Nhanh nghien cuu: moi loi (thieu luot, khong khop ghim, du lieu khac quan the...) => `not_evaluated`, khong anh huong loi. Tep do dang duoc giu o `h{h}_partial/`."""
    if upstream is None:
        log(f"h{h} nghien cuu: not_evaluated — {note}")
        return {"status": "not_evaluated", "reason": note}, []
    data = None
    try:
        data = DiagData(samples_path, h, cfg)
        summary, _ = run_horizon(h, samples_path=samples_path, upstream=upstream, cfg=cfg, features=features, out=out, diagnostics=False, data=data, log=log)
        result: dict[str, Any] = {"status": "completed", **summary}
    except Exception as exc:  # noqa: BLE001 - cong rieng cua nhanh nghien cuu
        if (out / f"h{h}").exists():
            os.rename(out / f"h{h}", out / f"h{h}_partial")
        result = {"status": "not_evaluated", "reason": f"{type(exc).__name__}: {exc}"[:2000]}
        log(f"h{h} nghien cuu: not_evaluated — {result['reason']}")
    return result, [] if data is None else data.reads()


def run_phase_d(*, samples_path: Path, upstream: Upstream, cfg: Mapping[str, Any], features: Sequence[str], out_dir: Path, horizons: Sequence[int] = pins.HORIZONS,
                research_upstream: Upstream | None = None, research_note: str = "khong cap luot nghien cuu", research_horizons: Sequence[int] = pins.RESEARCH_HORIZONS,
                delivery: Mapping[str, Any] | None = None, environment: Mapping[str, Any] | None = None, dataset: Mapping[str, Any] | None = None,
                log: Callable[[str], None] = print) -> dict[str, Any]:
    out_dir = Path(out_dir)
    if out_dir.exists():
        raise FileExistsError(f"thu muc ket qua da ton tai: {out_dir}")
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    stage = out_dir.parent / f".{out_dir.name}.tmp-{uuid.uuid4().hex[:8]}"
    stage.mkdir()
    manifest: dict[str, Any] = {"schema": SCHEMA, "protocol": PROTOCOL, "family": pins.FAMILY, "delivery": dict(delivery or {}), "state": "running",
                                "started_at": _now(), "finished_at": None, "error": None, "dataset": dict(dataset or {}),
                                "environment": dict(environment or {}),
                                "machine": {"platform": platform.platform(), "processor": platform.processor(), "cpu_count": os.cpu_count(), "python": platform.python_version()},
                                "horizons_requested": [int(h) for h in horizons], "horizons": {},
                                "research_horizons_requested": [int(h) for h in research_horizons], "research": {}, "outputs": {}}
    write_json(stage / MANIFEST, manifest)
    reads: list[dict[str, Any]] = []
    try:
        for h in horizons:
            summary, horizon_reads = run_horizon(int(h), samples_path=Path(samples_path), upstream=upstream, cfg=cfg, features=features, out=stage, log=log)
            manifest["horizons"][str(h)] = summary
            reads += [{"horizon": int(h), **r} for r in horizon_reads]
            write_json(stage / MANIFEST, manifest)
        for h in research_horizons:
            manifest["research"][str(h)], research_reads = _run_research(int(h), samples_path=Path(samples_path), upstream=research_upstream, note=research_note,
                                                                         cfg=cfg, features=features, out=stage, log=log)
            reads += [{"horizon": int(h), **r} for r in research_reads]
            write_json(stage / MANIFEST, manifest)
        if any("test" in r["splits"] for r in reads):
            raise RuntimeError("nhat ky doc co split test")
        manifest["reads"] = reads
        manifest["exposure"] = {"train_labels_read": True, "validation_labels_read": True, "test_rows_read": False,
                                "horizons_read": sorted({int(r["horizon"]) for r in reads})}
        manifest["upstream_verified_files"] = dict(upstream.verified)
        manifest["upstream_research_verified_files"] = {} if research_upstream is None else dict(research_upstream.verified)
        (stage / "SUMMARY.md").write_text(_markdown(manifest), encoding="utf-8", newline="\n")
        manifest["outputs"] = {p.relative_to(stage).as_posix(): sha256_file(p) for p in sorted(stage.rglob("*")) if p.is_file() and p.name != MANIFEST}
        manifest.update(state="pass", finished_at=_now())
        write_json(stage / MANIFEST, manifest)
        os.rename(stage, out_dir)
    except BaseException as exc:
        manifest.update(state="fail", finished_at=_now(), error=f"{type(exc).__name__}: {exc}"[:2000])
        try:
            write_json(stage / MANIFEST, manifest)
            os.rename(stage, out_dir.parent / f"{out_dir.name}.failed-{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}")
        except OSError:
            pass
        raise
    return manifest
