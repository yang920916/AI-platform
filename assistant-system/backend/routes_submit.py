"""助理代送的路由（V2）：員工預覽、確認送出；管理者看送出紀錄。

員工只能對自己對話裡的回答操作（別人的、不存在的 id 一律 404）；送出的內容永遠由伺服器從資料庫的本人對話組出來。
管理者的送出紀錄只有員工自己確認送出的那一則，不含其他任何對話。
"""

import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import departments, submission_store, submissions, todo_client
from .config import config
from .routes_admin import require_admin
from .session_auth import require_user

router = APIRouter()
log = logging.getLogger("assistant.submit")

ALREADY_MESSAGE = "這一題已經送給管理部了。"
NOT_ELIGIBLE_MESSAGE = "這則回答有查到公司資料，不需要送給管理部；如果覺得答得不對，請按「沒幫助」。"


async def _own_message(message_id: UUID, user: dict) -> dict:
    info = await run_in_threadpool(submission_store.message_for_submit, str(message_id), user["subject_id"])
    if info is None:
        # 別人的回答、不存在的 id、員工自己的問題，一律同樣回 404，不洩漏是否存在。
        raise HTTPException(status_code=404, detail="找不到這則回答")
    return info


@router.get("/api/messages/{message_id}/submission")
async def preview(message_id: UUID, user: dict = Depends(require_user)):
    """預覽：員工按「把這題送給管理部」時先看到的完整內容與目前的送出狀態。"""
    info = await _own_message(message_id, user)
    row = await run_in_threadpool(submission_store.get_by_message, str(message_id), user["subject_id"])
    eligible = submissions.eligible(info["state"]) and bool(info["question"])
    options = await departments.choices() if eligible and config.todo_ready and (not row or row["status"] != "sent") else None
    return {
        "eligible": eligible,
        "ready": config.todo_ready,
        "preview": submissions.build_preview(user, info),
        "submission": submissions.public_submission(row),
        "departments": list(options.values()) if options else [],
    }


class SubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # 員工自己寫的補充說明（選填）。問題與助理的查詢結果不從畫面收，一律由伺服器從本人對話組出來。
    note: str = Field(default="", max_length=submissions.NOTE_MAX)
    department_id: UUID | None = None


@router.post("/api/messages/{message_id}/submission")
async def submit(message_id: UUID, body: SubmitRequest, user: dict = Depends(require_user)):
    info = await _own_message(message_id, user)
    if not submissions.eligible(info["state"]) or not info["question"]:
        raise HTTPException(status_code=409, detail=NOT_ELIGIBLE_MESSAGE)
    user_id = user["subject_id"]
    existing = await run_in_threadpool(submission_store.get_by_message, str(message_id), user_id)
    if existing and existing["status"] == "sent":
        return {"status": "sent", "sent_at": existing["sent_at"], "already": True}
    if not config.todo_ready:
        raise HTTPException(status_code=503, detail="管理部的待辦系統還沒有設定好，暫時不能送出。請洽管理部。")
    # 沒有每日次數上限（使用者決定拿掉）：同一則回答只會有一張卡片（重送沿用同一個編號），所以不會因為重按而洗版。
    department = None
    if body.department_id is not None:
        options = await departments.choices()
        if options is None:
            raise HTTPException(status_code=503, detail="目前無法確認部門。請稍後再試，或清空部門後送出。")
        department = options.get(str(body.department_id))
        if department is None:
            raise HTTPException(status_code=422, detail="這個部門已不在組織清單中，請清空部門或重新開啟預覽。")
    preview_data = submissions.build_preview(user, info)
    row = await run_in_threadpool(
        lambda: submission_store.start_attempt(
            user_id=user_id, username=preview_data["username"], display_name=preview_data["submitter"], message_id=str(message_id),
            question=preview_data["question"][:2000], note=submissions.clean_note(body.note), result=preview_data["result"],
            suggested_department=department["path"] if department else "",
        )
    )
    if row["status"] == "sent":  # 同一則兩個請求同時進來，另一個已經送成了
        return {"status": "sent", "sent_at": row["sent_at"], "already": True}
    payload = {
        "submission_id": row["id"],
        "user": {"username": row["username"], "name": row["display_name"]},
        "question": row["question"], "note": row["note"], "result": row["result"],
    }
    if department:
        payload["suggested_department"] = department
    try:
        sent = await todo_client.submit(payload)
    except todo_client.TodoUnavailable as exc:
        await run_in_threadpool(submission_store.mark_failed, row["id"], str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from None
    except Exception:  # 不讓任何意外變成看不懂的錯誤，也不記問題文字
        log.exception("assistant submission failed")
        await run_in_threadpool(submission_store.mark_failed, row["id"], "送出時發生未預期的錯誤")
        raise HTTPException(status_code=502, detail="送出時發生未預期的錯誤，這次沒有送成。請稍後再試。") from None
    done = await run_in_threadpool(
        submission_store.mark_sent, row["id"], sent["card_id"], sent["board_id"], sent["board_title"], sent["suggested_department"],
    )
    return {"status": "sent", "sent_at": done["sent_at"], "already": False}


@router.get("/api/admin/submissions")
async def admin_submissions(
    status: str | None = Query(default=None, pattern="^(sent|failed)$"),
    days: int = Query(default=30, ge=0, le=3650),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=100000),
    _admin: dict = Depends(require_admin),
):
    """後台「送出紀錄」：只有員工自己按「確認送出」的那一則。days=0 就是不限期間。"""
    try:
        result = await run_in_threadpool(submission_store.list_for_admin, status, days, limit, offset)
    except Exception:
        log.exception("listing submissions failed")
        raise HTTPException(status_code=503, detail="送出紀錄暫時查不到，請稍後再試。") from None
    pending = [item["id"] for item in result["items"] if item["status"] == "sent" and not item["todo_card_deleted_at"]]
    deleted = await todo_client.deleted_cards(pending)
    if deleted:
        try:
            recorded = await run_in_threadpool(submission_store.record_deleted_cards, deleted)
        except Exception:
            log.exception("recording deleted submission cards failed")
        else:
            for item in result["items"]:
                if item["id"] in recorded:
                    item["todo_card_deleted_at"] = recorded[item["id"]]
    return {**result, "todo_public_port": config.todo_public_port, "retention_days": config.submission_retention_days}
