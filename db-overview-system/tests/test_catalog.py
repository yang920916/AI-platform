from backend import catalog, database

import psycopg2.errors
import pytest


def _by_schema(items):
    return {item["schema"]: item for item in items}


def test_list_subsystems_finds_fixture_schemas_and_hides_test_schemas(as_admin_db):
    found = _by_schema(catalog.list_subsystems())

    assert "dbo_fixture_shop" in found
    assert "dbo_fixture_secret" in found
    assert not any(schema.endswith("_test") for schema in found)
    assert not any(schema.startswith("pg_") or schema == "information_schema" for schema in found)

    shop = found["dbo_fixture_shop"]
    assert shop["table_count"] == 4
    assert shop["description"] == "測試用子系統"  # 沒登記的 schema 用資料庫上的 COMMENT 當說明
    assert shop["total_bytes"] > 0
    assert 0 < shop["share"] <= 1
    assert shop["migration"] is None  # 沒有結構版本紀錄表


def test_known_subsystems_use_friendly_names(as_admin_db):
    found = _by_schema(catalog.list_subsystems())
    if "iam" not in found:
        pytest.skip("這個資料庫還沒套用 migration，沒有 iam schema")
    assert found["iam"]["name"] == "中央 IAM"


def test_get_subsystem_returns_tables_columns_and_relations(as_admin_db):
    detail = catalog.get_subsystem("dbo_fixture_shop")

    tables = {t["name"]: t for t in detail["tables"]}
    assert set(tables) == {"customers", "orders", "order_items", "lonely_notes"}
    assert tables["customers"]["comment"] == "客戶"
    assert tables["customers"]["column_count"] == 3

    columns = {c["name"]: c for c in tables["customers"]["columns"]}
    assert columns["id"]["is_pk"] is True
    assert columns["name"]["not_null"] is True
    assert columns["email"]["not_null"] is False
    assert columns["email"]["comment"] == "聯絡信箱"
    assert columns["name"]["type"] == "text"

    items = {c["name"]: c for c in tables["order_items"]["columns"]}
    assert items["order_id"]["is_pk"] and items["order_id"]["is_fk"]  # 複合主鍵＋關聯鍵
    assert items["line_no"]["is_pk"] and not items["line_no"]["is_fk"]

    relations = {(r["table"], r["ref_table"]): r for r in detail["relations"]}
    assert set(relations) == {("orders", "customers"), ("order_items", "orders")}
    assert relations[("orders", "customers")]["columns"] == ["customer_id"]
    assert relations[("orders", "customers")]["ref_columns"] == ["id"]
    assert relations[("orders", "customers")]["ref_schema"] == "dbo_fixture_shop"


def test_approx_rows_and_size_come_from_statistics(as_admin_db):
    detail = catalog.get_subsystem("dbo_fixture_shop")
    tables = {t["name"]: t for t in detail["tables"]}

    assert tables["customers"]["approx_rows"] == 50
    assert tables["orders"]["approx_rows"] == 20
    assert tables["customers"]["total_bytes"] > 0
    assert detail["approx_rows"] == sum(t["approx_rows"] for t in detail["tables"])


def test_unknown_or_hidden_schema_is_not_found(as_admin_db):
    assert catalog.get_subsystem("no_such_schema") is None
    assert catalog.get_subsystem("dbo_fixture_hidden_test") is None  # 符合 *_test，隱藏
    assert catalog.get_subsystem("pg_catalog") is None
    assert catalog.get_subsystem("information_schema") is None
    assert catalog.get_subsystem("x'; DROP SCHEMA public; --") is None


def test_migration_status_reads_the_tracker_table(as_admin_db):
    status = catalog.migration_status("public")
    if status is None:
        pytest.skip("這個資料庫還沒有 public.schema_migrations")
    assert len(status["version"]) == 4
    assert status["filename"].endswith(".sql")
    assert status["applied_count"] >= 1
    assert "T" in status["applied_at"]


def test_database_info(as_admin_db):
    info = catalog.database_info()
    assert info["name"]
    assert info["total_bytes"] > 0
    assert info["version"]


def test_every_query_runs_in_a_read_only_transaction(as_admin_db):
    # 連 app_admin 這種有寫入權限的帳號，透過這個子系統的連線也寫不進去。
    with pytest.raises(psycopg2.errors.ReadOnlySqlTransaction):
        database.fetch_all("INSERT INTO dbo_fixture_shop.lonely_notes (id, body) VALUES (1, 'x') RETURNING id")
    assert database.fetch_all("SELECT count(*) AS n FROM dbo_fixture_shop.lonely_notes")[0]["n"] == 0
