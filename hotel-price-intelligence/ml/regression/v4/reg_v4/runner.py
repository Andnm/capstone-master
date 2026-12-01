"""Dieu phoi train-v4 cho MOT horizon (PLAN-LOCK GPT 26; sua theo GPT 30). Trinh tu KHOA (B1 §4): TRAIN/CV -> TUNE-LOCK -> validation -> EVAL-LOCK -> test_lock -> TEST (mot lan).

- Nhanh `cv` (h1, h3; h7 research): Randomized 12 (v3) -> Grid cuc bo quanh winner scorer A (<=81; RF 3 truc <=27) -> controls tune -> refit TRAIN -> ablation CV -> TUNE-LOCK.
  Sau do validation (champion A/B tren pool v3: finalists + controls + persistence), routing, null, du doan validation theo VAI TRO luu artifact, EVAL-LOCK, test_lock,
  du doan test theo vai tro (artifact tach, chi feature), niem phong, [hook journal ben vung], cham tu artifact.
- Nhanh `fixed` (h14): donor h3 (TRAIN/OOF) -> `hgb_l1_fixed` + controls cua donor (gom Ridge), ma tran `tree` 36 feature, ratio-1.0 TAT; khong Randomized/Grid/CV/ablation/routing/champion.
  Khong co donor => persistence-only.
Vai tro TEST/validation (PLAN-LOCK §5): persistence, champion_A/B, routed_A/B, `finalist:<ho>:<A|B>` (moi ho hoan tat), `control:<ten>` (moi control fit duoc), `ablation:ratio1` (neu duoc nhan), `hgb_pure`.
Chi `SplitAccess` moi doc duoc validation/test (fail-closed). Khong sua training/v3_*; import lai khi khong doi hanh vi.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, Mapping

import numpy as np
import pandas as pd

from training.encoder import TreeEncoder, to_raw
from training.models import make_ridge
from training.runner import sanitize
from training.target import to_target
from training.v3_contract import (PERSISTENCE, RATIO_BLOCK_COLUMNS, RATIO_BLOCK_DEFINITION, RATIO_BLOCK_SHA256, InvalidPredictionError, add_ratio_block, feature_list_sha256,
                                  price_from_z, stable_sort)
from training.v3_cv import cv_candidate, describe_folds, make_folds
from training.v3_metrics import EvalSet
from training.v3_models import build_estimator, resolve_xgb_device, sample_pool, xgb_actual_device
from training.v3_runner import _Model, _summ, permute_within_dates
from training.v3_runtime import FitLedger
from training.v3_select import ablation_decision, champion, mode_policy, null_summary, pick_family_winner

from .contract import PIPELINE_FIXED, TRAINING_VERSION_V4, grid_candidates, preflight_horizon, sha256_json
from .locks import SplitAccess, aligned_to, read_test_prediction, row_key_hash, write_lock, write_test_prediction

CONTROL_NAMES = ("hgb_l2", "xgb_l2", "rf_l2", "ridge")           # moi control fit duoc deu la vai tro `control:<ten>` (PLAN-LOCK §5)
_CV_RESULT_KEYS = {"status", "reason", "per_fold", "pooled", "seconds", "failed_fold"}
_FOLD_KEYS = {"fold", "n_val", "mae_vnd", "mae_log", "lift_vnd", "lift_log", "train"}
_POOLED_KEYS = {"lift_vnd", "lift_log", "mae_vnd", "mae_log", "n_val"}


class _IlocProxy:
    """Cho `cv_candidate` (index numpy) chay tren DataFrame (Ridge raw)."""

    def __init__(self, frame: pd.DataFrame):
        self.frame = frame

    def __getitem__(self, idx):
        return self.frame.iloc[idx]


def _finite_number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and bool(np.isfinite(float(x)))


def valid_cv_result(res: Any, n_folds: int) -> bool:
    """Schema chat cua ket qua CV duoc cache: dung khoa, du fold, so huu han (GPT 30 M4: payload gia/thieu fold bi tu choi)."""
    try:
        if not isinstance(res, dict) or res.get("status") != "ok" or not set(res) <= _CV_RESULT_KEYS | {"cache_hit"}:
            return False
        folds = res.get("per_fold")
        if not isinstance(folds, list) or len(folds) != int(n_folds):
            return False
        for k, f in enumerate(folds):
            if not isinstance(f, dict) or set(f) != _FOLD_KEYS or f["fold"] != k or not all(_finite_number(f[x]) for x in ("n_val", "mae_vnd", "mae_log", "lift_vnd", "lift_log")):
                return False
        pooled = res.get("pooled")
        return isinstance(pooled, dict) and set(pooled) == _POOLED_KEYS and all(_finite_number(pooled[x]) for x in _POOLED_KEYS)
    except Exception:  # noqa: BLE001
        return False


class CVCache:
    """Cache ket qua CV theo ung vien (TRAIN-only). Khoa = sha256(base, loai, ten, tham so, ma tran); `base` ghim config/dataset/lineage/moi truong/device/fold/train-digest.
    Tep ghi nguyen tu (tmp -> rename) kem `result_sha256`; doc lai phai khop khoa + schema + digest, nguoc lai bi bo qua (tinh lai). Khong chua validation/test."""

    def __init__(self, directory: Path | None, base: Mapping[str, Any], n_folds: int = 0):
        self.dir = Path(directory) if directory is not None else None
        self.base = dict(base)
        self.n_folds = int(n_folds)
        self.hits = 0
        self.puts = 0
        self.rejected = 0
        if self.dir is not None:
            self.dir.mkdir(parents=True, exist_ok=True)

    def key(self, kind: str, name: str, params: Mapping[str, Any], matrix: str) -> str:
        return sha256_json({"base": self.base, "n_folds": self.n_folds, "kind": kind, "name": name, "params": dict(params), "matrix": matrix})

    def get(self, key: str) -> dict[str, Any] | None:
        if self.dir is None:
            return None
        path = self.dir / f"{key}.json"
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            result = payload["result"]
            ok = payload.get("key") == key and payload.get("result_sha256") == sha256_json(result) and valid_cv_result(result, self.n_folds)
        except Exception:  # noqa: BLE001 - hong => bo qua, tinh lai
            ok = False
        if not ok:
            self.rejected += 1
            return None
        self.hits += 1
        return result

    def put(self, key: str, result: Mapping[str, Any]) -> None:
        if self.dir is None or not valid_cv_result(dict(result), self.n_folds):
            return
        clean = sanitize(dict(result))
        tmp = self.dir / f"{key}.json.tmp"
        tmp.write_text(json.dumps({"key": key, "result": clean, "result_sha256": sha256_json(clean)}, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        tmp.replace(self.dir / f"{key}.json")
        self.puts += 1


def _array_digest(*parts: Any) -> str:
    """SHA-256 tren BYTE cua cac mang/chuoi (khong tong/bien): dau vao khac => digest khac."""
    import hashlib  # noqa: PLC0415
    h = hashlib.sha256()
    for part in parts:
        if isinstance(part, str):
            h.update(part.encode("utf-8"))
        else:
            arr = np.ascontiguousarray(part)
            h.update(str(arr.dtype).encode() + str(arr.shape).encode())
            h.update(arr.tobytes())
    return h.hexdigest()


def _stable(obj: Any, digits: int = 8, _skip: tuple[str, ...] = ("params", "hgb_l1_params")) -> Any:
    """Lam tron CHI so thuc do luong (so chu so co nghia) trong payload KHOA: RF (n_jobs=-1)/GPU cong don khong tat dinh o ~1e-16. Dinh danh/tham so (`params`) giu nguyen."""
    if isinstance(obj, Mapping):
        return {k: (v if k in _skip else _stable(v, digits, _skip)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_stable(v, digits, _skip) for v in obj]
    if isinstance(obj, (float, np.floating)):
        return float(f"{float(obj):.{digits}g}") if np.isfinite(obj) else None
    return obj


def _write_json(out_dir: Path, name: str, obj: Any) -> None:
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    (Path(out_dir) / name).write_text(json.dumps(sanitize(obj), ensure_ascii=False, indent=2, default=str, allow_nan=False), encoding="utf-8")


def _fit_train(m: _Model, mats: Mapping[str, Any], ztr: np.ndarray, cur_tr: np.ndarray, ledger: FitLedger, kind: str) -> None:
    """Fit TRAIN + du doan TRAIN (in-sample) - KHONG cham validation/test. Qua ngan sach => `skipped` (khong fit, khong coi la xong)."""
    if ledger.over_budget():
        m.status, m.reason = "skipped", "time_budget_exceeded"
        ledger.add(kind, m.name, seconds=0.0, status="skipped", reason=m.reason, fits=0)
        return
    started = time.time()
    try:
        est = m.build()
        est.fit(mats[m.matrix], ztr)
        z_tr = np.asarray(est.predict(mats[m.matrix]), float)
        price_from_z(cur_tr, z_tr, label=f"{m.name} train")
        m.estimator, m.z_train, m.status = est, z_tr, "ok"
        m.is_xgb = hasattr(est, "get_booster")
        m.actual_device = xgb_actual_device(est) if m.is_xgb else None
        ledger.add(kind, m.name, seconds=time.time() - started, status="ok", fits=1, actual_device=m.actual_device)
    except Exception as exc:  # noqa: BLE001
        m.status, m.reason = "failed", f"{type(exc).__name__}: {exc}"[:500]
        ledger.add(kind, m.name, seconds=time.time() - started, status="failed", reason=m.reason, fits=1)


def _predict_val(m: _Model, Xva: Any, cur_va: np.ndarray) -> None:
    z_va = np.asarray(m.estimator.predict(Xva), float)
    price_from_z(cur_va, z_va, label=f"{m.name} validation")
    m.z_val = z_va


def _cv(ledger: FitLedger, cache: CVCache, kind: str, name: str, build: Callable[[], Any], X: Any, ztr, ctr, ytr, folds, *, params: Mapping[str, Any], matrix: str,
        **extra) -> dict[str, Any]:
    ckey = cache.key(kind, name, params, matrix)
    hit = cache.get(ckey)
    if hit is not None:
        ledger.add(kind, name, seconds=0.0, status="ok", fits=0, cache_hit=True, cached_fits=len(hit["per_fold"]), **extra)
        return {**hit, "seconds": float(hit.get("seconds", 0.0)), "cache_hit": True}
    t0 = time.time()
    res = cv_candidate(build, X, ztr, ctr, ytr, folds)
    ledger.add(kind, name, seconds=time.time() - t0, status="ok" if res["status"] == "ok" else "failed", reason=res["reason"],
               fits=len(res["per_fold"]) + (0 if res["status"] == "ok" else 1), **extra)
    cache.put(ckey, res)
    return res


def _cand_record(cand: Mapping[str, Any], res: Mapping[str, Any], origin: str) -> dict[str, Any]:
    return {"candidate_id": cand["candidate_id"], "params": cand["params"], "status": res["status"], "reason": res["reason"], "per_fold": res["per_fold"], "pooled": res["pooled"],
            "seconds": round(res["seconds"], 3), "origin": origin, "cache_hit": bool(res.get("cache_hit", False))}


def _tune_family(family: str, spec: Mapping[str, Any], cfg: Mapping[str, Any], X: np.ndarray, ztr, ctr, ytr, folds, ledger: FitLedger, cache: CVCache, seed: int,
                 device: str | None) -> dict[str, Any]:
    """Randomized 12 (v3) roi Grid cuc bo quanh winner scorer A. Winner A/B tren HOP (pool truoc, luoi sau). Het ngan sach (ke ca SAU ung vien cuoi) => `incomplete`, khong winner tam."""
    entry: dict[str, Any] = {"status": "pending", "reason": None, "complete": False, "candidates": [], "winner_A": None, "winner_B": None, "grid": None}
    tie, n_iter = float(cfg["tie_atol"]), int(cfg["tuning"]["n_iter"])
    pool = sample_pool(family, spec, n_iter, int(cfg["tuning"]["sampler_seed"]))
    started = time.time()
    for index, cand in enumerate(pool):
        if ledger.over_budget():
            entry.update(status="incomplete", reason="time_budget_exceeded")
            break
        build = (lambda c=cand: build_estimator(spec, c["params"], seed=seed, device=device or "cpu"))
        res = _cv(ledger, cache, "pilot" if index == 0 else "cv", cand["candidate_id"], build, X, ztr, ctr, ytr, folds, params=cand["params"], matrix="tree", family=family)
        entry["candidates"].append(_cand_record(cand, res, "random"))
        if index == 0 and not res.get("cache_hit"):
            entry["pilot_projection"] = {"projected_seconds": round((time.time() - started) * n_iter, 1), "remaining_seconds": round(ledger.remaining(), 1),
                                         "note": "chi ghi log; timeout theo thoi gian da chay (khong cat som theo du phong)"}
    if entry["status"] == "pending" and len(entry["candidates"]) == len(pool):
        order = [c["candidate_id"] for c in pool]
        scores_a = {c["candidate_id"]: (c["pooled"]["lift_vnd"] if c["pooled"] else None) for c in entry["candidates"]}
        centre = pick_family_winner(scores_a, order, tie)
        grid_cfg = cfg["tuning"]["grid"]
        axes = grid_cfg["families"].get(family)
        if grid_cfg["enabled"] and axes and centre["winner"] is not None:
            centre_cand = next(c for c in pool if c["candidate_id"] == centre["winner"])
            new, meta = grid_candidates(family, spec["space"], centre_cand["params"], axes, int(grid_cfg["max_configs"]), pool)
            entry["grid"] = {"center": centre, "axes": list(axes), **meta, "candidate_ids": [c["candidate_id"] for c in new]}
            for cand in new:
                if ledger.over_budget():
                    entry.update(status="incomplete", reason="time_budget_exceeded_in_grid")
                    break
                build = (lambda c=cand: build_estimator(spec, c["params"], seed=seed, device=device or "cpu"))
                res = _cv(ledger, cache, "grid", cand["candidate_id"], build, X, ztr, ctr, ytr, folds, params=cand["params"], matrix="tree", family=family)
                entry["candidates"].append(_cand_record(cand, res, "grid"))
            if entry["status"] == "pending":
                pool = pool + new
        if entry["status"] == "pending" and ledger.over_budget():
            entry.update(status="incomplete", reason="time_budget_exceeded_after_last_candidate")          # khong chon winner khi da qua han (GPT 30 M4)
        if entry["status"] == "pending":
            order = [c["candidate_id"] for c in pool]
            for arm, key in (("A", "lift_vnd"), ("B", "lift_log")):
                scores = {c["candidate_id"]: (c["pooled"][key] if c["pooled"] else None) for c in entry["candidates"]}
                pick = pick_family_winner(scores, order, tie)
                entry[f"winner_{arm}"] = {"candidate_id": pick["winner"], "reason": pick["reason"], "best_cv_lift": pick["best"], "tie_group": pick["tie_group"]}
            undefined = [a for a in ("A", "B") if entry[f"winner_{a}"]["candidate_id"] is None]
            if undefined:                                                                                # da chay du cau hinh nhung KHONG co winner => khong phai hoan tat (GPT 32 R2-M2)
                entry["complete"], entry["status"], entry["reason"] = False, "failed", f"no_winner_for_scorer_{'+'.join(undefined)}"
                entry["winner_A"], entry["winner_B"] = None, None
            else:
                entry["complete"], entry["status"] = True, "complete"
    elif entry["status"] == "pending":
        entry["status"], entry["reason"] = "incomplete", "not_all_candidates_evaluated"
    entry["pool"] = pool
    return entry


def _tune_control(name: str, kind: str, cfg: Mapping[str, Any], X: Any, ztr, ctr, ytr, folds, ledger: FitLedger, cache: CVCache, seed: int, features: list[str]) -> dict[str, Any]:
    """RF-L2 (Randomized 12 + grid 3 truc <=27) va Ridge (alpha grid): scorer A (lift_vnd pooled CV), tie theo thu tu pool->luoi. Kiem deadline truoc MOI CV va sau ung vien cuoi."""
    tune = cfg["controls"][name]["tuning"]
    tie = float(cfg["tie_atol"])
    out: dict[str, Any] = {"status": "pending", "candidates": [], "winner": None, "grid": None}
    if kind == "rf":
        spec = {"kind": "rf", "space": tune["space"], "fixed": tune.get("fixed") or {}}
        pool = sample_pool(name, spec, int(tune["n_iter"]), int(tune["sampler_seed"]))
        for cand in pool:
            if ledger.over_budget():
                out.update(status="incomplete", reason="time_budget_exceeded")
                return out
            res = _cv(ledger, cache, "control_cv", cand["candidate_id"], (lambda c=cand: build_estimator(spec, c["params"], seed=seed)), X, ztr, ctr, ytr, folds,
                      params=cand["params"], matrix="tree", family=name)
            out["candidates"].append(_cand_record(cand, res, "random"))
        scores = {c["candidate_id"]: (c["pooled"]["lift_vnd"] if c["pooled"] else None) for c in out["candidates"]}
        centre = pick_family_winner(scores, [c["candidate_id"] for c in pool], tie)
        if centre["winner"] is not None:
            cc = next(c for c in pool if c["candidate_id"] == centre["winner"])
            new, meta = grid_candidates(name, tune["space"], cc["params"], tune["grid_axes"], int(tune["max_configs"]), pool)
            out["grid"] = {"center": centre, "axes": list(tune["grid_axes"]), **meta, "candidate_ids": [c["candidate_id"] for c in new]}
            for cand in new:
                if ledger.over_budget():
                    out.update(status="incomplete", reason="time_budget_exceeded_in_grid")
                    return out
                res = _cv(ledger, cache, "control_grid", cand["candidate_id"], (lambda c=cand: build_estimator(spec, c["params"], seed=seed)), X, ztr, ctr, ytr, folds,
                          params=cand["params"], matrix="tree", family=name)
                out["candidates"].append(_cand_record(cand, res, "grid"))
            pool = pool + new
        scores = {c["candidate_id"]: (c["pooled"]["lift_vnd"] if c["pooled"] else None) for c in out["candidates"]}
        pick = pick_family_winner(scores, [c["candidate_id"] for c in pool], tie)
    else:                                                       # ridge: luoi alpha
        pool = [{"candidate_id": f"ridge-a{i}", "family": name, "params": {"alpha": float(a)}} for i, a in enumerate(tune["alpha_grid"])]
        for cand in pool:
            if ledger.over_budget():
                out.update(status="incomplete", reason="time_budget_exceeded")
                return out
            res = _cv(ledger, cache, "control_cv", cand["candidate_id"], (lambda c=cand: make_ridge(c["params"]["alpha"], features)), _IlocProxy(X), ztr, ctr, ytr, folds,
                      params=cand["params"], matrix="raw", family=name)
            out["candidates"].append(_cand_record(cand, res, "alpha_grid"))
        scores = {c["candidate_id"]: (c["pooled"]["lift_vnd"] if c["pooled"] else None) for c in out["candidates"]}
        pick = pick_family_winner(scores, [c["candidate_id"] for c in pool], tie)
    if ledger.over_budget():
        out.update(status="incomplete", reason="time_budget_exceeded_after_last_candidate")
        return out
    if pick["winner"] is None:
        out.update(status="failed", reason="no_valid_scores")
        return out
    win = next(c for c in pool if c["candidate_id"] == pick["winner"])
    out.update(status="complete", winner={"candidate_id": win["candidate_id"], "params": win["params"], "best_cv_lift": pick["best"]})
    return out


def _matrices(enc: TreeEncoder, enc_block: TreeEncoder, df: pd.DataFrame, features: list[str], *, raw: bool, block: bool = True) -> dict[str, Any]:
    mats: dict[str, Any] = {"tree": enc.transform(df).to_numpy(float)}
    if block:
        mats["tree_block"] = enc_block.transform(add_ratio_block(df)).to_numpy(float)
    if raw:
        mats["raw"] = to_raw(df, features)
    return mats


def _nominal_upper_bound(cfg: Mapping[str, Any], n_folds: int, branch: str, any_xgb: bool, n_families: int) -> dict[str, Any]:
    """Mau so DANH NGHIA (so fit toi da theo hop dong) de doi chieu voi so fit thuc te trong ledger (GPT 26 muc 3)."""
    if branch == "fixed":
        controls = sum(1 for n in CONTROL_NAMES if n in cfg["controls"])
        nom = {"fixed_fits": 1 + controls, "null": int(cfg["null_test"]["n"]) if cfg["null_test"]["enabled"] else 0, "smoke_max": 4 if any_xgb else 0}
    else:
        n_iter, cap = int(cfg["tuning"]["n_iter"]), int(cfg["tuning"]["grid"]["max_configs"])
        rf, ridge = cfg["controls"].get("rf_l2", {}).get("tuning"), cfg["controls"].get("ridge", {}).get("tuning")
        nom = {"family_cv_fits": n_families * (n_iter + (cap if cfg["tuning"]["grid"]["enabled"] else 0)) * n_folds, "refit_max": 2 * n_families,
               "control_cv_fits": ((int(rf["n_iter"]) + int(rf["max_configs"])) * n_folds if rf else 0) + (len(ridge["alpha_grid"]) * n_folds if ridge else 0),
               "control_fits": len(cfg["controls"]), "ablation": (n_folds + 1) if cfg["ablation"]["enabled"] else 0,
               "null": int(cfg["null_test"]["n"]) if cfg["null_test"]["enabled"] else 0, "smoke_max": 4 if any_xgb else 0}
    nom["total"] = sum(v for v in nom.values() if isinstance(v, int))
    return nom


def _schedule_after_dedupe(report: Mapping[str, Any], cfg: Mapping[str, Any], n_folds: int) -> dict[str, Any]:
    """Lich THAT sau dedupe (ung vien ngau nhien + o luoi moi, theo ho/control) so voi da danh gia/cache/timeout (GPT 30 M4)."""
    out: dict[str, Any] = {"n_folds": n_folds, "families": {}, "controls": {}}
    n_iter = int(cfg["tuning"]["n_iter"])
    for fam, e in (report.get("families") or {}).items():
        grid = e.get("grid") or {}
        scheduled = n_iter + int(grid.get("n_new", 0)) if e.get("grid") else n_iter
        evaluated = len(e.get("candidates", []))
        out["families"][fam] = {"status": e.get("status"), "scheduled_candidates": scheduled, "grid_cells": grid.get("n_cells"), "grid_new": grid.get("n_new"), "grid_reused_pool": len(grid.get("reused_pool_ids", [])),
                                "evaluated": evaluated, "cache_hits": sum(1 for c in e.get("candidates", []) if c.get("cache_hit")), "not_evaluated_by_timeout": max(0, scheduled - evaluated)
                                if str(e.get("reason", "")).startswith(("time_budget", "projected")) else 0}
    for name, t in (report.get("control_tuning") or {}).items():
        out["controls"][name] = {"status": t.get("status"), "evaluated": len(t.get("candidates", [])), "grid_new": (t.get("grid") or {}).get("n_new"),
                                 "cache_hits": sum(1 for c in t.get("candidates", []) if c.get("cache_hit"))}
    return out


def _device_verification(device_info: Mapping[str, Any], xgb_device: str | None, any_xgb: bool, models: Mapping[str, _Model], null_test: Mapping[str, Any]) -> dict[str, Any]:
    smoke_unverified = bool(any_xgb and xgb_device is not None and not device_info.get("device_verified"))
    unverified = [n for n, m in models.items() if m.status == "ok" and m.is_xgb and m.actual_device is None]
    mismatch = [f"{n}: yeu cau {xgb_device}, thuc te {m.actual_device}" for n, m in models.items() if getattr(m, "actual_device", None) and xgb_device and m.actual_device != xgb_device]
    nulls = (null_test or {}).get("nulls") or []
    unverified += [f"null#{e['i']}" for e in nulls if e.get("xgb") and e.get("actual_device") is None and "error" not in e]
    mismatch += [f"null#{e['i']}: yeu cau {xgb_device}, thuc te {e['actual_device']}" for e in nulls if e.get("xgb") and e.get("actual_device") and xgb_device and e["actual_device"] != xgb_device]
    return {"smoke_verified": bool(device_info.get("device_verified")) if (any_xgb and xgb_device is not None) else None, "fits_unverified": unverified, "fits_mismatch": mismatch,
            "complete": not (smoke_unverified or unverified or mismatch)}


# --------------------------------------------------------------------------- vai tro (PLAN-LOCK §5)
def _role_specs_cv(champs: Mapping[str, Any], pool_models: Mapping[str, _Model], families_report: Mapping[str, Any], ablation_model: _Model | None, hgb_pure: Mapping[str, Any] | None,
                   cfg: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Khai bao vai tro -> mo hinh nen, DOC LAP voi ten mo hinh thang tong the. `routed=True`: ap chinh sach routing (khoa o validation) cua mo hinh do."""
    specs: dict[str, dict[str, Any]] = {PERSISTENCE: {"model": None, "routed": False}}
    for arm in ("A", "B"):
        n = champs[arm]["winner"]
        base = None if n == PERSISTENCE else n
        specs[f"champion_{arm}"] = {"model": base, "routed": False}
        specs[f"routed_{arm}"] = {"model": base, "routed": base is not None}
    for fam, entry in families_report.items():
        if not entry.get("complete"):
            continue
        for arm in ("A", "B"):
            n = (entry.get(f"winner_{arm}") or {}).get("candidate_id")
            if n and n in pool_models:
                specs[f"finalist:{fam}:{arm}"] = {"model": n, "routed": False}
    for n, m in pool_models.items():
        if m.role == "control":
            specs[f"control:{n}"] = {"model": n, "routed": False}
    if ablation_model is not None and ablation_model.name in pool_models:
        specs["ablation:ratio1"] = {"model": ablation_model.name, "routed": False}
    if hgb_pure is not None:
        specs[cfg["test_lock"]["hgb_pure_name"]] = {"model": hgb_pure["model_name"], "routed": False}
    return specs


def _z_for_roles(specs: Mapping[str, Mapping[str, Any]], z_model: Mapping[str, np.ndarray], routing: Mapping[str, Any], modes: np.ndarray, n: int) -> dict[str, np.ndarray]:
    out: dict[str, np.ndarray] = {}
    for role, spec in specs.items():
        base = spec["model"]
        if base is None:
            out[role] = np.zeros(n)
        elif spec["routed"]:
            use = np.array([routing[base].get(m_, {"use_model": False})["use_model"] for m_ in modes])
            out[role] = np.where(use, z_model[base], 0.0)
        else:
            out[role] = z_model[base]
    return out


def _write_role_predictions(pred_dir: Path, keys: pd.DataFrame, cur: np.ndarray, z_role: Mapping[str, np.ndarray], roles: list[str], label: str) -> list[dict[str, Any]]:
    return [write_test_prediction(pred_dir, role, keys, price_from_z(cur, z_role[role], label=f"{label} {role}")) for role in roles]


def _tuning_lock_view(tuning: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Phan tat dinh cua ket qua tune control cho TUNE-LOCK (bo thoi gian/cache_hit: khong tat dinh)."""
    if tuning is None:
        return None
    return {"status": tuning.get("status"), "winner": tuning.get("winner"), "grid": tuning.get("grid"),
            "candidates_sha256": sha256_json(_stable([{k: c[k] for k in ("candidate_id", "params", "status", "pooled")} for c in tuning.get("candidates", [])]))}


def _donor_payload(report: Mapping[str, Any], hgb_cand: _Model | None, control_tuning: Mapping[str, Any], tune_payload: Mapping[str, Any]) -> dict[str, Any] | None:
    if hgb_cand is None or hgb_cand.status != "ok":
        return None
    controls = {n: t["winner"]["params"] for n, t in control_tuning.items() if t.get("winner")}
    return {"hgb_l1_params": dict(hgb_cand.params), "hgb_l1_candidate": hgb_cand.name, "controls": controls, "tune_lock_sha256": report["locks"]["tune_lock"],
            "preflight_sha256": tune_payload["preflight_sha256"], "config_sha256": tune_payload["config_sha256"]}


def _null_test(cfg, champ_a: str, pool_models, tr_df, ztr, mats_tr, mats_va, ev_va: EvalSet, cur_va, ledger: FitLedger) -> dict[str, Any]:
    null_cfg = cfg["null_test"]
    if not null_cfg["enabled"]:
        return {"status": "disabled"}
    if champ_a == PERSISTENCE or champ_a not in pool_models:
        return {"status": "not_applicable", "reason": "champion_A la persistence (khong co estimator de hoan vi)"}
    m = pool_models[champ_a]
    dates_tr = tr_df["vn_observation_date"].astype(str).to_numpy()
    nulls, requested = [], int(null_cfg["n"])
    for i in range(requested):
        seed_i = int(null_cfg["seed_base"]) + i
        if ledger.over_budget():                                                      # het ngan sach: khong fit them, ghi that bai co ly do (null thieu => khong hoan tat)
            nulls.append({"i": i, "perm_seed": seed_i, "lift_vnd": None, "lift_log": None, "error": "time_budget_exceeded"})
            ledger.add("null", f"{champ_a}#perm{i}", seconds=0.0, status="skipped", reason="time_budget_exceeded", fits=0)
            continue
        t0 = time.time()
        try:
            zp = permute_within_dates(ztr, dates_tr, seed_i)
            est = m.build()
            est.fit(mats_tr[m.matrix], zp)
            zv = np.asarray(est.predict(mats_va[m.matrix]), float)
            price_from_z(cur_va, zv, label=f"null {i}")
            lifts = ev_va.lifts(zv)
            if lifts["lift_vnd"] is None or lifts["lift_log"] is None:
                raise InvalidPredictionError("lift khong xac dinh (mau so persistence = 0)")
            nx = hasattr(est, "get_booster")
            nulls.append({"i": i, "perm_seed": seed_i, **lifts, "xgb": nx, "actual_device": xgb_actual_device(est) if nx else None})
            ledger.add("null", f"{champ_a}#perm{i}", seconds=time.time() - t0, status="ok", fits=1, actual_device=nulls[-1]["actual_device"])
        except Exception as exc:  # noqa: BLE001
            nulls.append({"i": i, "perm_seed": seed_i, "lift_vnd": None, "lift_log": None, "error": f"{type(exc).__name__}: {exc}"[:300]})
            ledger.add("null", f"{champ_a}#perm{i}", seconds=time.time() - t0, status="failed", reason=str(exc)[:200], fits=1)
    real = ev_va.lifts(m.z_val)
    return {"model": champ_a, "nulls": nulls, **null_summary(real, nulls, requested=requested)}


def _run_horizon_impl(access: SplitAccess, features: list[str], horizon: int, cfg: Mapping[str, Any], *, mode: str, out_dir: Path, device_request: str = "auto",
                      donor: Mapping[str, Any] | None = None, env_status: Mapping[str, Any] | None = None, dataset: Mapping[str, Any] | None = None, info: Mapping[str, Any] | None = None,
                      provenance: Mapping[str, Any] | None = None, colab_manifest: Mapping[str, Any] | None = None, ledger: FitLedger | None = None, research: bool = False,
                      cache_dir: Path | None = None, before_outcomes: Callable[[], None] | None = None) -> dict[str, Any]:
    """Chay MOT horizon. Tra report (kem `branch`, `donor_payload` neu nhanh cv, `hgb_pure`, `comparator_scores_validation_only`). `out_dir` bat buoc (khoa + artifact du doan).
    `before_outcomes`: goi SAU khi du doan test da niem phong va TRUOC khi mo nhan (journal ben vung; loi => khong mo nhan)."""
    if out_dir is None:
        raise ValueError("out_dir bat buoc: khoa va artifact du doan test phai duoc ghi ra dia")
    started = time.time()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    h = int(horizon)
    seed = int(cfg["seed"])
    n_boot, boot_seed, stable = int(cfg["bootstrap"]["n"]), int(cfg["bootstrap"]["seed"]), float(cfg["stable_threshold"])
    fixed_h = h in [int(x) for x in cfg["fixed_branch"]["horizons"]]
    branch = "fixed" if fixed_h else "cv"
    ledger = ledger or FitLedger(float(cfg["budget"]["time_budget_seconds"]))
    report: dict[str, Any] = {
        "training_version": TRAINING_VERSION_V4, "config_version": cfg.get("version"), "config_sha256": cfg.get("config_sha256"), "horizon": h, "mode": mode, "branch": branch,
        "research": bool(research), "seed": seed, "smoke": bool(cfg.get("smoke", False)),
        "claim_ceiling": ("fixed_not_tuned" if fixed_h else ("C2_exploratory" if research else "C3_if_confirmed")),
        "features": {"list": list(features), "sha256": feature_list_sha256(features), "n": len(features)},
        "ratio_block": {"version": cfg["ablation"]["block_version"], "sha256": RATIO_BLOCK_SHA256, "definition": RATIO_BLOCK_DEFINITION, "columns": list(RATIO_BLOCK_COLUMNS)},
        "dataset": dict(dataset) if dataset else None, "primary_selection": dict(info) if info else None, "provenance": dict(provenance) if provenance else None,
        "colab_manifest": dict(colab_manifest) if colab_manifest else None, "environment": dict(env_status) if env_status else None,
        "test_policy": "TEST: keys -> (test_lock.json) -> features -> du doan theo vai tro luu artifact tach -> niem phong -> [journal] -> nhan -> cham tu artifact; mot lan (B1 §3)", "locks": {}}

    # ---------------- Giai doan 1: chi TRAIN ----------------
    tr_df = stable_sort(access.get("train"))
    rows = {"train": int(len(tr_df))}
    if rows["train"] < int(cfg["min_rows"]["train"]):
        report.update(status="skipped", reason=f"train {rows['train']} < {cfg['min_rows']['train']}", rows=rows, ledger=ledger.summary(), elapsed_seconds=round(time.time() - started, 1))
        return _finish(report, out_dir, h)
    enc, enc_block = TreeEncoder(features), TreeEncoder(list(features) + list(RATIO_BLOCK_COLUMNS))
    ytr, ctr = tr_df["y_true"].to_numpy(float), tr_df["current_price"].to_numpy(float)
    ztr = to_target(tr_df["y_true"], tr_df["current_price"], "log_ratio")
    families_cfg = cfg["tuning"]["families"]
    any_xgb = any(s["kind"] == "xgb" for s in families_cfg.values()) or any(s["kind"] == "xgb" for s in cfg["controls"].values())
    device_info: dict[str, Any] = {"requested": device_request, "device": None, "fallback_reason": "not_needed", "smokes": []}
    if any_xgb:
        device_info = {"requested": device_request, **resolve_xgb_device(device_request, seed, ledger)}
    xgb_device = device_info["device"]
    report["device"] = device_info

    if branch == "fixed":
        return _run_fixed(access, features, h, cfg, tr_df, rows, enc, enc_block, device_info, xgb_device, any_xgb, ledger, report, donor, out_dir, started, seed, n_boot, boot_seed, stable,
                          before_outcomes)

    pf = preflight_horizon(tr_df, h, cfg, research=research)
    report["preflight"] = pf
    _write_json(out_dir, f"h{h}_preflight.json", pf)
    if pf["status"] != "ok":
        report.update(status="not_evaluated", reason="preflight_infeasible: " + "; ".join(pf["reasons"]), rows=rows, ledger=ledger.summary(), elapsed_seconds=round(time.time() - started, 1))
        return _finish(report, out_dir, h)
    folds = make_folds(tr_df, h, cfg)
    mats_tr = _matrices(enc, enc_block, tr_df, features, raw=True)
    train_digest = _array_digest(row_key_hash(tr_df), ytr, ctr, ztr, mats_tr["tree"])                       # hash THUC cua nhan/gia/ma tran dac trung/khoa hang (GPT 32 M4)
    fold_digest = _array_digest(*[np.asarray(ix, dtype="<i8") for pair in folds for ix in pair])           # hash THUC cua chi so fit/validation tung fold
    cache = CVCache(cache_dir, {"config_sha256": cfg.get("config_sha256"), "horizon": h, "preflight_sha256": pf["sha256"], "mode": mode, "train_rows": rows["train"], "train_digest": train_digest,
                                "fold_digest": fold_digest, "features_sha256": feature_list_sha256(features), "seed": seed, "device": xgb_device,
                                "dataset_content_sha256": (dataset or {}).get("samples_content_sha256"), "dataset_file_sha256": (dataset or {}).get("samples_file_sha256"),
                                "lineage_aggregate": (provenance or {}).get("aggregate_sha256"), "env_fingerprint": (env_status or {}).get("fingerprint")}, n_folds=len(folds))
    report["folds"] = describe_folds(tr_df, folds)
    report["matrix_guards"] = {"train": {"nan": int(np.isnan(mats_tr["tree"]).sum()), "inf": int(np.isinf(mats_tr["tree"]).sum())}, "unknown_domain": {"train": enc.unknown_counts(tr_df)}}
    families_report: dict[str, Any] = {}
    finalists: dict[str, _Model] = {}
    for family, spec in families_cfg.items():
        if spec["kind"] == "xgb" and xgb_device is None:
            families_report[family] = {"status": "skipped", "reason": device_info.get("fallback_reason") or "xgboost_unavailable", "complete": False, "candidates": [], "winner_A": None,
                                       "winner_B": None}
            ledger.add("family", family, seconds=0.0, status="skipped", reason=families_report[family]["reason"], fits=0)
            continue
        entry = _tune_family(family, spec, cfg, mats_tr["tree"], ztr, ctr, ytr, folds, ledger, cache, seed, xgb_device)
        families_report[family] = {k: v for k, v in entry.items() if k != "pool"}
        if entry["complete"]:
            for arm in ("A", "B"):
                win = entry[f"winner_{arm}"]["candidate_id"]
                if win is None:
                    continue
                cand = next(c for c in entry["pool"] if c["candidate_id"] == win)
                if win not in finalists:
                    finalists[win] = _Model(win, family, (lambda c=cand, s=spec: build_estimator(s, c["params"], seed=seed, device=xgb_device or "cpu")), "tree", cand["params"], "finalist")
                finalists[win].roles.append(f"{family}_winner_{arm}")
    for m in finalists.values():
        _fit_train(m, mats_tr, ztr, ctr, ledger, "refit")
    controls: dict[str, _Model] = {}
    control_tuning: dict[str, Any] = {}
    for name in cfg["tuning"]["control_order"]:
        cspec = cfg["controls"][name]
        if cspec["kind"] == "xgb" and xgb_device is None:
            controls[name] = _Model(name, name, lambda: None, "tree", {}, "control")
            controls[name].status, controls[name].reason = "skipped", device_info.get("fallback_reason") or "xgboost_unavailable"
            ledger.add("control", name, seconds=0.0, status="skipped", reason=controls[name].reason, fits=0)
            continue
        if name in ("rf_l2", "ridge"):
            kind = "rf" if name == "rf_l2" else "ridge"
            control_tuning[name] = _tune_control(name, kind, cfg, mats_tr["tree"] if kind == "rf" else mats_tr["raw"], ztr, ctr, ytr, folds, ledger, cache, seed, features)
            if control_tuning[name]["status"] != "complete":
                controls[name] = _Model(name, name, lambda: None, "tree" if kind == "rf" else "raw", {}, "control")
                controls[name].status, controls[name].reason = "failed", f"tuning_{control_tuning[name]['status']}: {control_tuning[name].get('reason')}"
                continue
            params = control_tuning[name]["winner"]["params"]
            if kind == "rf":
                controls[name] = _Model(name, name, (lambda p=params: build_estimator({"kind": "rf"}, p, seed=seed)), "tree", params, "control")
            else:
                controls[name] = _Model(name, name, (lambda p=params: make_ridge(p["alpha"], features)), "raw", params, "control")
        else:
            params = cspec["params"]
            controls[name] = _Model(name, name, (lambda s=cspec, p=params: build_estimator(s, p, seed=seed, device=xgb_device or "cpu")), "tree", params, "control")
        _fit_train(controls[name], mats_tr, ztr, ctr, ledger, "control")
    # ablation CV (TRAIN) - quyet dinh nhan SAU validation (nhu v3)
    ablation: dict[str, Any] = {"enabled": bool(cfg["ablation"]["enabled"]), "status": "not_run", "reason": None}
    ablation_model: _Model | None = None
    abl_res = abl_raw_cv = None
    ab_family = cfg["ablation"]["family"]
    winner_id = ((families_report.get(ab_family) or {}).get("winner_A") or {}).get("candidate_id")
    if ablation["enabled"]:
        if winner_id is None or finalists.get(winner_id) is None or finalists[winner_id].status != "ok":
            ablation.update(status="skipped", reason="family_incomplete_or_no_winner")
        elif ledger.over_budget():
            ablation.update(status="skipped", reason="time_budget_exceeded")
        else:
            raw_fin = finalists[winner_id]
            abl_res = _cv(ledger, cache, "ablation", f"{winner_id}+{cfg['ablation']['block_version']}", raw_fin.build, mats_tr["tree_block"], ztr, ctr, ytr, folds,
                          params=raw_fin.params, matrix="tree_block")
            abl_raw_cv = next(c for c in families_report[ab_family]["candidates"] if c["candidate_id"] == winner_id)
            if abl_res["status"] != "ok":
                ablation.update(status="failed", reason=abl_res["reason"])
            else:
                ablation_model = _Model(f"{ab_family}-ratio1", ab_family, raw_fin.build, "tree_block", raw_fin.params, "ablation")
                _fit_train(ablation_model, mats_tr, ztr, ctr, ledger, "ablation")
                if ablation_model.status != "ok":
                    ablation.update(status="failed" if ablation_model.status == "failed" else "skipped", reason=ablation_model.reason)
                    ablation_model = None
    # ---- TUNE-LOCK ---- (TRAIN-only; khong chua dau vet validation/test)
    hgb_win = ((families_report.get("hgb_l1") or {}).get("winner_A") or {}).get("candidate_id")
    hgb_cand = finalists.get(hgb_win) if hgb_win else None
    tune_payload = {
        "horizon": h, "branch": "cv", "mode": mode, "config_sha256": cfg.get("config_sha256"), "preflight_sha256": pf["sha256"], "train_digest": train_digest, "fold_digest": fold_digest,
        "families": {f: {"complete": e.get("complete"), "winner_A": e.get("winner_A"), "winner_B": e.get("winner_B"), "n_candidates": len(e.get("candidates", [])),
                         "candidates_sha256": sha256_json(_stable([{k: c[k] for k in ("candidate_id", "params", "status", "pooled")} for c in e.get("candidates", [])])), "grid": e.get("grid")}
                     for f, e in families_report.items()},
        "finalists": {n: {"family": m.family, "params": m.params, "roles": m.roles, "status": m.status} for n, m in finalists.items()},
        "controls": {n: {"params": m.params, "status": m.status, "tuning": _tuning_lock_view(control_tuning.get(n))} for n, m in controls.items()},
        "ablation_cv": {"status": ablation["status"], "pooled": (abl_res or {}).get("pooled"), "per_fold": (abl_res or {}).get("per_fold")}}
    report["locks"]["tune_lock"] = access.advance("tune_locked", "tune_lock", _stable(tune_payload), out_dir / f"h{h}_tune_lock.json")
    report["families"] = families_report
    report["control_tuning"] = control_tuning
    # ---------------- Giai doan 2: VALIDATION ----------------
    va_df = stable_sort(access.get("validation"))
    rows["validation"] = int(len(va_df))
    if rows["validation"] < int(cfg["min_rows"]["validation"]):
        report.update(status="skipped", reason=f"validation {rows['validation']} < {cfg['min_rows']['validation']}", rows=rows, ledger=ledger.summary(), elapsed_seconds=round(time.time() - started, 1))
        return _finish(report, out_dir, h)
    ev = {"train": EvalSet(tr_df, n_boot=n_boot, seed=boot_seed, stable_threshold=stable), "validation": EvalSet(va_df, n_boot=n_boot, seed=boot_seed, stable_threshold=stable)}
    mats_va = _matrices(enc, enc_block, va_df, features, raw=True)
    report["matrix_guards"]["unknown_domain"]["validation"] = enc.unknown_counts(va_df)
    cur_va = va_df["current_price"].to_numpy(float)
    pool_all: dict[str, _Model] = {**finalists, **({ablation_model.name: ablation_model} if ablation_model else {}), **{k: v for k, v in controls.items() if v.status == "ok"}}
    for m in pool_all.values():
        if m.status == "ok":
            _predict_val(m, mats_va[m.matrix], cur_va)
    if ablation_model is not None and ablation_model.status == "ok":
        raw_fin = finalists[winner_id]
        incr = ev["validation"].incr_lift(raw_fin.z_val, ablation_model.z_val)
        decision = ablation_decision(incr_lift=incr["incr_lift_vnd"], incr_ci_lower=(incr["ci95_hotel"] or [None])[0],
                                     per_fold_block_mae=[f["mae_vnd"] for f in abl_res["per_fold"]], per_fold_raw_mae=[f["mae_vnd"] for f in abl_raw_cv["per_fold"]], cfg=cfg["ablation"])
        ablation.update(status="evaluated", raw_candidate=winner_id, block_version=cfg["ablation"]["block_version"], decision=decision, validation_incr=incr)
        if not decision["accepted"]:
            pool_all.pop(ablation_model.name, None)
            ablation_model = None
    report["ablation"] = ablation
    pool_models = {k: v for k, v in pool_all.items() if v.status == "ok" and v.z_val is not None}
    order: list[str] = []
    for family in families_cfg:
        order += sorted(n for n, m in pool_models.items() if m.family == family and m.role in ("finalist", "ablation"))
    order += [n for n in cfg["tuning"]["control_order"] if n in pool_models]
    tol20 = float(cfg["accuracy_tolerance"])
    table: dict[str, Any] = {}
    for name, m in pool_models.items():
        table[name] = {"family": m.family, "role": m.role, "roles": m.roles, "params": m.params, "matrix": m.matrix, "train_in_sample": _summ(ev["train"], m.z_train, tol20, with_ci=False),
                       "validation": _summ(ev["validation"], m.z_val, tol20), "actual_device": m.actual_device}
    p_val = _summ(ev["validation"], np.zeros(len(va_df)), tol20)
    p_train = _summ(ev["train"], np.zeros(len(tr_df)), tol20, with_ci=False)
    scores = {n: {"lift_vnd": r["validation"]["lift_vnd"], "lift_log": r["validation"]["lift_log"]} for n, r in table.items()}
    champs = {arm: champion(arm, scores, order, float(cfg["tie_atol"])) for arm in ("A", "B")}
    report["finalists"] = {n: r for n, r in table.items() if r["role"] in ("finalist", "ablation")}
    report["controls"] = {n: ({**table[n]} if n in table else {"status": controls[n].status, "reason": controls[n].reason}) for n in controls}
    report["persistence"] = {"train_in_sample": p_train, "validation": p_val}
    report["champions"] = {arm: dict(c) for arm, c in champs.items()}
    routing, routed_val = {}, {}
    va_modes = va_df["inference_mode"].astype(str).to_numpy()
    for arm, c in champs.items():
        name = c["winner"]
        if name == PERSISTENCE or name in routing:
            continue
        policy: dict[str, Any] = {}
        for md in cfg["routing"]["modes"]:
            mask = va_modes == md
            stats = ev["validation"].mask_lift(pool_models[name].z_val, mask) if mask.any() else {"n": 0, "n_hotels_active": 0, "n_dates": 0, "lift_vnd": None, "ci95_hotel_full_split_population": None}
            policy[md] = {**mode_policy(stats, cfg["routing"], float(cfg["tie_atol"])), "validation_stats": stats}
        for md in sorted(set(va_modes) - set(cfg["routing"]["modes"])):
            policy[md] = {"use_model": False, "reason": "mode_not_configured"}
        routing[name] = policy
        use = np.array([policy.get(m_, {"use_model": False})["use_model"] for m_ in va_modes])
        routed_val[name] = np.where(use, pool_models[name].z_val, 0.0)
    report["routing"] = {"policy_by_model": routing, "source": "VALIDATION only"}
    report["validation_table"] = {PERSISTENCE: {"train_in_sample": p_train, "validation": p_val}, **table,
                                  **{f"routed:{n}": {"routed_from": n, "validation": _summ(ev["validation"], z, tol20)} for n, z in routed_val.items()}}
    report["null_test"] = _null_test(cfg, champs["A"]["winner"], pool_models, tr_df, ztr, mats_tr, mats_va, ev["validation"], cur_va, ledger)
    report["comparator_scores_validation_only"] = {n: {"lift_vnd": s["lift_vnd"], "lift_log": s["lift_log"]} for n, s in scores.items()}
    hgb_pure = None
    if hgb_cand is not None and hgb_cand.status == "ok" and hgb_cand.name in pool_models:
        hgb_pure = {"role": cfg["test_lock"]["hgb_pure_name"], "model_name": hgb_cand.name, "family": "hgb_l1", "params": hgb_cand.params, "params_sha256": sha256_json(hgb_cand.params),
                    "matrix": "tree", "n_features": len(features), "features": list(features), "features_sha256": feature_list_sha256(features),
                    "config_sha256": cfg.get("config_sha256"), "tune_lock_sha256": report["locks"]["tune_lock"], "horizon": h, "source": "hgb_l1 winner scorer A (TRAIN CV)"}
    report["hgb_pure"] = hgb_pure
    report["deadline"] = {"budget_seconds": ledger.budget, "elapsed_seconds": round(ledger.elapsed(), 3), "exceeded_before_eval_lock": bool(ledger.over_budget())}
    # ---- vai tro (PLAN-LOCK §5) + du doan VALIDATION theo vai tro (artifact co khoa hang/SHA) ----
    role_specs = _role_specs_cv(champs, pool_models, families_report, ablation_model, hgb_pure, cfg)
    z_val_role = _z_for_roles(role_specs, {n: m.z_val for n, m in pool_models.items()}, routing, va_modes, len(va_df))
    val_keys = va_df[[c for c in ("hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date", "warehouse_record_id") if c in va_df.columns]].reset_index(drop=True)
    val_receipts = _write_role_predictions(out_dir / "val_pred" / f"h{h}", val_keys, cur_va, z_val_role, list(role_specs), "VALIDATION")
    val_receipt = {"horizon": h, "roles": val_receipts, "row_keys_sha256": row_key_hash(val_keys), "n_rows": int(len(val_keys))}
    val_receipt_sha = write_lock(out_dir / f"h{h}_val_pred_receipt.json", val_receipt)
    report["val_pred_receipt_sha256"] = val_receipt_sha
    # ---- EVAL-LOCK ----
    eval_payload = {"horizon": h, "champions": {a: {k: c[k] for k in ("winner", "reason", "best", "tie_group", "metric")} for a, c in champs.items()},
                    "routing": {n: {m_: p.get("use_model") for m_, p in pol.items()} for n, pol in routing.items()}, "ablation": {"status": ablation.get("status"),
                    "accepted": (ablation.get("decision") or {}).get("accepted")}, "pool": sorted(pool_models), "role_specs": role_specs, "tune_lock_sha256": report["locks"]["tune_lock"],
                    "val_pred_receipt_sha256": val_receipt_sha, "val_row_keys_sha256": val_receipt["row_keys_sha256"]}
    report["locks"]["eval_lock"] = access.advance("eval_locked", "eval_lock", _stable(eval_payload), out_dir / f"h{h}_eval_lock.json")
    te_keys = access.test_keys()
    report["role_specs"] = role_specs
    report["nominal_vs_actual"] = {"nominal": _nominal_upper_bound(cfg, len(folds), "cv", any_xgb, len(families_cfg)), "cache": {"hits": cache.hits, "puts": cache.puts, "rejected": cache.rejected},
                                   "schedule_after_dedupe": _schedule_after_dedupe(report, cfg, len(folds))}
    return _stage3(access, report, cfg, features, enc, enc_block, pool_models, routing, role_specs, te_keys, out_dir, h, started, rows, ledger, stable, n_boot, boot_seed, champs,
                   all_models={**finalists, **controls, **({ablation_model.name: ablation_model} if ablation_model else {})}, device_info=device_info, xgb_device=xgb_device, any_xgb=any_xgb,
                   donor_payload=_donor_payload(report, hgb_cand, control_tuning, tune_payload), before_outcomes=before_outcomes)


def run_horizon_v4(access: SplitAccess, features: list[str], horizon: int, cfg: Mapping[str, Any], *, info: Mapping[str, Any] | Callable[[], Mapping[str, Any]] | None = None,
                   **kwargs: Any) -> dict[str, Any]:
    """Chay MOT horizon (xem `_run_horizon_impl`). `info` co the la callable: chi duoc goi SAU khi run xong (thong tin mau so primary tu projection co cau truc, khong tham gia quyet dinh)."""
    report = _run_horizon_impl(access, features, horizon, cfg, info=None, **kwargs)
    if info is not None:
        report["primary_selection"] = dict(info() if callable(info) else info)
        _write_json(Path(kwargs["out_dir"]), f"h{int(horizon)}_report.json", report)
    return report


def _stage3(access: SplitAccess, report: dict[str, Any], cfg, features, enc, enc_block, pool_models: Mapping[str, _Model], routing, role_specs: Mapping[str, Mapping[str, Any]],
            te_keys: pd.DataFrame, out_dir: Path, h: int, started: float, rows: dict[str, int], ledger: FitLedger, stable: float, n_boot: int, boot_seed: int, champs, *,
            all_models: Mapping[str, _Model], device_info: Mapping[str, Any], xgb_device: str | None, any_xgb: bool, donor_payload: Mapping[str, Any] | None,
            before_outcomes: Callable[[], None] | None) -> dict[str, Any]:
    """test_lock (khoa vai tro + khoa hang) -> features test (khong nhan) -> du doan tung vai tro -> artifact + receipt -> niem phong -> [journal] -> nhan -> cham TU ARTIFACT."""
    roles = list(role_specs)
    pred_rel = f"{cfg['test_lock']['artifact_dir']}/h{h}"
    pred_dir = out_dir / pred_rel
    test_lock_payload = {"horizon": h, "roles": roles, "role_specs": {r: dict(s) for r, s in role_specs.items()}, "row_keys_sha256": row_key_hash(te_keys), "n_rows": int(len(te_keys)),
                         "eval_lock_sha256": report["locks"]["eval_lock"], "tune_lock_sha256": report["locks"]["tune_lock"], "pred_dir": pred_rel}
    report["test_lock_roles"] = roles
    report["locks"]["test_lock"] = access.advance("test_locked", "test_lock", test_lock_payload, out_dir / f"h{h}_test_lock.json")
    te_feat = aligned_to(access.test_features(), te_keys)                     # CHI feature (khong y_*/label_*/has_label_*), cung thu tu khoa da khoa
    cur_te = te_feat["current_price"].to_numpy(float)
    used = sorted({s["model"] for s in role_specs.values() if s["model"] is not None})
    need = {pool_models[m].matrix for m in used}
    mats_te: dict[str, Any] = {"tree": enc.transform(te_feat).to_numpy(float)}
    if "tree_block" in need:
        mats_te["tree_block"] = enc_block.transform(add_ratio_block(te_feat)).to_numpy(float)
    if "raw" in need:
        mats_te["raw"] = to_raw(te_feat, features)
    z_model = {name: np.asarray(pool_models[name].estimator.predict(mats_te[pool_models[name].matrix]), float) for name in used}
    te_modes = te_feat["inference_mode"].astype(str).to_numpy()
    z_role = _z_for_roles(role_specs, z_model, routing, te_modes, len(te_feat))
    receipts = _write_role_predictions(pred_dir, te_keys, cur_te, z_role, roles, "TEST")
    receipt = {"horizon": h, "roles": receipts, "row_keys_sha256": test_lock_payload["row_keys_sha256"], "test_lock_sha256": report["locks"]["test_lock"]}
    receipt_sha = write_lock(out_dir / f"h{h}_test_pred_receipt.json", receipt)
    access.seal_predictions(receipt_sha)
    report["test_pred_receipt_sha256"] = receipt_sha
    if before_outcomes is not None:                                           # journal ben vung: dong bo khoa/receipt/du doan + marker TRUOC khi mo nhan; loi => khong mo nhan
        before_outcomes()
    # ---- cham tu artifact (khong dung estimator) ----
    te_out = aligned_to(access.test_outcomes(), te_keys)
    rows["test"] = int(len(te_out))
    ev_te = EvalSet(te_out, n_boot=n_boot, seed=boot_seed, stable_threshold=stable)
    tol20 = float(cfg["accuracy_tolerance"])
    z_score: dict[str, np.ndarray] = {}
    for role in roles:
        price = read_test_prediction(pred_dir, role, te_keys, receipt)
        z_score[role] = np.log(price / te_out["current_price"].to_numpy(float))
    report["test"] = {"locked": True, "prespecified_roles": roles, "role_specs": {r: dict(s) for r, s in role_specs.items()}, "table": {}, "strata": {}, "paired_vs_controls": {},
                      "scored_from": "test_pred artifacts"}
    for role in roles:
        s = _summ(ev_te, z_score[role], tol20)
        s["median_pred_over_current_minus1_on_exact_unchanged"] = ev_te.exact_unchanged_bias(z_score[role])
        report["test"]["table"][role] = s
        if role != PERSISTENCE:
            report["test"]["strata"][role] = ev_te.strata(z_score[role])
    for arm in ("A", "B"):
        if f"champion_{arm}" not in z_score or role_specs[f"champion_{arm}"]["model"] is None:
            continue
        report["test"]["paired_vs_controls"][f"champion_{arm}"] = {c: ev_te.incr_lift(z_score[f"control:{c}"], z_score[f"champion_{arm}"]) for c in CONTROL_NAMES if f"control:{c}" in z_score}
    report["rows"] = rows
    ledger_summary = ledger.summary(report.get("nominal_vs_actual", {}).get("nominal"))
    ledger_summary["total_fits"] = int(sum(int(e.get("fits", 1)) for e in ledger.entries))
    report["ledger"] = ledger_summary
    report["device"]["verification"] = _device_verification(device_info, xgb_device, any_xgb, all_models, report.get("null_test") or {})
    issues = contract_issues(report, cfg, all_models)
    report["contract_issues"] = issues
    report["contract_complete"] = not issues
    report["warnings"] = issues + (["moi truong lech phien ban da ghim (exploratory_env_drift)"] if (report.get("environment") or {}).get("status") == "exploratory_env_drift" else []) + (
        ["run smoke: khong phai ket qua"] if cfg.get("smoke") else [])
    report["claims"] = {"claim_ceiling": report["claim_ceiling"], "claim_ready": False,
                        "why": "claim C3 can PASS RESULTS + exposure ledger audit (holdout validity); runner khong tu tuyen bo"}
    report["status"] = "ok"
    report["elapsed_seconds"] = round(time.time() - started, 1)
    report["donor_payload"] = dict(donor_payload) if donor_payload else None
    return _finish(report, out_dir, h)


def contract_issues(report: Mapping[str, Any], cfg: Mapping[str, Any], all_models: Mapping[str, _Model]) -> list[str]:
    """Hop dong tinh tu danh sach DA DANG KY theo nhanh (GPT 32 R2-M2): `contract_complete` chi khi KHONG co van de nao. `persistence_only` do thieu donor la nhanh duoc phep (khong van de)."""
    issues: list[str] = []
    branch = report.get("branch")
    if branch == "cv":
        for fam in cfg["tuning"]["families"]:
            e = (report.get("families") or {}).get(fam) or {}
            if not (e.get("complete") and (e.get("winner_A") or {}).get("candidate_id") and (e.get("winner_B") or {}).get("candidate_id")):
                issues.append(f"ho {fam}: khong hoan tat hoac thieu winner ({e.get('status')}: {e.get('reason')})")
        for fam, m in ((n, all_models.get(n)) for n, mm in all_models.items() if mm.role == "finalist"):
            if m is None or m.status != "ok":
                issues.append(f"finalist {fam}: {getattr(m, 'status', None)}")
        for name in cfg["tuning"]["control_order"]:
            m = all_models.get(name)
            if m is None or m.status != "ok":
                issues.append(f"control {name}: {getattr(m, 'status', 'vang')} ({getattr(m, 'reason', None)})")
        if cfg["ablation"]["enabled"] and (report.get("ablation") or {}).get("status") != "evaluated":
            issues.append(f"ablation chua danh gia: {(report.get('ablation') or {}).get('status')} ({(report.get('ablation') or {}).get('reason')})")
    elif branch == "fixed" and report.get("branch_mode") == "fixed":
        expected = [PIPELINE_FIXED] + [n for n in CONTROL_NAMES if n in cfg["controls"]]
        for name in expected:
            m = all_models.get(name)
            if m is None or m.status != "ok":
                why = (report.get("controls_missing") or {}).get(name) or getattr(m, "reason", None) or "vang"
                issues.append(f"{name}: {getattr(m, 'status', 'vang')} ({why})")
    if (report.get("null_test") or {}).get("status") not in ("ok", "not_applicable", "disabled"):
        issues.append(f"null hoan vi khong hoan tat: {(report.get('null_test') or {}).get('status')}")
    if not report["device"]["verification"]["complete"]:
        issues.append("thiet bi XGBoost khong xac minh/khong khop")
    if (report.get("deadline") or {}).get("exceeded_before_eval_lock"):
        issues.append("qua han ngan sach truoc EVAL-LOCK (cac fit cuoi chay qua han)")
    return issues


def _run_fixed(access, features, h, cfg, tr_df, rows, enc, enc_block, device_info, xgb_device, any_xgb, ledger, report, donor, out_dir, started, seed, n_boot, boot_seed, stable,
               before_outcomes):
    ztr = to_target(tr_df["y_true"], tr_df["current_price"], "log_ratio")
    ctr = tr_df["current_price"].to_numpy(float)
    report["donor"] = dict(donor) if donor else None
    mats_tr = {"tree": enc.transform(tr_df).to_numpy(float), "raw": to_raw(tr_df, features)}
    report["matrix_guards"] = {"train": {"nan": int(np.isnan(mats_tr["tree"]).sum()), "inf": int(np.isinf(mats_tr["tree"]).sum())}, "unknown_domain": {"train": enc.unknown_counts(tr_df)}}
    models: dict[str, _Model] = {}
    mode = "fixed" if donor else "persistence_only"
    if donor:
        hspec = cfg["tuning"]["families"]["hgb_l1"]
        models[PIPELINE_FIXED] = _Model(PIPELINE_FIXED, "hgb_l1", (lambda p=donor["hgb_l1_params"]: build_estimator(hspec, p, seed=seed)), "tree", donor["hgb_l1_params"], "fixed_pipeline")
        for name in CONTROL_NAMES:
            if name not in cfg["controls"]:
                continue
            cspec = cfg["controls"][name]
            if name in ("hgb_l2", "xgb_l2"):
                if cspec["kind"] == "xgb" and xgb_device is None:
                    report.setdefault("controls_missing", {})[name] = device_info.get("fallback_reason") or "xgboost_unavailable"
                    continue
                params = cspec["params"]
                models[name] = _Model(name, name, (lambda s=cspec, p=params: build_estimator(s, p, seed=seed, device=xgb_device or "cpu")), "tree", params, "control")
            elif name in (donor.get("controls") or {}):                                   # rf_l2 / ridge: tham so TUNE o h3 (donor)
                params = donor["controls"][name]
                if name == "rf_l2":
                    models[name] = _Model(name, name, (lambda p=params: build_estimator({"kind": "rf"}, p, seed=seed)), "tree", params, "control")
                else:
                    models[name] = _Model(name, name, (lambda p=params: make_ridge(p["alpha"], features)), "raw", params, "control")
            else:
                report.setdefault("controls_missing", {})[name] = "donor_has_no_params"       # thieu cau hinh donor => ghi thieu, KHONG gan mac dinh
        for m in models.values():
            _fit_train(m, mats_tr, ztr, ctr, ledger, "fixed_fit")
    tune_payload = {"horizon": h, "branch": "fixed", "mode": mode, "config_sha256": cfg.get("config_sha256"),
                    "donor": ({k: donor.get(k) for k in ("source_horizon", "hgb_l1_params", "hgb_l1_candidate", "tune_lock_sha256", "preflight_sha256", "config_sha256", "controls")} if donor else None),
                    "pipeline": PIPELINE_FIXED if donor else None, "matrix": "tree", "ratio_block": False, "n_features": len(features),
                    "models": {n: {"params": m.params, "status": m.status} for n, m in models.items()}, "controls_missing": report.get("controls_missing")}
    report["locks"]["tune_lock"] = access.advance("tune_locked", "tune_lock", _stable(tune_payload), out_dir / f"h{h}_tune_lock.json")
    va_df = stable_sort(access.get("validation"))
    rows["validation"] = int(len(va_df))
    ev = {"train": EvalSet(tr_df, n_boot=n_boot, seed=boot_seed, stable_threshold=stable), "validation": EvalSet(va_df, n_boot=n_boot, seed=boot_seed, stable_threshold=stable)}
    mats_va = {"tree": enc.transform(va_df).to_numpy(float), "raw": to_raw(va_df, features)}
    cur_va = va_df["current_price"].to_numpy(float)
    pool_models = {n: m for n, m in models.items() if m.status == "ok"}
    for m in pool_models.values():
        _predict_val(m, mats_va[m.matrix], cur_va)
    tol20 = float(cfg["accuracy_tolerance"])
    table = {n: {"family": m.family, "role": m.role, "params": m.params, "matrix": m.matrix, "train_in_sample": _summ(ev["train"], m.z_train, tol20, with_ci=False),
                 "validation": _summ(ev["validation"], m.z_val, tol20)} for n, m in pool_models.items()}
    p_val = _summ(ev["validation"], np.zeros(len(va_df)), tol20)
    report["persistence"] = {"validation": p_val}
    report["validation_table"] = {PERSISTENCE: {"validation": p_val}, **table}
    report["comparator_scores_validation_only"] = {n: {"lift_vnd": s["validation"]["lift_vnd"], "lift_log": s["validation"]["lift_log"]} for n, s in table.items()}
    if cfg["null_test"]["enabled"]:
        report["null_test"] = (_null_test(cfg, PIPELINE_FIXED, pool_models, tr_df, ztr, mats_tr, mats_va, ev["validation"], cur_va, ledger) if PIPELINE_FIXED in pool_models
                               else {"status": "not_applicable", "reason": "khong co pipeline hoc (persistence-only)"})
    else:
        report["null_test"] = {"status": "disabled"}
    hgb_pure = ({"role": cfg["test_lock"]["hgb_pure_name"], "model_name": PIPELINE_FIXED, "family": "hgb_l1", "params": pool_models[PIPELINE_FIXED].params,
                 "params_sha256": sha256_json(pool_models[PIPELINE_FIXED].params), "matrix": "tree", "n_features": len(features), "features": list(features),
                 "features_sha256": feature_list_sha256(features), "config_sha256": cfg.get("config_sha256"), "tune_lock_sha256": report["locks"]["tune_lock"], "horizon": h,
                 "donor_horizon": donor["source_horizon"], "source": "hgb_l1_fixed[donor]"} if PIPELINE_FIXED in pool_models else None)
    report["hgb_pure"] = hgb_pure
    role_specs: dict[str, dict[str, Any]] = {PERSISTENCE: {"model": None, "routed": False}}
    if PIPELINE_FIXED in pool_models:
        role_specs[f"pipeline:{PIPELINE_FIXED}"] = {"model": PIPELINE_FIXED, "routed": False}
    for n, m in pool_models.items():
        if m.role == "control":
            role_specs[f"control:{n}"] = {"model": n, "routed": False}
    if hgb_pure is not None:
        role_specs[cfg["test_lock"]["hgb_pure_name"]] = {"model": PIPELINE_FIXED, "routed": False}
    report["deadline"] = {"budget_seconds": ledger.budget, "elapsed_seconds": round(ledger.elapsed(), 3), "exceeded_before_eval_lock": bool(ledger.over_budget())}
    z_val_role = _z_for_roles(role_specs, {n: m.z_val for n, m in pool_models.items()}, {}, va_df["inference_mode"].astype(str).to_numpy(), len(va_df))
    val_keys = va_df[[c for c in ("hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date", "warehouse_record_id") if c in va_df.columns]].reset_index(drop=True)
    val_receipts = _write_role_predictions(out_dir / "val_pred" / f"h{h}", val_keys, cur_va, z_val_role, list(role_specs), "VALIDATION")
    val_receipt = {"horizon": h, "roles": val_receipts, "row_keys_sha256": row_key_hash(val_keys), "n_rows": int(len(val_keys))}
    val_receipt_sha = write_lock(out_dir / f"h{h}_val_pred_receipt.json", val_receipt)
    report["val_pred_receipt_sha256"] = val_receipt_sha
    eval_payload = {"horizon": h, "branch": "fixed", "mode": mode, "role_specs": role_specs, "tune_lock_sha256": report["locks"]["tune_lock"], "no_champion_no_routing": True,
                    "val_pred_receipt_sha256": val_receipt_sha, "val_row_keys_sha256": val_receipt["row_keys_sha256"]}
    report["locks"]["eval_lock"] = access.advance("eval_locked", "eval_lock", _stable(eval_payload), out_dir / f"h{h}_eval_lock.json")
    te_keys = access.test_keys()
    report["branch_mode"] = mode
    report["role_specs"] = role_specs
    report["nominal_vs_actual"] = {"nominal": _nominal_upper_bound(cfg, 0, "fixed", any_xgb, 1), "cache": {"hits": 0, "puts": 0, "rejected": 0}, "schedule_after_dedupe": {"fixed_models": sorted(models)}}
    return _stage3(access, report, cfg, features, enc, enc_block, pool_models, {}, role_specs, te_keys, out_dir, h, started, rows, ledger, stable, n_boot, boot_seed, {},
                   all_models=models, device_info=device_info, xgb_device=xgb_device, any_xgb=any_xgb, donor_payload=None, before_outcomes=before_outcomes)


def _finish(report: dict[str, Any], out_dir: Path, h: int) -> dict[str, Any]:
    _write_json(out_dir, f"h{h}_report.json", report)
    return report
