import hashlib
import hmac
import os
import secrets
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from maintenance import MAINTENANCE_HTML, is_maintenance_mode
from public_theme import current_theme, public_page
from session_auth import b64url, current_user, sign_data, verify_data
from theme_sync import fetch_user_theme
from web_layout import icon_svg
import app as meeting_admin_app  # noqa: F401  保留給測試/工具當作 app 模組的參照
import routes_admin
import routes_api
import routes_user


IAM_PUBLIC_URL = os.getenv("IAM_PUBLIC_URL", "http://127.0.0.1:8000").rstrip("/")
IAM_INTERNAL_URL = os.getenv("IAM_INTERNAL_URL", IAM_PUBLIC_URL).rstrip("/")
CLIENT_ID = os.getenv("IAM_CLIENT_ID", "meeting-system")
CLIENT_SECRET = os.getenv("IAM_CLIENT_SECRET", "meeting-client-dev-secret")
COOKIE_SECURE = os.getenv("MEETING_COOKIE_SECURE", "false").lower() == "true"
# 中央 IAM 的 port 是固定的（依部署設定），但主機名稱要看使用者這次是打
# app-server 還是 IP 進來這個會議系統，跳轉去中央 IAM、以及事後中央 IAM
# 把使用者導回來時，都要用同一個網址，Session Cookie 才不會因為網址換了
# 一次就對不上、被迫重新登入。原本的 CALLBACK_URL／MEETING_PUBLIC_URL 這兩
# 個寫死環境變數不再使用；IAM_PUBLIC_URL 也不再直接組給瀏覽器看的網址，只
# 留著給上面 IAM_INTERNAL_URL 沒設定時當備援預設值。
IAM_PUBLIC_PORT = os.getenv("PLATFORM_IAM_PUBLIC_PORT", "8000")


def request_hostname(request: Request) -> str:
    """從請求的 Host 標頭取出純主機名稱（去掉 port）。Nginx 已經把使用者
    瀏覽器實際打的 Host 原封不動轉過來，可以直接信任這個值。"""
    host_header = request.headers.get("host", "")
    return host_header.rsplit(":", 1)[0] if ":" in host_header else host_header


def iam_public_url(request: Request) -> str:
    return f"{request.url.scheme}://{request_hostname(request)}:{IAM_PUBLIC_PORT}"


def own_public_url(request: Request) -> str:
    return f"{request.url.scheme}://{request.headers.get('host', '')}"


def callback_url(request: Request) -> str:
    return f"{own_public_url(request)}/auth/callback"
SESSION_TTL = int(os.getenv("MEETING_SESSION_TTL_SECONDS", "3600"))
ALLOWED_NEXT = {"/", "/meeting/user/", "/meeting/admin/"}


class SessionMarkerUnavailable(Exception):
    """中央 IAM 的 /api/session-marker 查不到結果（網路異常、逾時、回應
    非 200）——刻意跟「查得到、但目前沒有有效登入」（回傳 None）分開，
    呼叫端才能區分「真的被踢了」跟「這次剛好問不到、之後再問就好」，
    避免中央 IAM 短暫不穩就誤把所有人踢出會議系統。"""


async def fetch_session_marker(user_id: str) -> str | None:
    """問中央 IAM「這個帳號目前唯一有效的登入是哪一次」（見 central-iam
    app.py 的 /api/session-marker 說明）。查不到就丟 SessionMarkerUnavailable，
    不要靜靜回傳 None——那樣會跟「中央那邊真的沒有有效登入」搞混。"""
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            response = await client.post(
                f"{IAM_INTERNAL_URL}/api/session-marker",
                data={"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "user_id": user_id},
            )
    except httpx.HTTPError as exc:
        raise SessionMarkerUnavailable(str(exc)) from exc
    if response.status_code != 200:
        raise SessionMarkerUnavailable(f"status {response.status_code}")
    return response.json().get("marker")


gateway = FastAPI(title="Meeting System IAM Gateway", version="0.1.0")

# 維護模式只擋一般使用者的功能頁面／API，不擋管理後台（/meeting/admin，本來
# 就有自己的角色檢查）、靜態檔案，以及登入／登出整套流程——不然開了維護
# 模式之後，連管理者自己都沒辦法登入進來解除維護模式。
MAINTENANCE_EXEMPT_PATHS = {
    "/", "/login", "/auth/callback", "/logout", "/logged-out", "/switch", "/home", "/health",
    "/session-check", "/kicked",
}
MAINTENANCE_EXEMPT_PREFIXES = ("/meeting/admin", "/meeting/static")


@gateway.middleware("http")
async def maintenance_gate(request: Request, call_next):
    path = request.url.path
    if path in MAINTENANCE_EXEMPT_PATHS or path.startswith(MAINTENANCE_EXEMPT_PREFIXES):
        return await call_next(request)
    user = current_user(request)
    if user and "meeting:admin" in user.get("roles", []):
        return await call_next(request)
    if await is_maintenance_mode(IAM_INTERNAL_URL, CLIENT_ID):
        return HTMLResponse(MAINTENANCE_HTML, status_code=503)
    return await call_next(request)


# 只有 /session-check 會實際比對 session_marker 這件事，本身就是個漏洞：
# 那支端點只有瀏覽器端 JS 每 20 秒輪詢才會打，只要不執行那段 JS（直接用
# curl/API 呼叫、關掉 JS、背景分頁），被頂替掉的裝置那把 cookie 在到期前
# 都還是完全有效、可以正常打任何 API。這裡改成用 middleware 擋在所有受
# 保護路由前面，才是真的「被踢出」，不是只有網頁畫面上看起來被踢出。
#
# 沒有為此另外接資料庫（會議系統本來就刻意設計成無狀態 cookie），改用
# 一個簡單的行程內快取，跟前端輪詢用同一個 20 秒節流窗——每個 session 最多
# 20 秒才真的呼叫一次中央 IAM 確認，其餘請求沿用快取結果，不會讓中央 IAM
# 的延遲/負載直接綁進每一次點擊。行程重啟會讓快取歸零，最差情況只是重啟後
# 的下一個 20 秒窗格外多驗一次，不影響正確性。
MARKER_CHECK_INTERVAL_SECONDS = 20
_marker_check_cache: dict[str, tuple[float, bool]] = {}


async def _is_kicked(user: dict) -> bool:
    sid = user.get("sid", "")
    if not sid:
        return False
    now = time.monotonic()
    cached = _marker_check_cache.get(sid)
    if cached and now - cached[0] < MARKER_CHECK_INTERVAL_SECONDS:
        return cached[1]
    try:
        current_marker = await fetch_session_marker(user["sub"])
    except SessionMarkerUnavailable:
        # 查不到中央 IAM 的結果時寧可沿用舊快取（查不到就不算被踢，
        # 避免中央 IAM 短暫不穩就把所有人擋在外面），沒有舊快取就當作
        # 沒被踢，下一輪節流窗再重新確認。
        return cached[1] if cached else False
    kicked = current_marker != user.get("session_marker")
    _marker_check_cache[sid] = (now, kicked)
    return kicked


SINGLE_DEVICE_EXEMPT_PATHS = {
    "/", "/login", "/auth/callback", "/logout", "/logged-out", "/switch", "/home", "/health",
    "/session-check", "/kicked",
}
SINGLE_DEVICE_EXEMPT_PREFIXES = ("/meeting/static",)


@gateway.middleware("http")
async def single_device_gate(request: Request, call_next):
    path = request.url.path
    if path in SINGLE_DEVICE_EXEMPT_PATHS or path.startswith(SINGLE_DEVICE_EXEMPT_PREFIXES):
        return await call_next(request)
    user = current_user(request)
    if user and await _is_kicked(user):
        return RedirectResponse("/kicked", status_code=303)
    return await call_next(request)


# 淺色／深色外觀跟著使用者在中央平台的個人設定走（見 theme_sync.py）。這裡在請求
# 一進來就查一次（短時間內有快取），放進 current_theme 讓 dashboard_page()／
# public_page() 輸出 HTML 時直接帶上，各個路由不必個別處理。查不到時 current_theme
# 維持 None，頁面退回瀏覽器本機快取，不影響頁面能不能開。
THEME_EXEMPT_PATHS = {"/health", "/favicon.ico"}
THEME_EXEMPT_PREFIXES = ("/meeting/static", "/meeting/api")


async def user_theme_for(user: dict | None, fresh: bool = False) -> str | None:
    if not user or not user.get("sub"):
        return None
    return await fetch_user_theme(IAM_INTERNAL_URL, CLIENT_ID, CLIENT_SECRET, user["sub"], use_cache=not fresh)


@gateway.middleware("http")
async def theme_context(request: Request, call_next):
    path = request.url.path
    if path not in THEME_EXEMPT_PATHS and not path.startswith(THEME_EXEMPT_PREFIXES):
        current_theme.set(await user_theme_for(current_user(request)))
    return await call_next(request)


@gateway.get("/", response_class=HTMLResponse)
def portal(request: Request):
    user = current_user(request)
    if not user:
        return public_page(
            title="AI 會議智慧整理",
            heading="AI 會議智慧整理",
            body_html="<p>請使用公司中央帳號登入。</p>",
            actions_html='<div class="actions"><a class="button" href="/login">中央登入</a></div>',
        )
    roles = set(user.get("roles", []))
    destination = "/meeting/admin/" if "meeting:admin" in roles else "/meeting/user/"
    return RedirectResponse(destination, status_code=303)


@gateway.get("/login")
def login(request: Request, next: str = "/"):
    if next not in ALLOWED_NEXT:
        next = "/"
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = b64url(hashlib.sha256(verifier.encode()).digest())
    state_cookie = sign_data(
        {"state": state, "verifier": verifier, "next": next, "exp": int(time.time()) + 300}
    )
    params = {
        "client_id": CLIENT_ID,
        "redirect_uri": callback_url(request),
        "response_type": "code",
        "scope": "openid profile roles",
        "state": state,
        "nonce": secrets.token_urlsafe(18),
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    response = RedirectResponse(f"{iam_public_url(request)}/authorize?{urlencode(params)}", status_code=303)
    response.set_cookie(
        "meeting_oauth_state",
        state_cookie,
        max_age=300,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
    )
    return response


@gateway.get("/switch")
def switch_from_another_system():
    """Discard a stale local session and re-sync identity from central IAM."""
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie("meeting_session", path="/")
    response.delete_cookie("meeting_oauth_state", path="/")
    return response


@gateway.get("/session-check")
async def session_check(request: Request):
    """給前端（web_layout.py 的 SESSION_WATCH_SCRIPT）輪詢用：這個裝置在
    會議系統的登入，是不是還跟中央 IAM 目前唯一有效的登入對得起來。查不到
    中央那邊的結果（網路異常）時寧可回 kicked:false，之後下一輪再問，不要
    因為一次查詢失敗就把所有人都當作被踢出。"""
    user = current_user(request)
    if not user:
        return {"kicked": False}
    # theme 是順便帶給前端的（見 web_layout.py 的 SESSION_WATCH_SCRIPT）：使用者在
    # 中央平台換了外觀，已開著的會議系統分頁下一次輪詢時就會跟著換。None 代表不確定，
    # 前端不會動它。
    theme = await user_theme_for(user, fresh=True)
    try:
        current_marker = await fetch_session_marker(user["sub"])
    except SessionMarkerUnavailable:
        return {"kicked": False, "theme": theme}
    kicked = current_marker != user.get("session_marker")
    return {"kicked": kicked, "theme": theme}


@gateway.get("/kicked", response_class=HTMLResponse)
def kicked(request: Request):
    """/session-check 偵測到被其他裝置頂替登入時的導向頁——先把本地
    session 清掉（跟 /switch 一樣），再用明確文字說明原因，而不是讓使用者
    看到含糊的「請重新登入」。"""
    user = current_user(request)
    if user:
        meeting_admin_app.clear_user_status(user.get("username", ""))
    response = HTMLResponse(public_page(
        title="已在其他裝置登入",
        heading="已在其他裝置登入",
        icon=icon_svg("alert", size=48),
        body_html='<div class="notice">您的帳號已在其他裝置登入，這個裝置的會議系統登入已失效。同一帳號同時只能在一個裝置上維持登入狀態。</div>',
        actions_html='<div class="actions"><a class="button" href="/login">重新登入</a></div>',
    ))
    response.delete_cookie("meeting_session", path="/")
    return response


@gateway.get("/home")
def central_home(request: Request):
    return RedirectResponse(f"{iam_public_url(request)}/portal", status_code=303)


@gateway.get("/auth/callback")
async def callback(request: Request, code: str, state: str):
    stored = verify_data(request.cookies.get("meeting_oauth_state", ""))
    if not stored or not hmac.compare_digest(stored.get("state", ""), state):
        raise HTTPException(status_code=400, detail="Invalid OAuth state")
    async with httpx.AsyncClient(timeout=10) as client:
        token_response = await client.post(
            f"{IAM_INTERNAL_URL}/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
                "redirect_uri": callback_url(request),
                "code": code,
                "code_verifier": stored["verifier"],
            },
        )
        if token_response.status_code != 200:
            raise HTTPException(status_code=401, detail="Token exchange failed")
        access_token = token_response.json()["access_token"]
        user_response = await client.get(
            f"{IAM_INTERNAL_URL}/userinfo",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if user_response.status_code != 200:
            raise HTTPException(status_code=401, detail="User verification failed")
    user = user_response.json()
    # meeting:admin 本身就該足以放行，理由跟 pii-system 那邊一樣：
    # 管理者權限理應涵蓋一般使用者能做的事，不該因為忘記額外勾
    # meeting:user 就被擋在外面。
    if "meeting:user" not in user.get("roles", []) and "meeting:admin" not in user.get("roles", []):
        raise HTTPException(status_code=403, detail="No meeting system access")
    # 把「這次登入對應的中央 session 識別碼」一起存進本地 session，之後
    # /session-check 靠這個值定期跟中央核對是否還算數（見 SINGLE_DEVICE_
    # LOGIN 的說明）。這裡如果查不到（中央那邊剛好異常），寧可讓整個登入
    # 失敗、使用者重試，也不要帶著查不到的識別碼繼續——不然之後 /session-
    # check 沒東西可比對，形同這個裝置永遠不會被判定為被踢出。
    try:
        session_marker = await fetch_session_marker(user["sub"])
    except SessionMarkerUnavailable as exc:
        raise HTTPException(status_code=503, detail="無法確認中央登入狀態，請稍後再試") from exc
    session = sign_data(
        {
            "sid": secrets.token_urlsafe(24),
            "sub": user["sub"],
            "username": user["preferred_username"],
            "name": user["name"],
            "legal_name": user.get("legal_name") or user["name"],
            "department": user.get("department"),
            "roles": user["roles"],
            "session_marker": session_marker,
            "exp": int(time.time()) + SESSION_TTL,
        }
    )
    response = RedirectResponse(stored.get("next", "/"), status_code=303)
    response.set_cookie(
        "meeting_session",
        session,
        max_age=SESSION_TTL,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
    )
    response.delete_cookie("meeting_oauth_state")
    return response


@gateway.get("/logout")
def logout(request: Request):
    # 清除 cookie 只影響「回應」的 Set-Cookie 標頭，不影響這次請求本身還讀不讀
    # 得到——所以要在建立回應之前，先把目前登入者是誰讀出來，才能清掉他自己
    # 的暫存工作狀態。
    user = current_user(request)
    if user:
        meeting_admin_app.clear_user_status(user.get("username", ""))
    return_to = f"{own_public_url(request)}/logged-out"
    response = RedirectResponse(
        f"{iam_public_url(request)}/logout?{urlencode({'post_logout_redirect_uri': return_to})}",
        status_code=303,
    )
    response.delete_cookie("meeting_session")
    return response


@gateway.get("/logged-out", response_class=HTMLResponse)
def logged_out():
    return public_page(
        title="已完成登出",
        heading="已完成登出",
        icon=icon_svg("check-circle", size=48),
        body_html="<p>會議系統與中央帳號的登入狀態均已清除，現在可以改用另一個帳號登入。</p>",
        actions_html=(
            '<div class="actions">'
            '<a class="button" href="/login">使用其他帳號登入</a>'
            f'<a class="button secondary" href="/home">{icon_svg("home", size=18)} 返回主頁</a>'
            '</div>'
        ),
    )


@gateway.get("/health")
def health():
    return {"status": "ok", "iam": IAM_INTERNAL_URL}


STATIC_DIR = Path(__file__).resolve().parent / "static"


@gateway.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(STATIC_DIR / "favicon.ico", media_type="image/x-icon")


gateway.mount("/meeting/static", StaticFiles(directory=STATIC_DIR), name="meeting-static")

gateway.include_router(routes_user.router, prefix="/meeting/user")
gateway.include_router(routes_admin.router, prefix="/meeting/admin")
gateway.include_router(routes_api.router, prefix="/meeting/api")
