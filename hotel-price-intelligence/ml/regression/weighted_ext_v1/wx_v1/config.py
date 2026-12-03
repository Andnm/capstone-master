"""Nap + kiem cau hinh weighted_ext_v1 (fail-closed) va dung cau hinh THEO HORIZON cho cac ham `wl_v2` (chung dung `cfg["alphas"]`, `cfg["upstream"]`, `cfg["cv"]`, `cfg["oracle"]`...)."""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Mapping

import yaml

from training.config import ConfigError, _with_hash

from .common import CEILING, HORIZONS, KIND, PROTOCOL_ID

DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / "configs" / "wx_v1.yaml"
_REQUIRED = ("version", "protocol", "seed", "alphas_h7", "alpha_h14_preregistered", "event_threshold", "tolerance_rel", "tie_atol", "accuracy_tolerance", "bootstrap", "parity", "horizons", "cv",
             "budget", "upstream", "oracle", "dataset_pin", "environment")
_SIGNED = ("notebook_manifest_sha256", "lineage_aggregate_sha256", "config_sha256")


def load_config(path: Path | str = DEFAULT_CONFIG, *, reg_cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    cfg = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    missing = [k for k in _REQUIRED if k not in cfg]
    if missing:
        raise ConfigError(f"thieu khoa cau hinh weighted_ext_v1: {missing}")
    if cfg["protocol"] != PROTOCOL_ID:
        raise ConfigError(f"protocol={cfg['protocol']!r} != {PROTOCOL_ID!r}")
    if [float(a) for a in cfg["alphas_h7"]] != [1.0, 2.0, 4.0, 8.0]:
        raise ConfigError("alphas_h7 phai la [1,2,4,8]")
    if float(cfg["alpha_h14_preregistered"]) != 2.0:
        raise ConfigError("alpha_h14_preregistered phai la 2 (dang ky truoc, WX-PROTO-v1 muc 4)")
    if float(cfg["event_threshold"]) != 0.02 or float(cfg["tolerance_rel"]) != 1e-12 or float(cfg["tie_atol"]) != 1e-12:
        raise ConfigError("event_threshold=0.02, tolerance_rel=tie_atol=1e-12 (thua ke WL-PROTO-v5)")
    if [int(h) for h in cfg["horizons"]["evaluated"]] != list(HORIZONS):
        raise ConfigError("horizons.evaluated phai la [7, 14]")
    if {str(k): int(v) for k, v in cfg["budget"]["fit_limits"].items()} != {"7": 14, "14": 3}:
        raise ConfigError("budget.fit_limits phai la {7: 14, 14: 3}")
    if {str(k): int(v) for k, v in cfg["cv"]["n_splits"].items()} != {"7": 2} or int(cfg["cv"]["min_train_days"]) != 14:
        raise ConfigError("cv: n_splits {7: 2}, min_train_days 14 (h14 khong co CV)")
    up = cfg["upstream"]
    for key in _SIGNED:
        v = up.get(key)
        if not (isinstance(v, str) and len(v) == 64 and all(ch in "0123456789abcdef" for ch in v)):
            raise ConfigError(f"upstream.{key} phai la SHA-256 hex 64 ky tu")
    want = {"h7": ("research_h7", "cv"), "h14": ("official", "fixed")}
    for hk, (mode, branch) in want.items():
        blk = up.get(hk) or {}
        if blk.get("mode") != mode or blk.get("required_branch") != branch or blk.get("role") != "hgb_pure" or blk.get("matrix") != "tree" or blk.get("family") != "regression_v4":
            raise ConfigError(f"upstream.{hk} phai la mode={mode}, required_branch={branch}, role=hgb_pure, matrix=tree, family=regression_v4")
    orc = cfg["oracle"]
    if int(orc["7"]["train_rows"]) != 53945 or int(orc["7"]["oof_eligible"]) != 8536 or [list(map(int, r)) for r in orc["7"]["folds"]] != [[29185, 4990, 4971], [33657, 3574, 3565]] \
            or int(orc["14"]["train_rows"]) != 25454:
        raise ConfigError("oracle TRAIN-only khac gia tri da khoa (WX_PROTOCOL_v1 muc 3.1/4.1)")
    if reg_cfg is not None:
        if cfg["upstream"]["config_sha256"] != reg_cfg["config_sha256"]:
            raise ConfigError("upstream.config_sha256 khac config_sha256 cua configs/train_v4.yaml dang nhung")
        rp = reg_cfg["dataset_pin"]
        if any(cfg["dataset_pin"][k] != rp[k] for k in ("dataset_version", "content_sha256", "output_checksums_sha256", "file_count")):
            raise ConfigError("dataset_pin cua wx khac dataset_pin cua hoi quy")
        if int(cfg["seed"]) != int(reg_cfg["seed"]):
            raise ConfigError("seed cua wx phai bang seed hoi quy (build_estimator)")
    return _with_hash(cfg)


def horizon_cfg(cfg: Mapping[str, Any], h: int) -> dict[str, Any]:
    """Cau hinh theo horizon cho cac ham `wl_v2` (`open_upstream`, ...): `alphas`, `upstream` (khoi cua horizon + SHA ghim), `oracle`/`cv`/`budget` da loc, + khoi `wx`."""
    h = int(h)
    if h not in HORIZONS:
        raise ConfigError(f"horizon {h} ngoai pham vi weighted_ext_v1 {list(HORIZONS)}")
    up = {k: v for k, v in cfg["upstream"].items() if k in _SIGNED}
    up.update(cfg["upstream"][f"h{h}"])
    out: dict[str, Any] = {k: copy.deepcopy(cfg[k]) for k in ("protocol", "seed", "event_threshold", "tolerance_rel", "tie_atol", "accuracy_tolerance", "bootstrap", "parity", "dataset_pin", "environment")}
    kind = KIND[h]
    alpha_fixed = float(cfg["alpha_h14_preregistered"])
    cv = ({"min_train_days": cfg["cv"]["min_train_days"], "n_splits": {str(h): cfg["cv"]["n_splits"][str(h)]}} if kind == "cv"
          else {"min_train_days": cfg["cv"]["min_train_days"], "n_splits": {}})
    oracle = {str(h): copy.deepcopy(cfg["oracle"][str(h)])} if "oracle" in cfg else {}
    out.update(alphas=[float(a) for a in cfg["alphas_h7"]] if kind == "cv" else [1.0, alpha_fixed], upstream=up, config_sha256=cfg["config_sha256"], cv=cv, oracle=oracle,
               budget={"fit_limits": {str(h): int(cfg["budget"]["fit_limits"][str(h)])}}, horizons={"evaluated": [h]},
               wx={"kind": kind, "claim_ceiling": CEILING[h], "alpha_fixed": alpha_fixed if kind == "fixed" else None, "horizon": h})
    return out


def smoke_cfg(cfg: Mapping[str, Any], reg_cfg: Mapping[str, Any], run_manifests: Mapping[int, Mapping[str, Any]]) -> dict[str, Any]:
    """Smoke: upstream smoke (khong ban giao da ky), CV cua hoi quy, khong oracle. KHONG dung cho official. `run_manifests[h]` = run_manifest.json cua run upstream cua horizon h."""
    cfg = copy.deepcopy(dict(cfg))
    first = next(iter(run_manifests.values()))
    cfg["upstream"].update(config_sha256=first["config_sha256"])
    cfg["upstream"].pop("notebook_manifest_sha256", None)
    cfg["upstream"].pop("lineage_aggregate_sha256", None)
    for hk in ("h7", "h14"):
        cfg["upstream"][hk]["mode"] = "smoke"
    ns = {str(k): v for k, v in reg_cfg["cv"]["n_splits"].items()}
    ns.setdefault("7", cfg["cv"]["n_splits"]["7"])
    cfg["cv"] = {"min_train_days": reg_cfg["cv"]["min_train_days"], "n_splits": ns}
    cfg.pop("oracle", None)
    return _with_hash(cfg)
