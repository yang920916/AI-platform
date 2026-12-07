"""系統板的企劃書來源：開發版（管理部 TODO 看板）上，對得到這個系統的卡片裡的企劃書。

使用者在開發版上更新企劃書，系統板就自己去讀，不用另外上傳或登記：
  * 卡片怎麼對到系統：跟其他進度一樣——卡片標題或標籤出現這個系統的別名（「定位」分頁可以加別名）；不分進行中或已完成、不限多久以前的卡片；
  * 哪些算企劃書：卡片標題或標籤有「企劃書、企劃案、規劃書、proposal」的卡片（整張卡片都當企劃書：內文是 Markdown、附件 .md／.txt／.docx／.pdf 都讀），
    其他對得到的卡片會讀檔名有這些字的附件，以及符合「系統名v版本-主要功能」且內容有企劃書格式的附件；
  * 讀法：卡片內文直接讀；附件用 attachment_text.py（跟每日學習同一套：只用標準函式庫讀 docx、PDF 在獨立子行程、有大小與時間上限）轉成文字，
    讀不了的附件（加密、掃描檔、太大…）不是默默略過，而是列出檔名與原因（skipped），畫面會顯示；
  * 一份一份交給 system_plan.parse 判斷階段與狀態。同標題、同簡稱的多個版本只算最新的（system_plan.combine）。
只讀、不改卡片；附件的文字結果在記憶體快取（附件內容不會變，換檔案就是新的附件編號）。最多讀最近更新的 MAX_SOURCES 份。
"""

import threading
from pathlib import PurePosixPath

from . import attachment_text, plan_numbering, progress_todo, system_plan
from .config import config
from .database import cursor, transaction

PLAN_WORDS = ("企劃書", "企劃案", "規劃書", "proposal")
SUFFIXES = (".md", ".txt", ".docx", ".pdf", ".doc")  # .doc（舊版 Word）讀不了，但要列出來並說明原因
MAX_SOURCES = 12
CACHE_LIMIT = 64

_cache: dict[int, tuple[str | None, str, bool]] = {}  # 附件編號 → (文字, 讀不了的原因, 是否被截斷)
_lock = threading.Lock()


def is_plan_name(text: str) -> bool:
    lowered = (text or "").casefold()
    return any(word in lowered for word in PLAN_WORDS)


def is_plan_filename(filename: str) -> bool:
    """附件檔名像不像企劃書：有企劃書用語，或符合檔名規範「系統名v版本-主要功能」（plan_numbering.parse_plan_filename；檔名不用寫「企劃書」）。"""
    return is_plan_name(filename) or plan_numbering.parse_plan_filename(filename) is not None


def only_by_naming(filename: str) -> bool:
    """只因為符合檔名規範才算企劃書（沒有企劃書用語）：這種附件要內容真的像企劃書才讀，不然就是個名字剛好像的檔案，不能留「讀不到」的提醒。"""
    return not is_plan_name(filename) and plan_numbering.parse_plan_filename(filename) is not None


def _suffix(filename: str) -> str:
    return PurePosixPath(filename.lower()).suffix


def _attachment_text(attachment: dict) -> tuple[str | None, str, bool]:
    key = attachment["id"]
    with _lock:
        if key in _cache:
            return _cache[key]
    if attachment["size"] > config.max_upload_bytes:
        result = (None, "檔案太大，讀不了", False)
    else:
        with transaction() as conn:
            cur = cursor(conn)
            cur.execute("SELECT content FROM attachments WHERE id = %s", (key,))
            row = cur.fetchone()
        if row is None:
            return (None, "附件已經不在了", False)
        try:
            extracted = attachment_text.extract(attachment["filename"], bytes(row["content"]), attachment["content_type"])
            result = (extracted.text, "", extracted.truncated)
        except attachment_text.AttachmentSkip as skip:
            result = (None, str(skip), False)
        except Exception:  # noqa: BLE001 — 附件是別人傳的檔案，讀壞了只影響這一份；不快取，下次再試
            return (None, "附件讀取時發生未預期的錯誤", False)
    with _lock:
        if len(_cache) >= CACHE_LIMIT:
            _cache.clear()
        _cache[key] = result
    return result


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def _source(kind: str, card: dict, at, filename: str | None, truncated: bool) -> dict:
    where = f"開發版卡片「{card['title']}」"
    return {
        "kind": kind, "cardId": card["id"], "boardId": card["board_id"], "cardTitle": card["title"], "filename": filename,
        "label": where if kind == "card" else f"{where}的附件 {filename}", "at": at.isoformat() if at else None, "truncated": truncated,
    }


def documents_for(cards: list[dict], aliases: list[str]) -> tuple[list[dict], list[dict]]:
    """這個系統（別名）在開發版上的企劃書：(documents, skipped)。cards 是 progress_todo.load_cards() 的全部卡片。"""
    matched = {card["id"]: card for card, _ in progress_todo.matched(cards, aliases)}
    if not matched:
        return [], []
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT id, card_id, filename, content_type, size, created_at FROM attachments WHERE card_id = ANY(%s) ORDER BY id", (list(matched),))
        attachments = [dict(row) for row in cur.fetchall()]
    by_card: dict[int, list[dict]] = {}
    for attachment in attachments:
        by_card.setdefault(attachment["card_id"], []).append(attachment)
    plan_cards = {card_id for card_id, card in matched.items() if is_plan_name(card["title"]) or any(is_plan_name(label) for label in card["labels"])}

    sources = []  # (kind, 卡片, 附件, 更新時間)
    for card_id, card in matched.items():
        for attachment in by_card.get(card_id, []):
            if _suffix(attachment["filename"]) in SUFFIXES and (card_id in plan_cards or is_plan_filename(attachment["filename"])):
                sources.append(("attachment", card, attachment, attachment["created_at"]))
        if card_id in plan_cards:
            sources.append(("card", card, None, card["updated_at"]))
    sources.sort(key=lambda item: item[3], reverse=True)
    sources = sources[:MAX_SOURCES]

    descriptions: dict[int, str] = {}
    card_ids = [card["id"] for kind, card, _, _ in sources if kind == "card"]
    if card_ids:
        with transaction() as conn:
            cur = cursor(conn)
            cur.execute("SELECT id, description FROM cards WHERE id = ANY(%s)", (card_ids,))
            descriptions = {row["id"]: row["description"] or "" for row in cur.fetchall()}

    documents, skipped = [], []
    for kind, card, attachment, at in sources:
        if kind == "card":
            text = descriptions.get(card["id"], "").strip()
            if not text:
                continue
            documents.append(system_plan.parse(text, f"card:{card['id']}", at.isoformat(), card["title"], _source("card", card, at, None, False)))
            continue
        text, reason, truncated = _attachment_text(attachment)
        if text is None:
            skipped.append({"name": attachment["filename"], "reason": reason, "cardId": card["id"], "boardId": card["board_id"], "cardTitle": card["title"]})
            continue
        stem = PurePosixPath(attachment["filename"]).stem
        document = system_plan.parse(text, f"attachment:{attachment['id']}", at.isoformat(), stem, _source("attachment", card, at, attachment["filename"], truncated))
        if only_by_naming(attachment["filename"]) and not document["numbered"].looks_like_plan:
            continue  # 檔名像規範、內容卻不是企劃書：不算
        documents.append(document)
    return documents, skipped
