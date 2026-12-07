"""寫入交易與活動紀錄。

每筆寫入都從 write_tx() 開始：先把 board_state 的修訂號加一（同時取得那一列的鎖），所以同一時間
只有一筆寫入在進行，卡片與列表的重新排序不會因為兩人同時操作而打架。畫面定時只問修訂號，
沒變就不重新載入。
"""

import contextlib
import threading

from . import history, notifications
from .database import cursor, transaction

SYSTEM_ACTOR = {"username": "system", "name": "系統（自動）"}

# 看板剛剛有寫入成功（交易已提交）：叫醒行事曆同步，讓卡片的到期日改了之後幾秒內就送去中央 IAM，
# 不必等下一輪輪詢。只在同一個行程內有效；別的行程寫的，同步迴圈本來的定時輪詢仍會接手。
changed = threading.Event()


def actor_from_session(user: dict) -> dict:
    username = user.get("username", "")
    return {"username": username, "name": user.get("displayName") or username}


def bump_revision(cur) -> None:
    cur.execute("UPDATE board_state SET revision = revision + 1, updated_at = now()")


@contextlib.contextmanager
def write_tx(bump: bool = True):
    """bump=False 只先取得鎖（背景同步用）：真的改了資料才呼叫 bump_revision(cur)，
    沒有任何變動的同步不會讓所有人的畫面白白重新載入。"""
    with transaction() as conn:
        cur = cursor(conn)
        if bump:
            bump_revision(cur)
        else:
            cur.execute("SELECT revision FROM board_state FOR UPDATE")
        yield cur
    changed.set()  # 走到這裡表示區塊沒有丟例外、交易已提交；回滾的寫入不會叫醒同步


def current_revision() -> int:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT revision FROM board_state")
        return int(cur.fetchone()["revision"])


def log_activity(
    cur, card_id: int, actor: dict, kind: str, message: str,
    *, entity_id: int | None = None, entity_label: str = "", changes: list[dict] | None = None,
) -> None:
    """卡片活動：寫進這張卡片的活動紀錄、通知卡片成員，並且在同一個交易裡順便記一筆永久歷史
    （kind 就是歷史的操作類型；entity_*／changes 是歷史才用得到的細節，卡片活動只顯示 message）。"""
    cur.execute(
        "INSERT INTO activities (card_id, actor_username, actor_name, kind, message) VALUES (%s, %s, %s, %s, %s)",
        (card_id, actor["username"], actor["name"], kind, message[:500]),
    )
    history.record(cur, actor, kind, message, card_id=card_id, entity_id=entity_id, entity_label=entity_label, changes=changes)
    # 卡片有變動（含系統自動的需求同步）：通知這張卡片的成員。
    notifications.notify_card_change(cur, card_id, actor, message)


def touch_card(cur, card_id: int) -> None:
    cur.execute("UPDATE cards SET updated_at = now() WHERE id = %s", (card_id,))


def set_positions(cur, table: str, ordered_ids: list[int]) -> None:
    """把 ordered_ids 依序重新編號成 0, 1, 2…（table 只會是程式內固定的資料表名稱）。"""
    if not ordered_ids:
        return
    cur.execute(
        f"UPDATE {table} AS t SET position = u.pos - 1 "
        "FROM unnest(%s::bigint[]) WITH ORDINALITY AS u(id, pos) WHERE t.id = u.id",
        (ordered_ids,),
    )
