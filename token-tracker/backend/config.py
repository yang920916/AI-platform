import os
import secrets

from pydantic import BaseModel


class Settings(BaseModel):
    # 資料庫：專用帳號 token_tracker_svc，只能讀寫 token_tracker 這個 schema（見 sql/bootstrap_roles.sql）。
    db_host: str = os.getenv("DB_HOST", "127.0.0.1")
    db_port: int = int(os.getenv("DB_PORT", "5432"))
    db_name: str = os.getenv("DB_NAME", "platform")
    db_user: str = os.getenv("DB_USER", "token_tracker_svc")
    db_password: str = os.getenv("DB_PASSWORD", "")
    db_schema: str = os.getenv("TOKEN_TRACKER_SCHEMA", "token_tracker")
    db_connect_max_attempts: int = max(1, int(os.getenv("DB_CONNECT_MAX_ATTEMPTS", "10")))
    db_connect_retry_seconds: float = max(0.1, float(os.getenv("DB_CONNECT_RETRY_SECONDS", "1")))
    statement_timeout_ms: int = int(os.getenv("TOKEN_TRACKER_STATEMENT_TIMEOUT_MS", "15000"))
    pool_max: int = int(os.getenv("TOKEN_TRACKER_POOL_MAX", "10"))

    # --- 中央 IAM ---
    iam_internal_url: str = os.getenv("IAM_INTERNAL_URL", "http://central-iam:8000").rstrip("/")
    iam_public_port: str = os.getenv("PLATFORM_IAM_PUBLIC_PORT", "8000")
    oauth_client_id: str = "token-tracker"
    oauth_client_secret: str = os.getenv("TOKEN_TRACKER_IAM_CLIENT_SECRET", "")
    # 本系統只認這兩個角色，由中央 IAM 的「帳號管理」逐一指派；本系統不自己管帳號或角色。
    user_role: str = "quota:user"
    admin_role: str = "quota:admin"
    iam_roles_claim: str = "roles"
    # 簽章本機 session cookie 用的密鑰，只有這個子系統自己知道。沒設定時每次啟動
    # 隨機產生（重啟後需重新登入），不使用任何寫死的預設值。
    gateway_secret: str = os.getenv("TOKEN_TRACKER_GATEWAY_SECRET", "") or secrets.token_urlsafe(32)
    gateway_secret_configured: bool = bool(os.getenv("TOKEN_TRACKER_GATEWAY_SECRET", ""))
    secure_cookie: bool = os.getenv("SECURE_COOKIE", "false").lower() == "true"
    session_hours: int = int(os.getenv("SESSION_HOURS", "8"))

    # --- 額度回報 ---
    # 回報程式預設每幾秒回報一次（伺服器會在回應裡告訴程式，改這裡不用重新發佈程式）。
    report_interval_seconds: int = max(60, int(os.getenv("TOKEN_TRACKER_REPORT_INTERVAL_SECONDS", "300")))
    # 最近一次回報超過這麼久，就從「即時」降為「參考值」；至少是回報間隔的 3 倍，不低於 15 分鐘。
    live_max_age_seconds: int = max(900, 3 * max(60, int(os.getenv("TOKEN_TRACKER_REPORT_INTERVAL_SECONDS", "300"))))
    # 使用者按「立即更新」的最短間隔（秒）。
    refresh_min_interval_seconds: int = max(10, int(os.getenv("TOKEN_TRACKER_REFRESH_MIN_INTERVAL_SECONDS", "60")))
    # 額度提醒門檻（已用 %）。
    alert_thresholds: tuple[int, ...] = (80, 95)
    # 久未回報多少小時就通知使用者（每一段只通知一次）。
    silent_alert_hours: int = max(1, int(os.getenv("TOKEN_TRACKER_SILENT_ALERT_HOURS", "24")))
    # 歷史與每日用量（V2）：保留多少天、每日用量以哪個時區的日期計。
    history_retention_days: int = max(30, int(os.getenv("TOKEN_TRACKER_HISTORY_DAYS", "365")))
    history_timezone: str = os.getenv("TOKEN_TRACKER_HISTORY_TIMEZONE", "Asia/Taipei")
    # 連結碼的保管金鑰：只放在伺服器的環境設定，不放資料庫、不進程式庫（企劃書 3.7）。連結碼以這把金鑰做 HMAC 後才存；
    # 資料庫或備份檔單獨外流、或還原到另一個環境（金鑰不同），所有連結碼都驗證不過。沒設定時退回單純的雜湊（會警告）。
    link_key: str = os.getenv("TOKEN_TRACKER_LINK_KEY", "")
    # 使用說明裡「有問題請洽」顯示的聯絡窗口（企劃書 V1-S5-07，由管理部指定）；沒設定就不顯示。
    contact: str = " ".join(os.getenv("TOKEN_TRACKER_CONTACT", "").split())[:100]
    # 每位成員最多連結幾個帳號。
    max_accounts_per_user: int = max(1, int(os.getenv("TOKEN_TRACKER_MAX_ACCOUNTS_PER_USER", "10")))
    # 寫入請求內容上限（回報只有幾百位元組）。
    max_body_bytes: int = 16 * 1024

    # --- 背景工作 ---
    # 每隔幾分鐘向中央 IAM 對一次名單：失去角色的成員，其連結一併清除（盡力而為，連不上就下一輪）。
    directory_sync_minutes: int = max(1, int(os.getenv("TOKEN_TRACKER_DIRECTORY_SYNC_MINUTES", "60")))
    maintenance_enabled: bool = os.getenv("TOKEN_TRACKER_MAINTENANCE_ENABLED", "true").lower() != "false"
    maintenance_tick_seconds: int = max(1, int(os.getenv("TOKEN_TRACKER_MAINTENANCE_TICK_SECONDS", "60")))

    @property
    def allowed_roles(self) -> tuple[str, str]:
        return (self.user_role, self.admin_role)


config = Settings()
