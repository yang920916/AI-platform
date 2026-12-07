import math
import time
from types import SimpleNamespace

from . import collections_repo, database, keyword
from .config import config
from .embedding_client import embedding_client
from .errors import CallerStaleError, IndexNotReadyError
from .schemas import (
    CitedMatch, MatchedChunk, MultiQueryRequest, MultiQueryResponse, QueryRequest, QueryResponse, UserQueryResponse,
)


def cosine_similarity(vector_a: list[float], vector_b: list[float]) -> float:
    """Identical shape to meeting-system/app/knowledge_base.py's existing
    cosine_similarity: dot(a,b)/(norm(a)*norm(b)), 0.0 on empty/mismatched-
    length/zero-norm input."""
    if not vector_a or not vector_b or len(vector_a) != len(vector_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vector_a, vector_b))
    norm_a = math.sqrt(sum(a * a for a in vector_a))
    norm_b = math.sqrt(sum(b * b for b in vector_b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


# 同一份文件最多回幾個 chunk：長文件切塊之後，一份文件的多個相鄰段落會同時
# 命中，不設上限的話 top_k 會被單一文件占滿、擠掉其他文件。
MAX_CHUNKS_PER_DOCUMENT = 3


def vectors_match_config(embedding_model: str | None, embedding_revision: int | None) -> bool:
    """這一版的向量是不是用「目前設定」的模型與版本算的。不同模型／版本的分數不能比，所以不符的知識庫查詢時一律跳過
    （execute_multi_query）；後台列表也用同一個判斷標示「需重算向量」，兩邊不會各說各話。"""
    return embedding_model == config.embedding_model and embedding_revision == config.embedding_revision


def score_rows(query_vector: list[float], rows: list[SimpleNamespace]) -> list[tuple[float, SimpleNamespace]]:
    """Brute-force score every row -- this IS the "exact search" of the
    proposal doc's §6.5 (no pgvector/ANN). 查詢向量的範數只算一次（原本每一筆
    都重算，chunk 數變多之後是白白多出來的 1/3 運算量）。回傳未排序、未過濾
    的 (score, row)，讓呼叫端可以先取最高分（校準門檻用）再做過濾。"""
    query_norm = math.sqrt(sum(a * a for a in query_vector))
    scored: list[tuple[float, SimpleNamespace]] = []
    for row in rows:
        vector = row.embedding
        if query_norm == 0 or not vector or len(vector) != len(query_vector):
            scored.append((0.0, row))
            continue
        row_norm = math.sqrt(sum(b * b for b in vector))
        if row_norm == 0:
            scored.append((0.0, row))
            continue
        dot = sum(a * b for a, b in zip(query_vector, vector))
        scored.append((dot / (query_norm * row_norm), row))
    return scored


def rank_scored(
    scored: list[tuple[float, SimpleNamespace]], top_k: int, min_score: float | None,
    max_per_document: int | None = MAX_CHUNKS_PER_DOCUMENT,
) -> list[tuple[float, SimpleNamespace]]:
    """門檻過濾 → 依分數排序 → 同一份文件最多 N 段 → 取前 top_k。文件的
    識別用 doc_key（多知識庫查詢時 external_ref 可能跨知識庫重複），沒有就
    退回 external_ref。"""
    if min_score is not None:
        # 混合檢索時，關鍵字命中（完整的型號／料號，或夠高的詞彙分數）也算通過
        scored = [pair for pair in scored if pair[0] >= min_score or getattr(pair[1], "keyword_pass", False)]
    # 混合檢索排序用 hybrid_score；沒有做關鍵字標註的列退回 cosine（行為不變）
    scored = sorted(scored, key=lambda pair: getattr(pair[1], "hybrid_score", pair[0]), reverse=True)

    if max_per_document:
        taken: dict = {}
        capped: list[tuple[float, SimpleNamespace]] = []
        for score, row in scored:
            key = getattr(row, "doc_key", row.external_ref)
            count = taken.get(key, 0)
            if count >= max_per_document:
                continue
            taken[key] = count + 1
            capped.append((score, row))
        scored = capped
    return scored[:top_k]


def score_and_rank(
    query_vector: list[float], rows: list[SimpleNamespace], top_k: int, min_score: float | None,
    max_per_document: int | None = MAX_CHUNKS_PER_DOCUMENT,
) -> list[tuple[float, SimpleNamespace]]:
    return rank_scored(score_rows(query_vector, rows), top_k, min_score, max_per_document)


def _matched(score: float, row: SimpleNamespace) -> MatchedChunk:
    return MatchedChunk(
        external_ref=row.external_ref, chunk_index=row.chunk_index, content=row.content,
        score=score, metadata=row.metadata, heading_path=list(getattr(row, "heading_path", None) or []),
        keyword_score=getattr(row, "keyword_score", 0.0), match_type=getattr(row, "match_type", "semantic"),
    )


def apply_keyword(
    scored: list[tuple[float, SimpleNamespace]], query_text: str, min_score: float | None,
) -> list[tuple[float, SimpleNamespace]]:
    """混合檢索：在向量分數之外補上詞彙分數與命中方式（見 keyword.py）。"""
    return keyword.annotate(
        scored, query_text, weight=config.keyword_weight, exact_bonus=config.exact_code_bonus,
        keyword_min=config.keyword_min_score, min_score=min_score,
    )


def _top_keyword_score(scored: list[tuple[float, SimpleNamespace]]) -> float | None:
    values = [getattr(row, "keyword_score", None) for _score, row in scored]
    values = [value for value in values if value is not None]
    return max(values) if values else None


def apply_context_budget(
    scored: list[tuple[float, SimpleNamespace]], max_context_chars: int | None, build=None,
) -> tuple[list, bool]:
    """None budget -> return everything, truncated=False. Otherwise walk in
    score order accumulating len(content); the first chunk is always
    included even if it alone exceeds the budget (avoids returning zero
    results because of one long chunk); stop and set truncated=True the
    moment a later chunk would exceed the remaining budget."""
    build = build or _matched
    matches: list = []
    if max_context_chars is None:
        for score, row in scored:
            matches.append(build(score, row))
        return matches, False

    used_chars = 0
    truncated = False
    for index, (score, row) in enumerate(scored):
        if index > 0 and used_chars + len(row.content) > max_context_chars:
            truncated = True
            break
        used_chars += len(row.content)
        matches.append(build(score, row))
    return matches, truncated


def execute_query(system: str, collection_key: str, request: QueryRequest) -> QueryResponse:
    """Top-level orchestrator for POST /v1/collections/{collection_key}/query.
    query_ms wraps this whole function; embedding_ms wraps only the
    embedding_client.embed(request.query_text) call inside it."""
    query_started = time.monotonic()

    with database.db() as conn:
        collection = collections_repo.get_active_generation_row(conn, system, collection_key)

    if collection is None or collection.active_generation is None:
        raise IndexNotReadyError(
            active_generation=None,
            received_generation=collection.received_generation if collection else 0,
        )

    # Freshness gate -- generation AND hash must both match, or degrade.
    if request.required_generation > collection.active_generation:
        raise IndexNotReadyError(collection.active_generation, collection.received_generation)
    if request.required_generation < collection.active_generation:
        raise CallerStaleError(collection.active_generation, collection.received_generation)

    with database.db() as conn:
        active_row = collections_repo.get_generation_row(conn, collection.id, collection.active_generation)

    if active_row.manifest_sha256 != request.required_manifest_sha256:
        # Generation NUMBER matches but the caller's hash assertion of "what
        # generation N contains" doesn't -- treat as CALLER_STALE, since it's
        # the caller's bookkeeping that's wrong, not the index.
        raise CallerStaleError(collection.active_generation, collection.received_generation)

    embedding_started = time.monotonic()
    query_vector = embedding_client.embed(request.query_text)
    embedding_ms = (time.monotonic() - embedding_started) * 1000

    with database.db() as conn:
        rows = collections_repo.fetch_ready_chunks_for_active_generation(
            conn, collection.id, collection.active_generation, request.metadata_filter,
        )

    scored_all = score_rows(query_vector, rows)
    if request.hybrid:
        apply_keyword(scored_all, request.query_text, request.min_score)
    scored = rank_scored(scored_all, request.top_k, request.min_score)
    matches, truncated = apply_context_budget(scored, request.max_context_chars)
    query_ms = (time.monotonic() - query_started) * 1000

    return QueryResponse(
        active_generation=collection.active_generation,
        manifest_sha256=active_row.manifest_sha256,
        embedding_model=active_row.embedding_model,
        embedding_revision=active_row.embedding_revision,
        matches=matches,
        truncated=truncated,
        query_ms=query_ms,
        embedding_ms=embedding_ms,
    )


def execute_user_query(
    collection, query_text: str, top_k: int, min_score: float | None = None, use_keyword: bool = True,
) -> UserQueryResponse:
    """POST /v1/me/collections/{collection_id}/query 的查詢執行：跟
    execute_query 的差異是不做 generation/manifest freshness gate -- 代表
    使用者的代理查詢不追蹤世代，呼叫端(meeting-system)不像mirror推送流程
    一樣持有某個世代的manifest_sha256去比對，永遠查目前的active_generation。
    active_generation為None時回傳明確的"not_ready"狀態，不拋
    IndexNotReadyError -- 呼叫端要的是可以判斷分支的狀態值，不是要接
    exception handler的錯誤（見§5.1與routes_me.py）。

    有給 min_score（或部署設了 RAG_ME_DEFAULT_MIN_SCORE）時，沒有任何片段
    達到門檻回 state="no_answer"，並帶 top_score 方便校準。"""
    query_started = time.monotonic()
    if collection.active_generation is None:
        return UserQueryResponse(state="not_ready")

    effective_min = min_score if min_score is not None else config.me_default_min_score

    with database.db() as conn:
        rows = collections_repo.fetch_ready_chunks_for_active_generation(
            conn, collection.id, collection.active_generation, None,
        )

    query_vector = embedding_client.embed(query_text)
    scored = score_rows(query_vector, rows)
    top_score = max((score for score, _row in scored), default=None)
    if use_keyword:
        apply_keyword(scored, query_text, effective_min)
    top_keyword = _top_keyword_score(scored) if use_keyword else None
    ranked = rank_scored(scored, top_k, effective_min)
    matches, _truncated = apply_context_budget(ranked, None)
    query_ms = (time.monotonic() - query_started) * 1000

    if effective_min is not None and not matches:
        return UserQueryResponse(
            state="no_answer", active_generation=collection.active_generation, query_ms=query_ms,
            top_score=top_score, top_keyword_score=top_keyword,
        )
    return UserQueryResponse(
        state="ok", active_generation=collection.active_generation, matches=matches, query_ms=query_ms,
        top_score=top_score, top_keyword_score=top_keyword,
    )


def _title_of(metadata: dict, external_ref: str) -> str:
    """native 文件的標題在 metadata.title，meeting 詞條在 metadata.term。"""
    for key in ("title", "term"):
        value = (metadata or {}).get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return external_ref


def execute_multi_query(
    collections: list[SimpleNamespace], request: MultiQueryRequest, folder_paths: dict[str, list[str]],
) -> MultiQueryResponse:
    """POST /v1/me/query 的查詢執行。collections 是呼叫端（routes_me）已經
    完成「資格＋觀看權＋範圍」過濾之後的知識庫列；這裡只負責：
      1. 排除沒有 active generation、或向量版本與目前設定不相容的知識庫
         （不同 model/revision 的向量分數不可比，混排會得到錯的順序）；
      2. 查詢只 embed 一次，單一 SQL 取回所有知識庫的 chunk；
      3. 全部一起排名（同一份文件最多 N 段），套門檻與字數預算；
      4. 每筆結果帶出處（知識庫、資料夾路徑、標題、章節、建立索引時間）。"""
    query_started = time.monotonic()
    effective_min = request.min_score if request.min_score is not None else config.me_default_min_score

    if not collections:
        return MultiQueryResponse(state="no_collections", min_score=effective_min)

    with database.db() as conn:
        infos = collections_repo.get_active_generation_infos(conn, [c.id for c in collections])
    searchable = [
        c for c in collections
        if str(c.id) in infos
        and vectors_match_config(infos[str(c.id)].embedding_model, infos[str(c.id)].embedding_revision)
    ]
    skipped = len(collections) - len(searchable)
    if not searchable:
        return MultiQueryResponse(state="not_ready", min_score=effective_min, collections_skipped=skipped)

    embedding_started = time.monotonic()
    query_vector = embedding_client.embed(request.query_text)
    embedding_ms = (time.monotonic() - embedding_started) * 1000

    with database.db() as conn:
        rows = collections_repo.fetch_ready_chunks_for_collections(conn, [c.id for c in searchable])

    by_id = {str(c.id): c for c in searchable}
    for row in rows:
        row.doc_key = (row.collection_id, row.external_ref)

    scored = score_rows(query_vector, rows)
    top_score = max((score for score, _row in scored), default=None)
    if request.keyword:
        apply_keyword(scored, request.query_text, effective_min)
    top_keyword = _top_keyword_score(scored) if request.keyword else None
    ranked = rank_scored(scored, request.top_k, effective_min)

    def build(score: float, row: SimpleNamespace) -> CitedMatch:
        source = by_id[row.collection_id]
        return CitedMatch(
            external_ref=row.external_ref, chunk_index=row.chunk_index, content=row.content, score=score,
            metadata=row.metadata, heading_path=list(row.heading_path or []),
            keyword_score=getattr(row, "keyword_score", 0.0), match_type=getattr(row, "match_type", "semantic"),
            collection_id=row.collection_id, system=source.system, collection_key=source.collection_key,
            folder_path=folder_paths.get(str(source.folder_id), []) if getattr(source, "folder_id", None) else [],
            title=_title_of(row.metadata, row.external_ref),
            indexed_at=infos[row.collection_id].activated_at,
        )

    matches, truncated = apply_context_budget(ranked, request.max_context_chars, build)
    query_ms = (time.monotonic() - query_started) * 1000

    return MultiQueryResponse(
        state="ok" if matches else "no_answer",
        matches=matches, top_score=top_score, top_keyword_score=top_keyword, min_score=effective_min,
        collections_searched=len(searchable), collections_skipped=skipped,
        truncated=truncated, query_ms=query_ms, embedding_ms=embedding_ms,
    )
