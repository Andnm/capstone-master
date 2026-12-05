"""Doc phan h14 (nhanh FIXED) cua luot hoi quy official: kiem SHA qua run_manifest, khoa va receipt validation. Khong mo tep TEST (path() tu choi)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from diag_d1.upstream import Upstream, UpstreamError, sha256_file
from reg_v4.contract import grid_candidates, sha256_json
from reg_v4.runner import _stable
from training.v3_models import sample_pool

from . import pins


def _json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _plain(params: Mapping[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(dict(params), default=lambda v: v.item()))


def _candidate_problems(cfg: Mapping[str, Any], family: Mapping[str, Any], records: list[Mapping[str, Any]], name: str, params: Mapping[str, Any]) -> list[str]:
    """Tham so cua ung vien `name` phai khop ca ba noi: danh sach ung vien da bam trong tune lock, va pool/luoi dung lai tu cau hinh."""
    view = _stable([{k: c[k] for k in ("candidate_id", "params", "status", "pooled")} for c in records])
    if sha256_json(view) != family.get("candidates_sha256"):
        return ["danh sach ung vien trong report khong khop candidates_sha256 cua tune lock"]
    spec, tuning = cfg["tuning"]["families"][pins.XGB_FAMILY], cfg["tuning"]
    pool = sample_pool(pins.XGB_FAMILY, spec, int(tuning["n_iter"]), int(tuning["sampler_seed"]))
    cells, grid = list(pool), family.get("grid")
    if grid:
        centre = next((c for c in pool if c["candidate_id"] == grid["center"]["winner"]), None)
        if centre is None:
            return ["tam luoi khong nam trong pool dung lai"]
        new, _ = grid_candidates(pins.XGB_FAMILY, spec["space"], centre["params"], grid["axes"], int(tuning["grid"]["max_configs"]), pool)
        if [c["candidate_id"] for c in new] != list(grid["candidate_ids"]):
            return ["luoi dung lai khac danh sach ung vien luoi trong tune lock"]
        cells += new
    rebuilt = next((_plain(c["params"]) for c in cells if c["candidate_id"] == name), None)
    recorded = next((dict(c["params"]) for c in records if c["candidate_id"] == name), None)
    if rebuilt != dict(params) or recorded != dict(params):
        return [f"tham so cua {name} khong khop: finalist {dict(params)} / ung vien {recorded} / dung lai {rebuilt}"]
    return []


class FixedUpstream(Upstream):
    def fixed_horizon(self, cfg: Mapping[str, Any]) -> dict[str, Any]:
        h = pins.HORIZON
        tune_path, eval_path = self.path(f"h{h}_tune_lock.json"), self.path(f"h{h}_eval_lock.json")
        receipt_path = self.path(f"h{h}_val_pred_receipt.json")
        tune, ev, receipt = _json(tune_path), _json(eval_path), _json(receipt_path)
        if ev["tune_lock_sha256"] != sha256_file(tune_path) or ev["val_pred_receipt_sha256"] != sha256_file(receipt_path):
            raise UpstreamError(f"h{h}: eval_lock khong khop tune_lock/receipt")
        problems = [f"{key}={tune.get(key)!r}" for key, want in (("horizon", h), ("branch", "fixed"), ("mode", "fixed"), ("pipeline", pins.MODEL),
                                                                    ("matrix", "tree"), ("ratio_block", False)) if tune.get(key) != want]
        model = (tune.get("models") or {}).get(pins.MODEL) or {}
        donor = tune.get("donor") or {}
        if model.get("status") != "ok" or not model.get("params") or model.get("params") != donor.get("hgb_l1_params"):
            problems.append(f"mo hinh {pins.MODEL} khong khop donor: {model} / {donor.get('hgb_l1_params')}")
        for role in pins.SEALED_ROLES:
            spec = ev["role_specs"].get(role)
            if spec != {"model": pins.MODEL, "routed": False}:
                problems.append(f"vai tro {role} khong dung mong doi: {spec}")
        if problems:
            raise UpstreamError(f"h{h}: luot upstream khong dung nhanh FIXED: " + "; ".join(problems))
        entries = {e["role"]: e for e in receipt["roles"]}
        sealed: dict[str, Path] = {}
        for role in (pins.PERSISTENCE_ROLE, *pins.SEALED_ROLES):
            if role not in entries:
                raise UpstreamError(f"h{h}: receipt thieu vai tro {role}")
            path = self.path(f"val_pred/h{h}/{entries[role]['file']}")
            if sha256_file(path) != entries[role]["sha256"]:
                raise UpstreamError(f"h{h}: {role} sai SHA so voi receipt")
            sealed[role] = path
        family = cfg["tuning"]["families"][pins.MODEL_FAMILY]
        if family["kind"] != "hgb":
            raise UpstreamError(f"cau hinh {pins.MODEL_FAMILY} khong phai HistGradientBoosting: {family['kind']}")
        report = _json(self.path(f"h{h}_report.json"))                    # chi lay feature, so hang TRAIN va tom tat validation cua mo hinh fixed
        validation = report["validation_table"][pins.MODEL]["validation"]
        return {"features": list(report["features"]["list"]), "features_sha256": report["features"]["sha256"], "train_rows": int(report["rows"]["train"]),
                "official_validation": {k: validation[k] for k in pins.OFFICIAL_KEYS},
                "receipt": receipt, "sealed": sealed, "donor_horizon": donor.get("source_horizon"),
                "model": {"model": pins.MODEL, "family": pins.MODEL_FAMILY, "kind": family["kind"], "spec": family, "params": dict(model["params"]), "matrix": "tree"}}

    def xgb_donor(self, cfg: Mapping[str, Any]) -> dict[str, Any]:
        """Cau hinh XGBoost absolute error thang tren fold TRAIN h3 (winner_A), doc tu tune lock h3 (khoa truoc buoc validation h3)."""
        d = pins.DONOR_HORIZON
        tune_path, eval_path = self.path(f"h{d}_tune_lock.json"), self.path(f"h{d}_eval_lock.json")
        tune, ev = _json(tune_path), _json(eval_path)
        if ev["tune_lock_sha256"] != sha256_file(tune_path):
            raise UpstreamError(f"h{d}: eval_lock khong khop tune_lock")
        problems = [f"{key}={tune.get(key)!r}" for key, want in (("horizon", d), ("branch", "cv"), ("mode", "official"), ("config_sha256", cfg["config_sha256"])) if tune.get(key) != want]
        family = (tune.get("families") or {}).get(pins.XGB_FAMILY) or {}
        winner = family.get("winner_A") or {}
        name = winner.get("candidate_id")
        final = (tune.get("finalists") or {}).get(name) or {}
        if not family.get("complete") or final.get("status") != "ok" or final.get("family") != pins.XGB_FAMILY or pins.XGB_ROLE_FILTER not in (final.get("roles") or []):
            problems.append(f"winner_A {name!r} khong phai finalist hop le cua {pins.XGB_FAMILY}")
        spec = cfg["tuning"]["families"][pins.XGB_FAMILY]
        if spec["kind"] != "xgb" or spec["objective"] != pins.XGB_OBJECTIVE:
            problems.append(f"cau hinh {pins.XGB_FAMILY} khong phai XGBoost absolute error: {spec}")
        for letter, winner_id in (("A", name), ("B", (family.get("winner_B") or {}).get("candidate_id"))):
            role = f"finalist:{pins.XGB_FAMILY}:{letter}"
            if ev["role_specs"].get(role) != {"model": winner_id, "routed": False}:
                problems.append(f"vai tro {role} khong dung mong doi: {ev['role_specs'].get(role)}")
        if not problems:
            report = _json(self.path(f"h{d}_report.json"))
            matrix = report["validation_table"][name]["matrix"]
            if matrix != "tree":
                problems.append(f"{name} dung ma tran {matrix!r} (can 'tree')")
            problems += _candidate_problems(cfg, family, report["families"][pins.XGB_FAMILY]["candidates"], name, final["params"])
        if problems:
            raise UpstreamError(f"h{d}: khong lay duoc cau hinh XGBoost: " + "; ".join(problems))
        return {"model": name, "family": pins.XGB_FAMILY, "kind": "xgb", "spec": spec, "params": dict(final["params"]), "matrix": "tree",
                "provenance": {"source_horizon": d, "selected_by": f"{pins.XGB_ROLE_FILTER} (lift CV tren fold TRAIN h{d})", "best_cv_lift": winner.get("best_cv_lift"),
                               "tune_lock_sha256": sha256_file(tune_path), "eval_lock_sha256": sha256_file(eval_path)}}
