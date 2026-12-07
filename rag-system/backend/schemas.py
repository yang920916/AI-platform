from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field


class SnapshotDocumentIn(BaseModel):
    external_ref: str = Field(..., min_length=1, max_length=512)
    content: str
    content_sha256: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    metadata: dict[str, Any] = Field(default_factory=dict)
    chunking_strategy: Literal["none", "heading-v1"] = "none"
    chunking_version: str = Field(..., min_length=1)


class SnapshotRequest(BaseModel):
    manifest_sha256: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    documents: list[SnapshotDocumentIn]
    # 來源系統自己認得的原始識別碼（meeting-system 是 workspace 名稱），只給
    # Phase 2b Slice 2 的反向寫入代理查詢用，跟 collection_key 本身的雜湊
    # 規則完全獨立；沒有反向寫入需求的呼叫端可以不帶這個欄位。
    origin_ref: str | None = None
    # True＝呼叫端能處理 202（status="indexing"）：未命中快取的 chunk 數超過
    # 門檻時，伺服器不在這個 request 內等 embedding，改由背景 worker 完成，
    # 呼叫端輪詢 status。預設 False，既有呼叫端（meeting-system 鏡像）行為不變。
    allow_async: bool = False


class SnapshotResponse(BaseModel):
    # indexing＝已收下、背景建索引中（只會在 allow_async=True 時出現，HTTP 202）；
    # 此時 active_generation 仍是舊的（第一次推送時為 None）。
    status: Literal["active", "superseded", "indexing"]
    generation: int
    active_generation: int | None
    manifest_sha256: str
    document_count: int
    chunk_count: int
    embedding_cache_hits: int
    embedding_cache_misses: int
    embedding_model: str
    embedding_revision: int
    accepted_at: datetime
    completed_at: datetime | None
    activated_at: datetime | None


class GenerationStatus(BaseModel):
    generation: int
    status: Literal["pending", "indexing", "ready", "failed", "superseded"]
    document_count: int
    manifest_sha256: str
    accepted_at: datetime
    completed_at: datetime | None
    activated_at: datetime | None
    error: str | None


class CollectionStatusResponse(BaseModel):
    system: str
    collection_key: str
    received_generation: int
    active_generation: int | None
    latest_generation: GenerationStatus | None


class QueryRequest(BaseModel):
    required_generation: int = Field(..., ge=1)
    required_manifest_sha256: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    query_text: str = Field(..., min_length=1)
    top_k: int = Field(default=5, ge=1, le=50)
    min_score: float | None = Field(default=None, ge=-1.0, le=1.0)
    max_context_chars: int | None = Field(default=None, ge=1)
    metadata_filter: dict[str, Any] | None = None
    request_id: str | None = None
    # True＝混合檢索（向量＋關鍵字）。預設 False：meeting-system 目前的檢索排序
    # 與比對基準都建立在純向量上，不替它改變行為；要用的呼叫端自己開。
    hybrid: bool = False


class MatchedChunk(BaseModel):
    external_ref: str
    chunk_index: int
    content: str
    score: float
    metadata: dict[str, Any]
    # 這個 chunk 所屬的標題路徑（根→葉），長文件才有值；用來在回答上附出處。
    heading_path: list[str] = Field(default_factory=list)
    # 混合檢索才有意義：詞彙分數（0～1）與命中方式。score 永遠是向量 cosine。
    keyword_score: float = 0.0
    match_type: Literal["semantic", "keyword", "both"] = "semantic"


class QueryResponse(BaseModel):
    active_generation: int
    manifest_sha256: str
    embedding_model: str
    embedding_revision: int
    matches: list[MatchedChunk]
    truncated: bool
    query_ms: float
    embedding_ms: float


class ErrorResponse(BaseModel):
    error_code: str
    message: str | None = None
    active_generation: int | None = None
    received_generation: int | None = None


class UserQueryResponse(BaseModel):
    """POST /v1/me/collections/{collection_id}/query (Phase 4). Unlike
    QueryResponse (meeting-system's mirror-freshness-gated query), this has
    no required_generation/manifest_sha256 to compare against -- a proxied
    user query doesn't track generations, it just asks "what's active right
    now" -- so state carries the one thing callers actually need to branch
    on, instead of callers having to catch an exception."""
    state: str
    active_generation: int | None = None
    matches: list[MatchedChunk] = []
    query_ms: float | None = None
    # 最高相關度（門檻過濾之前），no_answer 時呼叫端可據以判斷「差多少」
    top_score: float | None = None
    top_keyword_score: float | None = None


class MultiQueryRequest(BaseModel):
    """POST /v1/me/query：一次查詢使用者看得到的多個知識庫（客服機器人／
    內部問答用）。範圍預設是「使用者看得到、且該子系統有資格查詢」的全部
    知識庫，可再用 collection_ids 或 folder_id（含底下所有子資料夾）縮小。
    範圍裡不可見的知識庫一律靜默忽略，不洩漏它是否存在。"""
    query_text: str = Field(..., min_length=1, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=50)
    min_score: float | None = Field(default=None, ge=-1.0, le=1.0)
    max_context_chars: int | None = Field(default=None, ge=1)
    collection_ids: list[UUID] | None = None
    folder_id: str | None = None
    request_id: str | None = None
    # 混合檢索（向量＋關鍵字）。型號、料號、人名這類詞靠向量常常找不準，所以
    # 預設開；要純向量排序時設 False。
    keyword: bool = True


class CitedMatch(MatchedChunk):
    """檢索結果＋出處：回答時可以直接附上「來自哪個知識庫／資料夾／文件／
    章節、資料是什麼時候建立索引的」。"""
    collection_id: str
    system: str
    collection_key: str
    folder_path: list[str] = Field(default_factory=list)
    title: str | None = None
    indexed_at: datetime | None = None


class MultiQueryResponse(BaseModel):
    # ok＝有達到門檻的片段；no_answer＝有可查的知識庫但沒有相關內容（應轉人工）；
    # not_ready＝範圍內的知識庫都還沒建好索引（或向量版本不相容）；
    # no_collections＝範圍內沒有任何看得到且有資格查詢的知識庫
    state: Literal["ok", "no_answer", "not_ready", "no_collections"]
    matches: list[CitedMatch] = Field(default_factory=list)
    top_score: float | None = None
    min_score: float | None = None
    top_keyword_score: float | None = None
    collections_searched: int = 0
    collections_skipped: int = 0
    truncated: bool = False
    query_ms: float | None = None
    embedding_ms: float | None = None
