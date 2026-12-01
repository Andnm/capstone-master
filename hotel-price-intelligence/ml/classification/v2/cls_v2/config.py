"""Nap + kiem cau hinh classification v2 (fail-closed). `config_sha256` = hash cua cau hinh DA PARSE (comment/dinh dang YAML khong doi danh tinh)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

import yaml

from .labels import LABELS, THRESHOLD

DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / "configs" / "cls_v2.yaml"
QUOTA = {"lr": 6, "hgb": 8, "xgb": 8}                   # PLAN-LOCK r1: 22 ung vien v1 GIU NGUYEN
FAMILY_KIND = {"lr": "linear", "hgb": "tree", "xgb": "tree"}
WEIGHT_MODES = ("none", "balanced")
_REQUIRED = ("version", "protocol", "seed", "horizons", "labels", "cv", "panel", "bootstrap", "tuning", "ablation", "environment", "run", "budget", "oracle", "dataset_pin", "upstream")


class ConfigError(ValueError):
    pass


def canonical_sha256(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _with_hash(cfg: dict[str, Any]) -> dict[str, Any]:
    cfg.pop("config_sha256", None)
    cfg["config_sha256"] = canonical_sha256(cfg)
    return cfg


def validate_config(cfg: Mapping[str, Any], *, reg_cfg: Mapping[str, Any] | None = None) -> None:
    missing = [k for k in _REQUIRED if k not in cfg]
    if missing:
        raise ConfigError(f"thieu khoa cau hinh classification v2: {missing}")
    if cfg["protocol"] != "CLS-PROTO-v2":
        raise ConfigError(f"protocol={cfg['protocol']!r}")
    if list(cfg["labels"]["classes"]) != list(LABELS) or float(cfg["labels"]["threshold"]) != THRESHOLD:
        raise ConfigError("labels phai la hop dong nhan (down,stable,up; +-0.02)")
    hz = cfg["horizons"]
    if [int(h) for h in hz["cv"]] != [1, 3] or [int(h) for h in hz["fixed"]] != [14] or list(hz.get("research") or []):
        raise ConfigError("horizons: cv [1,3], fixed [14], research [] (h7 ngoai goi chinh)")
    fams = cfg["tuning"]["families"]
    if list(cfg["tuning"]["family_order"]) != ["lr", "hgb", "xgb"] or set(fams) != set(QUOTA):
        raise ConfigError("tuning.family_order/families phai la lr,hgb,xgb")
    for fam, spec in fams.items():
        if int(spec["n_candidates"]) != QUOTA[fam] or spec["kind"] != FAMILY_KIND[fam] or list(spec["weights"]) != list(WEIGHT_MODES):
            raise ConfigError(f"tuning.families.{fam}: quota/kind/weights lech protocol (22 ung vien v1, paired none|balanced)")
        if int(spec["n_configs"]) * len(spec["weights"]) != int(spec["n_candidates"]):
            raise ConfigError(f"tuning.families.{fam}: n_configs x weights != n_candidates")
    if cfg["tuning"].get("sampling_strategy") != "paired_weight":
        raise ConfigError("tuning.sampling_strategy phai la paired_weight")
    if {str(k): int(v) for k, v in cfg["cv"]["n_splits"].items()} != {"1": 3, "3": 2} or int(cfg["cv"]["min_train_days"]) != 14:
        raise ConfigError("cv: n_splits {1: 3, 3: 2}, min_train_days 14")
    if {str(k): int(v) for k, v in cfg["budget"]["max_fits"].items()} != {"1": 71, "3": 49, "14": 1}:
        raise ConfigError("budget.max_fits phai la {1: 71, 3: 49, 14: 1}")
    if float(cfg["panel"]["practical_gain_macro_f1"]) != 0.02 or float(cfg["panel"]["momentum_threshold"]) != 0.02:
        raise ConfigError("panel.practical_gain_macro_f1 = 0.02 va momentum_threshold = 0.02 (khoa truoc)")
    if sorted(str(k) for k in cfg["run"]["wall_clock_soft_cap_seconds"]) != ["1", "14", "3"]:
        raise ConfigError("run.wall_clock_soft_cap_seconds phai co 1, 3, 14")
    for key in ("notebook_manifest_sha256", "lineage_aggregate_sha256", "config_sha256"):       # upstream = ban giao hoi quy DA KY (smoke go bo khi chay, khong bao gio official)
        v = cfg["upstream"].get(key)
        if not (isinstance(v, str) and len(v) == 64 and all(ch in "0123456789abcdef" for ch in v)):
            raise ConfigError(f"upstream.{key} phai la SHA-256 hex 64 ky tu")
    if reg_cfg is not None:
        if cfg["upstream"]["config_sha256"] != reg_cfg["config_sha256"]:
            raise ConfigError("upstream.config_sha256 khac config_sha256 cua configs/train_v4.yaml dang nhung")
        rp = reg_cfg["dataset_pin"]
        if any(cfg["dataset_pin"][k] != rp[k] for k in ("dataset_version", "content_sha256", "output_checksums_sha256", "file_count")):
            raise ConfigError("dataset_pin cua classification khac dataset_pin cua hoi quy")


def load_config(path: Path | str = DEFAULT_CONFIG, *, reg_cfg: Mapping[str, Any] | None = None, validate: bool = True) -> dict[str, Any]:
    cfg = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if validate:
        validate_config(cfg, reg_cfg=reg_cfg)
    return _with_hash(cfg)


def cap_for(cfg: Mapping[str, Any], horizon: int) -> float:
    return float(cfg["run"]["wall_clock_soft_cap_seconds"][str(int(horizon))])
