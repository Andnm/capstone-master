"""T02, T03, T04/T22, T05/T21, T18, T23(adapter), T24, T25(phan thuan) - trong so, canonicalize, ID."""
import datetime as dt

import numpy as np
import pandas as pd
import pytest

from wl_v2.common import WLFailed, WLInvalidInput
from wl_v2.weights import canonical_sample_weight, compute_event_weights, event_mask


def _fit_arrays(kind: str):
    cur = np.array([1000.0, 1000.0, 1000.0, 1000.0, 1000.0, 1000.0])
    if kind == "all_stable":
        y = np.array([1000.0, 1010.0, 990.0, 1020.0, 980.0, 1000.0])          # ke ca dung bien +-2% la stable
    elif kind == "all_event":
        y = np.array([1100.0, 900.0, 1021.0, 979.0, 1300.0, 700.0])
    else:
        y = np.array([1000.0, 1010.0, 1100.0, 900.0, 1020.0, 1021.0])
    return y, cur


@pytest.mark.parametrize("alpha", [1, 2, 4, 8])
@pytest.mark.parametrize("kind", ["all_stable", "all_event", "mixed"])
def test_T02_T23_constant_vector_canonicalizes_to_none(alpha, kind):
    y, cur = _fit_arrays(kind)
    w, info = compute_event_weights(y, cur, alpha)
    sw = canonical_sample_weight(w)
    if kind == "mixed" and alpha > 1:
        assert sw is not None and not info["constant"]
    else:
        assert sw is None and info["constant"]
    assert np.isclose(w.mean(), 1.0)


def test_T03_fractional_weights_and_fit_mean_normalization():
    y = np.array([1020.0, 980.0, 1021.0, 1000.0])
    cur = np.full(4, 1000.0)
    w, info = compute_event_weights(y, cur, 4.0)
    assert info["n_event"] == 1 and info["mean_raw"] == pytest.approx(1.75)
    assert np.allclose(w, np.array([1, 1, 4, 1]) / 1.75)
    assert w.mean() == pytest.approx(1.0)


def test_T04_T22_exact_boundary_and_float_formula_difference():
    y = np.array([102.0, 98.0, np.nextafter(102.0, np.inf)])
    cur = np.full(3, 100.0)
    assert event_mask(y, cur).tolist() == [False, False, True]                  # +-2,0% la stable; vuot 1 ulp la changed
    ratio_formula = np.abs(np.array([1020.0]) / np.array([1000.0]) - 1) > 0.02    # 0.020000000000000018 > 0.02: cong thuc float sai o bien
    assert bool(ratio_formula[0]) is True
    assert event_mask(np.array([1020.0]), np.array([1000.0])).tolist() == [False]


def test_T25_weights_depend_only_on_fit_arrays():
    y, cur = _fit_arrays("mixed")
    w1, _ = compute_event_weights(y, cur, 4.0)
    # thay doi bat ky mang 'tap cham' khong the anh huong vi ham chi nhan mang fit (kiem chu ky + tai lap)
    w2, _ = compute_event_weights(y.copy(), cur.copy(), 4.0)
    assert np.array_equal(w1, w2)
    import inspect
    assert list(inspect.signature(compute_event_weights).parameters) == ["y_fit", "cur_fit", "alpha", "threshold"]


@pytest.mark.parametrize("bad_alpha", [0.5, float("nan"), float("inf")])
def test_invalid_alpha_rejected(bad_alpha):
    y, cur = _fit_arrays("mixed")
    with pytest.raises(WLInvalidInput):
        compute_event_weights(y, cur, bad_alpha)


@pytest.mark.parametrize("y,cur", [(np.array([1.0, np.nan]), np.array([1.0, 1.0])), (np.array([1.0, 2.0]), np.array([1.0, 0.0])), (np.array([1.0, -2.0]), np.array([1.0, 1.0])),
                                    (np.array([1.0, np.inf]), np.array([1.0, 1.0])), (np.array([1.0]), np.array([1.0, 1.0]))])
def test_invalid_rows_fail_before_helper_not_stable(y, cur):
    with pytest.raises(WLInvalidInput):
        event_mask(y, cur)


def test_T24_none_vs_ones_oracle_differs_at_runtime():
    from sklearn._loss.loss import AbsoluteError

    loss = AbsoluteError()
    y = np.array([0.0, 2.0])
    assert float(loss.fit_intercept_only(y_true=y)) == 1.0
    assert float(loss.fit_intercept_only(y_true=y, sample_weight=np.ones(2))) == 0.0     # None != ones (GPT 02 Bay 1)
    assert float(loss.fit_intercept_only(y_true=np.array([0.0, 1.0, 2.0]))) == float(loss.fit_intercept_only(y_true=np.array([0.0, 1.0, 2.0]), sample_weight=np.ones(3)))


def _frame(dates, hotels=("a", "b"), series=("s1",)):
    rows = [(h, d, s, d) for h in hotels for d in dates for s in series]
    return pd.DataFrame(rows, columns=["hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date"])