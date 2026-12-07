"""人力／職掌配置（每位成員的工作品項與比例）。全員可看，只有主管能改。"""

from psycopg2.extras import Json

from .. import audit_log
from .. import validators as v
from .context import Context
from .lookup import data_of

FIELDS = ("role", "color", "work", "added", "note", "brands")


def _load(cur, name: str) -> dict | None:
    cur.execute("SELECT * FROM responsibility_profiles WHERE name = %s", (name,))
    row = cur.fetchone()
    if row is not None:
        row["view"] = {field: row[field] for field in FIELDS}
    return row


def upsert(ctx: Context, op: dict) -> None:
    ctx.require_admin("修改人力／職掌配置")
    cur = ctx.cur
    clean = v.clean_profile(data_of(op))
    name = clean["name"]
    after = {field: clean[field] for field in FIELDS}
    existing = _load(cur, name)

    if existing is None:
        if ctx.stale(op, "responsibility", name, None, name):
            return
        cur.execute(
            """
            INSERT INTO responsibility_profiles(name, role, color, work, added, note, brands, updated_by, updated_by_name)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (name, clean["role"], clean["color"], Json(clean["work"]), Json(clean["added"]), clean["note"],
             Json(clean["brands"]), ctx.username, ctx.actor_name),
        )
        ctx.record("responsibility", "create", name, name, audit_log.created_changes(after, FIELDS), version=1)
        return

    before = existing["view"]
    if before == after:
        return
    if ctx.stale(op, "responsibility", name, existing, name):
        return
    cur.execute(
        """
        UPDATE responsibility_profiles
           SET role = %s, color = %s, work = %s, added = %s, note = %s, brands = %s,
               version = version + 1, updated_at = now(), updated_by = %s, updated_by_name = %s
         WHERE name = %s
        """,
        (clean["role"], clean["color"], Json(clean["work"]), Json(clean["added"]), clean["note"],
         Json(clean["brands"]), ctx.username, ctx.actor_name, name),
    )
    ctx.record("responsibility", "update", name, name, audit_log.diff_changes(before, after, FIELDS),
               version=existing["version"] + 1)


def delete(ctx: Context, op: dict) -> None:
    ctx.require_admin("刪除人力／職掌配置")
    name = v.text(op.get("name"), "姓名", max_len=40, required=True)
    existing = _load(ctx.cur, name)
    if existing is None:
        return
    if ctx.stale(op, "responsibility", name, existing, name):
        return
    ctx.cur.execute("DELETE FROM responsibility_profiles WHERE name = %s", (name,))
    ctx.record("responsibility", "delete", name, name, audit_log.deleted_changes(existing["view"], FIELDS),
               version=existing["version"] + 1)
