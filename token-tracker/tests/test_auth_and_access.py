"""登入與權限：沒登入、沒角色、一般成員、管理者各自能做什麼。"""

import time
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from backend.config import config
from backend.main import app
from backend.session_auth import OAUTH_STATE_COOKIE_NAME, SESSION_COOKIE_NAME, sign_data, verify_data

from .conftest import ADMIN, USER, link, make_client

USER_ENDPOINTS = [("GET", "/api/me"), ("GET", "/api/accounts"), ("GET", "/api/preferences")]
ADMIN_ENDPOINTS = [("GET", "/api/admin/accounts"), ("GET", "/api/admin/audit")]


def test_anonymous_is_redirected_to_login_and_api_is_401(anonymous):
    response = anonymous.get("/", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/login"
    for method, path in USER_ENDPOINTS + ADMIN_ENDPOINTS:
        assert anonymous.request(method, path).status_code == 401, path


def test_logged_in_without_role_sees_forbidden_and_no_data():
    nobody = make_client("nobody", ["MK_Dashboard:user"])
    page = nobody.get("/")
    assert page.status_code == 403 and "權限不足" in page.text
    for method, path in USER_ENDPOINTS + ADMIN_ENDPOINTS:
        assert nobody.request(method, path).status_code == 403, path
    assert nobody.post("/api/accounts", json={"provider": "codex", "display_name": "x"}).status_code == 403


def test_member_gets_the_page_but_not_the_admin_api(alice):
    assert alice.get("/").status_code == 200
    for method, path in ADMIN_ENDPOINTS:
        assert alice.request(method, path).status_code == 403, path
    me = alice.get("/api/me").json()
    assert me["username"] == "alice" and me["isAdmin"] is False


def test_admin_can_use_admin_api(boss):
    for method, path in ADMIN_ENDPOINTS:
        assert boss.request(method, path).status_code == 200, path
    assert boss.get("/api/me").json()["isAdmin"] is True


def test_tampered_or_expired_session_is_rejected(alice):
    cookie = sign_data({"username": "alice", "roles": [USER], "exp": int(time.time()) - 5})
    expired = TestClient(app)
    expired.cookies.set(SESSION_COOKIE_NAME, cookie)
    assert expired.get("/api/me").status_code == 401

    forged = TestClient(app)
    good = sign_data({"username": "alice", "roles": [USER], "exp": int(time.time()) + 600})
    forged.cookies.set(SESSION_COOKIE_NAME, good.split(".")[0] + ".AAAA")
    assert forged.get("/api/me").status_code == 401


def test_health_needs_no_login_and_returns_no_data(alice, anonymous):
    link(alice)
    body = anonymous.get("/health")
    assert body.status_code == 200 and body.json() == {"status": "ok"}
    assert anonymous.get("/livez").json() == {"status": "ok"}


def test_login_redirects_to_iam_with_pkce(anonymous):
    response = anonymous.get("/login", follow_redirects=False)
    assert response.status_code == 303
    target = urlparse(response.headers["location"])
    query = parse_qs(target.query)
    assert target.path == "/authorize"
    assert query["client_id"] == ["token-tracker"] and query["code_challenge_method"] == ["S256"]
    assert OAUTH_STATE_COOKIE_NAME in response.cookies


def _complete_login(fake_iam, roles, username="Alice"):
    fake_iam.userinfo = {"sub": "s1", "preferred_username": username, "name": "愛麗絲", "roles": roles}
    client = TestClient(app)
    login = client.get("/login", follow_redirects=False)
    state = parse_qs(urlparse(login.headers["location"]).query)["state"][0]
    return client, client.get(f"/auth/callback?code=abc&state={state}", follow_redirects=False)


def test_callback_issues_session_with_only_our_roles(fake_iam):
    client, response = _complete_login(fake_iam, [USER, "MK_Dashboard:admin"])
    assert response.status_code == 303 and response.headers["location"] == "/"
    session = verify_data(client.cookies.get(SESSION_COOKIE_NAME))
    assert session["username"] == "alice"  # 一律小寫
    assert session["roles"] == [USER]  # 別的系統的角色不帶進來


def test_callback_without_role_gets_no_session(fake_iam):
    client, response = _complete_login(fake_iam, ["MK_Dashboard:user"])
    assert response.status_code == 403
    assert SESSION_COOKIE_NAME not in client.cookies


def test_callback_rejects_wrong_state(fake_iam):
    client = TestClient(app)
    client.get("/login", follow_redirects=False)
    assert client.get("/auth/callback?code=abc&state=wrong", follow_redirects=False).status_code == 400


def test_callback_reports_iam_failure_clearly(fake_iam):
    fake_iam.token_status = 500
    _client, response = _complete_login(fake_iam, [USER])
    assert response.status_code == 401


def test_existing_session_survives_iam_outage(alice, fake_iam):
    """登入之後的每個請求都不問中央 IAM（NEW_SUBSYSTEM_GUIDE §3）：IAM 全面壞掉，已登入的人照常使用。"""
    fake_iam.token_status = fake_iam.directory_status = fake_iam.notify_status = 500
    config_url = config.iam_internal_url
    try:
        config.iam_internal_url = "http://127.0.0.1:9"  # 連不上
        assert alice.get("/api/accounts").status_code == 200
        link(alice)
        assert len(alice.get("/api/accounts").json()["accounts"]) == 1
    finally:
        config.iam_internal_url = config_url


def test_agent_script_is_downloadable_without_login(anonymous):
    response = anonymous.get("/agent/token_tracker_agent.py")
    # 檔案本身是公開的程式碼（不含機密）；寫好之前至少要是明確的 404/200，不能是 500。
    assert response.status_code == 200


def test_logout_clears_session_and_goes_through_iam(alice):
    response = alice.get("/logout", follow_redirects=False)
    assert response.status_code == 303 and "/logout" in response.headers["location"]
    assert "post_logout_redirect_uri" in response.headers["location"]
