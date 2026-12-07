"""無狀態、HMAC 簽章的 session cookie：登入當下才依賴中央 IAM，之後每個請求只驗自己簽的 cookie
（NEW_SUBSYSTEM_GUIDE.md §3），比照 db-overview-system／rag-system 的 session_auth.py。

cookie 名稱必須獨一無二：各系統共用同一個主機名稱、只差 port，瀏覽器 cookie 不分 port。"""

import base64
import hashlib
import hmac
import json
import time

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse

from .config import ADMIN_ROLE, ASSISTANT_ROLES, config

SESSION_COOKIE_NAME = "assistant_session"
OAUTH_STATE_COOKIE_NAME = "assistant_oauth_state"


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


def has_assistant_role(user: dict | None) -> bool:
    return bool(user) and bool(set(user.get("roles", [])) & set(ASSISTANT_ROLES))


def is_admin(user: dict | None) -> bool:
    return bool(user) and ADMIN_ROLE in user.get("roles", [])


def require_user(request: Request) -> dict:
    """FastAPI dependency：沒登入 401，登入了但沒有助理的使用角色 403。"""
    user = current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="請先登入")
    if not has_assistant_role(user):
        raise HTTPException(status_code=403, detail="沒有使用工具間助理的權限，請洽管理部")
    return user


# 頁面的 CSP 不允許內嵌 <style>，樣式放在 static/page.css。
_PAGE = """<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}｜工具間助理</title>
<link rel="stylesheet" href="/static/page.css"></head><body><main><div class="brand">{brand}</div><h1>{title}</h1><p>{message}</p>
{buttons}</main></body></html>"""


def forbidden_page(message: str = "沒有使用工具間助理的權限。如需使用，請洽管理部。") -> HTMLResponse:
    buttons = '<a class="button" href="/portal">返回AI 工具間</a><a class="button secondary" href="/login">改用其他帳號登入</a>'
    return HTMLResponse(_PAGE.format(title="權限不足", brand="ACCESS DENIED", message=message, buttons=buttons), status_code=403)


def logged_out_page() -> HTMLResponse:
    return HTMLResponse(_PAGE.format(
        title="已登出", brand="SIGNED OUT", message="工具間助理與示範中央帳號的登入狀態均已一併清除。",
        buttons='<a class="button" href="/login">重新登入</a>',
    ))
