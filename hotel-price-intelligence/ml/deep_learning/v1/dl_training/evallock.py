"""EVAL_LOCK (protocol muc 9): khoa danh sach mo hinh dang ky + bam checkpoint/cau hinh TRUOC khi mo test-target reader.

`verify_lock` doc NOI DUNG tep (khong chi `exists()`): tinh lai bam, kiem truong, kiem bam tung checkpoint tren dia, kiem gia tri `validation_status`, kiem khong co `test_scored` trong TEST_EXPOSURE
(test chi cham MOT lan). Chi `verify_lock` tao duoc `VerifiedLock` (token rieng) - reader test yeu cau doi tuong nay.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from .common import DLFailed, DLInvalid, atomic_write_json, sha256_file, sha256_json, utc_now

LOCK_VERSION = 1
LOCK_NAME = "EVAL_LOCK.json"
EXPOSURE_NAME = "TEST_EXPOSURE.json"
_TOKEN = object()


@dataclass(frozen=True)
class VerifiedLock:
    horizon: int
    config_sha256: str
    samples_sha256: str
    registered_models: tuple[str, ...]
    lock_sha256: str
    _token: object = None

    def __post_init__(self) -> None:
        if self._token is not _TOKEN:
            raise DLInvalid("VerifiedLock chi duoc tao boi verify_lock()")


def write_lock(path: Path | str, *, horizon: int, config_sha256: str, samples_sha256: str, registered_models: Mapping[str, Mapping[str, Any]], validation_ids_sha256: str,
               validation_complete: bool, extra: Mapping[str, Any] | None = None) -> str:
    """`registered_models`: ten -> {kind, alias_of?, checkpoints: {ten_tep_tuong_doi: sha256}}. Tra `lock_sha256`."""
    if not registered_models:
        raise DLInvalid("EVAL_LOCK: danh sach mo hinh rong")
    body = {"lock_version": LOCK_VERSION, "horizon": int(horizon), "config_sha256": config_sha256, "samples_sha256": samples_sha256,
            "registered_models": {k: dict(v) for k, v in sorted(registered_models.items())}, "validation_ids_sha256": validation_ids_sha256,
            "validation_status": "validation_scored_complete" if validation_complete else "validation_incomplete", "created_at_utc": utc_now(), "extra": dict(extra or {})}
    body["lock_sha256"] = sha256_json(body)
    atomic_write_json(path, body)
    return body["lock_sha256"]


def write_lock_idempotent(path: Path | str, *, horizon: int, config_sha256: str, samples_sha256: str, registered_models: Mapping[str, Mapping[str, Any]], validation_ids_sha256: str,
                          validation_complete: bool, extra: Mapping[str, Any] | None = None) -> str:
    """Neu EVAL_LOCK da ton tai: noi dung (tru created_at) PHAI trung => giu nguyen tep cu (khong ghi de, bam khong doi); khac => DLInvalid (khong sua lock sau khi da khoa)."""
    path = Path(path)
    if path.is_file():
        old = json.loads(path.read_text(encoding="utf-8"))
        want = {"horizon": int(horizon), "config_sha256": config_sha256, "samples_sha256": samples_sha256, "registered_models": {k: dict(v) for k, v in sorted(registered_models.items())},
                "validation_ids_sha256": validation_ids_sha256, "validation_status": "validation_scored_complete" if validation_complete else "validation_incomplete", "extra": dict(extra or {})}
        have = {k: old.get(k) for k in want}
        if sha256_json(want) != sha256_json(have):
            raise DLInvalid("EVAL_LOCK da ton tai voi noi dung khac - khong ghi de (don vi fit/cau hinh doi sau khi khoa)")
        return str(old["lock_sha256"])
    return write_lock(path, horizon=horizon, config_sha256=config_sha256, samples_sha256=samples_sha256, registered_models=registered_models, validation_ids_sha256=validation_ids_sha256,
                      validation_complete=validation_complete, extra=extra)


def exposure_events(lock_path: Path | str) -> list[dict[str, Any]]:
    """Su kien phoi nhiem test da ghi (TEST_EXPOSURE.json canh lock); rong neu chua co tep."""
    path = Path(lock_path).parent / EXPOSURE_NAME
    if not path.is_file():
        return []
    return list(json.loads(path.read_text(encoding="utf-8")).get("events", []))


def verify_lock(path: Path | str, *, horizon: int, config_sha256: str, samples_sha256: str, base_dir: Path | str | None = None, baseline_dir: Path | str | None = None,
                baseline_fingerprint_fn: Callable[[Path], dict[str, Any]] | None = None, allow_scored: bool = False) -> VerifiedLock:
    """`allow_scored=True` CHI cho duong hoan tat tu artifact da commit (khong doc lai raw test): khong lam mat kiem noi dung/bam checkpoint/fingerprint, chi bo kiem 'da cham'."""
    path = Path(path)
    if not path.is_file():
        raise DLFailed(f"EVAL_LOCK thieu: {path}")
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DLInvalid(f"EVAL_LOCK khong doc duoc: {exc}") from exc
    declared = body.get("lock_sha256")
    check = {k: v for k, v in body.items() if k != "lock_sha256"}
    if declared != sha256_json(check):
        raise DLInvalid("EVAL_LOCK: bam noi dung khong khop (tep bi sua)")
    if body.get("lock_version") != LOCK_VERSION:
        raise DLInvalid("EVAL_LOCK: phien ban khong ho tro")
    if body.get("horizon") != int(horizon) or body.get("config_sha256") != config_sha256 or body.get("samples_sha256") != samples_sha256:
        raise DLInvalid("EVAL_LOCK: horizon/config/dataset khong khop voi run hien tai")
    if body.get("validation_status") != "validation_scored_complete":
        raise DLFailed("EVAL_LOCK: validation chua cham xong - khong duoc mo test")
    models = body.get("registered_models")
    if not isinstance(models, dict) or not models:
        raise DLInvalid("EVAL_LOCK: registered_models rong")
    base = Path(base_dir) if base_dir else path.parent
    for name, spec in models.items():
        for rel, expected in (spec.get("checkpoints") or {}).items():
            target = base / rel
            if not target.is_file():
                raise DLFailed(f"EVAL_LOCK: checkpoint thieu cho {name}: {rel}")
            if sha256_file(target) != expected:
                raise DLInvalid(f"EVAL_LOCK: bam checkpoint khong khop cho {name}: {rel}")
    locked_baseline = (body.get("extra") or {}).get("baseline_snapshot")
    if baseline_dir is not None:
        if not locked_baseline or baseline_fingerprint_fn is None:
            raise DLInvalid("EVAL_LOCK: thieu fingerprint baseline_snapshot hoac ham kiem")
        got = baseline_fingerprint_fn(Path(baseline_dir))
        diff = sorted(k for k in locked_baseline if got.get(k) != locked_baseline[k])
        if diff:
            raise DLInvalid(f"EVAL_LOCK: baseline snapshot doi sau khi khoa (truoc khi doc test): {diff}")
    if not allow_scored and any(e.get("event") == "test_scored" and e.get("horizon") == int(horizon) for e in exposure_events(path)):
        raise DLFailed("test da duoc cham mot lan cho horizon nay (TEST_EXPOSURE) - khong cham lai")
    return VerifiedLock(horizon=int(horizon), config_sha256=config_sha256, samples_sha256=samples_sha256, registered_models=tuple(sorted(models)), lock_sha256=declared, _token=_TOKEN)


def record_exposure(lock_path: Path | str, event: str, horizon: int, detail: Mapping[str, Any] | None = None) -> None:
    """Ghi them (append-only theo ban ghi) su kien phoi nhiem test: `test_read_started`, `test_scored`, ..."""
    path = Path(lock_path).parent / EXPOSURE_NAME
    data = {"events": []}
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
    data["events"].append({"event": event, "horizon": int(horizon), "at_utc": utc_now(), "detail": dict(detail or {})})
    atomic_write_json(path, data)
