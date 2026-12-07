import os
import secrets
import sys


def _gateway_secret() -> str:
    """簽章本機 session cookie 用的密鑰，只有運算中心自己知道（不與其他子系統共用）。

    沒設定、或還是 .env.example 的範例字串時，每次啟動隨機產生（重啟後需重新登入），
    不使用任何寫死的預設值；有設定但太短則直接拒絕啟動，避免用弱密鑰簽 cookie。"""
    value = os.getenv("COMPUTE_CENTER_GATEWAY_SECRET", "").strip()
    if not value or value.startswith("replace-with"):
        return secrets.token_urlsafe(32)
    if len(value) < 32:
        sys.exit("COMPUTE_CENTER_GATEWAY_SECRET 至少需要 32 個字元，請換成長隨機值。")
    return value


class Settings:
    # --- 中央 IAM ---
    # IAM_INTERNAL_URL 是容器網路內部網址（伺服器對伺服器）；瀏覽器要導向的
    # 「中央 IAM 對外網址」依請求的 Host 標頭 + iam_public_port 動態組出，不寫死。
    iam_internal_url: str = os.getenv("IAM_INTERNAL_URL", "http://central-iam:8000").rstrip("/")
    iam_public_port: str = os.getenv("PLATFORM_IAM_PUBLIC_PORT", "8000")
    oauth_client_id: str = os.getenv("COMPUTE_CENTER_CLIENT_ID", "compute-center")
    oauth_client_secret: str = os.getenv("COMPUTE_CENTER_CLIENT_SECRET", "")
    # 運算中心只認這一個角色，沒有 compute:user。
    admin_role: str = "compute:admin"
    gateway_secret: str = _gateway_secret()
    secure_cookie: bool = os.getenv("SECURE_COOKIE", "false").lower() == "true"
    # 收回權限不會立刻踢人（cookie 要等過期），所以管理者專用系統的 session 預設較短。
    session_hours: int = max(1, int(os.getenv("SESSION_HOURS", "4")))

    # --- 給其他系統用的機器對機器憑證（都是選填，沒設定就停用該功能）---
    # central-iam 的 /admin/queue 與 /portal 狀態列用的 queue:read 服務金鑰：
    # 只能讀 /v2/tasks/summary 的聚合數字，不能呼叫 LLM、看任務內容或管理任務。
    queue_read_api_key: str = os.getenv("GATEWAY_QUEUE_READ_API_KEY", "").strip()
    # 客體（Worker）自動報到用的共用憑證。沒設定時維持舊行為（不驗證）。
    cluster_register_token: str = os.getenv("CLUSTER_REGISTER_TOKEN", "").strip()


config = Settings()
