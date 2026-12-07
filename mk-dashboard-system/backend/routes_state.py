from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from . import revision
from .changes import MAX_OPS, apply_ops
from .database import cursor, transaction
from .session_auth import require_user
from .state_repo import load_state

router = APIRouter()


class Changes(BaseModel):
    ops: list[dict] = Field(default_factory=list, max_length=MAX_OPS)
    # 使用者看過衝突提示後，明確選擇用自己的版本覆蓋別人的修改。權限檢查照舊。
    force: bool = False


@router.get("/api/state")
def get_state(user: dict = Depends(require_user)):
    """整個畫面需要的資料：登入者資訊、角色、人員、專案、任務與人力配置（含版本號與最後修改資訊）。"""
    with transaction() as conn:
        return load_state(cursor(conn), user)


@router.get("/api/revision")
def get_revision(_: dict = Depends(require_user)):
    """資料修訂號。畫面每隔一段時間問一次，數字變了才重新載入整份資料（很輕量）。"""
    with transaction() as conn:
        return {"revision": revision.current(cursor(conn))}


@router.post("/api/changes")
def post_changes(body: Changes, user: dict = Depends(require_user)):
    """套用一批變更（同一個交易），成功後回傳最新的完整資料。
    權限在 changes/ 逐筆檢查；任何一筆被拒絕或發現衝突（HTTP 409，附 conflicts 清單），整批都不會寫入。"""
    with transaction() as conn:
        apply_ops(conn, user, body.ops, force=body.force)
        return load_state(cursor(conn), user)
