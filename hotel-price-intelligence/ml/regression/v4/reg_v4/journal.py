"""Journal ben vung cho official/research (GPT 30 M3, 32 R2-M1): identity co dinh (lineage/config/dataset/mode — KHONG phu thuoc RUN_ID), danh dau TRUOC khi mo nhan TEST.

Moi lan ghi dung THU MUC ATTEMPT BAT BIEN (UUID); marker doc quyen ghim attempt ID + SHA tung tep + SHA cua chinh marker. Hai tien trinh dung chung journal khong the ghi de hien vat cua nhau:
nguoi thua tranh marker nhan `AuditRequired`; thu muc attempt cua nguoi thua KHONG duoc tham chieu (khong xoa, giu de audit); `restore`/`state` chi doc thu muc attempt cua marker thang va kiem day du truoc khi dung.
Luong moi horizon: (1) truoc khi mo nhan: copy khoa + receipt + du doan (+ validation) vao `h{h}/pre_outcomes/<attempt>/`, kiem SHA, tao marker `h{h}.outcomes_opened.json`, DOC LAI marker va kiem lai;
(2) sau khi horizon xong: `h{h}/final/<attempt>/` + `h{h}.done.json`. Resume: `done` => khoi phuc; `outcomes_opened` khong `done` => `AuditRequired`; chua marker => chay lai. Mat phien sau marker nhung truoc khi
mo nhan => van `AuditRequired` (fail-closed). `fsync` chi la cai thien tuy mount; bang chung dong bo la doc-lai-bam; pham vi bao dam: mot phien Colab (xem HANDOFF).
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from pathlib import Path
from typing import Any, Mapping

from .contract import sha256_json


class JournalError(RuntimeError):
    pass


class AuditRequired(JournalError):
    """Horizon da mo nhan TEST nhung khong co ket qua hoan tat: phai audit thu cong, KHONG tu cham lai."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def horizon_files(run_dir: Path, h: int) -> list[str]:
    """Duong dan tuong doi cua moi tep thuoc horizon h trong thu muc run: `h{h}_*.json` + `test_pred/h{h}/*` + `val_pred/h{h}/*`."""
    run_dir = Path(run_dir)
    rels = [p.relative_to(run_dir).as_posix() for p in sorted(run_dir.glob(f"h{h}_*.json"))]
    for sub in ("test_pred", "val_pred"):
        d = run_dir / sub / f"h{h}"
        if d.is_dir():
            rels += [p.relative_to(run_dir).as_posix() for p in sorted(d.rglob("*")) if p.is_file()]
    return rels


def _fsync_file(path: Path) -> None:
    try:
        with open(path, "rb") as fh:
            os.fsync(fh.fileno())
    except OSError:
        pass                                                                                    # mount khong ho tro: khong coi la bang chung; doc-lai-bam moi la bang chung


FAMILY_REGRESSION_V4 = "regression_v4"


def make_identity(*, mode: str, config_sha256: str | None, dataset_name: str | None, dataset_content_sha256: str | None, lineage_aggregate_sha256: str | None,
                  family: str = FAMILY_REGRESSION_V4) -> dict[str, Any]:
    """HAM CHUAN duy nhat tao identity journal (CLI tao journal va verifier doi chieu deu dung ham nay; khong do tim theo config+mode)."""
    return {"mode": mode, "config_sha256": config_sha256, "dataset_name": dataset_name, "dataset_content_sha256": dataset_content_sha256,
            "lineage_aggregate_sha256": lineage_aggregate_sha256, "family": family}


def identity_sha256_of(identity: Mapping[str, Any]) -> str:
    return sha256_json(dict(identity))


def journal_dir_for(root: Path | str, identity: Mapping[str, Any]) -> Path:
    """Duong dan journal tinh THUAN (khong tao thu muc, khong doc dia)."""
    return Path(root) / identity_sha256_of(identity)[:20]


class Journal:
    def __init__(self, root: Path, identity: Mapping[str, Any], *, readonly: bool = False):
        """`readonly=True`: KHONG mkdir/KHONG ghi; thu muc + identity.json phai ton tai va khop (xac minh sau-run khong duoc tao hay doi Drive)."""
        self.identity = dict(identity)
        self.identity_sha256 = sha256_json(self.identity)
        self.dir = Path(root) / self.identity_sha256[:20]
        self.readonly = bool(readonly)
        ident_path = self.dir / "identity.json"
        payload = json.dumps(self.identity, sort_keys=True, ensure_ascii=False, default=str, indent=1)
        if self.readonly:
            if not ident_path.is_file():
                raise JournalError(f"journal khong ton tai (che do chi doc, khong tao): {self.dir}")
            if json.loads(ident_path.read_text(encoding="utf-8")) != json.loads(payload):
                raise JournalError(f"identity cua journal khong khop identity cua run: {self.dir}")
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        if ident_path.exists():
            if json.loads(ident_path.read_text(encoding="utf-8")) != json.loads(payload):
                raise JournalError(f"identity cua journal khong khop thu muc {self.dir}")
        else:
            try:
                with open(ident_path, "x", encoding="utf-8") as fh:
                    fh.write(payload)
            except FileExistsError:
                pass

    # ------------------------------------------------------------ marker
    def _marker(self, h: int, kind: str) -> Path:
        return self.dir / f"h{int(h)}.{kind}.json"

    def _read_marker(self, h: int, kind: str) -> dict[str, Any]:
        """Doc marker + KIEM: self-hash, identity, horizon, loai; sai => JournalError (khong tin)."""
        path = self._marker(h, kind)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise JournalError(f"marker {path.name} khong doc duoc: {exc}") from exc
        body = {k: v for k, v in payload.items() if k != "marker_sha256"}
        if payload.get("marker_sha256") != sha256_json(body):
            raise JournalError(f"marker {path.name}: self-hash khong khop")
        if body.get("identity_sha256") != self.identity_sha256 or int(body.get("horizon", -1)) != int(h) or body.get("kind") != kind:
            raise JournalError(f"marker {path.name}: identity/horizon/loai khong khop")
        return payload

    def _verify_attempt(self, marker: Mapping[str, Any], phase: str) -> Path:
        attempt_dir = self.dir / f"h{int(marker['horizon'])}" / phase / str(marker["attempt"])
        for rel, sha in marker["files"].items():
            f = attempt_dir / rel
            if not f.is_file() or _sha256(f) != sha:
                raise JournalError(f"tep attempt hong/thieu: {phase}/{marker['attempt']}/{rel}")
        extra = sorted(p.relative_to(attempt_dir).as_posix() for p in attempt_dir.rglob("*") if p.is_file()) if attempt_dir.is_dir() else []
        if set(extra) != set(marker["files"]):
            raise JournalError(f"attempt {marker['attempt']} co tep thua/thieu so voi marker")
        return attempt_dir

    def state(self, h: int) -> str:
        if self._marker(h, "done").exists():
            return "done"
        if self._marker(h, "outcomes_opened").exists():
            return "outcomes_opened"
        return "none"

    # ------------------------------------------------------------ ghi
    def _copy_attempt(self, run_dir: Path, rels: list[str], dest: Path) -> dict[str, str]:
        if self.readonly:
            raise JournalError("journal chi doc: khong ghi attempt")
        shas: dict[str, str] = {}
        for rel in rels:
            src, dst = Path(run_dir) / rel, dest / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            _fsync_file(dst)
            want, got = _sha256(src), _sha256(dst)                                               # doc-lai-bam
            if want != got:
                raise JournalError(f"dong bo journal that bai (SHA khac): {rel}")
            shas[rel] = got
        return shas

    def _exclusive_marker(self, h: int, kind: str, attempt: str, shas: Mapping[str, str], extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if self.readonly:
            raise JournalError("journal chi doc: khong ghi marker")
        body = {"kind": kind, "horizon": int(h), "identity_sha256": self.identity_sha256, "attempt": attempt, "files": dict(shas), **(dict(extra) if extra else {})}
        payload = {**body, "marker_sha256": sha256_json(body)}
        path = self._marker(h, kind)
        try:
            with open(path, "x", encoding="utf-8") as fh:
                fh.write(json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str, indent=1))
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
        except FileExistsError as exc:
            raise AuditRequired(f"marker da ton tai: {path.name} (nguoi viet khac thang/nhan co the da duoc mo): dung de audit") from exc
        return self._read_marker(h, kind)                                                        # doc lai marker sau khi dong tep va kiem chinh no

    def open_outcomes(self, run_dir: Path, h: int) -> None:
        """Goi TRUOC khi mo nhan: khoa + receipt + du doan vao thu muc attempt MOI, kiem SHA, roi marker doc quyen (doc lai kiem). Loi bat ky => ngoai le (nhan chua mo)."""
        if self.state(h) != "none":
            raise AuditRequired(f"h{h}: trang thai journal {self.state(h)!r}: khong mo nhan lan nua")
        rels = horizon_files(run_dir, h)
        required = [f"h{h}_tune_lock.json", f"h{h}_eval_lock.json", f"h{h}_test_lock.json", f"h{h}_test_pred_receipt.json"]
        missing = [r for r in required if r not in rels]
        if missing:
            raise JournalError(f"thieu tep bat buoc truoc khi mo nhan: {missing}")
        attempt = uuid.uuid4().hex
        shas = self._copy_attempt(run_dir, rels, self.dir / f"h{int(h)}" / "pre_outcomes" / attempt)
        marker = self._exclusive_marker(h, "outcomes_opened", attempt, shas)
        self._verify_attempt(marker, "pre_outcomes")                                             # nguoi thang phai co hien vat nguyen ven; khong thi fail-closed

    def complete(self, run_dir: Path, h: int) -> None:
        rels = horizon_files(run_dir, h)
        if f"h{h}_report.json" not in rels:
            raise JournalError(f"thieu h{h}_report.json de hoan tat journal")
        attempt = uuid.uuid4().hex
        shas = self._copy_attempt(run_dir, rels, self.dir / f"h{int(h)}" / "final" / attempt)
        marker = self._exclusive_marker(h, "done", attempt, shas, {"report_sha256": shas[f"h{h}_report.json"]})
        self._verify_attempt(marker, "final")

    def restore(self, h: int, run_dir: Path) -> dict[str, Any]:
        """Khoi phuc horizon da `done` vao thu muc run moi: CHI doc attempt cua marker thang, kiem day du truoc khi chep; tra bao cao."""
        marker = self._read_marker(h, "done")
        attempt_dir = self._verify_attempt(marker, "final")
        for rel in marker["files"]:
            dst = Path(run_dir) / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(attempt_dir / rel, dst)
        report_path = Path(run_dir) / f"h{int(h)}_report.json"
        if _sha256(report_path) != marker["report_sha256"]:
            raise JournalError("bao cao khoi phuc khong khop report_sha256 cua marker")
        return json.loads(report_path.read_text(encoding="utf-8"))
