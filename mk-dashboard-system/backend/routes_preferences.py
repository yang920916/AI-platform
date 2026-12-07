"""個人偏好設定 API：每位登入者只能讀寫自己的那一份（帳號取自簽章過的 session，不接受參數指定）。"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from . import preferences
from .database import cursor, transaction
from .session_auth import require_user

router = APIRouter(prefix="/api/preferences")


class PreferencesPatch(BaseModel):
    # 只放要改的項目（合併更新）；項目與值由 preferences.validate_patch 檢查。
    data: dict = Field(default_factory=dict)


@router.get("")
def get_preferences(user: dict = Depends(require_user)):
    with transaction() as conn:
        return {"preferences": preferences.load(cursor(conn), user["username"]), "defaults": preferences.DEFAULTS}


@router.put("")
def put_preferences(body: PreferencesPatch, user: dict = Depends(require_user)):
    with transaction() as conn:
        return {"preferences": preferences.update(cursor(conn), user["username"], body.data), "defaults": preferences.DEFAULTS}
