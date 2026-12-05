"""Duong doc cho trinh chay Colab va buoc dung snapshot xem thu: kiem lai ca luot tra ve (dinh danh, mau so, SHA moi tep, cong, quyen, bundle) roi moi tra thu muc bundle.

Fail-closed: gia tri mong doi mac dinh la cua luot that (`pins.EXPECTED`); ma lineage cua goi da ky phai duoc truyen vao. Khong nap tep mo hinh.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from diag_d1 import pins as d1
from diag_d1.upstream import sha256_file
from training.v3_contract import feature_list_sha256

from . import pins
from .compare14 import MODELS, STATUSES
from .runner import MANIFEST

BUNDLES = {pins.EXPORT_ROLE: ("bundle", "joblib", "hgb"), pins.XGB_ROLE: (pins.XGB_BUNDLE, "booster.json", "xgb")}


class NotGranted(RuntimeError):
    pass


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise NotGranted(message)


def _check_gate(name: str, gate: Mapping[str, Any], rtol: float, n_rows: int) -> None:
    _require(gate["n"] == n_rows, f"cong {name}: {gate['n']} hang, luot that co {n_rows}")
    _require(gate["rtol"] == rtol and gate["pass"] == (gate["n_over"] == 0) and (not gate["pass"] or gate["max_rel_diff"] <= rtol), f"cong {name} khong nhat quan: {gate}")


def _check_files(run: Path, declared: Mapping[str, str]) -> None:
    actual = {p.relative_to(run).as_posix() for p in run.rglob("*") if p.is_file() and p.name != MANIFEST}
    _require(actual == set(declared), f"tap tep khac manifest: thieu {sorted(set(declared) - actual)}, thua {sorted(actual - set(declared))}")
    for rel, digest in declared.items():
        _require(sha256_file(run / rel) == digest, f"{rel}: sai SHA")
    _require("SUMMARY.md" in declared, "thieu SUMMARY.md")


def _check_comparison(manifest: Mapping[str, Any], declared: Mapping[str, str], expected: Mapping[str, Any]) -> None:
    comparison, rows = manifest["comparison"], expected["validation_rows"]
    status = comparison.get("status")
    _require(status in STATUSES, f"trang thai so sanh la: {status!r}")
    _require((status == "not_run") != bool(manifest["replay"]["gates"][pins.PERSISTENCE_ROLE]["pass"]), f"trang thai so sanh {status!r} khong khop cong persistence")
    read = bool(manifest["exposure"]["validation_labels_read"])
    _require(not read or pins.READ_MARKER in declared, "da doc nhan validation nhung thieu dau moc")
    if status != "ok":
        _require(comparison.get("results") is None, f"so sanh {status!r} khong duoc kem ket qua")
        return
    _require(read and (comparison.get("reproduction") or {}).get("pass"), "so sanh 'ok' nhung khong tai lap duoc so official")
    _require((comparison.get("donor") or {}).get("model") == expected["donor_model"], f"donor XGBoost la: {(comparison.get('donor') or {}).get('model')!r}")
    aligned = comparison["alignment"]
    _require(aligned["n_rows"] == rows and set(aligned["row_keys_sha256"].values()) == {expected["row_keys_sha256"]} and len(aligned["row_keys_sha256"]) == 4,
             "hang cua cac nguon so sanh khong khop receipt")
    results = comparison["results"]
    _require(results["population"]["n_rows"] == rows and set(results["models"]) == set(MODELS) and all(m["n"] == rows for m in results["models"].values())
             and sum(d["n"] for d in results["per_date"]) == rows, "ket qua so sanh khong dung mau so")
    _require(pins.COMPARE_PRED in declared, "thieu tep du doan cua mo hinh thu nghiem")
    _check_gate("reload thu nghiem", comparison["reload"], d1.RELOAD_RTOL, rows)


def _check_bundle(run: Path, role: str, granted: bool, model: str | None, declared: Mapping[str, str], expected: Mapping[str, Any]) -> None:
    folder, suffix, kind = BUNDLES[role]
    prefix = f"h{pins.HORIZON}/{folder}/"
    present = {rel for rel in declared if rel.startswith(prefix)}
    if not granted:
        _require(not present, f"{role} khong duoc cap nhung co tep trong {prefix}")
        return
    spec_rel, model_rel = f"{prefix}{role}.spec.json", f"{prefix}{role}.{suffix}"
    _require(present == {spec_rel, model_rel}, f"{role}: bundle phai co dung {spec_rel} va {model_rel}; co {sorted(present)}")
    spec = json.loads((run / spec_rel).read_text(encoding="utf-8"))
    _require(spec["role"] == role and spec["model"] == model and spec["kind"] == kind and spec["model_file"] == f"{role}.{suffix}"
             and spec["model_sha256"] == declared[model_rel] and feature_list_sha256(spec["features"]) == expected["features_sha256"], f"{role}: dac ta bundle khong khop")


def verify(run: Path | str, *, lineage_aggregate: str, expected: Mapping[str, Any] = pins.EXPECTED) -> dict[str, Any]:
    run = Path(run)
    manifest = json.loads((run / MANIFEST).read_text(encoding="utf-8"))
    _require(manifest.get("schema") == pins.SCHEMA and manifest.get("family") == pins.FAMILY and manifest.get("state") == "pass" and manifest.get("horizon") == pins.HORIZON,
             f"{run}: khong phai luot preview_x1 da pass")
    got = (manifest.get("delivery") or {}).get("lineage_aggregate_sha256")
    _require(lineage_aggregate and got == lineage_aggregate, f"luot ket qua thuoc ban ma khac: {str(got)[:16]}…")
    dataset = manifest.get("dataset") or {}
    for key in ("dataset_name", "samples_file_sha256"):
        _require(dataset.get(key) == expected[key], f"dataset cua luot khac: {key}={dataset.get(key)!r}")
    declared = manifest.get("outputs") or {}
    _check_files(run, declared)
    model, replay, rows = manifest["model"], manifest["replay"], expected["validation_rows"]
    _require(model["model"] == pins.MODEL and model["n_train"] == expected["train_rows"] and model["features_sha256"] == expected["features_sha256"],
             f"mo hinh/TRAIN cua luot khong khop: {model.get('model')} / {model.get('n_train')} hang")
    _require(replay["row_keys_sha256"] == expected["row_keys_sha256"] and replay["rtol"] == pins.REPLAY_RTOL, "khoa validation/nguong replay khong khop receipt")
    gates, reload = replay["gates"], replay["reload"]
    _require(set(gates) == {pins.PERSISTENCE_ROLE, *pins.SEALED_ROLES}, f"tap cong replay la: {sorted(gates)}")
    for name, gate in gates.items():
        _check_gate(name, gate, pins.REPLAY_RTOL, rows)
    replayed = all(g["pass"] for g in gates.values())
    _require(bool(reload) == replayed, "cong nap lai phai co dung khi va chi khi replay dat")
    if reload:
        _check_gate("reload", reload, d1.RELOAD_RTOL, rows)
    _require(manifest["exposure"]["test_rows_read"] is False and not any("test" in r["splits"] for r in manifest["reads"]), "luot da doc hang TEST")
    _check_comparison(manifest, declared, expected)
    comparison, grants = manifest["comparison"], manifest.get("grants") or {}
    _require(set(grants) == set(BUNDLES), f"tap quyen khong dung dang: {sorted(grants)}")
    want = {pins.EXPORT_ROLE: bool(replayed and reload["pass"]), pins.XGB_ROLE: bool(comparison["status"] == "ok" and comparison["reload"]["pass"])}
    names = {pins.EXPORT_ROLE: pins.MODEL, pins.XGB_ROLE: expected["donor_model"]}
    for role, granted in want.items():
        _require(grants[role]["bundle"] == granted, f"quyen bundle {role} khong khop cong")
        _check_bundle(run, role, granted, names[role], declared, expected)
    return manifest


def bundle(run: Path | str, role: str = pins.EXPORT_ROLE, *, lineage_aggregate: str, expected: Mapping[str, Any] = pins.EXPECTED) -> tuple[Path, dict[str, Any]]:
    """(thu muc bundle, dac ta). `pipeline_fixed` = mo hinh gan voi bang official; `experimental_xgb_abs` = thu nghiem. Raise neu khong duoc cap."""
    _require(role in BUNDLES, f"vai tro khong biet: {role!r}")
    run = Path(run)
    manifest = verify(run, lineage_aggregate=lineage_aggregate, expected=expected)
    _require(manifest["grants"][role]["bundle"], f"bundle {role} khong duoc cap")
    folder = run / f"h{pins.HORIZON}" / BUNDLES[role][0]
    return folder, json.loads((folder / f"{role}.spec.json").read_text(encoding="utf-8"))
