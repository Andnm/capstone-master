# Read-only MySQL connection helper that verifies a UTC session timezone
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[3] / "backend"


class SessionTimezoneError(RuntimeError):
    pass


def verify_utc_session(conn) -> None:
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT @@session.time_zone")
        value = cursor.fetchone()[0]
    finally:
        cursor.close()
    if str(value) != "+00:00":
        raise SessionTimezoneError(f"session time_zone={value!r}, can '+00:00' - khong duoc ghi nhan TIMESTAMP la UTC.")


def connect_utc_readonly(database: str, *, max_execution_ms: int = 120_000):
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))
    import mysql.connector
    from dotenv import load_dotenv

    load_dotenv(BACKEND / ".env", override=False)
    from app.core.config import settings
    conn = mysql.connector.connect(host=settings.DB_HOST, port=settings.DB_PORT, user=settings.DB_USER, password=settings.DB_PASSWORD, database=database,
                                   connection_timeout=10, autocommit=True)
    cursor = conn.cursor()
    try:
        cursor.execute("SET SESSION time_zone = '+00:00'")
        cursor.execute(f"SET SESSION max_execution_time = {int(max_execution_ms)}")
        cursor.execute("SET SESSION TRANSACTION READ ONLY")
    finally:
        cursor.close()
    verify_utc_session(conn)
    return conn.cursor(dictionary=True), conn
