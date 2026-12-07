"""資料庫「目錄」查詢：有哪些 schema、資料表、欄位、關聯，以及約略筆數、占用空間
與每個欄位目前開放或遮罩。

這裡只查 pg_catalog／pg_stat 這類系統目錄，**不讀任何資料表的內容**（讀內容在
rows.py）。唯一碰到使用者資料表的是結構版本紀錄表（schema_migrations），沒有
權限時降級為「讀不到」。

每個函式的 source 參數是資料來源（預設 platform；其他來源見 sources.py）。
"""

import psycopg2.errors
import psycopg2.sql as sql

from . import database, masking, source_groups, sources, subsystems
from .database import fetch_all

_SCHEMAS_SQL = """
SELECT n.nspname AS schema, obj_description(n.oid, 'pg_namespace') AS comment
FROM pg_namespace n
ORDER BY n.nspname
"""

# 約略筆數：優先用統計資訊的 n_live_tup（隨寫入更新）；剛重啟、統計歸零時
# 退回 reltuples（上次 VACUUM／ANALYZE 的估計）。兩者都是估計值，不是 count(*)。
_TABLES_SQL = """
SELECT n.nspname AS schema,
       c.relname AS name,
       obj_description(c.oid, 'pg_class') AS comment,
       COALESCE(NULLIF(s.n_live_tup, 0), GREATEST(c.reltuples, 0)::bigint) AS approx_rows,
       pg_total_relation_size(c.oid)::bigint AS total_bytes,
       (SELECT count(*) FROM pg_attribute a
         WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped)::int AS column_count
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN pg_stat_all_tables s ON s.relid = c.oid
WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition AND n.nspname = ANY(%s)
ORDER BY n.nspname, c.relname
"""

# db_readable：目前這個資料庫帳號對這個欄位有沒有 SELECT 權限（欄位層級權限，
# 遮罩的第一道防線）。
_COLUMNS_SQL = """
SELECT n.nspname AS schema_name,
       c.relname AS table_name,
       a.attname::text AS name,
       format_type(a.atttypid, a.atttypmod) AS type,
       t.typname::text AS type_name,
       a.attnotnull AS not_null,
       col_description(c.oid, a.attnum) AS comment,
       has_column_privilege(a.attrelid, a.attnum, 'SELECT') AS db_readable
FROM pg_attribute a
JOIN pg_class c ON c.oid = a.attrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_type t ON t.oid = a.atttypid
WHERE n.nspname = ANY(%s) AND c.relkind IN ('r', 'p') AND NOT c.relispartition
  AND a.attnum > 0 AND NOT a.attisdropped
ORDER BY n.nspname, c.relname, a.attnum
"""

_CONSTRAINTS_SQL = """
SELECT con.conname::text AS name,
       con.contype::text AS kind,
       cl.relname::text AS table_name,
       ARRAY(SELECT a.attname::text
               FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord)
               JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
              ORDER BY k.ord) AS columns,
       fns.nspname::text AS ref_schema,
       fcl.relname::text AS ref_table,
       ARRAY(SELECT a.attname::text
               FROM unnest(con.confkey) WITH ORDINALITY k(attnum, ord)
               JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum
              ORDER BY k.ord) AS ref_columns
FROM pg_constraint con
JOIN pg_class cl ON cl.oid = con.conrelid
JOIN pg_namespace ns ON ns.oid = cl.relnamespace
LEFT JOIN pg_class fcl ON fcl.oid = con.confrelid
LEFT JOIN pg_namespace fns ON fns.oid = fcl.relnamespace
WHERE con.contype IN ('p', 'f') AND ns.nspname = %s
ORDER BY cl.relname, con.conname
"""

_DATABASE_SQL = """
SELECT current_database() AS name,
       pg_database_size(current_database())::bigint AS total_bytes,
       current_setting('server_version') AS version
"""


def database_info(source: str = sources.PLATFORM_ID) -> dict:
    return fetch_all(_DATABASE_SQL, source=source)[0]


def _visible_schemas(source: str = sources.PLATFORM_ID) -> list[dict]:
    return [row for row in fetch_all(_SCHEMAS_SQL, source=source) if not subsystems.is_hidden(row["schema"])]


def migration_status(schema: str, source: str = sources.PLATFORM_ID) -> dict | None:
    """目前套用到哪一版結構。紀錄表讀不到（沒權限、還沒建立）時回 None。"""
    tracker = subsystems.tracker_for(schema, source)
    if tracker is None:
        return None
    tracker_schema, tracker_table, kind = tracker
    table = sql.Identifier(tracker_schema, tracker_table)
    if kind == "versioned":
        query = sql.SQL(
            "SELECT version, filename, applied_at, count(*) OVER () AS applied_count FROM {} "
            "ORDER BY version DESC LIMIT 1"
        ).format(table)
    else:
        # 只有 filename 的紀錄表（CRM）：只需要 filename 這一欄的 SELECT 權限。
        query = sql.SQL(
            "SELECT filename, count(*) OVER () AS applied_count FROM {} ORDER BY filename DESC LIMIT 1"
        ).format(table)
    try:
        rows = fetch_all(query, source=source)
    except (
        psycopg2.errors.InsufficientPrivilege,
        psycopg2.errors.UndefinedTable,
        psycopg2.errors.UndefinedColumn,
        psycopg2.errors.InvalidSchemaName,
    ):
        return None
    if not rows:
        return None
    row = rows[0]
    if kind == "versioned":
        return {
            "version": row["version"],
            "filename": row["filename"],
            "applied_at": row["applied_at"].isoformat(),
            "applied_count": row["applied_count"],
        }
    return {
        "version": row["filename"].split("_")[0],
        "filename": row["filename"],
        "applied_at": None,
        "applied_count": row["applied_count"],
    }


def _summarize(schema: str, comment: str | None, tables: list[dict], source: str) -> dict:
    name, description = subsystems.display_info(schema, comment, source)
    return {
        "source": source,
        "schema": schema,
        "name": name,
        "description": description,
        "table_count": len(tables),
        "approx_rows": sum(t["approx_rows"] for t in tables),
        "total_bytes": sum(t["total_bytes"] for t in tables),
        "migration": migration_status(schema, source),
        "grouped": source_groups.config_for(source, schema) is not None,
    }


def list_subsystems(source: str = sources.PLATFORM_ID) -> list[dict]:
    schemas = _visible_schemas(source)
    tables = fetch_all(_TABLES_SQL, [[row["schema"] for row in schemas]], source=source)
    by_schema: dict[str, list[dict]] = {}
    for table in tables:
        by_schema.setdefault(table["schema"], []).append(table)
    summaries = [
        _summarize(row["schema"], row["comment"], by_schema[row["schema"]], source)
        for row in schemas
        if by_schema.get(row["schema"])
    ]
    summaries.sort(key=lambda item: subsystems.sort_key(item["schema"], source))
    grand_total = sum(item["total_bytes"] for item in summaries) or 1
    for item in summaries:
        item["share"] = item["total_bytes"] / grand_total
    return summaries


def _load_columns(schemas: list[str], source: str = sources.PLATFORM_ID) -> list[dict]:
    """欄位清單加上開放／遮罩判斷。

    access：
      masked    政策要遮罩（不論資料庫權限怎麼設，總覽都不會去讀）
      open      政策允許，資料庫也授權讀取
      pending   政策允許，但資料庫還沒授權（新欄位還沒跑權限同步）
      structure 這個來源只看結構，沒有任何欄位開放讀取內容（不是錯誤，不顯示標記）
    leak：政策要遮罩，資料庫卻仍授權讀取（權限設定有誤，要處理）
    """
    rows = fetch_all(_COLUMNS_SQL, [schemas], source=source)
    structure_only = not sources.rows_enabled(source)
    for row in rows:
        if structure_only:
            row.update(masked=False, mask_reason=None, mask_source=None, access="structure", leak=False)
            continue
        verdict = masking.classify(row["schema_name"], row["table_name"], row["name"])
        row["masked"] = verdict.masked
        row["mask_reason"] = verdict.reason if verdict.masked else None
        row["mask_source"] = verdict.source if verdict.masked else None
        row["access"] = "masked" if verdict.masked else ("open" if row["db_readable"] else "pending")
        row["leak"] = verdict.masked and row["db_readable"]
    return rows


def get_subsystem(schema: str, source: str = sources.PLATFORM_ID) -> dict | None:
    """單一子系統的完整結構（資料表、欄位、關聯）。隱藏或不存在的 schema 回 None，
    呼叫端一律當 404，不透露它存不存在。"""
    match = next((row for row in _visible_schemas(source) if row["schema"] == schema), None)
    if match is None:
        return None
    tables = fetch_all(_TABLES_SQL, [[schema]], source=source)
    if not tables:
        return None

    constraints = fetch_all(_CONSTRAINTS_SQL, [schema], source=source)
    primary_keys: dict[str, list[str]] = {}
    foreign_keys: dict[str, set[str]] = {}
    relations = []
    for con in constraints:
        if con["kind"] == "p":
            primary_keys[con["table_name"]] = list(con["columns"])
        elif con["kind"] == "f":
            foreign_keys.setdefault(con["table_name"], set()).update(con["columns"])
            relations.append(
                {
                    "name": con["name"],
                    "table": con["table_name"],
                    "columns": con["columns"],
                    "ref_schema": con["ref_schema"],
                    "ref_table": con["ref_table"],
                    "ref_columns": con["ref_columns"],
                }
            )

    columns_by_table: dict[str, list[dict]] = {}
    for raw in _load_columns([schema], source):
        table_name = raw["table_name"]
        columns_by_table.setdefault(table_name, []).append(
            {
                "name": raw["name"],
                "type": raw["type"],
                "type_name": raw["type_name"],
                "not_null": raw["not_null"],
                "comment": raw["comment"],
                "is_pk": raw["name"] in primary_keys.get(table_name, ()),
                "is_fk": raw["name"] in foreign_keys.get(table_name, ()),
                "access": raw["access"],
                "mask_reason": raw["mask_reason"],
            }
        )
    for table in tables:
        table["columns"] = columns_by_table.get(table["name"], [])
        table["primary_key"] = primary_keys.get(table["name"], [])
        del table["schema"]

    detail = _summarize(schema, match["comment"], tables, source)
    detail["source_label"] = sources.get(source).label
    detail["rows_enabled"] = sources.rows_enabled(source)
    grouping = source_groups.summarize(source, schema, tables, relations)
    if grouping is not None:
        for table in tables:
            table["group"] = grouping["table_groups"][table["name"]]
        detail["groups"] = grouping["groups"]
        detail["group_links"] = grouping["group_links"]
        detail["hub_tables"] = grouping["hub_tables"]
    detail["tables"] = tables
    detail["relations"] = relations
    return detail


def get_table(schema: str, table_name: str, source: str = sources.PLATFORM_ID) -> dict | None:
    """單一資料表的結構與欄位開放狀態；schema 隱藏或資料表不存在回 None。"""
    detail = get_subsystem(schema, source)
    if detail is None:
        return None
    return next((t for t in detail["tables"] if t["name"] == table_name), None)


def source_overview(source_id: str) -> dict:
    """其他資料來源的首頁資料。連不上時只回「無法連線」，不丟例外，
    這樣一個來源出問題不會讓整個首頁壞掉。"""
    source = sources.get(source_id)
    base = {"id": source.id, "label": source.label, "rows_enabled": source.rows_enabled}
    try:
        subsystems_ = list_subsystems(source_id)
        info = database_info(source_id)
    except (database.SourceUnavailableError, psycopg2.OperationalError):
        return {
            **base,
            "available": False,
            "message": "目前無法連線到這個資料來源",
            "database": None,
            "totals": {"subsystems": 0, "tables": 0, "approx_rows": 0, "total_bytes": 0},
            "subsystems": [],
        }
    return {
        **base,
        "available": True,
        "message": None,
        "database": info,
        "totals": {
            "subsystems": len(subsystems_),
            "tables": sum(item["table_count"] for item in subsystems_),
            "approx_rows": sum(item["approx_rows"] for item in subsystems_),
            "total_bytes": sum(item["total_bytes"] for item in subsystems_),
        },
        "subsystems": subsystems_,
    }


def structure_snapshot(source: str = sources.PLATFORM_ID) -> list[dict]:
    """每日統計與結構異動用的「整座資料庫」清單：看得到的每張資料表一筆，含約略筆數、占用空間
    與欄位（名稱、型別）。只查目錄，不讀任何資料表的內容。"""
    schemas = [row["schema"] for row in _visible_schemas(source)]
    if not schemas:
        return []
    tables = fetch_all(_TABLES_SQL, [schemas], source=source)
    columns = fetch_all(_COLUMNS_SQL, [schemas], source=source)
    by_table: dict[tuple[str, str], dict[str, str]] = {}
    for column in columns:
        by_table.setdefault((column["schema_name"], column["table_name"]), {})[column["name"]] = column["type"]
    return [
        {
            "schema": table["schema"],
            "table": table["name"],
            "has_comment": bool((table["comment"] or "").strip()),
            "approx_rows": int(table["approx_rows"]),
            "total_bytes": int(table["total_bytes"]),
            "columns": by_table.get((table["schema"], table["name"]), {}),
        }
        for table in tables
    ]


def masking_report(source: str = sources.PLATFORM_ID) -> dict:
    """遮罩清單頁：目前的規則、被遮罩的欄位，以及資料庫權限與政策不一致的地方。"""
    schemas = [row["schema"] for row in _visible_schemas(source)]
    visible_tables = {(t["schema"], t["name"]) for t in fetch_all(_TABLES_SQL, [schemas], source=source)}
    columns = [c for c in _load_columns(schemas, source) if (c["schema_name"], c["table_name"]) in visible_tables]

    def entry(col: dict) -> dict:
        return {"schema": col["schema_name"], "table": col["table_name"], "column": col["name"]}

    masked = [dict(entry(c), reason=c["mask_reason"], source=c["mask_source"]) for c in columns if c["masked"]]
    return {
        "rules": masking.describe_policy(),
        "totals": {
            "columns": len(columns),
            "open": sum(1 for c in columns if c["access"] == "open"),
            "masked": len(masked),
            "pending": sum(1 for c in columns if c["access"] == "pending"),
        },
        "masked_columns": masked,
        "drift": {
            "leaks": [entry(c) for c in columns if c["leak"]],
            "pending": [entry(c) for c in columns if c["access"] == "pending"][:200],
        },
    }
