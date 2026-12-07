"""資安檢查（V1-S5-03）：每一支路由的登入與權限由路由清單自動驗證——新增路由沒有明確分類，這份測試就會失敗，
逼開發的人當場決定「誰可以打」。另外檢查注入、XSS、cookie、錯誤洩漏與標頭。"""

import pytest
from fastapi.testclient import TestClient
from urllib.parse import parse_qs, urlparse

from backend import database
from backend.main import app
from backend.session_auth import OAUTH_STATE_COOKIE_NAME, SESSION_COOKIE_NAME

from .conftest import ADMIN, USER, link, make_client

PUBLIC = {"/livez", "/health", "/login", "/auth/callback", "/portal", "/logout", "/logged-out", "/agent/token_tracker_agent.py", "/"}
ZERO = "00000000-0000-0000-0000-000000000000"


def classify(path: str) -> str:
    if path in PUBLIC:
        return "public"
    if path.startswith("/api/agent/"):
        return "agent"
    if path.startswith("/api/admin/"):
        return "admin"
    if path.startswith("/api/"):
        return "user"
    raise AssertionError(f"路由 {path} 還沒有分類：請決定它是公開、成員、管理者還是回報程式專用，並補進這份測試")


def inventory():
    """所有 API 路由（方法、路徑）。用 FastAPI 產生的 OpenAPI 清單，不用 app.routes：新版 FastAPI 把掛進來的 router 包成一層，走訪 app.routes 會漏掉。"""
    found = []
    for path, operations in app.openapi()["paths"].items():
        for method in operations:
            if method.upper() not in ("HEAD", "OPTIONS"):
                found.append((method.upper(), path))
    return sorted(found)


ROUTES = inventory()
BY_KIND = {kind: [r for r in ROUTES if classify(r[1]) == kind] for kind in ("public", "user", "admin", "agent")}
# 清單是空的，下面的參數化測試會「全部略過」而看起來通過——所以在載入時就直接報錯。
assert all(BY_KIND[kind] for kind in BY_KIND), {kind: len(routes) for kind, routes in BY_KIND.items()}


def call(client, method, path, kind="user"):
    url = path.replace("{account_id}", ZERO)
    body = {"status": "error"} if kind == "agent" else {}
    if method in ("POST", "PUT", "PATCH"):
        return client.request(method, url, json=body)
    return client.request(method, url)


def test_the_route_inventory_is_complete_and_every_route_is_classified():
    paths = {path for _method, path in ROUTES}
    assert len(ROUTES) >= 20 and {"/api/accounts", "/api/admin/accounts", "/api/agent/report", "/api/accounts/{account_id}/history", "/api/admin/accounts/{account_id}/history"} <= paths
    assert {path for kind in ("user", "admin", "agent") for _m, path in BY_KIND[kind]} | PUBLIC >= paths  # 沒有漏掉任何一條
    for _method, path in ROUTES:
        classify(path)


@pytest.mark.parametrize("method,path", BY_KIND["user"] + BY_KIND["admin"])
def test_member_and_admin_routes_need_a_login_and_the_right_role(method, path, anonymous):
    kind = classify(path)
    assert call(anonymous, method, path).status_code == 401, "沒登入就能打"
    no_role = make_client("outsider", ["MK_Dashboard:user"])  # 有別的系統的角色，但沒有額度監控的
    assert call(no_role, method, path).status_code == 403, "沒有角色就能打"
    if kind == "admin":
        member = make_client("member", [USER])
        assert call(member, method, path).status_code == 403, "一般成員能打管理者的路由"
        assert call(make_client("chief", [ADMIN]), method, path).status_code not in (401, 403)


@pytest.mark.parametrize("method,path", BY_KIND["agent"])
def test_agent_routes_need_a_link_code_and_ignore_login_cookies(method, path, anonymous):
    assert call(anonymous, method, path, "agent").status_code == 401
    assert call(make_client("chief", [ADMIN]), method, path, "agent").status_code == 401  # 管理者的登入 cookie 也不能當連結碼
    forged = TestClient(app)
    assert forged.request(method, path.replace("{account_id}", ZERO), json={"status": "error"}, headers={"Authorization": "Bearer tt_forged"}).status_code == 401


@pytest.mark.parametrize("path", sorted(p for p in PUBLIC if p not in ("/auth/callback",)))
def test_public_routes_expose_no_account_data(path, alice, anonymous):
    link(alice, "codex", "只有本人看得到的名稱")
    response = anonymous.get(path, follow_redirects=False)
    assert response.status_code < 500
    assert "只有本人看得到的名稱" not in response.text and "alice" not in response.text.lower()


def test_every_response_carries_the_security_headers_even_errors(alice, anonymous):
    for response in (anonymous.get("/api/accounts"), anonymous.get("/nope"), alice.get("/api/accounts/not-a-uuid/history"), alice.get("/api/accounts")):
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        assert response.headers["x-content-type-options"] == "nosniff" and response.headers["x-frame-options"] == "DENY"
        assert response.headers["cache-control"] in ("no-store", "no-cache")


def test_sql_injection_strings_are_stored_and_searched_literally(alice, boss):
    evil = "x'); DROP TABLE accounts;--"
    account_id, token = link(alice, "codex", evil)
    assert alice.get("/api/accounts").json()["accounts"][0]["display_name"] == evil
    for query in ("' OR '1'='1", "%", "\\", evil, "a" * 60):
        response = boss.get("/api/admin/accounts", params={"q": query})
        assert response.status_code == 200, query
    assert len(boss.get("/api/admin/accounts", params={"q": "' OR '1'='1"}).json()["accounts"]) == 0  # 不是「全部」
    assert alice.patch(f"/api/accounts/{account_id}", json={"display_name": "a'; DELETE FROM accounts;--"}).status_code == 200
    assert database.fetch_one("SELECT count(*) AS n FROM accounts")["n"] == 1  # 資料表還在、資料沒被動


def test_markup_in_names_is_returned_as_json_text_never_html(alice):
    markup = "<img src=x onerror=alert(1)>"
    link(alice, "codex", markup)
    response = alice.get("/api/accounts")
    assert response.headers["content-type"].startswith("application/json") and response.json()["accounts"][0]["display_name"] == markup


def test_the_session_cookie_is_httponly_and_samesite(fake_iam):
    fake_iam.userinfo = {"sub": "s1", "preferred_username": "alice", "name": "A", "roles": [USER]}
    client = TestClient(app)
    login = client.get("/login", follow_redirects=False)
    assert "httponly" in login.headers["set-cookie"].lower() and "samesite=lax" in login.headers["set-cookie"].lower()
    state = parse_qs(urlparse(login.headers["location"]).query)["state"][0]
    callback = client.get(f"/auth/callback?code=abc&state={state}", follow_redirects=False)
    session_cookie = next(value for value in callback.headers.get_list("set-cookie") if value.startswith(SESSION_COOKIE_NAME))
    assert "httponly" in session_cookie.lower() and "samesite=lax" in session_cookie.lower() and "path=/" in session_cookie.lower()


def test_internal_errors_do_not_leak_details(alice, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("password=hunter2 host=10.0.0.5")

    monkeypatch.setattr(database, "fetch_all", broken)
    response = TestClient(app, raise_server_exceptions=False, cookies=alice.cookies).get("/api/accounts")
    assert response.status_code == 500 and "hunter2" not in response.text and "10.0.0.5" not in response.text


def test_the_login_redirect_cannot_be_pointed_at_another_site(anonymous):
    for target in ("https://evil.example/", "//evil.example", "/\\evil.example", "javascript:alert(1)"):
        response = anonymous.get("/login", params={"next": target}, follow_redirects=False)
        assert response.status_code == 303 and "evil.example" not in response.headers["location"].split("redirect_uri")[0]
