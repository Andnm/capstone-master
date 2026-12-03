"""Guard xuyen identity va xuyen MODE cho weighted_ext_v1 (GPT 70 muc 1 / 68b): marker `outcomes_opened` HOAC `done` cua horizon h in {7,14}, o BAT KY thu muc journal nao khac thu muc cua identity
hien hanh co `family` thuoc SCOPE_FAMILIES va CUNG dataset (ten + content SHA) => AuditRequired, BAT KE `mode`/config/lineage. Marker khong xac dinh duoc pham vi (identity thieu/null/sai kieu/ten thu muc
lech `journal_dir_for`) => AuditRequired. Marker o h1/h3 khong chan h7/h14 (ten marker mang horizon). Khong marker => qua. (Helper `family_common` co `mode` trong pham vi nen khong du cho wx.)"""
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
        return                                                                       # horizon ngoai pham vi wx (h1/h3...) khong bi chan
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
            except Exception:  # noqa: BLE001 - identity thieu khoa cua journal_dir_for => khong xac dinh duoc
                undetermined = True
        if undetermined:
            raise AuditRequired(f"h{h}: co marker trong {d.name} nhung identity.json khong xac dinh duoc pham vi - can audit thu cong")
        if other["family"] in SCOPE_FAMILIES and other["dataset_name"] == identity.get("dataset_name") and other["dataset_content_sha256"] == identity.get("dataset_content_sha256"):
            raise AuditRequired(f"h{h}: identity khac ({d.name}; family={other['family']}, mode={other['mode']}) da mo/chot nhan weighted cung dataset va horizon - can audit, khong chay lai de cham test")
