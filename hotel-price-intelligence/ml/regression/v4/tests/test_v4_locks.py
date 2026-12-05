"""Test khoa truy cap + artifact du doan test (GPT 26 muc 2): trinh tu, exclusive, niem phong, nhan chi mo sau seal, receipt/hash, fail-closed."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from reg_v4.locks import (KEY_COLUMNS, AccessViolation, LockError, SplitAccess, aligned_to, canonical_json, is_outcome_column, read_test_prediction, row_key_hash,
                          sha256_bytes, sha256_file, write_lock, write_test_prediction)


def _test_frame(n=6) -> pd.DataFrame:
    return pd.DataFrame({"hotel_id": [f"h{i % 3}" for i in range(n)], "checkin_date": ["2026-11-20"] * n, "canonical_series_id": [f"s{i}" for i in range(n)],
                         "vn_observation_date": ["2026-11-10"] * n, "warehouse_record_id": list(range(100, 100 + n)), "current_price": np.linspace(1e6, 2e6, n),
                         "inference_mode": ["cold_start", "history_enriched"] * (n // 2), "price_lag_1": np.linspace(1, 2, n), "y_true": np.linspace(1.1e6, 2.2e6, n),
                         "y_price_h3": np.linspace(3, 4, n), "label_usable_h3": [True] * n, "label_source_record_id_h3": list(range(n)), "has_label_h3": [True] * n})


def _access() -> SplitAccess:
    return SplitAccess({"train": _test_frame(), "validation": _test_frame(), "test": _test_frame()})


def _advance_to(acc: SplitAccess, stage: str, tmp_path) -> None:
    order = ["tune_locked", "eval_locked", "test_locked"]
    for s in order[: order.index(stage) + 1]:
        acc.advance(s, s.replace("_locked", "_lock"), {"s": s}, tmp_path / f"{s}.json")
        if s == "eval_locked" and stage == "test_locked" and acc._locked_keys is None:
            acc.test_keys()                                                                               # khoa hang chot truoc test_lock (nhu runner)


def test_stage_order_is_enforced(tmp_path):
    acc = _access()
    acc.get("train")
    with pytest.raises(AccessViolation):
        acc.get("validation")                                                                        # chua TUNE-LOCK
    with pytest.raises(AccessViolation):
        acc.advance("eval_locked", "x", {}, tmp_path / "x.json")                                      # khong nhay coc
    with pytest.raises(AccessViolation):
        acc.test_keys()
    acc.advance("tune_locked", "tune_lock", {"a": 1}, tmp_path / "t.json")
    acc.get("validation")
    with pytest.raises(AccessViolation):
        acc.test_features()
    acc.advance("eval_locked", "eval_lock", {"a": 1}, tmp_path / "e.json")
    keys = acc.test_keys()
    assert list(keys.columns) == KEY_COLUMNS and "current_price" not in keys.columns and "y_true" not in keys.columns
    with pytest.raises(AccessViolation):
        acc.test_features()                                                                           # chua test_lock
    with pytest.raises(AccessViolation):
        acc.advance("tune_locked", "again", {}, tmp_path / "back.json")                               # khong lui


def test_get_test_is_always_forbidden(tmp_path):
    acc = _access()
    with pytest.raises(AccessViolation):
        acc.get("test")
    _advance_to(acc, "test_locked", tmp_path)
    with pytest.raises(AccessViolation):
        acc.get("test")


def test_features_exclude_all_outcome_like_columns_and_labels_open_only_after_seal_once(tmp_path):
    acc = _access()
    _advance_to(acc, "test_locked", tmp_path)
    feats = acc.test_features()
    assert "current_price" in feats.columns and "price_lag_1" in feats.columns and "inference_mode" in feats.columns
    assert not [c for c in feats.columns if is_outcome_column(c)] and {"y_true", "y_price_h3", "label_usable_h3", "label_source_record_id_h3", "has_label_h3"}.isdisjoint(feats.columns)
    with pytest.raises(AccessViolation):
        acc.test_outcomes()                                                                           # chua niem phong du doan
    acc.seal_predictions("a" * 64)
    with pytest.raises(AccessViolation):
        acc.seal_predictions("b" * 64)
    with pytest.raises(AccessViolation):
        acc.test_features()                                                                           # sau seal khong du doan lai
    out = acc.test_outcomes()
    assert "y_true" in out.columns
    with pytest.raises(AccessViolation):
        acc.test_outcomes()                                                                           # chi mot lan
    assert [w for _, w in acc.log if w.startswith("test")] == ["test:keys_only", "test:features", "test:sealed", "test:outcomes"]


def test_seal_requires_test_locked_stage_and_valid_hash(tmp_path):
    acc = _access()
    with pytest.raises(AccessViolation):
        acc.seal_predictions("a" * 64)
    _advance_to(acc, "test_locked", tmp_path)
    with pytest.raises(AccessViolation):
        acc.seal_predictions("short")


@pytest.mark.parametrize("name,expected", [("y_true", True), ("y_price_h14", True), ("label_usable_h1", True), ("label_source_record_id_h3", True), ("has_label_h7", True),
                                            ("current_price", False), ("price_lag_1", False), ("lead_time", False), ("hotel_id", False), ("city", False), ("yield_proxy", False)])
def test_outcome_column_patterns(name, expected):
    assert is_outcome_column(name) is expected or (name == "yield_proxy" and is_outcome_column(name) is False)


def test_locks_are_exclusive_and_canonical(tmp_path):
    path = tmp_path / "lock.json"
    digest = write_lock(path, {"b": 1, "a": [np.float64(1.5), np.int64(2)], "n": float("nan")})
    assert digest == sha256_file(path) == sha256_bytes(canonical_json({"a": [1.5, 2], "b": 1, "n": None}))
    assert json.loads(path.read_text(encoding="utf-8")) == {"a": [1.5, 2], "b": 1, "n": None}          # NaN -> null, numpy -> python, khoa sap xep
    with pytest.raises(LockError):
        write_lock(path, {"x": 1})                                                                   # khong ghi de
    assert sha256_file(path) == digest


def test_row_key_hash_is_order_invariant_and_value_sensitive():
    f = _test_frame()
    keys = f[KEY_COLUMNS]
    assert row_key_hash(keys) == row_key_hash(keys.sample(frac=1.0, random_state=3))
    changed = keys.copy()
    changed.loc[0, "warehouse_record_id"] += 1
    assert row_key_hash(changed) != row_key_hash(keys)
    assert row_key_hash(keys.iloc[:-1]) != row_key_hash(keys)


def test_row_key_hash_uses_lf_on_every_platform():
    keys = _test_frame(2)[KEY_COLUMNS]
    cols = list(keys.columns)
    rows = keys.astype(str).sort_values(cols, kind="mergesort").values.tolist()
    expected = "".join(",".join(line) + "\n" for line in [cols, *rows])
    assert row_key_hash(keys) == sha256_bytes(expected.encode("utf-8"))


def _write_roles(tmp_path, keys, roles=("persistence", "hgb_pure", "routed:hgb_pure")):
    receipts = [write_test_prediction(tmp_path / "pred", r, keys, np.linspace(1.0, 2.0, len(keys)) * (i + 1)) for i, r in enumerate(roles)]
    return {"horizon": 1, "roles": receipts, "row_keys_sha256": row_key_hash(keys)}


def test_prediction_artifact_roundtrip_and_aligned_order(tmp_path):
    keys = _test_frame()[KEY_COLUMNS]
    receipt = _write_roles(tmp_path, keys)
    for i, role in enumerate(("persistence", "hgb_pure", "routed:hgb_pure")):
        assert np.allclose(read_test_prediction(tmp_path / "pred", role, keys, receipt), np.linspace(1.0, 2.0, len(keys)) * (i + 1))
    shuffled = keys.sample(frac=1.0, random_state=5).reset_index(drop=True)                          # doc theo thu tu khoa duoc yeu cau (khong theo thu tu tep)
    got = read_test_prediction(tmp_path / "pred", "hgb_pure", shuffled, receipt)
    expected = pd.Series(np.linspace(1.0, 2.0, len(keys)) * 2, index=keys["warehouse_record_id"]).loc[shuffled["warehouse_record_id"]].to_numpy()
    assert np.allclose(got, expected)
    frame = pd.read_parquet(tmp_path / "pred" / "routed__hgb_pure.parquet")
    assert "y_true" not in frame.columns and "current_price" not in frame.columns and list(frame.columns) == KEY_COLUMNS + ["pred_price"]


def test_prediction_artifact_rejects_tamper_missing_role_wrong_rows_and_overwrite(tmp_path):
    keys = _test_frame()[KEY_COLUMNS]
    receipt = _write_roles(tmp_path, keys)
    with pytest.raises(LockError):
        write_test_prediction(tmp_path / "pred", "persistence", keys, np.ones(len(keys)))             # khong ghi de
    with pytest.raises(LockError):
        read_test_prediction(tmp_path / "pred", "not_a_role", keys, receipt)
    with pytest.raises(LockError):
        read_test_prediction(tmp_path / "pred", "persistence", keys.iloc[:-1], receipt)               # sai tap hang
    path = tmp_path / "pred" / "hgb_pure.parquet"
    frame = pd.read_parquet(path)
    frame.loc[0, "pred_price"] += 1.0
    frame.to_parquet(path, index=False)
    with pytest.raises(LockError):
        read_test_prediction(tmp_path / "pred", "hgb_pure", keys, receipt)                            # SHA khac receipt


def test_aligned_to_follows_key_order_and_requires_one_to_one():
    f = _test_frame()
    keys = f[KEY_COLUMNS].sample(frac=1.0, random_state=1).reset_index(drop=True)
    out = aligned_to(f, keys)
    assert out["warehouse_record_id"].astype(int).tolist() == keys["warehouse_record_id"].tolist()
    dup = pd.concat([f, f.iloc[:1]], ignore_index=True)
    with pytest.raises(Exception):
        aligned_to(dup, keys)


class _Source:
    """Nguon tuy bien de thu quan the nhan khac khoa / gia dich hong / khoa lap."""

    def __init__(self, outcomes: pd.DataFrame, keys: pd.DataFrame | None = None):
        self._o, self._k = outcomes, keys

    def train(self):
        return _test_frame()

    def validation(self):
        return _test_frame()

    def test_keys(self):
        return self._k if self._k is not None else _test_frame()[KEY_COLUMNS]

    def test_features(self, keys):
        frame = _test_frame()
        return frame[[c for c in frame.columns if not is_outcome_column(c)]]

    def test_outcomes(self, keys):
        return self._o


def _drive_to_outcomes(source, tmp_path):
    acc = SplitAccess(source)
    _advance_to(acc, "eval_locked", tmp_path)
    acc.test_keys()
    acc.advance("test_locked", "test_lock", {"x": 1}, tmp_path / "tl.json")
    acc.test_features()
    acc.seal_predictions("a" * 64)
    return acc


def test_outcome_population_must_equal_the_locked_keys_without_trimming(tmp_path):
    full = _test_frame()
    acc = _drive_to_outcomes(_Source(full.iloc[:-1]), tmp_path)                                          # thieu mot hang so voi khoa
    with pytest.raises(AccessViolation, match="thieu 1, thua 0"):
        acc.test_outcomes()
    extra = pd.concat([full, full.iloc[:1].assign(warehouse_record_id=999)], ignore_index=True)           # thua mot hang
    acc2 = _drive_to_outcomes(_Source(extra), tmp_path / "x") if (tmp_path / "x").mkdir() is None else None
    with pytest.raises(AccessViolation, match="thieu 0, thua 1"):
        acc2.test_outcomes()


@pytest.mark.parametrize("bad", [float("nan"), -5.0, 0.0, float("inf")])
def test_invalid_target_price_fails_instead_of_dropping_rows(tmp_path, bad):
    frame = _test_frame()
    frame.loc[2, "y_true"] = bad
    acc = _drive_to_outcomes(_Source(frame), tmp_path)
    with pytest.raises(AccessViolation, match="khong huu han/khong duong"):
        acc.test_outcomes()


def test_test_keys_are_read_once_and_must_be_unique(tmp_path):
    acc = SplitAccess({"train": _test_frame(), "validation": _test_frame(), "test": _test_frame()})
    _advance_to(acc, "eval_locked", tmp_path)
    acc.test_keys()
    with pytest.raises(AccessViolation, match="da duoc doc"):
        acc.test_keys()
    dup = pd.concat([_test_frame(), _test_frame().iloc[:1]], ignore_index=True)[KEY_COLUMNS]
    acc2 = SplitAccess(_Source(_test_frame(), keys=dup))
    d2 = tmp_path / "d2"
    d2.mkdir()
    _advance_to(acc2, "eval_locked", d2)
    with pytest.raises(AccessViolation, match="trung lap"):
        acc2.test_keys()


def test_split_access_rejects_a_bare_callable():
    with pytest.raises(TypeError):
        SplitAccess(lambda split: _test_frame())


def test_test_features_require_locked_keys_first(tmp_path):
    acc = _access()
    for s in ("tune_locked", "eval_locked", "test_locked"):
        acc.advance(s, s.replace("_locked", "_lock"), {"s": s}, tmp_path / f"{s}.json")
    with pytest.raises(AccessViolation, match="truoc test_keys"):
        acc.test_features()


class _LeakySource(_Source):
    """Nguon loi: tra ca cot nhan trong feature; SplitAccess phai tu loc (phong thu chieu sau)."""

    def test_features(self, keys):
        return _test_frame()


def test_split_access_strips_outcome_columns_even_if_the_source_leaks_them(tmp_path):
    acc = SplitAccess(_LeakySource(_test_frame()))
    _advance_to(acc, "test_locked", tmp_path)
    feats = acc.test_features()
    assert not [c for c in feats.columns if is_outcome_column(c)] and "current_price" in feats.columns
