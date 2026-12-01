"""Comparator upstream cho DL v2 (PLAN-LOCK r1 §4): run hoi quy v4 DA KY -> `hgb_pure` (xac nhan) + `champion_A` (tham chieu phu, chi nhanh CV) THEO GIAI DOAN.

Cung hop dong voi weighted/classification (GPT 54 W1): (a) `open_upstream` chi CAU TRUC (khong doc Parquet du doan), xac minh upstream la CHINH XAC ban giao da ky + dung dataset dang train + mode/config SHA/nhanh;
chi giu `hgb_pure` + vai tro co mat (khong giu bao cao upstream); pin provenance (`family_common.upstream_pin`). (b) `prices(phase, role, keys)`: noi dung du doan, rang buoc vao pin (receipt JSON doc MOT LAN,
SHA byte == pin; Parquet doc MOT LAN SHA == muc da ghim; khoa 1:1 chinh xac, khong inner-join cat). validation CHI sau TUNE-LOCK DL; test CHI sau SEAL DL. Thieu/lech => `UpstreamError`
(comparator `not_evaluable`, tran C1; khong thay the). Khong doc nhan/diem test cua hoi quy.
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

from .common import DLFailed

CONFIRM_ROLE, REFERENCE_ROLE = "hgb_pure", "champion_A"


class UpstreamError(DLFailed):
    """Upstream khong hop le/khong du dieu kien: comparator not_evaluable (tran C1), KHONG substitute."""


@dataclass
class UpstreamHorizon:
    run_dir: Path
    h: int
    pin: dict[str, Any]
    pin_sha256: str
    hgb_pure: dict[str, Any]
    branch: str
    roles: list[str]                                                  # vai tro co mat trong receipt va da ghim: hgb_pure (+ champion_A neu co)
    contract_complete: bool
    structure: dict[str, Any] = field(default_factory=dict)

    def prices(self, phase: str, role: str, keys: pd.DataFrame) -> np.ndarray:
        """Gia du doan `role` cua upstream o `phase` ('validation' sau TUNE-LOCK DL | 'test' sau SEAL DL), theo thu tu `keys`."""
        if role not in self.roles:
            raise UpstreamError(f"h{self.h}: upstream khong co vai tro {role!r} da ghim ({self.roles})")
        try:
            price = load_pinned_prediction(self.run_dir, self.h, phase, role, self.pin, keys[[c for c in KEY_COLUMNS if c in keys.columns]])
            verify_prediction_content(self.run_dir, self.h, phase, roles=[role])
            return price
        except (PinError, RunVerificationError, OSError, ValueError, KeyError) as exc:
            raise UpstreamError(f"h{self.h}: upstream {phase} {role} khong hop le/khong khop pin hoac khoa hang: {type(exc).__name__}: {exc}"[:400]) from exc


def open_upstream(run_dir: Path | str, h: int, cfg: Mapping[str, Any], features: list[str], *, notebook_manifest: Path | str | None = None, journal_root: Path | str | None = None,
                  structure: Mapping[str, Any] | None = None, dataset_meta: Mapping[str, Any] | None = None, signed: bool = True) -> UpstreamHorizon:
    """`signed=True` (official): upstream = ban giao da ky + dung dataset dang train (bat buoc `dataset_meta` + `notebook_manifest`). smoke: `signed=False` (khong bao gio dung cho official)."""
    run = Path(run_dir)
    up_cfg = cfg["upstream"]
    if signed:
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
        raise UpstreamError("upstream config_sha256 khac gia tri da ghim trong DL config")
    want_branch = "fixed" if int(h) in [int(x) for x in cfg["horizons"]["fixed"]] else "cv"
    try:
        receipt_roles: list[str] = []
        probe = build_pin(run, h, [CONFIRM_ROLE])
        el = load_pinned_json(run, h, f"h{h}_eval_lock.json", probe)
        role_specs = dict(el.get("role_specs") or {})
        roles = [r for r in (CONFIRM_ROLE, REFERENCE_ROLE) if r in role_specs]
        pin = build_pin(run, h, roles)
        report = load_pinned_json(run, h, f"h{h}_report.json", pin)
        receipt_roles = roles
    except (PinError, OSError, ValueError, KeyError) as exc:
        raise UpstreamError(f"h{h}: khong doc/ghim duoc bao cao/khoa upstream: {type(exc).__name__}: {exc}"[:400]) from exc
    pure, branch = report.get("hgb_pure"), report.get("branch")
    del report                                                                               # khong giu bao cao upstream (chua diem test)
    if CONFIRM_ROLE not in receipt_roles or not pure:
        raise UpstreamError(f"h{h}: upstream thieu vai tro {CONFIRM_ROLE}")
    if branch != want_branch:
        raise UpstreamError(f"h{h}: upstream nhanh {branch!r} != {want_branch!r}")
    if pure.get("matrix") != "tree" or pure.get("family") != "hgb_l1" or int(pure.get("n_features", -1)) != len(features) or pure.get("features_sha256") != feature_list_sha256(features):
        raise UpstreamError(f"h{h}: hgb_pure khong dung ma tran/feature (matrix={pure.get('matrix')!r}, n_features={pure.get('n_features')})")
    return UpstreamHorizon(run_dir=run, h=int(h), pin=pin, pin_sha256=pin_sha256(pin), hgb_pure=dict(pure), branch=str(branch), roles=list(receipt_roles),
                           contract_complete=bool((summary.get("contract_complete") or {}).get(int(h))), structure=summary)


@dataclass
class UnavailableUpstream:
    """Upstream khong dung duoc (thieu/lech/khong phai ban da ky): giu cung giao dien de run tiep tuc voi comparator `not_evaluable` (tran C1); KHONG substitute."""
    h: int
    reason: str
    pin: dict[str, Any] = field(default_factory=dict)
    pin_sha256: str = ""
    roles: list[str] = field(default_factory=list)
    contract_complete: bool = False
    branch: str = ""
    run_dir: Path = Path("unavailable_upstream")
    structure: dict[str, Any] = field(default_factory=dict)

    def prices(self, phase: str, role: str, keys: pd.DataFrame) -> np.ndarray:
        raise UpstreamError(f"h{self.h}: upstream khong dung duoc: {self.reason}")


def unavailable_upstream(h: int, reason: str) -> UnavailableUpstream:
    pin = {"schema": "upstream-pin-2", "horizon": int(h), "unavailable": str(reason)[:200]}
    return UnavailableUpstream(h=int(h), reason=str(reason)[:300], pin=pin, pin_sha256=pin_sha256(pin))
