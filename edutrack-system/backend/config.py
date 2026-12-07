import os
from pydantic import BaseModel


# 比照 pii-system/backend/config.py 的 SystemConfig 寫法：一個
# pydantic BaseModel，欄位預設值直接從環境變數讀，整個專案共用同一份
# `config` 實例，不用到處呼叫 os.getenv。


def _parse_extensions(raw: str) -> tuple[str, ...]:
    return tuple(s.strip().lower() for s in raw.split(",") if s.strip())


class SystemConfig(BaseModel):
    # --- PostgreSQL：跟 pii-system 一樣支援 DATABASE_URL 或
    # DB_HOST/DB_PORT/... 分開設定；database.py 的 database_connect_kwargs()
    # 優先用 db_password 有值時的分開設定（docker compose 會用這種方式覆寫），
    # 否則退回 DATABASE_URL（本機開發用）。
    database_url: str = os.getenv(
        "DATABASE_URL", "postgresql://edutrack_svc@127.0.0.1:5432/platform"
    )
    db_host: str = os.getenv("DB_HOST", "127.0.0.1")
    db_port: int = int(os.getenv("DB_PORT", "5432"))
    db_name: str = os.getenv("DB_NAME", "platform")
    db_user: str = os.getenv("DB_USER", "edutrack_svc")
    db_password: str = os.getenv("DB_PASSWORD", "")
    db_schema: str = os.getenv("EDUTRACK_DB_SCHEMA", "edutrack")
    db_connect_max_attempts: int = max(1, int(os.getenv("DB_CONNECT_MAX_ATTEMPTS", "10")))
    db_connect_retry_seconds: float = max(
        0.1, float(os.getenv("DB_CONNECT_RETRY_SECONDS", "1"))
    )

    # --- 中央 IAM（central-iam）---
    # IAM_INTERNAL_URL：容器對容器直連（同一個 docker compose network），
    # 伺服器對伺服器換 token／查 userinfo 都打這個位址。
    iam_internal_url: str = os.getenv("IAM_INTERNAL_URL", "http://central-iam:8000").rstrip("/")
    # PLATFORM_IAM_PUBLIC_PORT：中央 IAM 對外（瀏覽器看得到）的 port，
    # 主機名稱則在 auth_routes.py 依請求的 Host 標頭動態組出——比照
    # meeting-system/gateway.py、pii-system/backend/main.py 的作法，
    # 换部署環境（app-server／IP／nginx https）不用改這裡。
    iam_public_port: str = os.getenv("PLATFORM_IAM_PUBLIC_PORT", "8000")

    oauth_client_id: str = os.getenv("EDUTRACK_CLIENT_ID", "edutrack")
    oauth_client_secret: str = os.getenv("EDUTRACK_CLIENT_SECRET", "edutrack-client-dev-secret")
    # 簽章本機 Session Cookie／OAuth state cookie 用的密鑰，比照
    # meeting-system 的 MEETING_GATEWAY_SECRET。
    gateway_secret: str = os.getenv("EDUTRACK_GATEWAY_SECRET", "dev-only-change-this-gateway-secret")

    secure_cookie: bool = os.getenv("SECURE_COOKIE", "false").lower() == "true"
    # 本機 session cookie 存活時間，比照 pii-system 的 SESSION_HOURS。
    session_hours: int = int(os.getenv("SESSION_HOURS", "8"))

    # --- 附件／報表本地儲存 ---
    data_dir: str = os.getenv("EDUTRACK_DATA_DIR", "./data")
    hours_per_course: float = float(os.getenv("HOURS_PER_COURSE", "3"))
    max_file_mb: int = int(os.getenv("MAX_FILE_MB", "10"))
    allowed_extensions: tuple[str, ...] = _parse_extensions(
        os.getenv("ALLOWED_EXTENSIONS", "pdf,doc,docx,png,jpg,jpeg")
    )

    # P5/P6：IT 服務端使用的獨立金鑰；未設定即關閉外部介面。
    mis_service_token: str = os.getenv("MIS_SERVICE_TOKEN", "")
    mail_worker_token: str = os.getenv("MAIL_WORKER_TOKEN", "")

    # 「寄送訓練時數」總開關。預設關閉：員工信箱與寄信流程尚未完成前，
    # 前端不顯示選單，/api/mail/* 全部回 404（含取件程式用的介面）。
    # 要啟用時在 edutrack-system/.env 設 EDUTRACK_MAIL_ENABLED=true 後重啟容器。
    mail_enabled: bool = os.getenv("EDUTRACK_MAIL_ENABLED", "false").strip().lower() == "true"

    # 寄送方式（mail_enabled 為 true 時才有意義）：
    # - worker（預設）：信件留在佇列，由 IT 的取件程式（MAIL_WORKER_TOKEN）取走寄出。
    # - direct：按下「確認寄送」後由 EduTrack 後端自己連公司 SMTP 直接寄出，不需要取件程式與金鑰。
    mail_delivery: str = os.getenv("EDUTRACK_MAIL_DELIVERY", "worker").strip().lower()
    smtp_host: str = os.getenv("EDUTRACK_SMTP_HOST", "").strip()
    smtp_port: int = int(os.getenv("EDUTRACK_SMTP_PORT", "25"))
    smtp_starttls: bool = os.getenv("EDUTRACK_SMTP_STARTTLS", "false").strip().lower() == "true"
    smtp_username: str = os.getenv("EDUTRACK_SMTP_USERNAME", "")
    smtp_password: str = os.getenv("EDUTRACK_SMTP_PASSWORD", "")
    smtp_timeout_seconds: int = int(os.getenv("EDUTRACK_SMTP_TIMEOUT_SECONDS", "20"))
    # 寄件人模式：operator＝按下寄送的 HR 本人信箱；fixed＝固定寄件地址（郵件系統不放行個人信箱時的備案）：
    # 寄件人顯示為「教育訓練時數管理系統 <固定地址>」，信件內文註明是由哪位 HR 送出，並請收信人勿直接回覆。
    mail_sender_mode: str = os.getenv("EDUTRACK_MAIL_SENDER_MODE", "operator").strip().lower()
    mail_fixed_from: str = os.getenv("EDUTRACK_MAIL_FIXED_FROM", "").strip()
    mail_fixed_from_name: str = os.getenv("EDUTRACK_MAIL_FIXED_FROM_NAME", "教育訓練時數管理系統").strip()

    # 行事曆同步：員工的訓練紀錄（日期、課程名稱）同步到本人在中央 IAM 的行事曆，工具間首頁的月曆與
    # 「行程總覽」看得到。背景每隔一段時間看一次，清單真的不同才送；連不上中央 IAM 只是這一輪失敗。
    calendar_sync_enabled: bool = os.getenv("EDUTRACK_CALENDAR_SYNC_ENABLED", "true").strip().lower() not in ("false", "0", "no", "off")
    calendar_sync_interval_seconds: int = max(10, int(os.getenv("EDUTRACK_CALENDAR_SYNC_INTERVAL_SECONDS", "15")))
    calendar_sync_full_seconds: int = max(60, int(os.getenv("EDUTRACK_CALENDAR_SYNC_FULL_SECONDS", "600")))
    calendar_sync_timeout_seconds: float = 10.0


config = SystemConfig()
