"""只有主管（MK_Dashboard:admin）能用的管理 API：匯出、匯入、挑選公司帳號。"""

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from . import audit_log, calendar_sync
from .database import cursor, transaction
from .errors import ApiError
from .iam_directory import list_iam_users
from .import_service import export_state, import_state
from .session_auth import require_admin

router = APIRouter(prefix="/api/admin")


class ImportRequest(BaseModel):
    data: dict
    usernames: dict[str, str] = Field(default_factory=dict)
    dry_run: bool = Field(default=True, alias="dryRun")

    model_config = {"populate_by_name": True}


@router.get("/export")
def export(user: dict = Depends(require_admin)):
    with transaction() as conn:
        return export_state(cursor(conn), user)


@router.post("/import")
def import_data(body: ImportRequest, user: dict = Depends(require_admin)):
    """dryRun=true 只預覽（真的跑一遍再 rollback）；dryRun=false 才寫入，並取代現有資料。"""
    with transaction() as conn:
        report = import_state(conn, user, body.data, body.usernames)
        if body.dry_run:
            conn.rollback()
    return {**report, "dryRun": body.dry_run}


@router.get("/audit")
def audit(
    limit: int = Query(50, ge=1, le=200),
    before: int | None = Query(None, ge=1),
    entity: str = Query("", max_length=20),
    actor: str = Query("", max_length=100),
    project: str = Query("", max_length=120),
    q: str = Query("", max_length=100),
    _: dict = Depends(require_admin),
):
    """操作紀錄（只有主管）：由新到舊，用 `next` 當下一頁的 `before`。紀錄只能新增，不能修改或刪除。"""
    if entity and entity not in audit_log.ENTITIES:
        raise ApiError("不認得的資料類型")
    with transaction() as conn:
        return audit_log.list_entries(cursor(conn), limit=limit, before=before, entity=entity, actor=actor, project=project, q=q.strip())


@router.get("/iam-users")
def iam_users(_: dict = Depends(require_admin)):
    return {"users": list_iam_users()}


@router.get("/calendar-sync")
def calendar_sync_status(_: dict = Depends(require_admin)):
    """任務截止日與專案日期同步到成員行事曆的狀態（最後一次成功、失敗原因、送出幾筆）。"""
    return calendar_sync.status()


@router.post("/calendar-sync/run")
def calendar_sync_run(_: dict = Depends(require_admin)):
    """主管要求馬上整批對帳到行事曆（平常背景每幾秒會自己做）。"""
    return {"result": calendar_sync.run_once(force=True), "status": calendar_sync.status()}
