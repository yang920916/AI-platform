from ..tx import log_activity, touch_card
from .lookup import get_card


def current_usernames(cur, card_id: int) -> set[str]:
    cur.execute("SELECT username FROM card_members WHERE card_id = %s", (card_id,))
    return {row["username"] for row in cur.fetchall()}


def set_card_members(cur, actor: dict, card_id: int, usernames: list[str], names: dict[str, str]) -> None:
    """usernames 是這張卡片最終的成員；names 是新加入成員的顯示名稱（由呼叫端向中央 IAM 查好）。"""
    get_card(cur, card_id)
    wanted = {name.strip().lower() for name in usernames}
    cur.execute("SELECT username, display_name FROM card_members WHERE card_id = %s", (card_id,))
    current = {row["username"]: row["display_name"] for row in cur.fetchall()}
    for username in sorted(wanted - set(current)):
        display = names.get(username) or username
        cur.execute(
            "INSERT INTO card_members (card_id, username, display_name) VALUES (%s, %s, %s)",
            (card_id, username, display),
        )
        log_activity(cur, card_id, actor, "member_added", f"將 {display} 加入這張卡片", entity_label=display)
    for username in sorted(set(current) - wanted):
        cur.execute("DELETE FROM card_members WHERE card_id = %s AND username = %s", (card_id, username))
        log_activity(
            cur, card_id, actor, "member_removed", f"將 {current[username] or username} 從這張卡片移除",
            entity_label=current[username] or username,
        )
    if wanted != set(current):
        touch_card(cur, card_id)
