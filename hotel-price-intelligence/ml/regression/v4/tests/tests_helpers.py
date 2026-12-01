"""Tro giup test CLI: ghi cau hinh nho (YAML) de driver doc nhu cau hinh that."""
from __future__ import annotations

from pathlib import Path

import yaml

from v4_fixtures import small_cfg_v4


def write_small_cfg(path: Path) -> dict:
    cfg = small_cfg_v4()
    cfg = {k: v for k, v in cfg.items() if k not in ("config_sha256", "smoke")}
    Path(path).write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return cfg
