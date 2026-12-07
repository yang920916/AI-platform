import base64
import hashlib
import hmac
import html
import json
import time
from urllib.parse import urlparse

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse
from starlette.staticfiles import StaticFiles

from .config import config
from .database import verify_key

# 無狀態、HMAC 簽章的 cookie：登入當下才依賴 central-iam，之後每個請求只驗
# 自己簽的 cookie（NEW_SUBSYSTEM_GUIDE.md §3），比照 db-overview-system/backend/session_auth.py。
#
# cookie 名稱必須獨一無二：各系統共用同一個主機名稱、只用 port 區分，瀏覽器 cookie
# 不分 port，名稱撞到就會互相覆蓋。中央登出（central-iam routes/oauth.py 的 logout）
# 也靠這個名稱一併清掉。

SESSION_COOKIE_NAME = "compute_center_session"
OAUTH_STATE_COOKIE_NAME = "compute_center_oauth_state"

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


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


def is_admin(user: dict | None) -> bool:
    return bool(user) and config.admin_role in user.get("roles", [])


def enforce_same_origin(request: Request) -> None:
    """用 cookie 驗身分的「寫入類」請求，來源必須是這個網站自己。

    各系統共用同一個主機名稱（只差 port），SameSite=Lax 擋不住同主機其他 port
    的頁面送來的請求，所以另外比對 Origin 與 Host。沒有 Origin 標頭（非瀏覽器
    的呼叫端）不受影響。"""
    if request.method in _SAFE_METHODS:
        return
    origin = request.headers.get("origin")
    if origin and urlparse(origin).netloc != request.headers.get("host", ""):
        raise HTTPException(status_code=403, detail="跨來源請求已被拒絕")


def require_admin(request: Request) -> dict:
    """FastAPI dependency：沒登入 401，登入了但不是 compute:admin 403。"""
    user = current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="請先登入")
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="只有運算中心管理者可以使用此功能")
    enforce_same_origin(request)
    return user


def verify_admin_or_api_key(request: Request):
    """管理者 session（瀏覽器）或有效的 API Key（Authorization: Bearer）擇一。"""
    user = current_user(request)
    if is_admin(user):
        enforce_same_origin(request)
        return user
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        key_info = verify_key(auth_header.split(" ", 1)[1])
        if key_info:
            return key_info
    raise HTTPException(
        status_code=401,
        detail="身份驗證失敗：請帶入有效的 API Key (Bearer Token) 或以運算中心管理者身分登入",
    )


class ProtectedStaticFiles(StaticFiles):
    """靜態檔（前端程式、樣式）也要有管理者 session 才給，沒有就 401。"""

    async def get_response(self, path: str, scope):
        if not is_admin(current_user(Request(scope))):
            raise HTTPException(status_code=401, detail="請先登入")
        return await super().get_response(path, scope)


# 這幾頁在登入之前就要能顯示（靜態檔需要 session，所以樣式內嵌）。
_PAGE_HTML = """<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}｜運算中心</title>
<style>
body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#0b0e30;color:#e8eaf6;
font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans TC",sans-serif}}
main{{max-width:460px;margin:24px;padding:36px;border:1px solid rgba(255,255,255,.14);border-radius:18px;
background:rgba(255,255,255,.05)}}
.brand{{color:#f0b86e;font-size:11px;font-weight:800;letter-spacing:.12em}}
h1{{margin:6px 0 12px;font-size:26px}} p{{line-height:1.7;color:#c4c8e4}}
a.button{{display:inline-block;margin:8px 8px 0 0;padding:10px 18px;border-radius:10px;background:#eb670e;
color:#fff;text-decoration:none;font-weight:700}}
a.button.secondary{{background:transparent;border:1px solid rgba(255,255,255,.3)}}
</style></head><body><main><div class="brand">{brand}</div><h1>{title}</h1><p>{message}</p>{buttons}</main></body></html>"""

def _button(href: str, label: str, secondary: bool = False) -> str:
    css = "button secondary" if secondary else "button"
    return f'<a class="{css}" href="{href}">{label}</a>'


def _page(brand: str, title: str, message: str, buttons: str, status_code: int) -> HTMLResponse:
    body = _PAGE_HTML.format(
        brand=brand, title=html.escape(title), message=html.escape(message), buttons=buttons
    )
    return HTMLResponse(body, status_code=status_code, headers={"Cache-Control": "no-store"})


def forbidden_page(message: str = "運算中心只開放給被授權的管理者。如需使用，請洽管理部。") -> HTMLResponse:
    return _page(
        "ACCESS DENIED", "權限不足", message,
        _button("/portal", "返回AI 工具間") + _button("/login", "改用其他帳號登入", secondary=True), 403,
    )


def error_page(message: str, status_code: int = 400) -> HTMLResponse:
    return _page(
        "SIGN-IN ERROR", "無法登入", message,
        _button("/login", "重新登入") + _button("/portal", "返回AI 工具間", secondary=True), status_code,
    )


def logged_out_page() -> HTMLResponse:
    return _page(
        "SIGNED OUT", "已完成登出",
        "運算中心與示範中央帳號的登入狀態均已一併清除，現在可以改用其他帳號重新登入。",
        _button("/login", "重新登入"), 200,
    )
