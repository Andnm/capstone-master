# Journal guard blocking reruns when another identity already opened weighted test labels
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from family_common.upstream_pin import _read_identity
from reg_v4.journal import AuditRequired, journal_dir_for

from .common import HORIZONS, SCOPE_FAMILIES

_STR_KEYS = ("family", "mode", "dataset_name", "dataset_content_sha256")


def guard_scope(journal_root: Path | str, identity: Mapping[str, Any], h: int) -> None:
    h = int(h)
    if h not in HORIZONS:
        return
    root = Path(journal_root)
    if not root.is_dir():
        return
    own_name = journal_dir_for(root, identity).name
    names = (f"h{h}.outcomes_opened.json", f"h{h}.done.json")
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        if d.name == own_name or not any((d / n).exists() for n in names):
            continue
        other = _read_identity(d)
        undetermined = other is None or any(not (isinstance(other.get(k), str) and other.get(k)) for k in _STR_KEYS)
        if not undetermined:
            try:
                undetermined = journal_dir_for(root, other).name != d.name
            except Exception:  # noqa: BLE001
                undetermined = True
        if undetermined:
            raise AuditRequired(f"h{h}: co marker trong {d.name} nhung identity.json khong xac dinh duoc pham vi - can audit thu cong")
        if other["family"] in SCOPE_FAMILIES and other["dataset_name"] == identity.get("dataset_name") and other["dataset_content_sha256"] == identity.get("dataset_content_sha256"):
            raise AuditRequired(f"h{h}: identity khac ({d.name}; family={other['family']}, mode={other['mode']}) da mo/chot nhan weighted cung dataset va horizon - can audit, khong chay lai de cham test")
