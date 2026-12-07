import sys
import time
import traceback
from contextlib import contextmanager

import psycopg2
import psycopg2.extras
import psycopg2.pool

from . import sources
from .config import config

# 唯讀連線池：每個資料來源一組（platform 與其他來源）。
_POOLS: dict[str, psycopg2.pool.ThreadedConnectionPool] = {}
# 其他來源最近一次連線失敗的時間；冷卻期間直接回報無法連線，不再等連線逾時。
_FAILED_AT: dict[str, float] = {}
_LOG_POOL: psycopg2.pool.ThreadedConnectionPool | None = None


class LogUnavailableError(RuntimeError):
    """檢視紀錄寫不進去。呼叫端必須因此拒絕提供資料內容（沒有紀錄就不給看）。"""


class SourceUnavailableError(RuntimeError):
    """其他資料來源（不是 platform）連不上。只影響那個來源，不影響其他來源。"""

    def __init__(self, source_id: str):
        super().__init__(f"無法連線到資料來源 {source_id}")
        self.source_id = source_id


def _viewer_kwargs(source: sources.Source) -> dict:
    kwargs = {
        "host": source.host,
        "port": source.port,
        "dbname": source.dbname,
        "user": source.user,
        "password": source.password,
        "application_name": "db-overview",
        # 連線層級再鎖一次唯讀與逾時：即使帳號權限設錯，這個連線送出的
        # 每個交易也是唯讀的。
        "options": f"-c default_transaction_read_only=on -c statement_timeout={config.statement_timeout_ms}",
    }
    if source.id != sources.PLATFORM_ID:
        kwargs["connect_timeout"] = config.source_connect_timeout_seconds
    return kwargs


def _log_kwargs() -> dict:
    return {
        "host": config.db_host,
        "port": config.db_port,
        "dbname": config.db_name,
        "user": config.log_db_user,
        "password": config.log_db_password,
        "application_name": "db-overview-log",
        "options": f"-c statement_timeout={config.statement_timeout_ms}",
        "connect_timeout": 5,
    }


def _log_source_failure(source: sources.Source, exc: Exception) -> None:
    """畫面上只顯示「無法連線」；真正的原因（主機解析不到、密碼錯、帳號不存在、逾時…）寫到
    容器的 log，才查得出來。PostgreSQL 的連線錯誤訊息不含密碼。"""
    print(
        f"[db-overview] 無法連線到資料來源 {source.id}（{source.host}:{source.port}/{source.dbname}，帳號 {source.user}）：{str(exc).strip()}",
        file=sys.stderr, flush=True,
    )


def _drop_pool(source_id: str) -> None:
    pool = _POOLS.pop(source_id, None)
    if pool is not None:
        try:
            pool.closeall()
        except Exception:
            pass


def get_pg_pool(source_id: str = sources.PLATFORM_ID) -> psycopg2.pool.ThreadedConnectionPool:
    pool = _POOLS.get(source_id)
    if pool is not None:
        return pool
    source = sources.get(source_id)
    if source is None:
        raise KeyError(source_id)

    if source_id == sources.PLATFORM_ID:
        # platform 啟動時 PostgreSQL 可能還沒好，重試幾次
        # （做法同 rag-system/backend/database.py）。
        last_error: Exception | None = None
        for _attempt in range(1, config.db_connect_max_attempts + 1):
            try:
                _POOLS[source_id] = psycopg2.pool.ThreadedConnectionPool(1, 5, **_viewer_kwargs(source))
                return _POOLS[source_id]
            except psycopg2.OperationalError as exc:
                last_error = exc
                traceback.print_exc()
                time.sleep(config.db_connect_retry_seconds)
        raise RuntimeError(f"could not connect to PostgreSQL after {config.db_connect_max_attempts} attempts") from last_error

    failed_at = _FAILED_AT.get(source_id)
    if failed_at is not None and time.monotonic() - failed_at < config.source_retry_cooldown_seconds:
        raise SourceUnavailableError(source_id)
    try:
        _POOLS[source_id] = psycopg2.pool.ThreadedConnectionPool(1, 3, **_viewer_kwargs(source))
    except psycopg2.Error as exc:
        _FAILED_AT[source_id] = time.monotonic()
        _log_source_failure(source, exc)
        raise SourceUnavailableError(source_id) from exc
    _FAILED_AT.pop(source_id, None)
    return _POOLS[source_id]


def get_log_pool() -> psycopg2.pool.ThreadedConnectionPool:
    global _LOG_POOL
    if _LOG_POOL is not None:
        return _LOG_POOL

    last_error: Exception | None = None
    for _attempt in range(1, config.log_connect_max_attempts + 1):
        try:
            _LOG_POOL = psycopg2.pool.ThreadedConnectionPool(1, 3, **_log_kwargs())
            return _LOG_POOL
        except psycopg2.Error as exc:
            last_error = exc
            time.sleep(config.db_connect_retry_seconds)
    raise LogUnavailableError("無法連上檢視紀錄的資料庫帳號") from last_error


def close_db_pool() -> None:
    global _LOG_POOL
    for source_id in list(_POOLS):
        _drop_pool(source_id)
    _FAILED_AT.clear()
    if _LOG_POOL is not None:
        _LOG_POOL.closeall()
        _LOG_POOL = None


def fetch_all(sql, params=None, source: str = sources.PLATFORM_ID) -> list[dict]:
    """Run one read-only query and return the rows as dicts. The transaction
    is always rolled back, so nothing here can ever commit a change.

    其他來源的連線斷了（對方重啟或停機）時：丟掉連線池，重新連一次再試；
    還是不行就回報 SourceUnavailableError。查詢逾時之類的一般錯誤照常往上丟。"""
    for attempt in (1, 2):
        pool = get_pg_pool(source)
        conn = pool.getconn()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cursor:
                cursor.execute(sql, params)
                return [dict(row) for row in cursor.fetchall()]
        except psycopg2.OperationalError as exc:
            if source == sources.PLATFORM_ID or not conn.closed:
                raise
            if attempt == 2:
                _FAILED_AT[source] = time.monotonic()
                _log_source_failure(sources.get(source), exc)
                raise SourceUnavailableError(source) from exc
        finally:
            if conn.closed and source != sources.PLATFORM_ID:
                _drop_pool(source)
            else:
                conn.rollback()
                pool.putconn(conn)


def log_insert(sql, params) -> None:
    """Append one row through the log account and commit. Any failure becomes
    LogUnavailableError so callers can refuse to serve data."""
    pool = get_log_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
        conn.commit()
    except psycopg2.Error as exc:
        conn.rollback()
        traceback.print_exc()
        raise LogUnavailableError("檢視紀錄寫入失敗") from exc
    finally:
        pool.putconn(conn)


@contextmanager
def log_transaction():
    """One transaction on the log account: everything inside commits together, or (on any
    error) not at all. Yields a dict cursor. Database errors become LogUnavailableError, like
    log_insert; other exceptions roll back and propagate unchanged."""
    pool = get_log_pool()
    conn = pool.getconn()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cursor:
            yield cursor
        conn.commit()
    except psycopg2.Error as exc:
        conn.rollback()
        traceback.print_exc()
        raise LogUnavailableError("統計與異動紀錄寫入失敗") from exc
    except BaseException:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)


def log_fetch_all(sql, params=None) -> list[dict]:
    pool = get_log_pool()
    conn = pool.getconn()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cursor:
            cursor.execute(sql, params)
            return [dict(row) for row in cursor.fetchall()]
    except psycopg2.Error as exc:
        traceback.print_exc()
        raise LogUnavailableError("檢視紀錄讀取失敗") from exc
    finally:
        conn.rollback()
        pool.putconn(conn)
