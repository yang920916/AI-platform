"""工具間助理 → 本系統的內部入口：員工在助理預覽後按「確認送出」的問題，在「開發紀錄」看板的「助理代送」列表建一張卡片（工具間助理 V2）。

用獨立的 TODO_ASSISTANT_INTAKE_KEY 驗證（X-Internal-Api-Key），沒設定金鑰就一律拒絕；只在容器網路內使用，不對外開放，
也不是給瀏覽器用的（沒有登入 cookie、不走 TODO 角色，身分是助理轉來的提交人）。比照 /internal/knowledge/*。
"""

import hmac

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from . import assistant_intake
from .config import config

router = APIRouter(prefix="/internal/assistant")


def _authorized(request: Request) -> bool:
    provided = request.headers.get("X-Internal-Api-Key", "")
    return bool(config.assistant_intake_key and provided and hmac.compare_digest(provided.encode(), config.assistant_intake_key.encode()))


@router.post("/submissions")
@router.post("/submissions/with-department")
async def create_submission(request: Request):
    if not _authorized(request):
        return JSONResponse({"detail": "unauthorized"}, status_code=401)
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"detail": "invalid json"}, status_code=400)
    try:
        result = await run_in_threadpool(assistant_intake.submit, body)  # 資料庫是同步的，不要卡住事件迴圈
    except assistant_intake.IntakeError as error:
        return JSONResponse({"detail": str(error)}, status_code=error.status)
    return JSONResponse(result, status_code=201 if result["created"] else 200)


@router.post("/submissions/status")
async def submission_statuses(request: Request):
    if not _authorized(request):
        return JSONResponse({"detail": "unauthorized"}, status_code=401)
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"detail": "invalid json"}, status_code=400)
    try:
        result = await run_in_threadpool(assistant_intake.submission_statuses, body)
    except assistant_intake.IntakeError as error:
        return JSONResponse({"detail": str(error)}, status_code=error.status)
    return JSONResponse(result)


@router.get("/status")
async def status(request: Request):
    """助理的上線前檢查用：金鑰對不對、「助理代送」列表在不在。不寫任何東西。"""
    if not _authorized(request):
        return JSONResponse({"detail": "unauthorized"}, status_code=401)
    return JSONResponse(await run_in_threadpool(assistant_intake.board_status))
