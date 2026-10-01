# Tests for the EDA read-only connection, snapshot pointer and decimal coercion
from __future__ import annotations

import decimal
import json
import uuid
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

import db


def test_coerce_decimal_columns_ep_ve_float64():
    df = pd.DataFrame({
        "price_per_night": [decimal.Decimal("100.50"), decimal.Decimal("200.00"), None],
        "hotel_id": ["h1", "h2", "h3"],
    })
    out = db._coerce_decimal_columns(df)
    assert out["price_per_night"].dtype == "float64"
    assert out["price_per_night"].tolist()[0] == pytest.approx(100.50)
    assert pd.isna(out["price_per_night"].tolist()[2])
    assert out["hotel_id"].tolist() == ["h1", "h2", "h3"]


def test_coerce_decimal_columns_cho_phep_tinh_quantile_khong_loi():
    df = pd.DataFrame({"price_per_night": [decimal.Decimal(x) for x in ("100", "200", "300")]})
    out = db._coerce_decimal_columns(df)
    assert out["price_per_night"].quantile(0.5) == pytest.approx(200.0)


def test_load_pointer_khong_ton_tai_thi_fail(tmp_path):
    with pytest.raises(db.SnapshotVerificationError, match="khong tim thay"):
        db.load_pointer(tmp_path / "khong_ton_tai.json")


def test_load_pointer_doc_dung_json(tmp_path):
    path = tmp_path / "pointer.json"
    payload = {"warehouse_database": "warehouse_x", "batch_id": "b1"}
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert db.load_pointer(path) == payload


@pytest.fixture()
def disposable_db():
    name = f"wh_eda_smoketest_{uuid.uuid4().hex[:12]}"
    with db._connect_raw(None) as conn:
        cursor = conn.cursor()
        try:
            cursor.execute(f"CREATE DATABASE `{name}`")
            cursor.execute(f"CREATE TABLE `{name}`.hotels (hotel_id VARCHAR(50) PRIMARY KEY, city VARCHAR(50))")
            cursor.execute(f"INSERT INTO `{name}`.hotels (hotel_id, city) VALUES ('h1', 'Ha Noi')")
            conn.commit()
        finally:
            cursor.close()
    try:
        yield name
    finally:
        with db._connect_raw(None) as conn:
            cursor = conn.cursor()
            cursor.execute(f"DROP DATABASE IF EXISTS `{name}`")
            conn.commit()
            cursor.close()


@pytest.mark.mysql
def test_enforce_read_only_chan_update_tren_disposable_db(disposable_db):
    with db._connect_raw(disposable_db) as conn:
        db.enforce_read_only_session(conn)
        db.verify_read_only_enforced(conn)


@pytest.mark.mysql
@pytest.mark.parametrize("sql", [
    "UPDATE hotels SET city='X' WHERE hotel_id='h1'",
    "DELETE FROM hotels WHERE hotel_id='h1'",
    "INSERT INTO hotels (hotel_id, city) VALUES ('h2', 'Y')",
    "CREATE TABLE probe (i INT)",
])
def test_moi_dang_ghi_deu_bi_chan_sau_read_only(disposable_db, sql):
    with db._connect_raw(disposable_db) as conn:
        db.enforce_read_only_session(conn)
        cursor = conn.cursor()
        try:
            with pytest.raises(Exception) as exc_info:
                cursor.execute(sql)
            assert getattr(exc_info.value, "errno", None) == db.READ_ONLY_ERRNO
        finally:
            cursor.close()
            conn.rollback()


@pytest.mark.mysql
def test_select_van_chay_duoc_sau_read_only(disposable_db):
    with db._connect_raw(disposable_db) as conn:
        db.enforce_read_only_session(conn)
        result = db.read_sql(conn, "SELECT hotel_id, city FROM hotels")
        assert result.to_dict("records") == [{"hotel_id": "h1", "city": "Ha Noi"}]


@pytest.mark.mysql
def test_verify_read_only_enforced_tu_phat_hien_neu_khong_bi_chan(disposable_db):
    with db._connect_raw(disposable_db) as conn:
        with pytest.raises(db.ReadOnlyEnforcementError, match="KHONG chan duoc UPDATE"):
            db.verify_read_only_enforced(conn)
        conn.rollback()


@pytest.mark.mysql
def test_connect_thuc_su_bi_chan_ghi_khong_can_goi_verify_rieng(disposable_db, monkeypatch, tmp_path):
    with db._connect_raw(disposable_db) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "CREATE TABLE etl_import_batches (batch_id VARCHAR(40) PRIMARY KEY, status VARCHAR(20), "
            "source_manifest_sha256 CHAR(64), canonicalization_version VARCHAR(50), "
            "canonicalization_git_commit VARCHAR(64), finished_at DATETIME)"
        )
        cursor.execute(
            "INSERT INTO etl_import_batches VALUES ('b1','pass',%s,'v1','deadbeef',NOW())", ("0" * 64,)
        )
        cursor.execute("CREATE TABLE etl_import_sources (import_batch_id VARCHAR(40), source_code VARCHAR(20))")
        conn.commit()
        cursor.close()

    pointer_path = tmp_path / "pointer.json"
    pointer_path.write_text(json.dumps({"warehouse_database": disposable_db, "batch_id": "b1"}), encoding="utf-8")

    with patch("app.warehouse.registry.verify_source_manifest", return_value="0" * 64):
        with db.connect(pointer_path=pointer_path) as (conn, snapshot):
            assert snapshot.database == disposable_db and snapshot.batch_id == "b1"
            cursor = conn.cursor()
            with pytest.raises(Exception) as exc_info:
                cursor.execute("UPDATE hotels SET city='Z' WHERE 1=0")
            assert getattr(exc_info.value, "errno", None) == db.READ_ONLY_ERRNO
            cursor.close()
            conn.rollback()
