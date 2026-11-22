"""Pipeline MOT horizon (protocol muc 7-9): CV 3 seed -> chon finalist/nominee (OOF) -> refit 3 seed -> reload-parity -> cham validation -> EVAL_LOCK -> (test, Colab) -> bao cao.

Don vi fit resume duoc (artifact.UnitStore): identity gom config/dataset/lineage/ID fit-score THEO THU TU/ma/moi truong/seed/candidate; chi dung don vi day du + khop. Tran mem: thoi gian chay + tong giay fit
(ke ca don vi tai dung) + moi fit vuot tran => INCOMPLETE; khong lay interim best. Khong early stopping; ensemble = trung binh GIA ba seed. Validation KHONG tham gia chon; test chi sau EVAL_LOCK da xac minh
(noi dung/bam checkpoint+preprocess/fingerprint baseline). Test dung preprocess DA LUU (khong tinh lai scaler).
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd
import torch

from . import baseline as bl
from . import claims, evallock, metrics, reader, selection
from .artifact import PREPROCESS_FILE, WEIGHTS_FILE, UnitStore, load_weights, model_shapes, validate_preprocess
from .common import DLFailed, DLInvalid, atomic_write_json, sha256_file, sha256_json
from .config import candidate_by_id, candidate_table, horizon_pin
from .data import HorizonData
from .features import BASE_FEATURES, StaticParts, StaticScaler, assemble_static, build_static_parts, fit_scaler, vocab
from .ids import ids_ordered_sha256, ids_sha256, row_ids
from .models import build_model, n_parameters
from .sequences import build_windows
from .trainer import DataArrays, fit_predict, predict_z, price_from_z
from .upstream.cv import PurgedExpandingWindowSplit

S_HIST_SOURCES = frozenset({"price_lag_1", "price_lag_3", "price_lag_7", "price_lag_14", "price_rolling_mean_7", "price_rolling_mean_14", "price_rolling_std_7", "price_min_trailing_14",
                            "price_max_trailing_14", "price_velocity", "price_vs_own_mean_30", "days_since_last_price_change", "history_observation_count", "history_span_days",
                            "inference_mode", "r_mean14", "r_max14", "r_min14", "log_current", "cv7", "abs_velocity"})


class IncompleteRun(DLFailed):
    """Lop loi => run o trang thai INCOMPLETE (khong phai TECH_FAIL): vuot tran mem, commit test hong."""


class BudgetExceeded(IncompleteRun):
    pass


class CommittedTestInvalid(IncompleteRun):
    """`test_scored` da ghi nhung artifact commit thieu/sai: KHONG cham lai, KHONG sua lock; run INCOMPLETE."""


@dataclass
class Budget:
    """Tran mem (soft cap): thoi gian chay (dong ho `clock`, thay duoc de test) + tong giay fit (ke ca don vi tai dung). `check(where)` duoc goi SAU MOI fit moi, sau reuse, sau refit/reload/metrics,
    truoc EVAL_LOCK/test/COMPLETE: vuot => BudgetExceeded (INCOMPLETE), KHONG cap complete sau khi da biet vuot, khong mo test neu chua mo (GPT 10 C2). Khong giet kernel dang chay (soft)."""
    horizon_seconds: float
    fit_seconds: float
    clock: Callable[[], float] = time.monotonic
    t0: float = 0.0
    over_fit: list[dict[str, Any]] = field(default_factory=list)
    fits_run: int = 0
    fits_reused: int = 0
    cumulative_fit_seconds: float = 0.0

    def __post_init__(self) -> None:
        self.t0 = float(self.clock())

    def elapsed(self) -> float:
        return float(self.clock()) - self.t0

    def check(self, where: str = "") -> None:
        elapsed = self.elapsed()
        if elapsed > self.horizon_seconds or self.cumulative_fit_seconds > self.horizon_seconds:
            raise BudgetExceeded(f"vuot tran mem {self.horizon_seconds}s cho horizon{' (' + where + ')' if where else ''}: thoi gian chay {elapsed:.3f}s, tong giay fit "
                                 f"{self.cumulative_fit_seconds:.3f}s (INCOMPLETE, khong lay interim best)")

    def _account(self, label: str, seconds: float, reused: bool) -> None:
        self.cumulative_fit_seconds += float(seconds)
        if seconds > self.fit_seconds:
            self.over_fit.append({"unit": label, "seconds": float(seconds), "reused": reused})

    def record(self, label: str, seconds: float) -> None:
        self.fits_run += 1
        self._account(label, seconds, False)
        self.check(f"sau fit {label}")

    def record_reused(self, label: str, seconds: float) -> None:
        """Don vi tai dung van tinh vao tran (giay da chay luc truoc): resume khong 'khoi' INCOMPLETE."""
        self.fits_reused += 1
        self._account(label, seconds, True)


def hist_drop_mask(names: list[str]) -> np.ndarray:
    """True = GIU cot; False = cot thuoc S_hist (A1)."""
    return np.array([n.replace("__missing", "").split("=")[0] not in S_HIST_SOURCES for n in names], dtype=bool)


def _arrays(hd: HorizonData, scaler: StaticScaler, idx: np.ndarray, keep: np.ndarray | None, with_z: bool) -> DataArrays:
    static = assemble_static(hd.parts, scaler, idx)
    if keep is not None:
        static = static[:, keep]
    w = hd.windows
    return DataArrays(static, w.seq[idx], w.mask[idx], w.lengths[idx], w.age[idx], hd.z[idx] if with_z else None)


@dataclass
class FoldSpec:
    fold: int
    fit_idx: np.ndarray
    score_idx: np.ndarray
    primary: np.ndarray            # bool theo score_idx: hotel co trong phan fit cua chinh fold


def fold_plan(hd: HorizonData, cfg: dict[str, Any]) -> list[FoldSpec]:
    cv = horizon_pin(cfg, hd.horizon)["cv"]
    splitter = PurgedExpandingWindowSplit(cv["n_splits"], cv["gap_days"], cv["min_train_days"])
    dates = pd.Series(hd.obs_date[hd.train_idx])
    out = []
    for k, (fit, score) in enumerate(splitter.split(dates)):
        fit_idx, score_idx = hd.train_idx[fit], hd.train_idx[score]
        gap = (pd.Timestamp(hd.obs_date[score_idx].min()) - pd.Timestamp(hd.obs_date[fit_idx].max())).days      # purge strict: max(obs_fit) + h < min(obs_score)
        if not gap > hd.horizon:
            raise DLInvalid(f"purge khong nghiem ngat o fold {k}: khoang {gap} ngay <= h={hd.horizon}")
        primary = np.isin(hd.hotels[score_idx], np.unique(hd.hotels[fit_idx]))
        out.append(FoldSpec(k, fit_idx, score_idx, primary))
    return out


def unit_identity(cfg: dict[str, Any], hd: HorizonData, label: str, cand: dict[str, Any], kind: str, fold: int | str, seed: int, loss: str, fit_idx: np.ndarray,
                  score_idx: np.ndarray, drop: bool, code_sha: str, env_fp: str) -> dict[str, Any]:
    keep = hist_drop_mask(hd.parts.names) if drop else None
    return {"protocol": cfg["protocol"]["id"], "config_sha256": cfg["config_sha256"], "horizon": hd.horizon, "label": label, "candidate": cand["id"], "capacity_spec": cand["capacity_spec"],
            "epochs": cand["epochs"], "kind": kind, "fold": fold, "seed": int(seed), "loss": loss, "drop_history_derived": bool(drop), "samples_sha256": hd.samples_sha256,
            "lineage_sha256": hd.lineage["sha256"], "fit_ids_ordered_sha256": ids_ordered_sha256(list(hd.ids[fit_idx])), "score_ids_ordered_sha256": ids_ordered_sha256(list(hd.ids[score_idx])),
            "n_fit": int(len(fit_idx)), "n_score": int(len(score_idx)), "static_dim": int(keep.sum()) if keep is not None else len(hd.parts.names), "code_sha256": code_sha, "env_fingerprint": env_fp}


def make_preprocess(hd: HorizonData, scaler: StaticScaler, fit_idx: np.ndarray, keep: np.ndarray | None) -> dict[str, Any]:
    v = vocab(hd.parts.ratio_block)
    return {"static_dim": int(keep.sum()) if keep is not None else len(hd.parts.names), "scaler": scaler.to_json(), "names": list(hd.parts.names),
            "keep_mask": None if keep is None else [bool(k) for k in keep], "lineage_sha256": hd.lineage["sha256"], "ratio_block": bool(hd.parts.ratio_block), "category_domains": v["category_domains"],
            "vocab_sha256": v["sha256"], "fit_ids_ordered_sha256": ids_ordered_sha256(list(hd.ids[fit_idx])), "n_fit": int(len(fit_idx))}


def fit_unit(hd: HorizonData, cfg: dict[str, Any], cand: dict[str, Any], *, kind: str, fold: int | str, seed: int, fit_idx: np.ndarray, score_idx: np.ndarray, store: UnitStore,
             device: torch.device, budget: Budget, code_sha: str, env_fp: str, loss: str = "l1_z", drop: bool = False, label: str | None = None, reuse: bool = True) -> tuple[np.ndarray, bool]:
    """Mot don vi fit: tra (gia du bao cho `score_idx` dung THU TU, da_dung_lai). Resume theo identity + bam + semantic day du."""
    label = label or cand["id"]
    identity = unit_identity(cfg, hd, label, cand, kind, fold, seed, loss, fit_idx, score_idx, drop, code_sha, env_fp)
    if reuse:
        cached = store.read_valid(hd.horizon, label, fold, seed, identity)
        if cached is not None:
            budget.record_reused(f"{label}/{fold}/seed{seed}", cached["seconds"])
            budget.check()
            return np.asarray(cached["pred_price"], float), True
    budget.check()
    scaler = fit_scaler(hd.parts, fit_idx)
    keep = hist_drop_mask(hd.parts.names) if drop else None
    train = _arrays(hd, scaler, fit_idx, keep, True)
    score = _arrays(hd, scaler, score_idx, keep, False)
    attempt = store.next_attempt(hd.horizon, label, fold, seed)
    store.log_attempt(hd.horizon, label, fold, seed, "started", {"attempt": attempt})
    try:
        res = fit_predict(cand["family"], cand["capacity_spec"], train.static.shape[1], train, score, epochs=cand["epochs"], seed=seed, training=cfg["training"],
                          proj=int(cfg["candidates"]["static_projection"]), head_hidden=int(cfg["candidates"]["head_hidden"]), loss=loss, device=device)
        price = price_from_z(hd.current[score_idx], res.z_score, label=f"{label}/{fold}/seed{seed}")
    except BaseException as exc:
        store.log_attempt(hd.horizon, label, fold, seed, "failed", {"attempt": attempt, "error": f"{type(exc).__name__}: {exc}"})
        raise
    store.write(hd.horizon, label, fold, seed, identity=identity, pred_price=price, state_dict=res.state_dict, preprocess=make_preprocess(hd, scaler, fit_idx, keep),
                metrics={"train_loss": res.train_loss, "n_params": res.n_params, "final_lr": res.final_lr, "static_dim": int(train.static.shape[1])}, seconds=res.seconds, attempt=attempt)
    store.log_attempt(hd.horizon, label, fold, seed, "complete", {"attempt": attempt, "seconds": res.seconds})
    budget.record(f"{label}/{fold}/seed{seed}", res.seconds)
    return price, False


def run_cv(hd: HorizonData, cfg: dict[str, Any], store: UnitStore, device: torch.device, budget: Budget, code_sha: str, env_fp: str, *, candidates: list[dict[str, Any]] | None = None,
           seeds: list[int] | None = None) -> tuple[list[FoldSpec], dict[str, dict[int, dict[int, np.ndarray]]]]:
    folds = fold_plan(hd, cfg)
    candidates = candidates or candidate_table(cfg)
    seeds = seeds or list(cfg["seeds"])
    oof: dict[str, dict[int, dict[int, np.ndarray]]] = {}
    for cand in candidates:
        for seed in seeds:
            for fs in folds:
                price, _ = fit_unit(hd, cfg, cand, kind="cv", fold=fs.fold, seed=seed, fit_idx=fs.fit_idx, score_idx=fs.score_idx, store=store, device=device, budget=budget, code_sha=code_sha,
                                    env_fp=env_fp)
                oof.setdefault(cand["id"], {}).setdefault(seed, {})[fs.fold] = price
    return folds, oof


def score_oof(hd: HorizonData, cfg: dict[str, Any], folds: list[FoldSpec], oof: dict[str, dict[int, dict[int, np.ndarray]]], candidates: list[dict[str, Any]],
              static_dim: int) -> dict[str, Any]:
    """Diem OOF: ensemble GIA ba seed, MAE gop (tong/dem) tren ID chung fold-local primary. Tra {scores, persistence_mae, ids_sha256, n}."""
    seeds = sorted(next(iter(oof.values())).keys())
    cur_all, y_all = hd.current, hd.y
    pers_err = np.concatenate([np.abs(cur_all[f.score_idx][f.primary] - y_all[f.score_idx][f.primary]) for f in folds])
    ids = np.concatenate([hd.ids[f.score_idx][f.primary] for f in folds])
    n = int(pers_err.size)
    scores = []
    for cand in candidates:
        err, err_log = [], []
        per_fold = {}
        for f in folds:
            ens = np.mean([oof[cand["id"]][s][f.fold] for s in seeds], axis=0)
            e = np.abs(ens[f.primary] - y_all[f.score_idx][f.primary])
            err.append(e)
            err_log.append(np.abs(np.log(ens[f.primary]) - np.log(y_all[f.score_idx][f.primary])))
            per_fold[str(f.fold)] = {"n": int(f.primary.sum()), "mae": float(e.mean())}
        e_all = np.concatenate(err)
        n_params = n_parameters(build_model(cand["family"], cand["capacity_spec"], static_dim, dropout=float(cfg["training"]["dropout"]), proj=int(cfg["candidates"]["static_projection"]),
                                           head_hidden=int(cfg["candidates"]["head_hidden"])))
        scores.append({"id": cand["id"], "family": cand["family"], "order": cand["order"], "n_params": n_params, "mae": float(e_all.sum() / n), "mae_log": float(np.concatenate(err_log).sum() / n),
                       "n": n, "per_fold": per_fold})
    return {"scores": scores, "persistence_mae": float(pers_err.sum() / n), "ids_sha256": ids_sha256(list(ids)), "n": n}


def choose(cfg: dict[str, Any], oof_scores: dict[str, Any]) -> dict[str, Any]:
    tie = float(cfg["selection"]["tie_atol"])
    finalists = selection.family_finalists(oof_scores["scores"], oof_scores["persistence_mae"], tie)
    nom = selection.nominee(finalists, oof_scores["scores"], oof_scores["persistence_mae"], tie)
    seq = selection.nominee(finalists, oof_scores["scores"], oof_scores["persistence_mae"], tie, families=selection.SEQUENCE_FAMILIES)
    return {"finalists": finalists, "nominee": nom, "sequence_nominee": seq}


def refit_models(hd: HorizonData, cfg: dict[str, Any], store: UnitStore, device: torch.device, budget: Budget, code_sha: str, env_fp: str, chosen: dict[str, Any],
                 seeds: list[int] | None = None) -> dict[str, dict[str, Any]]:
    """4 finalist + mlp_l2 (control tren finalist mlp_static) + A1 (sequence_nominee, bo S_hist): moi cai 3 seed, fit tren toan bo train, du bao toan bo validation."""
    seeds = seeds or list(cfg["seeds"])
    models: dict[str, dict[str, Any]] = {}

    def run(name: str, cand: dict[str, Any], loss: str, drop: bool, kind: str) -> None:
        prices, ckpts = {}, {}
        for seed in seeds:
            price, _ = fit_unit(hd, cfg, cand, kind="full", fold="full", seed=seed, fit_idx=hd.train_idx, score_idx=hd.val_idx, store=store, device=device, budget=budget, code_sha=code_sha,
                                env_fp=env_fp, loss=loss, drop=drop, label=name)
            prices[seed] = price
            base_rel = f"units/h{hd.horizon}/{name}/full/seed{seed}"
            ckpts[f"{base_rel}/{WEIGHTS_FILE}"] = store.file_sha(hd.horizon, name, "full", seed, WEIGHTS_FILE)
            ckpts[f"{base_rel}/{PREPROCESS_FILE}"] = store.file_sha(hd.horizon, name, "full", seed, PREPROCESS_FILE)
        models[name] = {"kind": kind, "candidate": cand["id"], "loss": loss, "drop_history_derived": drop, "prices": prices, "checkpoints": ckpts}

    for family, f in chosen["finalists"].items():
        run(f["candidate"], candidate_by_id(cfg, f["candidate"]), "l1_z", False, "nn_finalist")
    mlp_c = candidate_by_id(cfg, chosen["finalists"]["mlp_static"]["candidate"])
    run("mlp_l2", mlp_c, "mse_z", False, "control_l2")
    run("a1_drop_history_derived", candidate_by_id(cfg, chosen["sequence_nominee"]["candidate"]), "l1_z", True, "ablation_a1")
    return models


def ensemble_price(prices: dict[int, np.ndarray]) -> np.ndarray:
    """Trung binh so hoc cua GIA du bao cac seed (khong exp(mean z))."""
    return np.mean([prices[s] for s in sorted(prices)], axis=0)


def parts_slice(parts: StaticParts, idx: np.ndarray) -> StaticParts:
    return StaticParts(parts.fixed[idx], parts.values[idx], parts.flags[idx], list(parts.names), list(parts.value_names), parts.ratio_block, dict(parts.diagnostics))


def _load_stored_preprocess(run_dir: Path, rel: str, expected_sha: str, hd: HorizonData) -> dict[str, Any]:
    p = Path(run_dir) / rel
    if sha256_file(p) != expected_sha:
        raise DLInvalid(f"preprocess bam khong khop: {rel}")
    pre = json.loads(p.read_text(encoding="utf-8"))
    return validate_preprocess(pre, expected_names=hd.parts.names, expected_lineage_sha=hd.lineage["sha256"])


def _predict_from_stored(hd: HorizonData, cfg: dict[str, Any], run_dir: Path, name: str, spec: dict[str, Any], parts: StaticParts, windows, current: np.ndarray, device: torch.device,
                         seeds: list[int]) -> dict[int, np.ndarray]:
    """Du bao CHI tu artifact DA LUU: preprocess.json (scaler/keep-mask) + weights.pt (bam ghim trong lock), khong tinh lai scaler."""
    cand = candidate_by_id(cfg, spec["candidate"])
    out: dict[int, np.ndarray] = {}
    scaler_ref = None
    for seed in seeds:
        base_rel = f"units/h{hd.horizon}/{name}/full/seed{seed}"
        pre = _load_stored_preprocess(run_dir, f"{base_rel}/{PREPROCESS_FILE}", spec["checkpoints"][f"{base_rel}/{PREPROCESS_FILE}"], hd)
        if scaler_ref is None:
            scaler_ref = sha256_json(pre["scaler"])
        elif sha256_json(pre["scaler"]) != scaler_ref:
            raise DLInvalid(f"{name}: scaler khac nhau giua cac seed (cung tap fit phai cung scaler)")
        scaler = StaticScaler.from_json(pre["scaler"])
        keep = np.array(pre["keep_mask"], dtype=bool) if pre["keep_mask"] is not None else None
        static = assemble_static(parts, scaler)
        if keep is not None:
            static = static[:, keep]
        if static.shape[1] != int(pre["static_dim"]):
            raise DLInvalid(f"{name}: static_dim luu {pre['static_dim']} != ma tran {static.shape[1]}")
        data = DataArrays(static, windows.seq, windows.mask, windows.lengths, windows.age, None)
        model = build_model(cand["family"], cand["capacity_spec"], static.shape[1], dropout=float(cfg["training"]["dropout"]), proj=int(cfg["candidates"]["static_projection"]),
                            head_hidden=int(cfg["candidates"]["head_hidden"]))
        state = load_weights(Path(run_dir) / f"{base_rel}/{WEIGHTS_FILE}", spec["checkpoints"][f"{base_rel}/{WEIGHTS_FILE}"], expected_shapes=model_shapes(model),
                             expected_n_params=n_parameters(model))
        model.load_state_dict(state)
        model.to(device)
        out[seed] = price_from_z(current, predict_z(model, data, device), label=f"stored/{name}/seed{seed}")
    return out


def verify_reload_parity(hd: HorizonData, cfg: dict[str, Any], run_dir: Path | str, models: dict[str, dict[str, Any]], device: torch.device) -> dict[str, Any]:
    """TRUOC lock: du bao lai validation CHI tu weights + preprocess DA LUU (bam kiem) va so voi du bao luc fit. Cung device/runtime/batch/thu tu/scaler/weights/eval() => PHAI bang NHAU TUYET DOI
    (`np.array_equal`, protocol §11a); khac => DLFailed (TECH_FAIL). max_abs/max_rel chi la chan doan, KHONG cuu FAIL bang dung sai (GPT 10 C3)."""
    out: dict[str, Any] = {}
    for name, m in models.items():
        stored = _predict_from_stored(hd, cfg, Path(run_dir), name, m, parts_slice(hd.parts, hd.val_idx), hd.windows.take(hd.val_idx), hd.current[hd.val_idx], device, sorted(m["prices"]))
        out[name] = {}
        for seed, price in stored.items():
            ref = m["prices"][seed]
            diff = np.abs(price - ref)
            rec = {"bit_equal": bool(np.array_equal(price, ref)), "max_abs_diff": float(diff.max()) if len(ref) else 0.0,
                   "max_rel_diff": float((diff / np.abs(ref)).max()) if len(ref) else 0.0, "n": int(len(ref))}
            if not rec["bit_equal"]:
                raise DLFailed(f"reload-parity that bai {name}/seed{seed}: khong bang nhau tuyet doi (max_abs {rec['max_abs_diff']}, max_rel {rec['max_rel_diff']}); khong co dung sai")
            out[name][str(seed)] = rec
    return out


def evaluate_models(cfg: dict[str, Any], *, ids: np.ndarray, dates: np.ndarray, hotels: np.ndarray, modes: np.ndarray, cur: np.ndarray, y: np.ndarray, base: dict[str, np.ndarray],
                    prices: dict[str, dict[int, np.ndarray]], meta: dict[str, dict[str, Any]], chosen: dict[str, Any]) -> tuple[dict[str, Any], pd.DataFrame]:
    """Danh gia CHUNG cho validation va test (cung schema): baseline, ensemble + tung seed (mean/std/range), paired vs HGB/persistence, lift CI, FCR delta pp, per-day, 5 chan doan.
    Tra (khoi bao cao, bang danh gia theo hang). Moi mang da chi gom hang primary, cung thu tu `ids`."""
    bs = cfg["evaluation"]["bootstrap"]
    kw = dict(draws=bs["draws"], seed=bs["seed"], level=bs["ci_level"], percentile_method=bs["percentile_method"])
    pers, hgb, hgb_r = base["persistence"], base["hgb_pure"], base["hgb_routed"]
    err_pers, err_hgb = np.abs(pers - y), np.abs(hgb - y)
    block: dict[str, Any] = {"n_primary": int(len(ids)), "ids_sha256": ids_sha256(list(ids)), "ids_ordered_sha256": ids_ordered_sha256(list(ids)), "baselines": {
        "persistence": metrics.summary_metrics(pers, y, cur, hotels, modes, pred_persistence=pers),
        "hgb_pure": metrics.summary_metrics(hgb, y, cur, hotels, modes, pred_persistence=pers),
        "hgb_routed": metrics.summary_metrics(hgb_r, y, cur, hotels, modes, pred_persistence=pers)}, "models": {}}
    block["baselines"]["hgb_pure"]["per_day"] = metrics.per_day_table(dates, hgb, y, pers)
    table = pd.DataFrame({"id": ids, "date": dates, "hotel_id": hotels, "mode": modes, "current": cur, "y": y, "pred_persistence": pers, "pred_hgb_pure": hgb, "pred_hgb_routed": hgb_r})
    ens: dict[str, np.ndarray] = {}
    fcr_pers, fcr_hgb = block["baselines"]["persistence"]["fcr"], block["baselines"]["hgb_pure"]["fcr"]
    for name, per_seed in prices.items():
        e = ensemble_price(per_seed)
        ens[name] = e
        seed_mae = {int(s): metrics.mae(p, y) for s, p in per_seed.items()}
        summ = metrics.summary_metrics(e, y, cur, hotels, modes, pred_persistence=pers)
        block["models"][name] = {"kind": meta[name]["kind"], "candidate": meta[name]["candidate"], "loss": meta[name]["loss"], "ensemble": summ, "per_seed_mae": {str(s): v for s, v in seed_mae.items()},
                                 "per_seed_stats": metrics.seed_stats(seed_mae), "vs_hgb": metrics.paired_delta_ci(err_hgb, np.abs(e - y), hotels, **kw),
                                 "vs_persistence": metrics.paired_delta_ci(err_pers, np.abs(e - y), hotels, **kw), "lift_ci": metrics.lift_ci(err_pers, np.abs(e - y), hotels, **kw),
                                 "fcr_delta_pp_vs_persistence": metrics.fcr_delta_pp(summ["fcr"], fcr_pers), "fcr_delta_pp_vs_hgb_pure": metrics.fcr_delta_pp(summ["fcr"], fcr_hgb),
                                 "per_day": metrics.per_day_table(dates, e, y, pers)}
        table[f"ens::{name}"] = e
        for s in sorted(per_seed):
            table[f"seed{s}::{name}"] = per_seed[s]
    seq_name, flat_name, static_name = chosen["sequence_nominee"]["candidate"], chosen["finalists"]["mlp_flat"]["candidate"], chosen["finalists"]["mlp_static"]["candidate"]

    def contrast(ref: str, cand: str) -> dict[str, Any]:
        return metrics.paired_delta_ci(np.abs(ens[ref] - y), np.abs(ens[cand] - y), hotels, **kw)

    block["diagnostics"] = {"note": "chan doan mo ta co da so sanh; khong cong; delta = MAE_ref - MAE_cand (duong = cand tot hon)",
                            "sequence_best_vs_mlp_flat": {"ref": flat_name, "cand": seq_name, "delta": contrast(flat_name, seq_name)},
                            "mlp_flat_vs_mlp_static": {"ref": static_name, "cand": flat_name, "delta": contrast(static_name, flat_name)},
                            "mlp_l2_vs_mlp_static_l1": {"ref": "mlp_l2", "cand": static_name, "delta": contrast("mlp_l2", static_name)},
                            "a1_vs_sequence_nominee": {"ref": "a1_drop_history_derived", "cand": seq_name, "delta": contrast("a1_drop_history_derived", seq_name)},
                            "family_finalists_vs_hgb": {fam: block["models"][f["candidate"]]["vs_hgb"] for fam, f in chosen["finalists"].items()}}
    return block, table


def evaluate_validation(hd: HorizonData, cfg: dict[str, Any], chosen: dict[str, Any], models: dict[str, dict[str, Any]], base: pd.DataFrame, *, run_ok: bool = True
                        ) -> tuple[dict[str, Any], pd.DataFrame]:
    """Cham validation primary. `base` da ghep 1-1 voi hang primary (cung thu tu). Cong claim chi cho nominee toan cuc."""
    prim = hd.seen[hd.val_idx]
    if len(base) != int(prim.sum()):
        raise DLInvalid(f"baseline {len(base)} hang != so anchor primary {int(prim.sum())} (frozen chi phu hotel da thay)")
    vp = hd.val_idx[prim]
    basearr = {"persistence": base["pred_persistence"].to_numpy(float), "hgb_pure": base["pred_hgb_pure"].to_numpy(float), "hgb_routed": base["pred_hgb_routed"].to_numpy(float)}
    if not np.array_equal(basearr["persistence"], hd.current[vp]):
        raise DLInvalid("pred_persistence cua baseline khong bang current_price")
    prices = {name: {int(s): p[prim] for s, p in m["prices"].items()} for name, m in models.items()}
    meta = {name: {k: m[k] for k in ("kind", "candidate", "loss")} for name, m in models.items()}
    block, table = evaluate_models(cfg, ids=hd.ids[vp], dates=hd.obs_date[vp], hotels=hd.hotels[vp], modes=hd.modes[vp], cur=hd.current[vp], y=hd.y[vp], base=basearr, prices=prices, meta=meta,
                                   chosen=chosen)
    add_validation_claim(cfg, block, chosen, run_ok=run_ok)
    return block, table


def add_validation_claim(cfg: dict[str, Any], block: dict[str, Any], chosen: dict[str, Any], *, run_ok: bool = True) -> None:
    """Cong claim validation cho nominee toan cuc (them `claim_validation` vao khoi). Dung chung voi `analysis` (tinh lai tu bang, khong fit)."""
    nominee_name = chosen["nominee"]["candidate"]
    nm = block["models"][nominee_name]
    ev = cfg["evaluation"]
    gate = claims.validation_gate(mae_nn=nm["ensemble"]["mae_vnd"], mae_hgb=block["baselines"]["hgb_pure"]["mae_vnd"], mae_pers=block["baselines"]["persistence"]["mae_vnd"],
                                  delta_pers_ci=nm["vs_persistence"], delta_hgb_ci=nm["vs_hgb"], seed_maes=list(nm["per_seed_mae"].values()), run_ok=run_ok, margin=float(ev["margin_vs_hgb"]),
                                  expected_n_seeds=len(cfg["seeds"]))
    block["claim_validation"] = {"nominee": nominee_name, "gate": gate, "class": claims.classify_validation(tech_status="ok" if run_ok else "TECH_FAIL", gate=gate)}


def add_test_claim(test_block: dict[str, Any], validation_report: dict[str, Any], chosen: dict[str, Any]) -> None:
    """Claim cuoi sau test (them `claim_final`): lop validation + diem uoc luong test cua delta vs HGB cua nominee toan cuc."""
    nominee_name = chosen["nominee"]["candidate"]
    final = claims.finalize_after_test(validation_report["claim_validation"]["class"], test_block["models"][nominee_name]["vs_hgb"]["observed"])
    test_block["claim_final"] = {"nominee": nominee_name, "class": final}


def registered_models(chosen: dict[str, Any], models: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    reg: dict[str, dict[str, Any]] = {}
    for name, m in models.items():
        reg[name] = {"kind": m["kind"], "candidate": m["candidate"], "loss": m["loss"], "drop_history_derived": m["drop_history_derived"], "checkpoints": dict(m["checkpoints"])}
    reg["nn_nominee"] = {"kind": "alias", "alias_of": chosen["nominee"]["candidate"]}
    reg["sequence_nominee"] = {"kind": "alias", "alias_of": chosen["sequence_nominee"]["candidate"]}
    for b in ("persistence", "hgb_pure", "hgb_routed"):
        reg[b] = {"kind": "baseline"}
    return reg


def write_eval_lock(run_dir: Path | str, hd: HorizonData, cfg: dict[str, Any], chosen: dict[str, Any], models: dict[str, dict[str, Any]], val_ids_sha: str, baseline_fp: dict[str, Any],
                    *, complete: bool) -> str:
    return evallock.write_lock_idempotent(Path(run_dir) / evallock.LOCK_NAME, horizon=hd.horizon, config_sha256=cfg["config_sha256"], samples_sha256=hd.samples_sha256,
                                          registered_models=registered_models(chosen, models), validation_ids_sha256=val_ids_sha, validation_complete=complete,
                                          extra={"nominee": chosen["nominee"]["candidate"], "sequence_nominee": chosen["sequence_nominee"]["candidate"], "baseline_snapshot": baseline_fp,
                                                 "frozen": horizon_pin(cfg, hd.horizon)["frozen"]})


def test_artifact_paths(run_dir: Path | str, h: int) -> dict[str, Path]:
    d = Path(run_dir)
    return {"table": d / f"h{h}_evaluation_test.parquet", "block": d / f"h{h}_test_block.json", "receipt": d / f"h{h}_test_receipt.json"}


def _commit_table(path: Path, table: pd.DataFrame) -> str:
    tmp = path.with_name(path.name + ".tmp")
    table.to_parquet(tmp, index=False)
    os.replace(tmp, path)
    return sha256_file(path)


def _commit_block(path: Path, block: dict[str, Any]) -> str:
    return atomic_write_json(path, block)


def _commit_receipt(path: Path, receipt: dict[str, Any]) -> str:
    return atomic_write_json(path, receipt)


def _commit_exposure(lock_path: Path, h: int, detail: dict[str, Any]) -> None:
    evallock.record_exposure(lock_path, "test_scored", h, detail)


def _lock_checkpoint_digest(lock_body: dict[str, Any]) -> str:
    return sha256_json({name: spec.get("checkpoints") for name, spec in sorted(lock_body["registered_models"].items()) if spec.get("checkpoints")})


def build_test_receipt(*, h: int, cfg: dict[str, Any], samples_sha256: str, lock_body: dict[str, Any], table_sha: str, block_sha: str, block: dict[str, Any]) -> dict[str, Any]:
    """Receipt cua commit test (khong co thoi gian: lan chay lai sau su co cho ket qua GIONG HET): rang buoc config/dataset/lock/baseline/checkpoint/ID/model/seed + bam bang va khoi."""
    nn = sorted(n for n, s in lock_body["registered_models"].items() if s["kind"] not in ("alias", "baseline"))
    return {"schema": 1, "horizon": int(h), "config_sha256": cfg["config_sha256"], "samples_sha256": samples_sha256, "lock_sha256": lock_body["lock_sha256"],
            "baseline_fingerprint": lock_body["extra"]["baseline_snapshot"], "checkpoints_sha256": _lock_checkpoint_digest(lock_body), "models": nn, "seeds": [int(s) for s in cfg["seeds"]],
            "table_sha256": table_sha, "block_sha256": block_sha, "ids_ordered_sha256": block["ids_ordered_sha256"], "n_primary": int(block["n_primary"]), "n_anchors": int(block["n_anchors"])}


def finalize_scored_test(hd: HorizonData, cfg: dict[str, Any], run_dir: Path | str, snapshot_dir: Path | str, validation_report: dict[str, Any], chosen: dict[str, Any]
                         ) -> tuple[dict[str, Any], pd.DataFrame]:
    """`test_scored` DA ghi (lan truoc co the chet sau commit): hoan tat TU artifact da commit. **0 doc raw test, 0 fit**, khong chon mo hinh khac. Receipt/bang/khoi thieu hoac sai bam =>
    CommittedTestInvalid (INCOMPLETE): khong cham lai, khong sua lock."""
    run_dir = Path(run_dir)
    h = hd.horizon
    paths = test_artifact_paths(run_dir, h)
    lock = evallock.verify_lock(run_dir / evallock.LOCK_NAME, horizon=h, config_sha256=cfg["config_sha256"], samples_sha256=hd.samples_sha256, baseline_dir=snapshot_dir,
                                baseline_fingerprint_fn=bl.snapshot_fingerprint, allow_scored=True)
    lock_body = json.loads((run_dir / evallock.LOCK_NAME).read_text(encoding="utf-8"))
    for key in ("receipt", "table", "block"):
        if not paths[key].is_file():
            raise CommittedTestInvalid(f"test_scored da ghi nhung {paths[key].name} thieu: khong cham lai (INCOMPLETE)")
    receipt = json.loads(paths["receipt"].read_text(encoding="utf-8"))
    if sha256_file(paths["table"]) != receipt.get("table_sha256") or sha256_file(paths["block"]) != receipt.get("block_sha256"):
        raise CommittedTestInvalid("bang/khoi test khong khop bam trong receipt: khong cham lai (INCOMPLETE)")
    block = json.loads(paths["block"].read_text(encoding="utf-8"))
    table = pd.read_parquet(paths["table"])
    want = build_test_receipt(h=h, cfg=cfg, samples_sha256=hd.samples_sha256, lock_body=lock_body, table_sha=receipt["table_sha256"], block_sha=receipt["block_sha256"], block=block)
    if receipt != want or lock.lock_sha256 != receipt["lock_sha256"]:
        diff = sorted(k for k in set(want) | set(receipt) if want.get(k) != receipt.get(k))
        raise CommittedTestInvalid(f"receipt test khong khop config/dataset/lock/checkpoint/model/seed hien tai ({diff}): khong cham lai (INCOMPLETE)")
    if ids_ordered_sha256(list(table["id"])) != block["ids_ordered_sha256"] or len(table) != int(block["n_primary"]):
        raise CommittedTestInvalid("bang test khong khop ID co thu tu/so hang trong khoi (INCOMPLETE)")
    add_test_claim(block, validation_report, chosen)
    return block, table


def score_test_stage(hd: HorizonData, cfg: dict[str, Any], run_dir: Path | str, datasets_root: Path | str, snapshot_dir: Path | str, validation_report: dict[str, Any], chosen: dict[str, Any],
                     device: torch.device) -> tuple[dict[str, Any], pd.DataFrame]:
    """Giai doan test (Colab). Neu `test_scored` da ghi => `finalize_scored_test` (0 raw test, 0 fit). Neu chua: verify EVAL_LOCK (noi dung/bam checkpoint+preprocess/fingerprint baseline) TRUOC khi doc test,
    chan so anchor usable/primary theo PIN truoc khi doc nhan, cham bang preprocess DA LUU, roi COMMIT DURABLE theo thu tu: bang -> khoi -> receipt -> `test_scored` (GPT 10 C5). Chet o bat ky moc
    nao truoc `test_scored` => chay lai cham lai duoc (ket qua giong het); sau `test_scored` => hoan tat tu artifact."""
    run_dir = Path(run_dir)
    pin = horizon_pin(cfg, hd.horizon)
    h = hd.horizon
    if any(e.get("event") == "test_scored" and e.get("horizon") == h for e in evallock.exposure_events(run_dir / evallock.LOCK_NAME)):
        return finalize_scored_test(hd, cfg, run_dir, snapshot_dir, validation_report, chosen)
    lock = evallock.verify_lock(run_dir / evallock.LOCK_NAME, horizon=h, config_sha256=cfg["config_sha256"], samples_sha256=hd.samples_sha256, baseline_dir=snapshot_dir,
                                baseline_fingerprint_fn=bl.snapshot_fingerprint)
    lock_body = json.loads((run_dir / evallock.LOCK_NAME).read_text(encoding="utf-8"))
    evallock.record_exposure(run_dir / evallock.LOCK_NAME, "test_read_started", h, {"lock_sha256": lock.lock_sha256})
    path = Path(datasets_root) / pin["dataset_version"] / "samples.parquet"
    raw = reader.read_test_anchor_features(path, h, BASE_FEATURES, lock)
    raw = raw.loc[raw[f"label_usable_h{h}"].to_numpy(bool)].rename(columns={f"hotel_seen_in_train_h{h}": "seen"}).drop(columns=[f"label_usable_h{h}"])
    if len(raw) == 0:
        raise DLInvalid("khong co anchor test dung duoc (label_usable)")
    exp = pin["expected_rows"]
    if len(raw) != int(exp["test_usable"]) or int(raw["seen"].to_numpy(bool).sum()) != int(exp["test_primary"]):
        raise DLInvalid(f"so anchor test khong khop PIN (truoc khi doc nhan): usable {len(raw)}/{exp['test_usable']}, primary {int(raw['seen'].to_numpy(bool).sum())}/{exp['test_primary']}")
    raw = raw.sort_values(["vn_observation_date", "hotel_id", "checkin_date", "canonical_series_id"], kind="mergesort").reset_index(drop=True)
    ids = row_ids(raw, hd.samples_sha256, h)
    cutoff = raw["vn_observation_date"].max()
    context = reader.read_context_frame(path, cutoff, lock=lock, horizon=h)
    windows = build_windows(context, raw[list(reader.KEY_COLUMNS)])
    parts = build_static_parts(raw, ratio_block=bool(pin["ratio_block"]))
    targets = reader.read_test_targets(path, h, lock)
    tid = row_ids(targets, hd.samples_sha256, h)
    tmap = dict(zip(tid, pd.to_numeric(targets[f"y_price_h{h}"], errors="coerce").to_numpy(float)))
    y = np.array([tmap[i] for i in ids], dtype=float)
    if not (np.isfinite(y).all() and (y > 0).all()):
        raise DLInvalid("nhan test khong huu han/khong duong")
    cur = raw["current_price"].to_numpy(float)
    prim = raw["seen"].to_numpy(bool)
    seeds = list(cfg["seeds"])
    preds: dict[str, dict[int, np.ndarray]] = {}
    meta: dict[str, dict[str, Any]] = {}
    for name, spec in lock_body["registered_models"].items():
        if spec["kind"] in ("alias", "baseline"):
            continue
        preds[name] = {s: p[prim] for s, p in _predict_from_stored(hd, cfg, run_dir, name, spec, parts, windows, cur, device, seeds).items()}
        meta[name] = {"kind": spec["kind"], "candidate": spec["candidate"], "loss": spec["loss"]}
    ids_p = ids[prim]
    base = bl.load_test_baseline(snapshot_dir, hd.samples_sha256, h, lock, frozen_pin=pin["frozen"], expected_fingerprint=lock_body["extra"]["baseline_snapshot"])
    missing = [i for i in ids_p if i not in base.index]
    if missing or len(base) != len(ids_p):
        raise DLInvalid(f"baseline test khong khop 1-1 voi anchor primary ({len(missing)} thieu; {len(base)} vs {len(ids_p)})")
    base = base.loc[list(ids_p)]
    if not np.array_equal(base["current_price"].to_numpy(float), cur[prim]):
        raise DLInvalid("baseline test: current_price khong khop")
    basearr = {"persistence": base["pred_persistence"].to_numpy(float), "hgb_pure": base["pred_hgb_pure"].to_numpy(float), "hgb_routed": base["pred_hgb_routed"].to_numpy(float)}
    block, table = evaluate_models(cfg, ids=ids_p, dates=raw["vn_observation_date"].to_numpy()[prim], hotels=raw["hotel_id"].to_numpy()[prim], modes=raw["inference_mode"].to_numpy()[prim],
                                   cur=cur[prim], y=y[prim], base=basearr, prices=preds, meta=meta, chosen=chosen)
    block["n_anchors"] = int(len(ids))
    paths = test_artifact_paths(run_dir, h)
    table_sha = _commit_table(paths["table"], table)                                               # 1) bang
    block_sha = _commit_block(paths["block"], block)                                               # 2) khoi (truoc claim)
    _commit_receipt(paths["receipt"], build_test_receipt(h=h, cfg=cfg, samples_sha256=hd.samples_sha256, lock_body=lock_body, table_sha=table_sha, block_sha=block_sha, block=block))   # 3) receipt
    _commit_exposure(run_dir / evallock.LOCK_NAME, h, {"n_anchors": int(len(ids)), "models": sorted(preds), "table_sha256": table_sha, "block_sha256": block_sha})                      # 4) test_scored
    add_test_claim(block, validation_report, chosen)
    return block, table
