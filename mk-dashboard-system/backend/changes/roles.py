"""角色（技能標籤：行政規劃、2D設計…）的新增、改名與刪除。只有主管能做。"""

from .. import audit_log
from .. import validators as v
from ..errors import ApiError
from .context import Context
from .lookup import require_role


def create(ctx: Context, op: dict) -> None:
    ctx.require_admin("新增角色")
    name = v.text(op.get("name"), "角色名稱", max_len=40, required=True)
    ctx.cur.execute(
        """
        INSERT INTO roles(name, sort_order)
        VALUES (%s, COALESCE((SELECT max(sort_order) + 1 FROM roles), 0))
        ON CONFLICT (name) DO NOTHING
        RETURNING name
        """,
        (name,),
    )
    if ctx.cur.fetchone():
        ctx.record("role", "create", name, name, audit_log.created_changes({"name": name}, ("name",)))


def rename(ctx: Context, op: dict) -> None:
    ctx.require_admin("修改角色名稱")
    old = v.text(op.get("from"), "原角色名稱", max_len=40, required=True)
    new = v.text(op.get("to"), "新角色名稱", max_len=40, required=True)
    if old == new:
        return
    ctx.cur.execute("SELECT 1 FROM roles WHERE name = %s", (new,))
    if ctx.cur.fetchone():
        raise ApiError("已有相同角色名稱", 409)
    require_role(ctx.cur, old)
    # 人員與任務的角色欄位以 ON UPDATE CASCADE 一起改名。
    ctx.cur.execute("UPDATE roles SET name = %s WHERE name = %s", (new, old))
    ctx.record("role", "update", new, new, audit_log.diff_changes({"name": old}, {"name": new}, ("name",)))


def delete(ctx: Context, op: dict) -> None:
    ctx.require_admin("刪除角色")
    name = v.text(op.get("name"), "角色名稱", max_len=40, required=True)
    cur = ctx.cur
    cur.execute("SELECT 1 FROM roles WHERE name = %s", (name,))
    if not cur.fetchone():
        return
    cur.execute("SELECT count(*) AS n FROM tasks WHERE role = %s", (name,))
    used = cur.fetchone()["n"]
    if used:
        raise ApiError(f"「{name}」還有 {used} 項任務在使用，請先把這些任務改成其他角色或刪除後再刪除", 409)
    cur.execute("SELECT count(*) AS n FROM member_roles WHERE role = %s", (name,))
    holders = cur.fetchone()["n"]
    cur.execute("DELETE FROM member_roles WHERE role = %s", (name,))
    cur.execute("DELETE FROM roles WHERE name = %s", (name,))
    changes = audit_log.deleted_changes({"name": name}, ("name",))
    if holders:
        changes.append({"field": "holders", "before": holders, "after": 0})
    ctx.record("role", "delete", name, name, changes)
