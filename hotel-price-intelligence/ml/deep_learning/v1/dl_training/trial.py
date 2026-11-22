"""Thu nghiem tam CUC BO (protocol muc 10): CPU-only, tap con tat dinh (<=4.096 train + 512 validation primary / horizon, cold_start 25%), 1 epoch x 1 seed x 4 ho x 2 horizon = DUNG 8 fit, capacity S.

Lop ket qua: `trial_only/not_evaluated` (KHONG co C0/C1/C2). Khong dung metric de cat luoi/them kien truc/doi margin: metric chi ghi MO TA va canh bao khong cung phan bo primary that.
Kiem CHUC NANG (overfit tap tieu hon, loss giam) chay tren fixture SYNTHETIC rieng (`run_functionality_check`, 4 fit, ledger rieng) - KHONG bao gio tren hang du lieu that; nhan `synthetic/functionality`.
Dem fit: `FitCounter` bao so loi goi `fit_predict` thuc te; trial that khoi bao `fits_total == fit_calls == 8` (khac => DLFailed). Ho so tai lap: bam ID co thu tu (train/validation), receipt chon mau,
bam vector du bao va bam state tensor tung fit (de GPT replay doc lap doi chieu bit-cho-bit, khong chi MAE/loss/thoi gian).
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Any

import numpy as np
import torch

from . import claims, runtime
from .common import DLFailed, utc_now
from .config import candidate_by_id
from .data import HorizonData, prepare_horizon, subsample_trial
from .features import assemble_static, fit_scaler
from .ids import ids_ordered_sha256
from .models import FAMILIES
from .selftest import _synthetic
from .trainer import DataArrays, fit_predict, price_from_z

EXPECTED_REAL_FITS = 8


class FitCounter:
    """Boc `trainer.fit_predict` (moi noi goi qua module `trial`) de DEM so lan goi thuc te; khong doi hanh vi."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, family: str, capacity_spec: Any, static_dim: int, train: DataArrays, score: DataArrays | None, **kw: Any):
        self.calls.append({"family": family, "epochs": int(kw["epochs"]), "seed": int(kw["seed"]), "n_train": len(train), "loss": kw["loss"]})
        return fit_predict(family, capacity_spec, static_dim, train, score, **kw)


def state_digest(state: dict[str, torch.Tensor]) -> str:
    """SHA-256 cua cac tensor state_dict theo THU TU khoa (ten + dtype + hinh dang + byte)."""
    digest = hashlib.sha256()
    for key in sorted(state):
        t = state[key].detach().to("cpu").contiguous()
        digest.update(key.encode("utf-8") + str(t.dtype).encode() + str(tuple(t.shape)).encode() + t.numpy().tobytes())
    return digest.hexdigest()


def array_digest(a: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(np.asarray(a, dtype=np.float64)).tobytes()).hexdigest()


def _arrays(hd: HorizonData, scaler, idx: np.ndarray, with_z: bool) -> DataArrays:
    w = hd.windows
    return DataArrays(assemble_static(hd.parts, scaler, idx), w.seq[idx], w.mask[idx], w.lengths[idx], w.age[idx], hd.z[idx] if with_z else None)


def _check_deadline(deadline_epoch: float | None, what: str) -> None:
    if deadline_epoch is not None and time.time() > deadline_epoch:
        raise DLFailed(f"vuot han tuyet doi cua luot (tinh tu luc bat dau luot, gom khoi dong + doc du lieu) truoc {what}")


def run_functionality_check(cfg: dict[str, Any], device: torch.device, *, epochs: int = 60) -> dict[str, Any]:
    """Overfit fixture SYNTHETIC (khong dung hang du lieu that): loss cuoi < 0,5 loss dau cho moi ho. Moi lan fit duoc dem va ghi; that bai => `ok False` + status FAILED (khong 'complete')."""
    t = cfg["trial"]
    n = int(t["tiny_overfit_anchors"])
    data = _synthetic(n, 40, seed=11)
    training = {**cfg["training"], "batch_size": n, "dropout": 0.0, "lr": 0.003}
    counter = FitCounter()
    out: dict[str, Any] = {"label": "synthetic/functionality", "data": "synthetic_fixture_not_real_rows", "n_anchors": n, "epochs": epochs, "families": {}, "at_utc": utc_now(), "device": device.type}
    ok_all = True
    t0 = time.perf_counter()
    for family in FAMILIES:
        cand = candidate_by_id(cfg, f"{family}-{t['capacity']}-e{cfg['candidates']['epochs'][0]}")
        res = counter(family, cand["capacity_spec"], data.static.shape[1], data, None, epochs=epochs, seed=int(t["seed"]), training=training, proj=int(cfg["candidates"]["static_projection"]),
                      head_hidden=int(cfg["candidates"]["head_hidden"]), loss="l1_z", device=device)
        first, last = res.train_loss[0], res.train_loss[-1]
        ok = bool(np.isfinite(last) and first > 0 and last < 0.5 * first)
        out["families"][family] = {"loss_first": first, "loss_last": last, "ratio": last / first if first > 0 else None, "ok": ok, "state_digest": state_digest(res.state_dict)}
        ok_all = ok_all and ok
    out.update({"ok": bool(ok_all), "status": "complete" if ok_all else "FAILED_FUNCTIONALITY", "fit_calls": len(counter.calls), "fits_total": len(counter.calls),
                "seconds": time.perf_counter() - t0, "fit_ledger": counter.calls})
    return out


def run_trial(cfg: dict[str, Any], datasets_root: Path | str, device: torch.device, *, watchdog: runtime.Watchdog | None = None, deadline_epoch: float | None = None) -> dict[str, Any]:
    """Trial THAT: dung 8 fit (4 ho x h1,h3) tren tap con tat dinh cua du lieu that (train + validation primary), KHONG doc test. `deadline_epoch` = han TUYET DOI cua ca luot."""
    t = cfg["trial"]
    started = time.monotonic()
    counter = FitCounter()
    report: dict[str, Any] = {"label": "local_trial_real", "class": claims.trial_class(), "device": device.type, "at_utc": utc_now(), "horizons": {},
                              "note": "trial_only/not_evaluated; metric chi mo ta; phan bo cold_start 25% KHONG cung primary that, khong so voi headline HGB day du; khong dung de cat luoi"}
    for horizon in (1, 3):
        _check_deadline(deadline_epoch, f"doc du lieu h{horizon}")
        hd_full = prepare_horizon(cfg, horizon, datasets_root)
        hd = subsample_trial(hd_full, max_train=int(t["max_train_anchors"]), max_val=int(t["max_val_anchors"]), cold_quota=float(t["cold_start_quota"]))
        scaler = fit_scaler(hd.parts, hd.train_idx)
        train, score = _arrays(hd, scaler, hd.train_idx, True), _arrays(hd, scaler, hd.val_idx, False)
        modes = hd.modes
        rec: dict[str, Any] = {"n_train": int(len(hd.train_idx)), "n_validation": int(len(hd.val_idx)), "trial_subsample": hd.audit["trial_subsample"], "static_dim": int(train.static.shape[1]),
                               "windows": hd.audit["windows"], "fits": {},
                               "selection_receipt": {"train_ids_ordered_sha256": ids_ordered_sha256(list(hd.ids[hd.train_idx])), "validation_ids_ordered_sha256": ids_ordered_sha256(list(hd.ids[hd.val_idx])),
                                                     "n_cold_train": int((modes[hd.train_idx] == "cold_start").sum()), "n_cold_validation": int((modes[hd.val_idx] == "cold_start").sum()),
                                                     "scaler_sha256": array_digest(np.concatenate([scaler.mean, scaler.std])), "samples_sha256": hd.samples_sha256}}
        y, cur = hd.y[hd.val_idx], hd.current[hd.val_idx]
        for family in t["families"]:
            _check_deadline(deadline_epoch, f"fit {family}/h{horizon}")
            cand = candidate_by_id(cfg, f"{family}-{t['capacity']}-e{cfg['candidates']['epochs'][0]}")
            t0 = time.perf_counter()
            res = counter(family, cand["capacity_spec"], train.static.shape[1], train, score, epochs=int(t["epochs"]), seed=int(t["seed"]), training=cfg["training"],
                          proj=int(cfg["candidates"]["static_projection"]), head_hidden=int(cfg["candidates"]["head_hidden"]), loss="l1_z", device=device)
            price = price_from_z(cur, res.z_score, label=f"trial/{family}/h{horizon}")
            rec["fits"][family] = {"candidate": cand["id"], "epochs": int(t["epochs"]), "seed": int(t["seed"]), "n_params": res.n_params, "seconds": time.perf_counter() - t0,
                                   "train_loss": res.train_loss, "prediction_sha256": array_digest(price), "state_digest": state_digest(res.state_dict),
                                   "descriptive_mae_vnd": float(np.abs(price - y).mean()), "descriptive_mae_persistence": float(np.abs(cur - y).mean()),
                                   "prices_finite_positive": bool(np.isfinite(price).all() and (price > 0).all())}
            if watchdog is not None and watchdog.violation:
                raise DLFailed(f"watchdog: {watchdog.violation}")
        report["horizons"][str(horizon)] = rec
    report["fit_ledger"] = counter.calls
    report["fit_calls"] = len(counter.calls)
    report["fits_total"] = int(sum(len(r["fits"]) for r in report["horizons"].values()))
    if report["fit_calls"] != EXPECTED_REAL_FITS or report["fits_total"] != EXPECTED_REAL_FITS:
        raise DLFailed(f"trial that phai co DUNG {EXPECTED_REAL_FITS} fit: goi {report['fit_calls']}, bao {report['fits_total']}")
    report["elapsed_seconds"] = time.monotonic() - started
    report["peak_rss"] = int(watchdog.peak_rss) if watchdog is not None else None
    report["status"] = "complete"
    return report
