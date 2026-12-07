"""看板的唯讀查詢：整個看板（列表＋卡片摘要）與單張卡片的完整內容。

兩者都在同一個「可重複讀取、唯讀」的交易裡完成，畫面不會看到寫到一半的狀態
（例如卡片已移走、列表還沒更新）。
"""

from . import iam_directory, plan_sync
from .changes.attachments import inline_type_for
from .changes.card_dates import kind_name
from .config import config
from .database import cursor, transaction
from .errors import ApiError


def iso(value):
    return value.isoformat() if value is not None else None


def _begin_snapshot(cur) -> None:
    cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")


def dates_for(cur, card_ids: list[int]) -> dict[int, list[dict]]:
    """這些卡片的其他日期（階段截止、開會、訪談、其他），每張卡片依日期排序。到期日不在這裡，仍是卡片的 dueDate。"""
    if not card_ids:
        return {}
    cur.execute(
        "SELECT id, card_id, kind, label, on_date, note, achieved_at IS NOT NULL AS achieved FROM card_dates WHERE card_id = ANY(%s) ORDER BY on_date, id",
        (card_ids,),
    )
    found: dict[int, list[dict]] = {}
    for row in cur.fetchall():
        found.setdefault(row["card_id"], []).append({
            "id": row["id"], "kind": row["kind"], "label": row["label"], "name": kind_name(row["kind"], row["label"]),
            "date": iso(row["on_date"]), "note": row["note"], "achieved": row["achieved"],
        })
    return found


def can_see_request_details(is_admin: bool) -> bool:
    return is_admin or config.user_sees_request_details


def board_payload(board_id: int | None = None, is_admin: bool = True) -> dict:
    """某個看板（列表＋卡片摘要＋這個看板的標籤）加上所有看得到的看板清單（給懸浮切換列用）。

    board_id 沒給就是第一個看得到的看板。TODO:user 只看得到 visibility=all 的看板；指定的看板不存在或
    沒有開放給他時，一律回「找不到」（不透露它存在）。完全沒有看得到的看板時 boardId 是 None、內容是空的。
    """
    with transaction() as conn:
        cur = cursor(conn)
        _begin_snapshot(cur)
        cur.execute("SELECT revision FROM board_state")
        revision = int(cur.fetchone()["revision"])
        cur.execute(
            "SELECT b.id, b.title, b.visibility, count(c.id) AS card_count FROM boards b "
            "LEFT JOIN lists l ON l.board_id = b.id LEFT JOIN cards c ON c.list_id = l.id "
            "WHERE %s OR b.visibility = 'all' GROUP BY b.id ORDER BY b.position, b.id",
            (is_admin,),
        )
        boards = [
            {"id": row["id"], "title": row["title"], "visibility": row["visibility"], "cardCount": row["card_count"]}
            for row in cur.fetchall()
        ]
        if board_id is None:
            current = boards[0]["id"] if boards else None
        elif any(board["id"] == board_id for board in boards):
            current = board_id
        else:
            raise ApiError("找不到這個看板（可能已被刪除，或沒有開放給你）", 404)
        if current is None:
            return {"revision": revision, "boardId": None, "boards": [], "lists": [], "labels": []}

        cur.execute("SELECT id, title, position, system_key FROM lists WHERE board_id = %s ORDER BY position, id", (current,))
        lists = [dict(row) for row in cur.fetchall()]
        cur.execute(
            "SELECT c.id, c.list_id, c.title, c.due_date, (c.description <> '') AS has_description, c.source, c.source_ref, "
            "c.done, c.source_data->>'status' AS source_status, c.source_data->>'priority' AS source_priority "
            "FROM cards c JOIN lists l ON l.id = c.list_id WHERE l.board_id = %s ORDER BY c.list_id, c.position, c.id",
            (current,),
        )
        cards = [dict(row) for row in cur.fetchall()]
        card_ids = [card["id"] for card in cards]
        cur.execute("SELECT card_id, label_id FROM card_labels WHERE card_id = ANY(%s) ORDER BY label_id", (card_ids,))
        card_labels: dict[int, list[int]] = {}
        for row in cur.fetchall():
            card_labels.setdefault(row["card_id"], []).append(row["label_id"])
        cur.execute(
            "SELECT card_id, username, display_name FROM card_members WHERE card_id = ANY(%s) ORDER BY added_at, username",
            (card_ids,),
        )
        card_members: dict[int, list[dict]] = {}
        for row in cur.fetchall():
            card_members.setdefault(row["card_id"], []).append({"username": row["username"], "name": row["display_name"] or row["username"]})
        cur.execute(
            "SELECT c.card_id, count(i.id) AS total, count(i.id) FILTER (WHERE i.done) AS done "
            "FROM checklists c LEFT JOIN checklist_items i ON i.checklist_id = c.id WHERE c.card_id = ANY(%s) GROUP BY c.card_id",
            (card_ids,),
        )
        checklist_counts = {row["card_id"]: {"done": row["done"], "total": row["total"]} for row in cur.fetchall()}
        cur.execute("SELECT card_id, count(*) AS n FROM attachments WHERE card_id = ANY(%s) GROUP BY card_id", (card_ids,))
        attachment_counts = {row["card_id"]: row["n"] for row in cur.fetchall()}
        card_dates_by_card = dates_for(cur, card_ids)
        cur.execute("SELECT card_id, count(*) AS n FROM comments WHERE card_id = ANY(%s) GROUP BY card_id", (card_ids,))
        comment_counts = {row["card_id"]: row["n"] for row in cur.fetchall()}
        cur.execute("SELECT id, name, color FROM labels WHERE board_id = %s ORDER BY lower(name), id", (current,))
        labels = [dict(row) for row in cur.fetchall()]

    cards_by_list: dict[int, list[dict]] = {}
    for card in cards:
        summary = {
            "id": card["id"],
            "title": card["title"],
            "done": card["done"],
            "dueDate": iso(card["due_date"]),
            "dates": card_dates_by_card.get(card["id"], []),
            "hasDescription": card["has_description"],
            "labelIds": card_labels.get(card["id"], []),
            "members": card_members.get(card["id"], []),
            "checklist": checklist_counts.get(card["id"], {"done": 0, "total": 0}),
            "attachmentCount": attachment_counts.get(card["id"], 0),
            "commentCount": comment_counts.get(card["id"], 0),
            "source": None,
        }
        if card["source"] != "manual":
            summary["source"] = {
                "kind": card["source"],
                "ref": card["source_ref"],
                "status": card["source_status"],
                "priority": card["source_priority"],
            }
        cards_by_list.setdefault(card["list_id"], []).append(summary)
    return {
        "revision": revision,
        "boardId": current,
        "boards": boards,
        "lists": [
            {"id": item["id"], "title": item["title"], "systemKey": item["system_key"], "cards": cards_by_list.get(item["id"], [])}
            for item in lists
        ],
        "labels": labels,
        "avatars": iam_directory.avatar_versions({member["username"] for people in card_members.values() for member in people}),
    }


def source_view(card: dict, is_admin: bool) -> dict | None:
    if card["source"] == "manual":
        return None
    data = card["source_data"] or {}
    view = {
        "kind": card["source"],
        "ref": card["source_ref"],
        "syncedAt": iso(card["source_synced_at"]),
        "status": data.get("status"),
        "priority": data.get("priority"),
        "detailsVisible": can_see_request_details(is_admin),
    }
    if view["detailsVisible"]:
        view["data"] = data
    return view


def auto_view(row: dict) -> dict:
    """待辦清單或項目是不是上傳企劃書時由系統自動新增的（plan_sync.py）：是就回 {"auto": {at, by, source}}，人工建立的回 {}（不多一個欄位）。"""
    if row["auto_added_at"] is None:
        return {}
    return {"auto": {"at": iso(row["auto_added_at"]), "by": row["auto_added_by"], "source": row["auto_source"]}}


def card_payload(card_id: int, is_admin: bool) -> dict:
    with transaction() as conn:
        cur = cursor(conn)
        _begin_snapshot(cur)
        cur.execute(
            "SELECT c.*, l.title AS list_title, l.board_id, b.visibility AS board_visibility FROM cards c "
            "JOIN lists l ON l.id = c.list_id JOIN boards b ON b.id = l.board_id WHERE c.id = %s",
            (card_id,),
        )
        card = cur.fetchone()
        # 沒有開放給你的看板上的卡片，跟不存在一樣回「找不到」，不透露它存在。
        if not card or (not is_admin and card["board_visibility"] != "all"):
            raise ApiError("找不到這張卡片（可能已被刪除，或沒有開放給你）", 404)
        card = dict(card)
        cur.execute("SELECT label_id FROM card_labels WHERE card_id = %s ORDER BY label_id", (card_id,))
        label_ids = [row["label_id"] for row in cur.fetchall()]
        cur.execute("SELECT username, display_name FROM card_members WHERE card_id = %s ORDER BY added_at, username", (card_id,))
        members = [{"username": row["username"], "name": row["display_name"] or row["username"]} for row in cur.fetchall()]
        cur.execute("SELECT id, title, auto_added_at, auto_added_by, auto_source FROM checklists WHERE card_id = %s ORDER BY position, id", (card_id,))
        checklists = [{"id": row["id"], "title": row["title"], "items": [], **auto_view(row)} for row in cur.fetchall()]
        by_id = {item["id"]: item for item in checklists}
        if by_id:
            cur.execute(
                "SELECT id, checklist_id, text, done, auto_added_at, auto_added_by, auto_source FROM checklist_items WHERE checklist_id = ANY(%s) ORDER BY position, id",
                (list(by_id),),
            )
            for row in cur.fetchall():
                by_id[row["checklist_id"]]["items"].append({"id": row["id"], "text": row["text"], "done": row["done"], **auto_view(row)})
        cur.execute(
            "SELECT id, filename, content_type, size, uploaded_by_name, created_at FROM attachments WHERE card_id = %s ORDER BY id",
            (card_id,),
        )
        attachments = [
            {
                "id": row["id"],
                "filename": row["filename"],
                "size": row["size"],
                "inline": inline_type_for(row["filename"]) is not None,
                "uploadedByName": row["uploaded_by_name"],
                "createdAt": iso(row["created_at"]),
            }
            for row in cur.fetchall()
        ]
        cur.execute(
            "SELECT id, author_username, author_name, body, parent_id, created_at, edited_at FROM comments "
            "WHERE card_id = %s ORDER BY created_at DESC, id DESC LIMIT 200",
            (card_id,),
        )
        comments = [
            {
                "id": row["id"],
                "parentId": row["parent_id"],
                "authorUsername": row["author_username"],
                "authorName": row["author_name"] or row["author_username"],
                "body": row["body"],
                "createdAt": iso(row["created_at"]),
                "editedAt": iso(row["edited_at"]),
                "reactions": [],
            }
            for row in cur.fetchall()
        ]
        by_comment = {item["id"]: item for item in comments}
        if by_comment:
            cur.execute(
                "SELECT comment_id, emoji, username, display_name FROM comment_reactions WHERE comment_id = ANY(%s) ORDER BY created_at, username",
                (list(by_comment),),
            )
            for row in cur.fetchall():
                groups = by_comment[row["comment_id"]]["reactions"]
                group = next((item for item in groups if item["emoji"] == row["emoji"]), None)
                if group is None:
                    group = {"emoji": row["emoji"], "users": []}
                    groups.append(group)
                group["users"].append({"username": row["username"], "name": row["display_name"] or row["username"]})
        cur.execute(
            "SELECT id, actor_username, actor_name, kind, message, created_at FROM activities "
            "WHERE card_id = %s ORDER BY created_at DESC, id DESC LIMIT 200",
            (card_id,),
        )
        activities = [
            {
                "id": row["id"],
                "actorUsername": row["actor_username"],
                "actorName": row["actor_name"] or row["actor_username"],
                "kind": row["kind"],
                "message": row["message"],
                "createdAt": iso(row["created_at"]),
            }
            for row in cur.fetchall()
        ]
        # 企劃書來源最近一次的讀取結果（系統板與版本交接的一部分，只有管理部看得到）
        plan_view = plan_sync.view(cur, card_id, card["title"], card["description"], [item["filename"] for item in attachments]) if is_admin else None
        dates = dates_for(cur, [card_id]).get(card_id, [])  # 查詢要在交易裡做：return 的字典已經在 with 外面，連線早就還給連線池了
    return {
        "id": card["id"],
        "boardId": card["board_id"],
        "listId": card["list_id"],
        "listTitle": card["list_title"],
        "title": card["title"],
        "description": card["description"],
        "dueDate": iso(card["due_date"]),
        "dates": dates,
        "done": card["done"],
        "doneAt": iso(card["done_at"]),
        "doneBy": card["done_by"],
        "createdBy": card["created_by"],
        "createdAt": iso(card["created_at"]),
        "updatedAt": iso(card["updated_at"]),
        "labelIds": label_ids,
        "members": members,
        "checklists": checklists,
        "planSync": plan_view,
        "attachments": attachments,
        "comments": comments,
        "activities": activities,
        "source": source_view(card, is_admin),
        "avatars": iam_directory.avatar_versions(
            {item["username"] for item in members}
            | {item["authorUsername"] for item in comments}
            | {item["actorUsername"] for item in activities}
            | {user["username"] for item in comments for group in item["reactions"] for user in group["users"]}
        ),
    }
