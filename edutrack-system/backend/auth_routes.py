"""瀏覽器導向路由（不是 JSON API）：/login → 中央 IAM → /auth/callback → /。
PKCE（S256）+ state 走 meeting-system/gateway.py、pii-system/backend/
main.py 同一套模式：state/verifier 放進短效、HMAC 簽章過的 cookie，換到
授權碼後用 verifier 跟 central-iam 換 token，再用 access_token 查
/userinfo。因為 central-iam 是 container-network-only（沒有對外開放的
port），token/userinfo 這兩次呼叫都是「伺服器對伺服器」直接打
IAM_INTERNAL_URL；但一開始要送使用者瀏覽器去的 /authorize 網址，
一定要是瀏覽器連得到的「中央 IAM 對外網址」，這裡跟另外兩個系統一樣，
依請求的 Host 標頭 + PLATFORM_IAM_PUBLIC_PORT 動態組出來，不寫死。
"""

import hashlib
import hmac
import secrets
import time
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from backend import iam_sync
from backend.config import config
from backend.database import edutrack_db
from backend.session_auth import (
    OAUTH_STATE_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    b64url,
    forbidden_page,
    logged_out_page,
    sign_data,
    verify_data,
)

router = APIRouter()


def request_hostname(request: Request) -> str:
    """從請求的 Host 標頭取出純主機名稱（去掉 port）。反向代理已經把使用者
    瀏覽器實際打的 Host 原封不動轉過來，可以直接信任這個值。"""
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
async def auth_callback(request: Request, background_tasks: BackgroundTasks, code: str, state: str):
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
    roles = set(profile.get("roles", []))
    if "edutrack:user" not in roles and "edutrack:admin" not in roles:
        # edutrack:admin 本身就該足以放行——管理者權限理應涵蓋一般使用者
        # 能做的事，不該因為忘記額外勾 edutrack:user 就被擋在外面（比照
        # pii-system/meeting-system 的既有教訓）。
        return forbidden_page("您的中央帳號尚未獲得教育訓練時數管理系統的使用權限，請洽 HR 申請。")

    employee_id = str(profile.get("preferred_username", "")).strip().upper()
    session_role = "hr" if "edutrack:admin" in roles else "employee"
    # 公司 VM 上 central-iam 已經有全體員工帳號，EduTrack 自己的員工名冊
    # 卻是從空的開始——第一次登入時若這個工號還沒有資料，直接用 central-iam
    # 這次給的姓名／角色自動建立一筆最基本的紀錄（部門/職稱/年度目標等
    # central-iam 不知道的欄位留白或用預設值），不再擋在「請洽 HR 建檔」，
    # 由 HR 之後在員工管理畫面或 Excel 匯入補齊細節。
    # 中央 IAM 有兩個名字：legal_name 是本名，name 是使用者可自行修改的顯示名稱（多半是綽號）。
    # 名冊的 name 一律放本名（審核人、審核紀錄、信件都用它），顯示名稱存為綽號。
    legal_name = str(profile.get("legal_name") or "").strip()
    display_name = str(profile.get("name") or "").strip()
    iam_email = str(profile.get("email") or "").strip()
    employee = edutrack_db.get_or_create_employee(
        employee_id, legal_name or display_name, session_role,
        nickname=display_name, email=iam_email,
    )
    # 已建檔的員工：只補空白（信箱／占位的姓名／綽號），不覆蓋 HR 已填的資料
    iam_sync.apply_login_identity(employee_id, legal_name, display_name, iam_email)
    if session_role == "hr":
        # HR 登入時順手在背景把全公司缺的信箱補上（10 分鐘內最多一次，失敗只記 log）
        background_tasks.add_task(iam_sync.sync_throttled)
    # 員工名冊自己的 role 欄位是「紀錄用」的角色（HR 可在員工管理畫面調整），
    # 這裡只在跟這次 IAM 判定的角色不一致時才寫回去做同步，不影響本次
    # session 的權限判斷——本次 session 一律用 session_role（IAM 說的算）。
    if employee["role"] != session_role:
        edutrack_db.sync_employee_role(employee_id, session_role)

    session_cookie = sign_data(
        {
            "employeeId": employee_id,
            "role": session_role,
            "exp": int(time.time()) + config.session_hours * 3600,
        }
    )
    response = RedirectResponse("/", status_code=303)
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
    """側邊欄「返回AI 工具間」連結：導回中央 IAM 的系統總覽頁。跟
    /login 一樣，中央 IAM 的主機名稱依這次請求的 Host 動態組出，不寫死，
    換部署環境（本機／內網 IP／正式網域）不用改這裡。"""
    return RedirectResponse(f"{iam_public_origin(request)}/portal", status_code=303)


@router.get("/logout")
def logout(request: Request):
    """比照 meeting-system/gateway.py 的 logout()：不是只清自己的 cookie
    就結束——那樣中央 IAM 的 session 還活著，使用者按登入時會因為
    central-iam 那邊還記得他，直接無感跳過帳密輸入重新登入，看起來就像
    「登出沒有用」。正確做法是導去中央 IAM 自己的 /logout（那裡才真的
    會清掉 iam_session），並帶 post_logout_redirect_uri 導回這裡的
    /logged-out 確認頁；EduTrack 自己的 session cookie 在這個回應裡先清掉。
    """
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
