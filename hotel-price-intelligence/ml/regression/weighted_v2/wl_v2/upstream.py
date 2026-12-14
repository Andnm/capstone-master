# Adapter that reads pure HGB predictions from a regression v4 run in stages
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pandas as pd

from family_common.upstream_pin import PinError, build_pin, check_signed_upstream, load_pinned_json, load_pinned_prediction, pin_sha256
from reg_v4.locks import KEY_COLUMNS
from reg_v4.verify_run import RunVerificationError, verify_prediction_content, verify_run_structure
from training.v3_contract import feature_list_sha256

from .common import WLFailed

ROLE = "hgb_pure"


class UpstreamError(WLFailed):
    pass


@dataclass
class UpstreamHorizon:
    run_dir: Path
    h: int
    pin: dict[str, Any]
    pin_sha256: str
    hgb_pure: dict[str, Any]
    routing: dict[str, bool] | None
    contract_complete: bool
    structure: dict[str, Any] = field(default_factory=dict)

    def _prices(self, phase: str, keys: pd.DataFrame) -> np.ndarray:
        try:
            price = load_pinned_prediction(self.run_dir, self.h, phase, ROLE, self.pin, keys)
            verify_prediction_content(self.run_dir, self.h, phase, roles=[ROLE])
            return price
        except (PinError, RunVerificationError, OSError, ValueError, KeyError) as exc:
            raise UpstreamError(f"h{self.h}: upstream {phase} {ROLE} khong hop le/khong khop pin hoac khoa hang: {type(exc).__name__}: {exc}"[:400]) from exc

    def val_prices(self, keys: pd.DataFrame) -> np.ndarray:
        return self._prices("validation", keys[[c for c in KEY_COLUMNS if c in keys.columns]])

    def test_prices(self, keys: pd.DataFrame) -> np.ndarray:
        return self._prices("test", keys[[c for c in KEY_COLUMNS if c in keys.columns]])

    def routing_for_model(self) -> dict[str, bool] | None:
        return dict(self.routing) if self.routing else None


def open_upstream(run_dir: Path | str, h: int, wl_cfg: Mapping[str, Any], features: list[str], *, notebook_manifest: Path | str | None = None, journal_root: Path | str | None = None,
                  structure: Mapping[str, Any] | None = None, dataset_meta: Mapping[str, Any] | None = None) -> UpstreamHorizon:
    run = Path(run_dir)
    up_cfg = wl_cfg["upstream"]
    if up_cfg.get("notebook_manifest_sha256") is not None:
        if dataset_meta is None:
            raise UpstreamError("official: thieu dataset_meta de doi chieu dataset upstream voi dataset dang train")
        try:
            check_signed_upstream(run, {"notebook_manifest_sha256": up_cfg["notebook_manifest_sha256"], "lineage_aggregate_sha256": up_cfg["lineage_aggregate_sha256"],
                                        "config_sha256": up_cfg["config_sha256"]}, dataset_meta, notebook_manifest)
        except PinError as exc:
            raise UpstreamError(str(exc)[:600]) from exc
    try:
        summary = dict(structure) if structure is not None else verify_run_structure(run, notebook_manifest=notebook_manifest, journal_root=journal_root)
    except RunVerificationError as exc:
        raise UpstreamError(f"upstream KHONG qua xac minh cau truc: {exc}"[:600]) from exc
    if int(h) not in [int(x) for x in summary.get("horizons", [])] or summary["statuses"].get(int(h)) != "ok":
        raise UpstreamError(f"h{h}: upstream khong co horizon nay voi status ok ({summary.get('statuses')})")
    if summary.get("mode") != up_cfg["mode"]:
        raise UpstreamError(f"upstream mode {summary.get('mode')!r} != {up_cfg['mode']!r}")
    if summary.get("config_sha256") != up_cfg["config_sha256"]:
        raise UpstreamError("upstream config_sha256 khac gia tri da ghim trong weighted config")
    try:
        pin = build_pin(run, h, [ROLE])
        report = load_pinned_json(run, h, f"h{h}_report.json", pin)
        eval_lock = load_pinned_json(run, h, f"h{h}_eval_lock.json", pin)
    except (PinError, OSError, ValueError) as exc:
        raise UpstreamError(f"h{h}: khong doc/ghim duoc bao cao/khoa upstream: {type(exc).__name__}: {exc}"[:400]) from exc
    pure = report.get("hgb_pure")
    branch = report.get("branch")
    del report
    if branch != up_cfg["required_branch"] or not pure:
        raise UpstreamError(f"h{h}: upstream phai la nhanh {up_cfg['required_branch']!r} co hgb_pure (branch={branch!r}, hgb_pure={'co' if pure else 'khong'})")
    if pure.get("matrix") != up_cfg["matrix"] or pure.get("family") != "hgb_l1" or int(pure.get("n_features", -1)) != len(features) or pure.get("features_sha256") != feature_list_sha256(features):
        raise UpstreamError(f"h{h}: hgb_pure khong dung ma tran/feature da ghim (matrix={pure.get('matrix')!r}, n_features={pure.get('n_features')})")
    policy = (eval_lock.get("routing") or {}).get(pure["model_name"])
    routing = {str(m): bool(v) for m, v in policy.items()} if policy else None
    return UpstreamHorizon(run_dir=run, h=int(h), pin=pin, pin_sha256=pin_sha256(pin), hgb_pure=dict(pure), routing=routing,
                           contract_complete=bool((summary.get("contract_complete") or {}).get(int(h))), structure=summary)
