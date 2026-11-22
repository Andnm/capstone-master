"""Dung estimator, fit-adapter va so cai ngan sach fit (protocol muc 2 va 4).

- `make_estimator`: HistGradientBoostingRegressor(loss='absolute_error', random_state=seed, **fixed, **params) - KHONG import v3_models (chi tham chieu).
- `fit_arm`: MOT diem goi `fit`. mode `canonical` (vector hang so -> None, nguoc lai vector) hoac `explicit_ones` (np.ones tuong minh, bypass adapter).
- `FitLedger`: dem MOI lan fit that theo horizon, tu choi vuot ngan sach (h1 <= 19, h3 <= 14); ghi rieng attempt loi.
"""
from __future__ import annotations

import time
from typing import Any, Callable, Mapping

import numpy as np

from . import common  # noqa: F401
from .common import WLBudgetExceeded, WLFailed, WLInvalidInput
from .weights import canonical_sample_weight

EstimatorFactory = Callable[[], Any]


def hgb_kwargs(params: Mapping[str, Any], fixed: Mapping[str, Any], seed: int) -> dict[str, Any]:
    merged = {**dict(fixed), **dict(params)}
    return {"loss": "absolute_error", "random_state": int(seed), **merged}


def make_estimator_factory(params: Mapping[str, Any], fixed: Mapping[str, Any], seed: int) -> EstimatorFactory:
    from sklearn.ensemble import HistGradientBoostingRegressor  # noqa: PLC0415

    kwargs = hgb_kwargs(params, fixed, seed)

    def factory():
        return HistGradientBoostingRegressor(**kwargs)

    factory.kwargs = kwargs  # type: ignore[attr-defined]
    return factory


class FitLedger:
    def __init__(self, limits: Mapping[int, int]):
        self.limits = {int(k): int(v) for k, v in limits.items()}
        self.records: list[dict[str, Any]] = []

    def count(self, horizon: int) -> int:
        return sum(1 for r in self.records if r["horizon"] == int(horizon))

    def reserve(self, horizon: int) -> None:
        h = int(horizon)
        limit = self.limits.get(h)
        if limit is not None and self.count(h) + 1 > limit:
            raise WLBudgetExceeded(f"h{h}: da {self.count(h)} fit, them mot fit se vuot ngan sach {limit}")

    def record(self, **fields: Any) -> None:
        self.records.append(dict(fields))

    def summary(self) -> dict[str, Any]:
        ok = [r for r in self.records if r.get("status") == "ok"]
        failed = [r for r in self.records if r.get("status") != "ok"]
        return {"n_records": len(self.records), "n_ok": len(ok), "n_failed": len(failed), "by_horizon": {str(h): self.count(h) for h in sorted({r["horizon"] for r in self.records})},
                "limits": {str(k): v for k, v in self.limits.items()}}


def _check_xz(X: np.ndarray, z: np.ndarray) -> None:
    X, z = np.asarray(X, float), np.asarray(z, float)
    if X.ndim != 2 or z.ndim != 1 or X.shape[0] != z.shape[0] or X.shape[0] == 0:
        raise WLInvalidInput(f"shape fit khong hop le: X {X.shape}, z {z.shape}")
    if not np.isfinite(z).all():
        raise WLInvalidInput("nhan z (log-ratio) khong huu han")
    if np.isinf(X).any():
        raise WLInvalidInput("ma tran X co inf (NaN duoc phep, inf thi khong)")


def fit_arm(factory: EstimatorFactory, X: np.ndarray, z: np.ndarray, sample_weight: np.ndarray | None, *, mode: str, ledger: FitLedger, horizon: int, arm: str, kind: str,
            extra: Mapping[str, Any] | None = None):
    """Fit mot nhanh. `mode`: 'canonical' | 'explicit_ones'. Loi => ghi attempt loi roi WLFailed (ca run FAILED)."""
    ledger.reserve(horizon)
    started = time.time()
    meta = {"horizon": int(horizon), "arm": arm, "kind": kind, "n_rows": int(len(z)), "mode": mode, **dict(extra or {})}
    try:
        _check_xz(X, z)
        est = factory()
        if mode == "canonical":
            sw = canonical_sample_weight(sample_weight)
            if sw is None:
                est.fit(X, z)
                passed = "None"
            else:
                est.fit(X, z, sample_weight=sw)
                passed = "vector"
        elif mode == "explicit_ones":
            est.fit(X, z, sample_weight=np.ones(len(z)))
            passed = "ones_vector"
        else:
            raise WLInvalidInput(f"mode fit khong hop le: {mode!r}")
    except Exception as exc:  # noqa: BLE001
        ledger.record(**meta, status="failed", reason=f"{type(exc).__name__}: {exc}"[:500], seconds=round(time.time() - started, 3))
        raise WLFailed(f"fit that bai ({horizon}, {arm}, {kind}): {type(exc).__name__}: {exc}") from exc
    ledger.record(**meta, status="ok", sample_weight_passed=passed, seconds=round(time.time() - started, 3))
    return est


def predict_z(est: Any, X: np.ndarray, *, label: str) -> np.ndarray:
    z = np.asarray(est.predict(X), float)
    if z.ndim != 1 or z.shape[0] != np.asarray(X).shape[0]:
        raise WLFailed(f"{label}: shape du bao {z.shape} khong khop X {np.asarray(X).shape}")
    if not np.isfinite(z).all():
        raise WLFailed(f"{label}: du bao z khong huu han ({int((~np.isfinite(z)).sum())} gia tri)")
    return z
