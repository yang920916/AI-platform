"""任務。

  * 主管：全部可以。
  * 專案負責人：管理自己專案內的任務（新增、分派、修改、刪除），不能搬去別人的專案。
  * 任務負責人（不是主管、也不是專案負責人）：只能更新自己任務的狀態、進度與目前重點。
任務只能指派給有該任務角色（技能）的成員；匯入的舊資料與沒有改動負責人、角色的任務不受影響。
星星由伺服器依規則計算（截止日前才完成），畫面送來的星星數不採用（匯入資料除外）。
"""

from psycopg2 import sql

from .. import audit_log
from .. import validators as v
from ..errors import ApiError
from .context import Context
from .lookup import data_of, person_id, project_by_name, require_role


def _require_skill(cur, owner_id: str | None, owner_name: str, role: str) -> None:
    """任務只能指派給有該技能的成員（技能就是任務的負責角色）。"""
    if not owner_id:
        return
    cur.execute("SELECT 1 FROM member_roles WHERE person_id = %s AND role = %s", (owner_id, role))
    if not cur.fetchone():
        raise ApiError(f"「{owner_name}」沒有「{role}」這項技能，不能指派這項任務；請先到後台設定的成員主檔加上技能", 422)

EARLY_FINISH_STARS = 5
FIELDS = ("project", "title", "role", "owner", "status", "progress", "due", "focus", "stars")
_COLUMNS = {
    "project": "project_id", "title": "title", "role": "role", "owner": "owner_person_id", "status": "status",
    "progress": "progress", "due": "due_date", "focus": "focus", "stars": "stars",
}
# 任務負責人不能改的欄位。
_OWNER_LOCKED = ("project", "title", "role", "owner", "due")


def _iso(value) -> str:
    return value.isoformat() if value else ""


def _load(cur, task_id: str) -> dict | None:
    cur.execute(
        """
        SELECT t.*, pr.name AS project_name, po.username AS project_owner_username,
               oo.username AS owner_username, oo.display_name AS owner_name
          FROM tasks t
          JOIN projects pr ON pr.id = t.project_id
          LEFT JOIN people po ON po.id = pr.owner_person_id
          LEFT JOIN people oo ON oo.id = t.owner_person_id
         WHERE t.id = %s
        """,
        (task_id,),
    )
    row = cur.fetchone()
    if row is None:
        return None
    row["view"] = {
        "project": row["project_name"], "title": row["title"], "role": row["role"], "owner": row["owner_name"] or "",
        "status": row["status"], "progress": row["progress"], "due": _iso(row["due_date"]), "focus": row["focus"],
        "stars": row["stars"],
    }
    return row


def upsert(ctx: Context, op: dict) -> None:
    cur = ctx.cur
    task_id = v.uuid_str(op.get("id"), "任務識別碼")
    data = data_of(op)
    clean = v.clean_task(data)
    project = project_by_name(cur, clean["project_name"])
    require_role(cur, clean["role"])
    values = {
        "project": str(project["id"]), "title": clean["title"], "role": clean["role"],
        "owner": person_id(cur, clean["owner_name"]), "status": clean["status"], "progress": clean["progress"],
        "due": clean["due_date"], "focus": clean["focus"],
    }
    after = {
        "project": clean["project_name"], "title": clean["title"], "role": clean["role"], "owner": clean["owner_name"],
        "status": clean["status"], "progress": clean["progress"], "due": _iso(clean["due_date"]), "focus": clean["focus"],
    }

    existing = _load(cur, task_id)
    if existing is None:
        if not (ctx.admin or project["owner_username"] == ctx.username):
            raise ApiError("只有主管或該專案的專案負責人可以新增任務", 403)
        if ctx.stale(op, "task", task_id, None, after["title"]):
            return
        if not ctx.trusted:
            _require_skill(cur, values["owner"], clean["owner_name"], clean["role"])
        stars = v.integer(data.get("stars", 0), "星星數", low=0, high=1000) if ctx.trusted else 0
        after["stars"] = stars
        cur.execute(
            """
            INSERT INTO tasks(id, project_id, title, role, owner_person_id, status, progress, due_date, focus, stars,
                              updated_by, updated_by_name)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (task_id, *(values[field] for field in ("project", "title", "role", "owner", "status", "progress", "due", "focus")),
             stars, ctx.username, ctx.actor_name),
        )
        ctx.record("task", "create", task_id, after["title"], audit_log.created_changes(after, FIELDS),
                   version=1, project_name=after["project"])
        return

    before = existing["view"]
    if ctx.admin:
        pass
    elif existing["project_owner_username"] == ctx.username and project["owner_username"] == ctx.username:
        pass
    elif existing["owner_username"] == ctx.username:
        if any(before[field] != after[field] for field in _OWNER_LOCKED):
            raise ApiError("您只能更新自己任務的狀態、進度與目前重點；其他欄位請洽主管或專案負責人", 403)
    else:
        raise ApiError("您沒有修改這項任務的權限", 403)

    stars = existing["stars"]
    if ctx.trusted and "stars" in data:
        stars = v.integer(data["stars"], "星星數", low=0, high=1000)
    elif (
        after["status"] == "done"
        and before["status"] != "done"
        and clean["due_date"] is not None
        and ctx.today < clean["due_date"]
    ):
        # 星星一律由伺服器依規則計算（截止日前才完成），畫面送來的星星數不採用。
        stars = existing["stars"] + EARLY_FINISH_STARS
    after["stars"] = stars
    values["stars"] = stars

    changed = [field for field in FIELDS if before[field] != after[field]]
    if not changed:
        return
    if not ctx.trusted and ("owner" in changed or "role" in changed):
        _require_skill(cur, values["owner"], clean["owner_name"], clean["role"])  # 沒動到負責人與角色的舊資料不受影響
    if ctx.stale(op, "task", task_id, existing, before["title"]):
        return
    assignments = [f"{_COLUMNS[field]} = %s" for field in changed] + [
        "version = version + 1", "updated_at = now()", "updated_by = %s", "updated_by_name = %s",
    ]
    # 欄位名稱來自 _COLUMNS 固定對照表，值一律走參數。
    statement = sql.SQL("UPDATE tasks SET {} WHERE id = %s").format(sql.SQL(", ").join(sql.SQL(a) for a in assignments))
    cur.execute(statement, (*(values[field] for field in changed), ctx.username, ctx.actor_name, task_id))
    ctx.record("task", "update", task_id, after["title"], audit_log.diff_changes(before, after, FIELDS),
               version=existing["version"] + 1, project_name=after["project"])


def delete(ctx: Context, op: dict) -> None:
    task_id = v.uuid_str(op.get("id"), "任務識別碼")
    existing = _load(ctx.cur, task_id)
    if existing is None:
        return
    if not (ctx.admin or existing["project_owner_username"] == ctx.username):
        raise ApiError("只有主管或該專案的專案負責人可以刪除任務", 403)
    if ctx.stale(op, "task", task_id, existing, existing["title"]):
        return
    ctx.cur.execute("DELETE FROM tasks WHERE id = %s", (task_id,))
    ctx.record("task", "delete", task_id, existing["title"], audit_log.deleted_changes(existing["view"], FIELDS),
               version=existing["version"] + 1, project_name=existing["project_name"])
