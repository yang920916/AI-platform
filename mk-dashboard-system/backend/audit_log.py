"""操作紀錄：寫入、查詢、清除。

寫入與資料變更在同一個交易裡（change 套用失敗，紀錄也不會留下）。應用程式的資料庫帳號只有
新增與讀取的權限，紀錄在資料庫層不能被修改或刪除；超過一年的紀錄只能透過 purge_audit_log()
（SECURITY DEFINER，保留期限寫死在函式裡）清除。
"""

import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

from psycopg2 import sql
from psycopg2.extras import Json

from .config import config

ENTITIES = ("role", "member", "project", "task", "responsibility", "system")


def jsonable(value):
    """把日期等轉成可以放進 JSON 的值。"""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    return value


def _dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def diff_changes(before: dict, after: dict, fields) -> list[dict]:
    """修改：只列出有差異的欄位。"""
    return [
        {"field": field, "before": jsonable(before.get(field)), "after": jsonable(after.get(field))}
        for field in fields
        if before.get(field) != after.get(field)
    ]


def created_changes(after: dict, fields) -> list[dict]:
    """新增：列出所有有內容的欄位（沒有 before）。"""
    return [
        {"field": field, "before": None, "after": jsonable(after.get(field))}
        for field in fields
        if after.get(field) not in ("", None, [])
    ]


def deleted_changes(before: dict, fields) -> list[dict]:
    """刪除：列出刪除前所有有內容的欄位（沒有 after）。"""
    return [
        {"field": field, "before": jsonable(before.get(field)), "after": None}
        for field in fields
        if before.get(field) not in ("", None, [])
    ]


def write_entry(
    cur, *, batch_id: str, actor_username: str, actor_name: str, action: str, entity: str, entity_id: str,
    label: str, version: int | None, project_name: str, changes: list[dict],
) -> None:
    cur.execute(
        """
        INSERT INTO audit_log(batch_id, actor_username, actor_name, action, entity, entity_id, entity_label,
                              entity_version, project_name, changes)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (batch_id, actor_username, actor_name, action, entity, entity_id, label, version, project_name,
         Json(changes, dumps=_dumps)),
    )


def _local_iso(value: datetime) -> str:
    return value.astimezone(ZoneInfo(config.timezone)).isoformat(timespec="seconds")


def recent_for_entity(cur, entity: str, entity_id: str, after_version: int | None, limit: int = 5) -> list[dict]:
    """某筆資料在某個版本之後被誰改過、改了哪些欄位（衝突提示用）。after_version 為空時取最近一筆。"""
    cur.execute(
        """
        SELECT actor_name, occurred_at, action, changes FROM audit_log
         WHERE entity = %s AND entity_id = %s AND (%s::integer IS NULL OR entity_version > %s::integer OR action = 'delete')
         ORDER BY id DESC LIMIT %s
        """,
        (entity, entity_id, after_version, after_version, limit),
    )
    return [
        {"by": row["actor_name"], "at": _local_iso(row["occurred_at"]), "action": row["action"],
         "fields": [change["field"] for change in row["changes"]]}
        for row in cur.fetchall()
    ]


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def list_entries(cur, *, limit: int, before: int | None, entity: str, actor: str, project: str, q: str) -> dict:
    """由新到舊分頁查詢。before 是上一頁最後一筆的 id（游標），不用 offset，資料持續新增也不會漏或重複。"""
    conditions, params = [], []
    if before:
        conditions.append("id < %s")
        params.append(before)
    if entity:
        conditions.append("entity = %s")
        params.append(entity)
    if actor:
        conditions.append("actor_username = %s")
        params.append(actor.lower())
    if project:
        conditions.append("project_name = %s")
        params.append(project)
    if q:
        conditions.append("(entity_label ILIKE %s OR project_name ILIKE %s OR actor_name ILIKE %s)")
        params.extend([_like(q)] * 3)
    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    # where 只由上面固定的條件字串組成，所有值都走參數。
    query = sql.SQL(
        "SELECT id, occurred_at, actor_username, actor_name, action, entity, entity_id, entity_label, "
        "entity_version, project_name, changes FROM audit_log {where} ORDER BY id DESC LIMIT %s"
    ).format(where=sql.SQL(where))
    cur.execute(query, (*params, limit + 1))
    rows = cur.fetchall()
    page, more = rows[:limit], len(rows) > limit
    entries = [
        {
            "id": row["id"], "at": _local_iso(row["occurred_at"]), "by": row["actor_name"] or row["actor_username"],
            "byUsername": row["actor_username"], "action": row["action"], "entity": row["entity"],
            "entityId": row["entity_id"], "label": row["entity_label"], "version": row["entity_version"],
            "project": row["project_name"], "changes": row["changes"],
        }
        for row in page
    ]
    return {"entries": entries, "next": page[-1]["id"] if more and page else None}


def purge(cur) -> int:
    """刪除超過一年的紀錄（保留期限寫在資料庫函式裡，這裡不能改）。回傳刪除筆數。"""
    cur.execute("SELECT purge_audit_log() AS removed")
    return cur.fetchone()["removed"]
