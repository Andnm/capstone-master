# Read-only warehouse connection and current-snapshot loader for EDA
from __future__ import annotations

import decimal
import json
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

import mysql.connector
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "hotel-price-intelligence" / "backend"
DEFAULT_POINTER_PATH = REPO_ROOT / "outputs" / "warehouse" / "warehouse_current.json"

READ_ONLY_ERRNO = 1792


class ReadOnlyEnforcementError(RuntimeError):
    pass


class SnapshotVerificationError(RuntimeError):
    pass


_backend_ready = False


def _ensure_backend_importable() -> None:
    global _backend_ready
    if _backend_ready:
        return
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    from dotenv import load_dotenv

    load_dotenv(BACKEND_DIR / ".env", override=False)
    _backend_ready = True


def _connect_raw(database: str):
    _ensure_backend_importable()
    from app.warehouse.connection import warehouse_connection

    return warehouse_connection(database)


def enforce_read_only_session(conn) -> None:
    cursor = conn.cursor()
    try:
        cursor.execute("SET SESSION TRANSACTION READ ONLY")
    finally:
        cursor.close()


def verify_read_only_enforced(conn, *, probe_table: str = "hotels", probe_column: str = "city") -> None:
    cursor = conn.cursor()
    try:
        cursor.execute(f"UPDATE `{probe_table}` SET `{probe_column}` = `{probe_column}` WHERE 1 = 0")
    except mysql.connector.Error as exc:
        if exc.errno != READ_ONLY_ERRNO:
            raise ReadOnlyEnforcementError(
                f"UPDATE bi chan nhung KHONG phai do READ ONLY (errno={exc.errno}, ky vong "
                f"{READ_ONLY_ERRNO}): {exc}"
            ) from exc
        return
    finally:
        cursor.close()
    raise ReadOnlyEnforcementError(
        "SET SESSION TRANSACTION READ ONLY KHONG chan duoc UPDATE - ranh gioi an toan hong, dung ngay."
    )


@dataclass(frozen=True)
class WarehouseSnapshot:

    database: str
    batch_id: str
    source_manifest_sha256: str
    cohort_manifest_sha256: str | None
    ownership_manifest_sha256: str | None
    canonicalization_version: str
    canonicalization_git_commit: str
    batch_finished_at: str

    def to_manifest_dict(self) -> dict[str, Any]:
        return {
            "warehouse_database": self.database, "batch_id": self.batch_id,
            "source_manifest_sha256": self.source_manifest_sha256,
            "cohort_manifest_sha256": self.cohort_manifest_sha256,
            "ownership_manifest_sha256": self.ownership_manifest_sha256,
            "canonicalization_version": self.canonicalization_version,
            "canonicalization_git_commit": self.canonicalization_git_commit,
            "batch_finished_at": self.batch_finished_at,
        }


def load_pointer(pointer_path: Path = DEFAULT_POINTER_PATH) -> dict[str, Any]:
    if not pointer_path.exists():
        raise SnapshotVerificationError(
            f"khong tim thay {pointer_path} - chua co warehouse nao duoc promote, EDA khong the chay."
        )
    return json.loads(pointer_path.read_text(encoding="utf-8"))


def _verify_snapshot(conn, pointer: dict[str, Any]) -> WarehouseSnapshot:
    from app.warehouse.registry import verify_source_manifest

    batch_id = pointer["batch_id"]
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("SELECT * FROM etl_import_batches WHERE batch_id=%s", (batch_id,))
        batch = cursor.fetchone()
    finally:
        cursor.close()
    if batch is None:
        raise SnapshotVerificationError(f"pointer tro batch {batch_id!r} nhung khong ton tai trong DB.")
    if batch["status"] != "pass":
        raise SnapshotVerificationError(f"batch {batch_id!r} co status={batch['status']!r} != 'pass'.")
    manifest_sha = verify_source_manifest(conn, batch_id)
    return WarehouseSnapshot(
        database=pointer["warehouse_database"], batch_id=batch_id, source_manifest_sha256=manifest_sha,
        cohort_manifest_sha256=pointer.get("cohort_manifest_sha256"),
        ownership_manifest_sha256=pointer.get("ownership_manifest_sha256"),
        canonicalization_version=batch["canonicalization_version"],
        canonicalization_git_commit=batch["canonicalization_git_commit"],
        batch_finished_at=str(batch["finished_at"]),
    )


@contextmanager
def connect(*, pointer_path: Path = DEFAULT_POINTER_PATH) -> Iterator[tuple[Any, WarehouseSnapshot]]:
    pointer = load_pointer(pointer_path)
    with _connect_raw(pointer["warehouse_database"]) as conn:
        try:
            enforce_read_only_session(conn)
            snapshot = _verify_snapshot(conn, pointer)
            yield conn, snapshot
        finally:
            conn.rollback()


def _coerce_decimal_columns(df: pd.DataFrame) -> pd.DataFrame:
    for column in df.columns:
        if df[column].map(lambda value: isinstance(value, decimal.Decimal)).any():
            df[column] = df[column].astype("float64")
    return df


def read_sql(conn, sql: str, params: tuple = ()) -> pd.DataFrame:
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(sql, params)
        rows = cursor.fetchall()
        columns = [d[0] for d in cursor.description] if cursor.description else []
    finally:
        cursor.close()
    return _coerce_decimal_columns(pd.DataFrame(rows, columns=columns))
