"""引導發言（V1-S6-04／05／06／07／08）：挑哪些建議問題給員工看。

建議問題由 RAG 事先產生、驗證過答得出來，並且每次都依這位員工的權限過濾（rag_client.suggestions）；
這裡只做「從那份清單挑」：不呼叫 AI、不快取、不存任何員工輸入的文字。
- 開窗：從清單隨機挑 4 個，常被點、回饋好的比較容易被挑中，回饋差的比較少出現（但不會完全消失）。
- 輸入預測：RAG 只比對現成的清單（輸入的字不經過 AI）；這裡再依同樣的權重排序，取 3 個。
- 回答後追問：只從這次回答引用的文件裡挑 3 個，並排除跟剛問的問題一樣的。"""

import logging
import math
import random
import re

from starlette.concurrency import run_in_threadpool

from . import rag_client, suggestion_store
from .config import config

log = logging.getLogger("assistant.suggestions")

OPENING_COUNT = 4
TYPEAHEAD_COUNT = 3
FOLLOWUP_COUNT = 3
# 先向 RAG 要一批（隨機順序）再挑：池子比顯示的數量大，才有「每次不完全一樣」與依權重挑選的空間。
OPENING_POOL = 40
TYPEAHEAD_POOL = 30
FOLLOWUP_POOL = 20
MAX_QUERY_CHARS = 60
MAX_FOLLOWUP_DOCS = 5

_PUNCT = re.compile(r"[\s、，,。.？?！!：:；;「」『』“”\"'（）()\-]+")


def normalize(text: str) -> str:
    return _PUNCT.sub("", str(text or "")).lower()


def weight(stats: dict | None) -> float:
    """挑選的權重：沒有紀錄是 1；被點得多加一點（對數，免得一直是同幾個）、有幫助加、沒幫助扣更多；
    最低 0.2，回饋差的只是變少，不會完全消失（可能只是剛好遇到不合適的情境）。"""
    if not stats:
        return 1.0
    value = 1.0 + math.log1p(stats.get("clicks", 0)) + 2.0 * stats.get("good", 0) - 3.0 * stats.get("bad", 0)
    return max(0.2, value)


def pick(items: list[rag_client.Suggestion], stats: dict[str, dict], count: int, rng=random) -> list[rag_client.Suggestion]:
    """依權重不重複地挑 count 個（Efraimidis–Spirakis：key = u^(1/w)，取最大的），問法重複的只留一個。"""
    keyed = sorted(
        ((rng.random() ** (1.0 / weight(stats.get(item.id))), item) for item in items), key=lambda pair: pair[0], reverse=True,
    )
    chosen: list[rag_client.Suggestion] = []
    seen: set[str] = set()
    for _key, item in keyed:
        marker = normalize(item.question)
        if not marker or marker in seen:
            continue
        seen.add(marker)
        chosen.append(item)
        if len(chosen) >= count:
            break
    return chosen


def without_asked(items: list[rag_client.Suggestion], asked: str) -> list[rag_client.Suggestion]:
    """排除跟剛問的問題一樣（或其中一個包含另一個）的建議：追問建議不能把剛問過的又列一次。"""
    target = normalize(asked)
    if not target:
        return items
    return [item for item in items if normalize(item.question) not in target and target not in normalize(item.question)]


def view(items: list[rag_client.Suggestion]) -> list[dict]:
    """給畫面的樣子：只有編號與問題文字（不洩漏它來自哪個知識庫或文件）。"""
    return [{"id": item.id, "question": item.question} for item in items]


async def _stats(items: list[rag_client.Suggestion]) -> dict[str, dict]:
    if not config.db_ready or not items:
        return {}
    try:
        return await run_in_threadpool(suggestion_store.stats_for, [item.id for item in items])
    except Exception:
        log.exception("suggestion stats failed")  # 沒有統計只是不加權，照樣能挑
        return {}


async def opening(user_id: str) -> list[dict]:
    if not config.suggestions_enabled:
        return []
    try:
        items = await rag_client.suggestions(user_id, limit=OPENING_POOL)
    except rag_client.RagUnavailable:
        return []
    return view(pick(items, await _stats(items), OPENING_COUNT))


async def typeahead(user_id: str, text: str) -> list[dict]:
    text = str(text or "").strip()[:MAX_QUERY_CHARS]
    if not config.suggestions_enabled or len(text) < 2:
        return []
    try:
        items = await rag_client.suggestions(user_id, limit=TYPEAHEAD_POOL, query=text)
    except rag_client.RagUnavailable:
        return []
    # 跟輸入框裡一模一樣的就不用再提示了
    items = [item for item in items if normalize(item.question) != normalize(text)]
    return view(pick(items, await _stats(items), TYPEAHEAD_COUNT))


def cited_docs(sources: list[dict]) -> list[tuple[str, str]]:
    """這次回答引用的文件（知識庫編號、文件編號），不重複、保持引用順序、最多 5 份。"""
    docs: list[tuple[str, str]] = []
    for source in sources or []:
        pair = (str(source.get("collection_id") or ""), str(source.get("external_ref") or ""))
        if pair[0] and pair[1] and pair not in docs:
            docs.append(pair)
    return docs[:MAX_FOLLOWUP_DOCS]


async def followups(user_id: str, sources: list[dict], asked: str) -> list[dict]:
    """回答之後的建議追問：來自這次引用的文件。任何一步出問題都只是沒有建議，不影響回答。"""
    docs = cited_docs(sources)
    if not config.suggestions_enabled or not docs:
        return []
    try:
        items = await rag_client.suggestions(user_id, limit=FOLLOWUP_POOL, docs=docs)
    except rag_client.RagUnavailable:
        return []
    except Exception:
        log.exception("followup suggestions failed")
        return []
    items = without_asked(items, asked)
    return view(pick(items, await _stats(items), FOLLOWUP_COUNT))
