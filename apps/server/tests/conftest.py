"""测试夹具：真实 PostgreSQL 事务隔离，每个测试后回滚/清表。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("TRADING_DATABASE_URL", "postgresql+psycopg://trading:trading@127.0.0.1:55432/trading")
os.environ.setdefault("TRADING_DATA_DIR", "/tmp/trading-test-data")

from trading.config import reset_settings  # noqa: E402
from trading.db import dispose_engine, get_engine  # noqa: E402
from trading.main import create_app  # noqa: E402
from trading.models import Base  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _schema():
    reset_settings()
    engine = get_engine()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield
    dispose_engine()


@pytest.fixture(autouse=True)
def _clean_tables():
    yield
    engine = get_engine()
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.exec_driver_sql(f'TRUNCATE TABLE "{table.name}" RESTART IDENTITY CASCADE')


@pytest.fixture
def app():
    return create_app()


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c
