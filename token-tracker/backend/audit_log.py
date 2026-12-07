"""稽核紀錄（企劃書 3.6）：只新增、只讀。

應用程式的資料庫帳號沒有修改與刪除這張表的權限（migrations/0001_init.sql），所以連本系統自己
也改不了、刪不掉；超過一年的紀錄由資料庫端固定的 purge_old_audit() 清除。
"""

from . import database
from .database import cursor

ACTION_LABELS = {
    "linked": "連結帳號",
    "rotated": "更換連結碼",
    "unlinked": "斷開連結",
    "admin_disabled": "管理者停用",
    "auth_failed": "授權失效",
    "access_revoked": "失去權限，自動清除",
}


def record(cur, actor: str, action: str, owner_username: str, account_id=None, account_label: str = "", detail: str = "") -> None:
    """在呼叫端的交易裡寫一筆；操作與紀錄要嘛一起成功、要嘛一起失敗。"""
    cur.execute(
        "INSERT INTO audit_log (actor, action, owner_username, account_id, account_label, detail) VALUES (%s, %s, %s, %s, %s, %s)",
        (actor, action, owner_username, str(account_id) if account_id else None, account_label[:80], detail[:300]),
    )


def list_entries(limit: int = 50, offset: int = 0) -> dict:
    limit = max(1, min(200, limit))
    offset = max(0, offset)
    with database.transaction() as conn, cursor(conn) as cur:
        cur.execute("SELECT count(*) AS total FROM audit_log")
        total = cur.fetchone()["total"]
        cur.execute(
            "SELECT id, at, actor, action, owner_username, account_id, account_label, detail FROM audit_log ORDER BY at DESC, id DESC LIMIT %s OFFSET %s",
            (limit, offset),
        )
        rows = cur.fetchall()
    entries = [
        {
            "id": row["id"],
            "at": int(row["at"].timestamp()),
            "actor": row["actor"],
            "action": row["action"],
            "action_label": ACTION_LABELS.get(row["action"], row["action"]),
            "owner_username": row["owner_username"],
            "account_id": str(row["account_id"]) if row["account_id"] else None,
            "account_label": row["account_label"],
            "detail": row["detail"],
        }
        for row in rows
    ]
    return {"total": total, "entries": entries}


def purge_old() -> int:
    """呼叫資料庫端的固定函式：只會刪超過一年的紀錄。"""
    with database.transaction() as conn, cursor(conn) as cur:
        cur.execute("SELECT purge_old_audit() AS removed")
        return cur.fetchone()["removed"]
