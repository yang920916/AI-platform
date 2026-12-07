import contextlib
import logging
import threading
import time

import psycopg2
import psycopg2.extras
import psycopg2.pool

from .config import config

log = logging.getLogger("assistant.database")
_POOL: psycopg2.pool.ThreadedConnectionPool | None = None
_POOL_LOCK = threading.Lock()


def _connect_kwargs() -> dict:
    return {
        "host": config.db_host,
        "port": config.db_port,
        "dbname": config.db_name,
        "user": config.db_user,
        "password": config.db_password,
        "application_name": "assistant",
        "options": f"-c search_path={config.db_schema},public -c statement_timeout={config.statement_timeout_ms}",
        "connect_timeout": 5,
    }


def _create_pool() -> psycopg2.pool.ThreadedConnectionPool:
    last_error: Exception | None = None
    for attempt in range(1, config.db_connect_max_attempts + 1):
        try:
            return psycopg2.pool.ThreadedConnectionPool(1, config.db_pool_max, **_connect_kwargs())
        except psycopg2.OperationalError as exc:
            last_error = exc
            # 只記連線狀態，不記任何問題、回答或出處內容。
            log.warning("database unavailable (attempt %s/%s)", attempt, config.db_connect_max_attempts)
            time.sleep(config.db_connect_retry_seconds)
    raise RuntimeError("無法連線到助理資料庫") from last_error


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
