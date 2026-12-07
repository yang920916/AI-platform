import os
import sys
from contextlib import asynccontextmanager
from urllib.parse import quote, urlparse

import psycopg2.errors
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import auth_routes, calendar_sync, database, learning_jobs, learning_scheduler, report_jobs, report_scheduler, routes_assistant, routes_edit, routes_files, routes_health, routes_history, routes_knowledge, routes_learning, routes_notify, routes_prefs, routes_read, routes_reports, routes_sync, routes_systems
from .config import config
from .errors import ApiError
from .request_sync import runner
from .session_auth import current_user, forbidden_page, has_access, is_admin

_STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


def _startup_warnings() -> None:
    """設定上的疏漏在啟動時就講出來，不要等到使用者遇到怪現象才發現。"""
    if not config.gateway_secret_configured:
        print("[todo] 警告：沒有設定 TODO_GATEWAY_SECRET，session 簽章金鑰每次啟動隨機產生——服務一重啟，所有人都要重新登入。", file=sys.stderr, flush=True)
    if not config.oauth_client_secret:
        print("[todo] 警告：沒有設定 TODO_IAM_CLIENT_SECRET，無法向中央 IAM 換取登入憑證，也無法取得人員清單。", file=sys.stderr, flush=True)
    if not config.db_password:
        print("[todo] 警告：沒有設定資料庫密碼（TODO_DB_PASSWORD），連不上資料庫。", file=sys.stderr, flush=True)
    if not config.request_sync_key:
        print("[todo] 提示：TODO_REQUEST_SYNC_KEY 沒有設定、太短，或還是範本的佔位字串，需求提報同步未啟用（看板其他功能不受影響）。", file=sys.stderr, flush=True)
    if not config.llm_configured:
        print("[todo] 提示：TODO_LLM_URL 或月報模型尚未設定，LLM 月報草稿未啟用（月度摘要與 Word 數字底稿不受影響）。", file=sys.stderr, flush=True)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _startup_warnings()
    runner.start()
    calendar_sync.start()
    report_jobs.recover()
    learning_jobs.recover()
    report_scheduler.start()
    learning_scheduler.start()
    yield
    runner.stop()
    calendar_sync.stop()
    report_scheduler.stop()
    learning_scheduler.stop()
    database.close_db_pool()


app = FastAPI(title="管理部 TODO", version="0.1.0", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

app.include_router(routes_health.router)
app.include_router(auth_routes.router)
app.include_router(routes_read.router)
app.include_router(routes_edit.router)
app.include_router(routes_files.router)
app.include_router(routes_sync.router)
app.include_router(routes_prefs.router)
app.include_router(routes_notify.router)
app.include_router(routes_history.router)
app.include_router(routes_reports.router)
app.include_router(routes_learning.router)
app.include_router(routes_knowledge.router)
app.include_router(routes_assistant.router)
app.include_router(routes_systems.router)


@app.exception_handler(ApiError)
async def api_error_handler(_request: Request, exc: ApiError):
    return JSONResponse({"detail": exc.message}, status_code=exc.status)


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
        # 有本文的寫入（POST／PUT／PATCH）一定要宣告大小（瀏覽器與 Nginx 都會帶）：沒有大小的串流請求不收，
        # 才擋得住繞過上限的超大內容。DELETE 沒有本文，瀏覽器本來就不送 Content-Length，不在此限
        # （有送的話一樣檢查大小）。
        length = request.headers.get("content-length")
        if length is None and request.method != "DELETE":
            return JSONResponse({"detail": "請求必須標明內容大小"}, status_code=411)
        is_upload = "/attachments" in request.url.path and request.method == "POST"
        is_background = request.url.path == "/api/preferences/background/image" and request.method == "POST"
        limit = config.max_upload_bytes if is_upload else config.max_background_bytes if is_background else config.max_json_bytes
        if length is not None and (not length.isdigit() or int(length) > limit):
            return JSONResponse({"detail": "上傳的資料太大或格式不正確"}, status_code=413)
    response = await call_next(request)
    # 頁面只載入自己的 JS／CSS，不連任何外部資源。樣式允許行內 style 屬性（標籤顏色這類動態值需要）；
    # 腳本一律不允許行內，這是防 XSS 的關鍵。附件回應自己帶更嚴格的 CSP，這裡不蓋掉。
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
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
        # 頁面本身、API、登入與提示頁都不留快取：登出後按「上一頁」不會看到舊畫面。
        response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.get("/")
def index(request: Request):
    """頁面導覽：沒登入導去 /login；登入了但沒有 TODO 角色顯示權限不足。
    靜態檔案本身不含任何看板資料，所有資料都從需要驗證的 /api 取得。"""
    session = current_user(request)
    if not session:
        target = "/login?next=" + quote("/?" + request.url.query, safe="") if request.url.query else "/login"
        return RedirectResponse(target, status_code=303)
    if not has_access(session):
        return forbidden_page()
    return FileResponse(os.path.join(_STATIC_DIR, "index.html"))


@app.get("/history")
def history_page(request: Request):
    """歷史頁：只有管理部（TODO:admin）看得到；一般同仁顯示權限不足（資料本身由 /api/history 擋）。"""
    session = current_user(request)
    if not session:
        target = "/login?next=" + quote("/history?" + request.url.query, safe="") if request.url.query else "/login?next=%2Fhistory"
        return RedirectResponse(target, status_code=303)
    if not has_access(session):
        return forbidden_page()
    if not is_admin(session):
        return forbidden_page("歷史紀錄只有管理部（TODO:admin）看得到。")
    return FileResponse(os.path.join(_STATIC_DIR, "history.html"))


@app.get("/reports")
def reports_page(request: Request):
    """月報頁（月度摘要）：只有管理部（TODO:admin）看得到；資料本身由 /api/reports 擋。"""
    session = current_user(request)
    if not session:
        target = "/login?next=" + quote("/reports?" + request.url.query, safe="") if request.url.query else "/login?next=%2Freports"
        return RedirectResponse(target, status_code=303)
    if not has_access(session):
        return forbidden_page()
    if not is_admin(session):
        return forbidden_page("月報只有管理部（TODO:admin）看得到。")
    return FileResponse(os.path.join(_STATIC_DIR, "reports.html"))


@app.get("/learning")
def learning_page(request: Request):
    """學習頁（管理部知識庫與每日自動學習）：只有管理部（TODO:admin）看得到；資料本身由 /api/learning 擋。"""
    session = current_user(request)
    if not session:
        return RedirectResponse("/login?next=%2Flearning", status_code=303)
    if not has_access(session):
        return forbidden_page()
    if not is_admin(session):
        return forbidden_page("管理部知識庫只有管理部（TODO:admin）看得到。")
    return FileResponse(os.path.join(_STATIC_DIR, "learning.html"))


@app.get("/systems")
def systems_page(request: Request):
    """系統板（系統控管板與版本交接）：只有管理部（TODO:admin）看得到；資料本身由 /api/systems 擋。"""
    session = current_user(request)
    if not session:
        target = "/login?next=" + quote("/systems?" + request.url.query, safe="") if request.url.query else "/login?next=%2Fsystems"
        return RedirectResponse(target, status_code=303)
    if not has_access(session):
        return forbidden_page()
    if not is_admin(session):
        return forbidden_page("系統板只有管理部（TODO:admin）看得到。")
    return FileResponse(os.path.join(_STATIC_DIR, "systems.html"))


@app.get("/attachments/{attachment_id}/view")
def attachment_view_page(attachment_id: int, request: Request):
    """Markdown（.md）附件的排版檢視頁：卡片上的附件連結開這一頁，內容排好版顯示（可切回純文字、可下載原檔）。
    頁面本身不含任何資料；內容從需要驗證的 /api/attachments/<編號> 取得，所以看不到的看板或已刪除的附件一律顯示「找不到」。"""
    session = current_user(request)
    if not session:
        return RedirectResponse("/login?next=" + quote(f"/attachments/{attachment_id}/view", safe=""), status_code=303)
    if not has_access(session):
        return forbidden_page()
    return FileResponse(os.path.join(_STATIC_DIR, "doc-view.html"))


app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")
