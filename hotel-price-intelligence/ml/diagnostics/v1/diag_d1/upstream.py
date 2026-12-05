"""Doc luot hoi quy official da niem phong (chi doc): kiem SHA qua `run_manifest.json`, khoa va receipt validation, lay tham so tung vai tro.

Khong mo bat ky tep TEST nao (`test_pred/`, `h*_test_*`, `h*_report.json` chi doc cac khoa TRAIN/validation can dung).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from . import pins

ROLES_READ = ("persistence", "champion_A", "champion_B", "hgb_pure", "routed_A")


class UpstreamError(RuntimeError):
    pass


def sha256_file(path: Path | str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


class Upstream:
    def __init__(self, run_dir: Path | str, *, expected: Mapping[str, str] = pins.UPSTREAM, config_sha256: str | None = pins.CONFIG_SHA256,
                 samples_file_sha256: str | None = pins.SAMPLES_FILE_SHA256, mode: str = "official"):
        self.dir = Path(run_dir)
        manifest_path = self.dir / "run_manifest.json"
        if not manifest_path.is_file():
            raise UpstreamError(f"thieu {manifest_path}")
        got = sha256_file(manifest_path)
        if got != expected["run_manifest_sha256"]:
            raise UpstreamError(f"run_manifest.json sai SHA: {got[:16]}… (can {expected['run_manifest_sha256'][:16]}…)")
        self.manifest = _json(manifest_path)
        m = self.manifest
        lineage = m.get("lineage") or {}
        problems = []
        if m.get("state") != "pass" or m.get("mode") != mode:
            problems.append(f"state={m.get('state')!r} mode={m.get('mode')!r}")
        if config_sha256 is not None and m.get("config_sha256") != config_sha256:
            problems.append("config_sha256 khac ghim")
        if lineage.get("delivery_id") != expected["delivery_id"] or lineage.get("aggregate_sha256") != expected["lineage_aggregate_sha256"]:
            problems.append(f"lineage {lineage.get('delivery_id')!r} khac ghim")
        if samples_file_sha256 is not None and (m.get("dataset") or {}).get("samples_file_sha256") != samples_file_sha256:
            problems.append("dataset.samples_file_sha256 khac ghim")
        if problems:
            raise UpstreamError("luot upstream khong khop ghim: " + "; ".join(problems))
        self.verified: dict[str, str] = {"run_manifest.json": got}

    def path(self, rel: str) -> Path:
        """Duong dan tep trong luot upstream, da kiem SHA theo `run_manifest.outputs`. Tu choi moi tep TEST."""
        if "test" in rel.lower():
            raise UpstreamError(f"goi Phase D khong doc tep TEST: {rel}")
        declared = (self.manifest.get("outputs") or {}).get(rel)
        if not declared:
            raise UpstreamError(f"{rel} khong co trong run_manifest.outputs")
        path = self.dir / rel
        if not path.is_file():
            raise UpstreamError(f"thieu tep upstream: {rel}")
        got = sha256_file(path)
        if got != declared:
            raise UpstreamError(f"{rel} sai SHA so voi run_manifest")
        self.verified[rel] = got
        return path

    def horizon(self, h: int, cfg: Mapping[str, Any]) -> dict[str, Any]:
        report = _json(self.path_report(h))
        tune_path, eval_path = self.path(f"h{h}_tune_lock.json"), self.path(f"h{h}_eval_lock.json")
        receipt_path = self.path(f"h{h}_val_pred_receipt.json")
        tune, ev, receipt = _json(tune_path), _json(eval_path), _json(receipt_path)
        if ev["tune_lock_sha256"] != sha256_file(tune_path) or ev["val_pred_receipt_sha256"] != sha256_file(receipt_path):
            raise UpstreamError(f"h{h}: eval_lock khong khop tune_lock/receipt")
        roles = {e["role"]: e for e in receipt["roles"]}
        sealed: dict[str, Path] = {}
        for role in ROLES_READ:
            if role not in roles:
                raise UpstreamError(f"h{h}: receipt thieu vai tro {role}")
            entry = roles[role]
            path = self.path(f"val_pred/h{h}/{entry['file']}")
            if sha256_file(path) != entry["sha256"]:
                raise UpstreamError(f"h{h}: {role} sai SHA so voi receipt")
            sealed[role] = path
        specs = ev["role_specs"]
        if specs["champion_A"]["routed"] or specs["champion_B"]["model"] != specs["champion_A"]["model"]:
            raise UpstreamError(f"h{h}: gia dinh champion_A khong routed va trung champion_B khong dung: {specs['champion_A']} / {specs['champion_B']}")
        models: dict[str, dict[str, Any]] = {}
        for role in pins.REPLAY_ROLES:
            name = specs[role]["model"]
            final = tune["finalists"].get(name)
            if not final or final.get("status") != "ok":
                raise UpstreamError(f"h{h}: vai tro {role} tro toi mo hinh {name!r} khong co trong finalists da khoa")
            family = final["family"]
            spec = cfg["tuning"]["families"][family]
            matrix = report["validation_table"][name]["matrix"]
            if matrix != "tree":
                raise UpstreamError(f"h{h}: {name} dung ma tran {matrix!r} (goi chi ho tro 'tree')")
            models[role] = {"model": name, "family": family, "kind": spec["kind"], "spec": spec, "params": dict(final["params"]), "matrix": matrix}
        routing = ev["routing"].get(specs["routed_A"]["model"], {})
        champion_candidates = [c for c in report["families"][models["champion_A"]["family"]]["candidates"] if c["candidate_id"] == models["champion_A"]["model"]]
        d4_folds = champion_candidates[0]["per_fold"] if champion_candidates else None
        return {"features": list(report["features"]["list"]), "features_sha256": report["features"]["sha256"], "models": models, "receipt": receipt,
                "sealed": sealed, "routing_use_model": dict(routing), "d4_champion_cv_per_fold": d4_folds, "d4_folds": report.get("folds")}

    def path_report(self, h: int) -> Path:
        return self.path(f"h{h}_report.json")
