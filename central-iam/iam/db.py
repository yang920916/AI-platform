import psycopg2
import psycopg2.errors
import psycopg2.extras
import psycopg2.pool
import psycopg2.sql
import json
import os
import secrets
import threading
import time
from contextlib import contextmanager
from iam.config import DATABASE_URL, DB_CONNECT_MAX_ATTEMPTS, DB_CONNECT_RETRY_SECONDS, DB_SCHEMA, IAM_CLIENT_ID
from iam.security import hash_password, utc_now


def database_connect_kwargs():
    """Prefer split parameters so special characters in passwords stay valid."""
    if os.getenv("DB_PASSWORD"):
        return {
            "host": os.getenv("DB_HOST", "127.0.0.1"),
            "port": int(os.getenv("DB_PORT", "5432")),
            "dbname": os.getenv("DB_NAME", "platform"),
            "user": os.getenv("DB_USER", "central_iam_svc"),
            "password": os.environ["DB_PASSWORD"],
        }
    return {"dsn": DATABASE_URL}


class PGConnection:
    """讓 psycopg2 連線可以比照 sqlite3.Connection 的 conn.execute(...) 用法，
    這樣既有程式碼裡的呼叫點（conn.execute("...", (...)).fetchone() 等）
    幾乎不需要改寫，只需要把 SQLite 專屬語法個別翻譯過去。"""

    def __init__(self, raw_conn):
        self._conn = raw_conn

    def execute(self, sql: str, params=None):
        cursor = self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute(sql.replace("?", "%s"), params or ())
        return cursor

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()


_PG_POOL = None
_PG_POOL_LOCK = threading.Lock()


def get_pg_pool():
    """Lazily create the pool so importing the module does not require a live DB."""
    global _PG_POOL
    if _PG_POOL is not None:
        return _PG_POOL
    with _PG_POOL_LOCK:
        if _PG_POOL is not None:
            return _PG_POOL
        last_error = None
        for attempt in range(1, DB_CONNECT_MAX_ATTEMPTS + 1):
            try:
                _PG_POOL = psycopg2.pool.ThreadedConnectionPool(
                    1, 10, **database_connect_kwargs()
                )
                return _PG_POOL
            except psycopg2.OperationalError as exc:
                last_error = exc
                if attempt < DB_CONNECT_MAX_ATTEMPTS:
                    time.sleep(DB_CONNECT_RETRY_SECONDS)
        raise RuntimeError(
            f"PostgreSQL connection failed after {DB_CONNECT_MAX_ATTEMPTS} attempts"
        ) from last_error


def close_db_pool():
    global _PG_POOL
    with _PG_POOL_LOCK:
        if _PG_POOL is not None:
            _PG_POOL.closeall()
            _PG_POOL = None


@contextmanager
def db():
    pool = get_pg_pool()
    raw_conn = pool.getconn()
    conn = PGConnection(raw_conn)
    try:
        with raw_conn.cursor() as cursor:
            cursor.execute(
                psycopg2.sql.SQL("SET search_path TO {}").format(psycopg2.sql.Identifier(DB_SCHEMA))
            )
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(raw_conn)


def init_db():
    # 資料表結構由 database/migrations/0001_init.sql 負責（在 Postgres 上
    # 執行過一次），這裡只需要確保中央平台自己也註冊成一個 client，
    # 讓 iam:super_admin / iam:admin 這類平台管理角色可以套用既有的
    # user_roles(user_id, client_id, role) 模型。這個 client 不會真的走
    # OAuth 登入流程。
    with db() as conn:
        now = utc_now()
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
        conn.execute("DELETE FROM authorization_codes WHERE expires_at <= ?", (now,))
        conn.execute("DELETE FROM password_reset_tokens WHERE expires_at <= ?", (now,))
        conn.execute(
            "INSERT INTO clients(client_id,client_secret_hash,name,redirect_uris,created_at) "
            "VALUES(?,?,?,?,?) ON CONFLICT (client_id) DO NOTHING",
            (IAM_CLIENT_ID, hash_password(secrets.token_urlsafe(32)), "中央平台管理", json.dumps([]), utc_now()),
        )
