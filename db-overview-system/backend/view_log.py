"""檢視紀錄：每次查看資料表內容就新增一筆（誰、何時、哪個子系統的哪張表、怎麼看）。

寫入與讀取都走專用的紀錄帳號（只能對 view_log 新增與讀取，見 sql/view_log.sql）。
寫不進去就拒絕提供資料內容：沒有紀錄的查看，不允許發生。紀錄在資料庫層就不能修改
或刪除，這個模組也沒有任何修改或刪除的函式。
"""

import psycopg2.sql as sql

from . import database
from .config import config


def _table() -> sql.Composable:
    return sql.SQL("{}.view_log").format(sql.Identifier(config.log_schema))


def record(user: dict, *, schema: str, table: str, page: int, page_size: int,
           sort: str | None, desc: bool, column: str | None, q: str | None) -> None:
    query = sql.SQL(
        "INSERT INTO {} (username, display_name, schema_name, table_name, page, page_size, "
        "sort_column, sort_desc, filter_column, filter_text) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    ).format(_table())
    database.log_insert(
        query,
        (
            user.get("username", ""),
            user.get("displayName") or None,
            schema,
            table,
            page,
            page_size,
            sort,
            desc if sort else None,
            column if q else None,
            q,
        ),
    )


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_entries(*, page: int, page_size: int, q: str | None) -> dict:
    where = sql.SQL("")
    params: list = []
    if q:
        pattern = f"%{_escape_like(q)}%"
        where = sql.SQL(
            " WHERE username ILIKE %s OR display_name ILIKE %s OR schema_name ILIKE %s OR table_name ILIKE %s"
        )
        params = [pattern] * 4
    query = sql.SQL(
        "SELECT id, viewed_at, username, display_name, schema_name, table_name, page, page_size, "
        "sort_column, sort_desc, filter_column, filter_text FROM {}{} "
        "ORDER BY viewed_at DESC, id DESC LIMIT %s OFFSET %s"
    ).format(_table(), where)
    rows = database.log_fetch_all(query, params + [page_size + 1, (page - 1) * page_size])
    has_more = len(rows) > page_size
    entries = rows[:page_size]
    for entry in entries:
        entry["viewed_at"] = entry["viewed_at"].isoformat()
    return {"entries": entries, "page": page, "page_size": page_size, "has_more": has_more}
