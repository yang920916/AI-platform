"""檢視紀錄：每次看資料內容都留下一筆；寫不進去就不給看；紀錄不能改也不能刪。"""

import psycopg2
import psycopg2.errors
import pytest

from backend import database
from backend.config import config

from .conftest import (
    LOG_PASSWORD, LOG_ROLE, LOG_SCHEMA, SECRET_VALUE, VIEWER_PASSWORD, VIEWER_ROLE,
    admin_connect_kwargs, session_headers,
)

PEOPLE = "/api/subsystems/dbo_fixture_data/tables/people/rows"


def _connect(user, password):
    kwargs = admin_connect_kwargs()
    kwargs.update(user=user, password=password)
    conn = psycopg2.connect(**kwargs)
    conn.autocommit = True
    return conn


def test_each_browse_request_adds_one_log_entry(viewer_client, log_rows):
    headers = session_headers(["iam:admin"], username="boss", display_name="王管理")
    before = len(log_rows())

    viewer_client.get(PEOPLE, headers=headers)
    viewer_client.get(PEOPLE, params={"page": 2, "page_size": 25, "sort": "score", "desc": "true"}, headers=headers)
    viewer_client.get(PEOPLE, params={"column": "city", "q": "Taipei"}, headers=headers)
    viewer_client.get(PEOPLE, params={"q": "person007"}, headers=headers)

    entries = log_rows()[before:]
    assert len(entries) == 4
    assert {e["username"] for e in entries} == {"boss"}
    assert {e["display_name"] for e in entries} == {"王管理"}
    assert {(e["schema_name"], e["table_name"]) for e in entries} == {("dbo_fixture_data", "people")}
    plain, sorted_page, by_column, everywhere = entries
    assert (plain["page"], plain["page_size"], plain["sort_column"], plain["filter_text"]) == (1, 50, None, None)
    assert (sorted_page["page"], sorted_page["page_size"], sorted_page["sort_column"], sorted_page["sort_desc"]) == (2, 25, "score", True)
    assert (by_column["filter_column"], by_column["filter_text"]) == ("city", "Taipei")
    assert (everywhere["filter_column"], everywhere["filter_text"]) == (None, "person007")  # 搜尋所有欄位


def test_structure_pages_and_rejected_requests_are_not_logged(viewer_client, admin_headers, log_rows):
    before = len(log_rows())

    viewer_client.get("/api/overview", headers=admin_headers)
    viewer_client.get("/api/subsystems/dbo_fixture_data", headers=admin_headers)
    viewer_client.get("/api/masking", headers=admin_headers)
    viewer_client.get(PEOPLE, params={"sort": "nope"}, headers=admin_headers)  # 400
    viewer_client.get("/api/subsystems/dbo_fixture_data/tables/nope/rows", headers=admin_headers)  # 404
    viewer_client.get(PEOPLE)  # 401
    viewer_client.get(PEOPLE, headers=session_headers([]))  # 403

    assert len(log_rows()) == before


def test_no_log_means_no_data(viewer_client, admin_headers, monkeypatch, log_rows):
    # 紀錄帳號連不上或密碼錯：資料內容一律不提供（寧可不給看，也不要留下沒有紀錄的查看）。
    monkeypatch.setattr(config, "log_db_password", "wrong-password")
    monkeypatch.setattr(config, "log_connect_max_attempts", 1)
    monkeypatch.setattr(config, "db_connect_retry_seconds", 0.1)
    database.close_db_pool()

    response = viewer_client.get(PEOPLE, headers=admin_headers)

    assert response.status_code == 503
    assert "rows" not in response.json()
    assert "person001" not in response.text
    # 結構頁不受影響。
    assert viewer_client.get("/api/overview", headers=admin_headers).status_code == 200


def test_a_failed_log_write_blocks_the_data_even_when_the_account_connects(viewer_client, admin_headers, monkeypatch):
    # 能連上、但寫入失敗（例如 view_log 不存在）：同樣不給資料。
    monkeypatch.setattr(config, "log_schema", "no_such_schema")
    database.close_db_pool()

    response = viewer_client.get(PEOPLE, headers=admin_headers)

    assert response.status_code == 503
    assert "person001" not in response.text


def test_view_log_api_lists_newest_first_with_filters_and_paging(viewer_client, log_rows):
    boss = session_headers(["iam:admin"], username="boss_one", display_name="甲管理")
    other = session_headers(["iam:super_admin"], username="boss_two", display_name="乙管理")
    viewer_client.get(PEOPLE, headers=boss)
    viewer_client.get("/api/subsystems/dbo_fixture_secret/tables/accounts/rows", headers=other)

    body = viewer_client.get("/api/view-log", headers=boss).json()
    assert body["entries"][0]["username"] == "boss_two"  # 最新的在最前面
    assert body["entries"][0]["viewed_at"]
    assert {"schema_name", "table_name", "page", "filter_text"} <= set(body["entries"][0])

    by_user = viewer_client.get("/api/view-log", params={"q": "boss_one"}, headers=boss).json()
    assert by_user["entries"] and {e["username"] for e in by_user["entries"]} == {"boss_one"}
    by_table = viewer_client.get("/api/view-log", params={"q": "accounts"}, headers=boss).json()
    assert {e["table_name"] for e in by_table["entries"]} == {"accounts"}

    paged = viewer_client.get("/api/view-log", params={"page_size": 1}, headers=boss).json()
    assert len(paged["entries"]) == 1 and paged["has_more"] is True
    second = viewer_client.get("/api/view-log", params={"page_size": 1, "page": 2}, headers=boss).json()
    assert second["entries"][0]["id"] != paged["entries"][0]["id"]


def test_view_log_api_is_admin_only(viewer_client):
    assert viewer_client.get("/api/view-log").status_code == 401
    assert viewer_client.get("/api/view-log", headers=session_headers([])).status_code == 403


def test_the_log_never_contains_row_contents(viewer_client, admin_headers, log_rows):
    viewer_client.get("/api/subsystems/dbo_fixture_secret/tables/accounts/rows", headers=admin_headers)
    assert SECRET_VALUE not in str(log_rows())
    assert SECRET_VALUE not in viewer_client.get("/api/view-log", headers=admin_headers).text


# ---- 紀錄不能改、不能刪 ----


def test_the_log_account_can_only_insert_and_read(fixture_schemas):
    conn = _connect(LOG_ROLE, LOG_PASSWORD)
    try:
        with conn.cursor() as cur:
            cur.execute(f'INSERT INTO "{LOG_SCHEMA}".view_log (username, schema_name, table_name, page, page_size) VALUES (\'t\', \'s\', \'t\', 1, 1)')
            cur.execute(f'SELECT count(*) FROM "{LOG_SCHEMA}".view_log')
            for statement in (
                f'UPDATE "{LOG_SCHEMA}".view_log SET username = \'x\'',
                f'DELETE FROM "{LOG_SCHEMA}".view_log',
                f'TRUNCATE "{LOG_SCHEMA}".view_log',
                f'DROP TABLE "{LOG_SCHEMA}".view_log',
            ):
                with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                    cur.execute(statement)
            # 紀錄帳號也不能讀其他任何資料表。
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                cur.execute("SELECT username FROM dbo_fixture_secret.accounts")
    finally:
        conn.close()


def test_even_the_owner_cannot_update_delete_or_truncate_the_log(fixture_schemas):
    # 連資料表擁有者（app_admin）也一樣：觸發器擋掉，要動紀錄只能先拆掉觸發器，這個動作本身看得到。
    with fixture_schemas.cursor() as cur:
        cur.execute(f'INSERT INTO "{LOG_SCHEMA}".view_log (username, schema_name, table_name, page, page_size) VALUES (\'t\', \'s\', \'t\', 1, 1)')
        for statement in (
            f'UPDATE "{LOG_SCHEMA}".view_log SET username = \'x\'',
            f'DELETE FROM "{LOG_SCHEMA}".view_log',
            f'TRUNCATE "{LOG_SCHEMA}".view_log',
        ):
            with pytest.raises(psycopg2.errors.RaiseException) as excinfo:
                cur.execute(statement)
            assert "只能新增" in str(excinfo.value)


def test_the_read_only_account_cannot_write_the_log(fixture_schemas):
    conn = _connect(VIEWER_ROLE, VIEWER_PASSWORD)
    try:
        with conn.cursor() as cur:
            with pytest.raises((psycopg2.errors.InsufficientPrivilege, psycopg2.errors.ReadOnlySqlTransaction)):
                cur.execute(f'INSERT INTO "{LOG_SCHEMA}".view_log (username, schema_name, table_name, page, page_size) VALUES (\'t\', \'s\', \'t\', 1, 1)')
    finally:
        conn.close()
