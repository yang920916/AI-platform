import hmac

from fastapi import APIRouter, HTTPException, Request

from .config import config
from .priority_scheduler import global_scheduler
from .session_auth import current_user, is_admin

router = APIRouter()


def _has_queue_read_key(request: Request) -> bool:
    expected = config.queue_read_api_key
    auth_header = request.headers.get("Authorization", "")
    if not expected or not auth_header.startswith("Bearer "):
        return False
    return hmac.compare_digest(auth_header.split(" ", 1)[1].encode(), expected.encode())


@router.get("/v2/tasks/summary")
async def tasks_summary(request: Request):
    """全平台 AI 請求的聚合數字（排隊中／執行中），給 central-iam 的 /admin/queue 與
    /portal 狀態列用。只回數字，不含任何任務內容。

    身分擇一：運算中心管理者 session，或獨立的 queue:read 服務金鑰
    （GATEWAY_QUEUE_READ_API_KEY）。這把金鑰只能讀這個端點——它不是 API Key，
    其他端點（LLM、任務管理）一律不認它。

    必須在 main.py 的 /v2/tasks/{task_id} 之前註冊，否則 "summary" 會被當成 task_id。"""
    if not (is_admin(current_user(request)) or _has_queue_read_key(request)):
        raise HTTPException(status_code=401, detail="需要運算中心管理者登入或 queue:read 服務金鑰")
    tasks = global_scheduler.list_all_tasks()
    queued = sum(1 for task in tasks if task["status"] == "queued")
    running = sum(1 for task in tasks if task["status"] == "running")
    return {"queued": queued, "running": running, "total": queued + running}
