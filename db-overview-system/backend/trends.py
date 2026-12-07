"""成長趨勢（企劃書 3.7）：讀每日統計（snapshot_runs／table_stats），算出曲線與「成長最快的資料表」。

只讀總覽自己的紀錄表（走紀錄帳號），不碰任何子系統的資料表。數字都是統計估計值（約略筆數、含索引的大小），
看的是方向，不是精確值。每個資料來源（工具間平台、CRM…）各算各的。
"""

from datetime import date, timedelta

import psycopg2.sql as sql

from . import database, snapshots, sources, subsystems
from .config import config

RANGES = (30, 90, 365)
FASTEST_LIMIT = 10
# 「成長最快」要有「正的成長」才列；筆數很小的資料表跳來跳去（例如 3 → 5 筆）不是我們要看的重點，
# 所以占用空間只算增加至少這麼多位元組的（8 KB＝一個資料頁），筆數至少增加這麼多筆。
MIN_BYTES_GROWTH = 8192
MIN_ROWS_GROWTH = 10


def _t(name: str) -> sql.Composable:
    return sql.SQL("{}.{}").format(sql.Identifier(config.log_schema), sql.Identifier(name))


def today() -> date:
    return snapshots.local_now().date()


def source_label(source_id: str) -> str:
    source = sources.get(source_id)
    return source.label if source else source_id


def _coverage(source: str) -> dict | None:
    rows = database.log_fetch_all(
        sql.SQL("SELECT min(run_date) AS first_date, max(run_date) AS last_date, count(*)::int AS runs FROM {} WHERE source = %s").format(_t("snapshot_runs")),
        (source,),
    )
    row = rows[0]
    if not row["runs"]:
        return None
    return {"first_date": row["first_date"].isoformat(), "last_date": row["last_date"].isoformat(), "runs": row["runs"]}


def recorded_sources() -> list[str]:
    """有統計紀錄的資料來源（平台排第一，其餘依代號）。"""
    rows = database.log_fetch_all(sql.SQL("SELECT DISTINCT source FROM {}").format(_t("snapshot_runs")))
    found = sorted(row["source"] for row in rows)
    return sorted(found, key=lambda item: (item != sources.PLATFORM_ID, item))


def _series_rows(source: str, since: date) -> list[dict]:
    return database.log_fetch_all(
        sql.SQL(
            "SELECT r.run_date, s.schema_name, sum(s.total_bytes)::bigint AS total_bytes, "
            "sum(s.approx_rows)::bigint AS approx_rows, count(*)::int AS tables "
            "FROM {runs} r JOIN {stats} s ON s.run_id = r.id "
            "WHERE r.source = %s AND r.run_date >= %s GROUP BY r.run_date, s.schema_name ORDER BY r.run_date, s.schema_name"
        ).format(runs=_t("snapshot_runs"), stats=_t("table_stats")),
        (source, since),
    )


def _aligned(dates: list[str], values: dict[str, int | None]) -> list[int | None]:
    return [values.get(day) for day in dates]


def series(source: str, since: date) -> dict:
    """某個來源從 since 起的曲線：dates 是有統計的日子，合計與每個子系統各一條，沒有資料的日子是 None
    （例如這個子系統那天還不存在）。"""
    rows = _series_rows(source, since)
    dates = sorted({row["run_date"].isoformat() for row in rows})
    total_bytes: dict[str, int] = {}
    total_rows: dict[str, int] = {}
    per_schema: dict[str, dict[str, dict[str, int]]] = {}
    for row in rows:
        day = row["run_date"].isoformat()
        total_bytes[day] = total_bytes.get(day, 0) + row["total_bytes"]
        total_rows[day] = total_rows.get(day, 0) + row["approx_rows"]
        entry = per_schema.setdefault(row["schema_name"], {"bytes": {}, "rows": {}})
        entry["bytes"][day] = row["total_bytes"]
        entry["rows"][day] = row["approx_rows"]
    latest = dates[-1] if dates else None
    subs = []
    for schema, entry in per_schema.items():
        subs.append({
            "schema": schema, "name": subsystems.display_info(schema, None, source)[0],
            "bytes": _aligned(dates, entry["bytes"]), "rows": _aligned(dates, entry["rows"]),
            "present": latest in entry["bytes"],  # 最近一次統計還在的才是「現在的」子系統
        })
    subs.sort(key=lambda item: (0, -item["bytes"][-1], item["schema"]) if item["present"] else (1, 0, item["schema"]))
    return {
        "dates": dates,
        "total": {"bytes": _aligned(dates, total_bytes), "rows": _aligned(dates, total_rows)},
        "subsystems": subs,
    }


def _edges(source: str, since: date, schema: str | None) -> list[dict]:
    """每張資料表在區間內第一次與最近一次的統計（只列最近一次統計還在的資料表）。"""
    extra = sql.SQL(" AND s.schema_name = %s") if schema else sql.SQL("")
    params = [source, since] + ([schema] if schema else [])
    query = sql.SQL(
        "WITH win AS (SELECT r.id, r.run_date FROM {runs} r WHERE r.source = %s AND r.run_date >= %s), "
        "pick AS (SELECT s.schema_name, s.table_name, s.total_bytes, s.approx_rows, w.run_date "
        "         FROM {stats} s JOIN win w ON w.id = s.run_id WHERE true{extra}), "
        "first AS (SELECT DISTINCT ON (schema_name, table_name) * FROM pick ORDER BY schema_name, table_name, run_date ASC), "
        "last AS (SELECT DISTINCT ON (schema_name, table_name) * FROM pick ORDER BY schema_name, table_name, run_date DESC) "
        "SELECT l.schema_name, l.table_name, f.total_bytes AS first_bytes, l.total_bytes AS last_bytes, "
        "       f.approx_rows AS first_rows, l.approx_rows AS last_rows, f.run_date AS first_date, l.run_date AS last_date, "
        "       (SELECT min(run_date) FROM win) AS window_start, (SELECT max(run_date) FROM win) AS window_end "
        "FROM first f JOIN last l USING (schema_name, table_name)"
    ).format(runs=_t("snapshot_runs"), stats=_t("table_stats"), extra=extra)
    rows = database.log_fetch_all(query, params)
    return [row for row in rows if row["last_date"] == row["window_end"]]


def _pct(first: int, delta: int) -> float | None:
    return round(delta / first * 100, 1) if first > 0 else None


def fastest(source: str, since: date, schema: str | None = None, limit: int = FASTEST_LIMIT) -> dict:
    """成長最快的資料表：區間內「最近一次」減「第一次」，依增加量排序。區間內才出現的新資料表
    （is_new）從它第一次被統計起算。只列有明顯成長的（見 MIN_*_GROWTH），沒有就是空清單。"""
    items = []
    for row in _edges(source, since, schema):
        bytes_delta = row["last_bytes"] - row["first_bytes"]
        rows_delta = row["last_rows"] - row["first_rows"]
        items.append({
            "schema": row["schema_name"], "subsystem_name": subsystems.display_info(row["schema_name"], None, source)[0], "table": row["table_name"],
            "first_date": row["first_date"].isoformat(), "is_new": row["first_date"] > row["window_start"],
            "bytes_first": row["first_bytes"], "bytes_last": row["last_bytes"], "bytes_delta": bytes_delta, "bytes_pct": _pct(row["first_bytes"], bytes_delta),
            "rows_first": row["first_rows"], "rows_last": row["last_rows"], "rows_delta": rows_delta, "rows_pct": _pct(row["first_rows"], rows_delta),
        })
    by_bytes = sorted((i for i in items if i["bytes_delta"] >= MIN_BYTES_GROWTH), key=lambda i: (-i["bytes_delta"], i["schema"], i["table"]))
    by_rows = sorted((i for i in items if i["rows_delta"] >= MIN_ROWS_GROWTH), key=lambda i: (-i["rows_delta"], i["schema"], i["table"]))
    return {"bytes": by_bytes[:limit], "rows": by_rows[:limit]}


def table_series(source: str, schema: str, table: str, since: date) -> dict:
    rows = database.log_fetch_all(
        sql.SQL(
            "SELECT r.run_date, s.total_bytes, s.approx_rows FROM {runs} r JOIN {stats} s ON s.run_id = r.id "
            "WHERE r.source = %s AND r.run_date >= %s AND s.schema_name = %s AND s.table_name = %s ORDER BY r.run_date"
        ).format(runs=_t("snapshot_runs"), stats=_t("table_stats")),
        (source, since, schema, table),
    )
    return {
        "dates": [row["run_date"].isoformat() for row in rows],
        "bytes": [row["total_bytes"] for row in rows],
        "rows": [row["approx_rows"] for row in rows],
    }


def report(days: int) -> dict:
    """成長趨勢頁的全部資料：每個有統計的來源一段。"""
    since = today() - timedelta(days=days)
    result = []
    for source in recorded_sources():
        coverage = _coverage(source)
        data = series(source, since)
        result.append({
            "id": source, "label": source_label(source), "configured": sources.get(source) is not None,
            **(coverage or {}), **data, "fastest": fastest(source, since),
        })
    return {"days": days, "today": today().isoformat(), "recording": snapshots.status(), "sources": result}


def growth_by_schema(days: int) -> dict[str, dict[str, dict]]:
    """首頁卡片上的「近 N 天」：每個來源、每個子系統，區間內第一次到最近一次的空間變化。
    區間內只有一次統計（還看不出變化）的不列。回傳 {來源: {schema: {from_date, to_date, bytes_delta, rows_delta}}}。"""
    since = today() - timedelta(days=days)
    result: dict[str, dict[str, dict]] = {}
    for source in recorded_sources():
        data = series(source, since)
        dates = data["dates"]
        growth = {}
        for item in data["subsystems"]:
            points = [(day, b, r) for day, b, r in zip(dates, item["bytes"], item["rows"]) if b is not None]
            if len(points) < 2 or not item["present"]:
                continue
            first, last = points[0], points[-1]
            growth[item["schema"]] = {"from_date": first[0], "to_date": last[0], "bytes_delta": last[1] - first[1], "rows_delta": last[2] - first[2]}
        result[source] = growth
    return result
