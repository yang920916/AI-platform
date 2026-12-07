from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from backend.main import app
from backend.session_auth import OAUTH_STATE_COOKIE_NAME, SESSION_COOKIE_NAME

from .conftest import ADMIN, USER, make_client


def _start_login(client, url: str = "/login") -> str:
    response = client.get(url)
    assert response.status_code == 303
    location = urlparse(response.headers["location"])
    query = parse_qs(location.query)
    assert location.path == "/authorize"
    assert query["client_id"] == ["mk-dashboard"]
    assert query["code_challenge_method"] == ["S256"]
    assert OAUTH_STATE_COOKIE_NAME in client.cookies
    return query["state"][0]




def test_member_logs_in_and_gets_a_session(fake_iam):
    fake_iam.userinfo = {"sub": "u1", "preferred_username": "E0002", "name": "王小玲", "roles": [USER]}
    client = TestClient(app, follow_redirects=False)
    state = _start_login(client)

    response = client.get("/auth/callback", params={"code": "abc", "state": state})

    assert response.status_code == 303 and response.headers["location"] == "/"
    assert SESSION_COOKIE_NAME in client.cookies
    me = client.get("/api/state").json()["me"]
    # 帳號一律轉小寫，與資料庫 people.username 的規則一致。
    assert me == {"username": "e0002", "displayName": "王小玲", "isAdmin": False, "memberName": None}


def test_admin_role_makes_an_admin_session(fake_iam):
    fake_iam.userinfo = {"sub": "u9", "preferred_username": "boss", "name": "主管", "roles": [ADMIN, USER]}
    client = TestClient(app, follow_redirects=False)
    client.get("/auth/callback", params={"code": "abc", "state": _start_login(client)})
    assert client.get("/api/state").json()["me"]["isAdmin"] is True


def test_users_without_a_mk_role_get_no_session(fake_iam):
    for roles in ([], ["meeting:user"], ["MK_Dashboard:superuser"], None):
        client = TestClient(app, follow_redirects=False)
        fake_iam.userinfo = {"sub": "u2", "preferred_username": "staff", "name": "一般員工"}
        if roles is not None:
            fake_iam.userinfo["roles"] = roles
        state = _start_login(client)

        response = client.get("/auth/callback", params={"code": "abc", "state": state})

        assert response.status_code == 403, roles
        assert "權限不足" in response.text
        assert SESSION_COOKIE_NAME not in client.cookies
        assert client.get("/api/state").status_code == 401


def test_central_iam_admins_do_not_get_in_without_a_mk_role(fake_iam):
    fake_iam.userinfo = {"sub": "u3", "preferred_username": "iamboss", "name": "x", "roles": [], "iam_roles": ["iam:super_admin"]}
    client = TestClient(app, follow_redirects=False)
    assert client.get("/auth/callback", params={"code": "abc", "state": _start_login(client)}).status_code == 403


def test_callback_rejects_wrong_state_and_iam_failures(fake_iam):
    fake_iam.userinfo = {"sub": "u1", "preferred_username": "boss", "name": "x", "roles": [ADMIN]}
    client = TestClient(app, follow_redirects=False)
    _start_login(client)
    assert client.get("/auth/callback", params={"code": "abc", "state": "forged"}).status_code == 400

    client = TestClient(app, follow_redirects=False)
    assert client.get("/auth/callback", params={"code": "abc", "state": "whatever"}).status_code == 400

    client = TestClient(app, follow_redirects=False)
    fake_iam.token_status = 401
    assert client.get("/auth/callback", params={"code": "abc", "state": _start_login(client)}).status_code == 401


def test_logout_clears_the_local_session_and_goes_through_iam(fake_iam):
    fake_iam.userinfo = {"sub": "u1", "preferred_username": "boss", "name": "x", "roles": [ADMIN]}
    client = TestClient(app, follow_redirects=False)
    client.get("/auth/callback", params={"code": "abc", "state": _start_login(client)})
    assert client.get("/api/state").status_code == 200

    response = client.get("/logout")

    assert response.status_code == 303
    assert "/logout" in response.headers["location"] and "post_logout_redirect_uri" in response.headers["location"]
    assert client.get("/api/state").status_code == 401
    assert "已完成登出" in client.get("/logged-out").text


def test_iam_directory_lists_active_accounts_and_degrades_gracefully(fake_iam):
    boss = make_client("boss", [ADMIN])
    fake_iam.client_users = [
        {"preferred_username": "E0001", "name": "王小明", "department": "行銷課", "active": True, "roles": [USER]},
        {"preferred_username": "e0777", "name": "已停用", "department": "", "active": False, "roles": [USER]},
    ]
    response = boss.get("/api/admin/iam-users")
    assert response.status_code == 200
    assert response.json()["users"] == [{"username": "e0001", "name": "王小明", "department": "行銷課", "roles": [USER]}]

    fake_iam.directory_status = 500
    degraded = boss.get("/api/admin/iam-users")
    assert degraded.status_code == 503 and "中央 IAM" in degraded.json()["detail"]
    # 挑不到帳號清單，不影響其他功能。
    assert boss.get("/api/state").status_code == 200


def test_a_notification_link_survives_login(fake_iam):
    """通知帶來的 /?task=… 在還沒登入（或 session 到期）時，登入完成後要回到同一個地方。"""
    fake_iam.userinfo = {"sub": "u1", "preferred_username": "e0002", "name": "阿花", "roles": [USER]}
    client = TestClient(app, follow_redirects=False)
    first = client.get("/", params={"task": "abc", "x": "1"})
    assert first.status_code == 303 and first.headers["location"] == "/login?next=%2F%3Ftask%3Dabc%26x%3D1"

    state = _start_login(client, first.headers["location"])
    done = client.get("/auth/callback", params={"code": "abc", "state": state})
    assert done.status_code == 303 and done.headers["location"] == "/?task=abc&x=1"

    plain = TestClient(app, follow_redirects=False).get("/")  # 沒有查詢參數時照舊
    assert plain.headers["location"] == "/login"


def test_login_never_redirects_anywhere_but_the_home_page(fake_iam):
    fake_iam.userinfo = {"sub": "u1", "preferred_username": "e0002", "name": "阿花", "roles": [USER]}
    for evil in ("//evil.example", "https://evil.example/", "/\\evil.example", "/api/state", "/?a=1\r\nSet-Cookie: x=1", "evil", "/?" + "a" * 400, ""):
        client = TestClient(app, follow_redirects=False)
        state = _start_login(client, "/login?next=" + __import__("urllib.parse").parse.quote(evil, safe=""))
        done = client.get("/auth/callback", params={"code": "abc", "state": state})
        assert done.status_code == 303 and done.headers["location"] == "/", evil
