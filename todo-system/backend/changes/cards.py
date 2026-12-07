from datetime import date

from .. import history
from ..errors import ApiError
from ..tx import log_activity, set_positions, touch_card
from .lookup import get_card, get_list


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ApiError("日期格式不正確", 422) from None


def create_card(cur, actor: dict, list_id: int, title: str) -> int:
    target = get_list(cur, list_id)
    cur.execute("SELECT COALESCE(max(position) + 1, 0) AS next FROM cards WHERE list_id = %s", (list_id,))
    position = cur.fetchone()["next"]
    cur.execute(
        "INSERT INTO cards (list_id, position, title, created_by) VALUES (%s, %s, %s, %s) RETURNING id",
        (list_id, position, title, actor["username"]),
    )
    card_id = cur.fetchone()["id"]
    log_activity(cur, card_id, actor, "card_created", f"將這張卡片新增到「{target['title']}」", entity_id=card_id, entity_label=title)
    return card_id


def update_card(cur, actor: dict, card_id: int, fields: dict) -> None:
    """fields 只含這次要改的欄位（title／description／dueDate／done）；dueDate 為 None 代表清除日期。"""
    card = get_card(cur, card_id)
    sets, values = [], []
    # 活動與歷史要等卡片真的更新完才寫：歷史記下的卡片名稱是「改完之後」的名稱（改前改後另存在 changes）。
    pending: list[tuple[str, str, list[dict]]] = []
    if "title" in fields and fields["title"] != card["title"]:
        sets.append("title = %s")
        values.append(fields["title"])
        pending.append(("title_changed", f"將標題由「{card['title']}」改為「{fields['title']}」", [history.change("標題", card["title"], fields["title"])]))
    if "description" in fields and fields["description"] != card["description"]:
        sets.append("description = %s")
        values.append(fields["description"])
        pending.append(("description_changed", "更新了描述", [history.change("描述", card["description"], fields["description"])]))
    if "dueDate" in fields:
        new_due = _parse_date(fields["dueDate"]) if fields["dueDate"] else None
        if new_due != card["due_date"]:
            sets.append("due_date = %s")
            values.append(new_due)
            due_change = [history.change("到期日", card["due_date"].isoformat() if card["due_date"] else None, new_due.isoformat() if new_due else None)]
            pending.append(("due_changed", f"將到期日設為 {new_due.isoformat()}" if new_due else "清除了到期日", due_change))
    if "done" in fields and fields["done"] != card["done"]:
        if fields["done"]:
            sets += ["done = true", "done_at = now()", "done_by = %s"]
            values.append(actor["username"])
            pending.append(("card_done", "將這張卡片標示為完成", []))
        else:
            sets += ["done = false", "done_at = NULL", "done_by = NULL"]
            pending.append(("card_undone", "取消了這張卡片的完成標示", []))
    if sets:
        cur.execute(f"UPDATE cards SET {', '.join(sets)}, updated_at = now() WHERE id = %s", [*values, card_id])
    title_now = fields["title"] if "title" in fields and fields["title"] != card["title"] else card["title"]
    for kind, message, changes in pending:
        log_activity(cur, card_id, actor, kind, message, entity_id=card_id, entity_label=title_now, changes=changes)


def move_card(cur, actor: dict, card_id: int, list_id: int, index: int) -> int:
    """回傳卡片所在的看板編號。卡片只能在同一個看板的列表之間移動（標籤是每個看板各自一套）。"""
    card = get_card(cur, card_id)
    source_list = get_list(cur, card["list_id"])
    target = get_list(cur, list_id)
    if source_list["board_id"] != target["board_id"]:
        raise ApiError("卡片只能在同一個看板的列表之間移動", 422)
    cur.execute("SELECT id FROM cards WHERE list_id = %s AND id <> %s ORDER BY position, id", (list_id, card_id))
    target_ids = [row["id"] for row in cur.fetchall()]
    target_ids.insert(min(index, len(target_ids)), card_id)
    if card["list_id"] != list_id:
        cur.execute("UPDATE cards SET list_id = %s, updated_at = now() WHERE id = %s", (list_id, card_id))
        cur.execute("SELECT id FROM cards WHERE list_id = %s AND id <> %s ORDER BY position, id", (card["list_id"], card_id))
        set_positions(cur, "cards", [row["id"] for row in cur.fetchall()])
        source = get_list(cur, card["list_id"])
        log_activity(
            cur, card_id, actor, "card_moved", f"將這張卡片從「{source['title']}」移到「{target['title']}」",
            entity_id=card_id, entity_label=card["title"], changes=[history.change("列表", source["title"], target["title"])],
        )
    set_positions(cur, "cards", target_ids)
    return target["board_id"]


def delete_card(cur, actor: dict, card_id: int) -> int:
    """回傳卡片所在的看板編號。"""
    card = get_card(cur, card_id)
    board_id = get_list(cur, card["list_id"])["board_id"]
    # 歷史要在真的刪除之前記：這時候還查得到卡片所在的看板與列表名稱；卡片的活動會跟著卡片消失，歷史不會。
    summary = f"刪除了卡片「{card['title']}」"
    if card["source"] != "manual":
        summary += f"（需求 {card['source_ref']}，同步不會再長回來）"
    deleted = [history.change("標題", card["title"])]
    if card["description"]:
        deleted.append(history.change("描述", card["description"]))
    history.record(cur, actor, "card_deleted", summary, card_id=card_id, entity_id=card_id, entity_label=card["title"], changes=deleted)
    if card["source"] != "manual":
        # 自動長出來的卡片被刪掉後，背景同步不能又把它長回來。
        cur.execute(
            "INSERT INTO source_dismissals (source, source_ref, dismissed_by) VALUES (%s, %s, %s) "
            "ON CONFLICT (source, source_ref) DO UPDATE SET dismissed_by = EXCLUDED.dismissed_by, dismissed_at = now()",
            (card["source"], card["source_ref"], actor["username"]),
        )
    cur.execute("DELETE FROM cards WHERE id = %s", (card_id,))
    cur.execute("SELECT id FROM cards WHERE list_id = %s ORDER BY position, id", (card["list_id"],))
    set_positions(cur, "cards", [row["id"] for row in cur.fetchall()])
    return board_id
