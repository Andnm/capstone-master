"""Fixture test train-v4: cau hinh nho (giu hop dong, thu nho pool/cay/bootstrap) + frame tong hop + loader/doi tuong SplitAccess + dau doc nhan (poison)."""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from training.config import _with_hash
from v3_fixtures import FEATURES, synthetic_frames

from reg_v4.contract import apply_smoke_overrides_v4, load_config_v4
from reg_v4.locks import FrameSource, SplitAccess

__all__ = ["FEATURES", "small_cfg_v4", "frames_for", "poison", "make_access"]


def small_cfg_v4(*, families=("hgb_l1",), n_iter: int = 3, null_n: int = 2, budget: float = 3600.0, grid_axes=("max_depth", "learning_rate"), rf_iter: int = 3) -> dict[str, Any]:
    cfg = load_config_v4()
    cfg = apply_smoke_overrides_v4(cfg, families=list(families), n_iter=n_iter, null_n=null_n)
    cfg = copy.deepcopy(cfg)
    cfg["smoke"] = False
    cfg["bootstrap"] = {"n": 60, "seed": 20261008}
    cfg["budget"]["time_budget_seconds"] = budget
    cfg["cv"]["n_splits"] = {"1": 2, "3": 2, "7": 2}
    for spec in cfg["tuning"]["families"].values():
        if "max_iter" in spec["space"]:
            spec["space"]["max_iter"] = [10, 20]
        if "n_estimators" in spec["space"]:
            spec["space"]["n_estimators"] = [5, 10]
    if "hgb_l1" in cfg["tuning"]["grid"]["families"]:
        cfg["tuning"]["grid"]["families"]["hgb_l1"] = list(grid_axes)
    cfg["controls"]["hgb_l2"]["params"]["max_iter"] = 15
    cfg["controls"]["xgb_l2"]["params"]["n_estimators"] = 5
    rf = cfg["controls"]["rf_l2"]["tuning"]
    rf["n_iter"], rf["space"]["n_estimators"] = int(rf_iter), [5, 10]
    return _with_hash(cfg)


def frames_for(horizon: int = 1, **kwargs) -> dict[str, pd.DataFrame]:
    kwargs.setdefault("n_hotels", 40)
    return synthetic_frames(horizon=horizon, **kwargs)


def poison(frames: dict[str, pd.DataFrame], splits=("validation", "test"), seed: int = 7) -> dict[str, pd.DataFrame]:
    """Ban sao voi y_true cua cac split chi dinh bi lam hong (nhan manh nhan 0,3-3x): moi thu chi phu thuoc TRAIN phai khong doi."""
    rng = np.random.default_rng(seed)
    out = {k: v.copy() for k, v in frames.items()}
    for s in splits:
        out[s]["y_true"] = out[s]["y_true"].to_numpy(float) * np.exp(rng.uniform(-1.2, 1.2, size=len(out[s])))
    return out


def make_access(frames: dict[str, pd.DataFrame], reader=None) -> SplitAccess:
    """`reader`: callable(purpose, split)->None goi moi lan nguon duoc dung (de dem lan doc validation/test)."""
    return SplitAccess(FrameSource(frames, on_read=reader))


def out_dir_for(tmp: Path, name: str) -> Path:
    path = Path(tmp) / name
    path.mkdir(parents=True, exist_ok=True)
    return path
