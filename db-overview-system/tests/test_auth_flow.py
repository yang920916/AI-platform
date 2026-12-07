from urllib.parse import parse_qs, urlparse

from backend.session_auth import OAUTH_STATE_COOKIE_NAME, SESSION_COOKIE_NAME


def _start_login(client) -> str:
    response = client.get("/login")
    assert response.status_code == 303
    location = urlparse(response.headers["location"])
    query = parse_qs(location.query)
    assert location.path == "/authorize"
    assert query["client_id"] == ["db-overview"]
    assert query["code_challenge_method"] == ["S256"]
    assert OAUTH_STATE_COOKIE_NAME in client.cookies
    return query["state"][0]


def test_iam_admin_logs_in_and_can_use_the_api(client, fake_iam):
    fake_iam.userinfo = {"sub": "u1", "preferred_username": "boss", "name": "王管理", "iam_roles": ["iam:admin"]}
    state = _start_login(client)

    response = client.get("/auth/callback", params={"code": "abc", "state": state})

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert SESSION_COOKIE_NAME in client.cookies
    assert client.get("/api/overview").status_code == 200
    assert client.get("/api/me").json() == {"username": "boss", "displayName": "王管理"}


def test_ordinary_iam_user_gets_no_session(client, fake_iam):
    for iam_roles in ([], ["iam:user"], None):
        client.cookies.clear()
        fake_iam.userinfo = {"sub": "u2", "preferred_username": "staff", "name": "一般員工"}
        if iam_roles is not None:
            fake_iam.userinfo["iam_roles"] = iam_roles
        state = _start_login(client)

        response = client.get("/auth/callback", params={"code": "abc", "state": state})

        assert response.status_code == 403, iam_roles
        assert "權限不足" in response.text
        assert SESSION_COOKIE_NAME not in client.cookies
        assert client.get("/api/overview").status_code == 401


def test_roles_of_other_subsystems_do_not_grant_access(client, fake_iam):
    fake_iam.userinfo = {"sub": "u3", "preferred_username": "x", "name": "x", "roles": ["db-overview:admin"], "iam_roles": []}
    state = _start_login(client)

    assert client.get("/auth/callback", params={"code": "abc", "state": state}).status_code == 403


def test_callback_rejects_wrong_state_and_iam_failures(client, fake_iam):
    fake_iam.userinfo = {"sub": "u1", "preferred_username": "boss", "name": "x", "iam_roles": ["iam:admin"]}
    _start_login(client)
    assert client.get("/auth/callback", params={"code": "abc", "state": "forged"}).status_code == 400

    client.cookies.clear()
    assert client.get("/auth/callback", params={"code": "abc", "state": "whatever"}).status_code == 400

    client.cookies.clear()
    fake_iam.token_status = 401
    state = _start_login(client)
    assert client.get("/auth/callback", params={"code": "abc", "state": state}).status_code == 401


def test_logout_clears_the_local_session(client, fake_iam):
    fake_iam.userinfo = {"sub": "u1", "preferred_username": "boss", "name": "x", "iam_roles": ["iam:super_admin"]}
    state = _start_login(client)
    client.get("/auth/callback", params={"code": "abc", "state": state})
    assert client.get("/api/overview").status_code == 200

    response = client.get("/logout")

    assert response.status_code == 303
    assert "/logout" in response.headers["location"]
    assert "post_logout_redirect_uri" in response.headers["location"]
    assert client.get("/api/overview").status_code == 401
