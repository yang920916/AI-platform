from fastapi import APIRouter, Depends

from . import calendar_sync
from .request_sync import runner
from .session_auth import require_admin

router = APIRouter(prefix="/api/sync")


@router.get("/status")
def sync_status(_admin: dict = Depends(require_admin)):
    return runner.status()


@router.post("/run")
def sync_run(_admin: dict = Depends(require_admin)):
    """管理部按「立即同步」：馬上抓一輪需求提報系統（不用等背景的定時同步）。"""
    return {"result": runner.run_once(), "status": runner.status()}


@router.get("/calendar/status")
def calendar_status(_admin: dict = Depends(require_admin)):
    return calendar_sync.status()


@router.post("/calendar/run")
def calendar_run(_admin: dict = Depends(require_admin)):
    """管理部要求馬上把到期日整批對帳到行事曆（平常背景每幾秒會自己做）。"""
    return {"result": calendar_sync.run_once(force=True), "status": calendar_sync.status()}

