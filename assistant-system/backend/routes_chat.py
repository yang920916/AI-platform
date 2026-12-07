import json
import time
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import answering, button_store, conversation_store, submission_store, suggestion_store, suggestions
from .config import config
from .limits import LimitExceeded, limiter
from .session_auth import is_admin, require_user

router = APIRouter()
# 排隊等運算中心時，至少每隔這麼多秒送一行心跳註解，連線才不會被 Nginx 等代理當成閒置切斷（Nginx 預設 60 秒、我們設 300 秒）。
PING_SECONDS = 10


async def _guarded(slot, user: dict, question: str, history: list, deep: bool):
    """輪到之前先產生排隊進度，輪到才開始回答；不管怎麼結束（完成、出錯、員工關掉視窗），名額一定放掉。"""
    try:
        async for queue_event in slot.wait():
            yield queue_event
        async for event in answering.answer_stream(user, question, history, deep):
            yield event
    except LimitExceeded as exc:
        # limit=True：不是回答出錯（等不到名額），不記進稽核。
        yield {"type": "error", "message": exc.message, "limit": True}
    finally:
        slot.release()


async def _decorate_messages(item: dict, user: dict) -> None:
    """歷史載入時，每則助理回答補上：已送給管理部的狀態（換裝置、重新整理也看得到）與現在該顯示的按鈕（依目前的目錄與你的角色算，
    所以按鈕被停用、權限收回之後，舊回答下面也不會再出現）。任何一步失敗都只是不補，不影響看歷史。"""
    answers = [m for m in item.get("messages", []) if m.get("role") == "assistant"]
    if not answers:
        return
    try:
        statuses = await run_in_threadpool(submission_store.submissions_for, [m["id"] for m in answers], user["subject_id"])
    except Exception:
        statuses = {}
    catalog = None
    if config.db_ready and any(m.get("sources") for m in answers):
        try:
            catalog = await run_in_threadpool(button_store.catalog)
        except Exception:
            catalog = None
    for message in answers:
        message["submission"] = statuses.get(message["id"])
        message["actions"] = (
            await answering.resolve_buttons(user, message.get("sources") or [], message.get("content") or "", catalog) if catalog else []
        )
    # 建議追問只給整段對話的最後一則回答（舊的回答不再顯示）；一樣每次都由 RAG 依你現在的權限重新挑。
    messages = item.get("messages", [])
    last = messages[-1] if messages else None
    if last and last.get("role") == "assistant" and last.get("sources") and last.get("state") in ("grounded", "partial"):
        asked = next((m.get("content", "") for m in reversed(messages[:-1]) if m.get("role") == "user"), "")
        last["followups"] = await suggestions.followups(user["subject_id"], last["sources"], asked)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=2000)
    conversation_id: UUID | None = None
    # 「再想深入一點」：針對同一題開啟思考重新回答。
    deep: bool = False
    # 員工是點了建議問題才問的：帶那顆建議問題的編號（只用來計次與歸因回饋，不影響回答）。
    suggestion_id: UUID | None = None


@router.get("/api/status")
def status(user: dict = Depends(require_user)):
    """畫面用：哪些功能現在可用（不含任何設定值或金鑰）。暫停時 ready 為 false，畫面就不接新問題。"""
    return {
        "ready": config.llm_ready and not config.paused, "paused": config.paused, "is_admin": is_admin(user),
        "rag_ready": config.rag_ready, "suggestions_enabled": config.suggestions_enabled and config.rag_ready,
        "deep_enabled": config.deep_enabled, "general_knowledge_enabled": config.general_knowledge_enabled,
        "retention_days": config.retention_days,
        "privacy_notice": "對話只有你本人看得到；管理者只看不含內容的統計（只有你按「送給管理部」的那一則，內容才會交給管理部）。",
        "backup_notice": "刪除後，舊備份仍可能保留到既有備份輪替完成。",
    }


@router.get("/api/conversations")
async def conversations(user: dict = Depends(require_user)):
    items = await run_in_threadpool(conversation_store.list_conversations, user["subject_id"])
    return {"conversations": items, "retention_days": config.retention_days}


@router.get("/api/conversations/{conversation_id}")
async def conversation(conversation_id: UUID, user: dict = Depends(require_user)):
    item = await run_in_threadpool(conversation_store.get_conversation, str(conversation_id), user["subject_id"])
    if item is None:
        raise HTTPException(status_code=404, detail="找不到對話")
    await _decorate_messages(item, user)
    return item


class RenameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # 長度先放寬到 200 讓請求通過格式檢查，真正的規定（清理後 1～60 字）在下面用說得清楚的訊息回。
    title: str = Field(max_length=200)


@router.patch("/api/conversations/{conversation_id}")
async def rename_conversation(conversation_id: UUID, body: RenameRequest, user: dict = Depends(require_user)):
    """員工改自己對話的名稱（V4-S2）。名稱只有本人看得到；別人的、不存在的一律 404，不洩漏是否存在。"""
    cleaned = conversation_store.clean_title(body.title)
    if not cleaned or len(cleaned) > conversation_store.TITLE_MAX:
        raise HTTPException(status_code=422, detail=f"名稱要 1～{conversation_store.TITLE_MAX} 個字")
    saved = await run_in_threadpool(conversation_store.rename_conversation, str(conversation_id), user["subject_id"], cleaned)
    if saved is None:
        raise HTTPException(status_code=404, detail="找不到對話")
    return {"id": str(conversation_id), "title": saved}


@router.delete("/api/conversations/{conversation_id}")
async def delete_conversation(conversation_id: UUID, user: dict = Depends(require_user)):
    deleted = await run_in_threadpool(conversation_store.delete_conversation, str(conversation_id), user["subject_id"])
    if not deleted:
        raise HTTPException(status_code=404, detail="找不到對話")
    return {"deleted": True}


@router.delete("/api/conversations")
async def delete_all_conversations(user: dict = Depends(require_user)):
    count = await run_in_threadpool(conversation_store.delete_all_conversations, user["subject_id"])
    return {"deleted": count}


class FeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # helpful＝有幫助、not_helpful＝沒幫助、null＝收回自己的評價。
    rating: Literal["helpful", "not_helpful"] | None


@router.put("/api/messages/{message_id}/feedback")
async def message_feedback(message_id: UUID, body: FeedbackRequest, user: dict = Depends(require_user)):
    saved = await run_in_threadpool(conversation_store.set_feedback, str(message_id), user["subject_id"], body.rating)
    if not saved:
        # 別人的回答、不存在的 id、員工自己的問題，一律同樣回 404，不洩漏是否存在。
        raise HTTPException(status_code=404, detail="找不到這則回答")
    return {"feedback": body.rating}


@router.post("/api/chat")
async def chat(body: ChatRequest, user: dict = Depends(require_user)):
    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="請輸入問題")
    user_id = user["subject_id"]
    deep = bool(body.deep) and config.deep_enabled
    # 管理者按了總開關：不接新問題（已經在產生的回答可以跑完），也不建對話。
    if config.paused:
        raise HTTPException(status_code=503, detail="工具間助理暫時停止服務，請稍後再試。")
    # 算力保護（V1-S4）：先檢查再建對話，被擋的問題不會留在紀錄裡。
    try:
        limiter.check(user_id, deep)
    except LimitExceeded as exc:
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
        raise HTTPException(status_code=exc.status, detail=exc.message, headers=headers) from None
    if body.conversation_id:
        conversation_id = str(body.conversation_id)
        history = await run_in_threadpool(conversation_store.history_for_answer, conversation_id, user_id)
        if history is None:
            # 別人的對話與不存在的 id 一律同樣回 404，不洩漏是否存在。
            raise HTTPException(status_code=404, detail="找不到對話")
        if not await run_in_threadpool(conversation_store.append_user_message, conversation_id, user_id, question):
            raise HTTPException(status_code=404, detail="找不到對話")
    else:
        conversation_id = await run_in_threadpool(conversation_store.create_conversation, user_id, question)
        history = []
    suggestion_id = str(body.suggestion_id) if body.suggestion_id else None
    if suggestion_id and config.db_ready:
        try:
            await run_in_threadpool(suggestion_store.record_click, suggestion_id)  # 只加一次次數，不記是誰、問了什麼
        except Exception:
            suggestion_id = None  # 計數失敗不影響提問；沒記到點擊就不歸因回饋

    async def events():
        # 必須是第一個事件，畫面才能立刻把後續串流歸到正確對話。
        yield f"data: {json.dumps({'type': 'conversation', 'id': conversation_id})}\n\n"
        answer_parts: list[str] = []
        citations: list[dict] = []
        progress_events: list[dict] = []
        notice = ""
        state = "unavailable"
        deep_used = False
        collections_searched = 0
        queue_ms = None
        last_sent = time.monotonic()
        started = time.monotonic()
        async for event in _guarded(limiter.slot(user_id, deep), user, question, history, body.deep):
            event_type = event.get("type")
            if event_type == "ping":
                # 排隊等運算中心時的心跳：只是讓連線一直有資料在流（Nginx 等代理會切掉太久沒資料的連線），不是給畫面的事件。
                if time.monotonic() - last_sent >= PING_SECONDS:
                    last_sent = time.monotonic()
                    yield ": keep-alive\n\n"
                continue
            if event_type == "delta":
                answer_parts.append(event.get("text", ""))
            elif event_type == "answer":
                # 自我檢查把找不到依據的句子標上提醒：保存的是標過的整段回答。
                answer_parts = [event.get("text", "")]
            elif event_type == "citations":
                citations = event.get("items", [])
            elif event_type == "progress":
                # 排隊進度只給畫面看，不存進這則回答的處理步驟。
                if event.get("step") != "queue":
                    progress_events.append(event)
                elif event.get("status") == "done":
                    # 自己的深入思考排隊與運算中心的排隊都算進來
                    queue_ms = (queue_ms or 0) + max(0, int(event.get("ms", 0)))
                if event.get("step") == "generate" and event.get("status") == "running":
                    deep_used = bool(event.get("deep"))
                if event.get("step") == "retrieve" and event.get("status") == "done":
                    collections_searched = max(0, int(event.get("collections", 0)))
            elif event_type == "notice":
                notice = event.get("text", "")
            elif event_type == "state":
                state = event.get("value", state)
            elif event_type == "error" and not event.get("limit"):
                await run_in_threadpool(
                    conversation_store.save_audit,
                    conversation_id, user_id, "unavailable", deep_used, collections_searched,
                    int((time.monotonic() - started) * 1000), failed=True, queue_ms=queue_ms,
                )
            elif event_type == "done":
                answer = "".join(answer_parts).strip() or notice.strip()
                if answer:
                    timings = event.get("timings", {})
                    saved = await run_in_threadpool(
                        conversation_store.save_assistant_result,
                        conversation_id, user_id, answer, citations, state, bool(event.get("deep")),
                        {"progress": progress_events, "timings": timings}, collections_searched,
                        max(0, int(timings.get("total_ms", (time.monotonic() - started) * 1000))),
                        first_token_ms=timings.get("first_token_ms"), queue_ms=queue_ms, suggestion_id=suggestion_id,
                    )
                    # 畫面要用這則回答的 id 才能送「有幫助／沒幫助」；沒保存成功就沒有，畫面也就不顯示按鈕。
                    if isinstance(saved, str):
                        event = {**event, "message_id": saved}
            # reasoning 只往前端送，這裡刻意完全不收集、不記錄。
            last_sent = time.monotonic()
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        events(), media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
