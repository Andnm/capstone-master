"""Phan A: fit lai h14 FIXED tren dung hang TRAIN, so voi du doan validation da niem phong (cong replay), xuat va nap lai bundle.
Phan B (`compare14`): so voi XGBoost absolute error tren validation h14.

Phan A chi doc nhan TRAIN; validation chi cot khong-nhan, sap theo khoa cua tep du doan niem phong. Phan B doc them nhan validation h14.
Khong doc split test. Replay TRUOT la mot ket qua hop le: khong cap bundle, luot van ket thuc `pass`.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import platform
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import pandas as pd

from diag_d1.bundle import export_bundle, verify_reload
from diag_d1.data import DiagData
from diag_d1.replay import ReplayDataError, fit, predict_price, relative_diff, sealed_price
from diag_d1.upstream import sha256_file
from reg_v4.locks import KEY_COLUMNS, aligned_to, row_key_hash
from training.encoder import TreeEncoder
from training.target import to_target
from training.v3_contract import feature_list_sha256

from . import pins
from .compare14 import run_comparison
from .upstream14 import FixedUpstream

MANIFEST = "run_manifest.json"


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_json(path: Path, obj: Any) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_bytes((json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8"))


def _comparison_lines(comparison: Mapping[str, Any]) -> list[str]:
    lines = [f"## So với XGBoost absolute error (validation h{pins.HORIZON}, hồi cứu)", ""]
    if comparison["status"] != "ok":
        return lines + [f"Không có số so sánh: `{comparison['status']}` — {comparison['reason']}", ""]
    result = comparison["results"]
    population, paired = result["population"], result["paired"]
    lines += [f"Cùng TRAIN h{pins.HORIZON}, cùng {population['n_rows']} hàng validation ({population['n_hotels']} khách sạn, {population['n_dates']} ngày quan sát). "
              f"XGBoost dùng cấu hình `{comparison['donor']['model']}` chọn trên fold TRAIN h{pins.DONOR_HORIZON}; đây là so hai cấu hình đã khóa trước, không phải tune riêng h{pins.HORIZON}.",
              "", "| phương án | MAE (VND/đêm) | lift so với giữ nguyên giá | CI95 (cụm khách sạn) |", "|---|---|---|---|"]
    for name, got in result["models"].items():
        low, high = got["lift_vnd_ci95_hotel"]
        lines.append(f"| {name} | {got['mae_vnd']:.0f} | {got['lift_vnd']:+.3%} | [{low:+.3%}; {high:+.3%}] |")
    low, high = paired["ci95_hotel"]
    lines += ["", f"Chênh MAE ghép đôi HGB − XGBoost: {paired['mae_diff_vnd_hgb_minus_xgb']:.0f} VND [{low:.0f}; {high:.0f}] (số dương: XGBoost sai ít hơn).",
              f"Bundle thử nghiệm `{pins.XGB_ROLE}`, nạp lại: **{'đạt' if comparison['reload']['pass'] else 'TRƯỢT'}**.", ""]
    return lines


def _summary(manifest: Mapping[str, Any]) -> str:
    replay, grant = manifest["replay"], manifest["grants"][pins.EXPORT_ROLE]["bundle"]
    lines = ["# preview_x1 — xuất mô hình xem thử", "", f"Horizon {pins.HORIZON} ngày, mô hình `{pins.MODEL}` (cấu hình cố định, lượt official).",
             "Phần xuất mô hình chỉ đọc nhãn TRAIN; phần so sánh đọc thêm nhãn validation. Không đọc hàng TEST.", "",
             "| phép so | số hàng | sai số tương đối lớn nhất | đạt |", "|---|---|---|---|"]
    lines += [f"| {role} | {gate['n']} | {gate['max_rel_diff']:.3g} | {'đạt' if gate['pass'] else 'TRƯỢT'} |" for role, gate in replay["gates"].items()]
    reload = replay.get("reload")
    lines.append(f"| nạp lại bundle | {reload['n']} | {reload['max_rel_diff']:.3g} | {'đạt' if reload['pass'] else 'TRƯỢT'} |" if reload else "| nạp lại bundle | – | – | không chạy |")
    lines += ["", f"Bundle `{pins.EXPORT_ROLE}`: **{'cấp' if grant else 'không cấp'}**.", ""]
    return "\n".join(lines + _comparison_lines(manifest["comparison"]))


def _execute(stage: Path, manifest: dict[str, Any], *, samples_path: Path, upstream: FixedUpstream, cfg: Mapping[str, Any], features: Sequence[str],
             read_marker_dir: Path | None, log: Callable[[str], None]) -> None:
    up = upstream.fixed_horizon(cfg)
    features = list(features)
    if up["features"] != features or up["features_sha256"] != feature_list_sha256(features):
        raise ReplayDataError("danh sach feature cua dataset khac luot upstream")
    seed = int(cfg["seed"])
    data = DiagData(samples_path, pins.HORIZON, cfg)
    train = data.train()
    if len(train) != up["train_rows"]:
        raise ReplayDataError(f"so hang TRAIN {len(train)} khac luot upstream {up['train_rows']}")
    keys = pd.read_parquet(up["sealed"][pins.SEALED_ROLES[0]], columns=list(KEY_COLUMNS))
    receipt = up["receipt"]
    if len(keys) != int(receipt["n_rows"]) or row_key_hash(keys) != receipt["row_keys_sha256"]:
        raise ReplayDataError(f"khoa validation ({len(keys)} hang) khong trung receipt ({receipt['n_rows']})")
    rows, _ = data.validation_all_rows()
    validation = aligned_to(rows, keys)
    if validation["current_price"].isna().any():
        raise ReplayDataError("co khoa niem phong khong tim thay trong dataset")
    encoder = TreeEncoder(features)
    x_train, x_val = encoder.transform(train).to_numpy(float), encoder.transform(validation).to_numpy(float)
    z_train = to_target(train["y_true"], train["current_price"], "log_ratio")
    current = validation["current_price"].to_numpy(float)
    info = up["model"]
    log(f"h{pins.HORIZON}: train {len(train)} · validation {len(validation)} hang (khop receipt) · {x_train.shape[1]} feature")
    estimator, seconds = fit(info, seed, x_train, z_train)
    price = predict_price(estimator, x_val, current, f"h{pins.HORIZON} {info['model']}")
    gates = {pins.PERSISTENCE_ROLE: relative_diff(current, sealed_price(up["sealed"][pins.PERSISTENCE_ROLE], keys), pins.REPLAY_RTOL)}
    for role in pins.SEALED_ROLES:
        gates[role] = relative_diff(price, sealed_price(up["sealed"][role], keys), pins.REPLAY_RTOL)
    for role, gate in gates.items():
        log(f"replay {role}: {'dat' if gate['pass'] else 'TRUOT'} (max rel {gate['max_rel_diff']:.3g}, vuot {gate['n_over']}/{gate['n']})")
    replayed = all(gate["pass"] for gate in gates.values())
    reload = None
    if replayed:
        candidate = stage / f"h{pins.HORIZON}" / "bundle_candidate"
        export_bundle(estimator, pins.EXPORT_ROLE, info, features, seed, candidate)
        reload = verify_reload(candidate, pins.EXPORT_ROLE, x_val, current, price)
        candidate.rename(candidate.with_name("bundle" if reload["pass"] else "bundle_rejected"))
        log(f"nap lai bundle: {'dat' if reload['pass'] else 'TRUOT'} (max rel {reload['max_rel_diff']:.3g})")
    if any(r["labels"] and tuple(r["splits"]) != ("train",) for r in data.reads()):
        raise RuntimeError(f"phan xuat mo hinh doc nhan ngoai TRAIN: {data.reads()}")
    comparison = run_comparison(stage, persistence_gate=gates[pins.PERSISTENCE_ROLE], log=log, upstream=upstream, up=up, data=data, cfg=cfg, features=features,
                                keys=keys, x_train=x_train, z_train=z_train, x_val=x_val, current=current, marker_dir=read_marker_dir)
    reads = [{**r, "splits": list(r["splits"])} for r in data.reads()]
    if any("test" in r["splits"] for r in reads) or any(r["labels"] and r["splits"] not in (["train"], ["validation"]) for r in reads):
        raise RuntimeError(f"nhat ky doc vuot pham vi: {reads}")
    manifest["replay"] = {"rtol": pins.REPLAY_RTOL, "row_keys_sha256": receipt["row_keys_sha256"], "gates": gates, "reload": reload}
    manifest["model"] = {k: info[k] for k in ("model", "family", "kind", "params", "matrix")} | {"seed": seed, "donor_horizon": up["donor_horizon"], "n_train": int(len(train)),
                                                                                                "fit_seconds": seconds, "features_sha256": up["features_sha256"]}
    manifest["comparison"] = comparison
    manifest["grants"] = {pins.EXPORT_ROLE: {"bundle": bool(replayed and reload and reload["pass"])},
                          pins.XGB_ROLE: {"bundle": bool(comparison["status"] == "ok" and comparison["reload"]["pass"])}}
    manifest["reads"] = reads
    manifest["exposure"] = {"train_labels_read": True, "validation_labels_read": any(r["labels"] and r["splits"] == ["validation"] for r in reads), "test_rows_read": False}
    manifest["upstream_verified_files"] = dict(upstream.verified)


def run_preview(*, samples_path: Path, upstream: FixedUpstream, cfg: Mapping[str, Any], features: Sequence[str], out_dir: Path, delivery: Mapping[str, Any] | None = None,
                environment: Mapping[str, Any] | None = None, dataset: Mapping[str, Any] | None = None, read_marker_dir: Path | None = None,
                log: Callable[[str], None] = print) -> dict[str, Any]:
    out_dir = Path(out_dir)
    if out_dir.exists():
        raise FileExistsError(f"thu muc ket qua da ton tai: {out_dir}")
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    stage = out_dir.parent / f".{out_dir.name}.tmp-{uuid.uuid4().hex[:8]}"
    stage.mkdir()
    manifest: dict[str, Any] = {"schema": pins.SCHEMA, "family": pins.FAMILY, "horizon": pins.HORIZON, "delivery": dict(delivery or {}), "state": "running",
                                "started_at": _now(), "finished_at": None, "error": None, "dataset": dict(dataset or {}), "environment": dict(environment or {}),
                                "machine": {"platform": platform.platform(), "cpu_count": os.cpu_count(), "python": platform.python_version()}, "outputs": {}}
    write_json(stage / MANIFEST, manifest)
    try:
        _execute(stage, manifest, samples_path=Path(samples_path), upstream=upstream, cfg=cfg, features=features, read_marker_dir=read_marker_dir, log=log)
        (stage / "SUMMARY.md").write_text(_summary(manifest), encoding="utf-8", newline="\n")
        manifest["outputs"] = {p.relative_to(stage).as_posix(): sha256_file(p) for p in sorted(stage.rglob("*")) if p.is_file() and p.name != MANIFEST}
        manifest.update(state="pass", finished_at=_now())
        write_json(stage / MANIFEST, manifest)
        os.rename(stage, out_dir)
    except BaseException as exc:
        manifest.update(state="fail", finished_at=_now(), error=f"{type(exc).__name__}: {exc}"[:2000])
        try:
            write_json(stage / MANIFEST, manifest)
            os.rename(stage, out_dir.parent / f"{out_dir.name}.failed-{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}")
        except OSError:
            pass
        raise
    return manifest
