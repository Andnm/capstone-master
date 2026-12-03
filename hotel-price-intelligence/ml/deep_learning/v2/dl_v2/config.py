"""Nap + kiem cau hinh deep_learning v2 (fail-closed). `config_sha256` = bam cua cau hinh DA PARSE (JSON chuan hoa), khong phai chuoi tu khai.

Cac gia tri KHOA theo DL-PROTO-v2 (PLAN-LOCK r1) phai khop chinh xac, neu khong => DLInvalid. Co `LOCKED` (dotted path) giong v1; v2 them: 24 ung vien (epochs 20/30/60), pin dataset official,
ma tran tinh theo horizon, oracle TRAIN, tran 600 s/fit, so fit khoa (402), pin ban giao hoi quy da ky.
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

from .common import DLInvalid, sha256_json

V2_DIR = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = V2_DIR / "configs" / "dl_v2.yaml"
PLAN_LOCK_SHA256 = "0229d17f70d3ed0299711632beeb9aa8fa954e990445b5a31b6f4ed8e39801f8"

LOCKED: dict[str, Any] = {
    "version": "dl-v2.0.0",
    "protocol.id": "DL-PROTO-v2",
    "protocol.plan_lock_sha256": PLAN_LOCK_SHA256,
    "seeds": [20261122, 20261123, 20261124],
    "sequence.length": 14,
    "sequence.channels": 8,
    "horizons.cv": [1, 3],
    "horizons.fixed": [14],
    "horizons.research": [],
    "dataset_pin.dataset_version": "ds_20261201_off2",
    "dataset_pin.content_sha256": "073c7de7eee94721afddbf2b5aaf80aa60899dece34f7904ec20b738220b9394",
    "dataset_pin.output_checksums_sha256": "04f3f63c1e40b9a06d3ca56ec63e6bae2694902215cafa8780d31a50ba2e4bd0",
    "dataset_pin.file_count": 22,
    "static_matrix.1": {"ratio_block": False, "expected_static_dim": 80},
    "static_matrix.3": {"ratio_block": True, "expected_static_dim": 92},
    "static_matrix.14": {"ratio_block": False, "expected_static_dim": 80},
    "cv.1": {"n_splits": 3, "min_train_days": 14, "gap_days": 1},
    "cv.3": {"n_splits": 2, "min_train_days": 14, "gap_days": 3},
    "oracle.1": {"train_rows": 89372, "folds": [[37040, 19714, 19705], [55757, 15197, 15193], [71337, 14595, 14595]], "oof_eligible": 49493},
    "oracle.3": {"train_rows": 76512, "folds": [[34391, 18140, 18134], [51552, 16172, 16160]], "oof_eligible": 34294},
    "oracle.14": {"train_rows": 25454, "hotels": 321, "anchor_days": 18},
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
    "candidates.epochs": [20, 30, 60],
    "candidates.static_projection": 64,
    "candidates.head_hidden": 64,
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
    "selection.tie_atol": 1.0e-12,
    "selection.ensemble": "mean_price",
    "evaluation.bootstrap.draws": 2000,
    "evaluation.bootstrap.seed": 20261122,
    "evaluation.bootstrap.percentile_method": "linear",
    "evaluation.bootstrap.ci_level": 0.95,
    "evaluation.margin_vs_hgb": 0.02,
    "evaluation.acc_tolerance": 0.2,
    "evaluation.stable_threshold": 0.02,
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
    "environment.expected_versions": {"torch": "2.7.1+cu118", "numpy": "2.1.3", "pandas": "2.3.3", "pyarrow": "21.0.0", "scikit-learn": "1.7.2"},
    "environment.record_only": ["python", "PyYAML"],
    "budget.fit_seconds_cap": 600,
    "budget.check_every_batches": 50,
    "budget.soft_cap_seconds_per_horizon": {"1": 14400, "3": 14400, "14": 3600},
    "budget.fit_counts": {"1": 234, "3": 162, "14": 6},
    "upstream.family": "regression_v4",
    "upstream.mode": "official",
    "upstream.config_sha256": "fdfb9aa1de579fcff65a830267d80245c9402b13c6fed8badbcb8dd96e9c5da0",
    "upstream.notebook_manifest_sha256": "03d9416a891db890825f4ec8dabd9fede1d7d3a7a3b7cf3a04f34f3a15052ffc",
    "upstream.lineage_aggregate_sha256": "6d5701389aceffecbf5c5385405d318e47c108f9b3e881d7030a9a5662a9db90",
    "upstream.roles": {"confirm": "hgb_pure", "reference": "champion_A"},
}
REQUIRED_SECTIONS = ("version", "protocol", "seeds", "sequence", "horizons", "dataset_pin", "static_matrix", "cv", "oracle", "training", "candidates", "selection", "evaluation", "runtime",
                     "environment", "budget", "upstream")


def _get(cfg: dict[str, Any], dotted: str) -> Any:
    node: Any = cfg
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            raise DLInvalid(f"cau hinh thieu khoa {dotted!r}")
        node = node[part]
    return node


def effective_hash(cfg: dict[str, Any]) -> str:
    return sha256_json({k: v for k, v in cfg.items() if k != "config_sha256"})


def validate(cfg: dict[str, Any], *, reg_cfg: dict[str, Any] | None = None) -> None:
    for key in REQUIRED_SECTIONS:
        if key not in cfg:
            raise DLInvalid(f"cau hinh thieu muc {key!r}")
    for dotted, expected in LOCKED.items():
        actual = _get(cfg, dotted)
        if actual != expected:
            raise DLInvalid(f"cau hinh vi pham gia tri KHOA {dotted}: {actual!r} != {expected!r} (protocol DL-PROTO-v2)")
    if len(set(cfg["seeds"])) != 3:
        raise DLInvalid("can dung 3 seed khac nhau")
    n_cand = len(cfg["candidates"]["family_order"]) * len(cfg["candidates"]["capacity_order"]) * len(cfg["candidates"]["epochs"])
    if n_cand != 24:
        raise DLInvalid(f"so ung vien {n_cand} != 24")
    nseed, folds = len(cfg["seeds"]), {1: int(cfg["cv"]["1"]["n_splits"]), 3: int(cfg["cv"]["3"]["n_splits"])}
    want = {h: n_cand * nseed * f + 4 * nseed + nseed + nseed for h, f in folds.items()}            # CV + 4 finalist + mlp_l2 + A1
    want[14] = 2 * nseed
    got = {int(k): int(v) for k, v in cfg["budget"]["fit_counts"].items()}
    if got != want or sum(got.values()) != 402:
        raise DLInvalid(f"budget.fit_counts {got} != {want} (tong 402)")
    if reg_cfg is not None:
        rp = reg_cfg["dataset_pin"]
        if any(cfg["dataset_pin"][k] != rp[k] for k in ("dataset_version", "content_sha256", "output_checksums_sha256", "file_count")):
            raise DLInvalid("dataset_pin cua DL khac dataset_pin cua hoi quy")
        if cfg["upstream"]["config_sha256"] != reg_cfg["config_sha256"]:
            raise DLInvalid("upstream.config_sha256 khac config_sha256 cua configs/train_v4.yaml dang nhung")


def load_config(path: Path | str | None = None, *, reg_cfg: dict[str, Any] | None = None, validate_locked: bool = True) -> dict[str, Any]:
    """Nap YAML -> dict, kiem (fail-closed), gan `config_sha256`. `validate_locked=False` CHI cho smoke/test (CLI official khong cho phep)."""
    path = Path(path) if path else DEFAULT_CONFIG
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(cfg, dict):
        raise DLInvalid(f"{path}: khong phai mapping")
    if validate_locked:
        validate(cfg, reg_cfg=reg_cfg)
    cfg["config_sha256"] = effective_hash(cfg)
    return cfg


def with_hash(cfg: dict[str, Any]) -> dict[str, Any]:
    cfg = copy.deepcopy(cfg)
    cfg.pop("config_sha256", None)
    cfg["config_sha256"] = effective_hash(cfg)
    return cfg


def static_pin(cfg: dict[str, Any], horizon: int) -> dict[str, Any]:
    pin = cfg["static_matrix"].get(str(int(horizon)))
    if pin is None:
        raise DLInvalid(f"khong co ma tran tinh cho h{horizon}")
    return pin


def cv_pin(cfg: dict[str, Any], horizon: int) -> dict[str, Any]:
    pin = cfg["cv"].get(str(int(horizon)))
    if pin is None:
        raise DLInvalid(f"h{horizon} khong thuoc nhanh CV")
    return pin


def candidate_table(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """24 ung vien theo THU TU KHOA (ho -> capacity -> epochs); `order` la chi so dung cho tie-break cuoi."""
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
