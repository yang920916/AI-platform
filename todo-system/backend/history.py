"""歷史紀錄的寫入：每個操作在「操作本身的同一個交易」裡記一筆 history_events。

跟卡片裡的「活動」（activities）是兩份不同的東西：活動掛在卡片底下、卡片一刪就跟著消失，是「這張卡片發生過什麼」；
歷史不設外鍵、只增不改（資料庫層就沒有修改與刪除的權限），保留事情發生當時的看板、列表、卡片名稱，
是跨卡片、長期保存的「管理部做過什麼」。

寫入點有兩種：
  * 會顯示在卡片活動裡的操作，照舊呼叫 tx.log_activity()，它會順便寫一筆歷史（kind 就是歷史的 action）；
  * 只進歷史、不進卡片活動也不通知的操作（新增／修改／刪除待辦項目、留言、看板／列表／標籤本身的管理、
    刪除卡片），直接呼叫這裡的 record()。
忘了記的操作由 tests/test_history.py 用實際路由清單逐一檢查，不靠人記得。
"""

from psycopg2.extras import Json

# action → (對象種類, 群組, 顯示名稱)。群組同時是歷史頁「操作類型」篩選的分類。
GROUP_LABELS = {
    "card": "卡片",
    "checklist": "待辦清單",
    "label": "標籤與成員",
    "attachment": "附件",
    "comment": "留言",
    "structure": "看板與列表",
}

ACTIONS: dict[str, tuple[str, str, str]] = {
    # 卡片
    "card_created": ("card", "card", "新增卡片"),
    "title_changed": ("card", "card", "修改標題"),
    "description_changed": ("card", "card", "修改描述"),
    "due_changed": ("card", "card", "修改到期日"),
    "date_added": ("card", "card", "新增日期"),
    "date_changed": ("card", "card", "修改日期"),
    "date_removed": ("card", "card", "刪除日期"),
    "date_achieved": ("card", "card", "勾選階段截止已達成"),
    "date_unachieved": ("card", "card", "取消階段截止已達成"),
    "card_done": ("card", "card", "標示完成"),
    "card_undone": ("card", "card", "取消完成"),
    "card_moved": ("card", "card", "移到別的列表"),
    "card_deleted": ("card", "card", "刪除卡片"),
    "source_created": ("card", "card", "系統建立需求卡片"),
    "source_updated": ("card", "card", "系統更新需求資訊"),
    # 待辦清單
    "checklist_added": ("checklist", "checklist", "新增待辦清單"),
    "checklist_renamed": ("checklist", "checklist", "待辦清單改名"),
    "checklist_removed": ("checklist", "checklist", "刪除待辦清單"),
    "item_added": ("item", "checklist", "新增待辦項目"),
    "item_edited": ("item", "checklist", "修改待辦項目"),
    "item_done": ("item", "checklist", "完成待辦項目"),
    "item_undone": ("item", "checklist", "取消完成待辦項目"),
    "item_moved": ("item", "checklist", "搬動待辦項目"),
    "item_removed": ("item", "checklist", "刪除待辦項目"),
    "plan_auto_added": ("checklist", "checklist", "依企劃書自動新增代辦事項"),
    # 標籤與成員
    "label_added": ("label", "label", "卡片加上標籤"),
    "label_removed": ("label", "label", "卡片移除標籤"),
    "member_added": ("member", "label", "加入成員"),
    "member_removed": ("member", "label", "移除成員"),
    "label_created": ("label", "label", "新增標籤"),
    "label_renamed": ("label", "label", "標籤改名"),
    "label_recolored": ("label", "label", "修改標籤顏色"),
    "label_deleted": ("label", "label", "刪除標籤"),
    # 附件
    "attachment_added": ("attachment", "attachment", "新增附件"),
    "attachment_removed": ("attachment", "attachment", "刪除附件"),
    # 留言
    "comment_added": ("comment", "comment", "新增留言"),
    "comment_replied": ("comment", "comment", "回覆留言"),
    "comment_edited": ("comment", "comment", "修改留言"),
    "comment_deleted": ("comment", "comment", "刪除留言"),
    # 看板與列表
    "board_created": ("board", "structure", "新增看板"),
    "board_renamed": ("board", "structure", "看板改名"),
    "board_visibility_changed": ("board", "structure", "修改看板可見範圍"),
    "board_moved": ("board", "structure", "調整看板順序"),
    "board_deleted": ("board", "structure", "刪除看板"),
    "list_created": ("list", "structure", "新增列表"),
    "list_renamed": ("list", "structure", "列表改名"),
    "list_moved": ("list", "structure", "調整列表順序"),
    "list_deleted": ("list", "structure", "刪除列表"),
}

LABEL_COLOR_NAMES = {
    "red": "紅", "orange": "橘", "yellow": "黃", "green": "綠", "teal": "青",
    "blue": "藍", "purple": "紫", "pink": "粉", "gray": "灰",
}
VISIBILITY_NAMES = {"all": "全公司", "admin": "只有管理部"}

MAX_TEXT = 20000  # 描述的長度上限；留言（5000）與其他欄位都比它短


def group_actions(group: str) -> list[str]:
    return [action for action, (_entity, grp, _label) in ACTIONS.items() if grp == group]


def _clip(value):
    return value[:MAX_TEXT] if isinstance(value, str) else value


def change(field: str, before=None, after=None) -> dict:
    """一個欄位的改前改後；沒有的一邊（新增沒有 before、刪除沒有 after）就不放。"""
    item: dict = {"field": field}
    if before is not None:
        item["before"] = _clip(before)
    if after is not None:
        item["after"] = _clip(after)
    return item


def _context(cur, card_id: int | None, list_id: int | None, board_id: int | None) -> dict:
    """事情發生當時的看板、列表、卡片名稱（在寫入交易裡查，刪除之前呼叫就查得到）。"""
    row = None
    if card_id is not None:
        cur.execute(
            "SELECT b.id AS board_id, b.title AS board_title, l.id AS list_id, l.title AS list_title, c.id AS card_id, c.title AS card_title "
            "FROM cards c JOIN lists l ON l.id = c.list_id JOIN boards b ON b.id = l.board_id WHERE c.id = %s",
            (card_id,),
        )
        row = cur.fetchone()
    elif list_id is not None:
        cur.execute(
            "SELECT b.id AS board_id, b.title AS board_title, l.id AS list_id, l.title AS list_title, NULL::bigint AS card_id, '' AS card_title "
            "FROM lists l JOIN boards b ON b.id = l.board_id WHERE l.id = %s",
            (list_id,),
        )
        row = cur.fetchone()
    elif board_id is not None:
        cur.execute(
            "SELECT id AS board_id, title AS board_title, NULL::bigint AS list_id, '' AS list_title, NULL::bigint AS card_id, '' AS card_title "
            "FROM boards WHERE id = %s",
            (board_id,),
        )
        row = cur.fetchone()
    if row:
        return dict(row)
    return {"board_id": board_id, "board_title": "", "list_id": list_id, "list_title": "", "card_id": card_id, "card_title": ""}


def record(
    cur,
    actor: dict,
    action: str,
    summary: str,
    *,
    card_id: int | None = None,
    list_id: int | None = None,
    board_id: int | None = None,
    entity_id: int | None = None,
    entity_label: str = "",
    changes: list[dict] | None = None,
) -> None:
    """記一筆歷史。card_id／list_id／board_id 給最具體的一個就好（列表與看板的名稱會自己查出來）。"""
    if action not in ACTIONS:
        raise ValueError(f"未知的歷史操作類型：{action}")
    entity = ACTIONS[action][0]
    context = _context(cur, card_id, list_id, board_id)
    cur.execute(
        "INSERT INTO history_events (actor_username, actor_name, source, action, entity, entity_id, entity_label, "
        "board_id, board_title, list_id, list_title, card_id, card_title, summary, changes) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            actor["username"], actor["name"], "system" if actor["username"] == "system" else "manual",
            action, entity, entity_id, (entity_label or "")[:200],
            context["board_id"], context["board_title"], context["list_id"], context["list_title"],
            context["card_id"], context["card_title"], summary[:500], Json(changes or []),
        ),
    )
