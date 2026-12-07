import uuid
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone

import psycopg2
import psycopg2.extras
import psycopg2.pool
import psycopg2.sql

from backend.config import config

DATABASE_URL = config.database_url
DB_SCHEMA = config.db_schema

_PG_POOL = None
_PG_POOL_LOCK = threading.Lock()


def database_connect_kwargs():
    if config.db_password:
        return {
            "host": config.db_host,
            "port": config.db_port,
            "dbname": config.db_name,
            "user": config.db_user,
            "password": config.db_password,
        }
    return {"dsn": DATABASE_URL}


def get_pg_pool():
    """Lazily create the pool and retry while PostgreSQL finishes starting."""
    global _PG_POOL
    if _PG_POOL is not None:
        return _PG_POOL
    with _PG_POOL_LOCK:
        if _PG_POOL is not None:
            return _PG_POOL
        last_error = None
        for attempt in range(1, config.db_connect_max_attempts + 1):
            try:
                _PG_POOL = psycopg2.pool.ThreadedConnectionPool(
                    1, 10, **database_connect_kwargs()
                )
                return _PG_POOL
            except psycopg2.OperationalError as exc:
                last_error = exc
                if attempt < config.db_connect_max_attempts:
                    time.sleep(config.db_connect_retry_seconds)
        raise RuntimeError(
            f"PostgreSQL connection failed after {config.db_connect_max_attempts} attempts"
        ) from last_error


def close_db_pool():
    global _PG_POOL
    with _PG_POOL_LOCK:
        if _PG_POOL is not None:
            _PG_POOL.closeall()
            _PG_POOL = None


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class PGConnection:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=None):
        cursor = self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute(sql.replace("?", "%s"), params or ())
        return cursor

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()


@contextmanager
def db():
    pool = get_pg_pool()
    raw_conn = pool.getconn()
    conn = PGConnection(raw_conn)
    try:
        with raw_conn.cursor() as cursor:
            cursor.execute(
                psycopg2.sql.SQL("SET search_path TO {}").format(
                    psycopg2.sql.Identifier(DB_SCHEMA)
                )
            )
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(raw_conn)


class IAMDatabase:
    @contextmanager
    def connect(self):
        with db() as conn:
            yield conn

    def initialize(self):
        with self.connect() as conn:
            conn.execute("DELETE FROM app_sessions WHERE expires_at <= ?", (int(time.time()),))

    def close(self):
        close_db_pool()

    def create_session(
        self, user_id: str, expires_at: int, central_marker: str | None = None
    ) -> str:
        session_id = str(uuid.uuid4())
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO app_sessions(id, user_id, expires_at, created_at, central_marker)
                   VALUES (?, ?, ?, ?, ?)""",
                (session_id, user_id, expires_at, utc_now(), central_marker),
            )
        return session_id

    def get_session_central_marker(self, session_id: str):
        with self.connect() as conn:
            row = conn.execute(
                "SELECT central_marker FROM app_sessions WHERE id=?", (session_id,)
            ).fetchone()
            return row["central_marker"] if row else None

    def get_app_user_by_subject(self, subject: str):
        with self.connect() as conn:
            return conn.execute("SELECT * FROM app_users WHERE subject=?", (subject,)).fetchone()

    def get_app_user_by_id(self, user_id: str):
        with self.connect() as conn:
            return conn.execute("SELECT * FROM app_users WHERE id=?", (user_id,)).fetchone()

    def upsert_app_user(
        self, subject: str, username: str, display_name: str, role: str = "user"
    ):
        if role not in {"user", "admin"}:
            raise ValueError("角色必須是 user 或 admin")
        existing = self.get_app_user_by_subject(subject)
        now = utc_now()
        if not existing:
            with self.connect() as conn:
                conn.execute(
                    """INSERT INTO app_users
                       (id,subject,username,display_name,role,is_active,created_at,updated_at)
                       VALUES (?,?,?,?,?,1,?,?)""",
                    (str(uuid.uuid4()), subject, username, display_name, role, now, now),
                )
        else:
            with self.connect() as conn:
                conn.execute(
                    """UPDATE app_users
                       SET username=?,display_name=?,role=?,updated_at=? WHERE subject=?""",
                    (username, display_name, role, now, subject),
                )
        return self.get_app_user_by_subject(subject)

    def valid_session(self, session_id: str, user_id: str, now: int) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                """SELECT 1 FROM app_sessions
                   WHERE id=? AND user_id=? AND expires_at>? AND revoked_at IS NULL""",
                (session_id, user_id, now),
            ).fetchone()
            return bool(row)

    def revoke_session(self, session_id: str):
        with self.connect() as conn:
            conn.execute(
                "UPDATE app_sessions SET revoked_at=? WHERE id=? AND revoked_at IS NULL",
                (utc_now(), session_id),
            )


iam_db = IAMDatabase()
