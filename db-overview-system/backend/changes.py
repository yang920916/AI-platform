"""結構異動紀錄（企劃書 3.8）：讀 snapshots.py 寫下的 schema_changes，整理成一次一次的「發現」。

一次發現＝一份新的結構快照，底下是它跟上一份的差異（新增／移除子系統、資料表、欄位，欄位型別變更）。
名稱疑似敏感的新欄位會附上「現在有沒有遮罩」：平台上，名稱像密碼、token 的欄位預設就遮罩，
確認不敏感後才會登記放行（backend/masking.py）；只看結構的資料來源（CRM）沒有資料內容，沒有遮罩的問題，
但名稱還是標出來，日後要開放資料內容時才不會漏。
"""

import psycopg2.sql as sql

from . import database, masking, sources, subsystems
from .config import config
from .trends import source_label


def _t(name: str) -> sql.Composable:
    return sql.SQL("{}.{}").format(sql.Identifier(config.log_schema), sql.Identifier(name))


def _sensitive(event: dict) -> list[dict]:
    """疑似敏感的新欄位與「現在」的遮罩狀態：masked（已遮罩）、released（已明確放行）、structure_only（這個來源不提供資料內容）。"""
    result = []
    for column in event["sensitive_columns"]:
        if event["source"] != sources.PLATFORM_ID:
            state = "structure_only"
        else:
            state = "masked" if masking.classify(event["schema_name"], event["table_name"], column).masked else "released"
        result.append({"column": column, "state": state})
    return result


def _event(row: dict) -> dict:
    return {
        "id": row["id"], "kind": row["kind"], "schema": row["schema_name"], "subsystem_name": subsystems.display_info(row["schema_name"], None, row["source"])[0],
        "table": row["table_name"], "column": row["column_name"], "column_type": row["column_type"], "old_column_type": row["old_column_type"],
        "column_count": row["column_count"], "table_count": row["table_count"], "no_description": row["no_description"],
        "sensitive": _sensitive(row),
    }


def baselines() -> list[dict]:
    """每個來源從什麼時候開始有結構紀錄（在那之前的異動沒有紀錄）。"""
    rows = database.log_fetch_all(
        sql.SQL("SELECT source, min(taken_at) AS since FROM {} GROUP BY source ORDER BY source").format(_t("structure_snapshots"))
    )
    rows.sort(key=lambda row: (row["source"] != sources.PLATFORM_ID, row["source"]))
    return [{"source": row["source"], "label": source_label(row["source"]), "since": row["since"].isoformat()} for row in rows]


def list_batches(*, page: int, page_size: int) -> dict:
    """有異動的發現，由新到舊分頁。"""
    snapshots = database.log_fetch_all(
        sql.SQL(
            "SELECT s.id, s.source, s.taken_at FROM {snapshots} s "
            "WHERE EXISTS (SELECT 1 FROM {changes} c WHERE c.snapshot_id = s.id) ORDER BY s.id DESC LIMIT %s OFFSET %s"
        ).format(snapshots=_t("structure_snapshots"), changes=_t("schema_changes")),
        (page_size + 1, (page - 1) * page_size),
    )
    has_more = len(snapshots) > page_size
    snapshots = snapshots[:page_size]
    events: dict[int, list[dict]] = {}
    if snapshots:
        rows = database.log_fetch_all(
            sql.SQL(
                "SELECT id, snapshot_id, source, kind, schema_name, table_name, column_name, column_type, old_column_type, "
                "column_count, table_count, no_description, sensitive_columns FROM {} WHERE snapshot_id = ANY(%s) ORDER BY id"
            ).format(_t("schema_changes")),
            ([item["id"] for item in snapshots],),
        )
        for row in rows:
            events.setdefault(row["snapshot_id"], []).append(_event(row))
    return {
        "batches": [
            {"id": item["id"], "source": item["source"], "source_label": source_label(item["source"]),
             "detected_at": item["taken_at"].isoformat(), "events": events.get(item["id"], [])}
            for item in snapshots
        ],
        "page": page, "page_size": page_size, "has_more": has_more,
    }
