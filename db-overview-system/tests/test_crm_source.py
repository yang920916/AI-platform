"""其他資料來源（以第二個資料庫模擬 CRM）：結構模式、功能群組、連不上時降級。"""

import time

import psycopg2
import psycopg2.errors
import pytest

from backend import catalog, database
from backend.config import config

from .conftest import (
    CRM_DB, CRM_RO_PASSWORD, CRM_RO_ROLE, CRM_SECRET, SOURCE_ROLE_SQL, admin_connect_kwargs,
    crm_source_settings, session_headers,
)

DETAIL = "/api/sources/crm/subsystems/public"


def _crm_connect(user=CRM_RO_ROLE, password=CRM_RO_PASSWORD):
    conn = psycopg2.connect(**dict(admin_connect_kwargs(), dbname=CRM_DB, user=user, password=password))
    conn.autocommit = True
    return conn


def _can_select(sql: str) -> bool:
    conn = _crm_connect()
    try:
        with conn.cursor() as cur:
            try:
                cur.execute(sql)
                return True
            except psycopg2.errors.InsufficientPrivilege:
                return False
    finally:
        conn.close()


# ---- 概覽：CRM 是另一個資料來源，平台原本的內容不變 ----


def test_overview_lists_the_crm_source_next_to_the_platform(crm_client, admin_headers):
    body = crm_client.get("/api/overview", headers=admin_headers).json()

    assert {"database", "totals", "subsystems"} <= set(body)  # 平台原本的欄位完全不變
    assert body["database"]["name"] != CRM_DB
    [crm] = body["extra_sources"]
    assert (crm["id"], crm["label"], crm["available"], crm["rows_enabled"]) == ("crm", "CRM", True, False)
    assert crm["database"]["name"] == CRM_DB
    [public] = crm["subsystems"]
    assert public["name"] == "CRM 客戶關係管理"
    assert public["source"] == "crm" and public["grouped"] is True
    assert public["table_count"] == crm["totals"]["tables"] == 11
    assert CRM_SECRET not in str(body)


def test_platform_subsystems_are_not_grouped_and_keep_their_shape(crm_client, admin_headers):
    detail = crm_client.get("/api/subsystems/dbo_fixture_shop", headers=admin_headers).json()
    assert "groups" not in detail and "group_links" not in detail
    assert detail["source"] == "platform" and detail["rows_enabled"] is True
    assert all("group" not in t for t in detail["tables"])


# ---- 功能群組 ----


def test_crm_detail_is_grouped_with_the_real_configuration(crm_client, admin_headers):
    detail = crm_client.get(DETAIL, headers=admin_headers).json()

    groups = {g["id"]: g for g in detail["groups"]}
    assert {gid: g["table_count"] for gid, g in groups.items() if g["table_count"]} == {
        "accounts": 2, "customers": 2, "quotes": 2, "orders": 2, "commissions": 1, "misc": 1, "_ungrouped": 1,
    }
    assert groups["commissions"]["name"] == "佣金"
    assert groups["_ungrouped"]["name"] == "未分類"  # 沒登記的新資料表不會漏看
    assert len(detail["groups"]) == 16  # 15 組 + 未分類
    by_table = {t["name"]: t["group"] for t in detail["tables"]}
    assert by_table["users"] == "accounts" and by_table["order_items"] == "orders"
    assert by_table["zz_new_feature"] == "_ungrouped" and by_table["schema_migrations"] == "misc"
    assert sum(g["table_count"] for g in detail["groups"]) == len(detail["tables"])


def test_group_links_skip_the_hub_table(crm_client, admin_headers):
    detail = crm_client.get(DETAIL, headers=admin_headers).json()

    assert detail["hub_tables"] == ["users"]
    assert detail["group_links"] == [
        {"a": "commissions", "b": "orders", "count": 1},
        {"a": "customers", "b": "orders", "count": 1},
        {"a": "customers", "b": "quotes", "count": 1},
    ]  # 指向 users 的外鍵（建立者之類）不算
    # 完整的關聯仍然都在，ER 圖要用（含 users 的自我參照與指向 users 的外鍵）。
    pairs = {(r["table"], r["ref_table"]) for r in detail["relations"]}
    assert {("users", "users"), ("orders", "users"), ("commissions", "users"), ("orders", "customers")} <= pairs


def test_migration_version_comes_from_the_latest_filename(crm_client, admin_headers):
    detail = crm_client.get(DETAIL, headers=admin_headers).json()

    assert detail["migration"] == {
        "version": "068", "filename": "068_overseas_order_deliveries.sql", "applied_at": None, "applied_count": 3,
    }


# ---- 結構模式：不提供任何資料內容 ----


def test_columns_are_structure_only(crm_client, admin_headers):
    detail = crm_client.get(DETAIL, headers=admin_headers).json()

    assert detail["rows_enabled"] is False
    users = next(t for t in detail["tables"] if t["name"] == "users")
    assert [c["name"] for c in users["columns"]] == ["id", "username", "password_hash", "created_by"]
    assert {c["access"] for t in detail["tables"] for c in t["columns"]} == {"structure"}  # 不是「尚未開放」
    assert all(c["mask_reason"] is None for c in users["columns"])
    assert users["primary_key"] == ["id"] and users["approx_rows"] == 2
    assert next(c for c in users["columns"] if c["name"] == "created_by")["is_fk"] is True


def test_rows_are_refused_before_anything_is_read_or_logged(crm_client, admin_headers, log_rows):
    before = len(log_rows())

    for params in ({}, {"page": 2}, {"q": "boss"}, {"sort": "username"}):
        response = crm_client.get(f"{DETAIL}/tables/users/rows", params=params, headers=admin_headers)
        assert response.status_code == 403
        assert "只看結構" in response.json()["detail"]
        assert CRM_SECRET not in response.text

    assert len(log_rows()) == before  # 被拒絕的請求不會留下檢視紀錄


def test_the_read_only_account_cannot_read_any_table_content():
    # 資料庫層：連線帳號對 CRM 的任何資料表都讀不到內容（資料庫本身拒絕，不是程式沒去讀）。
    for statement in (
        "SELECT * FROM users",
        "SELECT password_hash FROM users",
        "SELECT username FROM users",
        "SELECT name, phone FROM customers",
        "SELECT count(*) FROM customers",
        "SELECT note FROM zz_new_feature",
        "SELECT checksum FROM schema_migrations",
        "SELECT * FROM schema_migrations",
    ):
        assert not _can_select(statement), statement
    assert _can_select("SELECT filename FROM schema_migrations")  # 唯一的例外，用來顯示結構版本


def test_the_read_only_account_cannot_write_and_sessions_are_read_only():
    conn = _crm_connect()
    try:
        with conn.cursor() as cur:
            with pytest.raises(psycopg2.errors.ReadOnlySqlTransaction):
                cur.execute("CREATE TEMP TABLE dbo_fixture_tmp (id integer)")
            cur.execute("SET default_transaction_read_only = off")  # 第二道防線：連權限都沒有
            for statement in (
                "INSERT INTO customers (name) VALUES ('x')",
                "UPDATE users SET username = 'mallory'",
                "DELETE FROM orders",
                "CREATE TABLE public.dbo_fixture_intruder (id integer)",
            ):
                with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                    cur.execute(statement)
    finally:
        conn.close()


def test_no_endpoint_returns_crm_row_contents(crm_client, admin_headers):
    for url in ("/api/overview", DETAIL, f"{DETAIL}/tables/users/rows", f"{DETAIL}/tables/zz_new_feature/rows"):
        text = crm_client.get(url, headers=admin_headers).text
        assert CRM_SECRET not in text and "secret-business-note" not in text and "0912-" not in text


# ---- 權限與錯誤處理 ----


def test_unknown_sources_and_schemas_are_not_found(crm_client, admin_headers):
    assert crm_client.get("/api/sources/nope/subsystems/public", headers=admin_headers).status_code == 404
    assert crm_client.get("/api/sources/crm/subsystems/nope", headers=admin_headers).status_code == 404
    assert crm_client.get("/api/sources/crm/subsystems/pg_catalog", headers=admin_headers).status_code == 404
    assert crm_client.get("/api/sources/nope/subsystems/public/tables/users/rows", headers=admin_headers).status_code == 404
    # 平台的路徑也能用同一組新路由查（來源 platform）。
    assert crm_client.get("/api/sources/platform/subsystems/dbo_fixture_shop", headers=admin_headers).status_code == 200


def test_new_endpoints_are_admin_only(crm_client):
    for url in (DETAIL, f"{DETAIL}/tables/users/rows"):
        assert crm_client.get(url).status_code == 401
        assert crm_client.get(url, headers=session_headers([])).status_code == 403
        assert crm_client.get(url, headers=session_headers(["iam:user"])).status_code == 403


# ---- CRM 連不上：只有那一塊降級 ----


def test_an_unreachable_source_only_degrades_its_own_block(viewer_client, admin_headers, monkeypatch):
    monkeypatch.setattr(config, "extra_sources", {"crm": crm_source_settings(port=1)})  # 連不上的埠
    monkeypatch.setattr(config, "source_retry_cooldown_seconds", 0.0)
    database.close_db_pool()

    overview = viewer_client.get("/api/overview", headers=admin_headers)

    assert overview.status_code == 200
    body = overview.json()
    assert body["subsystems"] and body["totals"]["tables"] > 0  # 平台完全正常
    [crm] = body["extra_sources"]
    assert crm["available"] is False and "無法連線" in crm["message"]
    assert crm["subsystems"] == [] and crm["database"] is None
    assert viewer_client.get(DETAIL, headers=admin_headers).status_code == 503
    assert viewer_client.get("/api/subsystems/dbo_fixture_shop", headers=admin_headers).status_code == 200


def test_an_unreachable_source_logs_the_real_reason_but_never_the_password(viewer_client, admin_headers, monkeypatch, capsys):
    monkeypatch.setattr(config, "extra_sources", {"crm": crm_source_settings(port=1, password="secret-pw-test-only")})
    monkeypatch.setattr(config, "source_retry_cooldown_seconds", 0.0)
    database.close_db_pool()

    viewer_client.get("/api/overview", headers=admin_headers)

    logged = capsys.readouterr().err
    assert "無法連線到資料來源 crm" in logged
    assert f"127.0.0.1:1/{CRM_DB}" in logged and CRM_RO_ROLE in logged  # 主機、埠、資料庫、帳號
    assert "refused" in logged.lower() or "could not connect" in logged.lower()  # 資料庫回報的原因
    assert "secret-pw-test-only" not in logged


def test_a_failed_source_is_not_retried_during_the_cooldown(viewer_client, admin_headers, monkeypatch):
    monkeypatch.setattr(config, "extra_sources", {"crm": crm_source_settings(port=1)})
    monkeypatch.setattr(config, "source_retry_cooldown_seconds", 60.0)
    database.close_db_pool()
    attempts = []
    real_pool = database.psycopg2.pool.ThreadedConnectionPool

    def counting_pool(*args, **kwargs):
        if kwargs.get("dbname") == CRM_DB:
            attempts.append(1)
        return real_pool(*args, **kwargs)

    monkeypatch.setattr(database.psycopg2.pool, "ThreadedConnectionPool", counting_pool)

    for _ in range(3):
        viewer_client.get("/api/overview", headers=admin_headers)

    assert len(attempts) == 1  # 失敗一次之後，冷卻期間直接回報無法連線，不再等連線逾時


def test_the_source_recovers_after_the_cooldown(viewer_client, admin_headers, crm_database, monkeypatch):
    monkeypatch.setattr(config, "extra_sources", {"crm": crm_source_settings(port=1)})
    monkeypatch.setattr(config, "source_retry_cooldown_seconds", 0.2)
    database.close_db_pool()
    assert viewer_client.get("/api/overview", headers=admin_headers).json()["extra_sources"][0]["available"] is False

    monkeypatch.setattr(config, "extra_sources", {"crm": crm_source_settings()})  # 對方恢復了
    time.sleep(0.3)

    assert viewer_client.get("/api/overview", headers=admin_headers).json()["extra_sources"][0]["available"] is True


def test_a_dropped_connection_is_replaced_on_the_next_request(crm_client, admin_headers, fixture_schemas):
    assert crm_client.get(DETAIL, headers=admin_headers).status_code == 200
    with fixture_schemas.cursor() as cur:  # 模擬對方重啟：把 CRM 這邊的連線全部踢掉
        cur.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND usename = %s",
                    (CRM_DB, CRM_RO_ROLE))
    # 斷線後的第一個請求就會丟掉壞掉的連線、重新連，不會回 500。
    assert crm_client.get(DETAIL, headers=admin_headers).status_code == 200
    assert crm_client.get(DETAIL, headers=admin_headers).status_code == 200


# ---- 唯讀帳號的建立方式（sql/source_structure_role.sql） ----


def _run_role_sql(crm_database, password, role=CRM_RO_ROLE):
    conn = psycopg2.connect(**crm_database)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('db_overview.viewer_role', %s, false), set_config('db_overview.viewer_password', %s, false)",
                        (role, password))
            cur.execute(SOURCE_ROLE_SQL.read_text(encoding="utf-8"))
    finally:
        conn.close()


def test_rerunning_the_role_sql_restores_structure_mode(crm_database):
    admin = psycopg2.connect(**crm_database)
    admin.autocommit = True
    try:
        with admin.cursor() as cur:  # 有人手動多授權了
            cur.execute(f'GRANT SELECT ON customers TO "{CRM_RO_ROLE}"')
            cur.execute(f'GRANT SELECT (password_hash) ON users TO "{CRM_RO_ROLE}"')
        assert _can_select("SELECT name FROM customers") and _can_select("SELECT password_hash FROM users")

        _run_role_sql(crm_database, CRM_RO_PASSWORD)

        assert not _can_select("SELECT name FROM customers")
        assert not _can_select("SELECT password_hash FROM users")
        assert _can_select("SELECT filename FROM schema_migrations")
    finally:
        admin.close()


def test_the_role_sql_can_rotate_the_password(crm_database):
    try:
        _run_role_sql(crm_database, "rotated-password-test-only")
        _crm_connect(password="rotated-password-test-only").close()
        with pytest.raises(psycopg2.OperationalError):
            _crm_connect(password=CRM_RO_PASSWORD)
    finally:
        _run_role_sql(crm_database, CRM_RO_PASSWORD)
    _crm_connect().close()


def test_the_role_sql_refuses_to_run_without_a_password(crm_database):
    conn = psycopg2.connect(**crm_database)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('db_overview.viewer_password', '', false)")
            with pytest.raises(psycopg2.errors.RaiseException):
                cur.execute(SOURCE_ROLE_SQL.read_text(encoding="utf-8"))
    finally:
        conn.close()


def test_catalog_functions_accept_the_source_argument(as_viewer_db, with_crm_source):
    assert catalog.database_info("crm")["name"] == CRM_DB
    assert [s["schema"] for s in catalog.list_subsystems("crm")] == ["public"]
    assert catalog.get_table("public", "orders", "crm")["group"] == "orders"
    assert catalog.get_table("public", "orders", "platform") is None
