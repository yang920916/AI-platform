import hashlib
import importlib
import sys
from pathlib import Path

import psycopg2
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = ROOT / "rag-system" / "migrations"
TEST_SCHEMA = "rag_system_test"

sys.path.insert(0, str(ROOT / "rag-system"))


def _load_root_env() -> dict:
    """Reads enterprise-ai-platform/.env (KEY=VALUE lines) to find POSTGRES_ADMIN_PASSWORD --
    the same superuser both the shared migrate service and rag-migrate use."""
    env_path = ROOT / ".env"
    values = {}
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, _, value = stripped.partition("=")
            values[key.strip()] = value.strip()
    return values


def _admin_database_url() -> str:
    password = _load_root_env().get("POSTGRES_ADMIN_PASSWORD", "")
    if not password:
        pytest.skip("POSTGRES_ADMIN_PASSWORD not set in root .env; skipping DB-backed tests")
    return f"postgresql://app_admin:{password}@127.0.0.1:5432/platform"


def _rag_system_test_ddl() -> str:
    """Concatenates every migration file (in the same lexicographic order
    rag-system/scripts/migrate.sh applies them -- 0001, 0002, ...), textually
    rewriting "rag_system." -> f"{TEST_SCHEMA}." in each so schema changes
    added by later migrations (e.g. 0002_write_mode.sql's ALTER TABLE) show
    up in the test schema too, not just whatever 0001 had at the time this
    fixture was first written.

    Only the first file (0001_init.sql) is sliced from its first CREATE
    TABLE onward, skipping its CREATE SCHEMA/CREATE ROLE/GRANT preamble --
    irrelevant to a plain test schema, and CREATE ROLE would collide across
    parallel test runs since roles are cluster-global, not schema-local.
    Later migrations are pure ALTER/UPDATE/COMMENT statements with no such
    preamble, so they're included in full."""
    parts = []
    for index, path in enumerate(sorted(MIGRATIONS_DIR.glob("*.sql"))):
        text = path.read_text(encoding="utf-8")
        if index == 0:
            text = text[text.index("CREATE TABLE"):]
        parts.append(text.replace("rag_system.", f"{TEST_SCHEMA}."))
    return "\n".join(parts)


def _setup_test_schema(url: str) -> None:
    conn = psycopg2.connect(url)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(f"DROP SCHEMA IF EXISTS {TEST_SCHEMA} CASCADE")
            cur.execute(f"CREATE SCHEMA {TEST_SCHEMA}")
            cur.execute(_rag_system_test_ddl())
    finally:
        conn.close()


def _teardown_test_schema(url: str) -> None:
    conn = psycopg2.connect(url)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(f"DROP SCHEMA IF EXISTS {TEST_SCHEMA} CASCADE")
    finally:
        conn.close()


class FakeEmbeddingClient:
    """embed(text) returns a hash-derived 4-float vector (identical text ->
    identical vector, different text -> different vector, no real Ollama
    needed) and increments self.call_count every invocation -- this counter
    is what the dedup tests assert on directly."""

    def __init__(self):
        self.call_count = 0

    def embed(self, text: str) -> list[float]:
        self.call_count += 1
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        return [b / 255.0 for b in digest[:4]]


class FakeSuggestClient:
    """建議問題用的假 AI：reply 是固定字串或 (system, user) -> 字串；fail=True 時像運算中心沒回應。
    calls 記下每次收到的 user 內容，測試用來確認「沒改的文件沒有被重做」。"""

    def __init__(self):
        self.calls: list[str] = []
        self.reply = '{"questions": []}'
        self.fail = False

    def complete(self, system: str, user: str) -> str:
        import backend.suggest_client as suggest_client_module

        self.calls.append(user)
        if self.fail:
            raise suggest_client_module.SuggestUnavailable("down")
        return self.reply(system, user) if callable(self.reply) else self.reply


@pytest.fixture
def rag_db(monkeypatch):
    url = _admin_database_url()
    _setup_test_schema(url)
    monkeypatch.setenv("DB_HOST", "127.0.0.1")
    monkeypatch.setenv("DB_PORT", "5432")
    monkeypatch.setenv("DB_NAME", "platform")
    monkeypatch.setenv("DB_USER", "app_admin")
    monkeypatch.setenv("DB_PASSWORD", _load_root_env().get("POSTGRES_ADMIN_PASSWORD", ""))
    monkeypatch.setenv("RAG_DB_SCHEMA", TEST_SCHEMA)
    monkeypatch.setenv("RAG_MEETING_SYSTEM_KEY", "test-meeting-key")
    monkeypatch.setenv("RAG_PII_SYSTEM_KEY", "test-pii-key")
    monkeypatch.setenv("RAG_TODO_SYSTEM_KEY", "test-todo-key")
    monkeypatch.setenv("RAG_EMBEDDING_DIM", "4")  # small fixed dim for fast tests
    # 建議問題的 AI 連線：只要三項填了 suggest_ready 就成立；真正的呼叫在 app_client 被換成 FakeSuggestClient
    monkeypatch.setenv("RAG_SUGGEST_LLM_URL", "http://llm.test")
    monkeypatch.setenv("RAG_SUGGEST_LLM_API_KEY", "test-llm-key")
    monkeypatch.setenv("RAG_SUGGEST_MODEL", "test-model")
    monkeypatch.setenv("RAG_SUGGEST_MIN_DOC_CHARS", "10")

    import backend.config
    import backend.database

    importlib.reload(backend.config)
    importlib.reload(backend.database)
    try:
        yield backend.database
    finally:
        backend.database.close_db_pool()
        _teardown_test_schema(url)


@pytest.fixture
def app_client(rag_db, monkeypatch):
    """Reloads every backend module that captured config/database/
    embedding_client at import time (order matters: config -> database ->
    embedding_client -> auth -> snapshot_service -> query_service ->
    routes_* -> main), monkeypatches the embedding client in both service
    modules to a shared FakeEmbeddingClient instance, and returns a small
    holder object exposing `.client` (TestClient) and `.fake_embedding`."""
    import backend.auth as auth
    import backend.auth_routes as auth_routes
    import backend.collections_repo as collections_repo
    import backend.config as config
    import backend.embedding_cache_repo as embedding_cache_repo
    import backend.embedding_client as embedding_client_module
    import backend.errors as errors
    import backend.hashing as hashing
    import backend.iam_directory_client as iam_directory_client
    import backend.index_worker as index_worker
    import backend.native_write_service as native_write_service
    import backend.main as main
    import backend.permissions as permissions
    import backend.query_service as query_service
    import backend.routes_admin as routes_admin
    import backend.routes_health as routes_health
    import backend.routes_me as routes_me
    import backend.routes_query as routes_query
    import backend.routes_snapshots as routes_snapshots
    import backend.schemas as schemas
    import backend.session_auth as session_auth
    import backend.snapshot_service as snapshot_service
    import backend.suggest_client as suggest_client_module
    import backend.suggestions as suggestions
    import backend.suggestions_repo as suggestions_repo
    import backend.user_assertion_auth as user_assertion_auth
    import backend.write_proxy_client as write_proxy_client

    importlib.reload(config)
    importlib.reload(hashing)
    importlib.reload(errors)
    importlib.reload(schemas)
    importlib.reload(permissions)
    importlib.reload(embedding_cache_repo)
    importlib.reload(collections_repo)
    importlib.reload(embedding_client_module)
    importlib.reload(auth)
    # session_auth／auth_routes／write_proxy_client／iam_directory_client 都用
    # `from .config import config` 綁定名稱，沒有跟著重新載入的話，這裡就會
    # 停在舊的 Settings 實例（跟上面 config.gateway_secret／
    # write_proxy_targets 這類讀取新環境變數的值兜不起來）——比照這個
    # fixture 本來就有的「重新載入每一個在匯入當下就綁定 config 的模組」
    # 原則，新模組一樣要補進來，不是只有既有模組才需要。
    importlib.reload(session_auth)
    importlib.reload(auth_routes)
    importlib.reload(write_proxy_client)
    importlib.reload(iam_directory_client)
    importlib.reload(user_assertion_auth)

    fake_embedding = FakeEmbeddingClient()
    monkeypatch.setattr(embedding_client_module, "embedding_client", fake_embedding)

    importlib.reload(snapshot_service)
    importlib.reload(query_service)
    importlib.reload(index_worker)
    importlib.reload(native_write_service)
    monkeypatch.setattr(snapshot_service, "embedding_client", fake_embedding)
    monkeypatch.setattr(query_service, "embedding_client", fake_embedding)

    importlib.reload(suggest_client_module)
    importlib.reload(suggestions_repo)
    importlib.reload(suggestions)
    fake_llm = FakeSuggestClient()
    monkeypatch.setattr(suggest_client_module, "suggest_client", fake_llm)

    importlib.reload(routes_snapshots)
    importlib.reload(routes_query)
    importlib.reload(routes_health)
    importlib.reload(routes_admin)
    importlib.reload(routes_me)
    importlib.reload(main)

    holder = type("AppClientHolder", (), {})()
    holder.client = TestClient(main.app)
    holder.fake_embedding = fake_embedding
    holder.index_worker = index_worker
    holder.snapshot_service = snapshot_service
    holder.query_service = query_service
    holder.suggestions = suggestions
    holder.suggestions_repo = suggestions_repo
    holder.fake_llm = fake_llm
    holder.system_key_header = lambda system: {
        "meeting-system": "test-meeting-key",
        "pii-system": "test-pii-key",
        "todo": "test-todo-key",
        "assistant": "test-assistant-key",
    }[system]
    return holder
