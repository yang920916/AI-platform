"""資安基本面：標頭、跨網站寫入、大小限制、注入、最小權限、不外洩。"""

import psycopg2
import pytest

from backend.config import config
from backend.session_auth import verify_data
from tests.conftest import TEST_PASSWORD, TEST_ROLE, TEST_SCHEMA, admin_connect_kwargs, new_card


def test_security_headers_on_pages_and_api(boss):
    for path in ("/", "/api/board", "/api/me"):
        response = boss.get(path)
        headers = response.headers
        csp = headers["content-security-policy"]
        assert "script-src 'self'" in csp and "'unsafe-inline'" not in csp.split("style-src")[0], path
        assert "frame-ancestors 'none'" in csp and "default-src 'self'" in csp
        assert headers["x-content-type-options"] == "nosniff" and headers["x-frame-options"] == "DENY"
        assert headers["cache-control"] == "no-store", path
        assert headers["referrer-policy"] == "same-origin"


def test_static_files_revalidate_each_time(boss):
    response = boss.get("/static/index.html")
    assert response.headers["cache-control"] == "no-cache"


def test_api_docs_are_not_exposed(anonymous):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert anonymous.get(path).status_code == 404, path


def test_static_path_traversal_is_not_served(boss):
    for path in ("/static/../config.py", "/static/..%2Fconfig.py", "/static/%2e%2e/config.py"):
        response = boss.get(path)
        assert response.status_code in (400, 404) and "gateway_secret" not in response.text, path


def test_cross_site_writes_are_refused(boss):
    card = new_card(boss)
    evil = boss.patch(f"/api/cards/{card['id']}", json={"title": "被改了"}, headers={"Origin": "https://evil.example"})
    assert evil.status_code == 403
    assert boss.get(f"/api/cards/{card['id']}").json()["title"] == "測試卡片"
    same = boss.patch(f"/api/cards/{card['id']}", json={"title": "自己改"}, headers={"Origin": "http://testserver"})
    assert same.status_code == 200


def test_writes_must_declare_their_size_but_delete_may_not(boss):
    def chunks():
        yield b'{"title":"x"}'

    card = new_card(boss)
    assert boss.post("/api/lists", content=chunks(), headers={"Content-Type": "application/json"}).status_code == 411
    assert boss.delete(f"/api/cards/{card['id']}").status_code == 200  # 沒有本文的 DELETE 不需要 Content-Length


def test_oversized_bodies_are_refused_before_reading(boss, monkeypatch):
    card = new_card(boss)
    huge = {"description": "x" * (config.max_json_bytes + 10)}
    assert boss.patch(f"/api/cards/{card['id']}", json=huge).status_code == 413
    monkeypatch.setattr(config, "max_upload_bytes", 2048)
    assert boss.post(f"/api/cards/{card['id']}/attachments?name=a.bin", content=b"x" * 4096).status_code == 413


def test_sql_and_html_in_text_fields_are_stored_literally(boss):
    nasty = "'); DROP TABLE todo_test.cards; --<img src=x onerror=alert(1)>"
    card = new_card(boss, nasty)
    detail = boss.patch(f"/api/cards/{card['id']}", json={"description": nasty}).json()
    boss.post(f"/api/cards/{card['id']}/comments", json={"body": nasty})
    detail = boss.get(f"/api/cards/{card['id']}").json()
    assert detail["title"] == nasty and detail["description"] == nasty and detail["comments"][0]["body"] == nasty
    assert boss.get("/api/board").status_code == 200  # 資料表還在


@pytest.mark.parametrize("path", ["/api/cards/abc", "/api/cards/1;DROP", "/api/cards/-1x", "/api/attachments/../1"])
def test_non_numeric_ids_are_rejected_cleanly(boss, path):
    response = boss.get(path)
    assert response.status_code in (404, 422)
    assert "Traceback" not in response.text and "psycopg" not in response.text


def test_huge_ids_do_not_crash_the_server(boss):
    response = boss.get("/api/cards/99999999999999999999")
    assert response.status_code in (404, 422, 500) and "psycopg" not in response.text
    # 資料庫層的 bigint 溢位屬於「找不到」，不該是伺服器內部錯誤
    assert response.status_code != 500


def test_errors_do_not_leak_internals(boss):
    for response in (boss.get("/api/cards/999999"), boss.post("/api/cards", json={"listId": 1}), boss.patch("/api/lists/9999", json={"title": "x"})):
        text = response.text
        assert "Traceback" not in text and "psycopg" not in text and TEST_SCHEMA not in text and "SELECT" not in text


def test_login_state_cookie_is_httponly_lax_and_expires(anonymous):
    response = anonymous.get("/login", follow_redirects=False)
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "max-age=300" in cookie
    assert "code_challenge_method=s256" in response.headers["location"].lower()


def test_session_cookie_only_works_when_signed_with_our_secret(anonymous, monkeypatch):
    import time
    from backend.session_auth import sign_data

    good = sign_data({"username": "x", "roles": ["TODO:admin"], "exp": int(time.time()) + 60})
    assert verify_data(good)["username"] == "x"
    monkeypatch.setattr(config, "gateway_secret", "a-different-secret-" + "y" * 32)
    assert verify_data(good) is None
    tampered = good.split(".")[0] + "." + good.split(".")[1][::-1]
    assert verify_data(tampered) is None


def test_roles_in_session_are_filtered_to_known_roles_at_login():
    """登入時只把本系統認得的角色放進 session（auth_callback 的篩選邏輯）。"""
    from backend.session_auth import has_access, is_admin

    assert not has_access({"roles": ["request:admin", "MK_Dashboard:admin"]})
    assert has_access({"roles": ["TODO:user"]}) and not is_admin({"roles": ["TODO:user"]})
    assert is_admin({"roles": ["TODO:admin"]})
    assert not has_access(None) and not is_admin(None)


def test_application_account_has_least_privilege():
    conn = psycopg2.connect(**{**admin_connect_kwargs(), "user": TEST_ROLE, "password": TEST_PASSWORD})
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(f"SELECT count(*) FROM {TEST_SCHEMA}.lists")  # 自己的資料表可以讀寫
    for statement in (
        f"CREATE TABLE {TEST_SCHEMA}.evil (id int)",
        f"DROP TABLE {TEST_SCHEMA}.cards",
        f"ALTER TABLE {TEST_SCHEMA}.cards ADD COLUMN evil int",
        f"SELECT * FROM {TEST_SCHEMA}.schema_migrations",
        "CREATE SCHEMA evil",
        "CREATE ROLE evil LOGIN",
        f"TRUNCATE {TEST_SCHEMA}.lists CASCADE",
    ):
        with pytest.raises(psycopg2.Error):
            cur.execute(statement)
    cur.execute("SELECT rolsuper, rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname = current_user")
    assert cur.fetchone() == (False, False, False)
    conn.close()


def test_viewer_cannot_read_member_directory_or_sync_state(viewer, fake_iam):
    assert viewer.get("/api/directory").status_code == 403
    assert fake_iam.calls == 0
