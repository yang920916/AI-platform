"""瀏覽器導向路由（不是 JSON API）：/login → 中央 IAM → /auth/callback → /admin。
PKCE（S256）+ state 比照 edutrack-system/backend/auth_routes.py／
meeting-system/gateway.py 同一套模式：state/verifier 放進短效、HMAC 簽章過
的 cookie，換到授權碼後用 verifier 跟 central-iam 換 token，再用
access_token 查 /userinfo。因為 central-iam 是 container-network-only
（沒有對外開放的 port），token/userinfo 這兩次呼叫都是「伺服器對伺服器」
直接打 IAM_INTERNAL_URL；但一開始要送使用者瀏覽器去的 /authorize 網址，
一定要是瀏覽器連得到的「中央 IAM 對外網址」，依請求的 Host 標頭 +
PLATFORM_IAM_PUBLIC_PORT 動態組出來，不寫死。

rag-system 沒有自己的員工/使用者資料表（比照 NEW_SUBSYSTEM_GUIDE.md §4：
使用者身分完全交給 central-iam），session 直接存 central-iam 這次登入
回傳的 username／roles，不像 edutrack-system 那樣需要 get_or_create_employee()
做本地紀錄對應。
"""

import hashlib
import hmac
import secrets
import time
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .config import config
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

RAG_ROLES = {"rag:user", "rag:admin"}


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
def login(request: Request):
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = b64url(hashlib.sha256(verifier.encode()).digest())
    state_cookie = sign_data(
        {"state": state, "verifier": verifier, "exp": int(time.time()) + 300}
    )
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
    response = RedirectResponse(
        f"{iam_public_origin(request)}/authorize?{urlencode(params)}", status_code=303
    )
    response.set_cookie(
        OAUTH_STATE_COOKIE_NAME,
        state_cookie,
        max_age=300,
        httponly=True,
        secure=config.secure_cookie,
        samesite="lax",
    )
    return response


@router.get("/auth/callback")
async def auth_callback(request: Request, code: str, state: str):
    stored = verify_data(request.cookies.get(OAUTH_STATE_COOKIE_NAME, ""))
    if not stored or not hmac.compare_digest(stored.get("state", ""), state):
        raise HTTPException(status_code=400, detail="登入交易無效或已過期，請重新登入")

    async with httpx.AsyncClient(timeout=10) as client:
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
        access_token = token_response.json()["access_token"]

        userinfo_response = await client.get(
            f"{config.iam_internal_url}/userinfo",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if userinfo_response.status_code != 200:
            raise HTTPException(status_code=401, detail="無法驗證中央帳號身分")

    profile = userinfo_response.json()
    roles = [r for r in profile.get("roles", []) if r in RAG_ROLES]
    if not roles:
        return forbidden_page()

    session_cookie = sign_data(
        {
            "subject_id": profile.get("sub", ""),
            "username": profile.get("preferred_username", ""),
            "displayName": profile.get("name", ""),
            "department": profile.get("department"),
            # 部門鏈（根→葉），登入當下的快照；舊版 central-iam 沒有時為空，
            # permissions.department_chain() 會退回只有 department 自己。
            "department_path": profile.get("department_path") or [],
            "roles": roles,
            "exp": int(time.time()) + config.session_hours * 3600,
        }
    )
    response = RedirectResponse("/admin", status_code=303)
    response.set_cookie(
        SESSION_COOKIE_NAME,
        session_cookie,
        max_age=config.session_hours * 3600,
        httponly=True,
        secure=config.secure_cookie,
        samesite="lax",
        path="/",
    )
    response.delete_cookie(OAUTH_STATE_COOKIE_NAME)
    return response


@router.get("/portal")
def portal(request: Request):
    """側邊欄「返回AI 工具間」連結：導回中央 IAM 的系統總覽頁，比照
    edutrack-system/backend/auth_routes.py 同名 route。"""
    return RedirectResponse(f"{iam_public_origin(request)}/portal", status_code=303)


@router.get("/logout")
def logout(request: Request):
    """導去中央 IAM 自己的 /logout（真的清掉 iam_session），並帶
    post_logout_redirect_uri 導回這裡的 /logged-out 確認頁；比照
    edutrack-system/backend/auth_routes.py 同名 route 的理由——只清自己的
    cookie，中央 IAM 的 session 還活著的話，使用者按登入會無感跳過帳密
    輸入，看起來像「登出沒有用」。"""
    return_to = f"{own_origin(request)}/logged-out"
    response = RedirectResponse(
        f"{iam_public_origin(request)}/logout?{urlencode({'post_logout_redirect_uri': return_to})}",
        status_code=303,
    )
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return response


@router.get("/logged-out", response_class=HTMLResponse)
def logged_out():
    return logged_out_page()
