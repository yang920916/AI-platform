import json

from .conftest import SECRET_VALUE, session_headers


def test_api_requires_login(client):
    for path in ("/api/overview", "/api/subsystems/dbo_fixture_shop", "/api/me"):
        assert client.get(path).status_code == 401


def test_logged_in_non_admin_is_forbidden(client):
    for roles in ([], ["iam:user"], ["rag:admin"], ["db-overview:admin"]):
        response = client.get("/api/overview", headers=session_headers(roles))
        assert response.status_code == 403, roles


def test_expired_or_tampered_session_is_rejected(client):
    expired = session_headers(["iam:admin"], expires_in=-5)
    assert client.get("/api/overview", headers=expired).status_code == 401

    valid = session_headers(["iam:admin"])["Cookie"]
    tampered = {"Cookie": valid[:-3] + ("abc" if not valid.endswith("abc") else "xyz")}
    assert client.get("/api/overview", headers=tampered).status_code == 401


def test_both_iam_admin_roles_are_accepted(client):
    for role in ("iam:admin", "iam:super_admin"):
        assert client.get("/api/overview", headers=session_headers([role])).status_code == 200


def test_overview_lists_subsystems_with_totals(client, admin_headers):
    response = client.get("/api/overview", headers=admin_headers)

    assert response.status_code == 200
    body = response.json()
    schemas = {item["schema"]: item for item in body["subsystems"]}
    assert {"dbo_fixture_shop", "dbo_fixture_secret"} <= set(schemas)
    assert "dbo_fixture_hidden_test" not in schemas
    assert body["totals"]["subsystems"] == len(body["subsystems"])
    assert body["totals"]["tables"] == sum(item["table_count"] for item in body["subsystems"])
    assert body["database"]["name"]
    assert response.headers["cache-control"] == "no-store"


def test_subsystem_detail_and_not_found(client, admin_headers):
    ok = client.get("/api/subsystems/dbo_fixture_shop", headers=admin_headers)
    assert ok.status_code == 200
    assert len(ok.json()["tables"]) == 4
    assert len(ok.json()["relations"]) == 2

    for schema in ("no_such_schema", "dbo_fixture_hidden_test", "pg_catalog", "x%27%3B%20DROP%20TABLE%20a"):
        assert client.get(f"/api/subsystems/{schema}", headers=admin_headers).status_code == 404, schema


def test_no_endpoint_ever_returns_row_contents(client, admin_headers):
    # 就算連線用的是有讀取權限的 app_admin，這個子系統也從不查資料表內容。
    payloads = [
        client.get("/api/overview", headers=admin_headers).text,
        client.get("/api/subsystems/dbo_fixture_secret", headers=admin_headers).text,
        client.get("/api/subsystems/dbo_fixture_shop", headers=admin_headers).text,
    ]
    for payload in payloads:
        assert SECRET_VALUE not in payload
        json.loads(payload)


def test_index_page_follows_login_and_role(client, admin_headers):
    assert client.get("/").status_code == 303
    assert client.get("/").headers["location"] == "/login"

    forbidden = client.get("/", headers=session_headers(["iam:user"]))
    assert forbidden.status_code == 403
    assert "權限不足" in forbidden.text

    page = client.get("/", headers=admin_headers)
    assert page.status_code == 200
    assert "資料庫總覽" in page.text


def test_standalone_pages_use_linked_styles_because_csp_blocks_inline(client):
    # CSP 是 default-src 'self'：內嵌 <style> 會被瀏覽器擋掉，頁面會變成沒樣式。
    forbidden = client.get("/", headers=session_headers(["iam:user"]))
    logged_out = client.get("/logged-out")
    for page in (forbidden, logged_out):
        assert "<style" not in page.text
        assert 'href="/static/page.css"' in page.text
    assert client.get("/static/page.css").status_code == 200


def test_static_files_are_revalidated_so_a_deploy_never_mixes_old_and_new_scripts(client):
    for path in ("/static/app.js", "/static/views-data.js", "/static/groups.js", "/static/style.css"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers["cache-control"] == "no-cache"
        assert "etag" in response.headers  # 沒變動時瀏覽器只收到 304，不用重新下載


def test_security_headers_and_health(client):
    response = client.get("/livez")
    assert response.status_code == 200
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"

    assert client.get("/health").status_code == 200


def test_openapi_docs_are_not_exposed(client, admin_headers):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path, headers=admin_headers).status_code == 404
