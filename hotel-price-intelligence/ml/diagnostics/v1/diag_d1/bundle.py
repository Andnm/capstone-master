"""Xuat mo hinh da qua cong replay (XGBoost: Booster JSON; HistGradientBoosting: joblib) kem dac ta ma hoa; nap lai tu dia va so voi du doan refit."""
from __future__ import annotations

import json
from importlib import metadata
from pathlib import Path
from typing import Any, Mapping, Sequence

import joblib
import numpy as np

from training.encoder import TreeEncoder
from training.v3_contract import price_from_z

from . import pins
from .replay import relative_diff
from .upstream import sha256_file


def _versions() -> dict[str, str]:
    return {name: metadata.version(name) for name in ("numpy", "pandas", "scikit-learn", "xgboost", "joblib")}


def export_bundle(est: Any, role: str, info: Mapping[str, Any], features: Sequence[str], seed: int, out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    if info["kind"] == "xgb":
        model_path = out_dir / f"{role}.booster.json"
        est.get_booster().save_model(str(model_path))
    else:
        model_path = out_dir / f"{role}.joblib"
        joblib.dump(est, model_path)
    spec = {"role": role, "model": info["model"], "family": info["family"], "kind": info["kind"], "params": info["params"], "spec": info["spec"], "seed": int(seed),
            "features": list(features), "encoder": {"name": "training.encoder.TreeEncoder", "categories": TreeEncoder(list(features)).categories,
                                                    "rules": "gia tri ngoai domain -> NaN; bool -> 0/1; thieu giu NaN; thu tu cot = features"},
            "target": "log_ratio", "price": "current_price * exp(predict(X))", "versions": _versions(), "model_file": model_path.name,
            "model_sha256": sha256_file(model_path), "note": "xuat bundle khong co nghia la duoc phuc vu"}
    (out_dir / f"{role}.spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    return spec


def load_predict(out_dir: Path, role: str, X: np.ndarray) -> np.ndarray:
    """z du doan tu bundle tren dia (kiem SHA mo hinh truoc khi nap)."""
    spec = json.loads((out_dir / f"{role}.spec.json").read_text(encoding="utf-8"))
    path = out_dir / spec["model_file"]
    if sha256_file(path) != spec["model_sha256"]:
        raise RuntimeError(f"bundle {role}: SHA mo hinh khong khop dac ta")
    if spec["kind"] == "xgb":
        import xgboost  # noqa: PLC0415

        booster = xgboost.Booster()
        booster.load_model(str(path))
        return np.asarray(booster.predict(xgboost.DMatrix(X)), float)
    return np.asarray(joblib.load(path).predict(X), float)


def verify_reload(out_dir: Path, role: str, X: np.ndarray, current: np.ndarray, reference_price: np.ndarray) -> dict[str, Any]:
    price = price_from_z(current, load_predict(out_dir, role, X), label=f"bundle {role}")
    return relative_diff(price, reference_price, pins.RELOAD_RTOL)
