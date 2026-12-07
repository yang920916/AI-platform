"""P1-P6 新 API；舊 routes_employee/routes_hr 保留，確保既有流程不變。"""

import re
import secrets
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, File, Header, HTTPException, UploadFile

from backend import advanced_db, mail_sender, notification_client, storage
from backend.config import config
from backend.calc import gen_id
from backend.database import edutrack_db
from backend.schemas import (
    AttachmentMeta, MailEnqueueBody, MailReportBody, MailWorkerBody,
    MarkNotificationsBody, Notification, ReviewLog, ReviewRecordsBody,
    SubmissionInput, TrainingRecord, MisSyncBody,
)
from backend.session_auth import get_current_user, require_hr

router = APIRouter(prefix="/api")


def employee(user: dict) -> dict:
    row = edutrack_db.get_employee(user["employeeId"])
    if not row:
        raise HTTPException(status_code=404, detail="查無員工資料")
    return row


def require_mail_enabled() -> None:
    """寄送訓練時數尚未啟用時，整組 /api/mail/* 當作不存在（見 config.mail_enabled）。"""
    if not config.mail_enabled:
        raise HTTPException(status_code=404, detail="寄送訓練時數功能尚未啟用")


@router.get("/settings")
def get_settings(user: dict = Depends(get_current_user)):
    # mailEnabled 讓前端決定要不要顯示「寄送訓練時數」，開關只有後端一處。
    return {**advanced_db.settings(), "mailEnabled": config.mail_enabled}


@router.get("/profile")
def get_profile(user: dict = Depends(get_current_user)):
    return employee(user)


@router.post("/submissions", response_model=list[TrainingRecord])
def submit_submission(
    body: SubmissionInput,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_current_user),
):
    try:
        rows = advanced_db.create_submission(
            employee(user), body.submissionId, [line.model_dump() for line in body.lines]
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    background_tasks.add_task(notification_client.notify_submission_requested, rows)
    return [TrainingRecord(**row) for row in rows]


@router.post("/submissions/{submission_id}/attachments/{category}", response_model=AttachmentMeta)
async def upload_submission_attachment(
    submission_id: str, category: str, file: UploadFile = File(...),
    user: dict = Depends(get_current_user),
):
    if category not in advanced_db.SUBMIT_CATEGORIES:
        raise HTTPException(status_code=400, detail="不支援的附件類別")
    if not re.fullmatch(r"S-[A-Za-z0-9-]{6,60}", submission_id):
        raise HTTPException(status_code=400, detail="申報單編號不正確")
    with edutrack_db.connect() as conn:
        if conn.execute("SELECT 1 FROM training_records WHERE submission_id=?", (submission_id,)).fetchone():
            raise HTTPException(status_code=409, detail="此申報單已送出")
        count = conn.execute(
            "SELECT COUNT(*) n FROM attachments WHERE submission_id=? AND category=? AND employee_id=?",
            (submission_id, category, user["employeeId"]),
        ).fetchone()["n"]
        if count >= 10:
            raise HTTPException(status_code=400, detail="每個類別最多 10 份附件")
    content = await file.read()
    filename = storage.safe_upload_filename(file.filename or "attachment")
    storage.validate_upload(filename, len(content))
    directory = storage.submission_dir(user["employeeId"], submission_id, category)
    saved = storage.save_bytes(directory, filename, content)
    attachment_id = gen_id("A")
    now = datetime.now(timezone.utc).isoformat()
    with edutrack_db.connect() as conn:
        conn.execute(
            """INSERT INTO attachments
               (attachment_id,record_id,employee_id,file_name,mime_type,size_kb,file_path,uploaded_at,submission_id,category)
               VALUES (?,NULL,?,?,?,?,?,?,?,?)""",
            (attachment_id, user["employeeId"], filename, file.content_type or "application/octet-stream",
             round(len(content) / 1024), storage.to_relative(saved), now, submission_id, category),
        )
        row = conn.execute("SELECT * FROM attachments WHERE attachment_id=?", (attachment_id,)).fetchone()
    return AttachmentMeta(**edutrack_db._row_to_attachment(row))


@router.get("/submissions/{key}", response_model=list[TrainingRecord])
def get_submission(key: str, user: dict = Depends(get_current_user)):
    rows = advanced_db.get_submission(key)
    if not rows:
        raise HTTPException(status_code=404, detail="查無申報單")
    if user.get("role") != "hr" and any(r["employeeId"] != user["employeeId"] for r in rows):
        raise HTTPException(status_code=403, detail="無權存取此申報單")
    return [TrainingRecord(**r) for r in rows]


@router.post("/records/review-batch", response_model=list[TrainingRecord])
def review_batch(
    body: ReviewRecordsBody,
    background_tasks: BackgroundTasks,
    user: dict = Depends(require_hr),
):
    try:
        rows = advanced_db.review_records(
            [d.model_dump() for d in body.decisions], employee(user)
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    background_tasks.add_task(notification_client.notify_review_results, rows)
    return [TrainingRecord(**r) for r in rows]


@router.get("/review-logs", response_model=list[ReviewLog])
def review_logs(user: dict = Depends(require_hr)):
    return [ReviewLog(**r) for r in advanced_db.list_review_logs()]


@router.get("/notifications", response_model=list[Notification])
def notifications(user: dict = Depends(get_current_user)):
    return [Notification(**r) for r in advanced_db.list_notifications(user["employeeId"])]


@router.post("/notifications/read")
def notifications_read(body: MarkNotificationsBody, user: dict = Depends(get_current_user)):
    advanced_db.mark_notifications(user["employeeId"], body.ids)
    return {"ok": True}


@router.post("/mis/sync")
def mis_sync_file(body: MisSyncBody, user: dict = Depends(require_hr)):
    try:
        return advanced_db.mis_sync(body.rows, "file", user["employeeId"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/mis/runs")
def mis_runs(user: dict = Depends(require_hr)):
    return advanced_db.mis_runs()


@router.post("/mis/push")
def mis_push(body: MisSyncBody, x_service_token: str = Header(default="")):
    if not config.mis_service_token or not secrets.compare_digest(x_service_token, config.mis_service_token):
        raise HTTPException(status_code=403, detail="MIS 服務金鑰錯誤或未啟用")
    try:
        return advanced_db.mis_sync(body.rows, "push", "MIS")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/mail/enqueue", dependencies=[Depends(require_mail_enabled)])
def enqueue_mail(body: MailEnqueueBody, background_tasks: BackgroundTasks, user: dict = Depends(require_hr)):
    try:
        result = advanced_db.mail_enqueue(body.model_dump(), employee(user))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # 直接寄送模式：排入後立刻在背景寄出（前端每 4 秒更新進度）
    if result.get("queued") and mail_sender.direct_enabled():
        background_tasks.add_task(mail_sender.drain)
    return result


@router.get("/mail/batches", dependencies=[Depends(require_mail_enabled)])
def list_mail_batches(user: dict = Depends(require_hr)):
    return advanced_db.mail_batches(user["employeeId"])


@router.get("/mail/queue/{batch_id}", dependencies=[Depends(require_mail_enabled)])
def list_mail_queue(batch_id: str, user: dict = Depends(require_hr)):
    return advanced_db.mail_rows(batch_id, user["employeeId"])


@router.post("/mail/requeue/{batch_id}", dependencies=[Depends(require_mail_enabled)])
def requeue_mail(batch_id: str, background_tasks: BackgroundTasks, user: dict = Depends(require_hr)):
    me = employee(user)
    sender_email = str(me.get("email") or "").strip().lower()
    with edutrack_db.connect() as conn:
        legacy = conn.execute(
            """SELECT COUNT(*) n FROM mail_queue
               WHERE batch_id=? AND requested_by=? AND status='failed' AND html_body<>'' AND from_email=''""",
            (batch_id, user["employeeId"]),
        ).fetchone()["n"]
        # 舊版排入的信沒有寄件人：重寄時以「現在按重寄的人」補上；他沒有 Email 就不能補
        fixed_sender = config.mail_sender_mode == "fixed" and bool(config.mail_fixed_from)
        if legacy and not fixed_sender and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", sender_email):
            raise HTTPException(
                status_code=400,
                detail="這批信是舊版排入、沒有寄件人，重寄會以您的名冊信箱為寄件人，但您的名冊沒有（或格式不正確的）Email，請先補上",
            )
        cur = conn.execute(
            """UPDATE mail_queue SET status='queued',attempts=0,error_message='',updated_at=?,
               from_email=CASE WHEN from_email='' THEN ? ELSE from_email END,
               from_name=CASE WHEN from_email='' THEN ? ELSE from_name END
               WHERE batch_id=? AND requested_by=? AND status='failed' AND html_body<>''""",
            (advanced_db.now_iso(), sender_email, me.get("name") or user["employeeId"], batch_id, user["employeeId"]),
        )
    if cur.rowcount and mail_sender.direct_enabled():
        background_tasks.add_task(mail_sender.drain)
    return {"requeued": cur.rowcount, "unrecoverable": 0}


@router.post("/mail/cancel/{batch_id}", dependencies=[Depends(require_mail_enabled)])
def cancel_mail(batch_id: str, user: dict = Depends(require_hr)):
    with edutrack_db.connect() as conn:
        in_flight = conn.execute(
            "SELECT COUNT(*) n FROM mail_queue WHERE batch_id=? AND requested_by=? AND status='sending'",
            (batch_id, user["employeeId"]),
        ).fetchone()["n"]
        cur = conn.execute(
            """UPDATE mail_queue SET status='cancelled',html_body='',text_body='',updated_at=?
               WHERE batch_id=? AND requested_by=? AND status='queued'""",
            (advanced_db.now_iso(), batch_id, user["employeeId"]),
        )
    return {"cancelled": cur.rowcount, "inFlight": in_flight}


@router.get("/mail/status", dependencies=[Depends(require_mail_enabled)])
def mail_status(background_tasks: BackgroundTasks, user: dict = Depends(require_hr)):
    with edutrack_db.connect() as conn:
        rows = conn.execute("SELECT status,COUNT(*) n FROM mail_queue GROUP BY status").fetchall()
        last = conn.execute("SELECT value FROM settings WHERE key='mailSender'").fetchone()
        seen = conn.execute("SELECT value FROM settings WHERE key='mailWorkerLastSeen'").fetchone()
    counts = {r["status"]: r["n"] for r in rows}
    direct = config.mail_delivery == "direct"
    problem = mail_sender.config_problem()
    if direct and mail_sender.direct_enabled() and not problem and (counts.get("queued") or counts.get("sending")):
        # 重啟或當機後留在佇列的信：HR 看狀態時順手接著寄（同一時間只會有一個在寄）
        background_tasks.add_task(mail_sender.drain)
    return {"delivery": "direct" if direct else "worker", "directReady": direct and not problem,
            "directProblem": problem, "senderMode": config.mail_sender_mode,
            "fixedFrom": config.mail_fixed_from if config.mail_sender_mode == "fixed" else "",
            "fixedFromName": config.mail_fixed_from_name if config.mail_sender_mode == "fixed" else "",
            "workerEnabled": (direct and not problem) if direct else bool(config.mail_worker_token),
            "lastSeenAt": advanced_db.now_iso() if direct and not problem else (seen["value"] if seen else ""),
            "sender": last["value"] if last else "",
            "appUrl": advanced_db.settings().get("mailAppUrl", ""), "timeoutMinutes": 15, "maxAttempts": 3,
            "queued": counts.get("queued", 0), "sending": counts.get("sending", 0), "failed": counts.get("failed", 0)}


def require_worker(token: str) -> None:
    if config.mail_delivery == "direct":
        # 直接寄送模式由後端自己寄，避免取件程式與後端同時處理同一個佇列
        raise HTTPException(status_code=403, detail="已設為直接寄送，取件介面停用")
    if not config.mail_worker_token or not secrets.compare_digest(token or "", config.mail_worker_token):
        raise HTTPException(status_code=403, detail="服務金鑰錯誤或未啟用")


@router.post("/mail/worker/claim", dependencies=[Depends(require_mail_enabled)])
def worker_claim(body: MailWorkerBody):
    require_worker(body.token)
    limit = max(0, min(50, body.limit))
    now = advanced_db.now_iso()
    stale = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()
    claimed = []
    with edutrack_db.connect() as conn:
        advanced_db.mark_mail_worker_seen(conn)
        conn.execute(
            """UPDATE mail_queue SET status=CASE WHEN attempts>=3 THEN 'failed' ELSE 'queued' END,
               error_message=CASE WHEN attempts>=3 THEN '取件逾時' ELSE error_message END,claim_id='',updated_at=?
               WHERE status='sending' AND claimed_at<?""", (now, stale),
        )
        rows = conn.execute(
            """SELECT * FROM mail_queue WHERE status='queued'
               ORDER BY is_test DESC,created_at FOR UPDATE SKIP LOCKED LIMIT ?""", (limit,)
        ).fetchall()
        for row in rows:
            claim_id = secrets.token_urlsafe(18)
            conn.execute(
                "UPDATE mail_queue SET status='sending',claimed_at=?,claim_id=?,attempts=attempts+1,updated_at=? WHERE mail_id=?",
                (now, claim_id, now, row["mail_id"]),
            )
            # fromEmail／fromName＝按下寄送的操作者本人（排入當下取名冊）；舊信為空字串
            claimed.append({"mailId": row["mail_id"], "claimId": claim_id,
                            "fromEmail": row.get("from_email") or "", "fromName": row.get("from_name") or "",
                            "toEmail": row["to_email"],
                            "toName": row["employee_name"], "subject": row["subject"],
                            "html": row["html_body"], "text": row["text_body"],
                            "isTest": bool(row["is_test"]), "attempts": int(row["attempts"] or 0) + 1})
        remaining = conn.execute(
            "SELECT COUNT(*) n FROM mail_queue WHERE status='queued'"
        ).fetchone()["n"]
    return {"mails": claimed, "remaining": remaining, "serverTime": now}


@router.post("/mail/worker/report", dependencies=[Depends(require_mail_enabled)])
def worker_report(body: MailReportBody):
    require_worker(body.token)
    if not body.results or len(body.results) > 100:
        raise HTTPException(status_code=400, detail="回報筆數須為 1–100")
    sent = failed = 0
    ignored = []
    with edutrack_db.connect() as conn:
        advanced_db.mark_mail_worker_seen(conn)
        for result in body.results:
            row = conn.execute(
                "SELECT * FROM mail_queue WHERE mail_id=? FOR UPDATE", (result.mailId,),
            ).fetchone()
            if not row:
                ignored.append({"mailId": result.mailId, "reason": "not_found"})
                continue
            if row["status"] != "sending":
                ignored.append({"mailId": result.mailId, "reason": "not_sending"})
                continue
            if not secrets.compare_digest(str(row["claim_id"] or ""), result.claimId):
                ignored.append({"mailId": result.mailId, "reason": "claim_mismatch"})
                continue
            now = advanced_db.now_iso()
            if result.ok:
                conn.execute(
                    """UPDATE mail_queue SET status='sent',sent_at=?,html_body='',text_body='',
                       error_message='',claim_id='',updated_at=? WHERE mail_id=?""", (now, now, result.mailId),
                )
                sent += 1
            else:
                conn.execute(
                    "UPDATE mail_queue SET status='failed',error_message=?,claim_id='',updated_at=? WHERE mail_id=?",
                    (result.error[:1000], now, result.mailId),
                )
                failed += 1
    return {"updated": sent + failed, "sent": sent, "failed": failed, "ignored": ignored}
