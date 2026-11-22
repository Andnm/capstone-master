"""T9, T22, T23, T39, T41: khoi tinh T1, co thieu schema co dinh, scaler fit-local, ratio6 truoc T1, A1."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from dl_training.common import DLInvalid
from dl_training.features import (BASE_FEATURES, NUM_NULLABLE, RATIO6, StaticScaler, assemble_static, build_static_parts, fit_scaler, lineage)
from dl_training.pipeline import hist_drop_mask
from dl_training.upstream.ratio import RATIO_BLOCK_SHA256, add_ratio_block


def base_frame(prepared):
    return prepared.frame[list(BASE_FEATURES)].copy()


def test_T39_dims_order_and_lineage(prepared_h1, prepared_h3):
    p1, p3 = prepared_h1.parts, prepared_h3.parts
    assert len(p1.names) == 80 and len(p3.names) == 92 and p3.names[:80] == p1.names
    assert p1.fixed.shape[1] == 41 and p1.values.shape[1] == 21 and p1.flags.shape[1] == 18
    assert p3.values.shape[1] == 27 and p3.flags.shape[1] == 24
    L = lineage(p1)
    assert L["dim"] == 80 and [c["name"] for c in L["columns"]] == p1.names and len(L["sha256"]) == 64
    assert lineage(p1)["sha256"] == L["sha256"] and lineage(p3)["sha256"] != L["sha256"]
    assert p3.names[-12:-6] == [c for c, _ in RATIO6] and all(n.endswith("__missing") for n in p3.names[-6:])
    # khong co cot dinh danh/nhan/split trong ma tran
    banned = ("hotel_id", "split", "hotel_seen", "match_status", "label_", "canonical_series_id", "y_price")
    assert not any(b in n for n in p3.names for b in banned)


def test_T9_missing_flags_fixed_schema_and_shape_stable(prepared_h1):
    df = base_frame(prepared_h1)
    full = build_static_parts(df, ratio_block=False)
    df2 = df.copy()
    idx = df2.index[:5]
    df2.loc[idx, "price_lag_7"] = np.nan                    # known -> missing o score
    df2.loc[idx, "rooms_left"] = np.nan
    miss = build_static_parts(df2, ratio_block=False)
    assert miss.fixed.shape == full.fixed.shape and miss.values.shape == full.values.shape and miss.flags.shape == full.flags.shape and miss.names == full.names
    j_lag = [n for n, _ in NUM_NULLABLE].index("price_lag_7")
    j_rooms = [n for n, _ in NUM_NULLABLE].index("rooms_left")
    assert (miss.flags[idx, j_lag] == 1).all() and (miss.flags[idx, j_rooms] == 1).all()
    sc = fit_scaler(full, prepared_h1.train_idx)
    X = assemble_static(miss, sc)
    assert np.isfinite(X).all() and X.shape[1] == 80


def test_T9_scaler_is_fit_local_ddof0_and_all_nan_unknown(prepared_h1):
    df = base_frame(prepared_h1)
    parts = build_static_parts(df, ratio_block=False)
    fit = prepared_h1.train_idx[: len(prepared_h1.train_idx) // 2]
    sc = fit_scaler(parts, fit)
    v = parts.values[fit]
    j = 0
    col = v[:, j][~np.isnan(v[:, j])]
    assert sc.mean[j] == pytest.approx(col.mean()) and sc.std[j] == pytest.approx(col.std(ddof=0))
    # doi hang NGOAI phan fit khong doi thong ke
    parts2 = build_static_parts(df.assign(lead_time=df["lead_time"].where(~df.index.isin(prepared_h1.val_idx), 99)), ratio_block=False)
    sc2 = fit_scaler(parts2, fit)
    assert np.array_equal(sc.mean, sc2.mean) and np.array_equal(sc.std, sc2.std)
    # cot toan-NaN o fit => tam 0/thang 1 (khong lay thong ke ngoai fit)
    j_rooms = parts.value_names.index("rooms_left")
    pm = build_static_parts(df.assign(rooms_left=np.nan), ratio_block=False)
    sc3 = fit_scaler(pm, fit)
    assert "rooms_left" in sc3.all_nan and sc3.mean[j_rooms] == 0.0 and sc3.std[j_rooms] == 1.0
    X = assemble_static(pm, sc3)
    assert np.isfinite(X).all()
    # std ~ 0 => 1
    pc = build_static_parts(df.assign(lead_time=7), ratio_block=False)
    scc = fit_scaler(pc, fit)
    assert scc.std[pc.value_names.index("lead_time")] == 1.0
    # round-trip JSON
    back = StaticScaler.from_json(sc.to_json())
    assert np.array_equal(back.mean, sc.mean) and back.value_names == sc.value_names


def test_unknown_category_slot_counted_not_error(prepared_h1):
    df = base_frame(prepared_h1)
    df.loc[df.index[:3], "city"] = "Atlantis"
    df.loc[df.index[3:5], "lead_time_bucket"] = None
    parts = build_static_parts(df, ratio_block=False)
    assert parts.diagnostics["unknown_category"]["city"] == 3 and parts.diagnostics["unknown_category"]["lead_time_bucket"] == 2
    unk = parts.names.index("city=__UNKNOWN__")
    assert (parts.fixed[:3, unk] == 1).all() and parts.fixed[3:, unk].sum() == 0
    assert (parts.fixed[:, [i for i, n in enumerate(parts.names[:41]) if n.startswith("city=")]].sum(axis=1) == 1).all()


@pytest.mark.parametrize("column,value", [("history_observation_count", -1), ("lead_time", -3), ("day_of_week", 7), ("quarter", 0), ("month", 13), ("week_of_year", 54), ("discount_percent", -5.0),
                                           ("current_price", 0.0), ("price_lag_1", np.inf), ("room_area_m2", -1.0), ("price_rolling_std_7", -2.0)])
def test_domain_violations_fail_closed(prepared_h1, column, value):
    df = base_frame(prepared_h1)
    df.loc[df.index[0], column] = value
    with pytest.raises(DLInvalid):
        build_static_parts(df, ratio_block=False)


def test_non_nullable_nan_and_bool_nan_fail_closed(prepared_h1):
    df = base_frame(prepared_h1)
    with pytest.raises(DLInvalid):
        build_static_parts(df.assign(lead_time=np.where(np.arange(len(df)) == 0, np.nan, df["lead_time"])), ratio_block=False)
    d2 = df.copy()
    d2["is_weekend"] = d2["is_weekend"].astype("object")
    d2.loc[d2.index[0], "is_weekend"] = None
    with pytest.raises(DLInvalid):
        build_static_parts(d2, ratio_block=False)


def test_nonpositive_price_columns_become_missing_with_flag_not_zero(prepared_h1):
    df = base_frame(prepared_h1)
    df.loc[df.index[0], "price_lag_1"] = 0.0
    parts = build_static_parts(df, ratio_block=False)
    j = parts.value_names.index("price_lag_1")
    assert np.isnan(parts.values[0, j]) and parts.flags[0, [n for n, _ in NUM_NULLABLE].index("price_lag_1")] == 1
    assert parts.diagnostics["nonpositive_to_missing"]["price_lag_1"] >= 1


def test_T22_ratio6_computed_on_raw_before_T1_and_h3_block_sha(prepared_h3):
    df = base_frame(prepared_h3)
    parts = build_static_parts(df, ratio_block=True)
    rb = add_ratio_block(df)
    for name, kind in RATIO6:
        j = parts.value_names.index(name)
        raw = rb[name].to_numpy(float)
        expect = np.log1p(raw) if kind == "ln1p" else raw
        np.testing.assert_allclose(parts.values[:, j], expect, equal_nan=True)
    assert parts.diagnostics["ratio_block_sha256"] == RATIO_BLOCK_SHA256
    flag0 = parts.flags[:, len(NUM_NULLABLE)]
    assert np.array_equal(flag0.astype(bool), np.isnan(rb["r_mean14"].to_numpy(float)))
    # NaN theo dinh nghia ratio => thieu + co (khong thanh 0 khong co)
    X = assemble_static(parts, fit_scaler(parts, prepared_h3.train_idx))
    nan_rows = np.isnan(rb["r_mean14"].to_numpy(float))
    assert nan_rows.any() and (X[nan_rows, parts.names.index("r_mean14")] == 0).all() and (X[nan_rows, parts.names.index("r_mean14__missing")] == 1).all()


def test_T23_matrix_ignores_labels_and_metadata(prepared_h1):
    df = base_frame(prepared_h1)
    noisy = prepared_h1.frame.copy()
    noisy["y_price"] = 1.0
    noisy["split"] = "validation"
    noisy["seen"] = False
    noisy["hotel_id"] = "x"
    a = build_static_parts(df, ratio_block=False)
    b = build_static_parts(noisy, ratio_block=False)
    assert np.array_equal(a.fixed, b.fixed) and np.array_equal(a.values, b.values, equal_nan=True) and a.names == b.names


def test_T41_a1_drops_history_derived_and_has_equal_dim_both_horizons(prepared_h1, prepared_h3):
    k1, k3 = hist_drop_mask(prepared_h1.parts.names), hist_drop_mask(prepared_h3.parts.names)
    assert int(k1.sum()) == 50 and int(k3.sum()) == 50
    kept = [n for n, k in zip(prepared_h3.parts.names, k3) if k]
    assert kept == [n for n, k in zip(prepared_h1.parts.names, k1) if k]
    assert not any("inference_mode" in n or "price_lag" in n or n.startswith("r_") or "cv7" in n or "history_" in n for n in kept)
    assert "current_price" in kept and "lead_time" in kept and "rooms_left" in kept
