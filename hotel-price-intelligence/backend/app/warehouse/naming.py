# Database name whitelist and guards for staging drops
from __future__ import annotations

import re

from .errors import NamingError

IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_]+$")
MAX_IDENTIFIER_LEN = 64

WAREHOUSE_DB_PREFIX = "warehouse_"
STAGING_DB_PREFIX = "wh_staging_"

RESERVED_DATABASES = frozenset({
    "mysql", "information_schema", "performance_schema", "sys",
})


def require_identifier(name: str, *, what: str = "database") -> str:
    if not isinstance(name, str) or not name:
        raise NamingError(f"{what} name rong hoac khong phai chuoi: {name!r}")
    if len(name) > MAX_IDENTIFIER_LEN:
        raise NamingError(f"{what} name dai {len(name)} ky tu, vuot gioi han {MAX_IDENTIFIER_LEN}: {name!r}")
    if not IDENTIFIER_RE.match(name):
        raise NamingError(
            f"{what} name {name!r} khong qua whitelist ^[A-Za-z0-9_]+$ (muc 3a buoc 5) - "
            f"khong chap nhan dau cach, dau nhay, backtick hay ky tu dac biet."
        )
    if name.lower() in RESERVED_DATABASES:
        raise NamingError(f"{what} name {name!r} la database he thong cua MySQL, tu choi.")
    return name


def require_warehouse_database(name: str) -> str:
    require_identifier(name, what="warehouse database")
    if not name.startswith(WAREHOUSE_DB_PREFIX):
        raise NamingError(
            f"warehouse database {name!r} phai bat dau bang {WAREHOUSE_DB_PREFIX!r} - guard nay chan "
            f"viec lo tay tro lenh warehouse vao DB van hanh."
        )
    return name


def require_staging_database(name: str) -> str:
    require_identifier(name, what="staging database")
    if not name.startswith(STAGING_DB_PREFIX):
        raise NamingError(
            f"{name!r} khong co prefix staging {STAGING_DB_PREFIX!r} - tu choi truoc khi phat bat ky SQL nao."
        )
    return name


def staging_database_name(batch_id: str, source_code: str) -> str:
    require_identifier(batch_id, what="batch_id")
    require_identifier(source_code, what="source_code")
    name = f"{STAGING_DB_PREFIX}{batch_id}_{source_code}"
    if len(name) > MAX_IDENTIFIER_LEN:
        raise NamingError(
            f"ten staging sinh ra dai {len(name)} ky tu (> {MAX_IDENTIFIER_LEN}): {name!r} - "
            f"rut ngan batch_id hoac source_code."
        )
    return require_identifier(name, what="staging database")


def require_droppable_staging(name: str, *, allowed: set[str]) -> str:
    require_identifier(name, what="staging database")
    if not name.startswith(STAGING_DB_PREFIX):
        raise NamingError(
            f"tu choi DROP {name!r}: khong co prefix staging {STAGING_DB_PREFIX!r}. "
            f"DROP DATABASE chi duoc phep tren staging do chinh build nay tao."
        )
    if name not in allowed:
        raise NamingError(
            f"tu choi DROP {name!r}: khong nam trong danh sach staging ma build nay da tao "
            f"({sorted(allowed)}). Co the ban dang chay nham batch."
        )
    return name
