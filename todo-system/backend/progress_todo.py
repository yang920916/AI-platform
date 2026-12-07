"""系統板的進度來源之二、三：管理部 TODO 看板上的卡片與留言，以及知識庫裡「系統目前的狀態」。

卡片怎麼對到系統：**卡片標題或標籤名稱**裡出現這個系統的別名（見 system_registry.py；只比對標題與標籤，不比對內文與留言）。
每張對到的卡片都附依據（是標題還是哪個標籤、哪個別名），別名不對就到系統板改別名。系統板只有管理部看得到，所以看板的可見範圍不在這裡再過濾。
知識庫：每日自動學習整理出的 status 類條目（subject 是系統或專案名稱），用同樣的別名對。
"""

from datetime import datetime, timedelta, timezone

from . import system_registry as registry
from .database import cursor, transaction

RECENT_DONE_DAYS = 30
MAX_OPEN = 30
MAX_DONE = 10
COMMENT_SNIPPET = 140


def _snippet(text: str, limit: int = COMMENT_SNIPPET) -> str:
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def load_cards() -> list[dict]:
    """所有卡片（附列表與看板名稱、標籤、成員、最後一則留言）。看板的卡片數不大，一次讀進來由呼叫端依系統分配。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            # due_date＝最近的截止日（到期日與還沒達成的階段截止，見 card_deadlines）：系統板的逾期標示、排序都用它；開會、訪談不算截止。
            "SELECT c.id, c.title, c.done, c.done_at, "
            "(SELECT min(d.on_date) FROM card_deadlines d WHERE d.card_id = c.id AND NOT d.achieved) AS due_date, "
            "c.created_at, c.updated_at, l.title AS list_title, b.id AS board_id, b.title AS board_title, "
            "COALESCE((SELECT array_agg(lb.name ORDER BY lb.name) FROM card_labels cl JOIN labels lb ON lb.id = cl.label_id WHERE cl.card_id = c.id), '{}') AS labels, "
            "COALESCE((SELECT array_agg(m.username ORDER BY m.username) FROM card_members m WHERE m.card_id = c.id), '{}') AS members "
            "FROM cards c JOIN lists l ON l.id = c.list_id JOIN boards b ON b.id = l.board_id")
        cards = [dict(row) for row in cur.fetchall()]
        cur.execute(
            "SELECT DISTINCT ON (card_id) card_id, body, author_name, created_at FROM comments ORDER BY card_id, created_at DESC, id DESC")
        last = {row["card_id"]: row for row in cur.fetchall()}
    for card in cards:
        comment = last.get(card["id"])
        card["last_comment"] = {"body": _snippet(comment["body"]), "author": comment["author_name"], "at": comment["created_at"]} if comment else None
    return cards


def _match(card: dict, aliases: list[str]) -> dict | None:
    alias = registry.mentions(card["title"], aliases)
    if alias:
        return {"alias": alias, "where": "標題"}
    for label in card["labels"]:
        alias = registry.mentions(label, aliases)
        if alias:
            return {"alias": alias, "where": f"標籤「{label}」"}
    return None


def match_card(card: dict, aliases: list[str]) -> dict | None:
    """這張卡片（要有 title 與 labels）對不對得上別名；對上了回傳依據 {alias, where}。企劃書上傳時判斷卡片屬於哪個系統用（plan_sync.py）。"""
    return _match(card, aliases)


def matched(cards: list[dict], aliases: list[str]) -> list[tuple[dict, dict]]:
    """所有對得上別名的卡片（不分進行中或已完成、不限多久以前），附對到的依據 {alias, where}。企劃書來源（plan_cards.py）用。"""
    return [(card, found) for card in cards for found in [_match(card, aliases)] if found]


def _card_view(card: dict, found: dict) -> dict:
    return {
        "id": card["id"], "title": card["title"], "listTitle": card["list_title"], "boardId": card["board_id"], "boardTitle": card["board_title"],
        "dueDate": card["due_date"].isoformat() if card["due_date"] else None, "members": card["members"], "done": card["done"], "doneAt": card["done_at"],
        "updatedAt": card["updated_at"], "lastComment": card["last_comment"], "evidence": f"{found['where']}含「{found['alias']}」",
    }


def cards_for(cards: list[dict], aliases: list[str]) -> dict:
    now = datetime.now(timezone.utc)
    open_cards, done_cards = [], []
    for card in cards:
        found = _match(card, aliases)
        if not found:
            continue
        view = _card_view(card, found)
        if not card["done"]:
            open_cards.append(view)
        elif card["done_at"] and now - card["done_at"] <= timedelta(days=RECENT_DONE_DAYS):
            done_cards.append(view)
    key = lambda item: max(filter(None, [item["updatedAt"], item["lastComment"]["at"] if item["lastComment"] else None]))  # noqa: E731
    open_cards.sort(key=key, reverse=True)
    done_cards.sort(key=lambda item: item["doneAt"], reverse=True)
    return {"open": open_cards[:MAX_OPEN], "openCount": len(open_cards), "done": done_cards[:MAX_DONE], "doneCount": len(done_cards)}


def load_status_entries() -> list[dict]:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT id, subject, title, body, managed, updated_at FROM knowledge_entries WHERE kind = 'status' AND state = 'active' ORDER BY updated_at DESC")
        return [dict(row) for row in cur.fetchall()]


def status_for(entries: list[dict], aliases: list[str]) -> list[dict]:
    found = []
    for entry in entries:
        alias = registry.mentions(entry["subject"], aliases) or registry.mentions(entry["title"], aliases)
        if alias:
            found.append({"id": entry["id"], "subject": entry["subject"], "title": entry["title"], "body": entry["body"], "managed": entry["managed"],
                          "updatedAt": entry["updated_at"], "evidence": f"名稱含「{alias}」"})
    return found[:3]
