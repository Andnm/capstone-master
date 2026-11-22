"""Nap + kiem cau hinh (effective-config binding). `config_sha256` = bam cua cau hinh HIEU LUC (JSON chuan hoa), khong phai chuoi tu khai.

Production: cac gia tri KHOA theo DL-PROTO-v1 r2 (LOCKED) phai khop chinh xac, neu khong => DLInvalid. `test_mode: true` (chi cho test) bo qua khoa nhung bi dan nhan va bi CLI Colab tu choi.
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

from .common import DLInvalid, sha256_json

V1_DIR = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = V1_DIR / "configs" / "train.yaml"

LOCKED: dict[str, Any] = {
    "seeds": [20261122, 20261123, 20261124],
    "sequence.length": 14,
    "sequence.channels": 8,
    "training.optimizer": "adamw",
    "training.lr": 0.001,
    "training.weight_decay": 0.0001,
    "training.batch_size": 512,
    "training.grad_clip": 1.0,
    "training.scheduler": "cosine",
    "training.eta_min": 0.00001,
    "training.dropout": 0.1,
    "training.loss": "l1_z",
    "training.dtype": "float32",
    "training.amp": False,
    "candidates.family_order": ["mlp_static", "mlp_flat", "lstm", "transformer"],
    "candidates.capacity_order": ["S", "L"],
    "candidates.epochs": [30, 60],
    "candidates.static_projection": 64,
    "candidates.head_hidden": 64,
    "selection.tie_atol": 1.0e-12,
    "selection.ensemble": "mean_price",
    "evaluation.bootstrap.draws": 2000,
    "evaluation.bootstrap.seed": 20261122,
    "evaluation.bootstrap.percentile_method": "linear",
    "evaluation.bootstrap.ci_level": 0.95,
    "evaluation.margin_vs_hgb": 0.02,
    "runtime.deterministic": "strict",
    "runtime.cudnn_deterministic": True,
    "runtime.cudnn_benchmark": False,
    "runtime.tf32": False,
    "runtime.matmul_precision": "highest",
    "runtime.cublas_workspace_config": ":4096:8",
    "runtime.sdpa_backend": "math",
    "runtime.mha_fastpath": False,
    "runtime.pooling": "mask_sum",
    "runtime.selftest_atol": 1.0e-6,
    "runtime.selftest_rtol": 1.0e-5,
    "runtime.selftest_repeat_steps": 20,
    "horizons.1.expected_static_dim": 80,
    "horizons.3.expected_static_dim": 92,
    "horizons.1.ratio_block": False,
    "horizons.3.ratio_block": True,
    "horizons.1.cv.n_splits": 3,
    "horizons.3.cv.n_splits": 2,
    "horizons.1.cv.min_train_days": 14,
    "horizons.3.cv.min_train_days": 14,
    "horizons.1.cv.gap_days": 1,
    "horizons.3.cv.gap_days": 3,
    "candidates.capacity.mlp_static.S": [64, 32],
    "candidates.capacity.mlp_static.L": [128, 64],
    "candidates.capacity.mlp_flat.S": [64, 32],
    "candidates.capacity.mlp_flat.L": [128, 64],
    "candidates.capacity.lstm.S.hidden": 32,
    "candidates.capacity.lstm.L.hidden": 64,
    "candidates.capacity.transformer.S.d_model": 32,
    "candidates.capacity.transformer.S.nhead": 2,
    "candidates.capacity.transformer.L.d_model": 64,
    "candidates.capacity.transformer.L.nhead": 4,
    # ---- pin protocol / input manifest (r2, GPT PASS PLAN-LOCK file 06)
    "protocol.id": "DL-PROTO-v1",
    "protocol.revision": "r2",
    "protocol.protocol_sha256": "0e061e9a46777c7fbcaa4d9b2c4a83d1f7ff7ae557acb2c18dc647f552f7ea9d",
    "protocol.input_manifest_sha256": "eb79e70762bb2ecedc68720b1d265486133ce4d420bcefd044070617005f497b",
    "version": "dl-v1.0.0",
    # ---- pin dataset / frozen baseline theo horizon
    "horizons.1.dataset_version": "ds_20261010_nf1",
    "horizons.1.samples_sha256": "74e3426042b87c0f7f84ee9eef122a4e69ed7737599da2bed14a5487fbdc86da",
    "horizons.1.contract_sha256": "4c60853ca8ea1da1a00f214035407f2934780c01880e8279f22cc4e8b8f12b78",
    "horizons.1.dictionary_sha256": "dfdd8417a257a2e4b948da76e3e3df1c0045a8f2ede32bbaddcac4cce01bf6f7",
    "horizons.1.expected_rows": {"train_usable": 74777, "validation_usable": 20414, "validation_primary": 20414, "test_usable": 21065, "test_primary": 20993},
    "horizons.1.frozen": {"predictions_sha256": "9f1a06985e01df7352ab160d4f5e1d1346415d9e367ca96fb908655dc3cc07d3", "report_sha256": "99fb24ce9339bbe5a5041826bb54da14983f88545543714934a3bd7270f85e95",
                          "persistence": "pred_persistence", "hgb_pure": "pred_hgb_l1-08", "hgb_routed": "pred_routed:hgb_l1-08"},
    "horizons.3.dataset_version": "ds_20261010_nf3",
    "horizons.3.samples_sha256": "b3647ead6245beb45ea09a50522aa274cea166e17933e00af1c89a0cfcbd57f7",
    "horizons.3.contract_sha256": "f05c394ad6f6303c188a65d037a6d107f8df2454306eb03288ef0dcd8af335c3",
    "horizons.3.dictionary_sha256": "dfdd8417a257a2e4b948da76e3e3df1c0045a8f2ede32bbaddcac4cce01bf6f7",
    "horizons.3.expected_rows": {"train_usable": 57015, "validation_usable": 10540, "validation_primary": 10528, "test_usable": 11113, "test_primary": 11054},
    "horizons.3.frozen": {"predictions_sha256": "ebceb63f39f6709720f8e04b201caa4ebf16724737f1322bb31ef38c6df8b1fb", "report_sha256": "fa56ed9a1d316680fae24c8d93a429cb4ea3833819d4224e040ed955893aa2ae",
                          "persistence": "pred_persistence", "hgb_pure": "pred_hgb_l1-ratio1", "hgb_routed": "pred_routed:hgb_l1-ratio1"},
    # ---- metric/nguong dang ky
    "evaluation.acc_tolerance": 0.2,
    "evaluation.stable_threshold": 0.02,
    # ---- ngan sach
    "budget.soft_cap_seconds_per_horizon": 14400,
    "budget.soft_cap_seconds_per_fit": 600,
    # ---- thu nghiem tam cuc bo (muc 10): khoa moi tham so
    "trial.max_train_anchors": 4096,
    "trial.max_val_anchors": 512,
    "trial.cold_start_quota": 0.25,
    "trial.epochs": 1,
    "trial.seed": 20261122,
    "trial.capacity": "S",
    "trial.families": ["mlp_static", "mlp_flat", "lstm", "transformer"],
    "trial.deadline_seconds": 300,
    "trial.rss_limit_bytes": 3221225472,
    "trial.threads": 6,
    "trial.interop_threads": 1,
    "trial.tiny_overfit_anchors": 64,
    # ---- tham chieu moi truong
    "reference_runtime.python": "3.13.9",
    "reference_runtime.torch": "2.7.1+cu118",
    "reference_runtime.numpy": "2.1.3",
    "reference_runtime.pandas": "2.3.3",
    "reference_runtime.pyarrow": "21.0.0",
}


def _get(cfg: dict[str, Any], dotted: str) -> Any:
    node: Any = cfg
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            raise DLInvalid(f"cau hinh thieu khoa {dotted!r}")
        node = node[part]
    return node


def effective_hash(cfg: dict[str, Any]) -> str:
    body = {k: v for k, v in cfg.items() if k != "config_sha256"}
    return sha256_json(body)


def validate(cfg: dict[str, Any]) -> None:
    for key in ("version", "protocol", "seeds", "sequence", "horizons", "training", "candidates", "selection", "evaluation", "runtime", "budget", "trial"):
        if key not in cfg:
            raise DLInvalid(f"cau hinh thieu muc {key!r}")
    if cfg.get("test_mode"):
        return
    for dotted, expected in LOCKED.items():
        actual = _get(cfg, dotted)
        if actual != expected:
            raise DLInvalid(f"cau hinh vi pham gia tri KHOA {dotted}: {actual!r} != {expected!r} (protocol DL-PROTO-v1 r2)")
    if len(set(cfg["seeds"])) != 3:
        raise DLInvalid("can dung 3 seed khac nhau")
    if set(cfg["horizons"]) != {"1", "3"}:
        raise DLInvalid("chi h1 va h3")


def load_config(path: Path | str | None = None, *, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Nap YAML -> dict, ap override (chi test_mode), kiem, gan `config_sha256` (bam cua noi dung hieu luc)."""
    path = Path(path) if path else DEFAULT_CONFIG
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(cfg, dict):
        raise DLInvalid(f"{path}: khong phai mapping")
    if overrides:
        if not (cfg.get("test_mode") or overrides.get("test_mode")):
            raise DLInvalid("override chi duoc phep khi test_mode=true")
        cfg = _deep_update(copy.deepcopy(cfg), overrides)
    validate(cfg)
    cfg["config_sha256"] = effective_hash(cfg)
    return cfg


def _deep_update(base: dict[str, Any], upd: dict[str, Any]) -> dict[str, Any]:
    for key, value in upd.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_update(base[key], value)
        else:
            base[key] = value
    return base


def horizon_pin(cfg: dict[str, Any], horizon: int) -> dict[str, Any]:
    pin = cfg["horizons"].get(str(int(horizon)))
    if pin is None:
        raise DLInvalid(f"khong co pin cho h{horizon}")
    return pin


def candidate_table(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """16 candidate theo THU TU KHOA (family -> capacity -> epochs); `order` la chi so dung cho tie-break cuoi."""
    cand = cfg["candidates"]
    out: list[dict[str, Any]] = []
    for family in cand["family_order"]:
        for cap in cand["capacity_order"]:
            for epochs in cand["epochs"]:
                out.append({"id": f"{family}-{cap}-e{epochs}", "family": family, "capacity": cap, "epochs": int(epochs), "capacity_spec": copy.deepcopy(cand["capacity"][family][cap]),
                            "order": len(out)})
    return out


def candidate_by_id(cfg: dict[str, Any], cid: str) -> dict[str, Any]:
    for c in candidate_table(cfg):
        if c["id"] == cid:
            return c
    raise DLInvalid(f"candidate khong biet: {cid}")
