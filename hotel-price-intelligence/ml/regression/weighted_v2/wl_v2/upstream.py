"""Adapter upstream cho weighted_v2 (PLAN-LOCK r1 §1 + erratum 1): run hoi quy v4 -> `hgb_pure` THEO GIAI DOAN.

(a) `open_upstream`: CHI cau truc (`verify_run_structure`: SHA byte, khoa tune->eval->test, role_specs, receipt, manifest; KHONG doc Parquet du doan) + dieu kien hop dong cua weighted
    (mode, config SHA ghim, nhanh cv, `hgb_pure` ma tran `tree` + feature SHA) + pin provenance (`family_common.upstream_pin`) + (official) upstream la CHINH XAC ban giao da ky va dung dataset dang train.
    Chi giu cac phan DA KHOA/DA GHIM can dung: `hgb_pure` va routing (tu EVAL-LOCK da ghim SHA); KHONG giu toan bo bao cao upstream (co diem test).
(b) `val_prices`: noi dung `hgb_pure` validation, CHI goi SAU TUNE-LOCK weighted.   (c) `test_prices`: noi dung `hgb_pure` test, CHI goi SAU seal du doan test cua weighted.
Moi lan doc du doan: receipt JSON doc MOT LAN va SHA byte == pin; muc `(file, sha, n)` == pin; Parquet doc MOT LAN SHA == muc da ghim (GPT 54 W1) — cap receipt+Parquet tu khop nhung khac pin bi tu choi.
Khoa hang phai 1:1 CHINH XAC voi khung cua weighted (khong inner-join cat). Khong doc nhan/diem test cua run hoi quy.
"""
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
    """Upstream khong hop le/khong du dieu kien => horizon FAILED (khong gan lop C; khong thay comparator khac)."""


@dataclass
class UpstreamHorizon:
    run_dir: Path
    h: int
    pin: dict[str, Any]
    pin_sha256: str
    hgb_pure: dict[str, Any]
    routing: dict[str, bool] | None                                                      # {inference_mode: use_model} cua mo hinh nen, tu EVAL-LOCK da ghim (khong tu bao cao)
    contract_complete: bool
    structure: dict[str, Any] = field(default_factory=dict)

    def _prices(self, phase: str, keys: pd.DataFrame) -> np.ndarray:
        try:
            price = load_pinned_prediction(self.run_dir, self.h, phase, ROLE, self.pin, keys)     # doc MOT LAN, rang buoc vao pin (receipt + Parquet), khoa 1:1
            verify_prediction_content(self.run_dir, self.h, phase, roles=[ROLE])                     # kiem hop dong tren upstream hien tai (da khop pin o tren)
            return price
        except (PinError, RunVerificationError, OSError, ValueError, KeyError) as exc:
            raise UpstreamError(f"h{self.h}: upstream {phase} {ROLE} khong hop le/khong khop pin hoac khoa hang: {type(exc).__name__}: {exc}"[:400]) from exc

    def val_prices(self, keys: pd.DataFrame) -> np.ndarray:
        """GOI SAU TUNE-LOCK weighted."""
        return self._prices("validation", keys[[c for c in KEY_COLUMNS if c in keys.columns]])

    def test_prices(self, keys: pd.DataFrame) -> np.ndarray:
        """GOI SAU seal du doan test weighted."""
        return self._prices("test", keys[[c for c in KEY_COLUMNS if c in keys.columns]])

    def routing_for_model(self) -> dict[str, bool] | None:
        """Chinh sach routing (khoa o validation hoi quy, doc tu EVAL-LOCK da ghim) cua mo hinh nen; None neu khong co (chi chan doan policy-applied)."""
        return dict(self.routing) if self.routing else None


def open_upstream(run_dir: Path | str, h: int, wl_cfg: Mapping[str, Any], features: list[str], *, notebook_manifest: Path | str | None = None, journal_root: Path | str | None = None,
                  structure: Mapping[str, Any] | None = None, dataset_meta: Mapping[str, Any] | None = None) -> UpstreamHorizon:
    run = Path(run_dir)
    up_cfg = wl_cfg["upstream"]
    if up_cfg.get("notebook_manifest_sha256") is not None:                              # official: upstream = ban giao da ky + dung dataset dang train (khong co duong bo qua)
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
    del report                                                                           # khong giu bao cao upstream (chua diem test); chi giu hgb_pure + routing da khoa
    if branch != up_cfg["required_branch"] or not pure:
        raise UpstreamError(f"h{h}: upstream phai la nhanh {up_cfg['required_branch']!r} co hgb_pure (branch={branch!r}, hgb_pure={'co' if pure else 'khong'})")
    if pure.get("matrix") != up_cfg["matrix"] or pure.get("family") != "hgb_l1" or int(pure.get("n_features", -1)) != len(features) or pure.get("features_sha256") != feature_list_sha256(features):
        raise UpstreamError(f"h{h}: hgb_pure khong dung ma tran/feature da ghim (matrix={pure.get('matrix')!r}, n_features={pure.get('n_features')})")
    policy = (eval_lock.get("routing") or {}).get(pure["model_name"])
    routing = {str(m): bool(v) for m, v in policy.items()} if policy else None
    return UpstreamHorizon(run_dir=run, h=int(h), pin=pin, pin_sha256=pin_sha256(pin), hgb_pure=dict(pure), routing=routing,
                           contract_complete=bool((summary.get("contract_complete") or {}).get(int(h))), structure=summary)
