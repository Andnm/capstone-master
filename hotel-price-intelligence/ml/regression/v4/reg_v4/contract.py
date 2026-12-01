"""Hop dong train-v4 (PLAN-LOCK GPT 26, SHA 98678d78...02a7): cau hinh, mode, preflight dinh luong, luoi cuc bo. Module thuan (khong fit, khong doc dataset).

Ke thua train-v3 qua `training.*` (khong sua). Moi dieu kien o day la GIA TRI DA KHOA; doi => config_sha256 moi.
"""
from __future__ import annotations

import hashlib
import itertools
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd
import yaml

from training.config import ConfigError, _with_hash
from training.cv import CVError, PurgedExpandingWindowSplit
from training.v3_contract import KNOWN_CONTROLS, KNOWN_FAMILIES

TRAINING_VERSION_V4 = "training-1.4.0"
CONFIG_VERSION_V4 = "train-v4.0.0"
DEFAULT_CONFIG_V4 = Path(__file__).resolve().parents[1] / "configs" / "train_v4.yaml"
MODE_OFFICIAL, MODE_RESEARCH_H7 = "official", "research_h7"
OFFICIAL_HORIZONS = (1, 3, 14)
CV_HORIZONS = (1, 3)                         # official: nhanh CV; h14 = FIXED; h7 chi research
PIPELINE_FIXED = "hgb_l1_fixed"

_REQUIRED_TOP = ("version", "seed", "horizons", "target_transform", "accuracy_tolerance", "stable_threshold", "min_rows", "tie_atol", "bootstrap", "cv", "preflight", "tuning",
                 "controls", "ablation", "routing", "null_test", "claims", "budget", "environment", "fixed_branch", "research", "dataset_pin", "test_lock")


class ModeError(RuntimeError):
    """Mode/horizon/dataset khong khop amendment (guard official)."""


def sha256_json(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def load_config_v4(path: Path | str = DEFAULT_CONFIG_V4) -> dict[str, Any]:
    cfg = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    missing = [k for k in _REQUIRED_TOP if k not in cfg]
    if missing:
        raise ConfigError(f"thieu khoa cau hinh v4: {missing}")
    if cfg["version"] != CONFIG_VERSION_V4:
        raise ConfigError(f"version={cfg['version']!r} != {CONFIG_VERSION_V4!r}")
    if tuple(int(h) for h in cfg["horizons"]) != OFFICIAL_HORIZONS:
        raise ConfigError(f"horizons phai la {list(OFFICIAL_HORIZONS)} (h7 chi o mode research_h7)")
    if cfg["target_transform"] != "log_ratio" or not (float(cfg["tie_atol"]) > 0):
        raise ConfigError("target_transform=log_ratio va tie_atol>0")
    fams = cfg["tuning"]["families"]
    if set(fams) - set(KNOWN_FAMILIES) or tuple(cfg["tuning"].get("family_order", ())) != tuple(fams):
        raise ConfigError("tuning.families/family_order khong hop le")
    grid = cfg["tuning"]["grid"]
    if grid["center_arm"] != "A" or int(grid["max_configs"]) != 81:
        raise ConfigError("tuning.grid: center_arm phai la A va max_configs = 81 (B1 §6)")
    for fam, axes in grid["families"].items():
        space = fams[fam]["space"]
        bad = [a for a in axes if a not in space]
        if bad:
            raise ConfigError(f"tuning.grid.{fam}: truc {bad} khong nam trong space")
        bound = int(np.prod([min(3, len(space[a])) for a in axes]))
        if bound > int(grid["max_configs"]):
            raise ConfigError(f"tuning.grid.{fam}: can tren {bound} > cap {grid['max_configs']}")
    rf = cfg["controls"]["rf_l2"]["tuning"]
    if len(rf["grid_axes"]) != 3 or int(rf["max_configs"]) != 27 or any(a not in rf["space"] for a in rf["grid_axes"]):
        raise ConfigError("controls.rf_l2.tuning: dung 3 truc, cap 27 (phu luc B1)")
    if set(cfg["controls"]) - set(KNOWN_CONTROLS) or tuple(cfg["tuning"].get("control_order", ())) != tuple(cfg["controls"]):
        raise ConfigError("controls/control_order khong hop le")
    for key in ("fit_days_min", "fit_rows_min", "oof_rows_min", "oof_hotels_min"):
        if int(cfg["preflight"][key]) <= 0:
            raise ConfigError(f"preflight.{key} phai > 0")
    if "14" in cfg["cv"]["n_splits"]:
        raise ConfigError("cv.n_splits khong duoc co horizon 14 (FIXED, khong CV)")
    if not cfg["environment"].get("expected_versions"):
        raise ConfigError("environment.expected_versions rong")
    return _with_hash(cfg)


def apply_smoke_overrides_v4(cfg: dict[str, Any], *, families: list[str] | None, n_iter: int | None, null_n: int | None) -> dict[str, Any]:
    """Chi cho --smoke/test: thu nho pool/ho/null; TINH LAI config_sha256 (khong trung identity voi run that)."""
    cfg = json.loads(json.dumps(cfg))
    if families is not None:
        cfg["tuning"]["families"] = {f: cfg["tuning"]["families"][f] for f in cfg["tuning"]["family_order"] if f in families}
        cfg["tuning"]["family_order"] = list(cfg["tuning"]["families"])
        cfg["tuning"]["grid"]["families"] = {f: a for f, a in cfg["tuning"]["grid"]["families"].items() if f in cfg["tuning"]["families"]}
    if n_iter is not None:
        cfg["tuning"]["n_iter"] = int(n_iter)
    if null_n is not None:
        cfg["null_test"]["n"] = int(null_n)
    cfg["smoke"] = True
    return _with_hash(cfg)


# --------------------------------------------------------------------------- mode guards
def _dataset_name(meta: Mapping[str, Any] | None) -> str | None:
    meta = meta or {}
    return meta.get("dataset_name") or meta.get("dataset_version") or (meta.get("contract") or {}).get("dataset_version")


def _dataset_content_sha(meta: Mapping[str, Any] | None) -> str | None:
    meta = meta or {}
    return meta.get("samples_content_sha256") or meta.get("content_sha256")


def check_dataset_pin(meta: Mapping[str, Any], cfg: Mapping[str, Any]) -> dict[str, Any]:
    """Run official phai dung CHINH dataset da ghim (ten + content SHA + tap horizon danh gia/da tinh). Sai => ModeError (khong bypass; smoke dung dataset khac bang co rieng o driver)."""
    pin = cfg["dataset_pin"]
    contract = meta.get("contract") or {}
    problems = []
    if _dataset_name(meta) != pin["dataset_version"]:
        problems.append(f"dataset {_dataset_name(meta)!r} != ghim {pin['dataset_version']!r}")
    if _dataset_content_sha(meta) != pin["content_sha256"]:
        problems.append("content_sha256 khac ghim")
    if sorted(int(h) for h in contract.get("evaluation_horizons", [])) != sorted(int(h) for h in pin["evaluation_horizons"]):
        problems.append(f"evaluation_horizons {contract.get('evaluation_horizons')} != ghim {pin['evaluation_horizons']}")
    if sorted(int(h) for h in contract.get("computed_label_horizons", [])) != sorted(int(h) for h in pin["computed_label_horizons"]):
        problems.append(f"computed_label_horizons {contract.get('computed_label_horizons')} != ghim {pin['computed_label_horizons']}")
    if contract.get("purpose") != "official":
        problems.append(f"purpose={contract.get('purpose')!r} != 'official'")
    if problems:
        raise ModeError("dataset khong khop ghim: " + "; ".join(problems))
    return {"dataset_version": pin["dataset_version"], "content_sha256": pin["content_sha256"], "checked": True}


def check_mode(mode: str, horizons: Sequence[int], dataset_meta: Mapping[str, Any] | None, cfg: Mapping[str, Any]) -> list[int]:
    """official => dung [1,3,14] va tap danh gia cua dataset == [1,3,14]; research_h7 => them 7 CHI KHI dataset khop amendment (version + content_sha256 + computed_label_horizons ∋ 7).
    Tra danh sach horizon se chay (da sap). Sai => ModeError (khong bypass bang cach them 7 vao config)."""
    hs = [int(h) for h in horizons]
    pin = cfg["dataset_pin"]
    contract = (dataset_meta or {}).get("contract") or {}
    if mode == MODE_OFFICIAL:
        if 7 in hs:
            raise ModeError("h7 khong duoc chay o mode official (Amendment 1); dung --mode research_h7")
        if sorted(hs) != list(OFFICIAL_HORIZONS):
            raise ModeError(f"official chi nhan horizons {list(OFFICIAL_HORIZONS)}, nhan {hs}")
    elif mode == MODE_RESEARCH_H7:
        need = cfg["research"]["h7"]["requires"]
        if sorted(hs) not in ([7], [1, 3, 7, 14]):
            raise ModeError(f"research_h7 chi nhan [7] hoac [1,3,7,14], nhan {hs}")
        if 7 in hs:
            ev = [int(h) for h in contract.get("evaluation_horizons", [])]
            comp = [int(h) for h in contract.get("computed_label_horizons", [])]
            if _dataset_name(dataset_meta) != need["dataset_version"]:
                raise ModeError("research_h7: dataset_version khong khop amendment")
            if _dataset_content_sha(dataset_meta) != need["content_sha256"]:
                raise ModeError("research_h7: content_sha256 dataset khong khop amendment")
            if 7 not in comp:
                raise ModeError("research_h7: computed_label_horizons khong chua 7")
            if 7 in ev:
                raise ModeError("research_h7: h7 da nam trong evaluation_horizons (khong dung hop dong amendment)")
    else:
        raise ModeError(f"mode khong biet: {mode!r}")
    if dataset_meta is not None and mode == MODE_OFFICIAL:
        ev = [int(h) for h in contract.get("evaluation_horizons", [])]
        if sorted(ev) != list(OFFICIAL_HORIZONS):
            raise ModeError(f"official: evaluation_horizons cua dataset {ev} != {list(OFFICIAL_HORIZONS)}")
    return sorted(hs)


# --------------------------------------------------------------------------- luoi cuc bo (D4)
def local_grid(space: Mapping[str, Sequence[Any]], winner: Mapping[str, Any], axes: Sequence[str], cap: int) -> list[dict[str, Any]]:
    """Moi truc: gia tri thang + hang xom lien ke (chi so ±1 theo THU TU khai bao; truc o bien => 2 gia tri); truc khac giu o gia tri thang. Product co dinh thu tu (truc theo `axes`,
    gia tri theo thu tu space), dedupe, <= cap. Gia tri thang phai nam trong space (nguoc lai => ValueError)."""
    per_axis: list[list[Any]] = []
    for axis in axes:
        values = list(space[axis])
        if axis not in winner or winner[axis] not in values:
            raise ValueError(f"gia tri thang cua truc {axis!r} ({winner.get(axis)!r}) khong nam trong space {values}")
        i = values.index(winner[axis])
        per_axis.append([values[j] for j in range(max(0, i - 1), min(len(values), i + 2))])
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for combo in itertools.product(*per_axis):
        params = dict(winner)
        params.update(dict(zip(axes, combo)))
        key = json.dumps(params, sort_keys=True, default=str)
        if key not in seen:
            seen.add(key)
            out.append(params)
    if len(out) > int(cap):
        raise ValueError(f"luoi {len(out)} cau hinh vuot cap {cap}")
    return out


def grid_candidates(family: str, space: Mapping[str, Sequence[Any]], winner_params: Mapping[str, Any], axes: Sequence[str], cap: int, pool: Sequence[Mapping[str, Any]],
                    *, prefix: str | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Ung vien luoi MOI (khong trung pool), id on dinh `{family}-g{NN}`; cau hinh trung pool duoc ghi `reused_pool_ids` (dung lai ket qua CV, khong fit lai)."""
    pool_key = {json.dumps(dict(c["params"]), sort_keys=True, default=str): c["candidate_id"] for c in pool}
    cells = local_grid(space, winner_params, axes, cap)
    new, reused = [], []
    for params in cells:
        key = json.dumps(params, sort_keys=True, default=str)
        if key in pool_key:
            reused.append(pool_key[key])
        else:
            new.append({"candidate_id": f"{prefix or family}-g{len(new):02d}", "family": family, "params": {k: (v.item() if hasattr(v, 'item') else v) for k, v in sorted(params.items())}})
    return new, {"n_cells": len(cells), "n_new": len(new), "reused_pool_ids": reused}


# --------------------------------------------------------------------------- preflight dinh luong (§2)
def preflight_horizon(train: pd.DataFrame, horizon: int, cfg: Mapping[str, Any], *, research: bool = False) -> dict[str, Any]:
    """Chi TRAIN. Mo phong dung `PurgedExpandingWindowSplit` (min_train_days, gap=h, n_splits) va do tung fold. Tra dict co `status` ('ok'|'infeasible') + ly do + so lieu + `sha256`."""
    h = int(horizon)
    pf = cfg["preflight"]
    dates = pd.to_datetime(train["vn_observation_date"]).dt.normalize()
    anchor_days = int(dates.nunique())
    n_splits = cfg["cv"]["n_splits"].get(str(h))
    out: dict[str, Any] = {"horizon": h, "anchor_days": anchor_days, "n_splits": n_splits, "research": bool(research), "reasons": [], "folds": []}
    if n_splits is None:
        out.update(status="infeasible", reasons=["khong_cau_hinh_cv_cho_horizon_nay"])
        out["sha256"] = sha256_json(out)
        return out
    required = int(cfg["cv"]["min_train_days"]) + h + int(n_splits)
    out["required_anchor_days"] = required
    if anchor_days < required:
        out.update(status="infeasible", reasons=[f"anchor_days {anchor_days} < {required}"])
        out["sha256"] = sha256_json(out)
        return out
    folds = list(PurgedExpandingWindowSplit(int(n_splits), gap_days=h, min_train_days=int(cfg["cv"]["min_train_days"])).split(train["vn_observation_date"]))
    hotels = train["hotel_id"].to_numpy()
    oof_min_days = int(pf["oof_days_min"][str(h)])
    reasons: list[str] = []
    for k, (tr, va) in enumerate(folds):
        fit_dates, val_dates = dates.iloc[tr], dates.iloc[va]
        seen = set(hotels[tr])
        mask = np.array([x in seen for x in hotels[va]], bool)
        oof_rows, oof_dates = int(mask.sum()), int(val_dates[mask].nunique()) if mask.any() else 0
        oof_hotels = int(len(set(hotels[va][mask])))
        target_ok = bool((fit_dates + pd.Timedelta(days=h)).max() < val_dates.min())
        rec = {"fold": k, "fit_days": int(fit_dates.nunique()), "fit_rows": int(len(tr)), "oof_days": oof_dates, "oof_rows_seen": oof_rows, "oof_hotels_seen": oof_hotels,
               "fit_max_target_date_lt_val_start": target_ok, "val_start": str(val_dates.min().date()), "val_end": str(val_dates.max().date())}
        out["folds"].append(rec)
        if rec["fit_days"] < int(pf["fit_days_min"]):
            reasons.append(f"fold{k}: fit_days {rec['fit_days']} < {pf['fit_days_min']}")
        if rec["fit_rows"] < int(pf["fit_rows_min"]):
            reasons.append(f"fold{k}: fit_rows {rec['fit_rows']} < {pf['fit_rows_min']}")
        if oof_dates < oof_min_days:
            reasons.append(f"fold{k}: oof_days {oof_dates} < {oof_min_days}")
        if oof_rows < int(pf["oof_rows_min"]):
            reasons.append(f"fold{k}: oof_rows {oof_rows} < {pf['oof_rows_min']}")
        if oof_hotels < int(pf["oof_hotels_min"]):
            reasons.append(f"fold{k}: oof_hotels {oof_hotels} < {pf['oof_hotels_min']}")
        if not target_ok:
            reasons.append(f"fold{k}: label_target_date cua hang fit >= ngay dau cua fold validation")
    out.update(status="ok" if not reasons else "infeasible", reasons=reasons)
    out["sha256"] = sha256_json({k: v for k, v in out.items() if k != "sha256"})
    return out


def donor_for(horizon: int, cfg: Mapping[str, Any], results_by_horizon: Mapping[int, Mapping[str, Any]]) -> dict[str, Any] | None:
    """Chuoi donor dang ky truoc (fixed_branch.donor_chain): h14 <- h3; donor phai la horizon CV hop le (status ok + tune_lock + HGB-L1 winner A). Khong co => None (persistence-only)."""
    for d in cfg["fixed_branch"]["donor_chain"].get(str(horizon), []):
        r = results_by_horizon.get(int(d))
        if r and r.get("branch") == "cv" and r.get("status") == "ok" and (r.get("donor_payload") or {}).get("hgb_l1_params") is not None:
            return {"source_horizon": int(d), **r["donor_payload"]}
    return None
