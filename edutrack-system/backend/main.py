from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend import auth_routes, calendar_sync, routes_employee, routes_hr, routes_v2
from backend.database import edutrack_db
from backend.maintenance import MAINTENANCE_HTML, is_maintenance_mode
from backend.session_auth import current_user


@asynccontextmanager
async def lifespan(_app: FastAPI):
    calendar_sync.start()
    yield
    calendar_sync.stop()
    edutrack_db.close()


app = FastAPI(
    title="教育訓練時數管理系統",
    description="Employee training-hours tracking backend (edutrack-system)",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/health")
def health():
    return {"status": "ok"}


app.include_router(auth_routes.router)
app.include_router(routes_employee.router)
app.include_router(routes_hr.router)
app.include_router(routes_v2.router)


# ----------------- 維護模式 -----------------
# central-iam 的 /admin/maintenance 可以把 EduTrack 標成維護中——之前只有
# central-iam /portal 卡片會顯示「維護中」徽章，EduTrack 自己完全沒有檢查
# 這個旗標，代表已經有網址書籤或分享連結的人在維護期間還是能直接進來，
# 跟平台其他子系統（見 meeting-system 的 maintenance_gate）不一致。這裡
# 比照同一套模式補上：管理者（role='hr'）不受影響，一般使用者一律先擋
# 在維護頁，不進到 SPA 或任何 API。
MAINTENANCE_EXEMPT_PATHS = {"/health", "/login", "/auth/callback", "/logout", "/logged-out", "/portal"}


@app.middleware("http")
async def maintenance_gate(request: Request, call_next):
    path = request.url.path
    if path in MAINTENANCE_EXEMPT_PATHS or path.startswith("/assets/"):
        return await call_next(request)
    user = current_user(request)
    if user and user.get("role") == "hr":
        return await call_next(request)
    if await is_maintenance_mode():
        return HTMLResponse(MAINTENANCE_HTML, status_code=503)
    return await call_next(request)


# ----------------- Frontend Static Files Mounting -----------------
# 前端團隊另外把 SPA build 成 edutrack-system/frontend/dist，Dockerfile 的
# multi-stage build 會把它複製到跟 backend/ 同一層的 frontend_dist/（本機
# 只跑後端開發/測試時這個目錄還不存在）。用 is_dir() 判斷式包起來，沒有
# 的話單純不掛載，backend 一樣能正常啟動——比照 pii-system/backend/
# main.py「frontend 資料夾不存在就跳過掛載」的寫法。
FRONTEND_DIST = Path(__file__).resolve().parent.parent / "frontend_dist"

if FRONTEND_DIST.is_dir():
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

    INDEX_HTML = FRONTEND_DIST / "index.html"
    # index.html／打包後的 JS／CSS 彼此的雜湊檔名互相綁定，一起改版才會
    # 正確——沒有明確的 Cache-Control 時瀏覽器的預設啟發式快取可能會在
    # 下次部署後只用到其中新舊混雜的版本。no-cache 不是不快取，是「每次
    # 都先跟伺服器核對 ETag/Last-Modified 才能用快取」。
    NO_CACHE_HEADERS = {"Cache-Control": "no-cache"}

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str):
        # /api/* 沒有被上面任何路由接住，代表是真的查無此 API，回 404
        # JSON，不要吐 index.html 讓前端呼叫端誤以為 API 存在只是回應內容
        # 是一頁 HTML。
        if full_path.startswith("api/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        candidate = FRONTEND_DIST / full_path
        if full_path and candidate.is_file():
            return FileResponse(candidate, headers=NO_CACHE_HEADERS)
        # 其餘一律回 index.html，交給前端的 client-side router 自己決定
        # 要顯示哪個畫面（/records、/hr/... 這類路徑重新整理時才不會 404）。
        return FileResponse(INDEX_HTML, headers=NO_CACHE_HEADERS)
