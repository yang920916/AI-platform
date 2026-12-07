import psycopg2.errors

from .. import history
from ..errors import ApiError
from ..tx import log_activity, touch_card
from .lookup import get_board, get_card, get_label, get_list


def create_label(cur, actor: dict, board_id: int, name: str, color: str) -> int:
    get_board(cur, board_id)
    try:
        cur.execute("INSERT INTO labels (board_id, name, color) VALUES (%s, %s, %s) RETURNING id", (board_id, name, color))
    except psycopg2.errors.UniqueViolation:
        raise ApiError("已經有同名的標籤", 409) from None
    label_id = cur.fetchone()["id"]
    history.record(
        cur, actor, "label_created", f"新增了標籤「{name}」（{history.LABEL_COLOR_NAMES.get(color, color)}色）",
        board_id=board_id, entity_id=label_id, entity_label=name, changes=[history.change("名稱", after=name), history.change("顏色", after=color)],
    )
    return label_id


def update_label(cur, actor: dict, label_id: int, name: str | None, color: str | None) -> int:
    """回傳標籤所屬的看板編號。"""
    label = get_label(cur, label_id)
    try:
        if name is not None:
            cur.execute("UPDATE labels SET name = %s WHERE id = %s", (name, label_id))
        if color is not None:
            cur.execute("UPDATE labels SET color = %s WHERE id = %s", (color, label_id))
    except psycopg2.errors.UniqueViolation:
        raise ApiError("已經有同名的標籤", 409) from None
    final_name = name if name is not None else label["name"]
    if name is not None and name != label["name"]:
        history.record(
            cur, actor, "label_renamed", f"將標籤「{label['name']}」改名為「{name}」",
            board_id=label["board_id"], entity_id=label_id, entity_label=name, changes=[history.change("名稱", label["name"], name)],
        )
    if color is not None and color != label["color"]:
        names = history.LABEL_COLOR_NAMES
        history.record(
            cur, actor, "label_recolored", f"將標籤「{final_name}」的顏色由{names.get(label['color'], label['color'])}色改為{names.get(color, color)}色",
            board_id=label["board_id"], entity_id=label_id, entity_label=final_name, changes=[history.change("顏色", label["color"], color)],
        )
    return label["board_id"]


def delete_label(cur, actor: dict, label_id: int) -> int:
    label = get_label(cur, label_id)
    history.record(
        cur, actor, "label_deleted", f"刪除了標籤「{label['name']}」（從所有卡片上拿掉）",
        board_id=label["board_id"], entity_id=label_id, entity_label=label["name"], changes=[history.change("名稱", label["name"])],
    )
    cur.execute("DELETE FROM labels WHERE id = %s", (label_id,))
    return label["board_id"]


def set_card_labels(cur, actor: dict, card_id: int, label_ids: list[int]) -> None:
    card = get_card(cur, card_id)
    board_id = get_list(cur, card["list_id"])["board_id"]
    wanted = set(label_ids)
    if wanted:
        # 只能用這張卡片所在看板自己的標籤。
        cur.execute("SELECT id FROM labels WHERE id = ANY(%s) AND board_id = %s", (list(wanted), board_id))
        found = {row["id"] for row in cur.fetchall()}
        if found != wanted:
            raise ApiError("有標籤不存在（可能剛被刪除，或不屬於這張卡片的看板），請重新整理後再試", 404)
    cur.execute(
        "SELECT l.id, l.name FROM card_labels cl JOIN labels l ON l.id = cl.label_id WHERE cl.card_id = %s",
        (card_id,),
    )
    current = {row["id"]: row["name"] for row in cur.fetchall()}
    for label_id in wanted - set(current):
        cur.execute("INSERT INTO card_labels (card_id, label_id) VALUES (%s, %s)", (card_id, label_id))
        cur.execute("SELECT name FROM labels WHERE id = %s", (label_id,))
        label_name = cur.fetchone()["name"]
        log_activity(cur, card_id, actor, "label_added", f"加上了標籤「{label_name}」", entity_id=label_id, entity_label=label_name)
    for label_id in set(current) - wanted:
        cur.execute("DELETE FROM card_labels WHERE card_id = %s AND label_id = %s", (card_id, label_id))
        log_activity(cur, card_id, actor, "label_removed", f"移除了標籤「{current[label_id]}」", entity_id=label_id, entity_label=current[label_id])
    if wanted != set(current):
        touch_card(cur, card_id)
