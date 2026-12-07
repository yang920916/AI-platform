"""HR 專用 JSON API：員工管理、審核、報表、匯入。對應 apps-script/
Employees.gs 與 Records.gs 裡「HR」權限的那幾支函式。全部路由都靠
require_hr 這個 dependency——沒登入回 401，登入但不是 hr 角色回 403。
"""

import io
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from backend import advanced_db, iam_sync, notification_client
from backend.database import edutrack_db
from backend.report_excel import generate_monthly_report
from backend.schemas import (
    BatchEmployeesBody,
    CountResult, ImportResult,
    ImportRecordsBody,
    Profile,
    ProfileUpsert,
    ReviewDecisionBody,
    TrainingRecord,
)
from backend.session_auth import require_hr

router = APIRouter(prefix="/api")


@router.get("/employees", response_model=list[Profile])
def list_employees(background_tasks: BackgroundTasks, user: dict = Depends(require_hr)):
    # HR 一載入名冊，就在背景把中央 IAM 的信箱／本名補進來（10 分鐘內最多一次；
    # 失敗只記 log，不影響名冊）。這次回傳的是補之前的名冊，前端幾秒後會再讀一次。
    background_tasks.add_task(iam_sync.sync_throttled)
    return [Profile(**e) for e in edutrack_db.list_employees()]


@router.post("/employees", response_model=Profile)
def upsert_employee(payload: ProfileUpsert, user: dict = Depends(require_hr)):
    """對應 apps-script/Employees.gs 的 upsertEmployee_()。exclude_none
    讓沒有填的欄位維持資料庫既有值——跟原本 GAS 版本「未提供欄位保留原值」
    的語意一致（見 database.py 的 upsert_employee）。"""
    try:
        employee = edutrack_db.upsert_employee(payload.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Profile(**employee)


@router.post("/employees/sync-iam")
def sync_employees_from_iam(user: dict = Depends(require_hr)):
    """從中央 IAM 補員工的電子郵件（以及占位的姓名／綽號）：只補空白，不覆蓋 HR 已填的資料。
    回傳補了幾位、哪些與 IAM 不同、哪些 IAM 也沒有信箱（需請 IT 到中央 IAM 批次匯入）。"""
    try:
        return iam_sync.sync_from_iam()
    except iam_sync.IamSyncError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/employees/batch", response_model=CountResult)
def batch_upsert_employees(body: BatchEmployeesBody, user: dict = Depends(require_hr)):
    profiles = [p.model_dump(exclude_none=True) for p in body.profiles]
    count = edutrack_db.batch_upsert_employees(profiles)
    return CountResult(count=count)


@router.get("/records/pending", response_model=list[TrainingRecord])
def list_pending_records(user: dict = Depends(require_hr)):
    # 人資同時也是受訓員工，但不可審核自己的申報；在清單來源就排除，避免
    # 使用舊畫面／舊 API 時仍看到一筆最後必定被拒絕的資料。
    return [
        TrainingRecord(**r)
        for r in edutrack_db.list_pending_records(user["employeeId"])
    ]


@router.post("/records/{record_id}/review", response_model=TrainingRecord)
def review_record(
    record_id: str,
    body: ReviewDecisionBody,
    background_tasks: BackgroundTasks,
    user: dict = Depends(require_hr),
):
    """對應 apps-script/Records.gs 的 reviewRecord_()：核准把時數從
    totalPending 移到 totalApproved，駁回只從 totalPending 扣掉，並蓋上
    審核人（這次登入的 HR 本人）／審核時間戳記。"""
    reviewer = edutrack_db.get_employee(user["employeeId"])
    reviewer_name = reviewer["name"] if reviewer else user["employeeId"]
    target = edutrack_db.get_record(record_id)
    if not target:
        raise HTTPException(status_code=404, detail="查無此紀錄")
    if target["employeeId"] == user["employeeId"]:
        raise HTTPException(status_code=403, detail="不可審核自己的申報")
    try:
        record = edutrack_db.review_record(
            record_id,
            body.decision,
            body.comment,
            body.attendance,
            user["employeeId"],
            reviewer_name,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # 回應送出後才通知申報人，central-iam 慢或掛掉都不影響審核本身
    background_tasks.add_task(notification_client.notify_review_result, record)
    return TrainingRecord(**record)


@router.get("/records", response_model=list[TrainingRecord])
def list_all_records(
    year: str | None = Query(default=None),
    status: str | None = Query(default=None),
    user: dict = Depends(require_hr),
):
    return [TrainingRecord(**r) for r in edutrack_db.list_all_records(year, status)]


@router.post("/records/import", response_model=ImportResult)
def import_records(body: ImportRecordsBody, user: dict = Depends(require_hr)):
    """HR 匯入直接 approved、source='hr_import'，略過待審核狀態；
    找不到工號時建立最基本名冊資料，重複資料則略過並回報 skipped。"""
    rows = [r.model_dump() for r in body.rows]
    batch_id = body.batchId or ""
    # 登記批次（檔名、匯入方式、會被歸零的歷史基數），供「匯入紀錄與復原」整批復原
    advanced_db.ensure_import_batch(batch_id, body.meta, edutrack_db.get_employee(user["employeeId"]) or user)
    count, skipped = edutrack_db.import_records(rows, batch_id)
    return ImportResult(count=count, skipped=skipped)


@router.get("/import-batches")
def list_import_batches(user: dict = Depends(require_hr)):
    """HR 匯入的批次清單（新 → 舊），含已復原者。"""
    return advanced_db.list_import_batches()


@router.post("/import-batches/{batch_id}/undo")
def undo_import_batch(batch_id: str, user: dict = Depends(require_hr)):
    """整批復原一次訓練紀錄匯入：刪除該批紀錄、扣回累計時數、還原被歸零的歷史基數。"""
    operator = edutrack_db.get_employee(user["employeeId"]) or user
    try:
        return advanced_db.undo_import_batch(batch_id, operator)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/reports/monthly")
def monthly_report(
    year: int = Query(...),
    month: int = Query(..., ge=1, le=12),
    user: dict = Depends(require_hr),
):
    """對應 src/lib/reportTemplate.ts 的 generateReport()：只納入該年度、
    月份 <= 選定月的『已核准』紀錄（跟原本一致——pending/rejected 不計入
    月報表統計）。"""
    employees = edutrack_db.list_employees()
    records = edutrack_db.list_all_records(str(year), "approved")
    content = generate_monthly_report(employees, records, year, month)

    filename = f"教育訓練月報表_{year}-{month:02d}.xlsx"
    quoted = quote(filename)
    return StreamingResponse(
        io.BytesIO(content),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f"attachment; filename=\"{filename}\"; filename*=UTF-8''{quoted}"
        },
    )
