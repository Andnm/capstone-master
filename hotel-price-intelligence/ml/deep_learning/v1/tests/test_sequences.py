"""T2, T3, T4, T5, T7: dung chuoi nhan qua, dem phai, khong noi suy, khoang cach ngay that."""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import pytest
import torch
from torch.nn.utils.rnn import pack_padded_sequence, pad_packed_sequence

from dl_training.common import DLInvalid
from dl_training.sequences import N_CHANNELS, SEQ_LEN, build_windows

D0 = dt.date(2026, 8, 1)


def iso(day: int) -> str:
    return (D0 + dt.timedelta(days=day)).isoformat()


def ctx_frame(rows):
    """rows: (hotel, checkin_day, series, day, price, rooms, discount, lead, split)."""
    return pd.DataFrame([{"hotel_id": h, "checkin_date": iso(c), "canonical_series_id": s, "vn_observation_date": iso(d), "current_price": p, "rooms_left": r, "discount_percent": dc,
                          "lead_time": lead, "split": sp} for h, c, s, d, p, r, dc, lead, sp in rows])


def series_rows(h="h", s="s", days=range(10), price=lambda d: 1000.0 + 10 * d, split="train", checkin=30):
    return [(h, checkin, s, d, price(d), 2.0 if d % 2 else np.nan, 20.0, checkin - d, split) for d in days]


def anchors_of(ctx, days, h="h", s="s", checkin=30):
    return pd.DataFrame([{"hotel_id": h, "checkin_date": iso(checkin), "canonical_series_id": s, "vn_observation_date": iso(d)} for d in days])


def test_windows_values_padding_and_lengths():
    ctx = ctx_frame(series_rows(days=[0, 1, 2, 3, 5, 9]))                      # co lo ngay (3 -> 5, 5 -> 9)
    w = build_windows(ctx, anchors_of(ctx, [0, 3, 9]))
    assert w.lengths.tolist() == [1, 4, 6] and w.mask.sum(1).tolist() == [1, 4, 6]
    assert w.seq.shape == (3, SEQ_LEN, N_CHANNELS)
    # anchor cuoi: buoc cuoi hop le la chinh anchor => c0=0, c3=0
    assert w.seq[2, 5, 0] == 0.0 and w.seq[2, 5, 3] == 0.0
    # c0 = ln(price_s/current)
    assert w.seq[2, 0, 0] == pytest.approx(np.log(1000.0 / 1090.0), abs=1e-6)
    # c3 = (t - date_s)/14 ; c4 = gap/14 (buoc dau 0)
    assert w.seq[2, 0, 3] == pytest.approx(9 / 14, abs=1e-6)
    assert w.seq[2, 0, 4] == 0.0 and w.seq[2, 4, 4] == pytest.approx(2 / 14, abs=1e-6) and w.seq[2, 5, 4] == pytest.approx(4 / 14, abs=1e-6)
    # dem phai = 0 (ca seq lan age), khong NaN
    assert (w.seq[0, 1:] == 0).all() and (w.age[0, 1:] == 0).all() and np.isfinite(w.seq).all()
    assert w.age[2, 0] == 9.0 and w.age[2, 5] == 0.0
    # kenh co thieu: rooms_left NaN o ngay chan -> c1 = 0 va c6 = 1
    assert w.seq[2, 1, 6] in (0.0, 1.0)
    miss_rooms = np.isnan(ctx.set_index("vn_observation_date").loc[[iso(0), iso(1), iso(2), iso(3), iso(5), iso(9)], "rooms_left"].to_numpy())
    assert w.seq[2, :6, 6].astype(bool).tolist() == miss_rooms.tolist()
    assert (w.seq[2, :6, 1][miss_rooms] == 0).all()
    assert w.audit["n_length_1"] == 1 and w.audit["n_full_windows"] == 0


def test_window_never_exceeds_K_and_keeps_most_recent():
    ctx = ctx_frame(series_rows(days=range(25)))
    w = build_windows(ctx, anchors_of(ctx, [24]))
    assert w.lengths[0] == SEQ_LEN and w.mask.all()
    assert w.age[0, 0] == 13.0 and w.age[0, -1] == 0.0                         # cua so = 14 quan sat gan nhat


def test_T2_no_future_no_cross_series_and_prefix_invariance():
    rows = series_rows(s="s1", days=range(12)) + series_rows(s="s2", days=range(12), price=lambda d: 5000.0 - 7 * d) + series_rows(h="other", s="s3", days=range(12))
    ctx = ctx_frame(rows)
    a = anchors_of(ctx, [6], s="s1")
    w1 = build_windows(ctx, a)
    mutated = ctx.copy()
    later = mutated["vn_observation_date"] > iso(6)
    mutated.loc[later & (mutated["canonical_series_id"] == "s1"), "current_price"] = 999999.0   # doi hang TUONG LAI cung chuoi
    mutated.loc[mutated["canonical_series_id"] == "s2", "current_price"] = 1.0                    # doi chuoi KHAC
    w2 = build_windows(mutated, a)
    assert np.array_equal(w1.seq, w2.seq) and np.array_equal(w1.age, w2.age)
    # hang trong ngu canh sau anchor khong lot vao cua so
    assert (w1.age[0, :w1.lengths[0]] >= 0).all()


def test_T2_order_invariance_of_context_rows():
    ctx = ctx_frame(series_rows(days=range(10)) + series_rows(s="s2", days=range(10)))
    a = anchors_of(ctx, [4, 8])
    w1 = build_windows(ctx, a)
    w2 = build_windows(ctx.sample(frac=1.0, random_state=3).reset_index(drop=True), a)
    assert np.array_equal(w1.seq, w2.seq)


def test_T3_context_with_null_split_before_anchor_counts_and_future_excluded():
    rows = series_rows(days=range(4), split="train") + series_rows(days=range(4, 8), split=None)
    ctx = ctx_frame(rows)
    w = build_windows(ctx, anchors_of(ctx, [7]))
    assert w.lengths[0] == 8 and w.audit["n_windows_touching_null_split"] == 1
    w_early = build_windows(ctx, anchors_of(ctx, [2]))
    assert w_early.audit["n_windows_touching_null_split"] == 0 and w_early.lengths[0] == 3


def test_T4_length_one_and_pad_poison_invariance_of_inputs():
    ctx = ctx_frame(series_rows(days=[0, 1, 2]))
    w = build_windows(ctx, anchors_of(ctx, [0]))
    assert w.lengths[0] == 1 and w.mask[0].tolist() == [True] + [False] * (SEQ_LEN - 1)
    assert (w.seq[0, 1:] == 0).all()


def test_T5_right_pad_pack_keeps_current_token_unlike_left_pad():
    right = torch.tensor([[1.0, 2.0, 3.0, 0.0]]).unsqueeze(-1)
    left = torch.tensor([[0.0, 1.0, 2.0, 3.0]]).unsqueeze(-1)
    lengths = torch.tensor([3])
    pr = pack_padded_sequence(right, lengths, batch_first=True, enforce_sorted=False)
    pl = pack_padded_sequence(left, lengths, batch_first=True, enforce_sorted=False)
    assert pr.data.squeeze(-1).tolist() == [1.0, 2.0, 3.0]
    assert pl.data.squeeze(-1).tolist() == [0.0, 1.0, 2.0]                      # left-pad + pack lam ROI token hien tai
    # tren du lieu that cua build_windows: token cuoi hop le == anchor sau khi pack/unpack
    ctx = ctx_frame(series_rows(days=range(6)))
    w = build_windows(ctx, anchors_of(ctx, [3, 5]))
    packed = pack_padded_sequence(torch.from_numpy(w.seq), torch.from_numpy(w.lengths), batch_first=True, enforce_sorted=False)
    unpacked, lens = pad_packed_sequence(packed, batch_first=True)
    for i, n in enumerate(w.lengths):
        assert torch.equal(unpacked[i, n - 1], torch.from_numpy(w.seq[i, n - 1]))
        assert w.seq[i, n - 1, 0] == 0.0 and w.age[i, n - 1] == 0.0               # token cuoi = anchor


def test_T7_age_and_gap_distinguish_gap_1_from_gap_36():
    short = ctx_frame(series_rows(s="a", days=[0, 1]))
    long_ = ctx_frame(series_rows(s="b", days=[0, 36], checkin=60))
    w1 = build_windows(short, anchors_of(short, [1], s="a"))
    w2 = build_windows(long_, anchors_of(long_, [36], s="b", checkin=60))
    assert w1.seq[0, 1, 4] == pytest.approx(1 / 14) and w2.seq[0, 1, 4] == pytest.approx(36 / 14)
    assert w1.age[0, 0] == 1.0 and w2.age[0, 0] == 36.0 and w1.seq[0, 0, 3] != w2.seq[0, 0, 3]


def test_invalid_contexts_fail_closed():
    base = series_rows(days=range(4))
    ctx = ctx_frame(base)
    a = anchors_of(ctx, [3])
    with pytest.raises(DLInvalid):                                              # anchor khong co trong ngu canh
        build_windows(ctx_frame(base[:2]), a)
    with pytest.raises(DLInvalid):                                              # gia khong duong
        bad = ctx.copy(); bad.loc[1, "current_price"] = 0.0
        build_windows(bad, a)
    with pytest.raises(DLInvalid):                                              # trung khoa (cung ngay)
        build_windows(pd.concat([ctx, ctx.iloc[[0]]], ignore_index=True), a)
    with pytest.raises(DLInvalid):                                              # lead_time am
        bad = ctx.copy(); bad.loc[0, "lead_time"] = -1
        build_windows(bad, a)
    with pytest.raises(DLInvalid):
        build_windows(ctx.drop(columns=["rooms_left"]), a)
    with pytest.raises(DLInvalid):
        build_windows(ctx, a.iloc[:0])
