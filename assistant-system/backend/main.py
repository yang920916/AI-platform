import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import (
    auth_routes, database, retention, routes_admin, routes_buttons, routes_chat, routes_health, routes_submit, routes_suggestions,
    settings_runtime,
)
from .config import config
from .session_auth import current_user, forbidden_page, has_assistant_role, is_admin

_STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")

@asynccontextmanager
async def lifespan(_app: FastAPI):
    # 管理頁存過的設定（總開關、模型…）蓋過環境變數；資料庫連不上就用環境變數，不讓服務起不來。
    await run_in_threadpool(settings_runtime.load_from_db)
    scheduler = retention.Scheduler()
    scheduler.start()
    yield
    scheduler.stop()
    database.close_db_pool()


app = FastAPI(title="工具間助理", version="0.2.0", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

app.include_router(routes_health.router)
app.include_router(auth_routes.router)
app.include_router(routes_chat.router)
app.include_router(routes_admin.router)
app.include_router(routes_buttons.router)
app.include_router(routes_submit.router)
app.include_router(routes_suggestions.router)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    # Safari 直接開 JSON API 時可能依瀏覽器語系猜錯編碼；所有 JSON 回應都明確宣告 UTF-8。
    content_type = response.headers.get("content-type", "")
    if content_type.lower().strip() == "application/json":
        response.headers["Content-Type"] = "application/json; charset=utf-8"
    host = request.headers.get("host", "")
    hostname = host.rsplit(":", 1)[0] if ":" in host else host
    # 首頁的浮動視窗會把助理放進 iframe：只允許自己與中央 IAM 首頁的來源，其他一律不行。
    iam_origin = f"{request.url.scheme}://{hostname}:{config.iam_public_port}"
    response.headers["Content-Security-Policy"] = (
        f"default-src 'self'; img-src 'self' data:; frame-ancestors 'self' {iam_origin}; base-uri 'none'; form-action 'self'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    elif request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/")
def index(request: Request):
    """沒登入導去 /login，登入了確認有使用角色，再到對話頁。"""
    session = current_user(request)
    if not session:
        return RedirectResponse("/login", status_code=303)
    if not has_assistant_role(session):
        return forbidden_page()
    return RedirectResponse("/widget", status_code=303)


@app.get("/widget")
def widget(request: Request):
    """對話頁（之後首頁的浮動視窗會把它放進 iframe）。程式與樣式都在 static/widget/，CSP 不允許內嵌。"""
    session = current_user(request)
    if not session:
        return RedirectResponse("/login?next=/widget", status_code=303)
    if not has_assistant_role(session):
        return forbidden_page()
    # 頁面內容跟登入狀態有關，不讓瀏覽器或中間的代理快取；明講 UTF-8，中文不會被依語系猜錯。
    return FileResponse(
        os.path.join(_STATIC_DIR, "widget.html"), media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-store"},
    )


@app.get("/admin")
def admin_page(request: Request):
    """管理頁（統計與設定）：只有 assistant:admin。程式與樣式在 static/admin/，CSP 不允許內嵌。"""
    session = current_user(request)
    if not session:
        return RedirectResponse("/login?next=/admin", status_code=303)
    if not is_admin(session):
        return forbidden_page("只有工具間助理的管理者可以使用管理頁。如需使用，請洽管理部。")
    return FileResponse(
        os.path.join(_STATIC_DIR, "admin.html"), media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-store"},
    )


app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")
