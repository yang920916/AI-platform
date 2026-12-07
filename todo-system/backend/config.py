import os
import secrets
from pathlib import Path

from pydantic import BaseModel, Field


def _flag(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw not in ("false", "0", "no", "off")


MIN_SYNC_KEY_LENGTH = 16


def usable_key(value: str) -> str:
    """共用金鑰太短，或還是 .env.example 的佔位字串（replace-with-…）時一律當成沒設定（不同步），
    跟需求提報系統那邊的判斷一致：範本原封不動複製成 .env 不會讓內部 API 對任何人敞開。"""
    value = (value or "").strip()
    return "" if len(value) < MIN_SYNC_KEY_LENGTH or value.lower().startswith("replace-with") else value


class Settings(BaseModel):
    # 資料庫：專用帳號 todo_svc，只能讀寫 todo 這個 schema（見 sql/bootstrap_roles.sql）。
    db_host: str = os.getenv("DB_HOST", "127.0.0.1")
    db_port: int = int(os.getenv("DB_PORT", "5432"))
    db_name: str = os.getenv("DB_NAME", "platform")
    db_user: str = os.getenv("DB_USER", "todo_svc")
    db_password: str = os.getenv("DB_PASSWORD", "")
    db_schema: str = os.getenv("TODO_SCHEMA", "todo")
    db_connect_max_attempts: int = max(1, int(os.getenv("DB_CONNECT_MAX_ATTEMPTS", "10")))
    db_connect_retry_seconds: float = max(0.1, float(os.getenv("DB_CONNECT_RETRY_SECONDS", "1")))
    statement_timeout_ms: int = int(os.getenv("TODO_STATEMENT_TIMEOUT_MS", "15000"))
    pool_max: int = int(os.getenv("TODO_POOL_MAX", "10"))

    # --- 中央 IAM ---
    iam_internal_url: str = os.getenv("IAM_INTERNAL_URL", "http://central-iam:8000").rstrip("/")
    iam_public_port: str = os.getenv("PLATFORM_IAM_PUBLIC_PORT", "8000")
    oauth_client_id: str = "todo"
    oauth_client_secret: str = os.getenv("TODO_IAM_CLIENT_SECRET", "")
    # 本系統只認這兩個角色，由中央 IAM 的「帳號管理」指派；本系統不自己管帳號或角色。
    # TODO:user 只能看，TODO:admin（管理部）可以新增與修改。
    admin_role: str = "TODO:admin"
    user_role: str = "TODO:user"
    iam_roles_claim: str = "roles"
    # 簽章本機 session cookie 用的密鑰，只有這個子系統自己知道。沒設定時每次啟動
    # 隨機產生（重啟後需重新登入），不使用任何寫死的預設值。
    gateway_secret: str = os.getenv("TODO_GATEWAY_SECRET", "") or secrets.token_urlsafe(32)
    gateway_secret_configured: bool = bool(os.getenv("TODO_GATEWAY_SECRET", ""))
    secure_cookie: bool = os.getenv("SECURE_COOKIE", "false").lower() == "true"
    session_hours: int = int(os.getenv("SESSION_HOURS", "8"))

    # --- 需求提報系統同步 ---
    # 需求被管理部標成「已列入排程」時，本系統自己去抓內容並在「需求提報系統」列表建立卡片。
    # 金鑰沒設定就整個關閉（需求提報系統那邊也不會開放內部 API）；連不上時只是同步失敗，
    # 看板其他功能完全不受影響（NEW_SUBSYSTEM_GUIDE.md §5）。
    request_sync_url: str = os.getenv("TODO_REQUEST_PORTAL_URL", "http://internal-request-portal:8004").rstrip("/")
    request_sync_key: str = usable_key(os.getenv("TODO_REQUEST_SYNC_KEY", ""))
    request_sync_enabled: bool = _flag("TODO_REQUEST_SYNC_ENABLED", True)
    request_sync_interval_seconds: int = max(10, int(os.getenv("TODO_REQUEST_SYNC_INTERVAL_SECONDS", "60")))
    request_sync_timeout_seconds: float = 10.0
    # 瀏覽器要連到需求提報系統時用的 port（卡片上的「在需求提報系統開啟」連結）。
    request_portal_public_port: str = os.getenv("PLATFORM_REQUEST_PORTAL_PUBLIC_PORT", "8004")
    # 需求內容（提出人的描述、往來回覆、附件）預設只有 TODO:admin 看得到，TODO:user 只看到
    # 標題、需求編號、處理狀態：需求提報系統本身只讓提出人與管理部看自己的需求，看板不該變成繞過它的
    # 後門。要讓所有人都看到完整內容，設 TODO_USER_SEES_REQUEST_DETAILS=true。
    user_sees_request_details: bool = _flag("TODO_USER_SEES_REQUEST_DETAILS", False)

    # --- 行事曆同步 ---
    # 卡片設了到期日，就同步到成員在中央 IAM 的行事曆（個人備忘錄），工具間首頁的「今日事項」與「行程總覽」看得到。
    # 背景每隔幾秒看看看板有沒有變動，有才整批對帳；每隔一段時間無論有沒有變動也對帳一次（中央 IAM 重啟、
    # 資料被還原之後會自己補回來）。連不上中央 IAM 只是這一輪失敗，看板完全不受影響。
    calendar_sync_enabled: bool = _flag("TODO_CALENDAR_SYNC_ENABLED", True)
    calendar_sync_interval_seconds: int = max(3, int(os.getenv("TODO_CALENDAR_SYNC_INTERVAL_SECONDS", "10")))
    calendar_sync_full_seconds: int = max(60, int(os.getenv("TODO_CALENDAR_SYNC_FULL_SECONDS", "600")))
    calendar_sync_timeout_seconds: float = 10.0

    # 歷史頁的「一天」以哪個時區切（篩選期間、畫面上的日期時間、匯出的 CSV 都用它）；要用 Postgres 認得的名稱。
    history_timezone: str = os.getenv("TODO_HISTORY_TIMEZONE", "Asia/Taipei").strip() or "Asia/Taipei"

    # 月報：每月 1 日（或之後第一次醒來）自動把上個月的歷史整理成月度摘要快照；設 false 停止（仍可手動整理）。
    report_auto_enabled: bool = _flag("TODO_REPORT_AUTO_ENABLED", True)
    report_check_seconds: int = max(60, int(os.getenv("TODO_REPORT_CHECK_SECONDS", "600")))

    # --- LLM（月報草稿）：比照會議系統，走公司內部的 AI Gateway（/v2/chat/completions），資料不出公司 ---
    # 沒設定 TODO_LLM_URL 或模型就不能產生草稿（月度摘要與 Word 數字底稿不受影響）。模型分兩段：
    # 「分段整理」（量大）用 TODO_LLM_CHUNK_MODEL，「最後彙整」用 TODO_LLM_FINAL_MODEL；沒分開就都用 TODO_LLM_MODEL。
    # 模型越大越慢（會議系統的經驗），所以量大的分段整理建議用較快的模型。API 金鑰只從環境變數讀，不寫進資料庫或 Git。
    llm_url: str = os.getenv("TODO_LLM_URL", "").strip().rstrip("/")
    llm_api_key: str = os.getenv("TODO_LLM_API_KEY", "").strip()
    llm_model: str = os.getenv("TODO_LLM_MODEL", "").strip()
    llm_chunk_model: str = os.getenv("TODO_LLM_CHUNK_MODEL", "").strip()
    llm_final_model: str = os.getenv("TODO_LLM_FINAL_MODEL", "").strip()
    llm_timeout_seconds: int = max(10, int(os.getenv("TODO_LLM_TIMEOUT_SECONDS", "600")))
    llm_max_attempts: int = max(1, int(os.getenv("TODO_LLM_MAX_ATTEMPTS", "3")))
    llm_retry_seconds: float = max(0.0, float(os.getenv("TODO_LLM_RETRY_SECONDS", "10")))
    # 排隊：向中央 IAM 領案件序號（與會議系統共用同一套排隊）；領不到不影響草稿，只是不帶 priority。
    queue_enabled: bool = _flag("TODO_QUEUE_ENABLED", True)

    # --- 管理部知識庫（第四階段）：正本在本系統，整份推送到 RAG 系統的「管理部知識庫」，管理者在 RAG 整理後回送 ---
    # 比照會議系統：RAG_TODO_SYSTEM_KEY（本系統→RAG 的推送與查詢用，RAG 那邊填同一個值）、TODO_KNOWLEDGE_WRITE_API_KEY
    # （RAG→本系統：管理者在 RAG 修改／停用／刪除時回送用，獨立一把）。RAG 暫時連不上只是這次推送失敗，條目留在這裡、之後補送。
    rag_url: str = os.getenv("TODO_RAG_URL", "http://rag-system:8005").strip().rstrip("/")
    rag_system_key: str = usable_key(os.getenv("TODO_RAG_SYSTEM_KEY", ""))
    rag_enabled: bool = _flag("TODO_RAG_ENABLED", True)
    rag_timeout_seconds: float = max(3.0, float(os.getenv("TODO_RAG_TIMEOUT_SECONDS", "30")))
    knowledge_write_key: str = usable_key(os.getenv("TODO_KNOWLEDGE_WRITE_API_KEY", ""))
    # 工具間助理代送（V2）：員工在助理預覽後按「確認送出」的問題，由助理呼叫本系統的內部入口，在「開發紀錄」看板的「助理代送」列表建卡片。
    # 獨立一把金鑰（助理那邊的 ASSISTANT_TODO_INTAKE_KEY 填同一個值）；沒設定、太短或還是範本字串就一律拒絕。
    assistant_intake_key: str = usable_key(os.getenv("TODO_ASSISTANT_INTAKE_KEY", ""))
    # 每日學習：設定檢查的間隔（秒）；LLM 失敗後多久可以再試一次（同一天最多試幾次）。
    learning_check_seconds: int = max(10, int(os.getenv("TODO_LEARNING_CHECK_SECONDS", "60")))
    learning_retry_minutes: int = max(1, int(os.getenv("TODO_LEARNING_RETRY_MINUTES", "10")))
    learning_max_attempts_per_day: int = max(1, int(os.getenv("TODO_LEARNING_MAX_ATTEMPTS_PER_DAY", "3")))

    # --- 系統板（各系統目前的進度）---
    # Git 提交紀錄與 docs/HANDOFF.md 都直接從「唯讀掛進來的 .git」讀（compose：./.git:/repo/.git:ro），所以在 VM 上 git pull 之後
    # 不用重建容器就看得到最新的提交。TODO_GIT_DIR 沒設就自動找：本機開發是 repo 根目錄的 .git，容器裡是 /repo/.git。
    # 讀不到只是系統板少了 Git 這一塊（其餘來源照常）；不會寫任何東西進 .git。
    git_dir: str = os.getenv("TODO_GIT_DIR", "").strip() or next(
        (str(path) for path in (Path(__file__).resolve().parents[2] / ".git", Path("/repo/.git")) if path.is_dir()), "/repo/.git"
    )
    git_timeout_seconds: float = max(2.0, float(os.getenv("TODO_GIT_TIMEOUT_SECONDS", "15")))
    # Git 與文件的讀取結果在記憶體快取這麼久（秒）；「重新讀取」會立刻清掉。
    progress_cache_seconds: int = max(0, int(os.getenv("TODO_PROGRESS_CACHE_SECONDS", "60")))
    # 系統板「系統設置」顯示的 VM 路徑＝這個根目錄＋系統目錄（VM 上的位置不在 repo 裡，所以由部署的人設定；沒設定就不顯示這一項）。
    vm_root: str = os.getenv("TODO_VM_ROOT", "").strip().rstrip("/")

    # 附件單檔上限（MB）與整個請求的大小上限。
    max_upload_bytes: int = max(1, int(os.getenv("TODO_MAX_UPLOAD_MB", "25"))) * 1024 * 1024
    max_json_bytes: int = 1024 * 1024
    # 個人背景圖片上限（瀏覽器會先縮到最長邊 2000 px 並壓縮，通常不到 1 MB；這是伺服器端的最後一道上限）。
    max_background_bytes: int = max(1, int(os.getenv("TODO_MAX_BACKGROUND_MB", "3"))) * 1024 * 1024

    allowed_roles: list[str] = Field(default_factory=lambda: ["TODO:admin", "TODO:user"])

    @property
    def llm_chunk(self) -> str:
        return self.llm_chunk_model or self.llm_model

    @property
    def llm_final(self) -> str:
        return self.llm_final_model or self.llm_model

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_url and self.llm_chunk and self.llm_final)

    @property
    def rag_active(self) -> bool:
        """推送與查詢都需要：開關開著、有 RAG 網址與本系統的金鑰。"""
        return self.rag_enabled and bool(self.rag_url and self.rag_system_key)

    @property
    def calendar_sync_active(self) -> bool:
        return self.calendar_sync_enabled and bool(self.oauth_client_secret)

    @property
    def request_sync_active(self) -> bool:
        return self.request_sync_enabled and bool(self.request_sync_key)


config = Settings()
