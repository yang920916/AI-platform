import base64
import hashlib
import hmac
import json
import time

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse

from .config import config

# 比照 edutrack-system/backend/session_auth.py 的 sign_data/verify_data
# 模式：無狀態、HMAC 簽章的 cookie，登入當下才依賴 central-iam，之後每個
# 請求只驗自己簽的 cookie（NEW_SUBSYSTEM_GUIDE.md §3）。

SESSION_COOKIE_NAME = "rag_system_session"
OAUTH_STATE_COOKIE_NAME = "rag_system_oauth_state"


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def sign_data(payload: dict) -> str:
    encoded = b64url(json.dumps(payload, separators=(",", ":")).encode())
    signature = hmac.new(
        config.gateway_secret.encode(), encoded.encode(), hashlib.sha256
    ).digest()
    return f"{encoded}.{b64url(signature)}"


def verify_data(value: str) -> dict | None:
    if not value:
        return None
    try:
        encoded, signature = value.split(".", 1)
        expected = hmac.new(
            config.gateway_secret.encode(), encoded.encode(), hashlib.sha256
        ).digest()
        if not hmac.compare_digest(expected, b64url_decode(signature)):
            return None
        payload = json.loads(b64url_decode(encoded))
        if int(payload.get("exp", 0)) <= int(time.time()):
            return None
        return payload
    except Exception:
        return None


def current_user(request: Request) -> dict | None:
    return verify_data(request.cookies.get(SESSION_COOKIE_NAME, ""))


def require_any_role(*roles: str):
    """FastAPI dependency 工廠：`/v1/admin/*`、`/admin` 頁面都靠這個確認
    目前登入者的 session 裡帶了 roles 清單中的任一個角色，沒登入或角色都
    不符一律 401——比照 edutrack-system 的 get_current_user()/require_hr()，
    但這裡刻意做成可傳入多個角色的版本：Phase 2b Slice 1 讀取類功能
    rag:user／rag:admin 都能用，Slice 2 加寫入功能時才需要只認 rag:admin
    的版本，屆時直接對同一個 dependency 傳不同的 roles 即可，不用新增
    另一個函式。"""

    def _dependency(request: Request) -> dict:
        user = current_user(request)
        if not user or not (set(user.get("roles", [])) & set(roles)):
            raise HTTPException(status_code=401, detail="請先登入且需具備對應角色")
        return user

    return _dependency


FORBIDDEN_HTML = """
<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><title>權限不足｜RAG 知識檢索子系統</title>
<style>body{{font-family:system-ui;background:#f5f5f5;color:#171717}}main{{max-width:480px;margin:12vh auto;background:white;padding:36px;border-radius:14px;border:1px solid #e4e4e4}}
a.button{{display:inline-block;background:#da3701;color:white;padding:11px 20px;border-radius:8px;text-decoration:none;margin-top:16px}}</style>
</head><body><main><h1>權限不足</h1><p>{message}</p>
<a class="button" href="/login">重新登入</a></main></body></html>
"""


def forbidden_page(message: str = "您的中央帳號尚未獲得 RAG 知識檢索子系統的使用權限，請洽管理者申請。") -> HTMLResponse:
    return HTMLResponse(FORBIDDEN_HTML.format(message=message), status_code=403)


# 登出確認頁比照 central-iam/iam/templates_common.py 的 account_page()／
# edutrack-system 的 LOGGED_OUT_HTML 深色卡片風格，維持中央平台的視覺語言。
LOGGED_OUT_HTML = """
<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>已登出｜RAG 知識檢索子系統</title>
<style>
*{box-sizing:border-box} body{font-family:Inter,system-ui,-apple-system,sans-serif;background:#12163f;background-image:radial-gradient(circle at 15% 12%,rgba(235,103,14,.16) 0%,transparent 45%),radial-gradient(circle at 85% 88%,rgba(255,255,255,.05) 0%,transparent 50%);background-attachment:fixed;color:#ffffff;margin:0;min-height:100vh}
main{position:relative;z-index:1;max-width:480px;margin:14vh auto;background:rgba(42,53,130,.4);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);padding:40px;border:1px solid rgba(255,255,255,.14);border-radius:24px;box-shadow:0 24px 70px rgba(0,0,0,.5);text-align:center}
.brand{font-size:13px;letter-spacing:.12em;color:#eb670e;font-weight:800;text-transform:uppercase;margin-bottom:18px}
h1{color:#ffffff;margin:0 0 14px;font-size:28px}
p{color:#9fa4d1;line-height:1.7;margin:0 0 28px}
.actions{display:flex;flex-direction:column;gap:12px}
.button{display:block;width:100%;padding:14px;border:0;border-radius:12px;background:linear-gradient(135deg,#eb670e,#b8500b);color:white;font-size:16px;font-weight:750;text-align:center;text-decoration:none;cursor:pointer;box-shadow:0 10px 26px rgba(235,103,14,.35)}
.button.secondary{background:rgba(255,255,255,.04);color:#eb670e;border:1px solid rgba(235,103,14,.4);box-shadow:none}
</style></head><body><main>
<div class="brand">SIGNED OUT</div>
<h1>已完成登出</h1>
<p>RAG 知識檢索子系統與示範中央帳號的登入狀態均已一併清除，現在可以改用其他帳號重新登入。</p>
<div class="actions">
<a class="button" href="/login">重新登入</a>
</div>
</main></body></html>
"""


def logged_out_page() -> HTMLResponse:
    return HTMLResponse(LOGGED_OUT_HTML)
