import json
import os
import sys
import threading
import uuid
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

TEST_SCHEMA = "mk_dashboard_test"
TEST_ROLE = "mk_dashboard_test_svc"
TEST_PASSWORD = "svc-test-only"
ADMIN = "MK_Dashboard:admin"
USER = "MK_Dashboard:user"
TABLES = "tasks, project_agenda, projects, member_roles, people, roles, responsibility_profiles, audit_log, reminder_runs, user_preferences"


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
    """測試用的 Postgres（預設是 compose 那一座；MK_DASHBOARD_TEST_HOST／_PORT／_PASSWORD
    可指到任何 Postgres，例如 scripts/start_proto_db.sh 起的臨時資料庫）。"""
    return {
        "host": os.getenv("MK_DASHBOARD_TEST_HOST", "127.0.0.1"),
        "port": int(os.getenv("MK_DASHBOARD_TEST_PORT", "5432")),
        "dbname": os.getenv("MK_DASHBOARD_TEST_DB", "platform"),
        "user": os.getenv("MK_DASHBOARD_TEST_USER", "app_admin"),
        "password": os.getenv("MK_DASHBOARD_TEST_PASSWORD") or _root_env().get("POSTGRES_ADMIN_PASSWORD", ""),
    }


def _render(sql: str) -> str:
    return sql.replace("__SCHEMA__", TEST_SCHEMA).replace("__SVC_ROLE__", TEST_ROLE)


@pytest.fixture(scope="session", autouse=True)
def database_schema():
    """用「真正的」bootstrap_roles.sql 與 migrations 在臨時 schema 建出結構，再把應用程式
    指向它（帳號是 mk_dashboard_test_svc，跟正式環境同樣的最小權限）。"""
    admin = psycopg2.connect(**admin_connect_kwargs())
    admin.autocommit = True
    cur = admin.cursor()
    cur.execute(f"DROP SCHEMA IF EXISTS {TEST_SCHEMA} CASCADE")
    cur.execute(f"CREATE SCHEMA {TEST_SCHEMA}")
    cur.execute(
        f"CREATE TABLE {TEST_SCHEMA}.schema_migrations (version text PRIMARY KEY, filename text, checksum char(64), applied_at timestamptz DEFAULT now())"
    )
    cur.execute("SELECT set_config('mk_dashboard.svc_password', %s, false)", (TEST_PASSWORD,))
    cur.execute("SELECT set_config('mk_dashboard.svc_role', %s, false)", (TEST_ROLE,))
    cur.execute("SELECT set_config('mk_dashboard.schema', %s, false)", (TEST_SCHEMA,))
    cur.execute((SYSTEM_DIR / "sql" / "bootstrap_roles.sql").read_text(encoding="utf-8"))
    for migration in sorted((SYSTEM_DIR / "migrations").glob("*.sql")):
        cur.execute(_render(migration.read_text(encoding="utf-8")))

    kwargs = admin_connect_kwargs()
    config.db_host, config.db_port, config.db_name = kwargs["host"], kwargs["port"], kwargs["dbname"]
    config.db_user, config.db_password, config.db_schema = TEST_ROLE, TEST_PASSWORD, TEST_SCHEMA
    config.gateway_secret = "test-gateway-secret-" + "x" * 32
    config.oauth_client_secret = "mk-test-client-secret"  # 每日提醒要有 IAM 憑證才會送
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
    cur.execute(f"UPDATE {TEST_SCHEMA}.sync_state SET revision = 0")
    yield


@pytest.fixture
def admin_db(database_schema):
    """管理帳號的直接連線（測試用來檢查資料庫實際內容）。"""
    conn = psycopg2.connect(**admin_connect_kwargs())
    conn.autocommit = True
    yield conn
    conn.close()


def make_client(username: str, roles: list[str], name: str = "") -> TestClient:
    client = TestClient(app)
    import time

    cookie = sign_data(
        {"subject_id": f"sub-{username}", "username": username, "displayName": name or username, "roles": roles, "exp": int(time.time()) + 3600}
    )
    client.cookies.set(SESSION_COOKIE_NAME, cookie)
    return client


@pytest.fixture
def boss():
    return make_client("boss", [ADMIN], "主管")


@pytest.fixture
def anonymous():
    return TestClient(app)


def uid() -> str:
    return str(uuid.uuid4())


def op(entity: str, kind: str, **fields) -> dict:
    return {"entity": entity, "op": kind, **fields}


def project_data(name="海外展覽", **overrides) -> dict:
    data = {
        "name": name, "type": "參展活動", "company": "示範", "priority": "高", "owner": "",
        "deliveryDate": "2027-01-10", "startDate": "2027-01-08", "endDate": "2027-01-10",
        "location": "海外", "description": "測試專案", "agenda": [],
    }
    data.update(overrides)
    return data


def task_data(project="海外展覽", title="主視覺", role="2D設計", owner="", **overrides) -> dict:
    data = {"project": project, "title": title, "role": role, "owner": owner, "status": "todo", "progress": 0, "due": "2099-01-01", "focus": ""}
    data.update(overrides)
    return data


def member_data(nickname="", username="", skills=(), full_name="") -> dict:
    """成員主檔的一筆資料（姓名、綽號、帳號、技能）。"""
    return {"fullName": full_name, "nickname": nickname, "username": username, "skills": list(skills)}


def seed(boss_client: TestClient, *, owners: dict | None = None) -> dict:
    """主管建立：兩個角色、兩位成員、一個專案（可指定專案負責人）與一項任務。回傳各項 id。"""
    ids = {"project": uid(), "task": uid(), "m1": uid(), "m2": uid()}
    ops = [
        op("role", "create", name="2D設計"),
        op("role", "create", name="3D設計"),
        op("member", "upsert", id=ids["m1"], data=member_data("阿花", "e0002", ["2D設計"])),
        op("member", "upsert", id=ids["m2"], data=member_data("Maxine", "e0004", ["2D設計", "3D設計"])),
        op("project", "upsert", id=ids["project"], data=project_data(owner=(owners or {}).get("project", ""))),
        op("task", "upsert", id=ids["task"], data=task_data(owner=(owners or {}).get("task", ""))),
    ]
    response = boss_client.post("/api/changes", json={"ops": ops})
    assert response.status_code == 200, response.text
    return ids


class FakeIam:
    """一個很小的 HTTP 伺服器，假扮中央 IAM 的 /oauth/token、/userinfo、/api/client-users，
    讓 auth_routes 與 iam_directory 裡真正的 httpx 呼叫原封不動地跑。"""

    def __init__(self):
        self.userinfo: dict = {}
        self.client_users: list = []
        self.token_status = 200
        self.directory_status = 200
        self.notify_status = 200  # /internal/notifications 的預設回應
        self.notify_status_by_user: dict = {}  # 個別收件人的回應（例如 404 = 找不到收件人）
        self.notifications: list = []  # 收到的每一次呼叫（含失敗的）
        self.accepted: list = []  # 只含成功（200）的
        self.calendar_status = 200  # /api/client-calendar-sync 的回應
        self.calendar_calls: list = []  # 每次同步送來的 entries（含失敗的）
        self.calendar_credentials: list = []  # 每次同步帶的 (client_id, client_secret)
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
                    status = fake.notify_status_by_user.get(body.get("username"), fake.notify_status)
                    fake.notifications.append({**body, "status": status})
                    if status == 200:
                        fake.accepted.append(body)
                    self._send(status, {"notification_id": "n1"} if status == 200 else {"detail": "fake error"})
                    return
                if self.path == "/api/client-calendar-sync":
                    body = json.loads(raw or b"{}")
                    fake.calendar_calls.append(body.get("entries", []))
                    fake.calendar_credentials.append((body.get("client_id"), body.get("client_secret")))
                    if fake.calendar_status == 200:
                        self._send(200, {"created": len(body.get("entries", [])), "updated": 0, "removed": 0, "skipped": []})
                    else:
                        self._send(fake.calendar_status, {"detail": "fake error"})
                    return
                if self.path == "/oauth/token":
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
    yield iam
    iam.close()


@pytest.fixture
def calendar_sync(fake_iam):
    """行事曆同步模組（每個測試從「還沒送過任何東西」開始）。"""
    from backend import calendar_sync as module

    module.reset_for_tests()
    yield module
    module.reset_for_tests()
