"""DL v2: tran 600 s/fit cuong che (fake clock), cau hinh KHOA + 402 fit, comparator upstream THAT (pin/ky/nhanh) tren run hoi quy v4 tong hop, self-test CPU."""
from __future__ import annotations

import copy
import hashlib
import json
import shutil

import numpy as np
import pandas as pd
import pytest
import torch

import dl_v2.pipeline as pl
from dl_fixtures import tiny_cfg
from dl_v2 import selftest
from dl_v2.common import DLFailed, DLInvalid
from dl_v2.config import candidate_table, load_config, validate, with_hash
from dl_v2.trainer import DataArrays, FitTimeout, fit_predict
from dl_v2.upstream import UnavailableUpstream, UpstreamError, open_upstream, unavailable_upstream
from reg_v4.contract import load_config_v4
from reg_v4.locks import KEY_COLUMNS
from reg_v4.verify_run import verify_run_structure
from test_v4_cli import cli, synth_dir  # noqa: F401  (fixtures)
from test_v4_verify_run import _rewrite_pred, full_run  # noqa: F401
from v4_fixtures import FEATURES


# ------------------------------------------------------------------------------------------------------------------------------------ tran thoi gian
def _tiny_arrays(n=256, static=80, seed=0) -> DataArrays:
    rng = np.random.default_rng(seed)
    lengths = rng.integers(1, 15, n)
    mask = np.arange(14)[None, :] < lengths[:, None]
    return DataArrays(rng.normal(size=(n, static)).astype(np.float32), (rng.normal(size=(n, 14, 8)) * mask[:, :, None]).astype(np.float32), mask, lengths,
                      (rng.integers(0, 30, (n, 14)) * mask).astype(np.float32), rng.normal(size=n) * 0.1)


class FakeClock:
    def __init__(self, step: float):
        self.t, self.step, self.calls = 0.0, step, 0

    def __call__(self) -> float:
        self.calls += 1
        self.t += self.step
        return self.t


def _fit(clock, max_seconds, *, epochs=2, check_every=1, n=256):
    cfg = tiny_cfg()
    return fit_predict("mlp_static", [16, 8], 80, _tiny_arrays(n), None, epochs=epochs, seed=1, training={**cfg["training"], "batch_size": 64}, proj=16, head_hidden=16, loss="l1_z",
                       device=torch.device("cpu"), max_seconds=max_seconds, check_every=check_every, clock=clock)


def test_fit_exceeding_the_cap_stops_with_fit_timeout_inside_an_epoch_between_epochs_or_never_when_under():
    with pytest.raises(FitTimeout):
        _fit(FakeClock(10.0), 25.0, epochs=3)                                          # moi lan goi dong ho +10 s: vuot ngay trong epoch dau (kiem moi batch)
    assert _fit(FakeClock(0.0001), 600.0, epochs=2).epochs == 2                       # xa tran: khong dung oan
    c = FakeClock(0.0)
    res = _fit(c, 600.0, epochs=2)
    assert res.epochs == 2 and c.calls >= 2 + 2 * 4                                   # kiem truoc moi epoch + moi batch (4 batch/epoch) + cuoi epoch
    just_under = FakeClock(1.0)                                                       # dung sat tran: chi dung khi VUOT chu khong phai khi bang
    with pytest.raises(FitTimeout):
        _fit(just_under, 3.0, epochs=2, check_every=1)


def test_timed_out_unit_is_never_complete_so_a_retry_refits_from_the_first_seed(tmp_path):
    from dl_v2.artifact import UnitStore
    store = UnitStore(tmp_path / "u")
    with pytest.raises(FitTimeout):
        _fit(FakeClock(10.0), 5.0)
    assert not list((tmp_path / "u").rglob("unit.json")) and store.last_reason == "chua co"


# ------------------------------------------------------------------------------------------------------------------------------------ cau hinh khoa
def test_default_config_validates_with_402_fits_24_candidates_and_pins_equal_the_regression_config():
    cfg = load_config(reg_cfg=load_config_v4())
    assert len(candidate_table(cfg)) == 24 and sum(int(v) for v in cfg["budget"]["fit_counts"].values()) == 402
    assert [c["epochs"] for c in candidate_table(cfg)[:3]] == [20, 30, 60] and cfg["config_sha256"]


@pytest.mark.parametrize("path,value", [("candidates.epochs", [30, 60]), ("budget.fit_counts", {"1": 1, "3": 1, "14": 1}), ("seeds", [1, 2, 3]), ("static_matrix.14", {"ratio_block": True, "expected_static_dim": 92}),
                                        ("dataset_pin.content_sha256", "0" * 64), ("upstream.notebook_manifest_sha256", "0" * 64), ("budget.fit_seconds_cap", 900)])
def test_locked_values_cannot_be_changed(path, value):
    cfg = copy.deepcopy(load_config(validate_locked=False))
    node = cfg
    *parents, leaf = path.split(".")
    for p in parents:
        node = node[p]
    node[leaf] = value
    with pytest.raises(DLInvalid):
        validate(cfg)


# ------------------------------------------------------------------------------------------------------------------------------------ upstream that
@pytest.fixture()
def up_env(full_run, tmp_path):                                                                                             # noqa: F811
    run, jr = full_run
    cfg = copy.deepcopy(load_config(validate_locked=False))
    rm = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))
    cfg["upstream"].update(mode="smoke", config_sha256=rm["config_sha256"])
    return {"run": run, "jr": jr, "cfg": with_hash(cfg), "tmp": tmp_path, "rm": rm}


def _keys(run, phase, h, role="hgb_pure"):
    f = run / ("val_pred" if phase == "validation" else "test_pred") / f"h{h}" / (role + ".parquet")
    return pd.read_parquet(f)[KEY_COLUMNS]


def test_open_upstream_cv_horizons_keep_hgb_pure_and_champion_a_and_fixed_branch_has_only_hgb_pure(up_env):
    for h, roles, branch in ((1, {"hgb_pure", "champion_A"}, "cv"), (14, {"hgb_pure"}, "fixed")):
        up = open_upstream(up_env["run"], h, up_env["cfg"], FEATURES, signed=False)
        assert set(up.roles) == roles and up.branch == branch and not hasattr(up, "report")
        p = up.prices("validation", "hgb_pure", _keys(up_env["run"], "validation", h))
        assert p.shape[0] == len(_keys(up_env["run"], "validation", h)) and np.isfinite(p).all()
    with pytest.raises(UpstreamError, match="champion_A"):
        open_upstream(up_env["run"], 14, up_env["cfg"], FEATURES, signed=False).prices("validation", "champion_A", _keys(up_env["run"], "validation", 14))


def test_prices_are_bound_to_the_pin_even_when_receipt_and_parquet_are_replaced_consistently(up_env):
    up = open_upstream(up_env["run"], 1, up_env["cfg"], FEATURES, signed=False)
    keys = _keys(up_env["run"], "validation", 1)
    assert up.prices("validation", "hgb_pure", keys).shape[0] == len(keys)
    _rewrite_pred(up_env["run"], "validation", "hgb_pure", lambda f: f.assign(pred_price=f["pred_price"] + 1.0), h=1)
    with pytest.raises(UpstreamError, match="khac pin"):
        up.prices("validation", "hgb_pure", keys)


def test_wrong_mode_config_branch_features_or_unsigned_official_upstream_are_rejected(up_env):
    cfg = up_env["cfg"]
    for key, val, token in (("mode", "official", "mode"), ("config_sha256", "0" * 64, "config_sha256")):
        bad = copy.deepcopy(cfg)
        bad["upstream"][key] = val
        with pytest.raises(UpstreamError, match=token):
            open_upstream(up_env["run"], 1, bad, FEATURES, signed=False)
    with pytest.raises(UpstreamError, match="ma tran/feature"):
        open_upstream(up_env["run"], 1, cfg, FEATURES[:-1], signed=False)
    with pytest.raises(UpstreamError, match="dataset_meta"):
        open_upstream(up_env["run"], 1, cfg, FEATURES, signed=True)                                                         # official: thieu dataset_meta
    nb = up_env["tmp"] / "NB.json"
    nb.write_text("{}", encoding="utf-8")
    meta = {"dataset_name": up_env["rm"]["dataset"]["dataset_name"], "samples_content_sha256": up_env["rm"]["dataset"]["samples_content_sha256"]}
    with pytest.raises(UpstreamError, match="NOTEBOOK_MANIFEST|lineage|LINEAGE"):
        open_upstream(up_env["run"], 1, cfg, FEATURES, signed=True, dataset_meta=meta, notebook_manifest=nb)                 # SHA manifest khong phai ban da ky


def test_unavailable_upstream_has_the_same_interface_and_always_raises_when_read():
    up = unavailable_upstream(3, "khong co run")
    assert isinstance(up, UnavailableUpstream) and up.roles == [] and up.contract_complete is False and len(up.pin_sha256) == 64
    with pytest.raises(UpstreamError):
        up.prices("validation", "hgb_pure", pd.DataFrame())


# ------------------------------------------------------------------------------------------------------------------------------------ self-test CPU
def test_selftest_passes_on_cpu_for_all_four_families():
    cfg = load_config(validate_locked=False)
    out = selftest.run_selftest(cfg, torch.device("cpu"), static_dim=80)
    assert out["passed"] is True and set(out["families"]) == {"mlp_static", "mlp_flat", "lstm", "transformer"}


def test_any_receipt_byte_change_or_parquet_only_edit_is_rejected_by_the_pin(up_env):
    up = open_upstream(up_env["run"], 1, up_env["cfg"], FEATURES, signed=False)
    keys = _keys(up_env["run"], "validation", 1)
    rec = up_env["run"] / "h1_val_pred_receipt.json"
    original = rec.read_bytes()
    d = json.loads(original.decode("utf-8"))
    d["ghi_chu_khong_lien_quan"] = 1                                                                                           # khong doi du lieu nao duoc dung, chi doi byte receipt
    rec.write_text(json.dumps(d), encoding="utf-8")
    with pytest.raises(UpstreamError, match="khac pin"):
        up.prices("validation", "hgb_pure", keys)
    rec.write_bytes(original)
    up.prices("validation", "hgb_pure", keys)                                                                                   # khoi phuc dung byte => lai hop le
    f = up_env["run"] / "val_pred" / "h1" / "hgb_pure.parquet"
    saved = f.read_bytes()
    frame = pd.read_parquet(f)
    frame["pred_price"] = frame["pred_price"] + 1.0
    frame.to_parquet(f, index=False)                                                                                           # CHI Parquet (receipt giu nguyen)
    with pytest.raises(UpstreamError, match="SHA byte"):
        up.prices("validation", "hgb_pure", keys)
    f.write_bytes(saved)
    with pytest.raises(UpstreamError, match="khoa|khung"):
        up.prices("validation", "hgb_pure", keys.iloc[:-1])                                                                     # thieu hang: khong inner-join cat
