"""Fixture test DL v2: cau hinh NHO (1 epoch, CV 2 fold) tren dataset tong hop + upstream GIA (stub) co cung hop dong giao dien (`prices`, `pin`, `roles`) — upstream THAT (pin/ky) duoc test rieng."""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from dl_v2.config import load_config, with_hash
from family_common.upstream_pin import pin_sha256
from reg_v4.locks import KEY_COLUMNS


def tiny_cfg(*, epochs=(1,), n_splits=2, min_train_days=5) -> dict[str, Any]:
    cfg = copy.deepcopy(load_config(validate_locked=False))
    cfg["candidates"]["epochs"] = list(epochs)
    cfg["cv"] = {"1": {"n_splits": n_splits, "min_train_days": min_train_days, "gap_days": 1}, "3": {"n_splits": n_splits, "min_train_days": min_train_days, "gap_days": 3}}
    cfg["oracle"] = {}
    cfg["training"]["batch_size"] = 128
    n_cand = 4 * 2 * len(epochs)
    ns = len(cfg["seeds"])
    cfg["budget"]["fit_counts"] = {"1": n_cand * ns * n_splits + 4 * ns + 2 * ns, "3": n_cand * ns * n_splits + 4 * ns + 2 * ns, "14": 2 * ns}
    return with_hash(cfg)


class StubUpstream:
    """Giao dien `UpstreamHorizon`: `prices(phase, role, keys)` = current_price * he so theo role (tat dinh, khong can run hoi quy that)."""

    def __init__(self, samples_path: Path | str, h: int, *, roles=("hgb_pure", "champion_A"), contract_complete: bool = True, branch: str = "cv", factor: dict[str, float] | None = None):
        frame = pd.read_parquet(samples_path, columns=list(KEY_COLUMNS) + ["current_price"]).astype({c: str for c in KEY_COLUMNS})
        self._cur = frame.set_index(list(KEY_COLUMNS))["current_price"]
        self.h, self.roles, self.contract_complete, self.branch = int(h), list(roles), contract_complete, branch
        self.factor = factor or {"hgb_pure": 0.97, "champion_A": 0.98}
        self.pin = {"schema": "upstream-pin-2", "horizon": int(h), "roles": sorted(self.roles), "files": {"run_manifest.json": "a" * 64}, "receipt_files": {}, "receipts": {"validation": {}, "test": {}},
                    "horizon_files": {}}
        self.pin_sha256 = pin_sha256(self.pin)
        self.run_dir = Path("stub_upstream_run")
        self.calls: list[tuple[str, str, int]] = []

    def prices(self, phase: str, role: str, keys: pd.DataFrame) -> np.ndarray:
        self.calls.append((phase, role, len(keys)))
        if role not in self.roles:
            from dl_v2.upstream import UpstreamError
            raise UpstreamError(f"stub: khong co vai tro {role}")
        k = keys[list(KEY_COLUMNS)].astype(str)
        cur = self._cur.reindex(pd.MultiIndex.from_frame(k)).to_numpy(float)
        return cur * self.factor[role]
