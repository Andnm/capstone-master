"""Nap + kiem cau hinh weighted_v2 (fail-closed). `config_sha256` = hash cua cau hinh DA PARSE (cung ham voi hoi quy: `training.config._with_hash`)."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import yaml

from training.config import ConfigError, _with_hash

from .common import PROTOCOL_ID

DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / "configs" / "wl_v5.yaml"
_REQUIRED = ("version", "protocol", "seed", "alphas", "event_threshold", "tolerance_rel", "tie_atol", "accuracy_tolerance", "bootstrap", "parity", "horizons", "cv", "budget", "upstream",
             "dataset_pin", "environment")


def load_config(path: Path | str = DEFAULT_CONFIG, *, reg_cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    cfg = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    missing = [k for k in _REQUIRED if k not in cfg]
    if missing:
        raise ConfigError(f"thieu khoa cau hinh weighted_v2: {missing}")
    if cfg["protocol"] != PROTOCOL_ID:
        raise ConfigError(f"protocol={cfg['protocol']!r} != {PROTOCOL_ID!r}")
    alphas = [float(a) for a in cfg["alphas"]]
    if alphas != [1.0, 2.0, 4.0, 8.0]:
        raise ConfigError(f"alphas phai la [1,2,4,8] (PLAN-LOCK r1): {alphas}")
    if float(cfg["event_threshold"]) != 0.02 or float(cfg["tolerance_rel"]) != 1e-12:
        raise ConfigError("event_threshold=0.02, tolerance_rel=1e-12 (WL-PROTO-v4 thua ke)")
    if [int(h) for h in cfg["horizons"]["evaluated"]] != [1, 3] or [int(h) for h in cfg["horizons"]["not_evaluated"]] != [14]:
        raise ConfigError("horizons: evaluated [1,3], not_evaluated [14]")
    if {str(k): int(v) for k, v in cfg["budget"]["fit_limits"].items()} != {"1": 19, "3": 14}:
        raise ConfigError("budget.fit_limits phai la {1: 19, 3: 14} (= 31 + I(h1) + I(h3))")
    for key in ("notebook_manifest_sha256", "lineage_aggregate_sha256", "config_sha256"):       # upstream = ban giao hoi quy DA KY (smoke go bo khi chay, khong bao gio official)
        v = cfg["upstream"].get(key)
        if not (isinstance(v, str) and len(v) == 64 and all(ch in "0123456789abcdef" for ch in v)):
            raise ConfigError(f"upstream.{key} phai la SHA-256 hex 64 ky tu")
    if reg_cfg is not None:
        if cfg["upstream"]["config_sha256"] != reg_cfg["config_sha256"]:
            raise ConfigError("upstream.config_sha256 khac config_sha256 cua configs/train_v4.yaml dang nhung")
        rp = reg_cfg["dataset_pin"]
        if any(cfg["dataset_pin"][k] != rp[k] for k in ("dataset_version", "content_sha256", "output_checksums_sha256", "file_count")):
            raise ConfigError("dataset_pin cua weighted khac dataset_pin cua hoi quy")
        if int(cfg["seed"]) != int(reg_cfg["seed"]):
            raise ConfigError("seed cua weighted phai bang seed hoi quy (build_estimator)")
    return _with_hash(cfg)
