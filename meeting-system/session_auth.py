import base64
import hashlib
import hmac
import json
import os
import time

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse

from public_theme import public_page
from web_layout import icon_svg

# 抽成獨立模組，讓 gateway.py 跟 routes_user.py/routes_admin.py/routes_api.py
# 都能匯入同一套 session/角色判斷邏輯，同時避免 gateway.py 匯入 routes_*.py、
# routes_*.py 又匯回 gateway.py 造成的循環匯入。

GATEWAY_SECRET = os.getenv("MEETING_GATEWAY_SECRET", "dev-only-change-this-gateway-secret")


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def sign_data(payload: dict) -> str:
    encoded = b64url(json.dumps(payload, separators=(",", ":")).encode())
    signature = hmac.new(GATEWAY_SECRET.encode(), encoded.encode(), hashlib.sha256).digest()
    return f"{encoded}.{b64url(signature)}"


def verify_data(value: str):
    try:
        encoded, signature = value.split(".", 1)
        expected = hmac.new(GATEWAY_SECRET.encode(), encoded.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, b64url_decode(signature)):
            return None
        payload = json.loads(b64url_decode(encoded))
        if int(payload.get("exp", 0)) <= int(time.time()):
            return None
        return payload
    except Exception:
        return None


def current_user(request: Request):
    return verify_data(request.cookies.get("meeting_session", ""))


def require_role(request: Request, role: str):
    user = current_user(request)
    if not user or role not in user.get("roles", []):
        return None
    return user


# 跟登入／登出／維護頁用同一套公開頁樣式（public_theme.public_page），這樣深淺色
# 主題才會一起跟著切換，不會在 403 時突然跳出一張固定白底的獨立頁面。
FORBIDDEN_HTML = public_page(
    title="權限不足",
    heading="權限不足",
    icon=icon_svg("ban", size=48),
    body_html="<p>您沒有權限檢視此頁面。</p>",
    actions_html='<div class="actions"><a class="button" href="/">返回首頁</a></div>',
)


def role_forbidden_or_login(request: Request):
    """比照 central-iam 的 admin_forbidden_or_login()：未登入導去 /login，
    已登入但角色不符回 403。呼叫端寫法：
        user = require_role(request, "meeting:admin")
        if not user:
            return role_forbidden_or_login(request)
    """
    if not current_user(request):
        return RedirectResponse("/login", status_code=303)
    return HTMLResponse(FORBIDDEN_HTML, status_code=403)


def attach_identity(request: Request, user: dict) -> None:
    """把已驗證好的登入者身分掛到 request.state，讓 app.py 裡原本讀
    gr.Request.username 的商業邏輯函式（owner_username_from_request 等）
    改讀 request.state.username，不用讓 app.py 反過來匯入這個模組。"""
    request.state.username = user.get("username", "") if user else ""
    request.state.login_session_id = hashlib.sha256(
        request.cookies.get("meeting_session", "").encode("utf-8")
    ).hexdigest() if request.cookies.get("meeting_session") else ""
