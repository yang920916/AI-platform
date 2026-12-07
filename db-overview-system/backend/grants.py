"""把遮罩政策落實成資料庫權限：對專用唯讀帳號，只授予「非敏感欄位」的欄位層級 SELECT。

由有權限的帳號（app_admin）執行，總覽本身不會、也不能執行這些語句。每次有新的
migration（新資料表、新欄位）之後都要再跑一次；沒跑的話，新欄位預設就是讀不到
（總覽會顯示「尚未開放」），不會因為忘了同步而多露出資料。
"""

from __future__ import annotations

import psycopg2.sql as sql

from . import masking, visibility

_COLUMNS_SQL = """
SELECT n.nspname AS schema, c.relname AS table_name, a.attname::text AS column_name,
       has_column_privilege(%s, c.oid, a.attnum, 'SELECT') AS granted
FROM pg_attribute a
JOIN pg_class c ON c.oid = a.attrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition AND a.attnum > 0 AND NOT a.attisdropped
ORDER BY n.nspname, c.relname, a.attnum
"""


def _visible_columns(cur, role: str, hidden_patterns: list[str]) -> list[dict]:
    cur.execute(_COLUMNS_SQL, (role,))
    return [
        {"schema": row[0], "table": row[1], "column": row[2], "granted": row[3]}
        for row in cur.fetchall()
        if not visibility.is_hidden(row[0], hidden_patterns)
    ]


def build_statements(columns: list[dict], role: str) -> list[sql.Composable]:
    """依政策算出要執行的語句：先收回該帳號在每張表上的所有權限，再只授予非敏感欄位。"""
    statements: list[sql.Composable] = []
    by_table: dict[tuple[str, str], list[str]] = {}
    for item in columns:
        by_table.setdefault((item["schema"], item["table"]), []).append(item["column"])

    for schema in sorted({schema for schema, _table in by_table}):
        statements.append(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier(schema), sql.Identifier(role)))
    for (schema, table), names in sorted(by_table.items()):
        target = sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(table))
        statements.append(sql.SQL("REVOKE ALL ON TABLE {} FROM {}").format(target, sql.Identifier(role)))
        open_columns = [name for name in names if not masking.classify(schema, table, name).masked]
        if open_columns:
            statements.append(
                sql.SQL("GRANT SELECT ({}) ON TABLE {} TO {}").format(
                    sql.SQL(", ").join(sql.Identifier(name) for name in open_columns), target, sql.Identifier(role)
                )
            )
    return statements


def sync(conn, role: str, hidden_patterns: list[str] | None = None) -> dict:
    """套用權限；整批在同一個交易裡，中途失敗就全部不生效。"""
    patterns = hidden_patterns if hidden_patterns is not None else visibility.hidden_patterns_from_env()
    with conn.cursor() as cur:
        columns = _visible_columns(cur, role, patterns)
        for statement in build_statements(columns, role):
            cur.execute(statement)
    conn.commit()
    total = len(columns)
    masked = sum(1 for item in columns if masking.classify(item["schema"], item["table"], item["column"]).masked)
    return {"columns": total, "masked": masked, "open": total - masked}


def check(conn, role: str, hidden_patterns: list[str] | None = None) -> dict:
    """不改任何權限，只回報目前權限與政策不一致的欄位。
    leaks：政策要遮罩、資料庫卻還讀得到（要立刻處理）；pending：政策允許、資料庫還沒開放（要同步）。"""
    patterns = hidden_patterns if hidden_patterns is not None else visibility.hidden_patterns_from_env()
    leaks, pending = [], []
    with conn.cursor() as cur:
        for item in _visible_columns(cur, role, patterns):
            masked = masking.classify(item["schema"], item["table"], item["column"]).masked
            entry = {k: item[k] for k in ("schema", "table", "column")}
            if masked and item["granted"]:
                leaks.append(entry)
            elif not masked and not item["granted"]:
                pending.append(entry)
    conn.rollback()
    return {"leaks": leaks, "pending": pending}
