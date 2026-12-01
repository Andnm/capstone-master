"""Pin provenance upstream cho cac ho sau hoi quy (weighted/classification/DL) — erratum 1 (GPT 48 PASS), D-C5/D-D7.

Identity journal cua ho sau KHONG chua SHA upstream. Thay vao do, provenance upstream (SHA cac tep run hoi quy + SHA receipt tung role da dung) duoc ghi thanh `h{h}_upstream_pin.json`
trong thu muc run: tep nay khop glob `h{h}_*.json` cua `reg_v4.journal.horizon_files`, nen journal tu ghi SHA cua no vao marker `outcomes_opened` VA `done`.
Truoc **restore** va truoc **mo nhan**: marker da ton tai ma pin hien tai khac (hoac marker thieu muc pin) => `AuditRequired`. Khong bao gio lay pin hien tai de lap cho marker thieu.

Khong doc noi dung du doan: chi SHA byte cua tep + receipt JSON (giai doan "cau truc").
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping

from reg_v4.journal import AuditRequired, Journal, JournalError

PIN_SCHEMA = "upstream-pin-2"
UPSTREAM_FILES = ("run_manifest.json", "hgb_pure_manifest.json", "comparator_snapshot.json", "LINEAGE.json")


class PinError(RuntimeError):
    pass


def pin_file_name(h: int) -> str:
    return f"h{int(h)}_upstream_pin.json"


def canonical_pin_bytes(pin: Mapping[str, Any]) -> bytes:
    return json.dumps(dict(pin), sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")


def pin_sha256(pin: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_pin_bytes(pin)).hexdigest()


def _sha_file(path: Path) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError as exc:
        raise PinError(f"khong doc duoc {Path(path).name}: {type(exc).__name__}") from exc


def _receipt_entries(run: Path, h: int, phase: str, roles: Iterable[str]) -> dict[str, dict[str, Any]]:
    name = f"h{h}_{'val' if phase == 'validation' else 'test'}_pred_receipt.json"
    try:
        receipt = json.loads((run / name).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PinError(f"khong doc duoc receipt {name}: {type(exc).__name__}") from exc
    by_role = {e["role"]: e for e in receipt.get("roles", []) if isinstance(e, dict) and "role" in e}
    out: dict[str, dict[str, Any]] = {}
    for role in roles:
        e = by_role.get(role)
        if e is None:
            raise PinError(f"h{h} {phase}: role {role!r} khong co trong receipt upstream")
        out[role] = {"file": e["file"], "sha256": e["sha256"], "n": int(e["n"])}
    return out


def build_pin(run_dir: Path | str, h: int, roles: Iterable[str]) -> dict[str, Any]:
    """Pin tu CAU TRUC run upstream (chi SHA byte tep + receipt JSON): khong mo Parquet, khong doc nhan."""
    run = Path(run_dir)
    roles = sorted(set(roles))
    receipts_sha = {name: _sha_file(run / name) for name in (f"h{h}_val_pred_receipt.json", f"h{h}_test_pred_receipt.json")}
    horizon_files = {name: _sha_file(run / name) for name in (f"h{h}_tune_lock.json", f"h{h}_eval_lock.json", f"h{h}_test_lock.json", f"h{h}_report.json")}
    return {"schema": PIN_SCHEMA, "horizon": int(h), "roles": roles,
            "files": {name: _sha_file(run / name) for name in UPSTREAM_FILES if (run / name).is_file()},
            "receipt_files": receipts_sha, "horizon_files": horizon_files,
            "receipts": {"validation": _receipt_entries(run, h, "validation", roles), "test": _receipt_entries(run, h, "test", roles)}}


def write_pin(run_dir: Path | str, h: int, pin: Mapping[str, Any]) -> Path:
    """Ghi pin canonical vao thu muc run. Da co tep: noi dung phai GIONG HET (khong ghi de)."""
    path = Path(run_dir) / pin_file_name(h)
    data = canonical_pin_bytes(pin)
    if path.exists():
        if path.read_bytes() != data:
            raise PinError(f"{path.name} da ton tai voi noi dung khac (khong ghi de)")
        return path
    with open(path, "xb") as fh:
        fh.write(data)
    return path


def check_pin(journal: Journal, h: int, pin: Mapping[str, Any]) -> str:
    """Goi TRUOC restore va TRUOC mo nhan. Tra trang thai journal (`none`|`outcomes_opened`|`done`). Marker ton tai ma pin khac/thieu => AuditRequired."""
    state = journal.state(h)
    if state == "none":
        return state
    want = pin_sha256(pin)
    name = pin_file_name(h)
    kinds = ["outcomes_opened"] + (["done"] if state == "done" else [])
    for kind in kinds:
        try:
            marker = journal._read_marker(h, kind)
        except JournalError as exc:
            raise AuditRequired(f"h{h}: marker {kind} khong doc/khop duoc ({exc}); khong tu lap pin hien tai") from exc
        got = (marker.get("files") or {}).get(name)
        if got is None:
            raise AuditRequired(f"h{h}: marker {kind} khong ghim {name} (thieu pin upstream): audit, khong lap bang pin hien tai")
        if got != want:
            raise AuditRequired(f"h{h}: provenance upstream khac marker {kind} ({name}): audit (khong restore/mo nhan lai)")
    return state



# ------------------------------------------------------------------------------------------------ doc du doan upstream RANG BUOC VAO PIN (GPT 54 W1)
def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_pinned_prediction(run_dir: Path | str, h: int, phase: str, role: str, pin: Mapping[str, Any], expected_keys: Any) -> "Any":
    """Doc DU DOAN `role` cua upstream o `phase` ('validation'|'test') va chi tra khi khop DUNG pin da khoa: receipt JSON doc MOT LAN (SHA byte == pin.receipt_files), muc `(file, sha256, n)` cua role
    == pin.receipts[phase][role], tep Parquet doc MOT LAN (SHA byte == muc da khoa), cot == khoa hang + `pred_price`, gia huu han > 0, khong trung khoa, so hang == n, `row_key_hash` == receipt,
    khoa 1:1 chinh xac voi `expected_keys` (khong inner-join cat). Cap receipt+Parquet tu khop (bi thay doi dong thoi) van bi tu choi vi khong khop pin. Tra mang gia theo thu tu `expected_keys`."""
    import io  # noqa: PLC0415

    import numpy as np  # noqa: PLC0415
    import pandas as pd  # noqa: PLC0415

    from reg_v4.locks import KEY_COLUMNS, LockError, row_key_hash  # noqa: PLC0415

    if phase not in ("validation", "test"):
        raise PinError(f"phase khong biet: {phase!r}")
    run = Path(run_dir)
    rec_name = f"h{int(h)}_{'val' if phase == 'validation' else 'test'}_pred_receipt.json"
    rel = run / ("val_pred" if phase == "validation" else "test_pred") / f"h{int(h)}"
    want_receipt_sha = (pin.get("receipt_files") or {}).get(rec_name)
    want_entry = ((pin.get("receipts") or {}).get(phase) or {}).get(role)
    if want_receipt_sha is None or want_entry is None:
        raise PinError(f"pin khong ghim receipt/role {role!r} o {phase}")
    try:
        rec_bytes = (run / rec_name).read_bytes()
    except OSError as exc:
        raise PinError(f"khong doc duoc {rec_name}: {type(exc).__name__}") from exc
    if _sha_bytes(rec_bytes) != want_receipt_sha:
        raise PinError(f"receipt {rec_name} khac pin (SHA byte): upstream da thay doi sau khi ghim")
    import json  # noqa: PLC0415
    receipt = json.loads(rec_bytes.decode("utf-8"))
    entry = next((e for e in receipt.get("roles", []) if isinstance(e, dict) and e.get("role") == role), None)
    if entry is None or {k: entry.get(k) for k in ("file", "sha256", "n")} != {k: want_entry.get(k) for k in ("file", "sha256", "n")}:
        raise PinError(f"muc receipt cua {role!r} khac pin ({phase})")
    try:
        data = (rel / entry["file"]).read_bytes()
    except OSError as exc:
        raise PinError(f"khong doc duoc {entry['file']}: {type(exc).__name__}") from exc
    if _sha_bytes(data) != entry["sha256"]:
        raise PinError(f"SHA byte cua {entry['file']} khac muc da ghim")
    frame = pd.read_parquet(io.BytesIO(data))
    cols = list(KEY_COLUMNS)
    if list(frame.columns) != cols + ["pred_price"]:
        raise PinError(f"{entry['file']}: cot {list(frame.columns)} != khoa hang + pred_price")
    price = pd.to_numeric(frame["pred_price"], errors="coerce").to_numpy(float)
    if not np.issubdtype(frame["pred_price"].dtype, np.number) or not (np.isfinite(price).all() and (price > 0).all()):
        raise PinError(f"{entry['file']}: pred_price khong huu han/khong duong")
    if frame[cols].duplicated().any() or len(frame) != int(entry["n"]) or row_key_hash(frame[cols]) != receipt.get("row_keys_sha256"):
        raise PinError(f"{entry['file']}: khoa trung/sai so hang/khoa khac receipt")
    ek = expected_keys[[c for c in cols if c in expected_keys.columns]]
    if row_key_hash(frame[cols]) != row_key_hash(ek):
        raise PinError(f"{entry['file']}: khoa hang khong khop khung dang chay (khong inner-join cat)")
    merged = ek.astype(str).merge(frame.astype({c: str for c in cols}), on=[c for c in cols if c in ek.columns], how="left", validate="one_to_one")
    if merged["pred_price"].isna().any():
        raise PinError(f"{entry['file']}: thieu hang so voi khung dang chay")
    return merged["pred_price"].to_numpy(float)


def load_pinned_json(run_dir: Path | str, h: int, name: str, pin: Mapping[str, Any]) -> dict[str, Any]:
    """Doc MOT LAN tep JSON cua horizon (khoa/bao cao) va chi tra khi SHA byte == muc da ghim trong `pin.horizon_files` (khong doc lai lan hai; khong tin tep hien tai)."""
    want = (pin.get("horizon_files") or {}).get(name)
    if want is None:
        raise PinError(f"pin khong ghim {name}")
    try:
        data = (Path(run_dir) / name).read_bytes()
    except OSError as exc:
        raise PinError(f"khong doc duoc {name}: {type(exc).__name__}") from exc
    if _sha_bytes(data) != want:
        raise PinError(f"{name} khac pin (SHA byte): upstream da thay doi sau khi ghim")
    try:
        return json.loads(data.decode("utf-8"))
    except ValueError as exc:
        raise PinError(f"{name}: JSON khong hop le") from exc


def check_signed_upstream(run_dir: Path | str, expected: Mapping[str, Any], dataset_meta: Mapping[str, Any], notebook_manifest: Path | str | None) -> None:
    """Upstream phai la CHINH XAC ban giao da ky va dung dataset dang train (fail-closed): SHA byte NOTEBOOK_MANIFEST == `expected['notebook_manifest_sha256']`, lineage aggregate cua run ==
    `expected['lineage_aggregate_sha256']`, config SHA, va `run_manifest.dataset` (ten + noi dung samples) == `dataset_meta`. Thieu notebook_manifest => PinError (khong co duong bo qua o official)."""
    run = Path(run_dir)
    if notebook_manifest is None:
        raise PinError("thieu NOTEBOOK_MANIFEST cua upstream (bat buoc o official)")
    try:
        nb_bytes = Path(notebook_manifest).read_bytes()
        run_manifest = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))
        lineage = json.loads((run / "LINEAGE.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PinError(f"khong doc duoc manifest/lineage upstream: {type(exc).__name__}") from exc
    if not isinstance(run_manifest, dict) or not isinstance(lineage, dict):                  # LINEAGE.json = `null` (run khong co lineage) hoac khong phai object => khong phai ban da ky
        raise PinError("upstream khong co LINEAGE.json/run_manifest.json dang object (khong phai ban giao da ky)")
    problems = []
    if _sha_bytes(nb_bytes) != expected.get("notebook_manifest_sha256"):
        problems.append("SHA NOTEBOOK_MANIFEST khac ban giao da ky")
    if lineage.get("aggregate_sha256") != expected.get("lineage_aggregate_sha256"):
        problems.append("lineage aggregate cua run khac ban giao da ky")
    if run_manifest.get("config_sha256") != expected.get("config_sha256"):
        problems.append("config SHA cua run khac gia tri da ghim")
    ds = run_manifest.get("dataset") or {}
    if ds.get("dataset_name") != dataset_meta.get("dataset_name") or ds.get("samples_content_sha256") != dataset_meta.get("samples_content_sha256"):
        problems.append("dataset cua run upstream khac dataset dang train (ten/noi dung samples)")
    if problems:
        raise PinError("upstream khong phai ban da ky: " + "; ".join(problems))


# ------------------------------------------------------------------------------------------------ guard pham vi journal rong (GPT 54 W2)
_SCOPE_KEYS = ("family", "mode", "dataset_name", "dataset_content_sha256")


def _read_identity(d: Path) -> dict[str, Any] | None:
    """`identity.json` cua mot thu muc journal: dict neu doc duoc + la object; None neu thieu/hong/khong phai object (kieu `null`, list, so...)."""
    try:
        data = json.loads((d / "identity.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def guard_other_identities(journal_root: Path | str, identity: Mapping[str, Any], h: int) -> None:
    """Chan mo lai TEST khi doi code/config (identity khac): neu o `journal_root` co thu muc journal KHAC identity hien hanh ma da co marker `outcomes_opened` HOAC `done` cua dung horizon `h` => AuditRequired
    TRUOC khi train hay mo nhan. Pham vi (family/mode/dataset_name/dataset_content_sha256) phai XAC DINH DUOC: co marker nhung `identity.json` thieu/hong/khong phai object/thieu khoa pham vi => AuditRequired
    (khong doan). Khong chan: thu muc khong co marker cua horizon nay (ke ca metadata hong), metadata hop le khac pham vi, hoac chinh thu muc identity hien hanh (kiem rieng boi `check_pin`). Chi doc."""
    root = Path(journal_root)
    if not root.is_dir():
        return
    from reg_v4.journal import journal_dir_for  # noqa: PLC0415
    own_name = journal_dir_for(root, identity).name
    names = (f"h{int(h)}.outcomes_opened.json", f"h{int(h)}.done.json")
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        if d.name == own_name:
            continue
        marked = [n for n in names if (d / n).exists()]
        if not marked:
            continue
        other = _read_identity(d)
        undetermined = other is None or any(not (isinstance(other.get(k), str) and other.get(k)) for k in _SCOPE_KEYS)                  # khoa phai co VA la chuoi khong rong (GPT 58 M1)
        if not undetermined and journal_dir_for(root, other).name != d.name:                                                         # metadata da bi doi sau khi tao journal (ten thu muc = bam identity goc)
            undetermined = True
        if undetermined:
            raise AuditRequired(f"h{h}: co marker {marked} o journal {d.name} nhung khong xac dinh duoc pham vi (identity.json thieu/hong/khong phai object/thieu khoa/sai kieu/khong khop ten thu muc): audit thu cong, khong mo nhan")
        if any(other.get(k) != identity.get(k) for k in _SCOPE_KEYS):
            continue
        raise AuditRequired(f"h{h}: da co marker {marked} o identity khac ({d.name}) cung ho/mode/dataset: doi code/config khong cho cham lai TEST khi chua audit")


def canonical_identity_hash(identity: Mapping[str, Any]) -> str:
    from reg_v4.journal import identity_sha256_of  # noqa: PLC0415
    return identity_sha256_of(identity)
