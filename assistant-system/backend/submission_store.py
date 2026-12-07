"""助理代送的送出紀錄（V2）：員工自己按「確認送出」交給管理部的那一則。

這張表是助理後台唯一存著員工文字的地方，而且只有員工確認送出的內容（問題、補充說明）。其他地方——統計、設定、按鈕——
都看不到任何員工的問題或回答，admin_store 也不碰對話資料表。讀「員工自己的對話」只發生在員工本人送出的那一刻
（message_for_submit：只回屬於本人的助理回答和它前面的問題）。
"""

import uuid
from datetime import datetime

from . import database
from .config import config

COLUMNS = (
    "id, user_id, username, display_name, message_id, question, note, result, status, error, attempts, "
    "todo_card_id, todo_board_id, todo_board_title, todo_card_deleted_at, suggested_department, created_at, sent_at"
)


def _row(row) -> dict:
    item = dict(row)
    for key, value in list(item.items()):
        if isinstance(value, (uuid.UUID, datetime)):
            item[key] = str(value) if isinstance(value, uuid.UUID) else value.isoformat()
    return item


def message_for_submit(message_id: str, user_id: str) -> dict | None:
    """本人的一則助理回答，連同它前面那個員工的問題。別人的、不存在的、員工自己的問題都回 None（呼叫端回 404，不洩漏是否存在）。"""
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(
            "SELECT m.id, m.state::text AS state, m.conversation_id, "
            "(SELECT u.content FROM messages u WHERE u.conversation_id = m.conversation_id AND u.role = 'user' "
            "   AND (u.created_at, u.id) <= (m.created_at, m.id) ORDER BY u.created_at DESC, u.id DESC LIMIT 1) AS question "
            "FROM messages m JOIN conversations c ON c.id = m.conversation_id "
            "WHERE m.id = %s AND c.user_id = %s AND m.role = 'assistant'",
            (message_id, user_id),
        )
        row = cur.fetchone()
        return _row(row) if row else None


def get_by_message(message_id: str, user_id: str) -> dict | None:
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(f"SELECT {COLUMNS} FROM submissions WHERE message_id = %s AND user_id = %s", (message_id, user_id))
        row = cur.fetchone()
        return _row(row) if row else None


def submissions_for(message_ids: list[str], user_id: str) -> dict[str, dict]:
    """對話載入時用：這些回答各自送出的狀態。"""
    if not message_ids:
        return {}
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(
            "SELECT message_id, status, sent_at FROM submissions WHERE user_id = %s AND message_id = ANY(%s::uuid[])",
            (user_id, message_ids),
        )
        return {str(row["message_id"]): {"status": row["status"], "sent_at": row["sent_at"].isoformat() if row["sent_at"] else None}
                for row in cur.fetchall()}


def start_attempt(*, user_id: str, username: str, display_name: str, message_id: str, question: str, note: str, result: str,
                  suggested_department: str = "") -> dict:
    """送出之前先記下這次要送的內容（狀態先是「失敗」，真的送成了才改成已送出）：就算中途連線中斷，後台也看得到有這一筆，
    員工再按一次沿用同一個編號重送。已經送成的原樣回傳（不重送）；失敗過的更新補充說明並把次數加一。
    同一則回答同時進來兩個請求也不會撞到唯一鍵：後到的等前一個交易結束，改走「已存在」的路。"""
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(
            "INSERT INTO submissions (id, user_id, username, display_name, message_id, question, note, result, suggested_department, status, error) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'failed','尚未送出完成') ON CONFLICT (message_id) DO NOTHING "
            f"RETURNING {COLUMNS}",
            (str(uuid.uuid4()), user_id, username, display_name, message_id, question, note, result, suggested_department),
        )
        row = cur.fetchone()
        if row is not None:
            return _row(row)
        cur.execute(f"SELECT {COLUMNS} FROM submissions WHERE message_id = %s FOR UPDATE", (message_id,))
        row = cur.fetchone()
        if row["status"] == "sent":
            return _row(row)
        cur.execute(
            "UPDATE submissions SET note = %s, suggested_department = %s, attempts = attempts + 1, "
            f"error = '尚未送出完成' WHERE id = %s RETURNING {COLUMNS}",
            (note, suggested_department, row["id"]),
        )
        return _row(cur.fetchone())


def mark_sent(submission_id: str, card_id: int | None, board_id: int | None, board_title: str, suggested_department: str = "") -> dict:
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(
            "UPDATE submissions SET status = 'sent', error = '', sent_at = COALESCE(sent_at, now()), "
            "todo_card_id = %s, todo_board_id = %s, todo_board_title = %s, suggested_department = %s "
            f"WHERE id = %s RETURNING {COLUMNS}",
            (card_id, board_id, board_title, suggested_department, submission_id),
        )
        return _row(cur.fetchone())


def mark_failed(submission_id: str, error: str) -> None:
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute("UPDATE submissions SET status = 'failed', error = %s WHERE id = %s AND status <> 'sent'", (error[:300], submission_id))


def record_deleted_cards(submission_ids: list[str]) -> dict[str, str]:
    """留存確認時間，原送出狀態、卡片編號與問題內容仍留在歷史。"""
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(
            "UPDATE submissions SET todo_card_deleted_at = COALESCE(todo_card_deleted_at, now()) "
            "WHERE status = 'sent' AND id = ANY(%s::uuid[]) RETURNING id, todo_card_deleted_at",
            (submission_ids,),
        )
        return {str(row["id"]): row["todo_card_deleted_at"].isoformat() for row in cur.fetchall()}


def list_for_admin(status: str | None, days: int | None, limit: int, offset: int) -> dict:
    """後台「送出紀錄」：新的在前。days 為 None 代表不限期間。"""
    where, params = ["true"], []
    if status in ("sent", "failed"):
        where.append("status = %s")
        params.append(status)
    if days:
        where.append("created_at >= (date_trunc('day', now() AT TIME ZONE %s) - make_interval(days => %s)) AT TIME ZONE %s")
        params += [config.timezone, days - 1, config.timezone]
    clause = " AND ".join(where)
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(f"SELECT count(*) AS total, count(*) FILTER (WHERE status = 'sent') AS sent, count(*) FILTER (WHERE status = 'failed') AS failed FROM submissions WHERE {clause}", params)
        counts = dict(cur.fetchone())
        cur.execute(
            f"SELECT {COLUMNS} FROM submissions WHERE {clause} ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
            [*params, limit, offset],
        )
        items = [_row(row) for row in cur.fetchall()]
    # 後台列表不需要員工的內部使用者編號
    for item in items:
        item.pop("user_id", None)
    return {"items": items, "total": int(counts["total"]), "sent": int(counts["sent"]), "failed": int(counts["failed"])}


def purge_expired(retention_days: int) -> int:
    """刪除過期的送出紀錄（TODO 上的卡片不受影響）。"""
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute("DELETE FROM submissions WHERE created_at < now() - make_interval(days => %s)", (retention_days,))
        return cur.rowcount
