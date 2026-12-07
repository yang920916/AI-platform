"""把一份文件切成「一段一筆條目」，給來源系統是正本的知識庫用（會議同步、管理部）。

RAG 內自建的知識庫整份文件存成一份文件，由 snapshot 的切塊策略再切成可檢索的 chunk；
會議同步與管理部知識庫的正本在來源系統，內容是一條一條的條目、一筆條目只算一個向量，
所以檔案要先在這裡切成數段，每段一筆條目寫回來源系統。

純函式、沒有任何 I/O：預覽與實際寫入用同一個函式，所以預覽看到什麼、寫進去就是什麼。"""

from dataclasses import dataclass

from . import chunker
from .config import config

MAX_TERM_CHARS = 100


@dataclass(frozen=True)
class Segment:
    term: str      # 條目標題：檔名加章節（單段時就是檔名）
    definition: str  # 條目內容：這一段的文字


def _strip_heading_prefix(content: str) -> str:
    """多段時 chunker 會在內容前面加「【檔名 › 章節】」給向量用；條目標題已經有章節，內容不重複。"""
    if content.startswith("【") and "】\n" in content:
        return content.split("】\n", 1)[1]
    return content


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def segment_document(title: str, body: str) -> list[Segment]:
    """回傳依標題與段落切好的條目；沒有內容回傳空清單（呼叫端要擋下）。
    同一份文件裡標題重複（同一章被切成好幾段）時加上「（第 k／n 段）」，避免條目看起來一樣。"""
    title = " ".join((title or "").split()) or "未命名文件"
    body = (body or "").strip()
    if not body:
        return []
    drafts = chunker.plan_chunks(
        body, strategy=chunker.STRATEGY_HEADING_V1, title=title,
        target_chars=config.segment_target_chars, max_chars=config.segment_max_chars, min_chars=config.segment_min_chars,
    )
    terms = [_clip(" › ".join(draft.heading_path) or title, MAX_TERM_CHARS) for draft in drafts]
    totals: dict[str, int] = {}
    for term in terms:
        totals[term] = totals.get(term, 0) + 1
    seen: dict[str, int] = {}
    segments = []
    for draft, term in zip(drafts, terms):
        text = _strip_heading_prefix(draft.content).strip()
        if not text:
            continue
        if totals[term] > 1:
            seen[term] = seen.get(term, 0) + 1
            term = _clip(term, MAX_TERM_CHARS - 12) + f"（第 {seen[term]}／{totals[term]} 段）"
        segments.append(Segment(term, text))
    return segments
