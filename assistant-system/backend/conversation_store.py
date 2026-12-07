import json
import uuid
from datetime import datetime

from . import database


def _row(row) -> dict:
    item = dict(row)
    for key, value in list(item.items()):
        if isinstance(value, (uuid.UUID, datetime)):
            item[key] = str(value)
    return item


def _title(question: str) -> str:
    compact = " ".join(question.split())
    return compact[:80] or "新對話"


def create_conversation(user_id: str, question: str) -> str:
    conversation_id = str(uuid.uuid4())
    message_id = str(uuid.uuid4())
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(
            "INSERT INTO conversations(id,user_id,title) VALUES (%s,%s,%s)",
            (conversation_id, user_id, _title(question)),
        )
        cur.execute(
            "INSERT INTO messages(id,conversation_id,role,content) VALUES (%s,%s,'user',%s)",
            (message_id, conversation_id, question),
        )
    return conversation_id


def append_user_message(conversation_id: str, user_id: str, question: str) -> bool:
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(
            "UPDATE conversations SET updated_at=now() WHERE id=%s AND user_id=%s RETURNING id",
            (conversation_id, user_id),
        )
        if not cur.fetchone():
            return False
        cur.execute(
            "INSERT INTO messages(id,conversation_id,role,content) VALUES (%s,%s,'user',%s)",
            (str(uuid.uuid4()), conversation_id, question),
        )
    return True


def list_conversations(user_id: str) -> list[dict]:
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(
            "SELECT id,title,created_at,updated_at FROM conversations "
            "WHERE user_id=%s ORDER BY updated_at DESC,id DESC",
            (user_id,),
        )
        return [_row(row) for row in cur.fetchall()]


def get_conversation(conversation_id: str, user_id: str) -> dict | None:
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(
            "SELECT id,title,created_at,updated_at FROM conversations WHERE id=%s AND user_id=%s",
            (conversation_id, user_id),
        )
        conversation = cur.fetchone()
        if not conversation:
            return None
        cur.execute(
            "SELECT m.id,m.role::text AS role,m.content,m.sources,m.state::text AS state,m.deep,m.processing,m.created_at,"
            "f.rating AS feedback FROM messages m "
            "LEFT JOIN answer_feedback f ON f.message_id=m.id AND f.user_id=%s "
            "WHERE m.conversation_id=%s ORDER BY m.created_at,m.id",
            (user_id, conversation_id),
        )
        result = _row(conversation)
        result["messages"] = [_row(row) for row in cur.fetchall()]
        return result


def history_for_answer(conversation_id: str, user_id: str) -> list[dict] | None:
    """只回已完成保存的 user/assistant 訊息；查不到或不屬於本人都回 None。assistant 的那幾則帶著當時的回答狀態
    （grounded／partial／general／not_found／unavailable），回答時要靠它分辨哪些前文是「有依據」的。"""
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute("SELECT 1 FROM conversations WHERE id=%s AND user_id=%s", (conversation_id, user_id))
        if not cur.fetchone():
            return None
        cur.execute(
            "SELECT role::text AS role,content,state::text AS state FROM messages "
            "WHERE conversation_id=%s ORDER BY created_at,id",
            (conversation_id,),
        )
        return [dict(row) for row in cur.fetchall()]


def save_assistant_result(
    conversation_id: str,
    user_id: str,
    content: str,
    sources: list[dict],
    state: str,
    deep: bool,
    processing: dict,
    collections_searched: int,
    duration_ms: int,
    first_token_ms: int | None = None,
    queue_ms: int | None = None,
    suggestion_id: str | None = None,
) -> str | None:
    """保存助理的回答與稽核；回傳這則回答的 id（畫面要用它送回饋），對話不存在或不是本人的就回 None。
    suggestion_id：員工是點了建議問題才問的，帶那顆建議問題的編號（之後回饋會歸到它身上）；自己打字提問為 None。"""
    message_id = str(uuid.uuid4())
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(
            "UPDATE conversations SET updated_at=now() WHERE id=%s AND user_id=%s RETURNING id",
            (conversation_id, user_id),
        )
        if not cur.fetchone():
            return None
        cur.execute(
            "INSERT INTO messages(id,conversation_id,role,content,sources,state,deep,processing,suggestion_id) "
            "VALUES (%s,%s,'assistant',%s,%s::jsonb,%s,%s,%s::jsonb,%s)",
            (message_id, conversation_id, content, json.dumps(sources), state, deep, json.dumps(processing), suggestion_id),
        )
        cur.execute(
            "INSERT INTO query_audit(user_id,conversation_id,collections_searched,state,deep,duration_ms,first_token_ms,queue_ms) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (user_id, conversation_id, collections_searched, state, deep, duration_ms, first_token_ms, queue_ms),
        )
    return message_id


def save_audit(
    conversation_id: str,
    user_id: str,
    state: str,
    deep: bool,
    collections_searched: int,
    duration_ms: int,
    failed: bool = False,
    queue_ms: int | None = None,
) -> None:
    """失敗（AI 或系統出錯、沒有產生回答）也記一筆不含內容的稽核，管理頁才算得出失敗率。"""
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(
            "INSERT INTO query_audit(user_id,conversation_id,collections_searched,state,deep,duration_ms,failed,queue_ms) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (user_id, conversation_id, collections_searched, state, deep, duration_ms, failed, queue_ms),
        )


def set_feedback(message_id: str, user_id: str, rating: str | None) -> bool:
    """對本人對話裡的一則助理回答按「有幫助」（helpful）或「沒幫助」（not_helpful）；rating 為 None 就是收回。
    不是本人的、不存在的、或不是助理回答的 id 一律回 False（呼叫端回 404，不洩漏是否存在）。只存評價，不存任何文字。"""
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(
            "SELECT m.state::text AS state, m.deep, m.suggestion_id FROM messages m JOIN conversations c ON c.id=m.conversation_id "
            "WHERE m.id=%s AND c.user_id=%s AND m.role='assistant'",
            (message_id, user_id),
        )
        message = cur.fetchone()
        if not message:
            return False
        if rating is None:
            cur.execute("DELETE FROM answer_feedback WHERE message_id=%s AND user_id=%s", (message_id, user_id))
        else:
            cur.execute(
                "INSERT INTO answer_feedback(message_id,user_id,rating,state,deep,suggestion_id) VALUES (%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (message_id) DO UPDATE SET rating=EXCLUDED.rating, updated_at=now()",
                (message_id, user_id, rating, message["state"], message["deep"], message["suggestion_id"]),
            )
    return True


TITLE_MAX = 60


def clean_title(title: str) -> str:
    """員工自己取的名稱：控制字元拿掉、連續空白合成一個、前後空白去掉。回空字串代表不能用。"""
    printable = "".join(ch if ch.isprintable() or ch.isspace() else " " for ch in str(title or ""))
    return " ".join(printable.split())


def rename_conversation(conversation_id: str, user_id: str, title: str) -> str | None:
    """改本人對話的名稱；回傳存下的名稱，不是本人的／不存在的／名稱不合規定回 None（呼叫端先檢查規定，這裡是最後一道）。
    只改名稱：updated_at 不動，所以清單順序、時間與自動刪除的日子都不變。"""
    cleaned = clean_title(title)
    if not cleaned or len(cleaned) > TITLE_MAX:
        return None
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(
            "UPDATE conversations SET title=%s WHERE id=%s AND user_id=%s RETURNING title",
            (cleaned, conversation_id, user_id),
        )
        row = cur.fetchone()
        return row["title"] if row else None


def delete_conversation(conversation_id: str, user_id: str) -> bool:
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute("DELETE FROM conversations WHERE id=%s AND user_id=%s RETURNING id", (conversation_id, user_id))
        return bool(cur.fetchone())


def delete_all_conversations(user_id: str) -> int:
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute("DELETE FROM conversations WHERE user_id=%s", (user_id,))
        return cur.rowcount


def purge_expired_conversations(retention_days: int) -> int | None:
    """刪除過期對話；拿不到 transaction advisory lock 表示另一個行程正在做，回 None。"""
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute("SELECT pg_try_advisory_xact_lock(hashtext(%s)) AS locked", ("assistant.retention",))
        if not cur.fetchone()["locked"]:
            return None
        cur.execute(
            "DELETE FROM conversations WHERE updated_at < now() - make_interval(days => %s)",
            (retention_days,),
        )
        deleted = cur.rowcount
        # 回饋不含任何內容，但也不必比對話活得更久。
        cur.execute(
            "DELETE FROM answer_feedback WHERE updated_at < now() - make_interval(days => %s)",
            (retention_days,),
        )
        return deleted
