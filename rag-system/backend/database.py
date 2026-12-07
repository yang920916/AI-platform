import time
import traceback
from contextlib import contextmanager

import psycopg2
import psycopg2.pool
import psycopg2.sql

from .config import config

_PG_POOL: psycopg2.pool.ThreadedConnectionPool | None = None


def _connect_kwargs() -> dict:
    return {
        "host": config.db_host,
        "port": config.db_port,
        "dbname": config.db_name,
        "user": config.db_user,
        "password": config.db_password,
    }


def get_pg_pool() -> psycopg2.pool.ThreadedConnectionPool:
    """Lazily create the pool and retry while PostgreSQL finishes starting
    (mirrors pii-system/backend/database.py's get_pg_pool)."""
    global _PG_POOL
    if _PG_POOL is not None:
        return _PG_POOL

    last_error: Exception | None = None
    for attempt in range(1, config.db_connect_max_attempts + 1):
        try:
            _PG_POOL = psycopg2.pool.ThreadedConnectionPool(1, 10, **_connect_kwargs())
            return _PG_POOL
        except psycopg2.OperationalError as exc:
            last_error = exc
            traceback.print_exc()
            time.sleep(config.db_connect_retry_seconds)
    raise RuntimeError(f"could not connect to PostgreSQL after {config.db_connect_max_attempts} attempts") from last_error


def close_db_pool() -> None:
    """Called from main.py's lifespan shutdown."""
    global _PG_POOL
    if _PG_POOL is not None:
        _PG_POOL.closeall()
        _PG_POOL = None


@contextmanager
def db():
    """Borrows a connection from the pool, sets search_path to
    config.db_schema, yields the raw psycopg2 connection, commits on clean
    exit, rolls back on exception, always returns the connection to the pool.

    Callers do:
        with db() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, params)

    Uses psycopg2's native %s placeholders directly -- no ?-to-%s translation
    shim, since this is a brand-new codebase with no legacy ?-style call sites
    to stay compatible with (unlike pii-system/edutrack-system's shared
    PGConnection wrapper)."""
    pool = get_pg_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                psycopg2.sql.SQL("SET search_path TO {}").format(psycopg2.sql.Identifier(config.db_schema))
            )
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)
