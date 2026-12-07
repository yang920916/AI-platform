import os
import re
import secrets

from pydantic import BaseModel, Field

from . import visibility


def _csv(name: str, default: str) -> list[str]:
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]


def load_extra_sources(env=None) -> dict[str, dict]:
    """其他資料來源（例如 CRM 自己的資料庫）。

    DB_OVERVIEW_SOURCES=crm 列出要啟用的來源 id；每個來源的連線設定用
    SOURCE_<ID>_LABEL／HOST／PORT／DB／USER／PASSWORD。沒列在 DB_OVERVIEW_SOURCES
    的來源不會連線。其他來源目前一律「只看結構」，不提供資料內容。"""
    env = os.environ if env is None else env
    result: dict[str, dict] = {}
    for source_id in (item.strip().lower() for item in env.get("DB_OVERVIEW_SOURCES", "").split(",")):
        if not source_id or source_id == "platform" or not re.fullmatch(r"[a-z][a-z0-9_]{0,30}", source_id):
            continue
        key = source_id.upper()
        result[source_id] = {
            "label": env.get(f"SOURCE_{key}_LABEL", "").strip() or source_id,
            "host": env.get(f"SOURCE_{key}_HOST", "").strip(),
            "port": int(env.get(f"SOURCE_{key}_PORT", "5432") or "5432"),
            "dbname": env.get(f"SOURCE_{key}_DB", "").strip(),
            "user": env.get(f"SOURCE_{key}_USER", "").strip(),
            "password": env.get(f"SOURCE_{key}_PASSWORD", ""),
        }
    return result


class Settings(BaseModel):
    # DB：專用的唯讀帳號（見 sql/viewer_role.sql），只查資料庫目錄，不讀資料表內容。
    db_host: str = os.getenv("DB_HOST", "127.0.0.1")
    db_port: int = int(os.getenv("DB_PORT", "5432"))
    db_name: str = os.getenv("DB_NAME", "platform")
    db_user: str = os.getenv("DB_USER", "db_overview_svc")
    db_password: str = os.getenv("DB_PASSWORD", "")
    db_connect_max_attempts: int = max(1, int(os.getenv("DB_CONNECT_MAX_ATTEMPTS", "10")))
    db_connect_retry_seconds: float = max(0.1, float(os.getenv("DB_CONNECT_RETRY_SECONDS", "1")))
    # 單次查詢的時間上限；目錄查詢通常是毫秒級，超過就當作異常中止。
    statement_timeout_ms: int = int(os.getenv("DB_OVERVIEW_STATEMENT_TIMEOUT_MS", "5000"))

    # 其他資料來源（見 load_extra_sources）。連不上時只有那個來源顯示「無法連線」，
    # 剛失敗過的來源在冷卻秒數內不重試，避免每個請求都卡在連線逾時。
    extra_sources: dict[str, dict] = Field(default_factory=load_extra_sources)
    source_connect_timeout_seconds: int = max(1, int(os.getenv("DB_OVERVIEW_SOURCE_CONNECT_TIMEOUT_SECONDS", "3")))
    source_retry_cooldown_seconds: float = max(0.0, float(os.getenv("DB_OVERVIEW_SOURCE_RETRY_COOLDOWN_SECONDS", "10")))

    # 不顯示的 schema（fnmatch 萬用字元）。*_test 是本機整合測試建的暫時 schema。
    hidden_schema_patterns: list[str] = Field(default_factory=visibility.hidden_patterns_from_env)

    # 檢視紀錄：另一組帳號，只能對 log_schema.view_log 新增與讀取（見 sql/view_log.sql）。
    # 唯讀帳號永遠不寫入；這組帳號永遠不讀其他資料表。
    log_db_user: str = os.getenv("LOG_DB_USER", "db_overview_log_svc")
    log_db_password: str = os.getenv("LOG_DB_PASSWORD", "")
    log_schema: str = os.getenv("DB_OVERVIEW_LOG_SCHEMA", "db_overview")
    log_connect_max_attempts: int = max(1, int(os.getenv("LOG_DB_CONNECT_MAX_ATTEMPTS", "3")))

    # 每日統計與結構異動（第三期，見 snapshots.py）：總覽自己的背景工作，每 snapshot_check_minutes 分鐘
    # 看一次——每個資料來源每天（snapshot_timezone 的日期）只記一次統計，時間過了 snapshot_hour 點才記
    # （第一次啟動、還沒有任何統計時立刻記一次作為起點）；結構有變動才多一筆異動紀錄。
    # 寫入同樣走上面那組紀錄帳號（只能對總覽自己的紀錄表新增與讀取）。
    snapshot_enabled: bool = os.getenv("DB_OVERVIEW_SNAPSHOT_ENABLED", "true").lower() != "false"
    snapshot_hour: int = min(23, max(0, int(os.getenv("DB_OVERVIEW_SNAPSHOT_HOUR", "3"))))
    snapshot_check_minutes: int = max(1, int(os.getenv("DB_OVERVIEW_SNAPSHOT_CHECK_MINUTES", "60")))
    snapshot_timezone: str = os.getenv("DB_OVERVIEW_SNAPSHOT_TIMEZONE", "Asia/Taipei")

    # 檔案型資料與備份狀態（第四期，見 files.py／file_sources.py）：需求提報系統、會議系統與備份檔放在檔案目錄，
    # compose 把它們唯讀掛進 files_root 底下（每個資料夾一個固定名稱）。只量檔案數與大小、看備份檔的時間與大小，
    # 不讀任何檔案的內容。量資料夾有上限（項目數與時間），超過就標示「沒量完整」，不讓一個超大資料夾拖住背景工作。
    files_root: str = os.getenv("DB_OVERVIEW_FILES_ROOT", "/mnt/files")
    files_measure_max_entries: int = max(1000, int(os.getenv("DB_OVERVIEW_FILES_MAX_ENTRIES", "3000000")))
    files_measure_budget_seconds: float = max(1.0, float(os.getenv("DB_OVERVIEW_FILES_BUDGET_SECONDS", "60")))
    # 備份：最新一份超過這麼多小時就算「太久沒備份」（現行備份服務每 24 小時一次）；磁碟剩餘低於這個百分比就提醒。
    backup_stale_hours: int = max(1, int(os.getenv("DB_OVERVIEW_BACKUP_STALE_HOURS", "36")))
    disk_warn_percent: int = min(90, max(1, int(os.getenv("DB_OVERVIEW_DISK_WARN_PERCENT", "15"))))

    # 資料表內容瀏覽的上限。
    page_size_default: int = 50
    page_size_max: int = 100
    max_page: int = 1000
    cell_max_chars: int = 200
    search_max_chars: int = 100

    # --- 中央 IAM ---
    iam_internal_url: str = os.getenv("IAM_INTERNAL_URL", "http://central-iam:8000").rstrip("/")
    iam_public_port: str = os.getenv("PLATFORM_IAM_PUBLIC_PORT", "8000")
    oauth_client_id: str = "db-overview"
    oauth_client_secret: str = os.getenv("DB_OVERVIEW_IAM_CLIENT_SECRET", "")
    # 只有帶有這些「中央 IAM 自己的角色」的人能進來；角色清單由 IAM 在登入時
    # 放在 userinfo 的 iam_roles 欄位。總覽不另外設定角色。
    admin_roles: list[str] = Field(default_factory=lambda: _csv("DB_OVERVIEW_ADMIN_ROLES", "iam:admin,iam:super_admin"))
    iam_roles_claim: str = "iam_roles"
    # 簽章本機 session cookie 用的密鑰，只有這個子系統自己知道。沒設定時每次啟動
    # 隨機產生（重啟後需重新登入），不使用任何寫死的預設值。
    gateway_secret: str = os.getenv("DB_OVERVIEW_GATEWAY_SECRET", "") or secrets.token_urlsafe(32)
    secure_cookie: bool = os.getenv("SECURE_COOKIE", "false").lower() == "true"
    session_hours: int = int(os.getenv("SESSION_HOURS", "8"))


config = Settings()
