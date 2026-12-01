"""Bang chan doan da dang ky (R1 §5/§8) — CHI MO TA, khong tham gia selector/guard/lop (GPT 54 W4): strata (exact-unchanged / doi nho / changed / extreme / cold-history theo `inference_mode` / lead /
thanh pho / ngay quan sat), day-cluster va leave-one-day-out, tap trung khach san. Moi bang ghi `n` tung nhom; nhom rong KHONG xuat hien (khong chia cho 0, khong dien so).
Giai doan: bang OOF chi dung TRAIN; bang validation chi sau TUNE-LOCK; bang TEST chi sau khi nhan TEST da mo hop le (chi lop C1/C2). Khong mo nhan de lap bang.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from .bootstrap import cluster_bootstrap_delta, concentration, per_cluster_delta

NOTE = "chan doan mo ta; khong chon/route/loc va khong cuu lop"
STRATA_COLUMNS = ("inference_mode", "lead_time_bucket", "city", "vn_observation_date")


def group_table(labels: Sequence, ae_base: np.ndarray, ae_arm: np.ndarray) -> list[dict[str, Any]]:
    lab = np.asarray(labels).astype(str)
    rows = []
    for name in sorted(set(lab.tolist())):
        m = lab == name
        rows.append({"group": name, "n": int(m.sum()), "mae_base": float(ae_base[m].mean()), "mae_arm": float(ae_arm[m].mean()), "sum_ae_delta": float((ae_arm[m] - ae_base[m]).sum())})
    return rows


def strata_diagnostic(df: pd.DataFrame, y: np.ndarray, cur: np.ndarray, price_base: np.ndarray, price_arm: np.ndarray, changed: np.ndarray) -> dict[str, Any]:
    """Strata ex-post (dung y => CHAN DOAN). `df` phai co du `STRATA_COLUMNS` (thieu => KeyError ro rang, khong bo qua im lang)."""
    n = len(y)
    if not (len(df) == len(cur) == len(price_base) == len(price_arm) == len(changed) == n):
        raise ValueError("strata_diagnostic: do dai khong khop")
    ae_b, ae_a = np.abs(price_base - y), np.abs(price_arm - y)
    exact = y == cur
    small = (~changed) & (~exact)
    extreme = (y < 0.5 * cur) | (y > 2.0 * cur)
    kind = np.where(exact, "exact_unchanged", np.where(small, "small_change_le_2pct", "changed_gt_2pct"))
    out: dict[str, Any] = {"n": int(n), "price_change_kind": group_table(kind, ae_b, ae_a), "extreme": group_table(np.where(extreme, "extreme", "ordinary"), ae_b, ae_a)}
    for col in STRATA_COLUMNS:
        out["observation_day" if col == "vn_observation_date" else col] = group_table(df[col].astype(str).to_numpy(), ae_b, ae_a)
    return out


def diagnostic_bundle(df: pd.DataFrame, y: np.ndarray, cur: np.ndarray, price_base: np.ndarray, price_arm: np.ndarray, changed: np.ndarray, hotel_ids: Sequence) -> dict[str, Any]:
    """strata + tap trung khach san + delta theo ngay (kem leave-one-day-out). Khong bootstrap (chi dung o validation cho winner)."""
    ae_b, ae_a = np.abs(price_base - y), np.abs(price_arm - y)
    days = df["vn_observation_date"].astype(str).to_numpy()
    return {"n": int(len(y)), "strata": strata_diagnostic(df, y, cur, price_base, price_arm, changed), "concentration": concentration(hotel_ids, ae_b, ae_a),
            "per_day": per_cluster_delta(days, ae_b, ae_a), "note": NOTE}


def day_cluster_bootstrap(df: pd.DataFrame, price_base: np.ndarray, price_arm: np.ndarray, y: np.ndarray, bcfg: Mapping[str, Any]) -> dict[str, Any]:
    """Bootstrap theo cum NGAY (iid, chi chan doan: it ngay => khoang rong/kem tin cay; trang thai nam trong ket qua, khong thay the CI khach san)."""
    days = df["vn_observation_date"].astype(str).to_numpy()
    return {"note": NOTE, **cluster_bootstrap_delta(days, np.abs(price_base - y), np.abs(price_arm - y), n_draws=int(bcfg["n"]), seed=int(bcfg["seed"]), percentiles=bcfg["percentiles"])}
