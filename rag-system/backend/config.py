import os
from pydantic import BaseModel, Field


def _load_system_api_keys() -> dict[str, str]:
    """Config-driven {system_name: api_key}. Extend this dict (and the env
    var list) when a new calling system is onboarded. No key rotation/dual-key
    support in Phase 1 -- matches the proposal doc's own explicit deferral."""
    raw = {
        "meeting-system": os.getenv("RAG_MEETING_SYSTEM_KEY", "").strip(),
        "pii-system": os.getenv("RAG_PII_SYSTEM_KEY", "").strip(),
        # 管理部 TODO 的系統名稱必須等於它在中央 IAM 的 client_id（"todo"）：/v1/me/* 要比對使用者
        # assertion 的 azp（核發給哪個呼叫系統）與這裡解析出的系統名稱，兩邊不同就會一律 401。
        "todo": os.getenv("RAG_TODO_SYSTEM_KEY", "").strip(),
        # 工具間助理（《工具間助理企劃書》）：同樣要等於它在中央 IAM 的 client_id（"assistant"）。只用來以提問者身分
        # 查詢（/v1/me/*），不寫入、不推送；知識庫要在 RAG 管理頁的「對系統開放」勾選，助理才查得到。
        "assistant": os.getenv("RAG_ASSISTANT_SYSTEM_KEY", "").strip(),
    }
    return {name: key for name, key in raw.items() if key}


def _load_write_proxy_targets() -> dict[str, dict[str, str]]:
    """Reverse direction of _load_system_api_keys (Phase 2b Slice 2): which
    systems rag-system can call INTO to proxy a write, and the credentials
    for doing so. A system missing here (no key configured) simply can't be
    written to -- its proxied collections stay read-only in the UI, matching
    the proposal's own stated fallback. Only meeting-system has a working
    reverse-write API today; pii-system would need one built first.

    knowledge_api_prefix is a code-level contract (which path each system
    mounts its internal write API under), not an environment/deployment
    concern -- meeting-system's own gateway.py mounts routes_api.router at
    "/meeting/api" (all its other internal/* routes share that prefix too),
    so the write endpoints actually live at /meeting/api/internal/knowledge/*,
    not the bare /api/internal/knowledge/* the proposal doc's own §6.6 text
    suggested -- confirmed by curling both paths against a running
    container. Kept per-target rather than hardcoded in write_proxy_client.py
    itself so a second system with a different mount prefix doesn't silently
    repeat this exact mistake."""
    raw = {
        "meeting-system": {
            "base_url": os.getenv("MEETING_SYSTEM_INTERNAL_URL", "http://127.0.0.1:8001").rstrip("/"),
            "api_key": os.getenv("MEETING_KNOWLEDGE_WRITE_API_KEY", "").strip(),
            "knowledge_api_prefix": "/meeting/api/internal/knowledge",
        },
        # 管理部 TODO 的知識條目正本在 TODO：管理者在 RAG 整理（修改、停用、刪除）時呼叫回 TODO 的內部 API。
        # TODO 自己的 app 沒有路徑前綴（容器網路直連），所以前綴就是 /internal/knowledge。
        "todo": {
            "base_url": os.getenv("TODO_SYSTEM_INTERNAL_URL", "http://127.0.0.1:8009").rstrip("/"),
            "api_key": os.getenv("TODO_KNOWLEDGE_WRITE_API_KEY", "").strip(),
            "knowledge_api_prefix": "/internal/knowledge",
        },
    }
    return {name: cfg for name, cfg in raw.items() if cfg["api_key"]}


# 正本在來源系統、RAG 只負責索引與整理的系統（write_mode='proxied'，管理者的編輯會代理回來源系統）。
PROXIED_SYSTEMS = frozenset({"meeting-system", "todo"})
# 第一次推送就「先鎖住」的系統：新出現的知識庫預設全公司可見，但管理部知識庫在設好權限之前不能被別人看到，
# 所以這些系統的知識庫一建立就改成「限定部門、沒有任何部門」＝只有 rag:admin 看得到，由管理者放進資料夾並設好權限後才開放。
LOCKED_ON_CREATE_SYSTEMS = frozenset({"todo"})


class Settings(BaseModel):
    # DB
    db_host: str = os.getenv("DB_HOST", "127.0.0.1")
    db_port: int = int(os.getenv("DB_PORT", "5432"))
    db_name: str = os.getenv("DB_NAME", "platform")
    db_user: str = os.getenv("DB_USER", "rag_system_svc")
    db_password: str = os.getenv("DB_PASSWORD", "")
    db_schema: str = os.getenv("RAG_DB_SCHEMA", "rag_system")
    db_connect_max_attempts: int = max(1, int(os.getenv("DB_CONNECT_MAX_ATTEMPTS", "10")))
    db_connect_retry_seconds: float = max(0.1, float(os.getenv("DB_CONNECT_RETRY_SECONDS", "1")))

    # Ollama / embedding profile
    ollama_url: str = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
    ollama_api_key: str = os.getenv("OLLAMA_API_KEY", "")
    embedding_model: str = os.getenv("RAG_EMBEDDING_MODEL", "nomic-embed-text")
    embedding_revision: int = int(os.getenv("RAG_EMBEDDING_REVISION", "1"))
    embedding_dim: int = int(os.getenv("RAG_EMBEDDING_DIM", "768"))
    embedding_timeout_seconds: int = int(os.getenv("RAG_EMBEDDING_TIMEOUT_SECONDS", "60"))
    sync_accept_timeout_seconds: int = int(os.getenv("RAG_SYNC_ACCEPT_TIMEOUT_SECONDS", "10"))

    # 長文件：依標題切塊的目標／上限字數。nomic-embed-text 的 context 遠大於
    # 這個數字，保守取值是為了讓單一 chunk 的語意集中、檢索回傳的段落短而準。
    chunk_target_chars: int = int(os.getenv("RAG_CHUNK_TARGET_CHARS", "600"))
    chunk_max_chars: int = int(os.getenv("RAG_CHUNK_MAX_CHARS", "900"))
    chunk_min_chars: int = int(os.getenv("RAG_CHUNK_MIN_CHARS", "80"))

    # 檔案放進「來源系統是正本」的知識庫（會議同步、管理部）時，每一段變成一筆條目。
    # 那些條目一筆就是一個向量（不再切塊），所以每段要比一般 chunk 更短，加上標題後
    # 仍然放得下向量模型；一次最多幾段，避免一個檔案拖垮來源系統的同步。
    segment_target_chars: int = int(os.getenv("RAG_SEGMENT_TARGET_CHARS", "450"))
    segment_max_chars: int = int(os.getenv("RAG_SEGMENT_MAX_CHARS", "650"))
    segment_min_chars: int = int(os.getenv("RAG_SEGMENT_MIN_CHARS", "80"))
    max_segments_per_request: int = int(os.getenv("RAG_MAX_SEGMENTS_PER_REQUEST", "120"))

    # 非同步建索引：呼叫端同意 allow_async 且「未命中快取的 chunk 數」超過
    # 這個門檻才會走背景 worker；門檻以下維持同步，行為跟過去完全相同。
    sync_max_misses: int = int(os.getenv("RAG_SYNC_MAX_MISSES", "20"))
    index_worker_enabled: bool = os.getenv("RAG_INDEX_WORKER_ENABLED", "true").lower() == "true"
    index_worker_poll_seconds: float = float(os.getenv("RAG_INDEX_WORKER_POLL_SECONDS", "2"))
    index_worker_lease_seconds: int = int(os.getenv("RAG_INDEX_WORKER_LEASE_SECONDS", "600"))
    index_worker_max_attempts: int = int(os.getenv("RAG_INDEX_WORKER_MAX_ATTEMPTS", "5"))
    # 同步推送（沒有 allow_async，例如 meeting-system 的鏡像）算向量失敗或逾時
    # 後，那一版會停在 indexing、沒有人在處理。超過這個秒數還沒完成，worker 就
    # 接手補完（要比同步請求自己最長的等待時間久，避免跟還在進行的請求重複做事；
    # 就算重複也是冪等的）。
    index_worker_stale_seconds: int = int(os.getenv("RAG_INDEX_WORKER_STALE_SECONDS", "120"))

    # /v1/me/* 查詢的預設相關度門檻（cosine，-1～1）。未設定（空白）＝不過濾，
    # 呼叫端可在每次請求用 min_score 指定。數值要用真實問題回放校準後再設，
    # 回應與稽核紀錄都會帶 top_score 方便校準。
    me_default_min_score: float | None = (
        float(os.getenv("RAG_ME_DEFAULT_MIN_SCORE")) if os.getenv("RAG_ME_DEFAULT_MIN_SCORE", "").strip() else None
    )

    # 關鍵字檢索（混合檢索）：keyword_weight 是詞彙分數加到排序分數的權重；
    # exact_code_bonus 是「查詢裡的型號／料號都在這段內容裡」的額外加成，要大到
    # 讓完整命中的段落壓過語意相近但不含該型號的段落；keyword_min_score 是
    # 不靠向量、只靠關鍵字也算命中的最低詞彙分數（0～1）。
    keyword_weight: float = float(os.getenv("RAG_KEYWORD_WEIGHT", "0.3"))
    exact_code_bonus: float = float(os.getenv("RAG_EXACT_CODE_BONUS", "0.25"))
    keyword_min_score: float = float(os.getenv("RAG_KEYWORD_MIN_SCORE", "0.6"))

    # 建議問題（工具間助理 V1-S6，見 suggestions.py／suggest_worker.py）：背景 worker 替「開放給 suggest_client_system 的
    # 知識庫」裡每份文件產生幾個答得出來的問題。要用 LLM，所以三項（網址、金鑰、模型）都填了才會動；沒填就整個閒置，
    # 不影響其他功能。優先權數字越大越不急（運算中心只比大小）：會議分析用「今天的案件序號」、助理問答用 -10，
    # 這裡給很大的數字，永遠排在別人後面，不跟員工提問或會議搶算力。
    suggest_enabled: bool = os.getenv("RAG_SUGGEST_ENABLED", "true").lower() == "true"
    suggest_llm_url: str = os.getenv("RAG_SUGGEST_LLM_URL", "").strip().rstrip("/")
    suggest_llm_api_key: str = os.getenv("RAG_SUGGEST_LLM_API_KEY", "").strip()
    suggest_model: str = os.getenv("RAG_SUGGEST_MODEL", "").strip()
    suggest_security_level: str = os.getenv("RAG_SUGGEST_SECURITY_LEVEL", "").strip()
    suggest_priority: int = int(os.getenv("RAG_SUGGEST_PRIORITY", "5000"))
    # 排隊可能很久（運算中心輪到才開始回應），所以讀取逾時要很長；背景工作不趕。
    suggest_timeout_seconds: float = float(os.getenv("RAG_SUGGEST_TIMEOUT_SECONDS", "1800"))
    suggest_max_tokens: int = int(os.getenv("RAG_SUGGEST_MAX_TOKENS", "600"))
    # 只替開放給這個呼叫系統的知識庫產生（沒開放給助理的知識庫，沒有人會在助理裡看到它的建議）。
    suggest_client_system: str = os.getenv("RAG_SUGGEST_CLIENT_SYSTEM", "assistant").strip() or "assistant"
    suggest_per_doc: int = max(1, int(os.getenv("RAG_SUGGEST_PER_DOC", "3")))
    suggest_min_chars: int = int(os.getenv("RAG_SUGGEST_MIN_DOC_CHARS", "40"))
    suggest_max_doc_chars: int = int(os.getenv("RAG_SUGGEST_MAX_DOC_CHARS", "6000"))
    # 回頭檢索時，原文件要排在前幾名才算「查得到」；門檻沿用 RAG_ME_DEFAULT_MIN_SCORE（沒設就不過濾）。
    suggest_verify_top_k: int = max(1, int(os.getenv("RAG_SUGGEST_VERIFY_TOP_K", "3")))
    suggest_max_attempts: int = max(1, int(os.getenv("RAG_SUGGEST_MAX_ATTEMPTS", "3")))
    suggest_retry_seconds: int = int(os.getenv("RAG_SUGGEST_RETRY_SECONDS", "3600"))
    # 一輪最多處理幾份文件（同一個知識庫、共用一次讀取）；輪與輪之間睡 poll 秒。
    suggest_batch_docs: int = max(1, int(os.getenv("RAG_SUGGEST_BATCH_DOCS", "5")))
    suggest_poll_seconds: float = float(os.getenv("RAG_SUGGEST_POLL_SECONDS", "30"))
    # AI 或向量服務沒回應之後，整個 worker 先停這麼久再試（避免一次斷線把所有文件的重試次數都燒掉）。
    suggest_backoff_seconds: float = float(os.getenv("RAG_SUGGEST_BACKOFF_SECONDS", "600"))

    @property
    def suggest_ready(self) -> bool:
        return bool(self.suggest_enabled and self.suggest_llm_url and self.suggest_llm_api_key and self.suggest_model)

    # 檔案匯入（PDF／Word／純文字轉成知識內容，見 extractors.py）。PDF 是不可信
    # 的輸入，在子行程裡讀並設逾時、記憶體、頁數與文字量上限。
    max_upload_mb: int = int(os.getenv("RAG_MAX_UPLOAD_MB", "20"))
    max_extract_chars: int = int(os.getenv("RAG_MAX_EXTRACT_CHARS", "500000"))
    max_pdf_pages: int = int(os.getenv("RAG_MAX_PDF_PAGES", "500"))
    pdf_parse_timeout_seconds: int = int(os.getenv("RAG_PDF_PARSE_TIMEOUT_SECONDS", "60"))
    pdf_worker_memory_mb: int = int(os.getenv("RAG_PDF_WORKER_MEMORY_MB", "1536"))

    # 每個 collection 保留最近幾個 generation（含 active）；更舊的連同
    # documents／chunks 一併刪除。embedding_cache 不受影響（內容定址）。
    keep_generations: int = max(2, int(os.getenv("RAG_KEEP_GENERATIONS", "3")))

    # 哪些系統的知識庫正本在來源系統（代理寫入）、哪些在第一次推送時先鎖住（見檔案開頭的常數）。
    proxied_systems: frozenset = PROXIED_SYSTEMS
    locked_on_create_systems: frozenset = LOCKED_ON_CREATE_SYSTEMS

    # Per-caller-system auth
    system_api_keys: dict[str, str] = Field(default_factory=_load_system_api_keys)
    # Phase 2b Slice 2：反向寫入代理要呼叫回去的系統清單
    write_proxy_targets: dict[str, dict[str, str]] = Field(default_factory=_load_write_proxy_targets)
    write_proxy_timeout_seconds: int = int(os.getenv("RAG_WRITE_PROXY_TIMEOUT_SECONDS", "15"))
    # 一次寫入整個檔案的多筆條目（來源系統要逐筆存、再同步一次索引），比單筆寫入久。
    write_proxy_bulk_timeout_seconds: int = int(os.getenv("RAG_WRITE_PROXY_BULK_TIMEOUT_SECONDS", "120"))

    # --- 中央 IAM（central-iam）：Phase 2b Slice 1 起，管理者要能直接用
    # 瀏覽器登入 rag-system 的 /admin，比照 edutrack-system/backend/config.py
    # 同一組欄位。---
    iam_internal_url: str = os.getenv("IAM_INTERNAL_URL", "http://central-iam:8000").rstrip("/")
    iam_public_port: str = os.getenv("PLATFORM_IAM_PUBLIC_PORT", "8000")
    oauth_client_id: str = "rag-system"
    oauth_client_secret: str = os.getenv("RAG_SYSTEM_IAM_CLIENT_SECRET", "")
    # 簽章本機 session cookie／OAuth state cookie 用的密鑰，只有 rag-system
    # 自己知道，不跟其他子系統共用（比照 MEETING_GATEWAY_SECRET／
    # EDUTRACK_GATEWAY_SECRET 各自獨立的做法）。
    gateway_secret: str = os.getenv("RAG_SYSTEM_GATEWAY_SECRET", "dev-only-change-this-gateway-secret")
    secure_cookie: bool = os.getenv("SECURE_COOKIE", "false").lower() == "true"
    session_hours: int = int(os.getenv("SESSION_HOURS", "8"))


config = Settings()
