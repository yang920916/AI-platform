import json
import os
import re
import subprocess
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

from backend import database, iam_directory, progress_git, theme_sync  # noqa: E402
from backend.config import config  # noqa: E402
from backend.main import app  # noqa: E402
from backend.request_sync import runner  # noqa: E402
from backend.session_auth import SESSION_COOKIE_NAME, sign_data  # noqa: E402

TEST_SCHEMA = "todo_test"
TEST_ROLE = "todo_test_svc"
TEST_PASSWORD = "svc-test-only"
ADMIN = "TODO:admin"
USER = "TODO:user"
SYNC_KEY = "test-sync-key-0123456789"
TABLES = (
    "activities, attachments, comments, checklist_items, checklists, card_members, card_labels, card_dates, labels, "
    "source_dismissals, assistant_intake, comment_reactions, notifications, cards, lists, boards, user_backgrounds, history_events, monthly_snapshots, report_jobs, report_drafts, report_finals, knowledge_run_items, knowledge_attachments, knowledge_entries, knowledge_runs, system_events, systems"
)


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
    """測試用的 Postgres（預設是 compose 那一座；TODO_TEST_HOST／_PORT／_PASSWORD 可指到任何
    Postgres，例如 scripts/start_proto_db.sh 起的臨時資料庫）。"""
    return {
        "host": os.getenv("TODO_TEST_HOST", "127.0.0.1"),
        "port": int(os.getenv("TODO_TEST_PORT", "5432")),
        "dbname": os.getenv("TODO_TEST_DB", "platform"),
        "user": os.getenv("TODO_TEST_USER", "app_admin"),
        "password": os.getenv("TODO_TEST_PASSWORD") or _root_env().get("POSTGRES_ADMIN_PASSWORD", ""),
    }


def _render(sql: str) -> str:
    return sql.replace("__SCHEMA__", TEST_SCHEMA).replace("__SVC_ROLE__", TEST_ROLE)


def apply_migrations(cur, upto: str | None = None) -> None:
    for migration in sorted((SYSTEM_DIR / "migrations").glob("*.sql")):
        if upto and migration.name.split("_")[0] > upto:
            break
        cur.execute(_render(migration.read_text(encoding="utf-8")))


def create_test_schema(cur, upto: str | None = None) -> None:
    cur.execute(f"DROP SCHEMA IF EXISTS {TEST_SCHEMA} CASCADE")
    cur.execute(f"CREATE SCHEMA {TEST_SCHEMA}")
    cur.execute(f"CREATE TABLE {TEST_SCHEMA}.schema_migrations (version text PRIMARY KEY, filename text, checksum char(64), applied_at timestamptz DEFAULT now())")
    cur.execute("SELECT set_config('todo.svc_password', %s, false)", (TEST_PASSWORD,))
    cur.execute("SELECT set_config('todo.svc_role', %s, false)", (TEST_ROLE,))
    cur.execute("SELECT set_config('todo.schema', %s, false)", (TEST_SCHEMA,))
    cur.execute((SYSTEM_DIR / "sql" / "bootstrap_roles.sql").read_text(encoding="utf-8"))
    apply_migrations(cur, upto)


@pytest.fixture(scope="session", autouse=True)
def database_schema():
    """用「真正的」bootstrap_roles.sql 與 migrations 在臨時 schema 建出結構，再把應用程式
    指向它（帳號是 todo_test_svc，跟正式環境同樣的最小權限）。"""
    admin = psycopg2.connect(**admin_connect_kwargs())
    admin.autocommit = True
    cur = admin.cursor()
    create_test_schema(cur)

    kwargs = admin_connect_kwargs()
    config.db_host, config.db_port, config.db_name = kwargs["host"], kwargs["port"], kwargs["dbname"]
    config.db_user, config.db_password, config.db_schema = TEST_ROLE, TEST_PASSWORD, TEST_SCHEMA
    config.gateway_secret = "test-gateway-secret-" + "x" * 32
    config.oauth_client_secret = "todo-test-client-secret"
    # 沒用到假 IAM 的測試也不要真的去解析 central-iam 這個主機名稱：指到一個一定連不上的本機 port，立刻失敗。
    config.iam_internal_url = "http://127.0.0.1:9"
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
    cur.execute(f"INSERT INTO {TEST_SCHEMA}.boards (title, position, visibility) VALUES ('開發紀錄', 0, 'all')")
    cur.execute(
        f"INSERT INTO {TEST_SCHEMA}.lists (board_id, title, position, system_key) VALUES "
        "(1, '維護', 0, NULL), (1, '開發', 1, NULL), (1, '研究', 2, NULL), (1, '需求提報系統', 3, 'request-portal')"
    )
    cur.execute(f"UPDATE {TEST_SCHEMA}.board_state SET revision = 0")
    cur.execute(f"UPDATE {TEST_SCHEMA}.report_settings SET team_name = DEFAULT, axes = DEFAULT, systems = DEFAULT, updated_by = ''")
    cur.execute(f"UPDATE {TEST_SCHEMA}.knowledge_settings SET enabled = false, run_time = '18:00', excluded_board_ids = '[]', initial_done_at = NULL, updated_by = ''")
    cur.execute(
        f"UPDATE {TEST_SCHEMA}.knowledge_rag_state SET last_generation = 0, last_manifest_sha256 = '', pending = false, last_push_at = NULL, last_ok_at = NULL, last_error = ''"
    )
    cur.execute(f"UPDATE {TEST_SCHEMA}.systems_sync_state SET last_attempt_at = NULL, last_ok_at = NULL, last_error = '', system_count = 0")
    # 系統板的 Git 來源預設指到一個不存在的目錄（不要讀到真正的 repo，測試才可重複）；要測 Git 的測試用 git_repo。
    config.git_dir = "/nonexistent-for-tests/.git"
    progress_git.clear_cache()
    iam_directory.clear_cache()
    theme_sync.clear_cache()
    with runner._state_lock:
        runner._state.update({"lastRunAt": None, "lastOkAt": None, "lastError": None, "lastSummary": None})
    yield


class GitRepo:
    """測試用的臨時 git repo（真的 git）：commit(檔案, 說明, days_ago) 建立有日期的提交，config.git_dir 指到它。"""

    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True)
        self.run("init", "-q", "-b", "main")
        self.run("config", "user.email", "tester@example.com")
        self.run("config", "user.name", "測試者")

    def run(self, *args: str, env: dict | None = None) -> str:
        done = subprocess.run(["git", *args], cwd=self.root, capture_output=True, text=True, env={**os.environ, **(env or {})}, check=True)
        return done.stdout.strip()

    def commit(self, files: dict[str, str], message: str, days_ago: float = 0) -> str:
        for name, content in files.items():
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            self.run("add", name)
        when = f"{int(time.time() - days_ago * 86400)} +0000"
        self.run("commit", "-q", "-m", message, env={"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})
        return self.run("rev-parse", "--short", "HEAD")


@pytest.fixture
def git_repo(tmp_path):
    repo = GitRepo(tmp_path / "repo")
    previous = config.git_dir
    config.git_dir = str(repo.root / ".git")
    progress_git.clear_cache()
    yield repo
    config.git_dir = previous
    progress_git.clear_cache()


@pytest.fixture
def admin_db(database_schema):
    """管理帳號的直接連線（測試用來檢查資料庫實際內容）。"""
    conn = psycopg2.connect(**admin_connect_kwargs())
    conn.autocommit = True
    yield conn
    conn.close()


def make_client(username: str, roles: list[str], name: str = "") -> TestClient:
    client = TestClient(app)
    cookie = sign_data(
        {"subject_id": f"sub-{username}", "username": username, "displayName": name or username, "roles": roles, "exp": int(time.time()) + 3600}
    )
    client.cookies.set(SESSION_COOKIE_NAME, cookie)
    return client


@pytest.fixture
def boss():
    return make_client("boss", [ADMIN], "管理部主管")


@pytest.fixture
def staff():
    return make_client("staff", [ADMIN], "管理部同仁")


@pytest.fixture
def viewer():
    return make_client("viewer", [USER], "一般同仁")


@pytest.fixture
def anonymous():
    return TestClient(app)


# ── 假的中央 IAM 與假的需求提報系統（各在自己的執行緒，真的走 HTTP） ───────────

class _Server:
    def __init__(self, handler_factory):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler_factory)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class FakeIam:
    """POST /api/client-users（帳號目錄）、/api/client-user-theme、/api/client-user-avatar（大頭照）。"""

    def __init__(self):
        self.users = [
            {"sub": "sub-boss", "preferred_username": "boss", "name": "管理部主管", "department": "管理部", "roles": ["TODO:admin"], "active": True},
            {"sub": "sub-staff", "preferred_username": "staff", "name": "管理部同仁", "department": "管理部", "roles": ["TODO:admin"], "active": True},
            {"sub": "sub-viewer", "preferred_username": "viewer", "name": "一般同仁", "department": "業務部", "roles": ["TODO:user"], "active": True},
            {"sub": "sub-gone", "preferred_username": "gone", "name": "已停用", "department": "業務部", "roles": ["TODO:user"], "active": False},
        ]
        self.fail = False
        self.calls = 0
        self.avatar_calls = 0
        # sub → (版本, 圖片位元組)；有登記的人，目錄會帶 avatar_version，頭像端點會回傳圖片。
        self.avatars: dict[str, tuple[int, bytes]] = {}
        self.theme_calls = 0
        self.themes: dict[str, str | None] = {}
        # 系統清單（POST /api/client-systems，系統控管板用）：每次呼叫都記數；systems_fail_status 設了就回那個錯誤碼；
        # systems_payload 設了就整個原樣回傳（測試不完整的回應）。
        self.systems = [
            {"client_id": "central-iam", "name": "中央 IAM（帳號與權限平台）", "registered_name": "Central IAM", "tags": ["設定"], "maintenance_mode": False},
            {"client_id": "todo", "name": "管理部 TODO", "registered_name": "TODO", "tags": ["全公司", "管理部"], "maintenance_mode": False},
            {"client_id": "meeting-system", "name": "AI 會議整理系統", "registered_name": "Meeting", "tags": ["全公司"], "maintenance_mode": False},
        ]
        self.systems_calls = 0
        self.systems_fail_status: int | None = None
        self.systems_payload = None
        # 行事曆同步（POST /api/client-calendar-sync）：每次收到的清單；fail_status 設了就回那個錯誤碼。
        self.calendar_calls: list[list[dict]] = []
        self.calendar_fail_status: int | None = None
        # 排隊：register-case 與案件狀態回報（記下每次收到的內容）；queue_fail 設了就回 500。
        self.queue_calls: list[tuple[str, dict]] = []
        self.queue_fail = False
        # 代表使用者查詢 RAG：換 session marker、換核發給 rag-system 的身分斷言（表單編碼）。
        self.assertion_calls: list[dict] = []
        self.assertion_fail_status: int | None = None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode()
                if self.path in ("/api/session-marker", "/api/user-assertion"):
                    from urllib.parse import parse_qs

                    form = {key: values[0] for key, values in parse_qs(raw).items()}
                    outer.assertion_calls.append({"path": self.path, **form})
                    if outer.assertion_fail_status:
                        self.send_response(outer.assertion_fail_status)
                        self.end_headers()
                        return
                    reply = json.dumps(
                        {"marker": f"marker-{form.get('user_id')}"} if self.path == "/api/session-marker"
                        else {"assertion": f"assertion-for-{form.get('user_id')}", "expires_in": 300}
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(reply)))
                    self.end_headers()
                    self.wfile.write(reply)
                    return
                if self.path == "/internal/queue/register-case" or self.path.startswith("/internal/queue/cases/"):
                    body = json.loads(raw or "{}")
                    outer.queue_calls.append((self.path, body))
                    if outer.queue_fail:
                        self.send_response(500)
                        self.end_headers()
                        return
                    registered = sum(1 for path, _ in outer.queue_calls if path == "/internal/queue/register-case")
                    reply = json.dumps({"case_id": f"case-{registered}", "priority": 7, "seq_date": "2026-11-12"} if self.path.endswith("register-case") else {"ok": True}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(reply)))
                    self.end_headers()
                    self.wfile.write(reply)
                    return
                if self.path == "/api/client-calendar-sync":
                    if outer.calendar_fail_status:
                        self.send_response(outer.calendar_fail_status)
                        self.end_headers()
                        return
                    entries = json.loads(raw)["entries"]
                    outer.calendar_calls.append(entries)
                    body = json.dumps({"created": len(entries), "updated": 0, "removed": 0, "skipped": []}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == "/api/client-systems":
                    outer.systems_calls += 1
                    if outer.systems_fail_status:
                        self.send_response(outer.systems_fail_status)
                        self.end_headers()
                        return
                    body = json.dumps(outer.systems_payload if outer.systems_payload is not None else {"systems": outer.systems}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == "/api/client-user-avatar":
                    outer.avatar_calls += 1
                    user_id = dict(pair.split("=", 1) for pair in raw.split("&")).get("user_id", "")
                    if outer.fail or user_id not in outer.avatars:
                        self.send_response(500 if outer.fail else 404)
                        self.end_headers()
                        return
                    body = outer.avatars[user_id][1]
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == "/api/client-user-theme":
                    outer.theme_calls += 1
                    user_id = dict(pair.split("=", 1) for pair in raw.split("&")).get("user_id", "")
                    if outer.fail or user_id not in outer.themes:
                        self.send_response(500 if outer.fail else 404)
                        self.end_headers()
                        return
                    body = json.dumps({"theme": outer.themes[user_id]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                outer.calls += 1
                if outer.fail or self.path != "/api/client-users":
                    self.send_response(500)
                    self.end_headers()
                    return
                users = [
                    {**user, "avatar_version": outer.avatars[user["sub"]][0] if user["sub"] in outer.avatars else None}
                    for user in outer.users
                ]
                body = json.dumps({"users": users}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = _Server(Handler)


class FakeRequestPortal:
    """需求提報系統的內部 API：POST /internal/todo/requests、GET /internal/todo/attachments/{id}。"""

    def __init__(self):
        self.items: dict[str, dict] = {}
        self.files: dict[int, bytes] = {}
        self.key = SYNC_KEY
        self.fail_status: int | None = None
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status, body=b"", content_type="application/json"):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _authorized(self) -> bool:
                if outer.fail_status:
                    self._send(outer.fail_status)
                    return False
                if self.headers.get("X-Internal-Api-Key") != outer.key:
                    self._send(401)
                    return False
                return True

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length) or b"{}")
                if self.path != "/internal/todo/requests" or not self._authorized():
                    if self.path != "/internal/todo/requests":
                        self._send(404)
                    return
                outer.requests.append(payload)
                include = set(payload.get("include", []))
                items = [
                    item for item in outer.items.values()
                    if item["status"] in ("待排程", "已列入排程") or item["requestNo"] in include
                ]
                self._send(200, json.dumps({"items": items}, ensure_ascii=False).encode())

            def do_GET(self):
                if not self.path.startswith("/internal/todo/attachments/") or not self._authorized():
                    if not self.path.startswith("/internal/todo/attachments/"):
                        self._send(404)
                    return
                attachment_id = int(self.path.rsplit("/", 1)[1])
                if attachment_id not in outer.files:
                    self._send(404)
                    return
                self._send(200, outer.files[attachment_id], "application/octet-stream")

        self.server = _Server(Handler)

    def request(self, request_no="REQ-2026-0001", **overrides) -> dict:
        item = {
            "requestNo": request_no,
            "requestId": int(request_no.rsplit("-", 1)[1]),
            "title": "出貨提醒自動化",
            "requester": "王小明",
            "department": "業務部",
            "priority": "高",
            "branch": "idea",
            "status": "已列入排程",
            "ownerUnit": "管理部",
            "createdAt": "2026-10-01T02:00:00+00:00",
            "scheduledAt": "2026-10-05T03:00:00+00:00",
            "fields": [
                {"label": "使用部門", "value": "業務部"},
                {"label": "遇到的問題", "value": "容易忘記追蹤訂單"},
                {"label": "預期成果", "value": "到期前自動提醒"},
            ],
            "messages": [
                {"id": 1, "role": "admin", "author": "管理部", "body": "請補充 ERP 匯出的欄位", "createdAt": "2026-10-02T01:00:00+00:00", "attachments": []},
                {"id": 2, "role": "user", "author": "王小明", "body": "附上範例檔", "createdAt": "2026-10-03T01:00:00+00:00",
                 "attachments": [{"id": 12, "name": "orders-sample.xlsx", "size": 11, "createdAt": "2026-10-03T01:00:00+00:00"}]},
            ],
            "attachments": [{"id": 11, "name": "流程圖.pdf", "size": 9, "createdAt": "2026-10-01T02:00:00+00:00"}],
        }
        item.update(overrides)
        self.items[request_no] = item
        self.files.setdefault(11, b"%PDF-1.4 x")
        self.files.setdefault(12, b"xlsx-bytes!")
        return item


class FakeGateway:
    """公司內部 AI Gateway 的 /v2/chat/completions（串流 SSE）。預設會依提示詞自己產生合法的分段整理與彙整 JSON；
    responder(prompt, payload) 可以換成自己的（回字串＝正常輸出；回 (狀態碼, 內容) 或丟例外＝錯誤）。"""

    def __init__(self):
        self.requests: list[dict] = []  # 每次收到的 {"headers":…, "payload":…, "prompt":…}
        self.responder = self.default_responder
        self.statuses: list[int] = []   # 先回這些狀態碼（例如 [502, 502]），用完才正常回
        self.delay = 0.0
        self.task_ids = True
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length) or b"{}")
                prompt = payload["messages"][0]["content"]
                outer.requests.append({"headers": {key.lower(): value for key, value in self.headers.items()}, "payload": payload, "prompt": prompt, "path": self.path})
                if outer.delay:
                    time.sleep(outer.delay)
                if outer.statuses:
                    status = outer.statuses.pop(0)
                    self.send_response(status)
                    self.send_header("Content-Length", "3")
                    self.end_headers()
                    self.wfile.write(b"bad")
                    return
                result = outer.responder(prompt, payload)
                if isinstance(result, tuple):
                    self.send_response(result[0])
                    body = str(result[1]).encode()
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                half = max(1, len(result) // 2)
                chunks = [result[:half], result[half:]] if result else []
                lines = [f"data: {json.dumps({'choices': [{'delta': {'content': piece}, 'finish_reason': None}]}, ensure_ascii=False)}\n\n" for piece in chunks]
                lines.append("data: [DONE]\n\n")
                body = "".join(lines).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                if outer.task_ids:
                    self.send_header("X-Task-Id", f"gateway-task-{len(outer.requests)}")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = _Server(Handler)

    @staticmethod
    def default_responder(prompt: str, payload: dict) -> str:
        import re

        data = prompt.rsplit("<資料>", 1)[1] if "<資料>" in prompt else ""
        refs = list(dict.fromkeys(re.findall(r"\[(C\d+)\]", data)))
        axes_line = re.search(r"計畫主軸清單：(.+)", prompt)
        axes = axes_line.group(1).strip().split("、") if axes_line else ["其他"]
        if "只輸出一個 JSON 陣列" in prompt:  # 步驟一：分段整理
            return json.dumps([{"ref": ref, "axis": axes[0], "system": "", "done": [f"{ref} 的本月完成事項"], "state": f"{ref} 目前的狀況"} for ref in refs], ensure_ascii=False)
        first = refs[:2]  # 步驟二：最後彙整（只寫有完成事項的主軸：前兩個）
        return json.dumps({
            "summary": {"text": "本月完成多項工作。", "refs": first, "confirm": False},
            "highlights": [{"number": "3", "label": "張卡片有完成事項", "refs": first, "confirm": False}],
            "axes": [{"axis": axis, "progress": f"{axis} 完成事項一\n{axis} 完成事項二", "next": "", "status": "執行中", "refs": first, "confirm": False} for axis in axes[:2]],
            "systems": [{"name": "CRM", "progress": "完成驗證", "state": "已可使用", "next": "", "refs": first, "confirm": False}],
            "nextMonth": [{"axis": axes[0], "plan": "持續執行", "refs": first, "confirm": False}],
            "pending": [{"text": "請補充人員安排", "refs": []}],
            "closing": {"text": "整體方向不變。", "refs": first, "confirm": False},
        }, ensure_ascii=False)

    @property
    def models(self) -> list[str]:
        return [request["payload"]["model"] for request in self.requests]


@pytest.fixture
def fake_iam():
    fake = FakeIam()
    previous = config.iam_internal_url
    config.iam_internal_url = fake.server.url
    iam_directory.clear_cache()
    yield fake
    config.iam_internal_url = previous
    fake.server.close()


@pytest.fixture
def calendar_sync(fake_iam):
    """行事曆同步用的假中央 IAM（含密鑰與開關），每個測試都從「還沒送過任何東西」開始。"""
    from backend import calendar_sync as module

    saved = (config.oauth_client_secret, config.calendar_sync_enabled, config.calendar_sync_full_seconds)
    config.oauth_client_secret, config.calendar_sync_enabled, config.calendar_sync_full_seconds = "test-secret", True, 600
    module.reset_for_tests()
    yield module
    config.oauth_client_secret, config.calendar_sync_enabled, config.calendar_sync_full_seconds = saved
    module.reset_for_tests()


@pytest.fixture
def fake_portal():
    fake = FakeRequestPortal()
    saved = (config.request_sync_url, config.request_sync_key, config.request_sync_enabled, config.user_sees_request_details)
    config.request_sync_url, config.request_sync_key, config.request_sync_enabled = fake.server.url, SYNC_KEY, True
    config.user_sees_request_details = False
    yield fake
    config.request_sync_url, config.request_sync_key, config.request_sync_enabled, config.user_sees_request_details = saved
    fake.server.close()


# ── 小工具 ──────────────────────────────────────────────────────────────

def list_id(admin_db, title: str) -> int:
    cur = admin_db.cursor()
    cur.execute(f"SELECT id FROM {TEST_SCHEMA}.lists WHERE title = %s", (title,))
    return cur.fetchone()[0]


def new_card(client, title="測試卡片", list_title="開發", admin_db=None) -> dict:
    """建立一張卡片並回傳完整內容（list_title 用 admin_db 查，沒給就放進第一個列表）。"""
    board = client.get("/api/board").json()
    target = next((item["id"] for item in board["lists"] if item["title"] == list_title), board["lists"][0]["id"])
    response = client.post("/api/cards", json={"listId": target, "title": title})
    assert response.status_code == 201, response.text
    return response.json()


def default_board_id(client) -> int:  # 測試資料庫每次重設，第一個看板的編號一律是 1
    """第一個看板（開發紀錄）的編號。"""
    return client.get("/api/board").json()["boardId"]


def make_board(client, title="開會", visibility="admin") -> int:
    response = client.post("/api/boards", json={"title": title, "visibility": visibility})
    assert response.status_code == 201, response.text
    return response.json()["boardId"]


def revision(admin_db) -> int:
    cur = admin_db.cursor()
    cur.execute(f"SELECT revision FROM {TEST_SCHEMA}.board_state")
    return cur.fetchone()[0]


@pytest.fixture
def llm_gateway():
    """假的 AI Gateway，並把 TODO 的 LLM 設定指過去（分段與彙整用不同的模型名稱，好確認各自用對了）。"""
    fake = FakeGateway()
    saved = (config.llm_url, config.llm_api_key, config.llm_model, config.llm_chunk_model, config.llm_final_model, config.llm_max_attempts, config.llm_retry_seconds, config.llm_timeout_seconds)
    config.llm_url, config.llm_api_key, config.llm_model = fake.server.url, "gw-test-key", ""
    config.llm_chunk_model, config.llm_final_model = "fast-model", "big-model"
    config.llm_max_attempts, config.llm_retry_seconds, config.llm_timeout_seconds = 3, 0.0, 30
    yield fake
    (config.llm_url, config.llm_api_key, config.llm_model, config.llm_chunk_model, config.llm_final_model,
     config.llm_max_attempts, config.llm_retry_seconds, config.llm_timeout_seconds) = saved
    fake.server.close()


class FakeRag:
    """RAG 系統的最小替身：PUT 快照（驗證內容雜湊與 manifest——用 rag-system 自己的 hashing.py，確認兩邊的演算法一致）、
    GET 狀態、GET /v1/me/collections、POST /v1/me/query（需要系統金鑰與使用者 assertion；用最簡單的關鍵字比對當作檢索）。"""

    SYSTEM_KEY = "rag-test-system-key-0123456789abcdef"

    def __init__(self):
        import importlib.util
        from pathlib import Path
        from types import SimpleNamespace

        spec = importlib.util.spec_from_file_location("rag_hashing", Path(__file__).resolve().parents[2] / "rag-system" / "backend" / "hashing.py")
        self.hashing = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.hashing)
        self._ns = SimpleNamespace
        self.snapshots: dict[int, dict] = {}   # 世代 → 收到的 body
        self.received = 0
        self.documents: list[dict] = []        # 目前啟用的世代裡的文件
        self.puts: list[dict] = []             # 每次推送的 {"generation", "headers", "body"}
        self.queries: list[dict] = []
        self.put_status: int | None = None     # 設了就回這個錯誤碼（一次一個，用完清掉）
        self.fail_always = False
        self.visible = True                    # /v1/me/collections 看不看得到這個知識庫
        self.query_state = "ok"
        self.matches_override: list[dict] | None = None
        self.latest_status = "ready"           # /v1/collections/{key}/status 回報的最新一版狀態
        self.latest_error: str | None = None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status, payload=None):
                body = json.dumps(payload if payload is not None else {}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _system_ok(self) -> bool:
                if self.headers.get("X-System-Key") != outer.SYSTEM_KEY:
                    self._send(401, {"detail": {"error_code": "UNAUTHORIZED"}})
                    return False
                return True

            def _user_ok(self) -> bool:
                if not self._system_ok():
                    return False
                if not self.headers.get("Authorization", "").startswith("Bearer assertion-for-"):
                    self._send(401, {"detail": "缺少使用者身分憑證"})
                    return False
                return True

            def do_PUT(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length) or b"{}")
                if not self._system_ok():
                    return
                match = re.fullmatch(r"/v1/collections/([A-Za-z0-9_-]+)/snapshots/(\d+)", self.path)
                if not match:
                    self._send(404)
                    return
                generation = int(match.group(2))
                outer.puts.append({"collection": match.group(1), "generation": generation, "headers": dict(self.headers), "body": body})
                if outer.fail_always:
                    self._send(503, {"detail": "down"})
                    return
                if outer.put_status:
                    status, outer.put_status = outer.put_status, None
                    self._send(status, {"detail": "forced"})
                    return
                docs = [outer._ns(**{**doc, "metadata": doc["metadata"]}) for doc in body["documents"]]
                if any(outer.hashing.compute_content_sha256(doc.content) != doc.content_sha256 for doc in docs):
                    self._send(422, {"detail": "content_sha256 mismatch"})
                    return
                if outer.hashing.compute_manifest_sha256(docs) != body["manifest_sha256"]:
                    self._send(422, {"detail": "manifest_sha256 mismatch"})
                    return
                if generation <= outer.received:
                    self._send(409, {"error_code": "STALE_GENERATION"})
                    return
                outer.received = generation
                outer.snapshots[generation] = body
                outer.documents = body["documents"]
                self._send(200, {"status": "active", "generation": generation, "document_count": len(docs)})

            def do_GET(self):
                if self.path.startswith("/v1/collections/") and self.path.endswith("/status"):
                    if not self._system_ok():
                        return
                    self._send(200, {
                        "received_generation": outer.received, "active_generation": outer.received or None,
                        "latest_generation": {"generation": outer.received, "status": outer.latest_status, "error": outer.latest_error} if outer.received else None,
                    })
                    return
                if self.path == "/v1/me/collections":
                    if not self._user_ok():
                        return
                    items = [{"collection_id": "col-1", "system": "todo", "collection_key": "todo-management", "folder_id": None, "folder_path": []}] if outer.visible else []
                    self._send(200, {"collections": items})
                    return
                self._send(404)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length) or b"{}")
                if self.path != "/v1/me/query":
                    self._send(404)
                    return
                if not self._user_ok():
                    return
                outer.queries.append({"body": body, "headers": dict(self.headers)})
                if outer.query_state != "ok":
                    self._send(200, {"state": outer.query_state, "matches": []})
                    return
                if outer.matches_override is not None:
                    self._send(200, {"state": "ok", "matches": outer.matches_override})
                    return
                words = [word for word in re.split(r"\s+", body["query_text"]) if word]
                matches = []
                for doc in outer.documents:
                    hits = sum(1 for word in words if word in doc["content"])
                    if hits:
                        matches.append({
                            "external_ref": doc["external_ref"], "chunk_index": 0, "content": doc["content"], "score": min(1.0, 0.3 + 0.2 * hits),
                            "metadata": doc["metadata"], "heading_path": [], "collection_id": "col-1", "system": "todo", "collection_key": "todo-management",
                            "title": doc["metadata"].get("title"),
                        })
                matches.sort(key=lambda match: -match["score"])
                self._send(200, {"state": "ok" if matches else "no_answer", "matches": matches[: body.get("top_k", 5)]})

        self.server = _Server(Handler)


@pytest.fixture
def fake_rag():
    """假的 RAG，並把 TODO 的 RAG 設定指過去（金鑰與回送金鑰都設好）。"""
    fake = FakeRag()
    saved = (config.rag_url, config.rag_system_key, config.rag_enabled, config.knowledge_write_key, config.rag_timeout_seconds)
    config.rag_url, config.rag_system_key, config.rag_enabled = fake.server.url, FakeRag.SYSTEM_KEY, True
    config.knowledge_write_key, config.rag_timeout_seconds = "todo-knowledge-write-key-0123456789", 5.0
    yield fake
    config.rag_url, config.rag_system_key, config.rag_enabled, config.knowledge_write_key, config.rag_timeout_seconds = saved
    fake.server.close()

