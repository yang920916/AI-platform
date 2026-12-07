import importlib
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient


def load_app(monkeypatch, pii_db):
    monkeypatch.setenv("IAM_URL", "http://iam.test")
    monkeypatch.setenv("IAM_INTERNAL_URL", "http://iam-internal.test")
    import backend.config
    import backend.auth
    import backend.audit_logger
    import backend.main
    importlib.reload(backend.config)
    importlib.reload(backend.auth)
    importlib.reload(backend.audit_logger)
    return importlib.reload(backend.main)


def test_sso_start_and_local_role_protection(monkeypatch, pii_db):
    app_module = load_app(monkeypatch, pii_db)
    with TestClient(app_module.app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        page = client.get("/")
        assert 'href="styles.css"' in page.text
        assert 'src="app.js"' in page.text
        assert client.get("/styles.css").status_code == 200
        assert client.get("/app.js").status_code == 200
        assert client.get("/logo.png").status_code == 200
        assert 'href="/favicon.ico?v=20260904"' in page.text
        assert 'href="/static/favicon.png?v=20260904"' in page.text
        assert client.get("/favicon.ico").status_code == 200
        assert client.get("/static/favicon.png").status_code == 200

        start = client.get("/api/auth/sso/start", follow_redirects=False)
        assert start.status_code == 303
        # 導去瀏覽器看的網址是用這次請求的 Host 標頭反推（見 backend/main.py
        # 的 iam_public_origin），不是直接套用 config.iam_url／IAM_URL——這樣
        # 使用者不管是打內部主機名稱還是 IP 進來，都會被導去同一個主機名稱下
        # 的中央 IAM，回來時 session cookie 才不會因為換了網址就對不上。
        # TestClient 預設用 Host: testserver 送請求，反推出來的網址也會是
        # testserver。
        assert start.headers["location"].startswith(
            f"http://testserver:{app_module.config.iam_public_port}/authorize?"
        )
        assert "pii_sso_tx" in start.headers["set-cookie"]

        user_row = app_module.iam_db.upsert_app_user(
            "central-user-1", "user", "User", role="user"
        )
        token = app_module.create_access_token({
            "id": user_row["id"], "username": user_row["username"],
            "display_name": user_row["display_name"], "role": user_row["role"],
        })
        client.cookies.set("pii_session", token)
        assert client.get("/api/auth/me").json()["role"] == "user"

        logout = client.get("/api/auth/sso/logout", follow_redirects=False)
        assert logout.status_code == 303
        assert client.get("/api/auth/me").status_code == 401


def test_sso_callback_maps_central_roles(monkeypatch, pii_db):
    app_module = load_app(monkeypatch, pii_db)
    captured = {}

    class FakeResponse:
        def __init__(self, payload, status_code=200):
            self.payload = payload
            self.status_code = status_code

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    def fake_post(url, data, timeout):
        if url.endswith("/api/session-marker"):
            captured["session_marker_url"] = url
            captured["session_marker_data"] = data
            return FakeResponse({"marker": "fake-central-marker"})
        captured["token_url"] = url
        captured["token_data"] = data
        return FakeResponse({"access_token": "central-access-token"})

    def fake_get(url, headers, timeout):
        captured["userinfo_url"] = url
        captured["userinfo_headers"] = headers
        return FakeResponse({
            "sub": "central-admin-subject",
            "preferred_username": "meeting_admin",
            "name": "管理者",
            "roles": ["pii:user", "pii:admin"],
        })

    monkeypatch.setattr(app_module.requests, "post", fake_post)
    monkeypatch.setattr(app_module.requests, "get", fake_get)

    with TestClient(app_module.app) as client:
        start = client.get("/api/auth/sso/start", follow_redirects=False)
        authorize_query = parse_qs(urlparse(start.headers["location"]).query)
        callback = client.get(
            "/api/auth/sso/callback",
            params={"code": "one-time-code", "state": authorize_query["state"][0]},
            follow_redirects=False,
        )
        assert callback.status_code == 303
        assert callback.headers["location"] == "/"
        assert captured["token_url"] == "http://iam-internal.test/oauth/token"
        assert captured["token_data"]["grant_type"] == "authorization_code"
        assert captured["token_data"]["client_id"] == "pii-system"
        assert captured["token_data"]["code_verifier"]
        assert captured["userinfo_headers"] == {
            "Authorization": "Bearer central-access-token"
        }
        assert captured["userinfo_url"] == "http://iam-internal.test/userinfo"
        assert captured["session_marker_url"] == "http://iam-internal.test/api/session-marker"
        assert captured["session_marker_data"]["user_id"] == "central-admin-subject"

        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["username"] == "meeting_admin"
        assert me.json()["role"] == "admin"
