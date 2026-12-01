"""Du lieu theo GIAI DOAN (PLAN-LOCK r1 §1): reader chi nhan dung stage, ngu canh cutoff o predicate, TRAIN khong doi byte khi mo rong sang validation, poison truoc/sau anchor."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import dl_v2.reader as reader_mod
from dl_v2.common import DLFailed, DLInvalid
from dl_v2.config import load_config
from dl_v2.data import DlLazyHorizonData, extend_validation, prepare_test, prepare_train
from dl_v2.features import BASE_FEATURES
from reg_v4.locks import AccessViolation, SplitAccess
from synth import write_synth

REG_CFG = {"primary_requires_seen_hotel": True}
SID = "s" * 64


@pytest.fixture()
def cfg():
    return load_config(validate_locked=False)


@pytest.fixture()
def samples(tmp_path):
    return write_synth(tmp_path / "ds", (1, 3, 14), n_hotels=14, n_days=40, seed=0)


def _access(samples, h):
    return SplitAccess(DlLazyHorizonData(samples, h, REG_CFG))


def _train(samples, cfg, h=1):
    access = _access(samples, h)
    return access, prepare_train(access, samples, cfg, h, samples_id=SID, features=list(BASE_FEATURES))


def test_prepare_train_reads_only_train_anchors_and_context_up_to_the_max_train_date(samples, cfg):
    reader_mod.AUDIT.clear()
    _, hd = _train(samples, cfg)
    assert len(hd.val_idx) == 0 and len(hd.train_idx) == len(hd.frame) and (hd.frame["split"] == "train").all()
    rec = reader_mod.AUDIT[-1]
    assert rec["kind"] == "train" and rec["test_rows_materialized"] == 0 and rec["cutoff"] == pd.Timestamp(hd.frame["vn_observation_date"].max()).strftime("%Y-%m-%d")
    assert hd.windows.audit["n_anchors"] == len(hd.frame)
    assert all(not str(c).startswith(("y_", "has_label", "label_", "hotel_seen")) for c in rec["columns"])


def test_extend_validation_keeps_the_train_part_byte_identical_and_adds_only_validation_rows(samples, cfg):
    access, hd = _train(samples, cfg)
    with pytest.raises(AccessViolation, match="stage"):
        extend_validation(hd, access, samples, cfg)                                                          # chua TUNE-LOCK => khong doc duoc validation
    access.advance("tune_locked", "tune_lock", {"x": 1}, None)
    ext = extend_validation(hd, access, samples, cfg)
    assert ext.audit["train_digest_stable"] is True and len(ext.train_idx) == len(hd.frame) and len(ext.val_idx) > 0
    assert (ext.frame["split"].iloc[ext.val_idx] == "validation").all() and ext.seen.all()
    assert np.array_equal(ext.windows.seq[: len(hd.frame)], hd.windows.seq) and np.array_equal(ext.z[: len(hd.frame)], hd.z)


def test_context_reader_refuses_wrong_stage_and_never_returns_test_rows_before_the_test_lock(samples):
    with pytest.raises(DLFailed, match="stage"):
        reader_mod.read_context_frame(samples, "2026-09-01", kind="test", stage="eval_locked")
    with pytest.raises(DLFailed, match="stage"):
        reader_mod.read_context_frame(samples, "2026-09-01", kind="validation", stage="train")
    ctx = reader_mod.read_context_frame(samples, "2026-09-09", kind="validation", stage="tune_locked")
    assert not (ctx["split"].astype(str) == "test").any() and ctx["split"].isna().any()                       # vung purge (split NULL) nam trong ngu canh
    ctx_t = reader_mod.read_context_frame(samples, "2026-09-09", kind="test", stage="test_locked")
    assert (ctx_t["split"].astype(str) == "test").any()


def _poisoned(samples, tmp_path, name, mask_fn, fn):
    df = pd.read_parquet(samples)
    mask = mask_fn(pd.to_datetime(df["vn_observation_date"]))
    fn(df, mask)
    out = tmp_path / name
    out.mkdir()
    df.to_parquet(out / "samples.parquet", index=False)
    return out / "samples.parquet"


def test_poison_changes_after_the_last_train_anchor_do_not_change_a_byte_of_train_windows(samples, cfg, tmp_path):
    """Doi gia/rooms SAU ngay anchor TRAIN cuoi (vung purge, validation, test; ca chuoi khac) KHONG doi byte nao cua seq/mask/static cua TRAIN."""
    _, base = _train(samples, cfg)
    last = pd.Timestamp(base.frame["vn_observation_date"].max())
    rng = np.random.default_rng(1)

    def mutate(df, mask):
        df.loc[mask, "current_price"] = df.loc[mask, "current_price"].to_numpy(float) * rng.uniform(0.2, 5.0, size=int(mask.sum()))
        df.loc[mask, "rooms_left"] = 99.0
    path = _poisoned(samples, tmp_path, "poison_after", lambda d: d > last, mutate)
    _, pois = _train(path, cfg)
    assert pois.audit["train_digest"] == base.audit["train_digest"]
    assert np.array_equal(pois.windows.seq, base.windows.seq) and np.array_equal(pois.parts.values, base.parts.values, equal_nan=True)


def test_poison_before_the_anchor_does_change_the_window_so_the_test_can_tell_before_from_after(samples, cfg, tmp_path):
    _, base = _train(samples, cfg)
    first = pd.to_datetime(pd.read_parquet(samples)["vn_observation_date"]).min()

    def mutate(df, mask):
        df.loc[mask, "current_price"] = df.loc[mask, "current_price"].to_numpy(float) * 3.0
    path = _poisoned(samples, tmp_path, "poison_before", lambda d: d == first, mutate)                          # ngay quan sat DAU: truoc moi anchor sau no cua cung chuoi
    _, pois = _train(path, cfg)
    assert pois.audit["train_digest"] != base.audit["train_digest"] and not np.array_equal(pois.windows.seq, base.windows.seq)


def test_extend_validation_detects_context_leak_into_train_windows(samples, cfg, monkeypatch):
    access, hd = _train(samples, cfg)
    access.advance("tune_locked", "tune_lock", {"x": 1}, None)
    real = reader_mod.read_context_frame

    def leaky(path, cutoff, *, kind, stage):
        frame = real(path, cutoff, kind=kind, stage=stage)
        frame.loc[frame["vn_observation_date"] == frame["vn_observation_date"].min(), "current_price"] *= 2.0     # ngu canh mo rong "doi" gia qua khu cua anchor TRAIN
        return frame
    monkeypatch.setattr(reader_mod, "read_context_frame", leaky)
    with pytest.raises(DLInvalid, match="phan TRAIN doi byte"):
        extend_validation(hd, access, samples, cfg)


def test_prepare_test_needs_the_test_lock_stage_and_returns_unlabelled_anchors(samples, cfg):
    access, hd = _train(samples, cfg)
    access.advance("tune_locked", "tune_lock", {"x": 1}, None)
    ext = extend_validation(hd, access, samples, cfg)
    access.advance("eval_locked", "eval_lock", {"x": 2}, None)
    keys = access.test_keys()
    with pytest.raises(AccessViolation):
        prepare_test(ext, access, samples, cfg)                                                              # chua test_lock
    access.advance("test_locked", "test_lock", {"x": 3, "n": len(keys)}, None)
    te = prepare_test(ext, access, samples, cfg)
    assert len(te.val_idx) == len(keys) and np.isnan(te.z).all() and len(te.train_idx) == 0
    assert not any(str(c).startswith(("y_true", "label_", "has_label")) for c in te.frame.columns)
