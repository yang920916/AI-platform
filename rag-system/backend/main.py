import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from . import (
    auth_routes, database, errors, index_worker, routes_admin, routes_health, routes_me, routes_query, routes_snapshots,
    suggest_worker,
)
from .config import config
from .session_auth import current_user


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # 背景建索引 worker：只處理「呼叫端同意非同步」的 generation（見
    # index_worker.py）。停用時（RAG_INDEX_WORKER_ENABLED=false）那些
    # generation 會一直停在 indexing，所以預設開啟。
    worker = index_worker.IndexWorker() if config.index_worker_enabled else None
    if worker is not None:
        worker.start()
    # 建議問題 worker（工具間助理 V1-S6）：AI 連線沒設好就不啟動，其他功能完全不受影響。
    suggester = suggest_worker.SuggestWorker() if config.suggest_ready else None
    if suggester is not None:
        suggester.start()
    yield
    if suggester is not None:
        suggester.stop()
    if worker is not None:
        worker.stop()
    database.close_db_pool()


app = FastAPI(title="RAG 知識檢索子系統", version="0.1.0", lifespan=lifespan)

app.include_router(routes_health.router)
app.include_router(routes_snapshots.router)
app.include_router(routes_query.router)
app.include_router(routes_admin.router)
app.include_router(routes_me.router)
app.include_router(auth_routes.router)

_STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
_ADMIN_INDEX_PATH = os.path.join(_STATIC_DIR, "index.html")


@app.get("/admin")
def admin_page(request: Request):
    """Phase 1 是完全公開、無驗證的 StaticFiles 掛載（僅因為 port 綁
    127.0.0.1 才算安全）；Phase 2b Slice 1 起改成明確的 route，沒有合法
    session／角色就導去 /login，而不是直接把檔案丟給任何連得到這個 port
    的人。static/ 目前只有這一個檔案，不需要保留整個 StaticFiles 機制。這裡
    不能直接用 require_any_role()（那是給 JSON API 用的 401 dependency），
    頁面導覽沒登入時要 303 導去 /login，不是回一個 API 錯誤頁。"""
    session = current_user(request)
    if not session or not (set(session.get("roles", [])) & {"rag:user", "rag:admin"}):
        return RedirectResponse("/login", status_code=303)
    return FileResponse(_ADMIN_INDEX_PATH)


@app.exception_handler(errors.HashMismatchError)
def _hash_mismatch(request: Request, exc: errors.HashMismatchError):
    return JSONResponse({"error_code": "HASH_MISMATCH", "message": exc.message}, status_code=422)


@app.exception_handler(errors.GenerationConflictError)
def _generation_conflict(request: Request, exc: errors.GenerationConflictError):
    return JSONResponse(
        {"error_code": "GENERATION_CONFLICT", "received_generation": exc.received_generation},
        status_code=409,
    )


@app.exception_handler(errors.StaleGenerationError)
def _stale_generation(request: Request, exc: errors.StaleGenerationError):
    return JSONResponse(
        {"error_code": "STALE_GENERATION", "received_generation": exc.received_generation},
        status_code=409,
    )


@app.exception_handler(errors.IndexNotReadyError)
def _index_not_ready(request: Request, exc: errors.IndexNotReadyError):
    return JSONResponse(
        {"error_code": "INDEX_NOT_READY", "active_generation": exc.active_generation, "received_generation": exc.received_generation},
        status_code=409,
    )


@app.exception_handler(errors.CallerStaleError)
def _caller_stale(request: Request, exc: errors.CallerStaleError):
    return JSONResponse(
        {"error_code": "CALLER_STALE", "active_generation": exc.active_generation, "received_generation": exc.received_generation},
        status_code=409,
    )
