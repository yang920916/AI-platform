"""建議問題的產生與檢查（工具間助理 V1-S6-01／02／03）。

流程（一輪 process_batch 處理同一個知識庫最多 suggest_batch_docs 份文件）：
  1. 把「開放給工具間助理、還沒處理過（或內容改過）」的文件挑出來；
  2. 請地端 AI 替每份文件寫 N 個「只靠這份文件就答得出來」的問題（背景、低優先權）；
  3. 每個問題用 RAG 自己的檢索（向量＋關鍵字，跟員工提問同一套）在該知識庫裡回頭查一次，
     原文件沒排進前幾名的就丟掉——所以點下去的建議問題都答得出來（S6-02）；
  4. 通過的存起來。文件改了（內容雜湊變）就重做，文件刪了就一併清掉（S6-03）。

任何 AI／向量服務的問題都只是記一筆失敗、稍後重試，不會影響建索引或查詢。"""

import json
import re
import traceback

from . import collections_repo, database
from . import embedding_client as embedding_client_module
from . import query_service
from . import suggest_client as suggest_client_module
from . import suggestions_repo
from .config import config
from .embedding_client import EmbeddingUnavailableError
from .suggest_client import SuggestUnavailable

GEN_SYSTEM = (
    "你是公司內部知識庫的整理員。請閱讀使用者給的文件，寫出 {n} 個「員工會真的拿來問、而且只靠這份文件就答得出來」的問題。\n"
    "規則：\n"
    "1. 每個問題要單獨成立：員工看不到文件，所以不能出現「這份文件」「本文」「文中」「上述」「以下」這類指代。\n"
    "2. 用繁體中文、口語、一句話（30 字內），結尾用問號。\n"
    "3. 問題要針對文件裡有寫的具體內容（規定、步驟、數字、對象），不要問文件沒寫的事。\n"
    "4. 幾個問題的問法與重點要不同。\n"
    '只輸出 JSON：{{"questions": ["…", "…"]}}，不要其他文字。'
)

MIN_QUESTION_CHARS = 5
MAX_QUESTION_CHARS = 60
# 問題裡不能指向「這份文件」：員工看建議問題時沒有文件在手上
_REFERS_TO_DOCUMENT = re.compile(r"(這份|本|該|此)(文件|文章|文檔|資料|內容|文)|文中|文內|內文|上述|下列|以下")
_URL = re.compile(r"https?://|www\.", re.IGNORECASE)
_LEADING_MARK = re.compile(r"^\s*(?:[-*•·]+|\d+\s*[.、)）:：]|[（(]\d+[)）]|Q\d*\s*[:：.]|問題?\s*\d*\s*[:：.])\s*", re.IGNORECASE)
_QUESTION_WORD = re.compile(r"嗎|什麼|甚麼|如何|怎麼|怎樣|哪|幾|是否|多少|為什麼|為何|能不能|可不可以|要不要|有沒有|需不需要")


def build_messages(title: str, content: str) -> tuple[str, str]:
    body = content.strip()[: config.suggest_max_doc_chars]
    return GEN_SYSTEM.format(n=config.suggest_per_doc), f"文件標題：{title}\n\n文件內容：\n{body}"


def parse_questions(raw: str) -> list[str]:
    """從模型回覆取出問題清單。優先認 JSON（物件裡的 questions、或直接一個陣列）；
    模型沒照格式時退回逐行找看起來像問題的行。取不到就回空清單。"""
    text = (raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
    for opener, closer in (("{", "}"), ("[", "]")):
        start, end = text.find(opener), text.rfind(closer)
        if start == -1 or end <= start:
            continue
        try:
            data = json.loads(text[start : end + 1])
        except ValueError:
            continue
        if isinstance(data, dict):
            data = data.get("questions")
        if isinstance(data, list):
            return [item for item in data if isinstance(item, str)]
    return [line for line in text.splitlines() if line.strip() and ("?" in line or "？" in line)]


def clean_questions(candidates: list[str]) -> list[str]:
    """整理成能直接顯示的建議問題：單行、長度合理、結尾問號、不指向文件、不含網址、不重複。"""
    kept: list[str] = []
    seen: set[str] = set()
    for item in candidates:
        question = " ".join(str(item).split())
        for _ in range(3):  # 「- Q: …」這種疊在一起的標記要一層一層剝
            stripped = _LEADING_MARK.sub("", question)
            if stripped == question:
                break
            question = stripped
        question = question.strip().strip("「」\"'")
        if not (MIN_QUESTION_CHARS <= len(question) <= MAX_QUESTION_CHARS):
            continue
        if _REFERS_TO_DOCUMENT.search(question) or _URL.search(question):
            continue
        if not question.endswith(("?", "？")):
            if not _QUESTION_WORD.search(question):
                continue
            question += "？"
        question = question[:-1] + "？" if question.endswith("?") else question
        key = re.sub(r"\s+", "", question)
        if key in seen:
            continue
        seen.add(key)
        kept.append(question)
    return kept


def verify_questions(chunks: list, external_ref: str, questions: list[str]) -> list[str]:
    """回頭檢索：問題丟進該知識庫（向量＋關鍵字，門檻沿用 RAG_ME_DEFAULT_MIN_SCORE），
    原文件排在前 suggest_verify_top_k 段之內才算「查得到」。"""
    effective_min = config.me_default_min_score
    passed: list[str] = []
    for question in questions:
        vector = embedding_client_module.embedding_client.embed(question)
        scored = query_service.score_rows(vector, chunks)
        query_service.apply_keyword(scored, question, effective_min)
        ranked = query_service.rank_scored(scored, config.suggest_verify_top_k, effective_min)
        if any(row.external_ref == external_ref for _score, row in ranked):
            passed.append(question)
    return passed


def _process_document(collection_id, doc, chunks_loader) -> None:
    """處理一份文件並把結果寫進資料庫。SuggestUnavailable／EmbeddingUnavailableError 會往外丟，
    讓 process_batch 決定要不要整輪停下來。"""
    content = doc.content or ""
    if len(content.strip()) < config.suggest_min_chars:
        with database.db() as conn:
            suggestions_repo.save_done(conn, collection_id, doc.external_ref, doc.content_sha256, [])
        return

    system, user = build_messages(query_service._title_of(doc.metadata, doc.external_ref), content)
    raw = suggest_client_module.suggest_client.complete(system, user)
    candidates = clean_questions(parse_questions(raw))
    if not candidates:
        with database.db() as conn:
            suggestions_repo.save_failed(conn, collection_id, doc.external_ref, doc.content_sha256, "模型沒有回傳可用的問題")
        return

    passed = verify_questions(chunks_loader(), doc.external_ref, candidates)[: config.suggest_per_doc]
    with database.db() as conn:
        suggestions_repo.save_done(conn, collection_id, doc.external_ref, doc.content_sha256, passed)


def process_batch() -> str:
    """做一輪。回傳 "idle"（沒事做或沒設定）、"worked"（處理了文件）、"unavailable"
    （AI 或向量服務沒回應，呼叫端應該等一陣子再來）。測試可以直接呼叫。"""
    if not config.suggest_ready:
        return "idle"
    with database.db() as conn:
        suggestions_repo.purge_orphans(conn)
        target = suggestions_repo.pending_collection(
            conn, config.suggest_client_system, config.suggest_max_attempts, config.suggest_retry_seconds,
        )
        if target is None:
            return "idle"
        docs = suggestions_repo.pending_documents(
            conn, target.collection_id, config.suggest_client_system, config.suggest_max_attempts,
            config.suggest_retry_seconds, config.suggest_batch_docs,
        )
    if not docs:
        return "idle"

    cache: dict = {}

    def chunks_loader() -> list:
        if "chunks" not in cache:
            with database.db() as conn:
                cache["chunks"] = collections_repo.fetch_ready_chunks_for_active_generation(
                    conn, target.collection_id, target.active_generation, None,
                )
        return cache["chunks"]

    for doc in docs:
        try:
            _process_document(target.collection_id, doc, chunks_loader)
        except (SuggestUnavailable, EmbeddingUnavailableError) as exc:
            with database.db() as conn:
                suggestions_repo.save_failed(
                    conn, target.collection_id, doc.external_ref, doc.content_sha256, f"{type(exc).__name__}: {exc}",
                )
            return "unavailable"
        except Exception as exc:
            # 單一文件的意外不能卡住整個佇列：記一筆失敗，下一份繼續
            traceback.print_exc()
            with database.db() as conn:
                suggestions_repo.save_failed(
                    conn, target.collection_id, doc.external_ref, doc.content_sha256, f"{type(exc).__name__}: {exc}",
                )
    return "worked"
