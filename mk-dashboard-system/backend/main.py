import os
import sys
from contextlib import asynccontextmanager
from urllib.parse import quote, urlparse

import psycopg2.errors
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import auth_routes, calendar_sync, database, maintenance, routes_admin, routes_health, routes_preferences, routes_reminders, routes_state
from .config import config
from .errors import ApiError, ConflictError
from .session_auth import current_user, forbidden_page, has_access

_STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


def _startup_warnings() -> None:
    """設定上的疏漏在啟動時就講出來，不要等到使用者遇到怪現象才發現。"""
    if not config.gateway_secret_configured:
        print("[mk-dashboard] 警告：沒有設定 MK_DASHBOARD_GATEWAY_SECRET，session 簽章金鑰每次啟動隨機產生——服務一重啟，所有人都要重新登入。", file=sys.stderr, flush=True)
    if not config.oauth_client_secret:
        print("[mk-dashboard] 警告：沒有設定 MK_DASHBOARD_IAM_CLIENT_SECRET，無法向中央 IAM 換取登入憑證，也無法送出每日提醒。", file=sys.stderr, flush=True)
    if not config.db_password:
        print("[mk-dashboard] 警告：沒有設定資料庫密碼（MK_DASHBOARD_DB_PASSWORD），連不上資料庫。", file=sys.stderr, flush=True)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _startup_warnings()
    maintenance.start()
    calendar_sync.start()
    yield
    maintenance.stop()
    calendar_sync.stop()
    database.close_db_pool()


app = FastAPI(title="MK_Dashboard", version="0.1.0", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

app.include_router(routes_health.router)
app.include_router(auth_routes.router)
app.include_router(routes_state.router)
app.include_router(routes_admin.router)
app.include_router(routes_reminders.router)
app.include_router(routes_preferences.router)


@app.exception_handler(ApiError)
async def api_error_handler(_request: Request, exc: ApiError):
    body = {"detail": exc.message}
    if isinstance(exc, ConflictError):
        body["conflicts"] = exc.conflicts
    return JSONResponse(body, status_code=exc.status)


@app.exception_handler(psycopg2.errors.IntegrityError)
async def integrity_error_handler(_request: Request, exc: psycopg2.errors.IntegrityError):
    # 驗證層沒擋到、被資料庫限制攔下來的資料。訊息不外洩資料庫內部細節。
    return JSONResponse({"detail": "資料不符合規則，未儲存。請檢查名稱是否重複、必填欄位與日期。"}, status_code=422)


@app.middleware("http")
async def request_guards(request: Request, call_next):
    if request.url.path.startswith("/api/") and request.method not in ("GET", "HEAD", "OPTIONS"):
        # 擋跨網站送來的寫入：瀏覽器送 Origin 時，必須與這個網站自己的主機一致。
        origin = request.headers.get("origin")
        if origin and urlparse(origin).netloc != request.headers.get("host", ""):
            return JSONResponse({"detail": "不允許跨網站的寫入請求"}, status_code=403)
        # 寫入請求一定要宣告大小（瀏覽器與 Nginx 都會帶）：沒有大小的串流請求不收，才擋得住繞過上限的超大內容。
        length = request.headers.get("content-length")
        if length is None:
            return JSONResponse({"detail": "請求必須標明內容大小"}, status_code=411)
        if not length.isdigit() or int(length) > config.max_body_bytes:
            return JSONResponse({"detail": "上傳的資料太大或格式不正確"}, status_code=413)
    response = await call_next(request)
    # 頁面只載入自己的 JS／CSS，不連任何外部資源。樣式允許行內 style 屬性（進度條寬度、
    # 人員代表色這類動態值需要）；腳本一律不允許行內，這是防 XSS 的關鍵。
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    if config.secure_cookie:
        # 走 HTTPS 的環境（SECURE_COOKIE=true）才加；純 HTTP 內網加了也沒用，還可能讓瀏覽器記住錯誤的規則。
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    if request.url.path.startswith("/static/"):
        # 每次都向伺服器確認（沒變動回 304）：部署新版後，不會有人拿到舊的 JS 配新的 HTML。
        response.headers["Cache-Control"] = "no-cache"
    else:
        # 頁面本身、API、登入與提示頁都不留快取：登出後按「上一頁」不會看到舊畫面，部署新版也不會拿到舊 HTML。
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/")
def index(request: Request):
    """頁面導覽：沒登入導去 /login；登入了但沒有 MK_Dashboard 角色顯示權限不足。
    靜態檔案本身不含任何專案資料，所有資料都從需要驗證的 /api 取得。"""
    session = current_user(request)
    if not session:
        # 通知點進來的連結（/?task=…）帶著查詢參數：登入完成後要回到同一個地方。
        target = "/login?next=" + quote("/?" + request.url.query, safe="") if request.url.query else "/login"
        return RedirectResponse(target, status_code=303)
    if not has_access(session):
        return forbidden_page()
    return FileResponse(os.path.join(_STATIC_DIR, "index.html"))


@app.get("/help")
def help_page(request: Request):
    """使用說明（給一般成員、專案負責人與主管看）。需要登入，內容不含任何專案資料。"""
    session = current_user(request)
    if not session:
        return RedirectResponse("/login", status_code=303)
    if not has_access(session):
        return forbidden_page()
    return FileResponse(os.path.join(_STATIC_DIR, "help.html"))


app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")
