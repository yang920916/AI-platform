import hmac
import json
import os
import secrets
from pathlib import Path
from pydantic import BaseModel


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_JWT_SECRET_DIR = PROJECT_ROOT / "data"


def _runtime_data_dir() -> Path:
    """有掛實體 volume、容器重建/重啟都不會消失的目錄——JWT 密鑰
    （load_jwt_secret）跟 Ollama 設定覆寫都存在這裡，共用同一套「JWT_SECRET_DIR
    可覆寫、預設 DEFAULT_JWT_SECRET_DIR」解析邏輯，避免兩邊各自硬寫一份
    路徑、改了一邊卻忘了改另一邊（測試環境覆寫 JWT_SECRET_DIR 時，兩者
    也才會一起被導去同一個暫時目錄，不會互相污染真正的專案目錄）。"""
    return Path(os.getenv("JWT_SECRET_DIR", str(DEFAULT_JWT_SECRET_DIR)))


# 管理者主控台的「Ollama LLM 系統設定」原本按下「儲存設定」只會改到記憶體
# 裡的 config 物件——容器一重建或重啟，process 重新啟動，剛剛存的網址/
# API Key 就消失，退回 .env 裡的舊值，變成每次都要重新輸入一次。按鈕上
# 明明寫「儲存設定」，使用者本來就會預期是真的存起來，不是只在這次
# process 活著的時候有效。管理者存下來的設定改寫到 _runtime_data_dir()
# 底下的 JSON 檔，下次啟動時優先套用，蓋掉 .env 的預設值。
def _ollama_override_path() -> Path:
    return _runtime_data_dir() / "ollama_config_override.json"


def load_ollama_overrides() -> dict:
    path = _ollama_override_path()
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_ollama_overrides(overrides: dict) -> None:
    path = _ollama_override_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(overrides, ensure_ascii=False), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


_ollama_overrides = load_ollama_overrides()


def load_jwt_secret() -> str:
    configured = os.getenv("JWT_SECRET", "")
    if len(configured.encode()) >= 32:
        return configured

    secret_dir = _runtime_data_dir()
    secret_path = secret_dir / "jwt_secret"
    secret_path.parent.mkdir(parents=True, exist_ok=True)
    if secret_path.exists():
        value = secret_path.read_text(encoding="utf-8").strip()
        if len(value.encode()) >= 32:
            return value

    value = secrets.token_urlsafe(48)
    secret_path.write_text(value, encoding="utf-8")
    try:
        secret_path.chmod(0o600)
    except OSError:
        pass
    return value


class SystemConfig(BaseModel):
    # 管理者主控台存過的設定（_ollama_overrides）優先於 .env 的預設值——
    # 這樣「儲存設定」才是真的持久化，不是只在這次 process 活著時有效。
    ollama_url: str = _ollama_overrides.get("ollama_url") or os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
    api_key: str = _ollama_overrides.get("api_key") or os.getenv("OLLAMA_API_KEY", "")
    selected_model: str = _ollama_overrides.get("selected_model") or os.getenv("OLLAMA_MODEL", "llama3.1")
    system_prompt: str = _ollama_overrides.get("system_prompt") or os.getenv(
        "PII_SYSTEM_PROMPT",
        "Generate realistic format-preserving synthetic values. Never reveal or retain original PII.",
    )
    jwt_secret: str = load_jwt_secret()
    jwt_algorithm: str = "HS256"
    session_hours: int = int(os.getenv("SESSION_HOURS", "8"))
    secure_cookie: bool = os.getenv("SECURE_COOKIE", "false").lower() == "true"
    database_url: str = os.getenv(
        "DATABASE_URL", "postgresql://pii_svc@127.0.0.1:5432/platform"
    )
    db_host: str = os.getenv("DB_HOST", "127.0.0.1")
    db_port: int = int(os.getenv("DB_PORT", "5432"))
    db_name: str = os.getenv("DB_NAME", "platform")
    db_user: str = os.getenv("DB_USER", "pii_svc")
    db_password: str = os.getenv("DB_PASSWORD", "")
    db_schema: str = os.getenv("PII_DB_SCHEMA", "pii")
    db_connect_max_attempts: int = max(1, int(os.getenv("DB_CONNECT_MAX_ATTEMPTS", "10")))
    db_connect_retry_seconds: float = max(
        0.1, float(os.getenv("DB_CONNECT_RETRY_SECONDS", "1"))
    )
    iam_url: str = os.getenv("IAM_URL", "http://127.0.0.1:8000").rstrip("/")
    iam_internal_url: str = os.getenv(
        "IAM_INTERNAL_URL", os.getenv("IAM_URL", "http://127.0.0.1:8000")
    ).rstrip("/")
    # 中央 IAM 對外的 port，跟主機名稱是分開的兩件事：port 固定不變，主機
    # 名稱則要看使用者這次是打 app-server 還是 IP 進來，在 main.py 動態組出
    # 完整網址——iam_url 不再直接拿來組給瀏覽器看的網址，只留給沒有
    # request 可用的地方（iam_internal_url 的備援值）當保底。
    iam_public_port: str = os.getenv("PLATFORM_IAM_PUBLIC_PORT", "8000")
    oauth_client_id: str = os.getenv("OAUTH_CLIENT_ID", "pii-system")
    oauth_client_secret: str = os.getenv("OAUTH_CLIENT_SECRET", "pii-client-dev-secret")
    # 插隊交換 priority 生效時，central-iam 會呼叫這個系統的
    # /api/internal/queue/priority-changed 通知——這條路徑不是走瀏覽器的
    # session cookie（central-iam 沒有這個系統的登入狀態），改用一組兩邊
    # 部署設定都要填一樣值的共用密鑰驗證呼叫者身份，比照 meeting-system
    # 既有的 MEETING_INTERNAL_API_KEY 同一套作法。
    pii_internal_api_key: str = os.getenv("PII_INTERNAL_API_KEY", "").strip()


config = SystemConfig()


def verify_internal_api_key(provided: str) -> bool:
    """常數時間比較，避免用一般的 == 比字串被 timing attack 猜出金鑰。
    沒有設定金鑰時一律視為驗證失敗（拒絕所有請求），不是「不驗證」，
    避免忘記設定環境變數時內部 API 意外對任何人開放。"""
    if not config.pii_internal_api_key:
        return False
    return hmac.compare_digest(provided or "", config.pii_internal_api_key)
