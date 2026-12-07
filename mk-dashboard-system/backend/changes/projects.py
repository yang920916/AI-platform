"""專案與行程。

  * 主管：建立、修改、刪除專案，指定專案負責人。
  * 專案負責人（一般成員身分）：只能調整自己專案的行程，專案本身的資料不能改。
"""

from psycopg2 import sql

from .. import audit_log
from .. import validators as v
from ..errors import ApiError
from .context import Context
from .lookup import data_of, person_id

FIELDS = (
    "name", "type", "company", "priority", "owner", "deliveryDate", "startDate", "endDate",
    "location", "description", "agenda",
)
# 畫面欄位 → 資料庫欄位（agenda 另外處理）。
_COLUMNS = {
    "name": "name", "type": "type", "company": "company", "priority": "priority", "owner": "owner_person_id",
    "deliveryDate": "delivery_date", "startDate": "start_date", "endDate": "end_date",
    "location": "location", "description": "description",
}


def _iso(value) -> str:
    return value.isoformat() if value else ""


def _load(cur, project_id: str) -> dict | None:
    cur.execute(
        """
        SELECT pr.*, o.username AS owner_username, o.display_name AS owner_name
          FROM projects pr LEFT JOIN people o ON o.id = pr.owner_person_id
         WHERE pr.id = %s
        """,
        (project_id,),
    )
    row = cur.fetchone()
    if row is None:
        return None
    cur.execute("SELECT event_date, event_time, title, note FROM project_agenda WHERE project_id = %s ORDER BY seq", (project_id,))
    agenda = [{"date": _iso(a["event_date"]), "time": a["event_time"], "title": a["title"], "note": a["note"]} for a in cur.fetchall()]
    row["view"] = {
        "name": row["name"], "type": row["type"], "company": row["company"], "priority": row["priority"],
        "owner": row["owner_name"] or "", "deliveryDate": _iso(row["delivery_date"]), "startDate": _iso(row["start_date"]),
        "endDate": _iso(row["end_date"]), "location": row["location"], "description": row["description"], "agenda": agenda,
    }
    return row


def _after_view(clean: dict) -> dict:
    return {
        "name": clean["name"], "type": clean["type"], "company": clean["company"], "priority": clean["priority"],
        "owner": clean["owner_name"], "deliveryDate": _iso(clean["delivery_date"]), "startDate": _iso(clean["start_date"]),
        "endDate": _iso(clean["end_date"]), "location": clean["location"], "description": clean["description"],
        "agenda": [
            {"date": _iso(item["event_date"]), "time": item["event_time"], "title": item["title"], "note": item["note"]}
            for item in clean["agenda"]
        ],
    }


def _replace_agenda(cur, project_id: str, agenda: list[dict]) -> None:
    cur.execute("DELETE FROM project_agenda WHERE project_id = %s", (project_id,))
    for item in agenda:
        cur.execute(
            "INSERT INTO project_agenda(project_id, event_date, event_time, title, note) VALUES (%s, %s, %s, %s, %s)",
            (project_id, item["event_date"], item["event_time"], item["title"], item["note"]),
        )


def upsert(ctx: Context, op: dict) -> None:
    cur = ctx.cur
    project_id = v.uuid_str(op.get("id"), "專案識別碼")
    clean = v.clean_project(data_of(op))
    owner_id = person_id(cur, clean["owner_name"])
    after = _after_view(clean)
    values = {
        "name": clean["name"], "type": clean["type"], "company": clean["company"], "priority": clean["priority"],
        "owner": owner_id, "deliveryDate": clean["delivery_date"], "startDate": clean["start_date"],
        "endDate": clean["end_date"], "location": clean["location"], "description": clean["description"],
    }
    cur.execute("SELECT 1 FROM projects WHERE name = %s AND id <> %s", (after["name"], project_id))
    if cur.fetchone():
        raise ApiError("已有相同名稱的專案", 409)

    existing = _load(cur, project_id)
    if existing is None:
        ctx.require_admin("建立專案")
        if ctx.stale(op, "project", project_id, None, after["name"]):
            return
        cur.execute(
            """
            INSERT INTO projects(id, name, type, company, priority, owner_person_id, delivery_date,
                                 start_date, end_date, location, description, updated_by, updated_by_name)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (project_id, *(values[field] for field in _COLUMNS), ctx.username, ctx.actor_name),
        )
        _replace_agenda(cur, project_id, clean["agenda"])
        ctx.record("project", "create", project_id, after["name"], audit_log.created_changes(after, FIELDS),
                   version=1, project_name=after["name"])
        return

    before = existing["view"]
    changed = [field for field in FIELDS if before[field] != after[field]]
    if not ctx.admin:
        if existing["owner_username"] != ctx.username:
            raise ApiError("只有主管或該專案的專案負責人可以修改這個專案的行程", 403)
        if any(field != "agenda" for field in changed):
            raise ApiError("專案資料只有主管可以修改（專案負責人只能調整行程與任務）", 403)
    if not changed:
        return
    if ctx.stale(op, "project", project_id, existing, before["name"]):
        return

    columns = [_COLUMNS[field] for field in changed if field in _COLUMNS]
    assignments = [f"{column} = %s" for column in columns] + [
        "version = version + 1", "updated_at = now()", "updated_by = %s", "updated_by_name = %s",
    ]
    # 欄位名稱來自 _COLUMNS 固定對照表，值一律走參數。
    statement = sql.SQL("UPDATE projects SET {} WHERE id = %s").format(sql.SQL(", ").join(sql.SQL(a) for a in assignments))
    cur.execute(statement, (*(values[field] for field in changed if field in _COLUMNS), ctx.username, ctx.actor_name, project_id))
    if "agenda" in changed:
        _replace_agenda(cur, project_id, clean["agenda"])
    ctx.record("project", "update", project_id, after["name"], audit_log.diff_changes(before, after, FIELDS),
               version=existing["version"] + 1, project_name=after["name"])


def delete(ctx: Context, op: dict) -> None:
    ctx.require_admin("刪除專案")
    project_id = v.uuid_str(op.get("id"), "專案識別碼")
    existing = _load(ctx.cur, project_id)
    if existing is None:
        return
    if ctx.stale(op, "project", project_id, existing, existing["name"]):
        return
    # 專案底下的任務與行程由資料庫外鍵一併刪除。
    ctx.cur.execute("DELETE FROM projects WHERE id = %s", (project_id,))
    ctx.record("project", "delete", project_id, existing["name"], audit_log.deleted_changes(existing["view"], FIELDS),
               version=existing["version"] + 1, project_name=existing["name"])
