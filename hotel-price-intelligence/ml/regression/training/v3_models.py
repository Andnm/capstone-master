# v3 candidate pool sampling and estimator factories with XGBoost device smoke test
from __future__ import annotations

import importlib.util
import json
import time
import warnings
from typing import Any, Mapping

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestRegressor
from sklearn.model_selection import ParameterSampler

from .models import make_ridge

XGB_OBJECTIVES = ("reg:absoluteerror", "reg:pseudohubererror")


def xgboost_importable() -> bool:
    return importlib.util.find_spec("xgboost") is not None


def sample_pool(family: str, spec: Mapping[str, Any], n_iter: int, seed: int) -> list[dict[str, Any]]:
    draws = list(ParameterSampler(spec["space"], n_iter=int(n_iter), random_state=int(seed)))
    pool = [{"candidate_id": f"{family}-{i:02d}", "family": family, "params": {k: _plain(v) for k, v in sorted(p.items())}} for i, p in enumerate(draws)]
    keys = {tuple(sorted(c["params"].items())) for c in pool}
    if len(keys) != len(pool):
        raise ValueError(f"pool {family} co candidate trung nhau")
    return pool


def _plain(value: Any) -> Any:
    return value.item() if hasattr(value, "item") else value


def build_estimator(spec: Mapping[str, Any], params: Mapping[str, Any], *, seed: int, device: str = "cpu"):
    kind = spec["kind"]
    merged = {**(spec.get("fixed") or {}), **dict(params)}
    if kind == "hgb":
        return HistGradientBoostingRegressor(loss=spec["loss"], random_state=int(seed), **merged)
    if kind == "rf":
        return RandomForestRegressor(random_state=int(seed), n_jobs=-1, **merged)
    if kind == "xgb":
        import xgboost  # noqa: PLC0415
        return xgboost.XGBRegressor(objective=spec["objective"], random_state=int(seed), device=device, n_jobs=-1, **merged)
    raise ValueError(f"kind khong ho tro: {kind!r}")


def build_control(name: str, cfg: Mapping[str, Any], horizon: int, *, seed: int, device: str, features: list[str]):
    spec = cfg["controls"][name]
    if spec["kind"] == "ridge":
        return make_ridge(float(spec["params"]["alpha"]), features), "raw"
    params = spec["params_by_horizon"][str(horizon)] if "params_by_horizon" in spec else spec["params"]
    return build_estimator(spec, params, seed=seed, device=device), "tree"


def xgb_actual_device(estimator: Any) -> str | None:
    try:
        config = json.loads(estimator.get_booster().save_config())
        device = str(config["learner"]["generic_param"]["device"])
    except Exception:  # noqa: BLE001
        return None
    return "cuda" if device.startswith("cuda") else ("cpu" if device.startswith("cpu") else device)


def xgb_smoke(objective: str, device: str, seed: int) -> dict[str, Any]:
    started = time.time()
    try:
        import xgboost  # noqa: PLC0415
        rng = np.random.default_rng(int(seed))
        X = rng.normal(size=(400, 6))
        y = rng.normal(scale=0.02, size=400)
        extra = {"huber_slope": 0.05} if objective == "reg:pseudohubererror" else {}
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            model = xgboost.XGBRegressor(objective=objective, tree_method="hist", device=device, n_estimators=5, max_depth=2, random_state=int(seed), n_jobs=1, **extra)
            model.fit(X, y)
            pred = np.asarray(model.predict(X), float)
        messages = sorted({str(w.message)[:200] for w in caught})
        actual = xgb_actual_device(model)
        base = {"objective": objective, "device": device, "actual_device": actual, "device_verified": actual is not None, "warnings": messages, "seconds": time.time() - started}
        if not np.isfinite(pred).all():
            return {**base, "ok": False, "error": "non_finite_prediction"}
        if device == "cuda" and actual == "cpu":
            return {**base, "ok": False, "error": f"device_fell_back_to_cpu (yeu cau cuda, booster bao cpu; canh bao: {messages})"[:500]}
        return {**base, "ok": True, "error": None}
    except Exception as exc:  # noqa: BLE001
        return {"objective": objective, "device": device, "actual_device": None, "device_verified": False, "warnings": [], "ok": False,
                "error": f"{type(exc).__name__}: {exc}"[:500], "seconds": time.time() - started}


def resolve_xgb_device(requested: str, seed: int, ledger) -> dict[str, Any]:
    smokes: list[dict[str, Any]] = []
    if not xgboost_importable():
        ledger.add("smoke", "xgboost_import", seconds=0.0, status="failed", reason="xgboost_not_installed")
        return {"device": None, "actual_device": None, "device_verified": False, "fallback_reason": "xgboost_not_installed", "smokes": smokes}
    order = ["cuda", "cpu"] if requested in ("cuda", "auto") else ["cpu"]
    fallback_reason = None
    for device in order:
        results = [xgb_smoke(objective, device, seed) for objective in XGB_OBJECTIVES]
        for r in results:
            ledger.add("smoke", f"xgb_smoke:{r['objective']}:{device}", seconds=r["seconds"], status="ok" if r["ok"] else "failed", reason=r["error"], device=device,
                       actual_device=r.get("actual_device"))
        smokes.extend(results)
        if all(r["ok"] for r in results):
            verified = all(r.get("device_verified") for r in results)
            return {"device": device, "actual_device": results[0].get("actual_device") if verified else None, "device_verified": verified, "fallback_reason": fallback_reason,
                    "smokes": smokes}
        if device == "cuda":
            fallback_reason = "; ".join(f"{r['objective']}: {r['error']}" for r in results if not r["ok"])[:500]
    return {"device": None, "actual_device": None, "device_verified": False, "fallback_reason": fallback_reason or "xgb_smoke_failed_on_cpu", "smokes": smokes}
