"""Khoa trinh tu truy cap du lieu cho train-v4 (B1 §4, PLAN-LOCK §5, GPT 30 M1): TRAIN -> TUNE-LOCK -> validation -> EVAL-LOCK -> test_lock -> TEST (mot lan).

`SplitAccess(source)`: `source` co API theo MUC DICH (`train`, `validation`, `test_keys`, `test_features(keys)`, `test_outcomes(keys)`) — reader that (`data.LazyHorizonData`) chi doc cot cua dung muc dich;
`FrameSource` boc DataFrame (test). `get('test')` luon bi cam. Nhan test chi sau `seal_predictions`, dung MOT lan, va quan the phai TRUNG khoa da khoa (sai => loi, khong cat hang).
Khoa ghi tep JSON kieu 'x' (khong ghi de) kem hash; du doan test luu tach `test_pred/h*/<role>.parquet` + receipt; cham chi doc lai tu artifact + khoa hang.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pandas as pd

STAGES = ("train", "tune_locked", "eval_locked", "test_locked")
KEY_COLUMNS = ["hotel_id", "checkin_date", "canonical_series_id", "vn_observation_date", "warehouse_record_id"]
OUTCOME_COLUMNS = {"y_true"}
OUTCOME_PREFIXES = ("y_", "label_", "has_label_")            # y_price_h*, y_true, label_usable_h*, label_source_*, has_label_h*: chi tiet nhan, KHONG duoc vao buoc du doan test


def is_outcome_column(name: str) -> bool:
    return name in OUTCOME_COLUMNS or name.startswith(OUTCOME_PREFIXES)


class AccessViolation(RuntimeError):
    pass


class LockError(RuntimeError):
    pass


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path | str) -> str:
    return sha256_bytes(Path(path).read_bytes())


def _clean(obj: Any) -> Any:
    """Chuan hoa de ghi JSON tat dinh: numpy -> python, NaN/Inf -> None, khoa dict -> str, tuple/set -> list."""
    if isinstance(obj, Mapping):
        return {str(k): _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_clean(v) for v in obj]
    if hasattr(obj, "item") and not isinstance(obj, (str, bytes)):
        try:
            obj = obj.item()
        except Exception:  # noqa: BLE001
            return str(obj)
    if isinstance(obj, float) and not np.isfinite(obj):
        return None
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    return str(obj)


def canonical_json(obj: Any) -> bytes:
    return json.dumps(_clean(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def write_lock(path: Path, payload: Mapping[str, Any]) -> str:
    """Ghi khoa kieu exclusive; tra SHA-256 cua noi dung tep. Ton tai => LockError (khong ghi de, khong tai tao)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = canonical_json(dict(payload))
    try:
        with open(path, "xb") as fh:
            fh.write(data)
    except FileExistsError as exc:
        raise LockError(f"khoa da ton tai: {path}") from exc
    return sha256_bytes(data)


def row_key_hash(keys: pd.DataFrame) -> str:
    """Hash on dinh cua tap khoa hang (sap xep theo thu tu on dinh, khong phu thuoc thu tu dong).

    Xuong dong ghim LF: receipt official sinh tren Linux, hau kiem tren Windows phai ra cung hash."""
    cols = [c for c in KEY_COLUMNS if c in keys.columns]
    frame = keys[cols].astype(str).sort_values(cols, kind="mergesort").reset_index(drop=True)
    return sha256_bytes(frame.to_csv(index=False, lineterminator="\n").encode("utf-8"))


def aligned_to(frame: pd.DataFrame, keys: pd.DataFrame) -> pd.DataFrame:
    """Sap `frame` theo thu tu khoa `keys` (cung cot khoa), de score dung hang."""
    cols = [c for c in KEY_COLUMNS if c in keys.columns]
    k = keys[cols].astype(str)
    f = frame.copy()
    for c in cols:
        f[c] = f[c].astype(str)
    return k.merge(f, on=cols, how="left", validate="one_to_one").reset_index(drop=True)


class FrameSource:
    """Nguon tu DataFrame (test/dev): `frames` = {'train','validation','test'}; `test_features` bo moi cot nhan, `test_keys` chi cot khoa; ghi nhat ky `reads`."""

    def __init__(self, frames: Mapping[str, pd.DataFrame], on_read=None):
        self._frames = frames
        self._on_read = on_read
        self.reads: list[dict[str, Any]] = []

    def _note(self, purpose: str, split: str) -> None:
        self.reads.append({"purpose": purpose, "split": split})
        if self._on_read is not None:
            self._on_read(purpose, split)

    def train(self) -> pd.DataFrame:
        self._note("train", "train")
        return self._frames["train"].copy()

    def validation(self) -> pd.DataFrame:
        self._note("validation", "validation")
        return self._frames["validation"].copy()

    def test_keys(self) -> pd.DataFrame:
        self._note("test_keys", "test")
        return self._frames["test"][[c for c in KEY_COLUMNS if c in self._frames["test"].columns]].copy()

    def test_features(self, keys: pd.DataFrame) -> pd.DataFrame:
        self._note("test_features", "test")
        frame = self._frames["test"]
        return aligned_to(frame[[c for c in frame.columns if not is_outcome_column(str(c))]], keys)

    def test_outcomes(self, keys: pd.DataFrame) -> pd.DataFrame:
        self._note("test_outcomes", "test")
        return self._frames["test"].copy()


class SplitAccess:
    def __init__(self, source: Any):
        if isinstance(source, Mapping):
            source = FrameSource(source)
        elif callable(source) and not hasattr(source, "train"):
            raise TypeError("SplitAccess can nguon co API theo muc dich (train/validation/test_keys/test_features/test_outcomes) hoac dict frame")
        self._source = source
        self.stage = "train"
        self.log: list[tuple[str, str]] = []
        self.locks: dict[str, dict[str, Any]] = {}
        self.sealed_receipt_sha256: str | None = None
        self._locked_keys: pd.DataFrame | None = None

    def get(self, split: str) -> pd.DataFrame:
        """train (moi stage), validation (tu tune_locked). TEST KHONG qua `get`: dung `test_keys` / `test_features` / `test_outcomes`."""
        allowed = {"train": ("train", "tune_locked", "eval_locked", "test_locked"), "validation": ("tune_locked", "eval_locked", "test_locked"), "test": ()}[split]
        if self.stage not in allowed:
            raise AccessViolation(f"truy cap {split!r} khi stage={self.stage!r} (chi cho phep o {allowed})")
        self.log.append((self.stage, split))
        return self._source.train() if split == "train" else self._source.validation()

    def test_keys(self) -> pd.DataFrame:
        """Chi KHOA hang cua test (khong cot outcome/gia dich) - de ghim `test_lock`. Chi o `eval_locked` (sau champion/routing da khoa), MOT lan."""
        if self.stage != "eval_locked":
            raise AccessViolation(f"test_keys chi o stage 'eval_locked', hien {self.stage!r}")
        if self._locked_keys is not None:
            raise AccessViolation("test_keys da duoc doc (khoa hang chi chot mot lan)")
        keys = self._source.test_keys()
        self.log.append((self.stage, "test:keys_only"))
        keys = keys[[c for c in KEY_COLUMNS if c in keys.columns]].copy()
        if keys.duplicated().any() or len(keys) == 0:
            raise AccessViolation(f"khoa TEST trung lap/rong: {len(keys)} hang")
        self._locked_keys = keys
        return keys.copy()

    def test_features(self) -> pd.DataFrame:
        """Frame test KHONG co cot nhan (y_*, label_*, has_label_*), dung tap hang cua khoa: dau vao du doan SAU `test_lock.json`. Khong mo nhan."""
        if self.stage != "test_locked":
            raise AccessViolation(f"test_features chi o stage 'test_locked', hien {self.stage!r}")
        if self.sealed_receipt_sha256 is not None:
            raise AccessViolation("du doan test da niem phong; khong mo lai feature de du doan")
        if self._locked_keys is None:
            raise AccessViolation("test_features truoc test_keys (khoa hang chua chot)")
        frame = self._source.test_features(self._locked_keys)
        self.log.append((self.stage, "test:features"))
        out = frame[[c for c in frame.columns if not is_outcome_column(str(c))]].copy()
        if row_key_hash(out) != row_key_hash(self._locked_keys):
            raise AccessViolation("tap hang feature TEST khac khoa da khoa")
        return out

    def seal_predictions(self, receipt_sha256: str) -> None:
        """Niem phong du doan test (receipt hash). Chi SAU khi seal moi mo duoc nhan de cham."""
        if self.stage != "test_locked":
            raise AccessViolation(f"seal_predictions chi o stage 'test_locked', hien {self.stage!r}")
        if self.sealed_receipt_sha256 is not None:
            raise AccessViolation("du doan test da niem phong (khong cham lan 2 / khong niem phong lai)")
        if not (isinstance(receipt_sha256, str) and len(receipt_sha256) == 64):
            raise AccessViolation("receipt_sha256 khong hop le")
        self.sealed_receipt_sha256 = receipt_sha256
        self.log.append((self.stage, "test:sealed"))

    def test_outcomes(self) -> pd.DataFrame:
        """Frame test DAY DU (kem nhan) cho scoring. CHI sau `seal_predictions`, MOT lan, quan the PHAI trung khoa da khoa (sai => loi kem so lech; khong cat hang)."""
        if self.stage != "test_locked":
            raise AccessViolation(f"test_outcomes chi o stage 'test_locked', hien {self.stage!r}")
        if self.sealed_receipt_sha256 is None:
            raise AccessViolation("test_outcomes truoc khi niem phong du doan test")
        if any(s == "test:outcomes" for _, s in self.log):
            raise AccessViolation("nhan test da duoc mo mot lan (khong cham lan 2)")
        self.log.append((self.stage, "test:outcomes"))
        frame = self._source.test_outcomes(self._locked_keys)
        have = row_key_hash(frame)
        if have != row_key_hash(self._locked_keys):
            merged = self._locked_keys.astype(str).merge(frame[[c for c in KEY_COLUMNS if c in frame.columns]].astype(str), how="outer", indicator=True)
            raise AccessViolation(f"quan the nhan TEST khac khoa da khoa: thieu {int((merged['_merge'] == 'left_only').sum())}, thua {int((merged['_merge'] == 'right_only').sum())} "
                                  f"(khoa {len(self._locked_keys)}, nhan {len(frame)}); khong cat hang sau khi thay gia")
        y = pd.to_numeric(frame.get("y_true"), errors="coerce").to_numpy(float) if "y_true" in frame.columns else np.array([np.nan])
        if not (np.isfinite(y).all() and (y > 0).all()):
            raise AccessViolation(f"gia dich TEST khong huu han/khong duong: {int((~(np.isfinite(y) & (y > 0))).sum())}/{len(y)} hang")
        return frame

    def advance(self, to: str, lock_name: str, payload: Mapping[str, Any], path: Path | None) -> str:
        order = {s: i for i, s in enumerate(STAGES)}
        if order[to] != order[self.stage] + 1:
            raise AccessViolation(f"khong the chuyen {self.stage!r} -> {to!r} (phai tuan tu)")
        digest = write_lock(path, payload) if path is not None else sha256_bytes(canonical_json(dict(payload)))
        self.locks[lock_name] = {"sha256": digest, "stage_before": self.stage, "stage_after": to, "path": str(path) if path else None}
        self.stage = to
        return digest


def write_test_prediction(dir_: Path, role: str, keys: pd.DataFrame, price: np.ndarray) -> dict[str, Any]:
    """Du doan cua MOT role -> `<dir>/<role>.parquet` (khoa hang + `pred_price`; KHONG nhan, KHONG gia hien tai). Dung cho TEST va VALIDATION (cung dinh dang)."""
    dir_ = Path(dir_)
    dir_.mkdir(parents=True, exist_ok=True)
    safe = role.replace(":", "__")
    out = keys[[c for c in KEY_COLUMNS if c in keys.columns]].copy().reset_index(drop=True)
    out["pred_price"] = np.asarray(price, float)
    path = dir_ / f"{safe}.parquet"
    if path.exists():
        raise LockError(f"du doan da ton tai (khong ghi de): {path}")
    out.to_parquet(path, index=False)
    return {"role": role, "file": path.name, "sha256": sha256_file(path), "n": int(len(out))}


def read_test_prediction(dir_: Path, role: str, expected_keys: pd.DataFrame, receipt: Mapping[str, Any]) -> np.ndarray:
    """Doc lai du doan tu artifact; xac minh SHA theo receipt va khoa hang == `expected_keys` (dung role, dung hang)."""
    entry = next((e for e in receipt["roles"] if e["role"] == role), None)
    if entry is None:
        raise LockError(f"role {role!r} khong co trong receipt du doan")
    path = Path(dir_) / entry["file"]
    if sha256_file(path) != entry["sha256"]:
        raise LockError(f"SHA artifact du doan {role!r} khac receipt")
    frame = pd.read_parquet(path)
    cols = [c for c in KEY_COLUMNS if c in expected_keys.columns]
    if row_key_hash(frame[cols]) != row_key_hash(expected_keys[cols]):
        raise LockError(f"khoa hang cua du doan {role!r} khong khop khoa da khoa")
    merged = expected_keys[cols].astype(str).merge(frame.astype({c: str for c in cols}), on=cols, how="left", validate="one_to_one")
    if merged["pred_price"].isna().any():
        raise LockError(f"du doan {role!r} thieu hang")
    return merged["pred_price"].to_numpy(float)
