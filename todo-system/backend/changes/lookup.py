"""寫入時共用的「找得到才能改」查詢：找不到一律回 404（資料可能剛被另一位管理員刪掉）。"""

from ..errors import ApiError


def get_list(cur, list_id: int) -> dict:
    cur.execute("SELECT * FROM lists WHERE id = %s", (list_id,))
    row = cur.fetchone()
    if not row:
        raise ApiError("找不到這個列表（可能已被刪除）", 404)
    return dict(row)


def get_card(cur, card_id: int) -> dict:
    cur.execute("SELECT * FROM cards WHERE id = %s", (card_id,))
    row = cur.fetchone()
    if not row:
        raise ApiError("找不到這張卡片（可能已被刪除）", 404)
    return dict(row)


def get_checklist(cur, checklist_id: int) -> dict:
    cur.execute("SELECT * FROM checklists WHERE id = %s", (checklist_id,))
    row = cur.fetchone()
    if not row:
        raise ApiError("找不到這個待辦清單（可能已被刪除）", 404)
    return dict(row)


def get_item(cur, item_id: int) -> dict:
    cur.execute(
        "SELECT i.*, c.card_id, c.title AS checklist_title FROM checklist_items i "
        "JOIN checklists c ON c.id = i.checklist_id WHERE i.id = %s",
        (item_id,),
    )
    row = cur.fetchone()
    if not row:
        raise ApiError("找不到這個待辦項目（可能已被刪除）", 404)
    return dict(row)


def get_label(cur, label_id: int) -> dict:
    cur.execute("SELECT * FROM labels WHERE id = %s", (label_id,))
    row = cur.fetchone()
    if not row:
        raise ApiError("找不到這個標籤（可能已被刪除）", 404)
    return dict(row)


def get_board(cur, board_id: int) -> dict:
    cur.execute("SELECT * FROM boards WHERE id = %s", (board_id,))
    row = cur.fetchone()
    if not row:
        raise ApiError("找不到這個看板（可能已被刪除）", 404)
    return dict(row)
