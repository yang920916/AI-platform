"""瀏覽器導向路由：/login → 中央 IAM → /auth/callback → 原本要去的頁面。PKCE（S256）+ state 比照 db-overview-system。

助理沒有自己的使用者／角色資料表：能不能用，只看中央 IAM 在登入時回報的 roles 裡有沒有 assistant:user／assistant:admin。
首頁的浮動視窗會把 /widget 放進 iframe；已經登入中央 IAM 時，這條流程會靜默通過（同主機不同 port 的 cookie 共用）。"""

import hashlib
import hmac
import secrets
import time
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .config import ASSISTANT_ROLES, config
from .session_auth import (
    OAUTH_STATE_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    b64url,
    forbidden_page,
    logged_out_page,
    sign_data,
    verify_data,
)

router = APIRouter()

# 只給測試用：把網路換成假的（httpx.MockTransport）。正式環境永遠是 None。
TRANSPORT: httpx.AsyncBaseTransport | None = None

# 登入後只能回到這些頁面（避免被拿來做開放式轉址）。
ALLOWED_NEXT = {"/", "/widget", "/admin"}


def request_hostname(request: Request) -> str:
    host_header = request.headers.get("host", "")
    return host_header.rsplit(":", 1)[0] if ":" in host_header else host_header


def iam_public_origin(request: Request) -> str:
    return f"{request.url.scheme}://{request_hostname(request)}:{config.iam_public_port}"


def own_origin(request: Request) -> str:
    return f"{request.url.scheme}://{request.headers.get('host', '')}"


def oauth_redirect_uri(request: Request) -> str:
    return f"{own_origin(request)}/auth/callback"


@router.get("/login")
def login(request: Request, next: str = "/"):
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = b64url(hashlib.sha256(verifier.encode()).digest())
    state_cookie = sign_data({
        "state": state, "verifier": verifier, "next": next if next in ALLOWED_NEXT else "/",
        "exp": int(time.time()) + 300,
    })
    params = {
        "client_id": config.oauth_client_id,
        "redirect_uri": oauth_redirect_uri(request),
        "response_type": "code",
        "scope": "openid profile roles",
        "state": state,
        "nonce": secrets.token_urlsafe(18),
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    response = RedirectResponse(f"{iam_public_origin(request)}/authorize?{urlencode(params)}", status_code=303)
    response.set_cookie(
        OAUTH_STATE_COOKIE_NAME, state_cookie, max_age=300, httponly=True, secure=config.secure_cookie, samesite="lax",
    )
    return response


@router.get("/auth/callback")
async def auth_callback(request: Request, code: str, state: str):
    stored = verify_data(request.cookies.get(OAUTH_STATE_COOKIE_NAME, ""))
    if not stored or not hmac.compare_digest(stored.get("state", ""), state):
        raise HTTPException(status_code=400, detail="登入交易無效或已過期，請重新登入")

    async with httpx.AsyncClient(timeout=10, transport=TRANSPORT) as client:
        token_response = await client.post(
            f"{config.iam_internal_url}/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": config.oauth_client_id,
                "client_secret": config.oauth_client_secret,
                "redirect_uri": oauth_redirect_uri(request),
                "code": code,
                "code_verifier": stored["verifier"],
            },
        )
        if token_response.status_code != 200:
            raise HTTPException(status_code=401, detail="無法向中央 IAM 換取登入憑證")
        userinfo_response = await client.get(
            f"{config.iam_internal_url}/userinfo",
            headers={"Authorization": f"Bearer {token_response.json()['access_token']}"},
        )
        if userinfo_response.status_code != 200:
            raise HTTPException(status_code=401, detail="無法驗證中央帳號身分")

    profile = userinfo_response.json()
    roles = [role for role in profile.get("roles", []) if role in ASSISTANT_ROLES]
    if not roles:
        return forbidden_page()

    # 每次登入都用這次回來的角色覆寫，本地不存角色。
    session_cookie = sign_data({
        "subject_id": profile.get("sub", ""),
        "username": profile.get("preferred_username", ""),
        "displayName": profile.get("name", ""),
        "roles": roles,
        "exp": int(time.time()) + config.session_hours * 3600,
    })
    response = RedirectResponse(stored.get("next") if stored.get("next") in ALLOWED_NEXT else "/", status_code=303)
    response.set_cookie(
        SESSION_COOKIE_NAME, session_cookie, max_age=config.session_hours * 3600,
        httponly=True, secure=config.secure_cookie, samesite="lax", path="/",
    )
    response.delete_cookie(OAUTH_STATE_COOKIE_NAME)
    return response


@router.get("/portal")
def portal(request: Request):
    """「返回AI 工具間」：導回中央 IAM 的系統總覽頁。"""
    return RedirectResponse(f"{iam_public_origin(request)}/portal", status_code=303)


@router.get("/logout")
def logout(request: Request):
    """導去中央 IAM 的 /logout 真的清掉 IAM session，再導回這裡的 /logged-out。"""
    return_to = f"{own_origin(request)}/logged-out"
    response = RedirectResponse(
        f"{iam_public_origin(request)}/logout?{urlencode({'post_logout_redirect_uri': return_to})}", status_code=303,
    )
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return response


@router.get("/logged-out", response_class=HTMLResponse)
def logged_out():
    return logged_out_page()
