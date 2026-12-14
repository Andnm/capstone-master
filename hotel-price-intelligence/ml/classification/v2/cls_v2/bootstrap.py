# Paired hotel-cluster bootstrap of macro-F1 differences, equal-hotel and leave-one-out
from __future__ import annotations

from typing import Any

import numpy as np

from . import metrics as M


def _macro_f1_batch(cm: np.ndarray) -> np.ndarray:
    tp = np.einsum("...ii->...i", cm)
    support, predicted = cm.sum(axis=-1), cm.sum(axis=-2)
    den = support + predicted
    f1 = np.where(den > 0, 2 * tp / np.where(den > 0, den, 1), 0.0)
    return f1.mean(axis=-1)


def per_hotel_confusions(hotel_ids: Any, y_true: Any, y_pred: Any) -> tuple[np.ndarray, np.ndarray]:
    ids = np.asarray(hotel_ids).astype(str)
    t, p = M._class_ints(y_true, "y_true"), M._class_ints(y_pred, "y_pred")
    if not (len(ids) == len(t) == len(p)):
        raise ValueError("hotel_ids/y_true/y_pred phai cung do dai")
    hotels, inverse = np.unique(ids, return_inverse=True)
    cms = np.zeros((len(hotels), 3, 3))
    np.add.at(cms, (inverse, t, p), 1.0)
    return hotels, cms


def paired_bootstrap_delta(hotel_ids: Any, y_true: Any, pred_candidate: Any, pred_comparator: Any, *, n: int, seed: int, min_valid_fraction: float) -> dict[str, Any]:
    hotels, cm_a = per_hotel_confusions(hotel_ids, y_true, pred_candidate)
    _, cm_b = per_hotel_confusions(hotel_ids, y_true, pred_comparator)
    h = len(hotels)
    point = float(_macro_f1_batch(cm_a.sum(axis=0)) - _macro_f1_batch(cm_b.sum(axis=0)))
    rng = np.random.default_rng(seed)
    counts = rng.multinomial(h, np.full(h, 1.0 / h), size=n).astype(np.float64)
    draw_a = (counts @ cm_a.reshape(h, 9)).reshape(n, 3, 3)
    draw_b = (counts @ cm_b.reshape(h, 9)).reshape(n, 3, 3)
    support = draw_a.sum(axis=2)
    valid = (support > 0).all(axis=1)
    delta = _macro_f1_batch(draw_a) - _macro_f1_batch(draw_b)
    out: dict[str, Any] = {"point": point, "n_draws": int(n), "valid_draws": int(valid.sum()), "valid_fraction": float(valid.mean()), "seed": int(seed), "n_hotels": int(h)}
    if valid.mean() < min_valid_fraction or valid.sum() == 0:
        out.update(ci95=None, ci_null_reason="valid_fraction_below_threshold")
    else:
        lo, hi = np.percentile(delta[valid], [2.5, 97.5])
        out.update(ci95=[float(lo), float(hi)], ci_null_reason=None)
    return out
