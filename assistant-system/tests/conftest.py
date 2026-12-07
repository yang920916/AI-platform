"""測試共用：只把「網路」換成假的（中央 IAM、RAG、運算中心 Gateway 三個外部服務），
被測的函式（登入、RAG 客戶端、Gateway 客戶端、回答流程、路由）全部是真的。"""

import asyncio
import json
import os
import sys
from pathlib import Path

import httpx
import psycopg2
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import auth_routes, conversation_store, database, iam_directory, llm_client, rag_client, todo_client  # noqa: E402
from backend.config import config  # noqa: E402
from backend.limits import limiter  # noqa: E402
from backend.session_auth import SESSION_COOKIE_NAME, sign_data  # noqa: E402

import time  # noqa: E402

SYSTEM_DIR = Path(__file__).resolve().parents[1]
ROOT = SYSTEM_DIR.parent
TEST_SCHEMA = "assistant_test"
TEST_ROLE = "assistant_test_svc"
TEST_PASSWORD = "assistant-test-svc-only"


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
    return {
        "host": os.getenv("ASSISTANT_TEST_HOST", "127.0.0.1"),
        "port": int(os.getenv("ASSISTANT_TEST_PORT", "5432")),
        "dbname": os.getenv("ASSISTANT_TEST_DB", "platform"),
        "user": os.getenv("ASSISTANT_TEST_USER", "app_admin"),
        "password": os.getenv("ASSISTANT_TEST_PASSWORD") or _root_env().get("POSTGRES_ADMIN_PASSWORD", ""),
    }


def _render(sql: str) -> str:
    return sql.replace("__SCHEMA__", TEST_SCHEMA).replace("__SVC_ROLE__", TEST_ROLE)


@pytest.fixture(scope="session")
def assistant_database():
    """用正式 bootstrap/grants 與真正的 migration 檔建立隔離的測試 schema。"""
    admin = psycopg2.connect(**admin_connect_kwargs())
    admin.autocommit = True
    cur = admin.cursor()
    cur.execute(f"DROP SCHEMA IF EXISTS {TEST_SCHEMA} CASCADE")
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (TEST_ROLE,))
    if cur.fetchone():
        cur.execute(f"DROP OWNED BY {TEST_ROLE}")
        cur.execute(f"DROP ROLE {TEST_ROLE}")
    cur.execute(f"CREATE SCHEMA {TEST_SCHEMA}")
    cur.execute(
        f"CREATE TABLE {TEST_SCHEMA}.schema_migrations "
        "(version text PRIMARY KEY, filename text NOT NULL, checksum char(64) NOT NULL, applied_at timestamptz DEFAULT now())"
    )
    cur.execute("SELECT set_config('assistant.svc_password', %s, false)", (TEST_PASSWORD,))
    cur.execute("SELECT set_config('assistant.svc_role', %s, false)", (TEST_ROLE,))
    cur.execute("SELECT set_config('assistant.schema', %s, false)", (TEST_SCHEMA,))
    cur.execute((SYSTEM_DIR / "sql" / "bootstrap_roles.sql").read_text(encoding="utf-8"))
    for migration in sorted((SYSTEM_DIR / "migrations").glob("*.sql")):
        cur.execute(_render(migration.read_text(encoding="utf-8")))
    cur.execute((SYSTEM_DIR / "sql" / "grants.sql").read_text(encoding="utf-8"))
    kwargs = admin_connect_kwargs()
    config.db_host, config.db_port, config.db_name = kwargs["host"], kwargs["port"], kwargs["dbname"]
    config.db_user, config.db_password, config.db_schema = TEST_ROLE, TEST_PASSWORD, TEST_SCHEMA
    database.close_db_pool()
    yield admin
    database.close_db_pool()
    cur.execute(f"DROP SCHEMA IF EXISTS {TEST_SCHEMA} CASCADE")
    cur.execute(f"DROP OWNED BY {TEST_ROLE}")
    cur.execute(f"DROP ROLE IF EXISTS {TEST_ROLE}")
    admin.close()


@pytest.fixture
def clean_history_tables(assistant_database):
    cur = assistant_database.cursor()
    cur.execute(
        f"TRUNCATE {TEST_SCHEMA}.conversations, {TEST_SCHEMA}.query_audit, {TEST_SCHEMA}.answer_feedback, "
        f"{TEST_SCHEMA}.settings, {TEST_SCHEMA}.buttons, {TEST_SCHEMA}.button_bindings, {TEST_SCHEMA}.button_clicks, {TEST_SCHEMA}.submissions, {TEST_SCHEMA}.suggestion_clicks RESTART IDENTITY CASCADE")
    yield assistant_database

MATCH = {
    "collection_id": "c-1", "system": "rag-system", "collection_key": "出差規定", "folder_path": ["管理部", "規章"],
    "title": "出差報帳", "content": "出差報帳需附機票、住宿發票，一萬元以上要主管簽核。", "score": 0.82,
    "indexed_at": "2026-11-20T08:00:00", "heading_path": ["出差", "報帳"], "chunk_index": 0, "external_ref": "r1",
    "metadata": {}, "keyword_score": 0.1, "match_type": "both",
}


class Fake:
    """記錄每個請求，並依設定回應；三個外部服務共用一個。"""

    def __init__(self):
        self.requests: list[dict] = []
        self.iam_status = 200
        self.rag_status = 200
        self.rag_json = {"state": "ok", "matches": [MATCH], "top_score": 0.82, "collections_searched": 2}
        self.rag_by_query: dict[str, dict] = {}  # 查詢文字 → 回應；沒列到的用 rag_json（測「改寫後查不到、原問法查得到」）
        self.llm_status = 200
        self.llm_chunks: list[tuple[str, str]] = [("content", "出差報帳要附機票與住宿發票 [1]。")]
        self.rewrite_text = "出差報帳金額超過一萬元要怎麼辦"
        self.userinfo = {"sub": "u-1", "preferred_username": "amy", "name": "小美", "roles": ["assistant:user", "rag:user"]}
        self.raise_on_rag: Exception | None = None
        # 模擬運算中心排隊：聊天請求先被「扣住」這麼多秒才開始回應（像會議分析占著算力的時候）；
        # 這段時間問 GET /v2/tasks/{id} 會依序得到 queue_states（最後一個重複）；None＝這個入口不存在（404）。
        self.llm_hold_seconds = 0.0
        self.queue_states: list[str] | None = None
        self.stall_after_headers = 0.0  # 開始回應之後，串流卡住這麼多秒才送資料（模擬處理到一半沒進展）
        # 上線前檢查用：GET /v2/tasks（運算中心現在的任務清單）與 GET /v1/me/collections（對助理開放的知識庫清單）。
        self.gateway_list_status = 200
        self.gateway_tasks: list[dict] = []
        self.gateway_list_error: Exception | None = None
        self.collections_status = 200
        self.collections = [{
            "collection_id": "c-1", "system": "rag-system", "collection_key": "出差規定", "folder_path": ["管理部", "規章"],
            "origin_ref": "", "write_mode": "native", "document_count": 12,
        }]
        # 按鈕目錄的挑選清單：RAG 的文件挑選清單（依知識庫編號）、中央 IAM 的系統與角色
        self.doc_lists: dict[str, list[dict]] = {}
        self.doc_list_status = 200
        self.system_directory = [
            {"client_id": "internal-request-portal", "name": "需求提報系統", "port": "8004", "path": "/login",
             "roles": [{"role": "request:user", "label": "使用者", "description": "x"}, {"role": "request:admin", "label": "管理者", "description": "x"}]},
            {"client_id": "meeting-system", "name": "AI 會議整理系統", "port": "8001", "path": "/login",
             "roles": [{"role": "meeting:user", "label": "使用者", "description": "x"}]},
            {"client_id": "assistant", "name": "工具間助理", "port": "8011", "path": "/login", "roles": []},
        ]
        self.system_directory_status = 200
        self.reasoning_field = "reasoning_content"  # 模型用哪個欄位送思考內容
        # RAG 的建議問題（POST /v1/me/suggestions）與查看原文（GET /v1/me/collections/{id}/documents/{ref}）：
        # 預設沒有任何建議問題（和還沒設定 AI 連線的 RAG 一樣），測試自己放。
        self.suggestions: list[dict] = []
        self.suggestions_status = 200
        self.suggestions_error: Exception | None = None
        self.documents: dict[tuple[str, str], dict] = {}
        self.document_status = 200
        # 管理部 TODO 的內部入口（助理代送）：記下收到的每一筆、同一個 submission_id 再來就回報原本那張卡片（跟真的一樣不重複建卡）。
        self.todo_submissions: list[dict] = []
        self.todo_cards: dict[str, int] = {}
        self.todo_departments: dict[str, str] = {}
        self.todo_deleted: set[str] = set()
        self.todo_batch_response: httpx.Response | None = None
        self.departments: list[dict] = []
        self.departments_status = 200
        self.todo_status = 201
        self.todo_error: Exception | None = None
        self.todo_hold_seconds = 0.0
        self.todo_lose_reply = False  # TODO 其實已經建好卡片，但回覆沒送到助理（逾時）
        self.todo_check = {"ok": True, "boardId": 5, "boardTitle": "開發紀錄", "listTitle": "助理代送"}

    async def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = request.content.decode() if request.content else ""
        self.requests.append({"path": path, "headers": dict(request.headers), "body": body, "method": request.method})
        if path == "/internal/assistant/submissions/status":
            if request.headers.get("x-internal-api-key") != "todo-intake-key-0123456789":
                return httpx.Response(401)
            if self.todo_batch_response is not None:
                return self.todo_batch_response
            requested = json.loads(body)["submission_ids"]
            return httpx.Response(200, json={"statuses": {
                key: "deleted" if key in self.todo_deleted else "present" for key in requested if key in self.todo_cards
            }})
        if path in ("/internal/assistant/submissions", "/internal/assistant/submissions/with-department"):
            if self.todo_error:
                raise self.todo_error
            if self.todo_hold_seconds:
                await asyncio.sleep(self.todo_hold_seconds)
            if self.todo_status not in (200, 201):
                return httpx.Response(self.todo_status, json={"detail": "x"})
            data = json.loads(body)
            self.todo_submissions.append({"headers": dict(request.headers), "json": data})
            created = data["submission_id"] not in self.todo_cards
            if created:
                self.todo_cards[data["submission_id"]] = 100 + len(self.todo_cards)
                self.todo_departments[data["submission_id"]] = data.get("suggested_department", {}).get("path", "")
            if self.todo_lose_reply:
                raise httpx.ReadTimeout("reply lost")
            return httpx.Response(201 if created else 200, json={
                "created": created, "cardId": self.todo_cards[data["submission_id"]], "boardId": 5, "boardTitle": "開發紀錄",
                "suggestedDepartment": self.todo_departments[data["submission_id"]]})
        if path == "/internal/assistant/status":
            if request.headers.get("x-internal-api-key") != "todo-intake-key-0123456789":
                return httpx.Response(401, json={"detail": "unauthorized"})
            return httpx.Response(200, json=self.todo_check)
        if path == "/v2/tasks":
            if self.gateway_list_error:
                raise self.gateway_list_error
            return httpx.Response(self.gateway_list_status, json={"tasks": self.gateway_tasks})
        if path == "/v1/me/collections":
            return httpx.Response(self.collections_status, json={"collections": self.collections})
        if path == "/api/system-directory":
            if self.system_directory_status != 200:
                return httpx.Response(self.system_directory_status, json={"detail": "x"})
            return httpx.Response(200, json={"systems": self.system_directory})
        if path.startswith("/v1/me/collections/") and path.endswith("/documents"):
            collection_id = path[len("/v1/me/collections/"):-len("/documents")]
            if self.doc_list_status != 200:
                return httpx.Response(self.doc_list_status, json={"detail": "x"})
            params = request.url.params
            items = list(self.doc_lists.get(collection_id, []))
            refs = params.get_list("ref")
            if refs:
                items = [i for i in items if i["external_ref"] in refs]
            if params.get("q"):
                items = [i for i in items if params["q"].lower() in i["title"].lower()]
            return httpx.Response(200, json={"documents": items[: int(params.get("limit", 500))], "truncated": False})
        if path.startswith("/v2/tasks/"):
            if path.endswith("/cancel"):
                return httpx.Response(200, json={"status": "ok"})
            if self.queue_states is None:
                return httpx.Response(404, json={"detail": "找不到指定任務"})
            polls = len([r for r in self.requests if r["path"] == path and r["method"] == "GET"])
            return httpx.Response(200, json={"status": self.queue_states[min(polls, len(self.queue_states)) - 1]})
        if path == "/api/departments":
            return httpx.Response(self.departments_status, json={"departments": self.departments})
        if path == "/api/session-marker":
            return httpx.Response(self.iam_status, json={"marker": "m1"})
        if path == "/api/user-assertion":
            return httpx.Response(self.iam_status, json={"assertion": "ASSERT-1"})
        if path == "/oauth/token":
            return httpx.Response(200, json={"access_token": "tok"})
        if path == "/userinfo":
            return httpx.Response(200, json=self.userinfo)
        if path == "/v1/me/suggestions":
            if self.suggestions_error:
                raise self.suggestions_error
            data = json.loads(body)
            items = list(self.suggestions)
            if data.get("docs"):
                wanted = {(d["collection_id"], d["external_ref"]) for d in data["docs"]}
                items = [i for i in items if (i["collection_id"], i["external_ref"]) in wanted]
            if data.get("q"):
                items = [i for i in items if data["q"] in i["question"]]
            return httpx.Response(self.suggestions_status, json={"suggestions": items[: int(data.get("limit", 30))]})
        if path.startswith("/v1/me/collections/") and "/documents/" in path:
            head, _, ref = path[len("/v1/me/collections/"):].partition("/documents/")
            document = self.documents.get((head, ref))
            if self.document_status != 200:
                return httpx.Response(self.document_status, json={"detail": "x"})
            if document is None:
                return httpx.Response(404, json={"detail": "document not found"})
            return httpx.Response(200, json={"collection_id": head, "external_ref": ref, "collection_key": "出差規定", **document})
        if path == "/v1/me/query":
            if self.raise_on_rag:
                raise self.raise_on_rag
            if self.rag_by_query:
                query_text = json.loads(body).get("query_text")
                if query_text in self.rag_by_query:
                    return httpx.Response(self.rag_status, json=self.rag_by_query[query_text])
            return httpx.Response(self.rag_status, json=self.rag_json)
        if path == "/v2/chat/completions":
            payload = json.loads(body)
            if self.llm_hold_seconds:
                await asyncio.sleep(self.llm_hold_seconds)
            if self.llm_status != 200:
                return httpx.Response(self.llm_status, json={"detail": "x"})
            if not payload.get("stream"):
                return httpx.Response(200, json={"choices": [{"message": {"content": self.rewrite_text}}]})
            lines = []
            for kind, text in self.llm_chunks:
                delta = {self.reasoning_field: text} if kind == "reasoning" else {"content": text}
                lines.append("data: " + json.dumps({"choices": [{"delta": delta}]}, ensure_ascii=False))
            lines.append("data: [DONE]")
            content = ("\n\n".join(lines) + "\n\n").encode()
            if self.stall_after_headers:
                stall = self.stall_after_headers

                async def slow_body():
                    await asyncio.sleep(stall)
                    yield content
                return httpx.Response(200, content=slow_body(), headers={"content-type": "text/event-stream"})
            return httpx.Response(200, content=content, headers={"content-type": "text/event-stream"})
        return httpx.Response(404)

    def calls(self, path: str) -> list[dict]:
        return [r for r in self.requests if r["path"] == path]

    def llm_payloads(self) -> list[dict]:
        return [json.loads(r["body"]) for r in self.calls("/v2/chat/completions")]


@pytest.fixture(autouse=True)
def fresh_limiter(monkeypatch):
    """算力保護的狀態（誰正在回答、深入思考的排隊）放在行程內，每個測試都從乾淨的開始；
    其他測試不該被排隊打擾，所以深入思考的同時上限預設放寬，S4 的測試自己再改小。"""
    limiter.reset()
    for name, value in {"deep_max_concurrent": 50, "queue_max_waiting": 0, "queue_max_wait_seconds": 0}.items():
        monkeypatch.setattr(config, name, value)
    yield
    limiter.reset()


@pytest.fixture
def fake_network(monkeypatch):
    f = Fake()
    transport = httpx.MockTransport(f.handler)
    for module in (rag_client, llm_client, auth_routes, todo_client):
        monkeypatch.setattr(module, "TRANSPORT", transport)
    iam_directory.reset_cache()  # 系統與角色清單有 5 分鐘快取，每個測試要重新問
    values = {
        "gateway_secret": "test-secret", "iam_internal_url": "http://iam", "oauth_client_secret": "iam-secret",
        "rag_url": "http://rag", "rag_system_key": "rag-key", "rag_min_score": None,
        "llm_url": "http://gw", "llm_api_key": "sk-test", "llm_model": "model-a", "llm_rewrite_model": "",
        "general_knowledge_enabled": True, "deep_enabled": True, "max_history_turns": 6,
        # 排隊的測試要在零點幾秒內看到等待回報，所以輪詢間隔設很短；其他設定維持正式的預設。
        "llm_poll_seconds": 0.05, "llm_timeout_seconds": 120.0, "llm_queue_max_wait_seconds": 1800.0,
        "todo_url": "http://todo", "todo_intake_key": "todo-intake-key-0123456789",
    }
    for name, value in values.items():
        monkeypatch.setattr(config, name, value)
    return f


@pytest.fixture
def fake(fake_network, monkeypatch):
    """S1 單元測試維持不需要資料庫；S3 測試改用 fake_network + 真 Postgres。"""
    monkeypatch.setattr(conversation_store, "create_conversation", lambda _user, _question: "00000000-0000-0000-0000-000000000001")
    monkeypatch.setattr(conversation_store, "history_for_answer", lambda _conversation, _user: [])
    monkeypatch.setattr(conversation_store, "append_user_message", lambda _conversation, _user, _question: True)
    monkeypatch.setattr(conversation_store, "save_assistant_result", lambda *args, **kwargs: True)
    monkeypatch.setattr(conversation_store, "save_audit", lambda *args, **kwargs: None)
    return fake_network


def session_cookie(roles=("assistant:user",), sub="u-1") -> dict:
    value = sign_data({"subject_id": sub, "username": "amy", "displayName": "小美", "roles": list(roles), "exp": int(time.time()) + 600})
    return {SESSION_COOKIE_NAME: value}
