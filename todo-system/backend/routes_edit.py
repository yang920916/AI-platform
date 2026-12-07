"""寫入 API：全部要 TODO:admin（管理部）。權限在每支 API 的依賴裡檢查，不靠畫面藏按鈕。

每個寫入都在 write_tx() 裡完成（修訂號加一、與其他寫入排成一列），完成後回傳最新的卡片內容
或看板，畫面直接用回傳值更新。
"""

from fastapi import APIRouter, Depends

from . import iam_directory, plan_sync, schemas
from .changes import boards, card_dates, cards, checklists, comments, labels, lists, members, reactions
from .database import cursor, transaction
from .errors import ApiError
from .session_auth import is_admin, require_admin
from .tx import actor_from_session, write_tx
from .views import board_payload, card_payload

router = APIRouter(prefix="/api")


def _card(card_id: int) -> dict:
    return card_payload(card_id, True)


# ── 看板 ────────────────────────────────────────────────────────────────
# 回傳的都是「剛改完的那個看板」（含所有看板清單），畫面直接用回傳值更新。

@router.post("/boards", status_code=201)
def create_board(body: schemas.BoardCreate, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        board_id = boards.create_board(cur, actor_from_session(user), body.title, body.visibility)
    return board_payload(board_id)


@router.patch("/boards/{board_id}")
def update_board(board_id: int, body: schemas.BoardUpdate, user: dict = Depends(require_admin)):
    fields = {name: getattr(body, name) for name in body.model_fields_set if getattr(body, name) is not None}
    with write_tx() as cur:
        boards.update_board(cur, actor_from_session(user), board_id, fields)
    return board_payload(board_id)


@router.post("/boards/{board_id}/move")
def move_board(board_id: int, body: schemas.MoveRequest, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        boards.move_board(cur, actor_from_session(user), board_id, body.index)
    return board_payload(board_id)


@router.delete("/boards/{board_id}")
def delete_board(board_id: int, user: dict = Depends(require_admin)):
    """刪除後回傳第一個看板（畫面接著顯示它）。"""
    with write_tx() as cur:
        boards.delete_board(cur, actor_from_session(user), board_id)
    return board_payload(None)


# ── 列表 ────────────────────────────────────────────────────────────────

@router.post("/lists", status_code=201)
def create_list(body: schemas.ListCreate, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        lists.create_list(cur, actor_from_session(user), body.boardId, body.title)
    return board_payload(body.boardId)


@router.patch("/lists/{list_id}")
def rename_list(list_id: int, body: schemas.ListUpdate, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        board_id = lists.rename_list(cur, actor_from_session(user), list_id, body.title)
    return board_payload(board_id)


@router.post("/lists/{list_id}/move")
def move_list(list_id: int, body: schemas.MoveRequest, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        board_id = lists.move_list(cur, actor_from_session(user), list_id, body.index)
    return board_payload(board_id)


@router.delete("/lists/{list_id}")
def delete_list(list_id: int, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        board_id = lists.delete_list(cur, actor_from_session(user), list_id)
    return board_payload(board_id)


# ── 卡片 ────────────────────────────────────────────────────────────────

@router.post("/cards", status_code=201)
def create_card(body: schemas.CardCreate, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        card_id = cards.create_card(cur, actor_from_session(user), body.listId, body.title)
    return _card(card_id)


@router.patch("/cards/{card_id}")
def update_card(card_id: int, body: schemas.CardUpdate, user: dict = Depends(require_admin)):
    fields = {name: getattr(body, name) for name in body.model_fields_set}
    if "title" in fields and fields["title"] is None:
        raise ApiError("標題不能是空的", 422)
    if "done" in fields and fields["done"] is None:
        raise ApiError("完成狀態必須是 true 或 false", 422)
    if "description" in fields and fields["description"] is None:
        fields["description"] = ""
    actor = actor_from_session(user)
    with write_tx() as cur:
        cards.update_card(cur, actor, card_id, fields)
    if "description" in fields:
        # 卡片說明貼的是編號寫法的企劃書（或這是企劃書卡片）：讀它並新增代辦事項（只新增；說明不像企劃書就什麼都不做）。
        plan_sync.run_for_card(card_id, actor, description=True)
    return _card(card_id)


@router.post("/cards/{card_id}/plan-sync")
def sync_plans(card_id: int, user: dict = Depends(require_admin)):
    """重新讀取這張卡片上的企劃書（全部附件與卡片說明）：卡片後來才對得到系統、換了標題、或上傳時讀取有問題，修好之後按這個。
    一樣只新增、不刪不改不勾；已經有的不重複建立。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT 1 FROM cards WHERE id = %s", (card_id,))
        if cur.fetchone() is None:
            raise ApiError("找不到這張卡片（可能已被刪除）", 404)
    plan_sync.run_for_card(card_id, actor_from_session(user), everything=True)
    return _card(card_id)


@router.post("/cards/{card_id}/move")
def move_card(card_id: int, body: schemas.CardMoveRequest, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        board_id = cards.move_card(cur, actor_from_session(user), card_id, body.listId, body.index)
    return board_payload(board_id)


@router.delete("/cards/{card_id}")
def delete_card(card_id: int, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        board_id = cards.delete_card(cur, actor_from_session(user), card_id)
    return board_payload(board_id)


# ── 標籤 ────────────────────────────────────────────────────────────────

@router.post("/labels", status_code=201)
def create_label(body: schemas.LabelCreate, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        labels.create_label(cur, actor_from_session(user), body.boardId, body.name, body.color)
    return board_payload(body.boardId)


@router.patch("/labels/{label_id}")
def update_label(label_id: int, body: schemas.LabelUpdate, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        board_id = labels.update_label(cur, actor_from_session(user), label_id, body.name, body.color)
    return board_payload(board_id)


@router.delete("/labels/{label_id}")
def delete_label(label_id: int, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        board_id = labels.delete_label(cur, actor_from_session(user), label_id)
    return board_payload(board_id)


@router.put("/cards/{card_id}/labels")
def set_card_labels(card_id: int, body: schemas.CardLabels, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        labels.set_card_labels(cur, actor_from_session(user), card_id, body.labelIds)
    return _card(card_id)


# ── 成員 ────────────────────────────────────────────────────────────────

@router.put("/cards/{card_id}/members")
def set_card_members(card_id: int, body: schemas.CardMembers, user: dict = Depends(require_admin)):
    wanted = {name.strip().lower() for name in body.usernames}
    with transaction() as conn:
        existing = members.current_usernames(cursor(conn), card_id)
    names: dict[str, str] = {}
    added = wanted - existing
    if added:
        # 新加入的成員必須是中央 IAM 裡在本系統有角色的帳號；查詢在資料庫交易之外（不佔著寫入鎖）。
        directory = {item["username"]: item["name"] for item in iam_directory.list_directory()}
        unknown = sorted(added - set(directory))
        if unknown:
            raise ApiError(f"找不到這些帳號，或他們沒有管理部 TODO 的權限：{'、'.join(unknown)}", 422)
        names = {username: directory[username] for username in added}
    with write_tx() as cur:
        members.set_card_members(cur, actor_from_session(user), card_id, sorted(wanted), names)
    return _card(card_id)


# ── 卡片的其他日期（階段截止、開會、訪談、其他；到期日仍用卡片的 dueDate）──

@router.post("/cards/{card_id}/dates", status_code=201)
def create_date(card_id: int, body: schemas.CardDateCreate, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        card_dates.add_date(cur, actor_from_session(user), card_id, body.kind, body.label, card_dates.parse_date(body.date), body.note)
    return _card(card_id)


@router.patch("/dates/{date_id}")
def update_date(date_id: int, body: schemas.CardDateUpdate, user: dict = Depends(require_admin)):
    fields = {name: getattr(body, name) for name in body.model_fields_set}
    for name in ("kind", "date"):
        if name in fields and fields[name] is None:
            raise ApiError("種類與日期不能是空的", 422)
    if "achieved" in fields and fields["achieved"] is None:
        raise ApiError("已達成必須是 true 或 false", 422)
    for name in ("label", "note"):
        if name in fields and fields[name] is None:
            fields[name] = ""
    with write_tx() as cur:
        card_id = card_dates.update_date(cur, actor_from_session(user), date_id, fields)
    return _card(card_id)


@router.delete("/dates/{date_id}")
def delete_date(date_id: int, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        card_id = card_dates.delete_date(cur, actor_from_session(user), date_id)
    return _card(card_id)


# ── 待辦清單 ────────────────────────────────────────────────────────────

@router.post("/cards/{card_id}/checklists", status_code=201)
def create_checklist(card_id: int, body: schemas.ChecklistCreate, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        checklists.create_checklist(cur, actor_from_session(user), card_id, body.title)
    return _card(card_id)


@router.patch("/checklists/{checklist_id}")
def rename_checklist(checklist_id: int, body: schemas.ChecklistUpdate, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        card_id = checklists.rename_checklist(cur, actor_from_session(user), checklist_id, body.title)
    return _card(card_id)


@router.post("/checklists/{checklist_id}/move")
def move_checklist(checklist_id: int, body: schemas.MoveRequest, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        card_id = checklists.move_checklist(cur, actor_from_session(user), checklist_id, body.index)
    return _card(card_id)


@router.delete("/checklists/{checklist_id}")
def delete_checklist(checklist_id: int, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        card_id = checklists.delete_checklist(cur, actor_from_session(user), checklist_id)
    return _card(card_id)


@router.post("/checklists/{checklist_id}/items", status_code=201)
def create_item(checklist_id: int, body: schemas.ItemCreate, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        item_id = checklists.create_item(cur, actor_from_session(user), checklist_id, body.text)
        cur.execute("SELECT c.card_id FROM checklists c WHERE c.id = %s", (checklist_id,))
        card_id = cur.fetchone()["card_id"]
    return {"itemId": item_id, "card": _card(card_id)}


@router.patch("/items/{item_id}")
def update_item(item_id: int, body: schemas.ItemUpdate, user: dict = Depends(require_admin)):
    fields = {name: getattr(body, name) for name in body.model_fields_set if getattr(body, name) is not None}
    with write_tx() as cur:
        card_id = checklists.update_item(cur, actor_from_session(user), item_id, fields)
    return _card(card_id)


@router.post("/items/{item_id}/move")
def move_item(item_id: int, body: schemas.ItemMoveRequest, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        card_id = checklists.move_item(cur, actor_from_session(user), item_id, body.checklistId, body.index)
    return _card(card_id)


@router.delete("/items/{item_id}")
def delete_item(item_id: int, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        card_id = checklists.delete_item(cur, actor_from_session(user), item_id)
    return _card(card_id)


# ── 留言 ────────────────────────────────────────────────────────────────

@router.post("/cards/{card_id}/comments", status_code=201)
def create_comment(card_id: int, body: schemas.CommentCreate, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        comments.create_comment(cur, actor_from_session(user), card_id, body.body, body.parentId)
    return _card(card_id)


@router.put("/comments/{comment_id}/reactions")
def set_reaction(comment_id: int, body: schemas.ReactionSet, user: dict = Depends(require_admin)):
    """加上（active=true）或拿掉（false）自己對這則留言的某個表情；別人的表情不會被動到。"""
    with write_tx() as cur:
        card_id = reactions.set_reaction(cur, actor_from_session(user), comment_id, body.emoji, body.active)
    return _card(card_id)


@router.patch("/comments/{comment_id}")
def update_comment(comment_id: int, body: schemas.CommentBody, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        card_id = comments.update_comment(cur, actor_from_session(user), comment_id, body.body)
    return _card(card_id)


@router.delete("/comments/{comment_id}")
def delete_comment(comment_id: int, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        card_id = comments.delete_comment(cur, actor_from_session(user), comment_id)
    return _card(card_id)
