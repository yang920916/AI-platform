"""按鈕目錄、綁定與點擊統計的資料庫存取（V1-S6）。管理頁寫入，回答時只讀；點擊統計只存「哪顆、哪天、幾次」。"""

from . import database
from .buttons import MAX_BINDINGS, MAX_CATALOG_BUTTONS, ButtonError
from .config import config

BUTTON_COLUMNS = "id, name, url, required_role, enabled, position"


def catalog() -> tuple[list[dict], list[dict]]:
    """回答時用：全部按鈕與綁定（資料很少，一次讀完）。"""
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(f"SELECT {BUTTON_COLUMNS} FROM buttons ORDER BY position, id")
        buttons = [dict(row) for row in cur.fetchall()]
        cur.execute("SELECT id, button_id, system, collection_key, external_ref FROM button_bindings ORDER BY id")
        bindings = [dict(row) for row in cur.fetchall()]
    return buttons, bindings


def admin_view(days: int) -> dict:
    """管理頁用：按鈕、各自的綁定與最近 days 天的點擊次數，以及指向不存在按鈕的綁定。"""
    buttons, bindings = catalog()
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(
            "SELECT button_id, sum(clicks)::int AS clicks FROM button_clicks "
            "WHERE day > (now() AT TIME ZONE %s)::date - %s GROUP BY button_id",
            (config.timezone, days),
        )
        clicks = {row["button_id"]: row["clicks"] for row in cur.fetchall()}
    by_button: dict[str, list[dict]] = {}
    known = {b["id"] for b in buttons}
    orphans = []
    for binding in bindings:
        if binding["button_id"] in known:
            by_button.setdefault(binding["button_id"], []).append(binding)
        else:
            orphans.append(binding)
    for button in buttons:
        button["bindings"] = by_button.get(button["id"], [])
        button["clicks"] = clicks.get(button["id"], 0)
    return {"days": days, "buttons": buttons, "orphan_bindings": orphans}


def upsert(button_id: str, name: str, url: str, required_role: str, enabled: bool, updated_by: str) -> bool:
    """新增或修改；回傳 True＝新增。按鈕數量有上限。"""
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute("SELECT 1 FROM buttons WHERE id = %s", (button_id,))
        exists = cur.fetchone() is not None
        if not exists:
            cur.execute("SELECT count(*) AS n, COALESCE(max(position) + 1, 0) AS next FROM buttons")
            row = cur.fetchone()
            if row["n"] >= MAX_CATALOG_BUTTONS:
                raise ButtonError(f"按鈕最多 {MAX_CATALOG_BUTTONS} 顆，請先刪除用不到的")
            cur.execute(
                "INSERT INTO buttons (id, name, url, required_role, enabled, position, updated_by) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                (button_id, name, url, required_role, enabled, row["next"], updated_by),
            )
        else:
            cur.execute(
                "UPDATE buttons SET name=%s, url=%s, required_role=%s, enabled=%s, updated_by=%s, updated_at=now() WHERE id=%s",
                (name, url, required_role, enabled, updated_by, button_id),
            )
        return not exists


def delete(button_id: str) -> bool:
    """刪除按鈕。它的綁定不會跟著消失（回答不顯示、管理頁標出「按鈕已不存在」），之後用同一個代號重建就自動恢復。"""
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute("DELETE FROM buttons WHERE id = %s RETURNING id", (button_id,))
        return cur.fetchone() is not None


def add_binding(button_id: str, system: str, collection_key: str, external_ref: str) -> bool:
    """回傳 True＝新增、False＝本來就有。按鈕必須存在（管理頁只能綁存在的按鈕）。"""
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute("SELECT 1 FROM buttons WHERE id = %s", (button_id,))
        if cur.fetchone() is None:
            raise ButtonError("找不到這顆按鈕")
        cur.execute("SELECT count(*) AS n FROM button_bindings")
        if cur.fetchone()["n"] >= MAX_BINDINGS:
            raise ButtonError(f"綁定最多 {MAX_BINDINGS} 筆，請先刪除用不到的")
        cur.execute(
            "INSERT INTO button_bindings (button_id, system, collection_key, external_ref) VALUES (%s,%s,%s,%s) "
            "ON CONFLICT (button_id, system, collection_key, external_ref) DO NOTHING RETURNING id",
            (button_id, system, collection_key, external_ref),
        )
        return cur.fetchone() is not None


def delete_binding(binding_id: int) -> bool:
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute("DELETE FROM button_bindings WHERE id = %s RETURNING id", (binding_id,))
        return cur.fetchone() is not None


def record_click(button_id: str) -> bool:
    """今天這顆按鈕的點擊次數加一；按鈕不存在回 False。只存次數，不存是誰點的。"""
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute("SELECT 1 FROM buttons WHERE id = %s", (button_id,))
        if cur.fetchone() is None:
            return False
        cur.execute(
            "INSERT INTO button_clicks (day, button_id, clicks) VALUES ((now() AT TIME ZONE %s)::date, %s, 1) "
            "ON CONFLICT (day, button_id) DO UPDATE SET clicks = button_clicks.clicks + 1",
            (config.timezone, button_id),
        )
        return True
