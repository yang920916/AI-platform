import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psycopg2
import pytest
from fastapi.testclient import TestClient

SYSTEM_DIR = Path(__file__).resolve().parents[1]
ROOT = SYSTEM_DIR.parent
sys.path.insert(0, str(SYSTEM_DIR))

from backend import database  # noqa: E402
from backend.config import config  # noqa: E402
from backend.main import app  # noqa: E402
from backend.session_auth import SESSION_COOKIE_NAME, sign_data  # noqa: E402

TEST_SCHEMA = "token_tracker_test"
TEST_ROLE = "token_tracker_test_svc"
TEST_PASSWORD = "svc-test-only"
USER = "quota:user"
ADMIN = "quota:admin"
TABLES = "accounts, snapshots, alert_state, preferences, audit_log"
IDENTITY_A = "a" * 16
IDENTITY_B = "b" * 16


def _root_env() -> dict:
    values = {}
    env_path = ROOT / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                key, _, value = stripped.partition("=")
                values[key.strip()] = value.strip()
    return values


def admin_connect_kwargs() -> dict:
    """測試用的 Postgres（預設是 compose 那一座；TOKEN_TRACKER_TEST_HOST／_PORT／_PASSWORD
    可指到任何 Postgres，例如 scripts/start_proto_db.sh 起的臨時資料庫）。"""
    return {
        "host": os.getenv("TOKEN_TRACKER_TEST_HOST", "127.0.0.1"),
        "port": int(os.getenv("TOKEN_TRACKER_TEST_PORT", "5432")),
        "dbname": os.getenv("TOKEN_TRACKER_TEST_DB", "platform"),
        "user": os.getenv("TOKEN_TRACKER_TEST_USER", "app_admin"),
        "password": os.getenv("TOKEN_TRACKER_TEST_PASSWORD") or _root_env().get("POSTGRES_ADMIN_PASSWORD", ""),
    }


def _render(sql: str) -> str:
    return sql.replace("__SCHEMA__", TEST_SCHEMA).replace("__SVC_ROLE__", TEST_ROLE)


@pytest.fixture(scope="session", autouse=True)
def database_schema():
    """用「真正的」bootstrap_roles.sql 與 migrations 在臨時 schema 建出結構，再把應用程式
    指向它（帳號是 token_tracker_test_svc，跟正式環境同樣的最小權限）。"""
    admin = psycopg2.connect(**admin_connect_kwargs())
    admin.autocommit = True
    cur = admin.cursor()
    cur.execute(f"DROP SCHEMA IF EXISTS {TEST_SCHEMA} CASCADE")
    cur.execute(f"CREATE SCHEMA {TEST_SCHEMA}")
    cur.execute(
        f"CREATE TABLE {TEST_SCHEMA}.schema_migrations (version text PRIMARY KEY, filename text, checksum char(64), applied_at timestamptz DEFAULT now())"
    )
    cur.execute("SELECT set_config('token_tracker.svc_password', %s, false)", (TEST_PASSWORD,))
    cur.execute("SELECT set_config('token_tracker.svc_role', %s, false)", (TEST_ROLE,))
    cur.execute("SELECT set_config('token_tracker.schema', %s, false)", (TEST_SCHEMA,))
    cur.execute((SYSTEM_DIR / "sql" / "bootstrap_roles.sql").read_text(encoding="utf-8"))
    for migration in sorted((SYSTEM_DIR / "migrations").glob("*.sql")):
        cur.execute(_render(migration.read_text(encoding="utf-8")))
    cur.execute((SYSTEM_DIR / "sql" / "grants.sql").read_text(encoding="utf-8"))  # migrate.sh 每次都會跑的授權步驟

    kwargs = admin_connect_kwargs()
    config.db_host, config.db_port, config.db_name = kwargs["host"], kwargs["port"], kwargs["dbname"]
    config.db_user, config.db_password, config.db_schema = TEST_ROLE, TEST_PASSWORD, TEST_SCHEMA
    config.gateway_secret = "test-gateway-secret-" + "x" * 32
    config.maintenance_enabled = False
    database.close_db_pool()
    yield admin
    database.close_db_pool()
    cur.execute(f"DROP SCHEMA IF EXISTS {TEST_SCHEMA} CASCADE")
    cur.execute(f"DROP OWNED BY {TEST_ROLE}")
    cur.execute(f"DROP ROLE IF EXISTS {TEST_ROLE}")
    admin.close()


@pytest.fixture(autouse=True)
def clean_tables(database_schema):
    cur = database_schema.cursor()
    cur.execute(f"TRUNCATE {', '.join(f'{TEST_SCHEMA}.{t}' for t in TABLES.split(', '))} RESTART IDENTITY CASCADE")
    yield


@pytest.fixture
def admin_db(database_schema):
    """管理帳號的直接連線（測試用來檢查資料庫實際內容）。"""
    conn = psycopg2.connect(**admin_connect_kwargs())
    conn.autocommit = True
    yield conn
    conn.close()


def db_one(admin_db, sql: str, params=()):
    cur = admin_db.cursor()
    cur.execute(f"SET search_path = {TEST_SCHEMA}")
    cur.execute(sql, params)
    return cur.fetchone()


def db_exec(admin_db, sql: str, params=()):
    cur = admin_db.cursor()
    cur.execute(f"SET search_path = {TEST_SCHEMA}")
    cur.execute(sql, params)


def make_client(username: str, roles: list[str], name: str = "") -> TestClient:
    client = TestClient(app)
    cookie = sign_data(
        {"subject_id": f"sub-{username}", "username": username, "displayName": name or username, "roles": roles, "exp": int(time.time()) + 3600}
    )
    client.cookies.set(SESSION_COOKIE_NAME, cookie)
    return client


@pytest.fixture
def alice():
    return make_client("alice", [USER], "愛麗絲")


@pytest.fixture
def bob():
    return make_client("bob", [USER], "鮑伯")


@pytest.fixture
def boss():
    return make_client("boss", [ADMIN], "主管")


@pytest.fixture
def anonymous():
    return TestClient(app)


def link(client: TestClient, provider: str = "codex", name: str = "Codex 主帳號") -> tuple[str, str]:
    """連結一個帳號，回傳 (帳號 id, 連結碼)。"""
    response = client.post("/api/accounts", json={"provider": provider, "display_name": name})
    assert response.status_code == 201, response.text
    body = response.json()
    return body["account"]["id"], body["link_token"]


def ok_report(five=63.0, weekly=11.0, five_reset=None, weekly_reset=None, identity=IDENTITY_A, provider=None, **extra) -> dict:
    now = int(time.time())
    body = {
        "agent_version": "1",
        "status": "ok",
        "identity": identity,
        "account_hint": "al***@example.com",
        "plan": "Pro",
        "five_hour": {"used_percent": five, "resets_at": five_reset if five_reset is not None else now + 3 * 3600},
        "weekly": {"used_percent": weekly, "resets_at": weekly_reset if weekly_reset is not None else now + 4 * 86400},
    }
    if five is None:
        body.pop("five_hour")
    if weekly is None:
        body.pop("weekly")
    if provider:
        body["provider"] = provider
    body.update(extra)
    return body


def send_report(token: str, body: dict, client: TestClient | None = None):
    """像回報程式那樣送出一次回報（用連結碼，不帶登入 cookie）。"""
    agent = client or TestClient(app)
    return agent.post("/api/agent/report", json=body, headers={"Authorization": f"Bearer {token}"})


def account_card(client: TestClient, account_id: str) -> dict:
    cards = client.get("/api/accounts").json()["accounts"]
    return next(card for card in cards if card["id"] == account_id)


class FakeIam:
    """一個很小的 HTTP 伺服器，假扮中央 IAM 的 /oauth/token、/userinfo、/api/client-users、
    /internal/notifications，讓 auth_routes、iam_directory、iam_notify 裡真正的 httpx 呼叫原封不動地跑。"""

    def __init__(self):
        self.userinfo: dict = {}
        self.client_users: list = []
        self.token_status = 200
        self.directory_status = 200
        self.notify_status = 200
        self.notifications: list = []  # 收到的每一次呼叫（含失敗的）
        self.accepted: list = []  # 只含成功（200）的
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status: int, body: dict) -> None:
                payload = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.path == "/internal/notifications":
                    body = json.loads(raw or b"{}")
                    fake.notifications.append({**body, "status": fake.notify_status})
                    if fake.notify_status == 200:
                        fake.accepted.append(body)
                    self._send(fake.notify_status, {"notification_id": "n1"} if fake.notify_status == 200 else {"detail": "fake error"})
                elif self.path == "/oauth/token":
                    self._send(fake.token_status, {"access_token": "tok"} if fake.token_status == 200 else {})
                elif self.path == "/api/client-users":
                    self._send(fake.directory_status, {"users": fake.client_users} if fake.directory_status == 200 else {})
                else:
                    self._send(404, {})

            def do_GET(self):
                if self.path == "/userinfo":
                    self._send(200, fake.userinfo)
                else:
                    self._send(404, {})

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake_iam(monkeypatch):
    iam = FakeIam()
    monkeypatch.setattr(config, "iam_internal_url", iam.url)
    monkeypatch.setattr(config, "oauth_client_secret", "tt-test-client-secret")
    yield iam
    iam.close()
