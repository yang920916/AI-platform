import os
import sys
from contextlib import asynccontextmanager
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import auth_routes, database, maintenance, routes_accounts, routes_admin, routes_agent, routes_health
from .config import config
from .errors import ApiError
from .session_auth import current_user, forbidden_page, has_access

_STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


def _startup_warnings() -> None:
    """設定上的疏漏在啟動時就講出來，不要等到使用者遇到怪現象才發現。"""
    if not config.gateway_secret_configured:
        print("[token-tracker] 警告：沒有設定 TOKEN_TRACKER_GATEWAY_SECRET，session 簽章金鑰每次啟動隨機產生——服務一重啟，所有人都要重新登入。", file=sys.stderr, flush=True)
    if not config.oauth_client_secret:
        print("[token-tracker] 警告：沒有設定 TOKEN_TRACKER_IAM_CLIENT_SECRET，無法向中央 IAM 換取登入憑證，也無法送出額度提醒與對名單。", file=sys.stderr, flush=True)
    if not config.db_password:
        print("[token-tracker] 警告：沒有設定資料庫密碼（TOKEN_TRACKER_DB_PASSWORD），連不上資料庫。", file=sys.stderr, flush=True)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _startup_warnings()
    maintenance.start()
    yield
    maintenance.stop()
    database.close_db_pool()


app = FastAPI(title="額度監控", version="0.1.0", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

app.include_router(routes_health.router)
app.include_router(auth_routes.router)
app.include_router(routes_accounts.router)
app.include_router(routes_admin.router)
app.include_router(routes_agent.router)


@app.exception_handler(ApiError)
async def api_error_handler(_request: Request, exc: ApiError):
    body = {"detail": exc.message}
    if exc.code:
        body["code"] = exc.code
    return JSONResponse(body, status_code=exc.status)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_request: Request, exc: RequestValidationError):
    # 只回「哪一欄不符」，不回傳請求內容本身。
    fields = sorted({".".join(str(part) for part in error["loc"] if part != "body") for error in exc.errors()})
    return JSONResponse({"detail": "資料格式不符：" + "、".join(field or "內容" for field in fields)}, status_code=422)


@app.middleware("http")
async def request_guards(request: Request, call_next):
    if request.url.path.startswith("/api/") and request.method not in ("GET", "HEAD", "OPTIONS"):
        # 擋跨網站送來的寫入：瀏覽器送 Origin 時，必須與這個網站自己的主機一致。
        # （回報程式不是瀏覽器，不會送 Origin，由連結碼驗證。）
        origin = request.headers.get("origin")
        if origin and urlparse(origin).netloc != request.headers.get("host", ""):
            return JSONResponse({"detail": "不允許跨網站的寫入請求"}, status_code=403)
        # 有內容的寫入請求一定要宣告大小，才擋得住繞過上限的超大內容；DELETE 沒有內容所以不要求。
        length = request.headers.get("content-length")
        if request.method in ("POST", "PUT", "PATCH"):
            if length is None:
                return JSONResponse({"detail": "請求必須標明內容大小"}, status_code=411)
            if not length.isdigit() or int(length) > config.max_body_bytes:
                return JSONResponse({"detail": "上傳的資料太大或格式不正確"}, status_code=413)
    response = await call_next(request)
    # 頁面只載入自己的 JS／CSS，不連任何外部資源；腳本與樣式都不允許行內（進度條寬度由 JS 用 CSSOM 設定）。
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    if config.secure_cookie:
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    else:
        # 頁面、API 與提示頁都不留快取：登出後按「上一頁」不會看到舊畫面，部署新版也不會拿到舊 HTML。
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/")
def index(request: Request):
    """頁面導覽：沒登入導去 /login；登入了但沒有 quota:user／quota:admin 角色顯示權限不足。
    靜態檔案本身不含任何帳號或額度資料，所有資料都從需要驗證的 /api 取得。"""
    session = current_user(request)
    if not session:
        return RedirectResponse("/login", status_code=303)
    if not has_access(session):
        return forbidden_page()
    return FileResponse(os.path.join(_STATIC_DIR, "index.html"))


app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")
