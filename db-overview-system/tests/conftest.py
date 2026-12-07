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

ROOT = Path(__file__).resolve().parents[2]
SYSTEM_DIR = ROOT / "db-overview-system"
BOOTSTRAP_ROLES_SQL = SYSTEM_DIR / "sql" / "bootstrap_roles.sql"
VIEW_LOG_MIGRATION = SYSTEM_DIR / "migrations" / "0001_view_log.sql"
SNAPSHOT_MIGRATION = SYSTEM_DIR / "migrations" / "0002_daily_stats_and_changes.sql"
FILES_MIGRATION = SYSTEM_DIR / "migrations" / "0003_file_data_stats.sql"

sys.path.insert(0, str(SYSTEM_DIR))

from backend import database, grants, snapshots, visibility  # noqa: E402
from backend.config import config  # noqa: E402
from backend.main import app  # noqa: E402
from backend.session_auth import SESSION_COOKIE_NAME, sign_data  # noqa: E402

VIEWER_ROLE = "dbo_fixture_viewer"
VIEWER_PASSWORD = "viewer-test-only"
LOG_ROLE = "dbo_fixture_logger"
LOG_PASSWORD = "logger-test-only"
LOG_SCHEMA = "dbo_fixture_log"
SECRET_VALUE = "hash-should-never-leak"


def _root_env() -> dict:
    values = {}
    env_path = ROOT / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, _, value = stripped.partition("=")
            values[key.strip()] = value.strip()
    return values


def admin_connect_kwargs() -> dict:
    """Connection to the Postgres used by the tests (the compose one by default;
    DB_OVERVIEW_TEST_HOST／_PORT／_PASSWORD point it at any other, e.g. a temporary
    postgres:16 that already has the real migrations applied)."""
    return {
        "host": os.getenv("DB_OVERVIEW_TEST_HOST", "127.0.0.1"),
        "port": int(os.getenv("DB_OVERVIEW_TEST_PORT", "5432")),
        "dbname": os.getenv("DB_OVERVIEW_TEST_DB", "platform"),
        "user": os.getenv("DB_OVERVIEW_TEST_USER", "app_admin"),
        "password": os.getenv("DB_OVERVIEW_TEST_PASSWORD") or _root_env().get("POSTGRES_ADMIN_PASSWORD", ""),
    }


FIXTURE_SQL = f"""
DROP SCHEMA IF EXISTS dbo_fixture_shop CASCADE;
DROP SCHEMA IF EXISTS dbo_fixture_secret CASCADE;
DROP SCHEMA IF EXISTS dbo_fixture_data CASCADE;
DROP SCHEMA IF EXISTS dbo_fixture_hidden_test CASCADE;
DROP TABLE IF EXISTS public.dbo_fixture_other;

CREATE TABLE public.dbo_fixture_other (id integer, secret_note text);
INSERT INTO public.dbo_fixture_other VALUES (1, '{SECRET_VALUE}');

CREATE SCHEMA dbo_fixture_shop;
COMMENT ON SCHEMA dbo_fixture_shop IS '測試用子系統';
CREATE TABLE dbo_fixture_shop.customers (
    id serial PRIMARY KEY, name text NOT NULL, email text);
COMMENT ON TABLE dbo_fixture_shop.customers IS '客戶';
COMMENT ON COLUMN dbo_fixture_shop.customers.email IS '聯絡信箱';
CREATE TABLE dbo_fixture_shop.orders (
    id serial PRIMARY KEY,
    customer_id integer NOT NULL REFERENCES dbo_fixture_shop.customers(id),
    placed_at timestamptz);
CREATE TABLE dbo_fixture_shop.order_items (
    order_id integer NOT NULL REFERENCES dbo_fixture_shop.orders(id),
    line_no integer NOT NULL,
    sku text,
    PRIMARY KEY (order_id, line_no));
CREATE TABLE dbo_fixture_shop.lonely_notes (id integer PRIMARY KEY, body text);
INSERT INTO dbo_fixture_shop.customers (name) SELECT 'c' || g FROM generate_series(1, 50) g;
INSERT INTO dbo_fixture_shop.orders (customer_id) SELECT g FROM generate_series(1, 20) g;
INSERT INTO dbo_fixture_shop.order_items (order_id, line_no, sku) SELECT g, 1, 'sku' || g FROM generate_series(1, 20) g;
ANALYZE dbo_fixture_shop.customers;
ANALYZE dbo_fixture_shop.orders;
ANALYZE dbo_fixture_shop.order_items;

CREATE SCHEMA dbo_fixture_secret;
CREATE TABLE dbo_fixture_secret.accounts (
    id serial PRIMARY KEY, username text, password_hash text);
INSERT INTO dbo_fixture_secret.accounts (username, password_hash) VALUES ('alice', '{SECRET_VALUE}');
ANALYZE dbo_fixture_secret.accounts;

CREATE SCHEMA dbo_fixture_data;
CREATE TABLE dbo_fixture_data.people (
    id serial PRIMARY KEY, name text NOT NULL, city text, email text, score integer);
INSERT INTO dbo_fixture_data.people (name, city, email, score)
    SELECT 'person' || lpad(g::text, 3, '0'),
           CASE WHEN g % 2 = 0 THEN 'Taipei' ELSE 'Tainan' END,
           'p' || g || '@example.com', g
      FROM generate_series(1, 120) g;
INSERT INTO dbo_fixture_data.people (name, city) VALUES ('100%_done', 'x'), ('plain', 'y');
CREATE TABLE dbo_fixture_data.sessions_like (
    token_hash text PRIMARY KEY, username text, created_at timestamptz DEFAULT now());
INSERT INTO dbo_fixture_data.sessions_like (token_hash, username)
    SELECT '{SECRET_VALUE}-' || g, 'user' || g FROM generate_series(1, 5) g;
CREATE TABLE dbo_fixture_data.blobs (
    id integer PRIMARY KEY, payload bytea, notes text, meta jsonb, tags text[]);
INSERT INTO dbo_fixture_data.blobs VALUES
    (1, '\\xdeadbeef', repeat('x', 500), '{{"a": 1}}', ARRAY['t1', 't2']),
    (2, NULL, NULL, NULL, NULL);
CREATE TABLE dbo_fixture_data.all_masked (password_hash text, api_secret text);
INSERT INTO dbo_fixture_data.all_masked VALUES ('{SECRET_VALUE}', '{SECRET_VALUE}');
CREATE TABLE dbo_fixture_data.no_pk (a text, b text);
INSERT INTO dbo_fixture_data.no_pk VALUES ('x', 'y'), ('u', 'v');
ANALYZE dbo_fixture_data.people;
ANALYZE dbo_fixture_data.sessions_like;
ANALYZE dbo_fixture_data.blobs;

CREATE SCHEMA dbo_fixture_hidden_test;
CREATE TABLE dbo_fixture_hidden_test.scratch (id integer);
"""


def _drop_role(cur, role: str) -> None:
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
    if cur.fetchone():
        cur.execute(f'DROP OWNED BY "{role}"')
        cur.execute(f'DROP ROLE "{role}"')


def _drop_fixture_objects(cur) -> None:
    cur.execute(
        f'DROP SCHEMA IF EXISTS dbo_fixture_shop, dbo_fixture_secret, dbo_fixture_data, '
        f'dbo_fixture_hidden_test, "{LOG_SCHEMA}" CASCADE'
    )
    cur.execute("DROP TABLE IF EXISTS public.dbo_fixture_other")
    _drop_role(cur, VIEWER_ROLE)
    _drop_role(cur, LOG_ROLE)


def run_template(cur, path: Path, **replacements) -> None:
    """用真正的 migration 檔，只替換占位字串（正式環境由 scripts/migrate.sh 換成實際名稱）。"""
    statements = path.read_text(encoding="utf-8")
    for token, value in replacements.items():
        statements = statements.replace(f"__{token}__", value)
    cur.execute(statements)


@pytest.fixture(scope="session")
def fixture_schemas():
    conn = psycopg2.connect(**admin_connect_kwargs())
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            _drop_fixture_objects(cur)
            cur.execute(FIXTURE_SQL)
            # 跟正式環境同一份：先建兩組帳號（sql/bootstrap_roles.sql，密碼走 session 設定），
            # 再依序套用 migrations/（檢視紀錄、每日統計與結構異動、檔案型資料統計）。
            cur.execute(
                "SELECT set_config('db_overview.viewer_role', %s, false), set_config('db_overview.viewer_password', %s, false), "
                "set_config('db_overview.log_role', %s, false), set_config('db_overview.log_password', %s, false)",
                (VIEWER_ROLE, VIEWER_PASSWORD, LOG_ROLE, LOG_PASSWORD),
            )
            cur.execute(BOOTSTRAP_ROLES_SQL.read_text(encoding="utf-8"))
            run_template(cur, VIEW_LOG_MIGRATION, SCHEMA=LOG_SCHEMA, LOG_ROLE=LOG_ROLE)
            run_template(cur, SNAPSHOT_MIGRATION, SCHEMA=LOG_SCHEMA, LOG_ROLE=LOG_ROLE)
            run_template(cur, FILES_MIGRATION, SCHEMA=LOG_SCHEMA, LOG_ROLE=LOG_ROLE)
        grants.sync(conn, VIEWER_ROLE, visibility.hidden_patterns_from_env())
        yield conn
    finally:
        with conn.cursor() as cur:
            _drop_fixture_objects(cur)
        conn.close()


def _use_db_user(monkeypatch, user: str, password: str) -> None:
    admin = admin_connect_kwargs()
    monkeypatch.setattr(config, "db_host", admin["host"])
    monkeypatch.setattr(config, "db_port", admin["port"])
    monkeypatch.setattr(config, "db_name", admin["dbname"])
    monkeypatch.setattr(config, "db_user", user)
    monkeypatch.setattr(config, "db_password", password)
    monkeypatch.setattr(config, "log_db_user", LOG_ROLE)
    monkeypatch.setattr(config, "log_db_password", LOG_PASSWORD)
    monkeypatch.setattr(config, "log_schema", LOG_SCHEMA)
    database.close_db_pool()


@pytest.fixture
def as_admin_db(fixture_schemas, monkeypatch):
    admin = admin_connect_kwargs()
    _use_db_user(monkeypatch, admin["user"], admin["password"])
    yield
    database.close_db_pool()


@pytest.fixture
def as_viewer_db(fixture_schemas, monkeypatch):
    _use_db_user(monkeypatch, VIEWER_ROLE, VIEWER_PASSWORD)
    yield
    database.close_db_pool()


@pytest.fixture(autouse=True)
def _session_secret(monkeypatch):
    monkeypatch.setattr(config, "gateway_secret", "test-gateway-secret")


@pytest.fixture
def client(as_admin_db):
    return TestClient(app, follow_redirects=False)


@pytest.fixture
def viewer_client(as_viewer_db):
    """跟正式環境一樣：用唯讀帳號連線，另用紀錄帳號寫檢視紀錄。"""
    return TestClient(app, follow_redirects=False)


@pytest.fixture
def log_rows(fixture_schemas):
    """用管理帳號直接讀檢視紀錄表，驗證總覽真的有寫進去。"""

    def read(where: str = "", params=()):
        with fixture_schemas.cursor() as cur:
            cur.execute(
                f'SELECT username, display_name, schema_name, table_name, page, page_size, sort_column, '
                f'sort_desc, filter_column, filter_text FROM "{LOG_SCHEMA}".view_log {where} ORDER BY id',
                params,
            )
            names = [d[0] for d in cur.description]
            return [dict(zip(names, row)) for row in cur.fetchall()]

    return read


# ---- 每日統計與結構異動紀錄（第三期）：四張只能新增的表，測試之間要清乾淨 ----

RECORD_TABLES = ("file_stats", "file_runs", "schema_changes", "structure_snapshots", "table_stats", "snapshot_runs")  # 子表在前、父表在後


def _wipe_records(conn) -> None:
    """紀錄在資料庫層不能刪（觸發器），所以測試之間用擁有者帳號暫時停用觸發器清掉。"""
    with conn.cursor() as cur:
        for name in RECORD_TABLES:
            cur.execute(f'ALTER TABLE "{LOG_SCHEMA}".{name} DISABLE TRIGGER USER')
        for name in RECORD_TABLES:
            cur.execute(f'DELETE FROM "{LOG_SCHEMA}".{name}')
        for name in RECORD_TABLES:
            cur.execute(f'ALTER TABLE "{LOG_SCHEMA}".{name} ENABLE TRIGGER USER')


@pytest.fixture
def clean_records(fixture_schemas):
    """乾淨的統計與異動紀錄；回傳管理帳號的連線（autocommit），測試可以直接查表、改結構。"""
    _wipe_records(fixture_schemas)
    snapshots.reset_status()
    yield fixture_schemas
    _wipe_records(fixture_schemas)
    snapshots.reset_status()


def query(conn, statement: str, params=()):
    """用管理帳號查一個結果集，每列是 dict。"""
    with conn.cursor() as cur:
        cur.execute(statement, params or None)  # 沒有參數時不做 % 格式化（LIKE 'x%' 才不會出錯）
        names = [d[0] for d in cur.description]
        return [dict(zip(names, row)) for row in cur.fetchall()]


def session_headers(iam_roles, *, expires_in: int = 3600, username: str = "tester", display_name: str = "測試者") -> dict:
    cookie = sign_data(
        {
            "subject_id": "u1",
            "username": username,
            "displayName": display_name,
            "iam_roles": iam_roles,
            "exp": int(time.time()) + expires_in,
        }
    )
    return {"Cookie": f"{SESSION_COOKIE_NAME}={cookie}"}


@pytest.fixture
def admin_headers():
    return session_headers(["iam:admin"])


class FakeIam:
    """A tiny HTTP server standing in for central-iam's /oauth/token and /userinfo,
    so the real httpx calls in auth_routes run unmodified."""

    def __init__(self):
        self.userinfo: dict = {}
        self.token_status = 200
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
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.path == "/oauth/token":
                    self._send(fake.token_status, {"access_token": "tok"} if fake.token_status == 200 else {})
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


# ---- 第二個資料庫：模擬 CRM（其他資料來源，結構模式） ----

CRM_DB = "dbo_fixture_crm"
CRM_RO_ROLE = "dbo_fixture_crm_ro"
CRM_RO_PASSWORD = "crm-ro-test-only"
CRM_SECRET = "crm-hash-should-never-leak"
SOURCE_ROLE_SQL = SYSTEM_DIR / "sql" / "source_structure_role.sql"

# 用真實 CRM 的資料表名稱（所以真正的群組設定會生效），再多一張沒登記的 zz_new_feature。
CRM_FIXTURE_SQL = f"""
CREATE TABLE users (
    id serial PRIMARY KEY, username text NOT NULL, password_hash text NOT NULL,
    created_by integer REFERENCES users(id));
CREATE TABLE user_roles (user_id integer REFERENCES users(id), role text);
CREATE TABLE customers (
    id serial PRIMARY KEY, name text NOT NULL, phone text, created_by integer REFERENCES users(id));
CREATE TABLE contacts (id serial PRIMARY KEY, customer_id integer REFERENCES customers(id), name text);
CREATE TABLE orders (
    id serial PRIMARY KEY, customer_id integer NOT NULL REFERENCES customers(id),
    created_by integer REFERENCES users(id));
CREATE TABLE order_items (id serial PRIMARY KEY, order_id integer REFERENCES orders(id), unit_price numeric);
CREATE TABLE quotes (id serial PRIMARY KEY, customer_id integer REFERENCES customers(id));
CREATE TABLE quote_items (id serial PRIMARY KEY, quote_id integer REFERENCES quotes(id), margin_snapshot numeric);
CREATE TABLE commissions (
    id serial PRIMARY KEY, order_id integer REFERENCES orders(id),
    user_id integer REFERENCES users(id), amount numeric);
CREATE TABLE zz_new_feature (id integer, note text);
CREATE TABLE schema_migrations (filename text PRIMARY KEY, checksum text, execution_mode text);

INSERT INTO users (username, password_hash) VALUES ('boss', '{CRM_SECRET}'), ('rep', '{CRM_SECRET}-2');
INSERT INTO customers (name, phone) SELECT 'customer' || g, '0912-' || g FROM generate_series(1, 30) g;
INSERT INTO orders (customer_id) SELECT g FROM generate_series(1, 10) g;
INSERT INTO order_items (order_id, unit_price) SELECT g, 1000 + g FROM generate_series(1, 10) g;
INSERT INTO commissions (order_id, user_id, amount) SELECT g, 1, 50 + g FROM generate_series(1, 5) g;
INSERT INTO zz_new_feature VALUES (1, 'secret-business-note');
INSERT INTO schema_migrations VALUES
    ('001_init.sql', 'aaa', 'sql'), ('067_overseas.sql', 'bbb', 'sql'), ('068_overseas_order_deliveries.sql', 'ccc', 'sql');
ANALYZE;
"""


def _drop_crm_database(conn) -> None:
    with conn.cursor() as cur:
        cur.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s", (CRM_DB,))
        cur.execute(f'DROP DATABASE IF EXISTS "{CRM_DB}"')
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (CRM_RO_ROLE,))
        if cur.fetchone():
            cur.execute(f'DROP ROLE "{CRM_RO_ROLE}"')


@pytest.fixture(scope="session")
def crm_database(fixture_schemas):
    """另一個獨立的資料庫，像 CRM 一樣：自己的資料庫、全部在 public schema，
    唯讀帳號用真正的 sql/source_structure_role.sql 建出來（結構模式）。"""
    admin = fixture_schemas  # 管理帳號、autocommit
    _drop_crm_database(admin)
    with admin.cursor() as cur:
        cur.execute(f'CREATE DATABASE "{CRM_DB}"')
    kwargs = dict(admin_connect_kwargs(), dbname=CRM_DB)
    crm = psycopg2.connect(**kwargs)
    crm.autocommit = True
    try:
        with crm.cursor() as cur:
            cur.execute(CRM_FIXTURE_SQL)
            cur.execute(
                "SELECT set_config('db_overview.viewer_role', %s, false), set_config('db_overview.viewer_password', %s, false)",
                (CRM_RO_ROLE, CRM_RO_PASSWORD),
            )
            cur.execute(SOURCE_ROLE_SQL.read_text(encoding="utf-8"))
    finally:
        crm.close()
    yield kwargs
    _drop_crm_database(admin)


def crm_source_settings(**overrides) -> dict:
    admin = admin_connect_kwargs()
    settings = {
        "label": "CRM", "host": admin["host"], "port": admin["port"], "dbname": CRM_DB,
        "user": CRM_RO_ROLE, "password": CRM_RO_PASSWORD,
    }
    settings.update(overrides)
    return settings


@pytest.fixture
def with_crm_source(crm_database, monkeypatch):
    monkeypatch.setattr(config, "extra_sources", {"crm": crm_source_settings()})
    monkeypatch.setattr(config, "source_retry_cooldown_seconds", 0.0)
    database.close_db_pool()
    yield
    database.close_db_pool()


@pytest.fixture
def crm_client(viewer_client, with_crm_source):
    """平台用唯讀帳號連線，另外加上 CRM 這個資料來源。"""
    return viewer_client
