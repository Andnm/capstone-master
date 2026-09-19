# Pytest setup for EDA tests: sys.path, MySQL opt-in skip and shared fixture warehouses
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("MPLBACKEND", "Agg")

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

EDA_DIR = SRC_DIR.parent
if str(EDA_DIR) not in sys.path:
    sys.path.insert(0, str(EDA_DIR))


def pytest_collection_modifyitems(config, items):
    if os.environ.get("EDA_SMOKE") == "1":
        return
    skip_mysql = pytest.mark.skip(reason="can MySQL that - dat EDA_SMOKE=1 de chay")
    for item in items:
        if "mysql" in item.keywords:
            item.add_marker(skip_mysql)


@pytest.fixture(scope="session")
def price_wh(tmp_path_factory):
    import fixture_specs
    from warehouse_fixture import build_fixture_warehouse

    with build_fixture_warehouse(tmp_path_factory.mktemp("price_wh"), **fixture_specs.price_fixture_spec()) as fx:
        yield fx


@pytest.fixture(scope="session")
def collision_wh(tmp_path_factory):
    import fixture_specs
    from warehouse_fixture import build_fixture_warehouse

    with build_fixture_warehouse(tmp_path_factory.mktemp("collision_wh"), **fixture_specs.collision_fixture_spec()) as fx:
        yield fx


@pytest.fixture(scope="session")
def price_db(price_wh):
    import db

    with db.connect(pointer_path=price_wh["pointer_path"]) as (conn, snapshot):
        yield conn, snapshot, price_wh


@pytest.fixture(scope="session")
def collision_db(collision_wh):
    import db

    with db.connect(pointer_path=collision_wh["pointer_path"]) as (conn, snapshot):
        yield conn, snapshot, collision_wh


@pytest.fixture(scope="session")
def turnover_wh(tmp_path_factory):
    import fixture_specs
    from warehouse_fixture import build_fixture_warehouse

    with build_fixture_warehouse(tmp_path_factory.mktemp("turnover_wh"), **fixture_specs.turnover_fixture_spec()) as fx:
        yield fx


@pytest.fixture(scope="session")
def turnover_db(turnover_wh):
    import db

    with db.connect(pointer_path=turnover_wh["pointer_path"]) as (conn, snapshot):
        yield conn, snapshot, turnover_wh
