import base64
import hashlib
import hmac
import json
import time

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse

from backend.config import config

# 比照 meeting-system/session_auth.py 的 sign_data/verify_data 模式：
# 無狀態、HMAC 簽章的 cookie，不用另外接資料庫存 session 列——這個子系統
# 的登入狀態全部塞在 cookie 裡（employeeId/role/exp），跟 pii-system
# 用 JWT + PostgreSQL session 表的作法是兩種等價選擇，這裡選跟 meeting-system
# 一樣的簡單版本，因為 edutrack 不需要「單一裝置登入」那類跨系統踢人機制。

SESSION_COOKIE_NAME = "edutrack_session"
OAUTH_STATE_COOKIE_NAME = "edutrack_oauth_state"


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


def get_current_user(request: Request) -> dict:
    """FastAPI dependency：`/api/*` 路由一律靠這個取得目前登入者
    `{employeeId, role, exp}`，沒登入或 cookie 失效一律回 401。"""
    user = current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="請先登入")
    return user


def require_hr(request: Request) -> dict:
    """HR-only 路由用的 dependency：非 hr 角色回 403。"""
    user = get_current_user(request)
    if user.get("role") != "hr":
        raise HTTPException(status_code=403, detail="此功能僅限 HR 使用")
    return user


FORBIDDEN_HTML = """
<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><title>權限不足｜教育訓練時數管理系統</title>
<style>body{{font-family:system-ui;background:#f5f5f5;color:#171717}}main{{max-width:480px;margin:12vh auto;background:white;padding:36px;border-radius:14px;border:1px solid #e4e4e4}}
a.button{{display:inline-block;background:#da3701;color:white;padding:11px 20px;border-radius:8px;text-decoration:none;margin-top:16px}}</style>
</head><body><main><h1>權限不足</h1><p>{message}</p>
<a class="button" href="/">返回首頁</a></main></body></html>
"""


def forbidden_page(message: str = "您沒有權限存取此系統，請洽 HR 確認帳號權限。") -> HTMLResponse:
    return HTMLResponse(FORBIDDEN_HTML.format(message=message), status_code=403)


# 登出確認頁刻意比照 central-iam/iam/templates_common.py 的 account_page()
# 深色卡片風格（同一套色票／模糊玻璃卡片／橘色漸層按鈕），而不是沿用
# EduTrack 自己橘色系＋工廠照片的登入頁視覺——這個畫面是「剛從中央 IAM
# 登出流程繞回來」的當下，維持中央平台的視覺語言，使用者才看得出來剛剛
# 真的是跟中央帳號一起登出，不是只有這個系統自己登出。
LOGGED_OUT_HTML = """
<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>已登出｜教育訓練時數管理系統</title>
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
<p>教育訓練時數管理系統與示範中央帳號的登入狀態均已一併清除，現在可以改用其他帳號重新登入。</p>
<div class="actions">
<a class="button" href="/login">重新登入</a>
</div>
</main></body></html>
"""


def logged_out_page() -> HTMLResponse:
    return HTMLResponse(LOGGED_OUT_HTML)
