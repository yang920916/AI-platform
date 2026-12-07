"""資料表內容瀏覽：分頁、排序、篩選。

安全做法：
  - 只查「資料庫授權、政策也允許」的欄位（catalog 的 access == "open"）。被遮罩或
    尚未開放的欄位永遠不會出現在 SELECT 裡，也不能拿來排序或篩選。
  - 所有識別字（schema、資料表、欄位）都先對照目錄的實際清單，再用 Identifier
    組 SQL；使用者輸入的值一律走參數，不拼進 SQL。
  - 每頁筆數、頁碼、搜尋字長度、單一儲存格長度都有上限；連線層另有查詢逾時。
"""

import psycopg2.errors
import psycopg2.sql as sql

from . import catalog, sources
from .config import config
from .database import fetch_all


class BrowseError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _cell_expression(column: dict) -> sql.Composable:
    ident = sql.Identifier(column["name"])
    if column["type_name"] == "bytea":
        return sql.SQL("CASE WHEN {c} IS NULL THEN NULL ELSE '(二進位 ' || octet_length({c}) || ' bytes)' END").format(c=ident)
    # 多取一個字，才知道有沒有被截斷。
    return sql.SQL("left({c}::text, {n})").format(c=ident, n=sql.Literal(config.cell_max_chars + 1))


def _shape_cell(value):
    if value is None:
        return None
    if len(value) > config.cell_max_chars:
        return {"text": value[: config.cell_max_chars], "truncated": True}
    return value


def _describe_columns(table: dict) -> list[dict]:
    return [
        {
            "name": c["name"],
            "type": c["type"],
            "access": c["access"],
            "mask_reason": c["mask_reason"],
            "is_pk": c["is_pk"],
            "is_fk": c["is_fk"],
        }
        for c in table["columns"]
    ]


def browse(schema: str, table_name: str, *, page: int, page_size: int, sort: str | None,
           desc: bool, column: str | None, q: str | None, before_query=None,
           source: str = sources.PLATFORM_ID) -> dict:
    """before_query 在所有檢查都通過、真正去讀資料之前呼叫（寫檢視紀錄用）；
    它丟出例外，資料就不會被讀取。"""
    source_config = sources.get(source)
    if source_config is None:
        raise BrowseError(404, "找不到這個資料來源")
    if not source_config.rows_enabled:
        raise BrowseError(403, "這個資料來源目前只看結構，不提供資料內容")
    table = catalog.get_table(schema, table_name, source)
    if table is None:
        raise BrowseError(404, "找不到這張資料表")
    if not 1 <= page <= config.max_page:
        raise BrowseError(400, f"頁碼必須在 1 到 {config.max_page} 之間")
    if not 1 <= page_size <= config.page_size_max:
        raise BrowseError(400, f"每頁筆數必須在 1 到 {config.page_size_max} 之間")

    q = (q or "").strip() or None
    if q and len(q) > config.search_max_chars:
        raise BrowseError(400, f"搜尋文字最多 {config.search_max_chars} 個字")

    by_name = {c["name"]: c for c in table["columns"]}
    readable = [c for c in table["columns"] if c["access"] == "open"]
    readable_names = {c["name"] for c in readable}

    def require_readable(name: str, what: str) -> dict:
        col = by_name.get(name)
        if col is None:
            raise BrowseError(400, f"沒有這個欄位：{name}")
        if col["access"] != "open":
            reason = "已遮罩" if col["access"] == "masked" else "尚未開放"
            raise BrowseError(400, f"欄位 {name} {reason}，不能用來{what}")
        return col

    if sort:
        require_readable(sort, "排序")
    if column and q:
        require_readable(column, "篩選")

    result = {
        "schema": schema,
        "table": table_name,
        "comment": table["comment"],
        "columns": _describe_columns(table),
        "approx_rows": table["approx_rows"],
        "page": page,
        "page_size": page_size,
        "sort": sort or None,
        "desc": bool(desc and sort),
        "column": column if q else None,
        "q": q,
    }

    if not readable:
        if before_query:
            before_query()
        return dict(result, rows=[], has_more=False)

    # 篩選
    where = sql.SQL("")
    params: list = []
    if q:
        pattern = f"%{_escape_like(q)}%"
        targets = [by_name[column]] if column else [c for c in readable if c["type_name"] != "bytea"]
        if not targets:
            raise BrowseError(400, "這張資料表沒有可以搜尋的欄位")
        clauses = [sql.SQL("{}::text ILIKE %s ESCAPE '\\'").format(sql.Identifier(c["name"])) for c in targets]
        where = sql.SQL(" WHERE ") + sql.SQL(" OR ").join(clauses)
        params = [pattern] * len(targets)

    # 排序：使用者指定的欄位優先；再用主鍵當穩定排序的依據（主鍵有欄位被遮罩就不用）。
    primary_key = table["primary_key"] if all(name in readable_names for name in table["primary_key"]) else []
    order_parts = []
    if sort:
        order_parts.append(sql.SQL("{} {}").format(sql.Identifier(sort), sql.SQL("DESC" if desc else "ASC")))
    order_parts.extend(sql.SQL("{} ASC").format(sql.Identifier(name)) for name in primary_key if name != sort)
    order = sql.SQL(" ORDER BY ") + sql.SQL(", ").join(order_parts) if order_parts else sql.SQL("")

    select_list = sql.SQL(", ").join(
        sql.SQL("{} AS {}").format(_cell_expression(c), sql.Identifier(f"c{i}")) for i, c in enumerate(readable)
    )
    query = (
        sql.SQL("SELECT {} FROM {}.{}").format(select_list, sql.Identifier(schema), sql.Identifier(table_name))
        + where
        + order
        + sql.SQL(" LIMIT {} OFFSET {}").format(sql.Literal(page_size + 1), sql.Literal((page - 1) * page_size))
    )

    if before_query:
        before_query()
    try:
        fetched = fetch_all(query, params, source=source)
    except psycopg2.errors.QueryCanceled:
        raise BrowseError(504, "查詢逾時，請縮小範圍（例如指定欄位篩選）")
    except psycopg2.errors.UndefinedFunction:
        raise BrowseError(400, "這個欄位的資料型別不能排序")
    except psycopg2.errors.InsufficientPrivilege:
        raise BrowseError(409, "資料庫尚未開放這些欄位，請先同步遮罩權限")

    has_more = len(fetched) > page_size
    rows = [[_shape_cell(row[f"c{i}"]) for i in range(len(readable))] for row in fetched[:page_size]]
    return dict(result, rows=rows, has_more=has_more)
