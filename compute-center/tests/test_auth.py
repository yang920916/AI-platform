"""登入契約與權限邊界（NEW_SUBSYSTEM_GUIDE／運算中心接入說明 §2、§7）。

連中央 IAM 的兩次呼叫（/oauth/token、/userinfo）用假的 client 取代；其餘都是真的 app。
"""
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi.testclient import TestClient

from app.config import config
from app.database import init_db
from app.main import app
from app.priority_scheduler import global_scheduler
from app.session_auth import OAUTH_STATE_COOKIE_NAME, SESSION_COOKIE_NAME, sign_data, verify_data

# 不跟隨轉址：要檢查的就是轉去哪裡。
GET = {"follow_redirects": False}


def session_cookie(roles=("compute:admin",), exp_offset=3600) -> str:
    return sign_data({
        "subject_id": "u-1", "username": "alice", "displayName": "Alice",
        "roles": list(roles), "exp": int(time.time()) + exp_offset,
    })


def admin_client() -> TestClient:
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE_NAME, session_cookie())
    return client


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class FakeIamClient:
    """取代 httpx.AsyncClient：模擬中央 IAM 的 /oauth/token 與 /userinfo。"""

    def __init__(self, userinfo=None, token_status=200, error=None):
        self.userinfo = userinfo or {}
        self.token_status = token_status
        self.error = error
        self.posts = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, data=None):
        if self.error:
            raise self.error
        self.posts.append((url, data))
        return FakeResponse(self.token_status, {"access_token": "access-token-1"})

    async def get(self, url, headers=None):
        return FakeResponse(200, self.userinfo)


def patched_iam(fake):
    return patch("app.auth_routes.httpx", SimpleNamespace(AsyncClient=lambda **kwargs: fake, RequestError=httpx.RequestError))


class AuthTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def login_and_callback(self, fake, code="auth-code-1"):
        """走完 /login → /auth/callback，回傳 (client, callback response)。"""
        client = TestClient(app)
        login = client.get("/login", **GET)
        state = parse_qs(urlparse(login.headers["location"]).query)["state"][0]
        with patched_iam(fake):
            callback = client.get("/auth/callback", params={"code": code, "state": state}, **GET)
        return client, callback


class TestSessionSigning(unittest.TestCase):
    def test_roundtrip_and_tamper(self):
        value = session_cookie()
        self.assertEqual(verify_data(value)["username"], "alice")
        payload, signature = value.split(".", 1)
        self.assertIsNone(verify_data(f"{payload}.{signature[:-2]}AA"))
        self.assertIsNone(verify_data(f"x{payload}.{signature}"))
        self.assertIsNone(verify_data(""))
        self.assertIsNone(verify_data("not-a-cookie"))

    def test_expired_cookie_is_rejected(self):
        self.assertIsNone(verify_data(session_cookie(exp_offset=-1)))


class TestHealth(AuthTestCase):
    def test_health_needs_no_login_and_carries_no_data(self):
        response = TestClient(app).get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})


class TestUnauthenticated(AuthTestCase):
    def test_page_redirects_to_login(self):
        response = TestClient(app).get("/", **GET)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/login")

    def test_every_data_endpoint_requires_a_session(self):
        client = TestClient(app)
        for path in (
            "/api/admin/keys", "/api/admin/stats", "/api/admin/logs", "/api/admin/logs/stream",
            "/api/admin/cluster/nodes", "/v2/tasks", "/static/app.js", "/static/style.css",
        ):
            with self.subTest(path=path):
                self.assertEqual(client.get(path, **GET).status_code, 401, path)

    def test_old_password_login_is_gone(self):
        client = TestClient(app)
        response = client.post("/api/admin/login", json={"password": "admin_secret_password"})
        self.assertNotEqual(response.status_code, 200)
        self.assertNotIn("set-cookie", response.headers)


class TestLoginFlow(AuthTestCase):
    def test_login_redirects_to_iam_authorize_with_pkce(self):
        response = TestClient(app).get("/login", **GET)
        self.assertEqual(response.status_code, 303)
        location = urlparse(response.headers["location"])
        self.assertEqual(f"{location.scheme}://{location.netloc}{location.path}", "http://testserver:8000/authorize")
        query = parse_qs(location.query)
        self.assertEqual(query["client_id"], ["compute-center"])
        self.assertEqual(query["redirect_uri"], ["http://testserver/auth/callback"])
        self.assertEqual(query["response_type"], ["code"])
        self.assertEqual(query["scope"], ["openid profile roles"])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        for key in ("state", "nonce", "code_challenge"):
            self.assertTrue(query[key][0])
        self.assertIn(OAUTH_STATE_COOKIE_NAME, response.headers["set-cookie"])

    def test_callback_rejects_missing_or_wrong_state(self):
        client = TestClient(app)
        client.get("/login", **GET)
        self.assertEqual(client.get("/auth/callback", params={"code": "c", "state": "forged"}, **GET).status_code, 400)
        self.assertEqual(TestClient(app).get("/auth/callback", params={"code": "c", "state": "s"}, **GET).status_code, 400)

    def test_admin_gets_a_session(self):
        fake = FakeIamClient({"sub": "u-1", "preferred_username": "alice", "name": "Alice", "roles": ["compute:admin"]})
        client, callback = self.login_and_callback(fake)
        self.assertEqual(callback.status_code, 303)
        self.assertEqual(callback.headers["location"], "/")
        token_url, token_form = fake.posts[0]
        self.assertEqual(token_url, "http://central-iam:8000/oauth/token")
        self.assertEqual(token_form["client_id"], "compute-center")
        self.assertEqual(token_form["client_secret"], "unit-test-client-secret")
        self.assertEqual(token_form["code"], "auth-code-1")
        self.assertTrue(token_form["code_verifier"])

        set_cookie = callback.headers["set-cookie"]
        self.assertIn(SESSION_COOKIE_NAME, set_cookie)
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=lax", set_cookie)
        self.assertIn(f"Max-Age={config.session_hours * 3600}", set_cookie)

        page = client.get("/", **GET)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers["cache-control"], "no-store")
        self.assertEqual(client.get("/api/admin/keys").status_code, 200)

    def test_user_without_compute_admin_is_denied(self):
        for roles in (["meeting:user"], ["compute:user"], []):
            with self.subTest(roles=roles):
                fake = FakeIamClient({"sub": "u-2", "preferred_username": "bob", "name": "Bob", "roles": roles})
                client, callback = self.login_and_callback(fake)
                self.assertEqual(callback.status_code, 403)
                self.assertIn("權限不足", callback.text)
                self.assertNotIn(SESSION_COOKIE_NAME, callback.headers.get("set-cookie", ""))
                self.assertEqual(client.get("/api/admin/keys").status_code, 401)

    def test_roles_are_overwritten_on_every_login(self):
        # 收回權限後重新登入，拿到的就是沒有權限的結果；本地不保留舊角色。
        granted = FakeIamClient({"preferred_username": "alice", "name": "Alice", "roles": ["compute:admin"]})
        client, first = self.login_and_callback(granted)
        self.assertEqual(first.status_code, 303)
        revoked = FakeIamClient({"preferred_username": "alice", "name": "Alice", "roles": ["meeting:user"]})
        _, second = self.login_and_callback(revoked)
        self.assertEqual(second.status_code, 403)

    def test_iam_down_shows_a_clear_message(self):
        fake = FakeIamClient(error=httpx.ConnectError("central-iam unreachable"))
        _, callback = self.login_and_callback(fake)
        self.assertEqual(callback.status_code, 503)
        self.assertIn("無法連線到中央帳號系統", callback.text)
        self.assertNotIn(SESSION_COOKIE_NAME, callback.headers.get("set-cookie", ""))

    def test_token_exchange_failure_is_not_a_session(self):
        fake = FakeIamClient(token_status=400)
        _, callback = self.login_and_callback(fake)
        self.assertEqual(callback.status_code, 401)
        self.assertNotIn(SESSION_COOKIE_NAME, callback.headers.get("set-cookie", ""))

    def test_logout_goes_through_iam_and_clears_cookie(self):
        response = admin_client().get("/logout", **GET)
        self.assertEqual(response.status_code, 303)
        location = urlparse(response.headers["location"])
        self.assertEqual(f"{location.scheme}://{location.netloc}{location.path}", "http://testserver:8000/logout")
        self.assertEqual(
            parse_qs(location.query)["post_logout_redirect_uri"], ["http://testserver/logged-out"]
        )
        self.assertIn(f'{SESSION_COOKIE_NAME}=""', response.headers["set-cookie"])
        self.assertEqual(TestClient(app).get("/logged-out").status_code, 200)

    def test_portal_link_goes_to_central_portal(self):
        response = admin_client().get("/portal", **GET)
        self.assertEqual(response.headers["location"], "http://testserver:8000/portal")


class TestSessionEnforcement(AuthTestCase):
    def test_forged_or_expired_cookie_is_rejected(self):
        for label, value in (
            ("簽章被改過", session_cookie()[:-3] + "AAA"),
            ("已過期", session_cookie(exp_offset=-5)),
        ):
            with self.subTest(label):
                client = TestClient(app)
                client.cookies.set(SESSION_COOKIE_NAME, value)
                self.assertEqual(client.get("/api/admin/keys").status_code, 401)
                self.assertEqual(client.get("/", **GET).status_code, 303)

    def test_valid_session_without_admin_role_is_forbidden(self):
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE_NAME, session_cookie(roles=("meeting:user",)))
        self.assertEqual(client.get("/api/admin/keys").status_code, 403)
        self.assertEqual(client.get("/static/app.js").status_code, 401)
        page = client.get("/", **GET)
        self.assertEqual(page.status_code, 403)
        self.assertIn("權限不足", page.text)

    def test_static_files_are_served_to_admin_only(self):
        client = admin_client()
        self.assertEqual(client.get("/static/app.js").status_code, 200)
        self.assertEqual(client.get("/static/login.html").status_code, 404)

    def test_cross_origin_write_is_rejected(self):
        client = admin_client()
        evil = client.delete("/api/admin/keys/does-not-exist", headers={"Origin": "https://evil.example"})
        self.assertEqual(evil.status_code, 403)
        same = client.delete("/api/admin/keys/does-not-exist", headers={"Origin": "http://testserver"})
        self.assertEqual(same.status_code, 200)

    def test_cors_never_allows_credentials(self):
        response = TestClient(app).get("/health", headers={"Origin": "https://evil.example"})
        self.assertNotEqual(response.headers.get("access-control-allow-credentials"), "true")


class TestMachineCredentials(AuthTestCase):
    def test_api_key_still_works_for_task_listing(self):
        client = admin_client()
        key = client.post("/api/admin/keys", json={"name": "auth-test"}).json()["key"]
        anonymous = TestClient(app)
        with patch.object(global_scheduler, "list_all_tasks", return_value=[]):
            self.assertEqual(anonymous.get("/v2/tasks", headers={"Authorization": f"Bearer {key}"}).status_code, 200)
            self.assertEqual(anonymous.get("/v2/tasks", headers={"Authorization": "Bearer sk-apioff-nope"}).status_code, 401)

    def test_queue_summary(self):
        tasks = [{"status": "queued"}, {"status": "queued"}, {"status": "running"}, {"status": "completed"}]
        anonymous = TestClient(app)
        with patch.object(global_scheduler, "list_all_tasks", return_value=tasks):
            self.assertEqual(anonymous.get("/v2/tasks/summary").status_code, 401)
            self.assertEqual(anonymous.get("/v2/tasks/summary", headers={"Authorization": "Bearer wrong"}).status_code, 401)
            ok = anonymous.get("/v2/tasks/summary", headers={"Authorization": "Bearer unit-test-queue-read-key"})
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(ok.json(), {"queued": 2, "running": 1, "total": 3})
            self.assertEqual(admin_client().get("/v2/tasks/summary").json()["total"], 3)

    def test_queue_read_key_opens_nothing_else(self):
        anonymous = TestClient(app)
        headers = {"Authorization": "Bearer unit-test-queue-read-key"}
        self.assertEqual(anonymous.get("/v2/tasks", headers=headers).status_code, 401)
        self.assertEqual(anonymous.get("/api/admin/keys", headers=headers).status_code, 401)
        self.assertEqual(anonymous.post("/v2/chat/completions", headers=headers, json={"model": "x"}).status_code, 401)

    def test_a_normal_api_key_cannot_read_the_summary(self):
        key = admin_client().post("/api/admin/keys", json={"name": "summary-test"}).json()["key"]
        response = TestClient(app).get("/v2/tasks/summary", headers={"Authorization": f"Bearer {key}"})
        self.assertEqual(response.status_code, 401)

    def test_worker_registration_requires_the_token(self):
        payload = {"name": "w", "base_url": "http://worker.test:8090", "api_key": "k"}
        client = TestClient(app)
        path = "/api/admin/cluster/nodes/auto-register"
        self.assertEqual(client.post(path, json=payload).status_code, 401)
        self.assertEqual(client.post(path, json=payload, headers={"X-Register-Token": "wrong"}).status_code, 401)


if __name__ == "__main__":
    unittest.main()
