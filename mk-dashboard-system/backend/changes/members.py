"""成員主檔：姓名、綽號、公司帳號與技能。只有主管能改。

一個成員就是一筆資料（技能是這筆資料裡的清單）。員工身分以中央 IAM 為主人，這裡只存帳號、姓名與綽號。
畫面上與任務、人力配置互相參照的名稱（display_name）= 有綽號用綽號，沒有就用姓名。

技能就是「角色」：拿掉成員的某項技能時，他在這項技能下負責的任務會自動改為「未指派」
（任務的負責人一定要有該任務角色的技能）。
"""

from .. import audit_log
from .. import validators as v
from ..errors import ApiError
from .context import Context
from .lookup import data_of, require_role

FIELDS = ("fullName", "nickname", "username", "skills")
MAX_SKILLS = 200


def _skills_of(cur, person_id: str) -> list[str]:
    cur.execute(
        """
        SELECT mr.role FROM member_roles mr JOIN roles r ON r.name = mr.role
         WHERE mr.person_id = %s ORDER BY r.sort_order, r.created_at, r.name
        """,
        (person_id,),
    )
    return [row["role"] for row in cur.fetchall()]


def _clean_skills(value) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_SKILLS:
        raise ApiError("技能格式不正確")
    return list(dict.fromkeys(v.text(item, "技能", max_len=40, required=True) for item in value))


def _label(view: dict) -> str:
    return view["nickname"] or view["fullName"]


def upsert(ctx: Context, op: dict) -> None:
    ctx.require_admin("管理成員主檔")
    cur = ctx.cur
    person_id = v.uuid_str(op.get("id"), "成員識別碼")
    data = data_of(op)
    full_name = v.text(data.get("fullName"), "姓名", max_len=40)
    nickname = v.text(data.get("nickname"), "綽號", max_len=40)
    if not full_name and not nickname:
        raise ApiError("姓名與綽號至少要填一個")
    username = v.username(data.get("username"), "公司帳號（工號）", required=True)
    skills = _clean_skills(data.get("skills"))
    for skill in skills:
        require_role(cur, skill)
    display_name = nickname or full_name
    after = {"fullName": full_name, "nickname": nickname, "username": username, "skills": []}

    cur.execute("SELECT id, username, display_name, full_name, nickname FROM people WHERE id = %s", (person_id,))
    existing = cur.fetchone()

    cur.execute("SELECT id FROM people WHERE username = %s AND id <> %s", (username, person_id))
    if cur.fetchone():
        raise ApiError(f"帳號 {username} 已經登記給其他成員", 409)
    cur.execute("SELECT id FROM people WHERE display_name = %s AND id <> %s", (display_name, person_id))
    if cur.fetchone():
        raise ApiError(f"已有成員使用「{display_name}」這個名稱，請改用不同的綽號或姓名", 409)

    if existing is None:
        cur.execute(
            "INSERT INTO people(id, username, display_name, full_name, nickname, updated_by) VALUES (%s, %s, %s, %s, %s, %s)",
            (person_id, username, display_name, full_name, nickname, ctx.username),
        )
        for skill in skills:
            cur.execute("INSERT INTO member_roles(person_id, role) VALUES (%s, %s)", (person_id, skill))
        after["skills"] = _skills_of(cur, person_id)
        ctx.record("member", "create", person_id, _label(after), audit_log.created_changes(after, FIELDS))
        return

    before = {
        "fullName": existing["full_name"], "nickname": existing["nickname"], "username": existing["username"],
        "skills": _skills_of(cur, person_id),
    }
    old_skills = set(before["skills"])
    removed = [skill for skill in before["skills"] if skill not in skills]
    added = [skill for skill in skills if skill not in old_skills]

    if (before["fullName"], before["nickname"], before["username"]) != (full_name, nickname, username):
        cur.execute(
            """
            UPDATE people SET username = %s, display_name = %s, full_name = %s, nickname = %s,
                              updated_at = now(), updated_by = %s
             WHERE id = %s
            """,
            (username, display_name, full_name, nickname, ctx.username, person_id),
        )
    for skill in removed:
        cur.execute("DELETE FROM member_roles WHERE person_id = %s AND role = %s", (person_id, skill))
    for skill in added:
        cur.execute("INSERT INTO member_roles(person_id, role) VALUES (%s, %s)", (person_id, skill))
    if removed:
        _unassign_tasks(ctx, person_id, existing["display_name"], removed)

    after["skills"] = _skills_of(cur, person_id)
    changes = audit_log.diff_changes(before, after, FIELDS)
    if changes:
        ctx.record("member", "update", person_id, _label(after), changes)


def _unassign_tasks(ctx: Context, person_id: str, owner_name: str, removed: list[str]) -> None:
    """成員失去某項技能後，他在這項技能下負責的任務改為未指派（版本號加一，操作紀錄逐筆留下）。"""
    cur = ctx.cur
    cur.execute(
        """
        UPDATE tasks t
           SET owner_person_id = NULL, version = t.version + 1, updated_at = now(), updated_by = %s, updated_by_name = %s
          FROM projects pr
         WHERE pr.id = t.project_id AND t.owner_person_id = %s AND t.role = ANY(%s)
        RETURNING t.id, t.title, t.version, pr.name AS project_name
        """,
        (ctx.username, ctx.actor_name, person_id, removed),
    )
    for row in cur.fetchall():
        ctx.record(
            "task", "update", str(row["id"]), row["title"],
            [{"field": "owner", "before": owner_name, "after": ""}],
            version=row["version"], project_name=row["project_name"],
        )


def delete(ctx: Context, op: dict) -> None:
    ctx.require_admin("刪除成員")
    cur = ctx.cur
    person_id = v.uuid_str(op.get("id"), "成員識別碼")
    cur.execute("SELECT id, username, display_name, full_name, nickname FROM people WHERE id = %s", (person_id,))
    row = cur.fetchone()
    if not row:
        return
    before = {
        "fullName": row["full_name"], "nickname": row["nickname"], "username": row["username"],
        "skills": _skills_of(cur, person_id),
    }
    # 他負責的任務與專案會自動改為「未指派」（資料庫外鍵 ON DELETE SET NULL）；技能對應一併刪除。
    cur.execute("DELETE FROM people WHERE id = %s", (person_id,))
    ctx.record("member", "delete", person_id, _label(before), audit_log.deleted_changes(before, FIELDS))
