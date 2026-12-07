import contextlib
import sys
import threading
import time

import psycopg2
import psycopg2.extras
import psycopg2.pool

from .config import config

_POOL: psycopg2.pool.ThreadedConnectionPool | None = None
_POOL_LOCK = threading.Lock()


def _connect_kwargs() -> dict:
    return {
        "host": config.db_host,
        "port": config.db_port,
        "dbname": config.db_name,
        "user": config.db_user,
        "password": config.db_password,
        "application_name": "token-tracker",
        # 只在自己的 schema 裡找資料表；單次查詢有時間上限。
        "options": f"-c search_path={config.db_schema},public -c statement_timeout={config.statement_timeout_ms}",
        "connect_timeout": 5,
    }


def _create_pool() -> psycopg2.pool.ThreadedConnectionPool:
    last_error: Exception | None = None
    for attempt in range(1, config.db_connect_max_attempts + 1):
        try:
            return psycopg2.pool.ThreadedConnectionPool(1, config.pool_max, **_connect_kwargs())
        except psycopg2.OperationalError as exc:
            last_error = exc
            print(f"[token-tracker] 連不上資料庫（第 {attempt} 次）：{str(exc).strip()}", file=sys.stderr, flush=True)
            time.sleep(config.db_connect_retry_seconds)
    raise RuntimeError("無法連線到資料庫") from last_error


def get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    global _POOL
    if _POOL is None:
        with _POOL_LOCK:
            if _POOL is None:
                _POOL = _create_pool()
    return _POOL


def close_db_pool() -> None:
    global _POOL
    with _POOL_LOCK:
        if _POOL is not None:
            _POOL.closeall()
            _POOL = None


@contextlib.contextmanager
def transaction():
    """取一條連線，成功就 commit，出錯就 rollback。呼叫端在區塊內用 cursor(conn) 查詢。"""
    pool = get_pool()
    conn = pool.getconn()
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)


def cursor(conn):
    return conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)


def fetch_all(sql: str, params=None) -> list[dict]:
    with transaction() as conn, cursor(conn) as cur:
        cur.execute(sql, params)
        return [dict(row) for row in cur.fetchall()]


def fetch_one(sql: str, params=None) -> dict | None:
    rows = fetch_all(sql, params)
    return rows[0] if rows else None
