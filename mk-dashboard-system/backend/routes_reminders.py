"""每日提醒的後台管理 API（只有主管）：狀態、預覽、測試通知。"""

from fastapi import APIRouter, Depends

from .reminders import admin as reminder_admin
from .session_auth import require_admin

router = APIRouter(prefix="/api/admin/reminders")


@router.get("")
def reminder_status(_: dict = Depends(require_admin)):
    return reminder_admin.status()


@router.post("/preview")
def reminder_preview(_: dict = Depends(require_admin)):
    return reminder_admin.preview()


@router.post("/test")
def reminder_test(user: dict = Depends(require_admin)):
    return reminder_admin.send_test(user)
