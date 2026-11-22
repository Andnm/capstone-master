"""Artifact + don vi fit resume duoc + manifest chay (protocol muc 12/16; GPT 08 R1/R3).

Don vi fit `units/<h>/<label>/<fold|full>/seed<k>/`: dung DUNG 3 tep `pred_price.npy`, `weights.pt`, `preprocess.json` roi `unit.json` GHI SAU CUNG (identity RANG BUOC THU TU ID fit/score, bam tung tep,
trang thai). `read_valid` kiem: status complete, identity khop, tap tep CHINH XAC, ten tep khong chua duong dan, bam, vector du bao (float64 1-D, dung `n_score`, huu han, > 0), checkpoint (float32,
huu han, tong phan tu == n_params), preprocess (schema/dtype/shape/huu han). Don vi thieu/sai/du => KHONG la cache (chay lai tu dau, attempts.jsonl giu nguyen).
`COMPLETE` cua run: co schema (status, files KHONG rong, extra.identity, extra.stage, extra.semantic_status BAT BUOC) va `verify_run` so voi expected identity + danh sach artifact bat buoc theo stage;
moi duong dan liet ke phai nam trong run_dir (khong `..`, khong tuyet doi, khong reparse/symlink).
"""
from __future__ import annotations

import json
import os
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

import numpy as np
import torch

from .common import DLFailed, DLInvalid, atomic_write_json, canonical_json, sha256_file, sha256_json, utc_now

UNIT_FILE = "unit.json"
PRED_FILE = "pred_price.npy"
WEIGHTS_FILE = "weights.pt"
PREPROCESS_FILE = "preprocess.json"
UNIT_REQUIRED_FILES = frozenset({PRED_FILE, WEIGHTS_FILE, PREPROCESS_FILE})
STAGES = {"validation_complete": 1, "all_complete": 2}


# ------------------------------------------------------------------ checkpoint
def save_weights(path: Path | str, state_dict: Mapping[str, torch.Tensor]) -> str:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = {k: v.detach().to("cpu").contiguous() for k, v in state_dict.items()}
    tmp = path.with_suffix(".pt.tmp")
    torch.save(clean, tmp)
    tmp.replace(path)
    return sha256_file(path)


def load_weights(path: Path | str, expected_sha256: str, *, expected_shapes: Mapping[str, tuple[int, ...]] | None = None, expected_n_params: int | None = None) -> dict[str, torch.Tensor]:
    """Bam TRUOC khi nap; `weights_only=True` tuong minh; kiem kieu (float32), hinh dang, huu han, so tham so. Khong pickle lop, khong weights_only=False."""
    path = Path(path)
    if sha256_file(path) != expected_sha256:
        raise DLInvalid(f"bam checkpoint khong khop: {path}")
    obj = torch.load(path, map_location="cpu", weights_only=True)
    if not isinstance(obj, dict) or not obj:
        raise DLInvalid("checkpoint khong phai dict state_dict")
    total = 0
    for key, value in obj.items():
        if not isinstance(key, str) or not isinstance(value, torch.Tensor):
            raise DLInvalid(f"checkpoint: muc {key!r} khong phai tensor")
        if value.is_floating_point():
            if value.dtype != torch.float32:
                raise DLInvalid(f"checkpoint: {key} dtype {value.dtype} != float32")
            if not bool(torch.isfinite(value).all()):
                raise DLInvalid(f"checkpoint: {key} chua gia tri khong huu han")
            total += int(value.numel())
        if expected_shapes is not None and (key not in expected_shapes or tuple(value.shape) != tuple(expected_shapes[key])):
            raise DLInvalid(f"checkpoint: {key} hinh dang {tuple(value.shape)} khong khop")
    if expected_shapes is not None and set(obj) != set(expected_shapes):
        raise DLInvalid("checkpoint: tap khoa khac mo hinh")
    if expected_n_params is not None and total != int(expected_n_params):
        raise DLInvalid(f"checkpoint: tong tham so {total} != {expected_n_params}")
    return obj


def model_shapes(model: torch.nn.Module) -> dict[str, tuple[int, ...]]:
    return {k: tuple(v.shape) for k, v in model.state_dict().items()}


def validate_preprocess(obj: Any, *, expected_names: list[str] | None = None, expected_lineage_sha: str | None = None) -> dict[str, Any]:
    """preprocess.json: schema/dtype/shape/huu han; (tuy chon) khop thu tu cot va bam lineage."""
    if not isinstance(obj, dict):
        raise DLInvalid("preprocess: khong phai object")
    need = {"static_dim", "scaler", "names", "keep_mask", "lineage_sha256", "ratio_block", "category_domains", "fit_ids_ordered_sha256", "n_fit"}
    if not need <= set(obj):
        raise DLInvalid(f"preprocess: thieu khoa {sorted(need - set(obj))}")
    sc = obj["scaler"]
    for key in ("value_names", "mean", "std", "n_fit", "all_nan_in_fit"):
        if key not in sc:
            raise DLInvalid(f"preprocess.scaler thieu {key}")
    n = len(sc["value_names"])
    if not (len(sc["mean"]) == n and len(sc["std"]) == n and len(sc["n_fit"]) == n):
        raise DLInvalid("preprocess.scaler: chieu khong khop")
    mean, std = np.asarray(sc["mean"], dtype=np.float64), np.asarray(sc["std"], dtype=np.float64)
    if not (np.isfinite(mean).all() and np.isfinite(std).all() and (std > 0).all()):
        raise DLInvalid("preprocess.scaler: mean/std khong huu han hoac std <= 0")
    keep = obj["keep_mask"]
    names = obj["names"]
    if keep is not None:
        if len(keep) != len(names) or not all(isinstance(k, bool) for k in keep):
            raise DLInvalid("preprocess.keep_mask khong hop le")
        if int(sum(keep)) != int(obj["static_dim"]):
            raise DLInvalid("preprocess: static_dim != so cot giu")
    elif len(names) != int(obj["static_dim"]):
        raise DLInvalid("preprocess: static_dim != so ten cot")
    if expected_names is not None and list(names) != list(expected_names):
        raise DLInvalid("preprocess: thu tu cot khac luc dung")
    if expected_lineage_sha is not None and obj["lineage_sha256"] != expected_lineage_sha:
        raise DLInvalid("preprocess: lineage khac")
    return obj


def _safe_member(unit_dir: Path, name: str) -> Path:
    if not isinstance(name, str) or not name or "/" in name or "\\" in name or name in (".", "..") or Path(name).is_absolute():
        raise DLInvalid(f"ten tep khong an toan: {name!r}")
    p = unit_dir / name
    if p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction()):
        raise DLInvalid(f"tep la symlink/junction: {name}")
    if p.resolve().parent != unit_dir.resolve():
        raise DLInvalid(f"tep ngoai thu muc don vi: {name}")
    return p


class UnitStore:
    def __init__(self, root: Path | str):
        self.root = Path(root)
        self.last_reason = "chua co"

    def unit_dir(self, horizon: int, candidate: str, fold: int | str, seed: int) -> Path:
        return self.root / "units" / f"h{horizon}" / candidate / (f"fold{fold}" if fold != "full" else "full") / f"seed{seed}"

    def log_attempt(self, horizon: int, candidate: str, fold: int | str, seed: int, outcome: str, detail: Mapping[str, Any] | None = None) -> None:
        path = self.root / "attempts.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        line = canonical_json({"at_utc": utc_now(), "horizon": horizon, "candidate": candidate, "fold": fold, "seed": seed, "outcome": outcome, "detail": dict(detail or {})}) + "\n"
        with open(path, "ab") as handle:
            handle.write(line.encode("utf-8"))
            handle.flush()

    def next_attempt(self, horizon: int, candidate: str, fold: int | str, seed: int) -> int:
        """So lan da BAT DAU don vi nay (tu attempts.jsonl) + 1."""
        path = self.root / "attempts.jsonl"
        if not path.is_file():
            return 1
        n = 0
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("horizon") == horizon and rec.get("candidate") == candidate and rec.get("fold") == fold and rec.get("seed") == seed and rec.get("outcome") == "started":
                n += 1
        return n + 1

    def file_sha(self, horizon: int, candidate: str, fold: int | str, seed: int, name: str) -> str:
        """Bam CUA TEP THUC TE tren dia (khong tin gia tri tu khai) cua mot tep trong don vi; ten phai thuoc tap tep bat buoc."""
        if name not in UNIT_REQUIRED_FILES:
            raise DLInvalid(f"file_sha: ten tep khong hop le: {name!r}")
        return sha256_file(_safe_member(self.unit_dir(horizon, candidate, fold, seed), name))

    def write(self, horizon: int, candidate: str, fold: int | str, seed: int, *, identity: Mapping[str, Any], pred_price: np.ndarray, state_dict: Mapping[str, torch.Tensor],
              preprocess: Mapping[str, Any], metrics: Mapping[str, Any], seconds: float, attempt: int) -> Path:
        d = self.unit_dir(horizon, candidate, fold, seed)
        d.mkdir(parents=True, exist_ok=True)
        pred = np.asarray(pred_price, dtype=np.float64)
        if pred.ndim != 1 or len(pred) != int(identity["n_score"]) or not (np.isfinite(pred).all() and (pred > 0).all()):
            raise DLInvalid("write: vector du bao sai hinh dang/khong huu han/khong duong")
        tmp = d / (PRED_FILE + ".tmp")
        with open(tmp, "wb") as handle:
            np.save(handle, pred, allow_pickle=False)
        tmp.replace(d / PRED_FILE)
        weights_sha = save_weights(d / WEIGHTS_FILE, state_dict)
        pre_sha = atomic_write_json(d / PREPROCESS_FILE, dict(preprocess))
        body = {"status": "complete", "identity": dict(identity), "identity_sha256": sha256_json(dict(identity)),
                "files": {PRED_FILE: sha256_file(d / PRED_FILE), WEIGHTS_FILE: weights_sha, PREPROCESS_FILE: pre_sha}, "metrics": dict(metrics), "seconds": float(seconds),
                "attempt": int(attempt), "finished_at_utc": utc_now()}
        atomic_write_json(d / UNIT_FILE, body)                       # GHI SAU CUNG
        return d

    def read_valid(self, horizon: int, candidate: str, fold: int | str, seed: int, identity: Mapping[str, Any]) -> dict[str, Any] | None:
        """Don vi hop le (day du + khop + bam) hoac None (ly do o `last_reason`)."""
        d = self.unit_dir(horizon, candidate, fold, seed)
        unit = d / UNIT_FILE
        self.last_reason = "chua co"
        if not unit.is_file():
            return None
        try:
            body = json.loads(unit.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.last_reason = "unit.json hong"
            return None
        try:
            if body.get("status") != "complete":
                raise DLInvalid(f"status={body.get('status')}")
            if body.get("identity_sha256") != sha256_json(dict(identity)) or sha256_json(body.get("identity", {})) != body.get("identity_sha256"):
                raise DLInvalid("identity khong khop")
            files = body.get("files")
            if not isinstance(files, dict) or set(files) != UNIT_REQUIRED_FILES:
                raise DLInvalid(f"tap tep sai/thieu: {sorted(files) if isinstance(files, dict) else files}")
            for name, sha in files.items():
                p = _safe_member(d, name)
                if not p.is_file() or sha256_file(p) != sha:
                    raise DLInvalid(f"tep {name} thieu/sai bam")
            pred = np.load(d / PRED_FILE, allow_pickle=False)
            if pred.dtype != np.float64 or pred.ndim != 1 or len(pred) != int(identity["n_score"]):
                raise DLInvalid(f"vector du bao sai dtype/hinh dang/do dai ({pred.dtype}, {pred.shape}, can {identity['n_score']})")
            if not (np.isfinite(pred).all() and (pred > 0).all()):
                raise DLInvalid("vector du bao khong huu han hoac khong duong")
            n_params = body.get("metrics", {}).get("n_params")
            if not isinstance(n_params, int) or n_params <= 0:
                raise DLInvalid("thieu n_params")
            load_weights(d / WEIGHTS_FILE, files[WEIGHTS_FILE], expected_n_params=n_params)
            pre = json.loads((d / PREPROCESS_FILE).read_text(encoding="utf-8"))
            validate_preprocess(pre)
            if pre["static_dim"] != body["metrics"].get("static_dim") or pre["fit_ids_ordered_sha256"] != identity.get("fit_ids_ordered_sha256"):
                raise DLInvalid("preprocess khong khop unit/identity")
            seconds = float(body.get("seconds", 0.0))
            if not (seconds >= 0 and np.isfinite(seconds)):
                raise DLInvalid("seconds khong hop le")
        except (DLInvalid, OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            self.last_reason = str(exc) if isinstance(exc, DLInvalid) else f"{type(exc).__name__}: {exc}"
            return None
        body["pred_price"] = pred
        body["preprocess"] = pre
        body["dir"] = str(d)
        return body


# ------------------------------------------------------------------ run COMPLETE / verify
def _contained(run_dir: Path, rel: str) -> Path:
    pure = PurePosixPath(rel)
    if not rel or pure.is_absolute() or ".." in pure.parts or "\\" in rel or ":" in rel:
        raise DLInvalid(f"duong dan COMPLETE khong an toan: {rel!r}")
    p = run_dir.joinpath(*pure.parts)
    cur = run_dir
    for part in pure.parts:
        cur = cur / part
        if cur.is_symlink() or (hasattr(cur, "is_junction") and cur.is_junction()):
            raise DLInvalid(f"duong dan COMPLETE di qua symlink/junction: {rel}")
    if run_dir.resolve() not in p.resolve().parents and p.resolve() != run_dir.resolve():
        raise DLInvalid(f"duong dan COMPLETE ra ngoai run_dir: {rel}")
    return p


def write_complete(run_dir: Path | str, files: list[Path | str], *, extra: Mapping[str, Any]) -> str:
    """COMPLETE ghi SAU CUNG. `extra` BAT BUOC co `semantic_status`; neu complete thi phai co `stage` + `identity`; files khong rong."""
    run_dir = Path(run_dir)
    if "semantic_status" not in extra:
        raise DLInvalid("write_complete: extra.semantic_status bat buoc")
    if not files:
        raise DLInvalid("write_complete: danh sach tep rong")
    listing = {}
    for f in files:
        p = Path(f)
        listing[str(p.relative_to(run_dir)).replace("\\", "/")] = sha256_file(p)
    if extra["semantic_status"] == "complete" and (extra.get("stage") not in STAGES or not isinstance(extra.get("identity"), dict)):
        raise DLInvalid("write_complete: semantic complete can extra.stage hop le va extra.identity")
    body = {"status": "complete", "files": listing, "extra": dict(extra), "at_utc": utc_now()}
    return atomic_write_json(run_dir / "COMPLETE", body)


def archive_complete(run_dir: Path | str) -> Path | None:
    """Giu COMPLETE cu lam lich su (`COMPLETE.prev.<utc>.json`) khi tiep tuc stage: khong xoa."""
    run_dir = Path(run_dir)
    src = run_dir / "COMPLETE"
    if not src.is_file():
        return None
    dst = run_dir / f"COMPLETE.prev.{utc_now().replace(':', '')}.json"
    os.replace(src, dst)
    return dst


def required_run_files(horizon: int, stage: str) -> list[str]:
    h = int(horizon)
    common = [f"h{h}_report.json", f"h{h}_cv_scores.json", f"h{h}_evaluation_validation.parquet", "EVAL_LOCK.json", "TRAIN_STATUS.json", "config_resolved.json", "environment_resolved.json",
              "feature_lineage.json", "vocab.json", "RUN_IDENTITY.json"]
    if STAGES[stage] >= 2:
        common += ["TEST_EXPOSURE.json", f"h{h}_evaluation_test.parquet", f"h{h}_test_block.json", f"h{h}_test_receipt.json"]
    return common


def verify_complete(run_dir: Path | str, *, expected_identity: Mapping[str, Any] | None = None, required_stage: str | None = None, horizon: int | None = None) -> dict[str, Any]:
    """Kiem COMPLETE: schema, semantic complete BAT BUOC, files khong rong + chua artifact bat buoc theo stage, duong dan chua trong run_dir, bam tung tep, identity (neu co expected), stage >= yeu cau."""
    run_dir = Path(run_dir)
    path = run_dir / "COMPLETE"
    if not path.is_file():
        raise DLFailed("COMPLETE thieu")
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise DLInvalid(f"COMPLETE hong: {exc}") from exc
    if body.get("status") != "complete":
        raise DLFailed("COMPLETE: status khong phai complete")
    files = body.get("files")
    if not isinstance(files, dict) or not files:
        raise DLInvalid("COMPLETE: files rong/thieu (khong co tep nao duoc xac nhan)")
    extra = body.get("extra")
    if not isinstance(extra, dict) or "semantic_status" not in extra:
        raise DLInvalid("COMPLETE: thieu extra.semantic_status")
    if extra["semantic_status"] != "complete":
        raise DLFailed(f"COMPLETE hop le ve byte nhung semantic_status={extra['semantic_status']} (khong la cache thanh cong)")
    stage = extra.get("stage")
    if stage not in STAGES or not isinstance(extra.get("identity"), dict):
        raise DLInvalid("COMPLETE: thieu/khong hop le extra.stage hoac extra.identity")
    for rel, sha in files.items():
        p = _contained(run_dir, rel)
        if not p.is_file() or sha256_file(p) != sha:
            raise DLFailed(f"COMPLETE: tep {rel} thieu/sai bam")
    h = horizon if horizon is not None else extra["identity"].get("horizon")
    if h is None:
        raise DLInvalid("COMPLETE: thieu horizon")
    missing = [r for r in required_run_files(int(h), stage) if r not in files]
    if missing:
        raise DLInvalid(f"COMPLETE: thieu artifact bat buoc cho stage {stage}: {missing}")
    if required_stage is not None:
        if required_stage not in STAGES:
            raise DLInvalid(f"stage yeu cau khong biet: {required_stage}")
        if STAGES[stage] < STAGES[required_stage]:
            raise DLFailed(f"COMPLETE o stage {stage} < yeu cau {required_stage}: phai tiep tuc stage con thieu")
    if expected_identity is not None:
        diff = sorted(k for k in expected_identity if extra["identity"].get(k) != expected_identity[k])
        if diff:
            raise DLInvalid(f"COMPLETE: identity khac expected o cac khoa {diff}")
    return body
