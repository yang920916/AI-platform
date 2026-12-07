from .. import history
from ..errors import ApiError
from ..tx import log_activity, set_positions, touch_card
from .lookup import get_card, get_checklist, get_item


def create_checklist(cur, actor: dict, card_id: int, title: str) -> int:
    get_card(cur, card_id)
    cur.execute("SELECT COALESCE(max(position) + 1, 0) AS next FROM checklists WHERE card_id = %s", (card_id,))
    position = cur.fetchone()["next"]
    cur.execute(
        "INSERT INTO checklists (card_id, title, position) VALUES (%s, %s, %s) RETURNING id", (card_id, title, position)
    )
    checklist_id = cur.fetchone()["id"]
    log_activity(cur, card_id, actor, "checklist_added", f"新增了待辦清單「{title}」", entity_id=checklist_id, entity_label=title)
    touch_card(cur, card_id)
    return checklist_id


def rename_checklist(cur, actor: dict, checklist_id: int, title: str) -> int:
    checklist = get_checklist(cur, checklist_id)
    cur.execute("UPDATE checklists SET title = %s WHERE id = %s", (title, checklist_id))
    if title != checklist["title"]:
        history.record(
            cur, actor, "checklist_renamed", f"將待辦清單「{checklist['title']}」改名為「{title}」",
            card_id=checklist["card_id"], entity_id=checklist_id, entity_label=title,
            changes=[history.change("清單名稱", checklist["title"], title)],
        )
    touch_card(cur, checklist["card_id"])
    return checklist["card_id"]


def delete_checklist(cur, actor: dict, checklist_id: int) -> int:
    checklist = get_checklist(cur, checklist_id)
    cur.execute("DELETE FROM checklists WHERE id = %s", (checklist_id,))
    cur.execute("SELECT id FROM checklists WHERE card_id = %s ORDER BY position, id", (checklist["card_id"],))
    set_positions(cur, "checklists", [row["id"] for row in cur.fetchall()])
    log_activity(
        cur, checklist["card_id"], actor, "checklist_removed", f"刪除了待辦清單「{checklist['title']}」",
        entity_id=checklist_id, entity_label=checklist["title"],
    )
    touch_card(cur, checklist["card_id"])
    return checklist["card_id"]


def move_checklist(cur, actor: dict, checklist_id: int, index: int) -> int:
    """拖移（或上移、下移）待辦清單：在同一張卡片裡換順序。index 是「拿掉這份清單之後」在卡片上的位置，超過尾端就放最後。
    只換順序，不改名稱、不動項目與勾選，也不寫活動紀錄（跟待辦項目換順序一樣）。回傳卡片編號。"""
    checklist = get_checklist(cur, checklist_id)
    cur.execute("SELECT id FROM checklists WHERE card_id = %s AND id <> %s ORDER BY position, id", (checklist["card_id"], checklist_id))
    ids = [row["id"] for row in cur.fetchall()]
    ids.insert(min(index, len(ids)), checklist_id)
    set_positions(cur, "checklists", ids)
    touch_card(cur, checklist["card_id"])
    return checklist["card_id"]


def create_item(cur, actor: dict, checklist_id: int, text: str) -> int:
    checklist = get_checklist(cur, checklist_id)
    cur.execute("SELECT COALESCE(max(position) + 1, 0) AS next FROM checklist_items WHERE checklist_id = %s", (checklist_id,))
    position = cur.fetchone()["next"]
    cur.execute(
        "INSERT INTO checklist_items (checklist_id, text, position) VALUES (%s, %s, %s) RETURNING id",
        (checklist_id, text, position),
    )
    item_id = cur.fetchone()["id"]
    # 新增待辦項目只進歷史：不吵卡片的活動紀錄與成員的通知（跟原本一樣）。
    history.record(
        cur, actor, "item_added", f"在待辦清單「{checklist['title']}」新增了待辦事項「{text}」",
        card_id=checklist["card_id"], entity_id=item_id, entity_label=text, changes=[history.change("內容", after=text)],
    )
    touch_card(cur, checklist["card_id"])
    return item_id


def update_item(cur, actor: dict, item_id: int, fields: dict) -> int:
    item = get_item(cur, item_id)
    if "text" in fields and fields["text"] != item["text"]:
        cur.execute("UPDATE checklist_items SET text = %s WHERE id = %s", (fields["text"], item_id))
        history.record(
            cur, actor, "item_edited", f"將待辦事項「{item['text']}」改為「{fields['text']}」（{item['checklist_title']}）",
            card_id=item["card_id"], entity_id=item_id, entity_label=fields["text"],
            changes=[history.change("內容", item["text"], fields["text"])],
        )
    if "done" in fields and fields["done"] != item["done"]:
        if fields["done"]:
            cur.execute("UPDATE checklist_items SET done = true, done_by = %s, done_at = now() WHERE id = %s", (actor["username"], item_id))
            log_activity(
                cur, item["card_id"], actor, "item_done", f"完成了待辦事項「{item['text']}」（{item['checklist_title']}）",
                entity_id=item_id, entity_label=item["text"],
            )
        else:
            cur.execute("UPDATE checklist_items SET done = false, done_by = NULL, done_at = NULL WHERE id = %s", (item_id,))
            log_activity(
                cur, item["card_id"], actor, "item_undone", f"將待辦事項「{item['text']}」改回未完成（{item['checklist_title']}）",
                entity_id=item_id, entity_label=item["text"],
            )
    touch_card(cur, item["card_id"])
    return item["card_id"]


def move_item(cur, actor: dict, item_id: int, checklist_id: int, index: int) -> int:
    """拖移待辦項目：同一張卡片裡換順序，或搬到另一份待辦清單。index 是「拿掉這個項目之後」在目標清單裡的位置。
    只換順序不寫活動紀錄（也不通知）；換到別份清單才記一筆。回傳卡片編號。"""
    item = get_item(cur, item_id)
    target = get_checklist(cur, checklist_id)
    if target["card_id"] != item["card_id"]:
        raise ApiError("待辦項目只能在同一張卡片的待辦清單之間移動", 422)
    cur.execute("SELECT id FROM checklist_items WHERE checklist_id = %s AND id <> %s ORDER BY position, id", (checklist_id, item_id))
    target_ids = [row["id"] for row in cur.fetchall()]
    target_ids.insert(min(index, len(target_ids)), item_id)
    if item["checklist_id"] != checklist_id:
        cur.execute("UPDATE checklist_items SET checklist_id = %s WHERE id = %s", (checklist_id, item_id))
        cur.execute("SELECT id FROM checklist_items WHERE checklist_id = %s ORDER BY position, id", (item["checklist_id"],))
        set_positions(cur, "checklist_items", [row["id"] for row in cur.fetchall()])
        log_activity(
            cur, item["card_id"], actor, "item_moved",
            f"將待辦事項「{item['text']}」從「{item['checklist_title']}」移到「{target['title']}」",
            entity_id=item_id, entity_label=item["text"], changes=[history.change("待辦清單", item["checklist_title"], target["title"])],
        )
    set_positions(cur, "checklist_items", target_ids)
    touch_card(cur, item["card_id"])
    return item["card_id"]


def delete_item(cur, actor: dict, item_id: int) -> int:
    item = get_item(cur, item_id)
    history.record(
        cur, actor, "item_removed", f"刪除了待辦事項「{item['text']}」（{item['checklist_title']}）",
        card_id=item["card_id"], entity_id=item_id, entity_label=item["text"], changes=[history.change("內容", item["text"])],
    )
    cur.execute("DELETE FROM checklist_items WHERE id = %s", (item_id,))
    cur.execute("SELECT id FROM checklist_items WHERE checklist_id = %s ORDER BY position, id", (item["checklist_id"],))
    set_positions(cur, "checklist_items", [row["id"] for row in cur.fetchall()])
    touch_card(cur, item["card_id"])
    return item["card_id"]
