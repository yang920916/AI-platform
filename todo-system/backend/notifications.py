"""站內通知：@提及、回覆、表情、卡片成員的卡片變動與新留言。

寫入（notify_*）都在呼叫端的寫入交易裡完成（傳進來的 cur），所以「留言成功」與「通知產生」同生共死。
讀取（list_for／unread_count／mark_read）是個人操作：範圍永遠是 session 裡的本人，而且一律依「本人現在看不看得到
那張卡片所在的看板」過濾——通知只存「誰做了什麼」，不存標題；看板改成僅管理部後，一般同仁不會再從通知看到任何資訊。
"""

import re

from .database import cursor, transaction

# 留言裡的 @提及：@[顯示名稱](u:帳號)（編輯器的提及選單會插入這個寫法；畫面上渲染成 @顯示名稱）。
MENTION = re.compile(r"@\[([^\]\n]{1,60})\]\(u:([A-Za-z0-9._@-]{1,100})\)")
MAX_MENTIONS = 20
COALESCE_MINUTES = 10
KEEP_DAYS = 90


def mentioned_usernames(body: str) -> list[str]:
    seen: list[str] = []
    for _name, username in MENTION.findall(body or ""):
        username = username.lower()
        if username not in seen:
            seen.append(username)
        if len(seen) >= MAX_MENTIONS:
            break
    return seen


def _notify(cur, username: str, kind: str, card_id: int, actor: dict, message: str, comment_id: int | None = None, coalesce: bool = False) -> None:
    username = (username or "").strip().lower()
    if not username or username == actor["username"].strip().lower():
        return  # 自己做的事不用通知自己
    if coalesce:
        cur.execute(
            "UPDATE notifications SET count = count + 1, message = %s, actor_username = %s, actor_name = %s, created_at = now() "
            "WHERE id = (SELECT id FROM notifications WHERE username = %s AND card_id = %s AND kind = %s AND read_at IS NULL "
            "AND created_at > now() - make_interval(mins => %s) ORDER BY created_at DESC LIMIT 1)",
            (message, actor["username"], actor["name"], username, card_id, kind, COALESCE_MINUTES),
        )
        if cur.rowcount:
            return
    cur.execute(
        "INSERT INTO notifications (username, kind, card_id, comment_id, actor_username, actor_name, message) VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (username, kind, card_id, comment_id, actor["username"], actor["name"], message[:300]),
    )


def _members(cur, card_id: int) -> list[str]:
    cur.execute("SELECT username FROM card_members WHERE card_id = %s", (card_id,))
    return [row["username"] for row in cur.fetchall()]


def notify_card_change(cur, card_id: int, actor: dict, message: str) -> None:
    """卡片有變動：通知這張卡片的成員（做這個變動的人本身除外）。連續的變動合併成一則。"""
    for username in _members(cur, card_id):
        _notify(cur, username, "change", card_id, actor, message, coalesce=True)


def notify_comment(cur, actor: dict, card_id: int, comment_id: int, body: str, parent_author: str | None) -> None:
    """新留言：@到的人、被回覆的人、卡片成員，各收一則（同一個人只收最具體的那一則）。"""
    notified: set[str] = set()
    for username in mentioned_usernames(body):
        _notify(cur, username, "mention", card_id, actor, "在留言中提到了你", comment_id)
        notified.add(username)
    parent_author = (parent_author or "").strip().lower()
    if parent_author and parent_author not in notified:
        _notify(cur, parent_author, "reply", card_id, actor, "回覆了你的留言", comment_id)
        notified.add(parent_author)
    for username in _members(cur, card_id):
        if username not in notified:
            _notify(cur, username, "comment", card_id, actor, "在卡片上留言", comment_id, coalesce=True)


def notify_edited_comment(cur, actor: dict, card_id: int, comment_id: int, old_body: str, new_body: str) -> None:
    """編輯留言時，只通知「這次新加上去」的 @提及（之前已經提醒過的人不會再被提醒一次）。"""
    already = set(mentioned_usernames(old_body))
    for username in mentioned_usernames(new_body):
        if username not in already:
            _notify(cur, username, "mention", card_id, actor, "在留言中提到了你", comment_id)


def notify_reaction(cur, actor: dict, card_id: int, comment_id: int, author: str, emoji: str) -> None:
    """有人對你的留言表達表情。同一個人對同一則留言的同一個表情只通知一次（拿掉再加回來不會重複通知）。"""
    message = f"對你的留言表達了 {emoji}"
    cur.execute(
        "SELECT 1 FROM notifications WHERE username = %s AND comment_id = %s AND kind = 'reaction' AND actor_username = %s AND message = %s",
        (author, comment_id, actor["username"], message),
    )
    if not cur.fetchone():
        _notify(cur, author, "reaction", card_id, actor, message, comment_id)


# ── 讀取（個人）────────────────────────────────────────────────────────────

_VISIBLE = (
    "FROM notifications n JOIN cards c ON c.id = n.card_id JOIN lists l ON l.id = c.list_id JOIN boards b ON b.id = l.board_id "
    "WHERE n.username = %s AND (%s OR b.visibility = 'all')"
)


def list_for(username: str, is_admin: bool, limit: int = 50) -> dict:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("DELETE FROM notifications WHERE username = %s AND created_at < now() - make_interval(days => %s)", (username, KEEP_DAYS))
        cur.execute(
            "SELECT n.id, n.kind, n.card_id, n.comment_id, n.actor_username, n.actor_name, n.message, n.count, n.created_at, n.read_at, "
            f"c.title AS card_title, l.board_id {_VISIBLE} ORDER BY n.created_at DESC, n.id DESC LIMIT %s",
            (username, is_admin, limit),
        )
        items = [
            {
                "id": row["id"], "kind": row["kind"], "cardId": row["card_id"], "boardId": row["board_id"], "cardTitle": row["card_title"],
                "commentId": row["comment_id"], "actorUsername": row["actor_username"], "actorName": row["actor_name"] or row["actor_username"],
                "message": row["message"], "count": row["count"], "createdAt": row["created_at"].isoformat(), "read": row["read_at"] is not None,
            }
            for row in cur.fetchall()
        ]
        cur.execute(f"SELECT count(*) AS n {_VISIBLE} AND n.read_at IS NULL", (username, is_admin))
        unread = cur.fetchone()["n"]
    return {"items": items, "unread": unread}


def unread_count(username: str, is_admin: bool) -> int:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(f"SELECT count(*) AS n {_VISIBLE} AND n.read_at IS NULL", (username, is_admin))
        return cur.fetchone()["n"]


def mark_read(username: str, is_admin: bool, ids: list[int] | None) -> int:
    """標成已讀（ids 為 None＝全部）。只動本人的通知；回傳剩下的未讀數。"""
    with transaction() as conn:
        cur = cursor(conn)
        if ids is None:
            cur.execute("UPDATE notifications SET read_at = now() WHERE username = %s AND read_at IS NULL", (username,))
        elif ids:
            cur.execute("UPDATE notifications SET read_at = now() WHERE username = %s AND read_at IS NULL AND id = ANY(%s)", (username, ids))
    return unread_count(username, is_admin)
