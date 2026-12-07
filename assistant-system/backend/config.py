"""工具間助理的設定。全部來自環境變數；沒設定的金鑰一律視為「沒有」，不使用任何寫死的預設值。"""

import os
import secrets

from pydantic import BaseModel, Field

# 使用助理的資格由中央 IAM 發的角色決定（助理自己不做帳號與角色管理）。
USER_ROLE = "assistant:user"
ADMIN_ROLE = "assistant:admin"
ASSISTANT_ROLES = (USER_ROLE, ADMIN_ROLE)

# 補充常識的固定標記行：模型在「資料只涵蓋一部分」時，要在這一行之後才寫常識補充。畫面依這一行切成兩塊。
SUPPLEMENT_MARKER = "【一般常識補充（未經公司資料確認）】"


def _flag(name: str, default: bool) -> bool:
    value = os.getenv(name, "").strip().lower()
    if not value:
        return default
    return value not in ("0", "false", "no", "off")


def _float_or_none(name: str) -> float | None:
    raw = os.getenv(name, "").strip()
    return float(raw) if raw else None


class Settings(BaseModel):
    # --- 對話紀錄資料庫（專用帳號只能讀寫 assistant schema）---
    db_host: str = os.getenv("DB_HOST", "127.0.0.1")
    db_port: int = int(os.getenv("DB_PORT", "5432"))
    db_name: str = os.getenv("DB_NAME", "platform")
    db_user: str = os.getenv("DB_USER", "assistant_svc")
    db_password: str = os.getenv("DB_PASSWORD", "")
    db_schema: str = os.getenv("ASSISTANT_DB_SCHEMA", "assistant")
    db_connect_max_attempts: int = max(1, int(os.getenv("DB_CONNECT_MAX_ATTEMPTS", "10")))
    db_connect_retry_seconds: float = max(0.1, float(os.getenv("DB_CONNECT_RETRY_SECONDS", "1")))
    db_pool_max: int = max(2, int(os.getenv("DB_POOL_MAX", "10")))
    statement_timeout_ms: int = max(1000, int(os.getenv("ASSISTANT_DB_STATEMENT_TIMEOUT_MS", "15000")))
    retention_days: int = max(1, int(os.getenv("ASSISTANT_RETENTION_DAYS", "90")))
    # 助理代送的送出紀錄保留多久（之後自動刪除；TODO 上的卡片是管理部的工作紀錄，不受影響）。
    submission_retention_days: int = max(1, int(os.getenv("ASSISTANT_SUBMISSION_RETENTION_DAYS", "365")))

    # --- 中央 IAM ---
    iam_internal_url: str = os.getenv("IAM_INTERNAL_URL", "http://central-iam:8000").rstrip("/")
    iam_public_port: str = os.getenv("PLATFORM_IAM_PUBLIC_PORT", "8000")
    oauth_client_id: str = "assistant"
    oauth_client_secret: str = os.getenv("ASSISTANT_IAM_CLIENT_SECRET", "")
    # 簽章本機 session cookie 用；沒設定時每次啟動隨機產生（重啟需重新登入）。
    gateway_secret: str = os.getenv("ASSISTANT_GATEWAY_SECRET", "") or secrets.token_urlsafe(32)
    secure_cookie: bool = os.getenv("SECURE_COOKIE", "false").lower() == "true"
    session_hours: int = int(os.getenv("SESSION_HOURS", "8"))

    # --- RAG（以提問者的身分查；RAG 那邊要有同一把系統金鑰，並把知識庫對「assistant」開放）---
    rag_url: str = os.getenv("ASSISTANT_RAG_URL", "http://rag-system:8005").strip().rstrip("/")
    rag_system_key: str = os.getenv("ASSISTANT_RAG_SYSTEM_KEY", "").strip()
    # 知識庫查詢的上限。RAG 自己算查詢的向量時可能也要排隊（例如跟會議分析共用運算中心），所以要有耐心；
    # 20 秒太短，會讓員工看到「知識庫暫時用不了」而其實只是在排隊。
    rag_timeout_seconds: float = max(3.0, float(os.getenv("ASSISTANT_RAG_TIMEOUT_SECONDS", "90")))
    rag_top_k: int = min(20, max(1, int(os.getenv("ASSISTANT_RAG_TOP_K", "5"))))
    rag_max_context_chars: int = max(500, int(os.getenv("ASSISTANT_RAG_MAX_CONTEXT_CHARS", "6000")))
    # 「查不到」的門檻。空＝不過濾（沿用 RAG 的決定）；要用真實問題回放校準後才設，不要猜（企劃書 V1-S5-02）。
    rag_min_score: float | None = Field(default_factory=lambda: _float_or_none("ASSISTANT_RAG_MIN_SCORE"))
    # 查詢文字上限：RAG 的 embedding 模型吃不下太長的查詢。
    query_max_chars: int = 800

    # --- 引導發言（V1-S6）：建議問題由 RAG 事先產生；這裡只是查現成清單，所以要快，慢就放棄（不能拖住回答或打字）---
    suggestions_enabled: bool = _flag("ASSISTANT_SUGGESTIONS_ENABLED", True)
    suggest_timeout_seconds: float = max(1.0, float(os.getenv("ASSISTANT_SUGGEST_TIMEOUT_SECONDS", "6")))
    # 「查看原文」讀整份文件：比一般查詢寬鬆，仍然不能無限等；內容太長只回前面這麼多字（畫面會說明被截短）。
    source_timeout_seconds: float = max(2.0, float(os.getenv("ASSISTANT_SOURCE_TIMEOUT_SECONDS", "20")))
    source_max_chars: int = max(1000, int(os.getenv("ASSISTANT_SOURCE_MAX_CHARS", "60000")))

    # --- 助理代送：員工預覽後按「確認送出」的問題，在管理部 TODO「開發紀錄」看板的「助理代送」列表建卡片 ---
    # 金鑰與 todo-system 的 TODO_ASSISTANT_INTAKE_KEY 同一個值；沒設定時員工看到「暫時不能送出」，其餘功能不受影響。
    todo_url: str = os.getenv("ASSISTANT_TODO_URL", "http://todo-system:8009").strip().rstrip("/")
    todo_intake_key: str = os.getenv("ASSISTANT_TODO_INTAKE_KEY", "").strip()
    todo_timeout_seconds: float = max(2.0, float(os.getenv("ASSISTANT_TODO_TIMEOUT_SECONDS", "10")))
    # 管理頁「送出紀錄」連到看板用的 port（瀏覽器連得到的 TODO port）。
    todo_public_port: str = os.getenv("ASSISTANT_TODO_PUBLIC_PORT", "8453").strip()

    # --- 運算中心 Gateway（地端 AI）---
    llm_url: str = os.getenv("ASSISTANT_GATEWAY_URL", "http://compute-center:8090").strip().rstrip("/")
    llm_api_key: str = os.getenv("ASSISTANT_GATEWAY_API_KEY", "").strip()
    llm_model: str = os.getenv("ASSISTANT_MODEL", "").strip()
    # 追問改寫用較小的模型；空＝沿用回答用的模型。
    llm_rewrite_model: str = os.getenv("ASSISTANT_REWRITE_MODEL", "").strip()
    # 越小越優先；預設要高於會議分析（企劃書第六節）。會議系統的優先權是「今天的案件序號」（central-iam 發的，每天從 1 開始
    # 往上加；沒註冊成功的請求運算中心當 10），所以助理要用比 1 還小的數字才真的排在所有會議前面。以前預設 2，
    # 一天的前兩場會議反而排在助理前面或同順位。運算中心對優先權只比大小、不限制範圍，負數沒問題。
    llm_priority: int = int(os.getenv("ASSISTANT_PRIORITY", "-10"))
    # 「再想深入一點」思考很久、很耗算力，在運算中心排在一般問答後面（數字比較大＝比較不急），但仍在所有會議前面；
    # 不設就是一般問答的優先權再加 2（預設 -8）。
    llm_deep_priority: int = int(os.getenv("ASSISTANT_DEEP_PRIORITY", "") or int(os.getenv("ASSISTANT_PRIORITY", "-10")) + 2)
    # 機密分級（X-Security-Level）；空＝不帶，沿用 Gateway 對這把金鑰的預設分流。
    llm_security_level: str = os.getenv("ASSISTANT_SECURITY_LEVEL", "").strip()
    llm_temperature: float = float(os.getenv("ASSISTANT_TEMPERATURE", "0.2"))
    llm_max_tokens: int = int(os.getenv("ASSISTANT_MAX_TOKENS", "1200"))
    # 「再想深入一點」：思考會吃掉 max_tokens，所以另外給較大的上限。
    llm_deep_max_tokens: int = int(os.getenv("ASSISTANT_DEEP_MAX_TOKENS", "4000"))
    llm_deep_reasoning_effort: str = os.getenv("ASSISTANT_DEEP_REASONING_EFFORT", "medium").strip() or "medium"
    # 「開始處理之後」多久沒有進展就放棄（串流是兩段文字之間、不串流是處理時間）。注意：這不是排隊的等待上限。
    llm_timeout_seconds: float = float(os.getenv("ASSISTANT_LLM_TIMEOUT_SECONDS", "120"))
    # 運算中心每個請求都先排隊、輪到才開始回應，排隊期間不會送出任何資料；會議分析佔著算力時可能要等很久。
    # 所以排隊要有耐心（輪到就自動開始，不用重新送出），上限才放棄；等不到才請員工稍後再試。
    llm_queue_max_wait_seconds: float = float(os.getenv("ASSISTANT_LLM_QUEUE_MAX_WAIT_SECONDS", "1800"))
    # 每幾秒向運算中心問一次這個任務排到哪了；同時也是畫面保持連線的心跳間隔。
    llm_poll_seconds: float = max(0.01, float(os.getenv("ASSISTANT_LLM_POLL_SECONDS", "2")))

    # --- 管理頁可以調整的（V1-S4-05）：啟動時先用環境變數，管理頁存過的設定再蓋上去（見 settings_runtime.py）---
    # 總開關：暫停時不接新問題（已經在產生的回答可以跑完），畫面顯示暫停說明。
    paused: bool = False
    # 統計的「今天」以哪個時區的日期算。
    timezone: str = os.getenv("ASSISTANT_TIMEZONE", "Asia/Taipei").strip() or "Asia/Taipei"

    # --- 回答原則 ---
    # 知識庫查不到時，是否用模型常識補充（一定會標明）。管理者可關閉。
    general_knowledge_enabled: bool = _flag("ASSISTANT_GENERAL_KNOWLEDGE_ENABLED", True)
    # 「再想深入一點」是否提供。
    deep_enabled: bool = _flag("ASSISTANT_DEEP_ENABLED", True)
    # 「再想深入一點」結束後，逐句檢查「依公司資料」的回答有沒有資料依據，找不到依據的標出來（V1-S1-14）。多一次 AI 呼叫，只在深入模式。
    self_check_enabled: bool = _flag("ASSISTANT_SELF_CHECK_ENABLED", True)
    # 回答超過這麼多句就不檢查（成本與準確度都不划算）。
    self_check_max_claims: int = max(1, int(os.getenv("ASSISTANT_SELF_CHECK_MAX_CLAIMS", "40")))
    # 追問時帶入的前文輪數與每則長度上限。
    max_history_turns: int = max(0, int(os.getenv("ASSISTANT_MAX_HISTORY_TURNS", "6")))
    history_message_max_chars: int = 2000
    question_max_chars: int = 2000

    # --- 算力保護（企劃書第六節）：只留兩道，其餘交給運算中心的優先權與排程。起始值，上線第一週依觀察調整 ---
    # 「再想深入一點」全站同時處理的人數；超過的顯示「請稍後…」依序等（一般問答不排隊）。
    deep_max_concurrent: int = max(1, int(os.getenv("ASSISTANT_DEEP_MAX_CONCURRENT", "1")))
    # 排隊最多幾位、最多等幾秒（0＝不限制）；超過就請員工稍後再試。
    queue_max_waiting: int = max(0, int(os.getenv("ASSISTANT_QUEUE_MAX_WAITING", "20")))
    # 深入思考一則常要一兩分鐘，前面有人做的時候 120 秒不夠，會變成「輪不到就放棄」；預設 15 分鐘，輪到就自動開始。
    queue_max_wait_seconds: int = max(0, int(os.getenv("ASSISTANT_QUEUE_MAX_WAIT_SECONDS", "900")))

    @property
    def rag_ready(self) -> bool:
        return bool(self.rag_url and self.rag_system_key and self.oauth_client_secret)

    @property
    def todo_ready(self) -> bool:
        key = self.todo_intake_key
        return bool(self.todo_url and len(key) >= 16 and not key.lower().startswith("replace-with"))

    @property
    def llm_ready(self) -> bool:
        return bool(self.llm_url and self.llm_api_key and self.llm_model)

    @property
    def db_ready(self) -> bool:
        return bool(self.db_host and self.db_name and self.db_user and self.db_password)


config = Settings()
