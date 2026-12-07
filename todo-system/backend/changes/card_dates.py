"""卡片的其他日期（管理部 TODO V6「卡片日期」）：階段截止、開會、訪談、其他（自訂名稱）。

到期日仍然是 cards.due_date（changes/cards.py 管，行為不變）；這裡管 card_dates 這張表。每一次新增、修改、刪除、勾選「已達成」
都在同一個交易裡記進卡片活動與歷史紀錄（log_activity），行事曆的對帳靠看板修訂號（tx.write_tx 加一）自己跟上。
"""

from datetime import date

from .. import history
from ..errors import ApiError
from ..tx import log_activity, touch_card
from .lookup import get_card

KINDS = {"milestone": "階段截止", "meeting": "開會", "interview": "訪談", "other": "其他"}
MAX_DATES = 20       # 一張卡片最多幾個日期（含到期日）
MAX_LABEL = 10
MAX_NOTE = 60


def kind_name(kind: str, label: str = "") -> str:
    """畫面與活動上的名稱：「其他」用使用者自己取的名稱（沒取就叫「其他」），其餘是固定的種類名稱。"""
    if kind == "other":
        return (label or "").strip() or KINDS["other"]
    return KINDS.get(kind, kind)


def describe(kind: str, label: str, on_date, note: str) -> str:
    text = f"{kind_name(kind, label)} {on_date.isoformat()}"
    return f"{text}（{note}）" if note else text


def parse_date(value) -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise ApiError("日期格式不正確", 422) from None


def _clean(kind, label, note) -> tuple[str, str, str]:
    if kind not in KINDS:
        raise ApiError("日期種類只能是階段截止、開會、訪談或其他（到期日請用卡片的到期日）", 422)
    label = " ".join(str(label or "").split())
    note = " ".join(str(note or "").split())
    if kind == "other":
        if not label:
            raise ApiError("「其他」要自己取一個名稱（最多 10 個字）", 422)
    else:
        label = ""
    if len(label) > MAX_LABEL:
        raise ApiError(f"名稱最多 {MAX_LABEL} 個字", 422)
    if len(note) > MAX_NOTE:
        raise ApiError(f"備註最多 {MAX_NOTE} 個字", 422)
    return kind, label, note


def _count(cur, card_id: int) -> int:
    """這張卡片現在有幾個日期（到期日算一個）。"""
    cur.execute("SELECT (SELECT count(*) FROM card_dates WHERE card_id = %s) + (SELECT (due_date IS NOT NULL)::int FROM cards WHERE id = %s) AS n", (card_id, card_id))
    return cur.fetchone()["n"]


def _get(cur, date_id: int) -> dict:
    cur.execute("SELECT * FROM card_dates WHERE id = %s FOR UPDATE", (date_id,))
    row = cur.fetchone()
    if row is None:
        raise ApiError("找不到這個日期（可能已被刪除）", 404)
    return dict(row)


def add_date(cur, actor: dict, card_id: int, kind: str, label: str, on_date: date, note: str) -> int:
    card = get_card(cur, card_id)
    kind, label, note = _clean(kind, label, note)
    if _count(cur, card_id) >= MAX_DATES:
        raise ApiError(f"一張卡片最多 {MAX_DATES} 個日期（含到期日）", 409)
    cur.execute(
        "INSERT INTO card_dates (card_id, kind, label, on_date, note, created_by) VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (card_id, kind, label, on_date, note, actor["username"]),
    )
    date_id = cur.fetchone()["id"]
    text = describe(kind, label, on_date, note)
    log_activity(cur, card_id, actor, "date_added", f"新增了日期：{text}", entity_id=card_id, entity_label=card["title"],
                 changes=[history.change("日期", None, text)])
    touch_card(cur, card_id)
    return date_id


def update_date(cur, actor: dict, date_id: int, fields: dict) -> int:
    """fields 只含這次要改的欄位（kind／label／date／note／achieved）；回傳卡片編號。"""
    row = _get(cur, date_id)
    card = get_card(cur, row["card_id"])
    kind = fields.get("kind", row["kind"])
    kind, label, note = _clean(kind, fields.get("label", row["label"]), fields.get("note", row["note"]))
    on_date = parse_date(fields["date"]) if "date" in fields else row["on_date"]
    before = describe(row["kind"], row["label"], row["on_date"], row["note"])
    after = describe(kind, label, on_date, note)
    sets, values = [], []
    if (kind, label, on_date, note) != (row["kind"], row["label"], row["on_date"], row["note"]):
        sets += ["kind = %s", "label = %s", "on_date = %s", "note = %s"]
        values += [kind, label, on_date, note]
    achieved_changed = None
    if "achieved" in fields:
        want = bool(fields["achieved"])
        if want and kind != "milestone":
            raise ApiError("只有階段截止可以勾「已達成」", 422)
        if want != (row["achieved_at"] is not None):
            achieved_changed = want
    if kind != "milestone" and row["achieved_at"] is not None:
        sets.append("achieved_at = NULL")  # 改成別的種類：已達成的標記沒有意義了
        sets.append("achieved_by = ''")
    if achieved_changed is True:
        sets += ["achieved_at = now()", "achieved_by = %s"]
        values.append(actor["username"])
    elif achieved_changed is False:
        sets += ["achieved_at = NULL", "achieved_by = ''"]
    if not sets:
        return row["card_id"]
    cur.execute(f"UPDATE card_dates SET {', '.join(sets)}, updated_at = now() WHERE id = %s", [*values, date_id])
    if before != after:
        log_activity(cur, row["card_id"], actor, "date_changed", f"將日期「{before}」改為「{after}」", entity_id=row["card_id"],
                     entity_label=card["title"], changes=[history.change("日期", before, after)])
    if achieved_changed is not None:
        log_activity(cur, row["card_id"], actor, "date_achieved" if achieved_changed else "date_unachieved",
                     f"{'勾選了' if achieved_changed else '取消勾選'}「{after}」已達成", entity_id=row["card_id"], entity_label=card["title"])
    touch_card(cur, row["card_id"])
    return row["card_id"]


def delete_date(cur, actor: dict, date_id: int) -> int:
    row = _get(cur, date_id)
    card = get_card(cur, row["card_id"])
    cur.execute("DELETE FROM card_dates WHERE id = %s", (date_id,))
    text = describe(row["kind"], row["label"], row["on_date"], row["note"])
    log_activity(cur, row["card_id"], actor, "date_removed", f"刪除了日期：{text}", entity_id=row["card_id"], entity_label=card["title"],
                 changes=[history.change("日期", text, None)])
    touch_card(cur, row["card_id"])
    return row["card_id"]
