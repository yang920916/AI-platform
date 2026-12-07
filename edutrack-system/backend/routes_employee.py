"""同仁自助 JSON API：/api/me、/api/records/mine、送出紀錄、上傳附件、下載
附件、產生彙總 PDF。對應 apps-script/Records.gs 與 Files.gs 裡「本人」權限
的那幾支函式。全部路由都靠 get_current_user 這個 dependency 驗證登入，
沒有 cookie 或 cookie 失效一律 401（FastAPI 依賴項丟出的 HTTPException
會被框架轉成對應的錯誤回應)。"""

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse

from backend import notification_client, storage
from backend.calc import category_label, month_of, time_to_hours
from backend.database import edutrack_db
from backend.pdf_merge import CoverInfo, merge_to_pdf
from backend.schemas import AttachmentMeta, MergeResult, Profile, SubmitRecordInput, TrainingRecord
from backend.session_auth import get_current_user

router = APIRouter(prefix="/api")

STATUS_LABELS = {"pending": "待審核", "approved": "已核准", "rejected": "已駁回"}


def _can_access_record(record: dict, user: dict) -> bool:
    return record["employeeId"] == user["employeeId"] or user.get("role") == "hr"


@router.get("/me", response_model=Profile)
def get_me(user: dict = Depends(get_current_user)):
    employee = edutrack_db.get_employee(user["employeeId"])
    if not employee:
        raise HTTPException(status_code=404, detail="查無員工資料")
    return Profile(**employee)


@router.get("/records/mine", response_model=list[TrainingRecord])
def list_my_records(user: dict = Depends(get_current_user)):
    records = edutrack_db.list_records_by_employee(user["employeeId"])
    return [TrainingRecord(**r) for r in records]


@router.post("/records", response_model=TrainingRecord)
def submit_record(
    payload: SubmitRecordInput,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_current_user),
):
    """對應 apps-script/Records.gs 的 submitRecord_()：建立 pending 紀錄、
    累加 totalPending、建立（空的）附件資料夾。"""
    if not payload.title:
        raise HTTPException(status_code=400, detail="請輸入訓練活動名稱")
    total_hours = time_to_hours(payload.hours, payload.minutes)
    if total_hours <= 0:
        raise HTTPException(status_code=400, detail="時數需大於 0")

    employee = edutrack_db.get_employee(user["employeeId"])
    if not employee:
        raise HTTPException(status_code=404, detail="查無員工資料")

    # 資料夾路徑在寫入資料庫之前就先算好、建立好，training_records.
    # folder_path 直接存這個值，之後上傳附件／合併 PDF 不用每次重算。
    month = month_of(payload.trainingDate)
    directory = storage.record_dir(
        user["employeeId"], employee["name"], month, payload.title, total_hours, create=True
    )
    record = edutrack_db.create_record(
        user["employeeId"], employee["name"], payload.model_dump(), storage.to_relative(directory)
    )
    # 回應送出後才推到中央通知中心，central-iam 慢或掛掉都不影響申報本身
    background_tasks.add_task(notification_client.notify_review_requested, record)
    return TrainingRecord(**record)


@router.post("/records/{record_id}/attachments", response_model=AttachmentMeta)
async def upload_attachment(
    record_id: str, user: dict = Depends(get_current_user), file: UploadFile = File(...)
):
    """對應 apps-script/Files.gs 的 uploadAttachment_()。跟原本 GAS 版本
    (base64 塞進 JSON) 不同，這裡直接吃 multipart/form-data 檔案上傳——
    這是規格明確要求的改進，不是走樣。"""
    record = edutrack_db.get_record(record_id)
    if not record:
        raise HTTPException(status_code=404, detail="查無此紀錄")
    if not _can_access_record(record, user):
        raise HTTPException(status_code=403, detail="無法上傳至他人紀錄")

    content = await file.read()
    filename = storage.safe_upload_filename(file.filename or "attachment")
    storage.validate_upload(filename, len(content))

    directory, folder_path = storage.ensure_record_folder(record)
    if not record.get("_folderPath"):
        # HR 匯入的紀錄一開始沒有資料夾（見 database.py 的 import_records），
        # 現在第一次真的需要用到，把算好的路徑回寫進去，之後直接沿用。
        edutrack_db.set_folder_path(record_id, folder_path)
    saved_path = storage.save_bytes(directory, filename, content)
    attachment = edutrack_db.create_attachment(
        record_id=record_id,
        employee_id=record["employeeId"],
        file_name=filename,
        mime_type=file.content_type or "application/octet-stream",
        size_kb=round(len(content) / 1024),
        file_path=storage.to_relative(saved_path),
    )
    return AttachmentMeta(**attachment)


@router.get("/attachments/{attachment_id}")
def download_attachment(attachment_id: str, user: dict = Depends(get_current_user)):
    """對應 apps-script/Files.gs 的 getAttachment_()：本人或 HR 可下載，
    直接把檔案串流回去（不再是 base64 塞進 JSON）。"""
    attachment = edutrack_db.get_attachment(attachment_id)
    if not attachment:
        raise HTTPException(status_code=404, detail="查無附件")
    if attachment["employeeId"] != user["employeeId"] and user.get("role") != "hr":
        raise HTTPException(status_code=403, detail="無權存取此附件")

    path = storage.to_absolute(attachment["_filePath"])
    if not path.exists():
        raise HTTPException(status_code=404, detail="檔案不存在")
    return FileResponse(path, media_type=attachment["mimeType"], filename=attachment["fileName"])


@router.post("/records/{record_id}/merge", response_model=MergeResult)
def merge_record(record_id: str, user: dict = Depends(get_current_user)):
    """對應 apps-script/Files.gs 的 uploadMergedPdf_()，但合併本身
    （原本在瀏覽器端用 pdf-lib 做）改成在伺服端用 pypdf + Pillow 做——見
    backend/pdf_merge.py。docx/doc 附件不會被合併進 PDF（依規格排除），
    只留在原本的附件資料夾裡。"""
    record = edutrack_db.get_record(record_id)
    if not record:
        raise HTTPException(status_code=404, detail="查無此紀錄")
    if not _can_access_record(record, user):
        raise HTTPException(status_code=403, detail="無權操作此紀錄")

    employee = edutrack_db.get_employee(record["employeeId"]) or {}
    attachments = record.get("attachments", [])
    cover = CoverInfo(
        employee_id=record["employeeId"],
        name=record["employeeName"],
        dept=employee.get("dept", ""),
        position=employee.get("position", ""),
        title=record["title"],
        category_label=category_label(record["category"]),
        training_date=record["trainingDate"],
        total_hours=record["totalHours"],
        status_label=STATUS_LABELS.get(record["status"], record["status"]),
        attachment_names=[a["fileName"] for a in attachments],
    )
    mergeable_paths = [
        storage.to_absolute(a["_filePath"])
        for a in attachments
        if storage.is_pdf(a["fileName"]) or storage.is_image(a["fileName"])
    ]
    merged_bytes = merge_to_pdf(cover, mergeable_paths)

    directory, folder_path = storage.ensure_record_folder(record)
    if not record.get("_folderPath"):
        edutrack_db.set_folder_path(record_id, folder_path)
    filename = f"彙總_{record['employeeId']}_{record['trainingMonth']}_{storage.sanitize_name(record['title'])}.pdf"
    target = directory / filename
    target.write_bytes(merged_bytes)
    edutrack_db.set_merged_pdf_path(record_id, storage.to_relative(target))

    return MergeResult(mergedPdfUrl=f"/api/records/{record_id}/merged-pdf")


@router.get("/records/{record_id}/merged-pdf")
def download_merged_pdf(record_id: str, user: dict = Depends(get_current_user)):
    record = edutrack_db.get_record(record_id)
    if not record:
        raise HTTPException(status_code=404, detail="查無此紀錄")
    if not _can_access_record(record, user):
        raise HTTPException(status_code=403, detail="無權存取此紀錄")

    merged_path = record.get("_mergedPdfPath")
    if not merged_path:
        raise HTTPException(status_code=404, detail="尚未產生彙總 PDF")
    path = storage.to_absolute(merged_path)
    if not path.exists():
        raise HTTPException(status_code=404, detail="檔案不存在")
    return FileResponse(path, media_type="application/pdf", filename=path.name)
