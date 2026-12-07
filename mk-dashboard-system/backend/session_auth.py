import base64
import hashlib
import hmac
import json
import time

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse

from .config import config

# 無狀態、HMAC 簽章的 cookie：登入當下才依賴 central-iam，之後每個請求只驗
# 自己簽的 cookie（NEW_SUBSYSTEM_GUIDE.md §3），比照 db-overview-system／rag-system。
# 因此中央 IAM 調整某人的角色後，要等對方重新登入（或 session 到期）才會生效。

SESSION_COOKIE_NAME = "mk_dashboard_session"
OAUTH_STATE_COOKIE_NAME = "mk_dashboard_oauth_state"


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def sign_data(payload: dict) -> str:
    encoded = b64url(json.dumps(payload, separators=(",", ":")).encode())
    signature = hmac.new(config.gateway_secret.encode(), encoded.encode(), hashlib.sha256).digest()
    return f"{encoded}.{b64url(signature)}"


def verify_data(value: str) -> dict | None:
    if not value:
        return None
    try:
        encoded, signature = value.split(".", 1)
        expected = hmac.new(config.gateway_secret.encode(), encoded.encode(), hashlib.sha256).digest()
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


def has_access(user: dict | None) -> bool:
    return bool(user) and bool(set(user.get("roles", [])) & set(config.allowed_roles))


def is_admin(user: dict | None) -> bool:
    return bool(user) and config.admin_role in user.get("roles", [])


def require_user(request: Request) -> dict:
    """FastAPI dependency：沒登入 401，登入了但沒有 MK_Dashboard 角色 403。"""
    user = current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="請先登入")
    if not has_access(user):
        raise HTTPException(status_code=403, detail="您的帳號尚未取得 MK_Dashboard 的使用權限")
    return user


def require_admin(request: Request) -> dict:
    user = require_user(request)
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="只有主管（MK_Dashboard:admin）可以執行這個操作")
    return user


# 頁面的 CSP 不允許內嵌 <script>，樣式放在 static/css/page.css。
FORBIDDEN_HTML = """<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>權限不足｜MK_Dashboard</title>
<link rel="stylesheet" href="/static/css/page.css"></head><body><main><div class="brand">ACCESS DENIED</div><h1>權限不足</h1><p>{message}</p>
<a class="button" href="/portal">返回AI 工具間</a><a class="button secondary" href="/login">改用其他帳號登入</a>
</main></body></html>"""

LOGGED_OUT_HTML = """<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>已登出｜MK_Dashboard</title>
<link rel="stylesheet" href="/static/css/page.css"></head><body><main><div class="brand">SIGNED OUT</div><h1>已完成登出</h1>
<p>MK_Dashboard 與示範中央帳號的登入狀態均已一併清除，現在可以改用其他帳號重新登入。</p>
<a class="button" href="/login">重新登入</a></main></body></html>"""


def forbidden_page(message: str = "您的中央帳號尚未獲得 MK_Dashboard 的使用權限，請洽管理者申請。") -> HTMLResponse:
    return HTMLResponse(FORBIDDEN_HTML.format(message=message), status_code=403)


def logged_out_page() -> HTMLResponse:
    return HTMLResponse(LOGGED_OUT_HTML)
