import os
import secrets
from datetime import time

from pydantic import BaseModel, Field


def _hhmm(name: str, default: str) -> time:
    raw = os.getenv(name, default).strip()
    try:
        hour, minute = raw.split(":")
        return time(int(hour), int(minute))
    except ValueError:
        raise SystemExit(f"{name} 必須是 HH:MM（例如 08:30），目前是：{raw!r}") from None


def _weekdays(name: str, default: str) -> frozenset[int]:
    raw = os.getenv(name, default)
    try:
        days = frozenset(int(item) for item in raw.split(",") if item.strip())
    except ValueError:
        days = frozenset()
    if not days or any(day < 1 or day > 7 for day in days):
        raise SystemExit(f"{name} 必須是 1（週一）到 7（週日）的數字，用逗號分開（例如 1,2,3,4,5），目前是：{raw!r}")
    return days


class Settings(BaseModel):
    # 資料庫：專用帳號 mk_dashboard_svc，只能讀寫 mk_dashboard 這個 schema（見 sql/bootstrap_roles.sql）。
    db_host: str = os.getenv("DB_HOST", "127.0.0.1")
    db_port: int = int(os.getenv("DB_PORT", "5432"))
    db_name: str = os.getenv("DB_NAME", "platform")
    db_user: str = os.getenv("DB_USER", "mk_dashboard_svc")
    db_password: str = os.getenv("DB_PASSWORD", "")
    db_schema: str = os.getenv("MK_DASHBOARD_SCHEMA", "mk_dashboard")
    db_connect_max_attempts: int = max(1, int(os.getenv("DB_CONNECT_MAX_ATTEMPTS", "10")))
    db_connect_retry_seconds: float = max(0.1, float(os.getenv("DB_CONNECT_RETRY_SECONDS", "1")))
    statement_timeout_ms: int = int(os.getenv("MK_DASHBOARD_STATEMENT_TIMEOUT_MS", "15000"))
    pool_max: int = int(os.getenv("MK_DASHBOARD_POOL_MAX", "10"))

    # --- 中央 IAM ---
    iam_internal_url: str = os.getenv("IAM_INTERNAL_URL", "http://central-iam:8000").rstrip("/")
    iam_public_port: str = os.getenv("PLATFORM_IAM_PUBLIC_PORT", "8000")
    oauth_client_id: str = "mk-dashboard"
    oauth_client_secret: str = os.getenv("MK_DASHBOARD_IAM_CLIENT_SECRET", "")
    # 本系統只認這兩個角色，由中央 IAM 的「帳號管理」指派；本系統不自己管帳號或角色。
    admin_role: str = "MK_Dashboard:admin"
    user_role: str = "MK_Dashboard:user"
    iam_roles_claim: str = "roles"
    # 簽章本機 session cookie 用的密鑰，只有這個子系統自己知道。沒設定時每次啟動
    # 隨機產生（重啟後需重新登入），不使用任何寫死的預設值。
    gateway_secret: str = os.getenv("MK_DASHBOARD_GATEWAY_SECRET", "") or secrets.token_urlsafe(32)
    gateway_secret_configured: bool = bool(os.getenv("MK_DASHBOARD_GATEWAY_SECRET", ""))
    secure_cookie: bool = os.getenv("SECURE_COOKIE", "false").lower() == "true"
    session_hours: int = int(os.getenv("SESSION_HOURS", "8"))

    # 「今天」以哪個時區計算（提前完成星星、到期判斷）。
    timezone: str = os.getenv("MK_DASHBOARD_TIMEZONE", "Asia/Taipei")

    # 每日提醒（第三期）：預設週一到週五 08:30，用中央 IAM 的站內通知送出，不寄信。
    # 服務重啟或中央 IAM 暫時連不上時，補送到 reminder_catchup_until 為止，超過就放棄（記成失敗）。
    reminders_enabled: bool = os.getenv("MK_DASHBOARD_REMINDERS_ENABLED", "true").strip().lower() not in ("false", "0", "no", "off")
    reminder_time: time = _hhmm("MK_DASHBOARD_REMINDER_TIME", "08:30")
    reminder_catchup_until: time = _hhmm("MK_DASHBOARD_REMINDER_CATCHUP_UNTIL", "12:00")
    reminder_days: frozenset[int] = _weekdays("MK_DASHBOARD_REMINDER_DAYS", "1,2,3,4,5")
    reminder_soon_days: int = 3

    # --- 行事曆同步 ---
    # 任務截止日、專案的開始／結束／交付日、專案行程，同步到相關成員在中央 IAM 的行事曆，工具間首頁的
    # 「行程總覽」看得到（任務負責人與專案負責人，以及有任務在這個專案的成員）。背景每隔幾秒看看資料有沒有
    # 變動，有才整批對帳；每隔一段時間無論有沒有變動也對帳一次（中央 IAM 重啟、跨過午夜也會自己補上）。
    # 連不上中央 IAM 只是這一輪失敗，專案與任務完全不受影響。
    calendar_sync_enabled: bool = os.getenv("MK_DASHBOARD_CALENDAR_SYNC_ENABLED", "true").strip().lower() not in ("false", "0", "no", "off")
    calendar_sync_interval_seconds: int = max(3, int(os.getenv("MK_DASHBOARD_CALENDAR_SYNC_INTERVAL_SECONDS", "10")))
    calendar_sync_full_seconds: int = max(60, int(os.getenv("MK_DASHBOARD_CALENDAR_SYNC_FULL_SECONDS", "600")))
    calendar_sync_timeout_seconds: float = 10.0

    # 匯入檔案大小上限（位元組）。
    max_body_bytes: int = int(os.getenv("MK_DASHBOARD_MAX_BODY_BYTES", str(8 * 1024 * 1024)))

    allowed_roles: list[str] = Field(default_factory=lambda: ["MK_Dashboard:admin", "MK_Dashboard:user"])

    @property
    def calendar_sync_active(self) -> bool:
        return self.calendar_sync_enabled and bool(self.oauth_client_secret)


config = Settings()
