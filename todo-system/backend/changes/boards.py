from .. import history
from ..errors import ApiError
from ..tx import set_positions
from .lookup import get_board


def create_board(cur, actor: dict, title: str, visibility: str) -> int:
    cur.execute("SELECT COALESCE(max(position) + 1, 0) AS next FROM boards")
    position = cur.fetchone()["next"]
    cur.execute(
        "INSERT INTO boards (title, position, visibility, created_by) VALUES (%s, %s, %s, %s) RETURNING id",
        (title, position, visibility, actor["username"]),
    )
    board_id = cur.fetchone()["id"]
    history.record(
        cur, actor, "board_created", f"新增了看板「{title}」（{history.VISIBILITY_NAMES.get(visibility, visibility)}看得到）",
        board_id=board_id, entity_id=board_id, entity_label=title,
        changes=[history.change("名稱", after=title), history.change("誰看得到", after=history.VISIBILITY_NAMES.get(visibility, visibility))],
    )
    return board_id


def update_board(cur, actor: dict, board_id: int, fields: dict) -> None:
    board = get_board(cur, board_id)
    names = history.VISIBILITY_NAMES
    if fields.get("title") is not None:
        cur.execute("UPDATE boards SET title = %s WHERE id = %s", (fields["title"], board_id))
        if fields["title"] != board["title"]:
            history.record(
                cur, actor, "board_renamed", f"將看板「{board['title']}」改名為「{fields['title']}」",
                board_id=board_id, entity_id=board_id, entity_label=fields["title"], changes=[history.change("名稱", board["title"], fields["title"])],
            )
    if fields.get("visibility") is not None:
        cur.execute("UPDATE boards SET visibility = %s WHERE id = %s", (fields["visibility"], board_id))
        if fields["visibility"] != board["visibility"]:
            title = fields.get("title") or board["title"]
            history.record(
                cur, actor, "board_visibility_changed",
                f"將看板「{title}」的可見範圍由「{names.get(board['visibility'], board['visibility'])}」改為「{names.get(fields['visibility'], fields['visibility'])}」",
                board_id=board_id, entity_id=board_id, entity_label=title,
                changes=[history.change("誰看得到", names.get(board["visibility"], board["visibility"]), names.get(fields["visibility"], fields["visibility"]))],
            )


def move_board(cur, actor: dict, board_id: int, index: int) -> None:
    board = get_board(cur, board_id)
    cur.execute("SELECT id FROM boards ORDER BY position, id")
    before = [row["id"] for row in cur.fetchall()]
    ordered = [item for item in before if item != board_id]
    ordered.insert(min(index, len(ordered)), board_id)
    set_positions(cur, "boards", ordered)
    if ordered != before:  # 放回原位不算調整順序
        history.record(
            cur, actor, "board_moved", f"將看板「{board['title']}」從第 {before.index(board_id) + 1} 個調整到第 {ordered.index(board_id) + 1} 個",
            board_id=board_id, entity_id=board_id, entity_label=board["title"],
            changes=[history.change("位置", str(before.index(board_id) + 1), str(ordered.index(board_id) + 1))],
        )


def delete_board(cur, actor: dict, board_id: int) -> None:
    """沒有卡片、也不是系統列表（需求提報同步的落點）所在的看板才能刪；它的空列表與標籤一併刪除。"""
    board = get_board(cur, board_id)
    cur.execute("SELECT count(*) AS n FROM lists WHERE board_id = %s AND system_key IS NOT NULL", (board_id,))
    if cur.fetchone()["n"]:
        raise ApiError("這個看板有系統使用的列表（需求提報同步或工具間助理代送會把卡片放在這裡），不能刪除；可以改名。", 409)
    cur.execute(
        "SELECT count(*) AS n FROM cards c JOIN lists l ON l.id = c.list_id WHERE l.board_id = %s", (board_id,)
    )
    if cur.fetchone()["n"]:
        raise ApiError(f"看板「{board['title']}」裡還有卡片。請先刪除卡片（或確認不再需要），再刪除看板。", 409)
    history.record(cur, actor, "board_deleted", f"刪除了看板「{board['title']}」", board_id=board_id, entity_id=board_id, entity_label=board["title"], changes=[history.change("名稱", board["title"])])
    cur.execute("DELETE FROM lists WHERE board_id = %s", (board_id,))
    cur.execute("DELETE FROM boards WHERE id = %s", (board_id,))
    cur.execute("SELECT id FROM boards ORDER BY position, id")
    set_positions(cur, "boards", [row["id"] for row in cur.fetchall()])
