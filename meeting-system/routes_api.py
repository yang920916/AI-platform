import requests
from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse

import admin_audit_logger
import app as meeting
import rag_mirror_client
from session_auth import require_role, role_forbidden_or_login

router = APIRouter()


@router.get("/jobs")
def api_jobs(request: Request):
    user = require_role(request, "meeting:admin")
    if not user:
        return role_forbidden_or_login(request)
    jobs = [dict(job) for job in meeting.list_registered_jobs()]
    for job in jobs:
        payload = meeting.read_run_status_by_id(job.get("run_id", "")) or {}
        try:
            progress_percent = int(payload.get("progress_percent", 0) or 0)
        except (TypeError, ValueError):
            progress_percent = 0
        job["progress_percent"] = max(0, min(100, progress_percent))
        job["stage"] = str(
            payload.get("stage")
            or ("等待可用資源" if job.get("state") == "queued" else "正在處理")
        )
    return JSONResponse(
        {
            "jobs": jobs,
            "active_count": meeting._ACTIVE_JOB_COUNT,
            "waiting_count": meeting._WAITING_JOB_COUNT,
        }
    )


@router.post("/jobs/{run_id}/cancel")
def api_cancel_job(request: Request, run_id: str):
    user = require_role(request, "meeting:user")
    if not user:
        return role_forbidden_or_login(request)
    job = meeting.find_registered_job(run_id)
    if not job:
        return JSONResponse({"detail": "找不到這個工作，可能已經結束。"}, status_code=404)
    is_admin = "meeting:admin" in user.get("roles", [])
    is_owner = job.get("owner_username") == user.get("username")
    if not (is_admin or is_owner):
        return JSONResponse({"detail": "沒有權限取消這個工作。"}, status_code=403)
    meeting.request_job_cancellation(run_id)
    if is_admin and not is_owner:
        # 管理者取消別人的工作才需要留管理日誌——自己取消自己的工作屬於
        # 一般使用者自助操作，不算管理行為。
        admin_audit_logger.log(
            user["username"], "取消他人的分析工作",
            detail=f"run_id={run_id}, 會議={job.get('meeting_title')}, 原本使用者={job.get('owner_username')}",
        )
    return JSONResponse({"ok": True})


@router.get("/runs/{run_id}/status", response_class=HTMLResponse)
def api_run_status(request: Request, run_id: str):
    user = require_role(request, "meeting:user")
    if not user:
        return role_forbidden_or_login(request)
    payload = meeting.read_run_status_by_id(run_id)
    is_admin = "meeting:admin" in user.get("roles", [])
    is_owner = bool(payload) and payload.get("owner_username") == user.get("username")
    if payload and not (is_admin or is_owner):
        return HTMLResponse("", status_code=403)
    stage = str(payload.get("stage") or "尚未開始")
    progress = int(payload.get("progress_percent", 0) or 0)
    message = str(payload.get("message") or "")
    active = meeting.run_stage_is_active(payload) and not meeting.run_was_interrupted(payload)
    return HTMLResponse(meeting.render_pipeline_progress(stage, progress, active, payload, message))


@router.get("/runs/resumable")
def api_resumable(request: Request, previous_run_id: str = ""):
    user = require_role(request, "meeting:user")
    if not user:
        return role_forbidden_or_login(request)
    view = meeting.resumable_run_view(user["username"])
    current_run_id = view["payload"].get("run_id", "")
    previous = (
        meeting.finished_run_status(previous_run_id, user["username"])
        if previous_run_id != current_run_id
        else {}
    )
    return JSONResponse(
        {
            "queue_html": meeting.render_user_queue(user["username"]),
            # 前端上次看到的那一場已經結束、又被下一場接手時，用來補跳完成通知。
            "previous_stage": previous.get("stage") or "",
            "previous_meeting_title": previous.get("meeting_title") or "",
            "has_run": bool(view["payload"]),
            "run_id": view["payload"].get("run_id", ""),
            "status": view["status"],
            "progress": view["progress"],
            "progress_html": view["progress_html"],
            "banner": view["banner"],
            "active": view["active"],
            # stage／meeting_title 給前端 app.js 判斷工作剛結束時要跳哪種
            # 瀏覽器系統通知（完成／失敗／取消）、通知內容要帶哪個會議標題
            # 用，不是給畫面顯示用（畫面顯示走 progress_html）。
            "stage": view["payload"].get("stage") or "",
            "meeting_title": view["payload"].get("meeting_title") or "",
            "audio_duration_seconds": view["payload"].get("audio_duration_seconds") or 0,
        }
    )


@router.get("/internal/user-status")
def api_internal_user_status(request: Request, username: str):
    """給 central-iam 的 /portal 歡迎卡片查詢用，伺服器對伺服器呼叫，不走
    瀏覽器 session——central-iam 沒有這個系統的登入狀態，改用共用密鑰
    驗證（見 app.verify_internal_api_key 的說明）。username 直接來自
    central-iam 那邊登入的帳號名稱，跟這裡 owner_username 的存法是同一個
    字串來源（都是 OIDC 的 preferred_username），不需要另外做身份對應。"""
    if not meeting.verify_internal_api_key(request.headers.get("X-Internal-Api-Key", "")):
        return JSONResponse({"detail": "unauthorized"}, status_code=401)
    payload = meeting.load_run_status_payload(username)
    interrupted = meeting.run_was_interrupted(payload)
    active = meeting.run_stage_is_active(payload) and not interrupted
    return JSONResponse(
        {
            "active": active,
            "interrupted": interrupted,
            "meeting_title": payload.get("meeting_title") or "",
            "stage": payload.get("stage") or "",
            "progress_percent": int(payload.get("progress_percent", 0) or 0),
            "message": meeting.RUN_INTERRUPTED_MESSAGE if interrupted else payload.get("message") or "",
            "updated_at": payload.get("updated_at") or "",
            # 讓 central-iam 能拿這個去查 queue.cases 的排隊序號——run_id
            # 在整場會議的生命週期內都會保留在 run_status 裡（見
            # write_run_status 的 preserved 欄位清單），不是只有排隊中
            # 那個階段才有。
            "run_id": payload.get("run_id") or "",
        }
    )


@router.post("/internal/queue/priority-changed")
async def api_internal_priority_changed(request: Request):
    """插隊交換 priority 生效時，central-iam 呼叫這裡回報「這個案件（用
    run_id 識別）的新 priority 是多少」——由這個系統自己查本地
    _JOB_REGISTRY 記錄的 task_id（見 record_gateway_task_id），逐一呼叫
    Gateway 的 PUT /v2/tasks/{task_id}/priority，同步「已經送出去、還在
    排隊/執行中」的請求；之後這場會議觸發的新 Gateway 呼叫本來就會用
    central-iam 那邊已經交換好的新 priority（下一次 register-case 或
    重新查詢都拿得到），不需要靠這支端點處理。伺服器對伺服器呼叫，用
    共用密鑰驗證，不走瀏覽器 session。找不到本地工作紀錄、或 Gateway
    呼叫失敗都只記 log、回 200，不影響交換本身有沒有生效——交換的權威
    記錄在 central-iam 的 queue.cases，這裡失敗頂多是「已經送出去的那幾個
    請求」來不及套用新順序。"""
    if not meeting.verify_internal_api_key(request.headers.get("X-Internal-Api-Key", "")):
        return JSONResponse({"detail": "unauthorized"}, status_code=401)
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"detail": "invalid json"}, status_code=400)
    run_id = str(body.get("run_id") or "").strip()
    priority = body.get("priority")
    if not run_id or not isinstance(priority, int):
        return JSONResponse({"detail": "missing run_id or priority"}, status_code=400)
    job = meeting.find_registered_job(run_id)
    task_ids = list(job.get("task_ids") or []) if job else []
    if task_ids:
        host, _, api_key = meeting.get_runtime_ollama_settings()
        headers = meeting.build_ollama_headers(api_key)
        base_url = meeting.normalize_ollama_host(host)
        for task_id in task_ids:
            try:
                requests.put(
                    f"{base_url}/v2/tasks/{task_id}/priority",
                    headers=headers,
                    json={"priority": priority},
                    timeout=10,
                )
            except requests.RequestException as exc:
                meeting.log_debug(
                    f"插隊交換：呼叫 Gateway 同步 task {task_id} 新 priority 失敗"
                    f"（不影響交換本身生效）：{exc}"
                )
    return JSONResponse({"ok": True, "synced_task_count": len(task_ids)})


# ── rag-system 反向寫入代理（Phase 2b Slice 2） ──────────────────────
# rag-system 的管理介面讓使用者對 meeting-system 來源的知識做新增/修改/
# 刪除時，實際上是呼叫這三支端點，由 knowledge_records.py 既有函式完成
# 真正的寫入（id 產生、embedding 失效判斷、原子寫入都不重寫），寫完後
# 鏡像與向量更新由寫入後的背景工作處理，來源 API 確認正本後就回覆。用獨立的
# MEETING_KNOWLEDGE_WRITE_API_KEY 驗證（跟其他 /internal/* 唯讀端點共用
# 的 MEETING_INTERNAL_API_KEY 不同金鑰，風險層級不一樣）。


def _knowledge_write_response(message: str, acting_admin: str, action: str, detail: str):
    """正本儲存的結果與稍後才會生效的 RAG 索引狀態分開回報。"""
    if not message.startswith("✅"):
        return JSONResponse({"detail": message}, status_code=400)
    admin_audit_logger.log(acting_admin, action, detail)
    if rag_mirror_client.RAG_MIRROR_ENABLED and rag_mirror_client.RAG_MEETING_SYSTEM_KEY:
        status = "會議系統正本已更新，RAG 索引將在背景同步。"
    else:
        status = "目前無法確認是否已同步到 RAG 索引，請檢查會議系統的同步設定。"
    return JSONResponse({"generation": None, "message": f"{message}。{status}"})


@router.post("/internal/knowledge/{workspace}")
async def api_internal_create_knowledge(workspace: str, request: Request):
    if not meeting.verify_knowledge_write_api_key(request.headers.get("X-Internal-Api-Key", "")):
        return JSONResponse({"detail": "unauthorized"}, status_code=401)
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"detail": "invalid json"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"detail": "invalid json"}, status_code=400)
    acting_admin = str(body.get("acting_admin") or "").strip()
    if not acting_admin:
        return JSONResponse({"detail": "missing acting_admin"}, status_code=400)

    def work():
        records = meeting.load_structured_knowledge(workspace)
        _, _, message, _ = meeting.create_knowledge_record(
            workspace, records,
            body.get("category", ""), body.get("term", ""), body.get("definition", ""),
            body.get("confidence", ""), body.get("status", ""), body.get("reviewer_note", ""),
            "all", embed_inline=False,
        )
        return _knowledge_write_response(
            message, acting_admin, "rag_proxied_create", f"workspace={workspace} term={body.get('term', '')}"
        )

    return await run_in_threadpool(work)


@router.post("/internal/knowledge/{workspace}/bulk")
async def api_internal_create_knowledge_bulk(workspace: str, request: Request):
    """整批儲存檔案段落，寫入後排程一次背景索引同步。"""
    if not meeting.verify_knowledge_write_api_key(request.headers.get("X-Internal-Api-Key", "")):
        return JSONResponse({"detail": "unauthorized"}, status_code=401)
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"detail": "invalid json"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"detail": "invalid json"}, status_code=400)
    acting_admin = str(body.get("acting_admin") or "").strip()
    if not acting_admin:
        return JSONResponse({"detail": "missing acting_admin"}, status_code=400)
    records = body.get("records")
    if not isinstance(records, list):
        return JSONResponse({"detail": "records must be a list"}, status_code=400)

    def work():
        created, message = meeting.create_knowledge_records_bulk(workspace, records)
        return _knowledge_write_response(
            message, acting_admin, "rag_proxied_bulk_create", f"workspace={workspace} count={created}"
        )

    return await run_in_threadpool(work)


@router.patch("/internal/knowledge/{workspace}/{record_id}")
async def api_internal_update_knowledge(workspace: str, record_id: str, request: Request):
    if not meeting.verify_knowledge_write_api_key(request.headers.get("X-Internal-Api-Key", "")):
        return JSONResponse({"detail": "unauthorized"}, status_code=401)
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"detail": "invalid json"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"detail": "invalid json"}, status_code=400)
    acting_admin = str(body.get("acting_admin") or "").strip()
    if not acting_admin:
        return JSONResponse({"detail": "missing acting_admin"}, status_code=400)

    def work():
        records = meeting.load_structured_knowledge(workspace)
        index = meeting.index_of_record_id(records, record_id)
        if index is None:
            return JSONResponse({"detail": "record not found"}, status_code=404)
        selector = meeting.knowledge_choices(records, "all")[index]
        _, _, message, _ = meeting.save_knowledge_detail(
            workspace, records, selector,
            body.get("category", ""), body.get("term", ""), body.get("definition", ""),
            body.get("confidence", ""), body.get("status", ""), body.get("reviewer_note", ""),
            "all", embed_inline=False,
        )
        return _knowledge_write_response(
            message, acting_admin, "rag_proxied_edit", f"workspace={workspace} record_id={record_id}"
        )

    return await run_in_threadpool(work)


@router.delete("/internal/knowledge/{workspace}/{record_id}")
async def api_internal_delete_knowledge(workspace: str, record_id: str, request: Request):
    if not meeting.verify_knowledge_write_api_key(request.headers.get("X-Internal-Api-Key", "")):
        return JSONResponse({"detail": "unauthorized"}, status_code=401)
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"detail": "invalid json"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"detail": "invalid json"}, status_code=400)
    acting_admin = str(body.get("acting_admin") or "").strip()
    if not acting_admin:
        return JSONResponse({"detail": "missing acting_admin"}, status_code=400)

    def work():
        records = meeting.load_structured_knowledge(workspace)
        index = meeting.index_of_record_id(records, record_id)
        if index is None:
            return JSONResponse({"detail": "record not found"}, status_code=404)
        selector = meeting.knowledge_choices(records, "all")[index]
        _, _, _, message, _ = meeting.delete_knowledge_record(workspace, records, selector, "all")
        return _knowledge_write_response(
            message, acting_admin, "rag_proxied_delete", f"workspace={workspace} record_id={record_id}"
        )

    return await run_in_threadpool(work)
