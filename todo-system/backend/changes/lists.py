from .. import history
from ..errors import ApiError
from ..tx import set_positions
from .lookup import get_board, get_list


def create_list(cur, actor: dict, board_id: int, title: str) -> int:
    get_board(cur, board_id)
    cur.execute("SELECT COALESCE(max(position) + 1, 0) AS next FROM lists WHERE board_id = %s", (board_id,))
    position = cur.fetchone()["next"]
    cur.execute(
        "INSERT INTO lists (board_id, title, position, created_by) VALUES (%s, %s, %s, %s) RETURNING id",
        (board_id, title, position, actor["username"]),
    )
    list_id = cur.fetchone()["id"]
    history.record(cur, actor, "list_created", f"新增了列表「{title}」", list_id=list_id, entity_id=list_id, entity_label=title, changes=[history.change("名稱", after=title)])
    return list_id


def rename_list(cur, actor: dict, list_id: int, title: str) -> int:
    """回傳列表所屬的看板編號（呼叫端用它回傳最新的看板）。"""
    row = get_list(cur, list_id)
    cur.execute("UPDATE lists SET title = %s WHERE id = %s", (title, list_id))
    if title != row["title"]:
        history.record(
            cur, actor, "list_renamed", f"將列表「{row['title']}」改名為「{title}」",
            list_id=list_id, entity_id=list_id, entity_label=title, changes=[history.change("名稱", row["title"], title)],
        )
    return row["board_id"]


def move_list(cur, actor: dict, list_id: int, index: int) -> int:
    row = get_list(cur, list_id)
    cur.execute("SELECT id FROM lists WHERE board_id = %s ORDER BY position, id", (row["board_id"],))
    before = [r["id"] for r in cur.fetchall()]
    ordered = [item for item in before if item != list_id]
    ordered.insert(min(index, len(ordered)), list_id)
    set_positions(cur, "lists", ordered)
    if ordered != before:  # 放回原位不算調整順序
        history.record(
            cur, actor, "list_moved", f"將列表「{row['title']}」從第 {before.index(list_id) + 1} 個調整到第 {ordered.index(list_id) + 1} 個",
            list_id=list_id, entity_id=list_id, entity_label=row["title"],
            changes=[history.change("位置", str(before.index(list_id) + 1), str(ordered.index(list_id) + 1))],
        )
    return row["board_id"]


def delete_list(cur, actor: dict, list_id: int) -> int:
    row = get_list(cur, list_id)
    if row["system_key"]:
        raise ApiError("這是系統使用的列表（需求提報同步或工具間助理代送會把卡片放在這裡），不能刪除；可以改名。", 409)
    cur.execute("SELECT count(*) AS n FROM cards WHERE list_id = %s", (list_id,))
    if cur.fetchone()["n"]:
        raise ApiError("列表裡還有卡片。請先把卡片移到其他列表或刪除，再刪除列表。", 409)
    history.record(cur, actor, "list_deleted", f"刪除了列表「{row['title']}」", list_id=list_id, entity_id=list_id, entity_label=row["title"], changes=[history.change("名稱", row["title"])])
    cur.execute("DELETE FROM lists WHERE id = %s", (list_id,))
    cur.execute("SELECT id FROM lists WHERE board_id = %s ORDER BY position, id", (row["board_id"],))
    set_positions(cur, "lists", [r["id"] for r in cur.fetchall()])
    return row["board_id"]
