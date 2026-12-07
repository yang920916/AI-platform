"""RAG → 本系統的內部 API：管理者在 RAG 管理頁整理管理部知識庫（新增、修改、刪除）時，RAG 呼叫回這裡（比照會議系統的
/internal/knowledge/*）。用獨立的 TODO_KNOWLEDGE_WRITE_API_KEY 驗證（X-Internal-Api-Key），沒設定金鑰就一律拒絕；
只在容器網路內使用，不對外開放，也不是給瀏覽器用的（沒有登入 cookie、不走 TODO:admin 角色，身分是 RAG 轉來的 acting_admin）。
"""

import hmac

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from . import knowledge_admin, rag_client
from .config import config

router = APIRouter(prefix="/internal/knowledge")


def _authorized(request: Request) -> bool:
    provided = request.headers.get("X-Internal-Api-Key", "")
    return bool(config.knowledge_write_key and provided and hmac.compare_digest(provided.encode(), config.knowledge_write_key.encode()))


async def _call(request: Request, origin: str, work):
    if not _authorized(request):
        return JSONResponse({"detail": "unauthorized"}, status_code=401)
    if origin != rag_client.ORIGIN_REF:
        return JSONResponse({"detail": "unknown knowledge base"}, status_code=404)
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"detail": "invalid json"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"detail": "invalid json"}, status_code=400)
    actor = str(body.get("acting_admin") or "").strip()
    if not actor:
        return JSONResponse({"detail": "missing acting_admin"}, status_code=400)
    try:
        generation, message = await run_in_threadpool(work, body, actor)  # 資料庫與推送都是同步的，不要卡住事件迴圈
    except knowledge_admin.AdminError as error:
        return JSONResponse({"detail": str(error)}, status_code=error.status)
    return JSONResponse({"generation": generation, "message": message})


@router.post("/{origin}")
async def create_knowledge(origin: str, request: Request):
    return await _call(request, origin, lambda body, actor: knowledge_admin.create(body, actor))


@router.post("/{origin}/bulk")
async def create_knowledge_bulk(origin: str, request: Request):
    """RAG 把一個檔案切成數段、一次放進來（每段一條）：整批成功或整批不寫，只推送一次索引。"""
    return await _call(request, origin, lambda body, actor: knowledge_admin.create_bulk(body, actor))


@router.patch("/{origin}/{external_ref}")
async def update_knowledge(origin: str, external_ref: str, request: Request):
    return await _call(request, origin, lambda body, actor: knowledge_admin.update(external_ref, body, actor))


@router.delete("/{origin}/{external_ref}")
async def delete_knowledge(origin: str, external_ref: str, request: Request):
    return await _call(request, origin, lambda body, actor: knowledge_admin.delete(external_ref, actor))
