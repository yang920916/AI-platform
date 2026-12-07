from .. import notifications
from ..errors import ApiError
from ..schemas import REACTION_EMOJIS
from .comments import get_comment


def set_reaction(cur, actor: dict, comment_id: int, emoji: str, active: bool) -> int:
    """回傳留言所在的卡片編號。只動「自己」的表情；加上時通知留言的作者（自己對自己的留言不通知）。"""
    if emoji not in REACTION_EMOJIS:
        raise ApiError("不支援這個表情", 422)
    comment = get_comment(cur, comment_id)
    if active:
        cur.execute(
            "INSERT INTO comment_reactions (comment_id, username, display_name, emoji) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (comment_id, actor["username"], actor["name"], emoji),
        )
        if cur.rowcount:
            notifications.notify_reaction(cur, actor, comment["card_id"], comment_id, comment["author_username"], emoji)
    else:
        cur.execute("DELETE FROM comment_reactions WHERE comment_id = %s AND username = %s AND emoji = %s", (comment_id, actor["username"], emoji))
    return comment["card_id"]
