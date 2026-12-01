"""Panel doi chung cua classification v2 (PLAN-LOCK r1 §3 + GPT 48): C0 luon-stable, C1 momentum, C2 = huong +-0.02 suy tu MOI role hoi quy v4 da khai bao (`val_pred`/`test_pred`).

- Alias THEO DANH TINH (khong theo gia tri du doan): role cung (mo hinh nen, routed) gom mot nhom; (None, False) = persistence = alias cua C0; dai dien = ten role nho nhat.
- Upstream hong/thieu/lech khoa => panel C2 `not_evaluable` (KHONG nem loi, KHONG substitute); `contract_complete[h]=false` => van tinh duoc nhung CHAN C2/C3 (tran C1 chan doan).
- Noi dung du doan upstream: validation CHI sau TUNE-LOCK cua classification; test CHI sau seal, CHI role da khoa. Khong doc nhan/diem test cua hoi quy.
- (GPT 54 W1, dung chung helper voi weighted) Moi lan doc du doan: receipt JSON doc MOT LAN, SHA byte == pin; muc `(file, sha, n)` == pin; Parquet doc MOT LAN SHA == muc da ghim; khoa 1:1.
  Official: upstream phai la CHINH XAC ban giao da ky (SHA NOTEBOOK_MANIFEST + lineage) va dung dataset dang train, neu khong panel `usable=False` (khong thay the). Chi giu `role_specs`/`branch` da khoa (khong giu bao cao upstream).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pandas as pd

from family_common.upstream_pin import PinError, build_pin, check_signed_upstream, load_pinned_json, load_pinned_prediction, pin_sha256
from reg_v4.locks import KEY_COLUMNS
from reg_v4.verify_run import RunVerificationError, verify_prediction_content, verify_run_structure

from . import metrics as M
from .labels import class_index, direction_from_pct, pct_change

C0_ID, C1_ID = "C0", "C1"


def momentum_class(price_velocity: Any, threshold: float) -> np.ndarray:
    """C1: `up` neu price_velocity > +thr, `down` neu < -thr, con lai (ke ca NaN) => `stable`. Chi so lop: down=0, stable=1, up=2."""
    arr = np.asarray(price_velocity, dtype=float)
    out = np.ones(len(arr), dtype=np.int64)
    out[arr > threshold] = 2
    out[arr < -threshold] = 0
    return out


def alias_groups(role_specs: Mapping[str, Mapping[str, Any]]) -> tuple[dict[str, list[str]], list[str]]:
    """({member_id: [roles]}, [roles alias cua C0]). Nhom theo (mo hinh nen, routed); (None, False) => C0. Khong dung gia tri du doan."""
    buckets: dict[tuple[Any, bool], list[str]] = {}
    for role, spec in role_specs.items():
        buckets.setdefault((spec.get("model"), bool(spec.get("routed"))), []).append(role)
    members: dict[str, list[str]] = {}
    c0_aliases: list[str] = []
    for (model, routed), roles in sorted(buckets.items(), key=lambda kv: min(kv[1])):
        roles = sorted(roles)
        if model is None and not routed:
            c0_aliases = roles
        else:
            members[f"C2:{roles[0]}"] = roles
    return members, c0_aliases


@dataclass
class UpstreamPanel:
    run_dir: Path | None
    h: int
    usable: bool
    reason: str | None
    pin: dict[str, Any]
    pin_sha256: str
    members: dict[str, list[str]] = field(default_factory=dict)
    c0_aliases: list[str] = field(default_factory=list)
    contract_complete: bool = False
    branch: str | None = None
    role_specs: dict[str, Any] = field(default_factory=dict)

    @property
    def representative_roles(self) -> list[str]:
        return [roles[0] for roles in self.members.values()]

    def member_ids(self) -> list[str]:
        return [C0_ID, C1_ID, *sorted(self.members)]

    def _directions(self, phase: str, keys: pd.DataFrame, cur: np.ndarray, roles: list[str], threshold: float) -> dict[str, np.ndarray]:
        if not self.usable:
            return {}
        try:
            k = keys[[c for c in KEY_COLUMNS if c in keys.columns]]
            out = {}
            for member, rs in self.members.items():
                if rs[0] not in roles:
                    continue
                price = load_pinned_prediction(self.run_dir, self.h, phase, rs[0], self.pin, k)           # doc MOT LAN, rang buoc vao pin (receipt + Parquet), khoa 1:1
                out[member] = class_index(direction_from_pct(pct_change(price, cur)))
            verify_prediction_content(self.run_dir, self.h, phase, roles=roles)                          # kiem hop dong tren upstream hien tai (da khop pin o tren)
            return out
        except (PinError, RunVerificationError, OSError, ValueError, KeyError) as exc:
            self.usable, self.reason = False, f"{phase}_content_invalid: {type(exc).__name__}: {exc}"[:300]
            return {}

    def validation_directions(self, keys: pd.DataFrame, cur: np.ndarray, threshold: float) -> dict[str, np.ndarray]:
        """GOI SAU TUNE-LOCK classification."""
        return self._directions("validation", keys, cur, self.representative_roles, threshold)

    def test_directions(self, keys: pd.DataFrame, cur: np.ndarray, roles: list[str], threshold: float) -> dict[str, np.ndarray]:
        """GOI SAU seal du doan test classification; `roles` = dai dien da khoa o EVAL-LOCK (khong doc role khac)."""
        return self._directions("test", keys, cur, list(roles), threshold)


def open_panel(run_dir: Path | str, h: int, cfg: Mapping[str, Any], *, notebook_manifest: Path | str | None = None, journal_root: Path | str | None = None,
               structure: Mapping[str, Any] | None = None, dataset_meta: Mapping[str, Any] | None = None) -> UpstreamPanel:
    """Cau truc upstream (khong doc Parquet). Loi => panel khong dung duoc (`usable=False`, ly do), KHONG nem loi: classification van chay, claim bi chan theo §3."""
    run, up = Path(run_dir), cfg["upstream"]

    def unusable(reason: str) -> UpstreamPanel:
        pin = {"schema": "upstream-pin-2", "horizon": int(h), "unavailable": reason[:200]}
        return UpstreamPanel(run_dir=None, h=int(h), usable=False, reason=reason[:300], pin=pin, pin_sha256=pin_sha256(pin))

    if up.get("notebook_manifest_sha256") is not None:                                   # official: upstream = ban giao da ky + dung dataset dang train (khong thay the)
        if dataset_meta is None:
            return unusable("official_missing_dataset_meta")
        try:
            check_signed_upstream(run, {"notebook_manifest_sha256": up["notebook_manifest_sha256"], "lineage_aggregate_sha256": up["lineage_aggregate_sha256"],
                                        "config_sha256": up["config_sha256"]}, dataset_meta, notebook_manifest)
        except PinError as exc:
            return unusable(f"upstream_not_signed_delivery: {exc}")
    try:
        summary = dict(structure) if structure is not None else verify_run_structure(run, notebook_manifest=notebook_manifest, journal_root=journal_root)
    except RunVerificationError as exc:
        return unusable(f"upstream_structure_invalid: {exc}")
    if summary.get("mode") != up["mode"] or summary.get("config_sha256") != up["config_sha256"]:
        return unusable("upstream_mode_or_config_mismatch")
    if int(h) not in [int(x) for x in summary.get("horizons", [])] or summary["statuses"].get(int(h)) != "ok":
        return unusable(f"upstream_horizon_not_ok: {summary.get('statuses')}")
    try:
        roles_all = sorted((json.loads((run / f"h{h}_eval_lock.json").read_text(encoding="utf-8")).get("role_specs") or {}))      # danh sach vai tro de xay pin (chua tin)
        pin = build_pin(run, h, roles_all)
        report = load_pinned_json(run, h, f"h{h}_report.json", pin)                                                                  # doc lai MOT LAN, SHA == pin
        eval_lock = load_pinned_json(run, h, f"h{h}_eval_lock.json", pin)
    except (OSError, ValueError, KeyError, PinError) as exc:
        return unusable(f"upstream_pin_unavailable: {type(exc).__name__}: {exc}")
    branch, role_specs = report.get("branch"), dict(eval_lock.get("role_specs") or {})
    del report                                                                           # khong giu bao cao upstream (co diem test); chi giu role_specs da khoa o EVAL-LOCK
    if not role_specs:
        return unusable("upstream_role_specs_missing")
    members, c0_aliases = alias_groups(role_specs)
    return UpstreamPanel(run_dir=run, h=int(h), usable=True, reason=None, pin=pin, pin_sha256=pin_sha256(pin), members=members, c0_aliases=c0_aliases,
                         contract_complete=bool((summary.get("contract_complete") or {}).get(int(h))), branch=branch, role_specs=role_specs)


def pick_comparator(y: np.ndarray, preds: Mapping[str, np.ndarray], order: list[str], tie_atol: float) -> dict[str, Any]:
    """Thanh vien co macro-F1 cao nhat (hoa trong tie_atol => MCC => thu tu panel). Thanh vien thieu lop support bi bo (khong tinh duoc). Tra bang diem day du."""
    table: dict[str, dict[str, Any]] = {}
    for mid in order:
        if mid not in preds:
            continue
        s = M.summarize(y, preds[mid])
        table[mid] = {"macro_f1": s["macro_f1"], "mcc": s["mcc"], "predicted_change_rate": s["predicted_change_rate"], "null_reason": s["null_reason"]}
    ok = [m for m in order if m in table and table[m]["macro_f1"] is not None]
    if not ok:
        return {"comparator": None, "table": table}
    top = max(table[m]["macro_f1"] for m in ok)
    tied = [m for m in ok if top - table[m]["macro_f1"] <= tie_atol]
    tied.sort(key=lambda m: (-table[m]["mcc"], order.index(m)))
    return {"comparator": tied[0], "table": table}
