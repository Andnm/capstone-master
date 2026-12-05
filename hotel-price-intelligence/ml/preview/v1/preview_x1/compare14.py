"""Phan B: thu nghiem chuyen mot cau hinh XGBoost absolute error (khoa tu CV h3: winner_A tren fold TRAIN h3) sang h14, so voi HGB-L1 fixed cua luot official va giu nguyen gia,
cung TRAIN h14, cung hang validation.

Chay SAU phan A va chi khi cong persistence dat (dung hang). Doc them nhan validation h14 (ghi dau moc truoc khi mo); khong doc split test.
Truoc khi cham: nhan, giu nguyen gia, HGB niem phong va XGBoost phai cung dung tap khoa cua receipt, xep cung thu tu.
Cong tai lap: tu du doan HGB niem phong va nhan vua doc phai ra dung tom tat validation trong `h14_report.json`; khong dat thi khong bao so so sanh.
Loi o phan nay khong anh huong quyen xuat bundle HGB.
"""
from __future__ import annotations

import datetime as dt
import json
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pandas as pd

from diag_d1.bundle import export_bundle, verify_reload
from diag_d1.data import DiagData
from diag_d1.replay import ReplayDataError, fit, predict_price, sealed_price
from reg_v4.locks import KEY_COLUMNS, aligned_to, row_key_hash
from training.v3_metrics import EvalSet

from . import pins
from .upstream14 import FixedUpstream

MODELS = ("persistence", "hgb_l1_fixed", pins.XGB_ROLE)
CANDIDATE = pins.XGB_BUNDLE + "_candidate"
STATUSES = ("ok", "reproduction_failed", "error", "not_run")


def check_rows(label: str, frame: pd.DataFrame, n_rows: int, keys_sha256: str) -> str:
    """`frame` phai dung tap khoa da niem phong: khong thieu, khong du, khong trung, khong lech. Tra hash khoa."""
    columns = [c for c in KEY_COLUMNS if c in frame.columns]
    if len(frame) != int(n_rows):
        raise ReplayDataError(f"{label}: {len(frame)} hang, can {n_rows} (thieu hoac du hang)")
    if not columns or frame[columns].astype(str).duplicated().any():
        raise ReplayDataError(f"{label}: khoa hang trung hoac thieu cot khoa")
    got = row_key_hash(frame)
    if got != keys_sha256:
        raise ReplayDataError(f"{label}: tap khoa lech receipt ({got[:16]}… / {keys_sha256[:16]}…)")
    return got


def in_key_order(label: str, frame: pd.DataFrame, keys: pd.DataFrame) -> pd.DataFrame:
    columns = [c for c in KEY_COLUMNS if c in keys.columns]
    out = aligned_to(frame, keys)
    if not out[columns].astype(str).reset_index(drop=True).equals(keys[columns].astype(str).reset_index(drop=True)):
        raise ReplayDataError(f"{label}: khong xep duoc dung thu tu khoa")
    return out


def _mark_read(stage: Path, marker_dir: Path | None, record: Mapping[str, Any], log: Callable[[str], None]) -> None:
    """Dau moc TRUOC khi mo nhan validation: trong thu muc ket qua va (neu co) mot ban ben ngoai, khong ghi de."""
    stamp = dt.datetime.now(dt.timezone.utc)
    payload = (json.dumps({**record, "marked_at": stamp.strftime("%Y-%m-%dT%H:%M:%SZ")}, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    targets = [stage / pins.READ_MARKER]
    if marker_dir is not None:
        targets.append(Path(marker_dir) / f"validation_read_started-{stamp:%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}.json")
    for path in targets:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "xb") as handle:
            handle.write(payload)
    log(f"SAP DOC NHAN VALIDATION h{pins.HORIZON} (phan so sanh); da ghi dau moc: {', '.join(str(p.name) for p in targets)}")


def _eval_set(frame: pd.DataFrame, cfg: Mapping[str, Any]) -> EvalSet:
    return EvalSet(frame, n_boot=int(cfg["bootstrap"]["n"]), seed=int(cfg["bootstrap"]["seed"]), stable_threshold=float(cfg["stable_threshold"]))


def reproduce_official(ev: EvalSet, z_hgb: np.ndarray, official: Mapping[str, Any]) -> dict[str, Any]:
    got = ev.summary(z_hgb)
    diffs = {"n": abs(got["n"] - official["n"]), "n_hotels": abs(got["n_hotels"] - official["n_hotels"])}
    for key in ("mae_vnd", "persistence_mae_vnd"):                                   # sai so tuong doi
        diffs[key] = abs(got[key] - official[key]) / abs(official[key])
    diffs["lift_vnd"] = abs(got["lift_vnd"] - official["lift_vnd"])                    # lift/CI gan 0: sai so tuyet doi
    for i, name in enumerate(("ci95_low", "ci95_high")):
        diffs[name] = abs(got["lift_vnd_ci95_hotel"][i] - official["lift_vnd_ci95_hotel"][i])
    passed = diffs["n"] == 0 and diffs["n_hotels"] == 0 and all(v <= pins.REPRODUCE_TOL for v in diffs.values())
    return {"pass": bool(passed), "tolerance": pins.REPRODUCE_TOL, "differences": {k: float(v) for k, v in diffs.items()},
            "official": dict(official), "recomputed": {k: got[k] for k in pins.OFFICIAL_KEYS}}


def score(ev: EvalSet, z_hgb: np.ndarray, z_xgb: np.ndarray) -> dict[str, Any]:
    zs = {"persistence": np.zeros(len(ev.y)), "hgb_l1_fixed": z_hgb, pins.XGB_ROLE: z_xgb}
    errors = {name: np.abs(ev.price(z) - ev.y) for name, z in zs.items()}
    n = np.ones(len(ev.y))
    gain = errors["hgb_l1_fixed"] - errors[pins.XGB_ROLE]                              # > 0: XGBoost sai it hon
    boot = ev.hotel_sum(gain)[ev.idx].sum(1) / ev.hotel_sum(n)[ev.idx].sum(1)
    per_date = []
    for date in sorted(set(ev.dates)):
        mask = ev.dates == date
        per_date.append({"vn_observation_date": date, "n": int(mask.sum()), **{f"mae_vnd_{name}": float(err[mask].mean()) for name, err in errors.items()}})
    return {"population": {"n_rows": int(len(ev.y)), "n_hotels": ev.nh, "n_dates": len(per_date)},
            "models": {name: ev.summary(z) for name, z in zs.items()},
            "paired": {"mae_diff_vnd_hgb_minus_xgb": float(gain.mean()), "ci95_hotel": [float(np.quantile(boot, 0.025)), float(np.quantile(boot, 0.975))],
                       "xgb_incremental_lift_over_hgb": ev.incr_lift(z_hgb, z_xgb)},
            "per_date": per_date}


def _run(stage: Path, out: dict[str, Any], *, upstream: FixedUpstream, up: Mapping[str, Any], data: DiagData, cfg: Mapping[str, Any], features: Sequence[str],
         keys: pd.DataFrame, x_train: np.ndarray, z_train: np.ndarray, x_val: np.ndarray, current: np.ndarray, marker_dir: Path | None, log: Callable[[str], None]) -> None:
    donor = upstream.xgb_donor(cfg)
    seed = int(cfg["seed"])
    out["donor"] = {k: donor[k] for k in ("model", "family", "kind", "params", "matrix", "provenance")} | {"objective": donor["spec"]["objective"], "seed": seed}
    estimator, seconds = fit(donor, seed, x_train, z_train)
    z_xgb = np.asarray(estimator.predict(x_val), float)
    price_xgb = predict_price(estimator, x_val, current, f"h{pins.HORIZON} {donor['model']}")
    out["fit_seconds"] = seconds
    columns = [c for c in KEY_COLUMNS if c in keys.columns]
    saved = keys[columns].copy().reset_index(drop=True)
    saved["pred_price"] = price_xgb
    (stage / pins.COMPARE_PRED).parent.mkdir(parents=True, exist_ok=True)
    saved.to_parquet(stage / pins.COMPARE_PRED, index=False)

    n_rows, want = int(up["receipt"]["n_rows"]), up["receipt"]["row_keys_sha256"]
    _mark_read(stage, marker_dir, {"horizon": pins.HORIZON, "split": "validation", "purpose": "so sanh h14 (phan B preview_x1)", "n_rows": n_rows, "row_keys_sha256": want}, log)
    labelled = data.validation()                                                       # lan doc nhan validation DUY NHAT cua goi
    sources = {"labels": labelled, pins.PERSISTENCE_ROLE: pd.read_parquet(up["sealed"][pins.PERSISTENCE_ROLE]),
               pins.SEALED_ROLES[0]: pd.read_parquet(up["sealed"][pins.SEALED_ROLES[0]]), pins.XGB_ROLE: pd.read_parquet(stage / pins.COMPARE_PRED)}
    out["alignment"] = {"n_rows": n_rows, "row_keys_sha256": {name: check_rows(name, frame, n_rows, want) for name, frame in sources.items()}}
    frame = in_key_order("labels", labelled, keys)
    if not np.array_equal(frame["current_price"].to_numpy(float), current):
        raise ReplayDataError("gia hien tai cua hang co nhan khac hang dung de du doan")
    ev = _eval_set(frame, cfg)
    sealed = sealed_price(up["sealed"][pins.SEALED_ROLES[0]], keys)
    z_hgb = np.log(sealed / ev.cur)
    out["reproduction"] = reproduce_official(ev, z_hgb, up["official_validation"])
    log(f"tai lap tom tat validation h{pins.HORIZON} cua luot official: {'dat' if out['reproduction']['pass'] else 'TRUOT'}")
    if not out["reproduction"]["pass"]:
        out.update(status="reproduction_failed", reason="khong tai lap duoc so validation official; khong bao so so sanh")
        return
    out["results"] = score(ev, z_hgb, z_xgb)

    folder = stage / f"h{pins.HORIZON}"
    candidate = folder / CANDIDATE
    export_bundle(estimator, pins.XGB_ROLE, donor, list(features), seed, candidate)
    out["reload"] = verify_reload(candidate, pins.XGB_ROLE, x_val, current, price_xgb)
    candidate.rename(folder / (pins.XGB_BUNDLE if out["reload"]["pass"] else pins.XGB_BUNDLE + "_rejected"))
    out.update(status="ok", reason=None)
    paired = out["results"]["paired"]
    mae = {name: out["results"]["models"][name]["mae_vnd"] for name in MODELS}
    log(f"so sanh h{pins.HORIZON} (validation): MAE giu nguyen gia {mae['persistence']:,.0f} · HGB {mae['hgb_l1_fixed']:,.0f} · XGBoost {mae[pins.XGB_ROLE]:,.0f} VND; "
        f"HGB − XGBoost = {paired['mae_diff_vnd_hgb_minus_xgb']:,.0f} [{paired['ci95_hotel'][0]:,.0f}; {paired['ci95_hotel'][1]:,.0f}]")


def run_comparison(stage: Path, *, persistence_gate: Mapping[str, Any], log: Callable[[str], None], **context: Any) -> dict[str, Any]:
    """Tra ban ghi so sanh; khong nem ngoai le ra ngoai (loi duoc ghi lai, phan A giu nguyen)."""
    out: dict[str, Any] = {"status": "not_run", "reason": None, "split": "validation", "donor": None, "alignment": None, "reproduction": None, "results": None, "reload": None,
                           "note": "thu nghiem chuyen mot cau hinh XGBoost khoa tu CV h3 sang h14, cung TRAIN va validation h14 voi HGB-L1 va giu nguyen gia; khong doi vai tro, routing hay che do mac dinh"}
    if not persistence_gate["pass"]:
        out["reason"] = "cong persistence truot: hang validation khong khop tep niem phong"
        return out
    try:
        _run(stage, out, log=log, **context)
    except Exception as exc:  # noqa: BLE001 - phan B khong duoc lam mat bundle cua phan A
        out.update(status="error", reason=f"{type(exc).__name__}: {exc}"[:1000], results=None, reload=None)
        candidate = stage / f"h{pins.HORIZON}" / CANDIDATE
        if candidate.is_dir():                                                        # bo do dang: khong de lai ten "candidate"
            candidate.rename(candidate.with_name(pins.XGB_BUNDLE + "_rejected"))
        log(f"CANH BAO: phan so sanh loi, phan A khong bi anh huong: {out['reason']}")
    return out
