import importlib
import os
from pathlib import Path

import psycopg2
import pytest

ROOT = Path(__file__).resolve().parents[2]
MIGRATION_SQL = ROOT / "database" / "migrations" / "0001_init.sql"
TEST_SCHEMA = "pii_test"


def _load_root_env() -> dict:
    env_path = ROOT / ".env"
    values = {}
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, _, value = stripped.partition("=")
            values[key.strip()] = value.strip()
    return values


def _pii_test_ddl() -> str:
    sql = MIGRATION_SQL.read_text(encoding="utf-8")
    start = sql.index("CREATE TABLE pii.app_users")
    section = sql[start:]
    ddl = section.replace("pii.", f"{TEST_SCHEMA}.")
    # 0011 加了 app_sessions.central_marker，程式邏輯（create_session／
    # get_session_central_marker）依賴這個欄位存在，只複製 0001 的建表
    # SQL 不夠，這裡補一份對應的 ALTER。
    ddl += f"\nALTER TABLE {TEST_SCHEMA}.app_sessions ADD COLUMN central_marker TEXT;\n"
    return ddl


def _admin_database_url() -> str:
    admin_password = os.environ.get("POSTGRES_ADMIN_PASSWORD") or _load_root_env().get(
        "POSTGRES_ADMIN_PASSWORD"
    )
    if not admin_password:
        raise RuntimeError(
            "找不到 POSTGRES_ADMIN_PASSWORD，請確認根目錄 .env 已建立（cp .env.example .env）。"
        )
    return f"postgresql://app_admin:{admin_password}@127.0.0.1:5432/platform"


def _setup_test_schema(database_url: str) -> None:
    conn = psycopg2.connect(database_url)
    conn.autocommit = True
    with conn.cursor() as cursor:
        cursor.execute(f"DROP SCHEMA IF EXISTS {TEST_SCHEMA} CASCADE")
        cursor.execute(f"CREATE SCHEMA {TEST_SCHEMA}")
        cursor.execute(_pii_test_ddl())
    conn.close()


def _teardown_test_schema(database_url: str) -> None:
    conn = psycopg2.connect(database_url)
    conn.autocommit = True
    with conn.cursor() as cursor:
        cursor.execute(f"DROP SCHEMA IF EXISTS {TEST_SCHEMA} CASCADE")
    conn.close()


@pytest.fixture
def pii_db(monkeypatch):
    database_url = _admin_database_url()
    _setup_test_schema(database_url)

    monkeypatch.setenv("JWT_SECRET", "test-secret-for-api-at-least-32-bytes")
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("PII_DB_SCHEMA", TEST_SCHEMA)

    import backend.config
    import backend.database

    importlib.reload(backend.config)
    importlib.reload(backend.database)
    try:
        yield backend.database
    finally:
        backend.database.close_db_pool()
        _teardown_test_schema(database_url)
