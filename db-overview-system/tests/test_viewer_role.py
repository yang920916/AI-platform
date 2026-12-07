"""用 sql/bootstrap_roles.sql 建出來的唯讀帳號：看得到結構，只讀得到非敏感欄位，寫不進去。"""

import psycopg2
import psycopg2.errors
import pytest

from backend import catalog, database

from .conftest import VIEWER_PASSWORD, VIEWER_ROLE, admin_connect_kwargs


def _viewer_connection():
    kwargs = admin_connect_kwargs()
    kwargs.update(user=VIEWER_ROLE, password=VIEWER_PASSWORD)
    conn = psycopg2.connect(**kwargs)
    conn.autocommit = True
    return conn


def test_viewer_sees_structure_of_every_subsystem(as_viewer_db):
    detail = catalog.get_subsystem("dbo_fixture_secret")

    table = detail["tables"][0]
    assert table["name"] == "accounts"
    assert [c["name"] for c in table["columns"]] == ["id", "username", "password_hash"]
    assert table["approx_rows"] == 1
    assert table["total_bytes"] > 0

    shop = catalog.get_subsystem("dbo_fixture_shop")
    assert len(shop["relations"]) == 2
    assert {item["schema"] for item in catalog.list_subsystems()} >= {"dbo_fixture_shop", "dbo_fixture_secret"}


def test_viewer_can_read_open_columns_but_not_masked_ones(as_viewer_db):
    # 資料庫層的遮罩：同一張表，username 讀得到，password_hash 連查詢都被資料庫拒絕。
    assert database.fetch_all("SELECT username FROM dbo_fixture_secret.accounts") == [{"username": "alice"}]
    with pytest.raises(psycopg2.errors.InsufficientPrivilege):
        database.fetch_all("SELECT password_hash FROM dbo_fixture_secret.accounts")
    with pytest.raises(psycopg2.errors.InsufficientPrivilege):
        database.fetch_all("SELECT * FROM dbo_fixture_secret.accounts")  # * 包含被遮罩的欄位
    with pytest.raises(psycopg2.errors.InsufficientPrivilege):
        database.fetch_all("SELECT id FROM dbo_fixture_secret.accounts WHERE password_hash = 'x'")  # 不能拿來篩選


WRITES = (
    "INSERT INTO dbo_fixture_shop.lonely_notes (id, body) VALUES (1, 'x')",
    "UPDATE dbo_fixture_secret.accounts SET username = 'mallory'",
    "DELETE FROM dbo_fixture_secret.accounts",
    "CREATE TABLE public.dbo_fixture_intruder (id integer)",
)


def test_viewer_sessions_are_read_only_by_default(fixture_schemas):
    # 臨時表是任何帳號預設都有權限建的，所以能單獨看出「預設唯讀」這道設定有沒有生效
    # （其他寫入語句會先被權限檢查擋下，看不出這一層）。
    conn = _viewer_connection()
    try:
        with conn.cursor() as cur:
            with pytest.raises(psycopg2.errors.ReadOnlySqlTransaction):
                cur.execute("CREATE TEMP TABLE dbo_fixture_tmp (id integer)")
            cur.execute("SET default_transaction_read_only = off")  # 對照：關掉之後同一句就能執行
            cur.execute("CREATE TEMP TABLE dbo_fixture_tmp (id integer)")
    finally:
        conn.close()


def test_viewer_cannot_write_even_if_read_only_is_switched_off(fixture_schemas):
    # 第二道防線：帳號本身沒有任何寫入權限，不是只靠「預設唯讀」這個可以被 SET 掉的設定。
    conn = _viewer_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SET default_transaction_read_only = off")
            for statement in WRITES:
                with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                    cur.execute(statement)
    finally:
        conn.close()


def test_viewer_reads_the_migration_tracker(as_viewer_db):
    status = catalog.migration_status("public")
    if status is None:
        pytest.skip("這個資料庫還沒有 public.schema_migrations")
    assert status["version"]
    # 同一個 schema 裡的其他資料表，只有非敏感欄位讀得到。
    assert database.fetch_all("SELECT id FROM public.dbo_fixture_other") == [{"id": 1}]
    with pytest.raises(psycopg2.errors.InsufficientPrivilege):
        database.fetch_all("SELECT secret_note FROM public.dbo_fixture_other")


def test_migration_status_degrades_when_the_tracker_is_unreadable(fixture_schemas, monkeypatch):
    # 沒有被授權讀紀錄表的帳號：回 None，不是讓整個總覽報錯。
    admin = admin_connect_kwargs()
    with fixture_schemas.cursor() as cur:
        cur.execute("CREATE ROLE dbo_fixture_nogrant LOGIN PASSWORD 'nogrant-test-only'")
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (admin["dbname"],))
        cur.execute(f'GRANT CONNECT ON DATABASE "{admin["dbname"]}" TO dbo_fixture_nogrant')
    try:
        monkeypatch.setattr(
            catalog.subsystems, "tracker_for", lambda schema, source="platform": ("public", "schema_migrations", "versioned")
        )
        from backend.config import config

        monkeypatch.setattr(config, "db_host", admin["host"])
        monkeypatch.setattr(config, "db_port", admin["port"])
        monkeypatch.setattr(config, "db_name", admin["dbname"])
        monkeypatch.setattr(config, "db_user", "dbo_fixture_nogrant")
        monkeypatch.setattr(config, "db_password", "nogrant-test-only")
        database.close_db_pool()
        assert catalog.migration_status("public") is None
    finally:
        database.close_db_pool()
        with fixture_schemas.cursor() as cur:
            cur.execute("DROP OWNED BY dbo_fixture_nogrant")
            cur.execute("DROP ROLE dbo_fixture_nogrant")
