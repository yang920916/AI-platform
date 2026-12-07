import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import auth_routes, database, routes_data, routes_files, routes_health, routes_overview, routes_trends, snapshots
from .session_auth import current_user, forbidden_page, is_admin

_STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # 每日統計與結構異動（第三期）：背景執行緒，總覽自己的工作，出錯只記在統計現況，不影響頁面。
    scheduler = snapshots.Scheduler()
    scheduler.start()
    yield
    scheduler.stop()
    database.close_db_pool()


app = FastAPI(title="資料庫總覽", version="0.4.0", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

app.include_router(routes_health.router)
app.include_router(auth_routes.router)
app.include_router(routes_overview.router)
app.include_router(routes_data.router)
app.include_router(routes_trends.router)
app.include_router(routes_files.router)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    # 頁面只載入自己的 JS／CSS，不連任何外部資源。
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    elif request.url.path.startswith("/static/"):
        # 每次都向伺服器確認（沒變動回 304）：部署新版後，不會有人拿到舊的 JS 配新的 HTML。
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/")
def index(request: Request):
    """頁面導覽：沒登入導去 /login；登入了但不是中央 IAM 管理員顯示權限不足。
    靜態檔案本身不含任何資料庫資訊，所有資料都從需要驗證的 /api 取得。"""
    session = current_user(request)
    if not session:
        return RedirectResponse("/login", status_code=303)
    if not is_admin(session):
        return forbidden_page()
    return FileResponse(os.path.join(_STATIC_DIR, "index.html"))


app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")
