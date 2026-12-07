from .. import history, notifications
from ..errors import ApiError
from ..tx import touch_card
from .lookup import get_card


def _get_comment(cur, comment_id: int) -> dict:
    cur.execute("SELECT * FROM comments WHERE id = %s", (comment_id,))
    row = cur.fetchone()
    if not row:
        raise ApiError("找不到這則留言（可能已被刪除）", 404)
    return dict(row)


get_comment = _get_comment


def create_comment(cur, actor: dict, card_id: int, body: str, parent_id: int | None = None) -> int:
    get_card(cur, card_id)
    parent_author = None
    parent_author_name = ""
    if parent_id is not None:
        parent = _get_comment(cur, parent_id)
        if parent["card_id"] != card_id:
            raise ApiError("只能回覆同一張卡片上的留言", 422)
        parent_author = parent["author_username"]
        parent_author_name = parent["author_name"] or parent["author_username"]
    cur.execute(
        "INSERT INTO comments (card_id, author_username, author_name, body, parent_id) VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (card_id, actor["username"], actor["name"], body, parent_id),
    )
    comment_id = cur.fetchone()["id"]
    # 留言內容（當時的版本）一併保存：留言之後被改或被刪，歷史裡還留得住當初寫了什麼。
    if parent_id is None:
        history.record(cur, actor, "comment_added", "在卡片上留言", card_id=card_id, entity_id=comment_id, changes=[history.change("留言", after=body)])
    else:
        history.record(
            cur, actor, "comment_replied", f"回覆了 {parent_author_name} 的留言", card_id=card_id, entity_id=comment_id,
            changes=[history.change("留言", after=body)],
        )
    touch_card(cur, card_id)
    notifications.notify_comment(cur, actor, card_id, comment_id, body, parent_author)
    return comment_id


def update_comment(cur, actor: dict, comment_id: int, body: str) -> int:
    comment = _get_comment(cur, comment_id)
    if comment["author_username"] != actor["username"]:
        raise ApiError("只能修改自己的留言", 403)
    cur.execute("UPDATE comments SET body = %s, edited_at = now() WHERE id = %s", (body, comment_id))
    if body != comment["body"]:
        history.record(
            cur, actor, "comment_edited", "修改了自己的留言", card_id=comment["card_id"], entity_id=comment_id,
            changes=[history.change("留言", comment["body"], body)],
        )
    notifications.notify_edited_comment(cur, actor, comment["card_id"], comment_id, comment["body"], body)
    return comment["card_id"]


def delete_comment(cur, actor: dict, comment_id: int) -> int:
    """管理部（TODO:admin）都可以刪留言（含別人的），刪掉的是留言本身，不留殘影。
    它底下的回覆會留著（變成一般留言）；這則留言的表情與通知一併刪除。"""
    comment = _get_comment(cur, comment_id)
    own = comment["author_username"] == actor["username"]
    history.record(
        cur, actor, "comment_deleted",
        "刪除了自己的留言" if own else f"刪除了 {comment['author_name'] or comment['author_username']} 的留言",
        card_id=comment["card_id"], entity_id=comment_id, changes=[history.change("留言", comment["body"])],
    )
    cur.execute("DELETE FROM comments WHERE id = %s", (comment_id,))
    touch_card(cur, comment["card_id"])
    return comment["card_id"]
