"""學習（管理部知識庫）的 API：只有管理部（TODO:admin）。

看學習紀錄與知識條目、設定每日學習（開關、時間、排除的看板）、手動學習（初次學習、立即學習）、重新推送到 RAG、測試連線。
學習與整理都不改看板、不寫操作歷史、不加看板修訂號；知識條目的正本在這裡，管理者的整理主要在 RAG（透過 /internal/knowledge 回送）。
"""

from fastapi import APIRouter, Depends

from . import knowledge_admin, knowledge_store as store
from . import learning_jobs, learning_scheduler, llm, rag_client, schemas
from .config import config
from .database import cursor, transaction
from .errors import ApiError
from .session_auth import require_admin
from .tx import actor_from_session

router = APIRouter(prefix="/api/learning")


def _boards() -> list[dict]:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT id, title FROM boards ORDER BY position, id")
        return [{"id": row["id"], "title": row["title"]} for row in cur.fetchall()]


@router.get("/status")
def status(_admin: dict = Depends(require_admin)):
    """學習頁最上面的狀態：設定、LLM 與 RAG 設好了沒、知識條目的數量、進行中的工作、下一次什麼時候學。"""
    from datetime import datetime, timezone

    settings = store.get_settings()
    runs = store.list_runs(1)
    next_run = learning_scheduler.next_run_at(datetime.now(timezone.utc), settings["runTime"]).isoformat() if settings["enabled"] else None
    return {
        "settings": settings,
        "llm": llm.settings_view(),
        "rag": {"configured": config.rag_active, "state": store.rag_state(), "knowledgeWriteConfigured": bool(config.knowledge_write_key)},
        "counts": store.counts(),
        "activeRun": store.active_run(),
        "latestRun": runs[0] if runs else None,
        "nextRunAt": next_run,
        "boards": _boards(),
        "kinds": store.KIND_LABELS,
    }


@router.put("/settings")
def put_settings(body: schemas.LearningSettings, user: dict = Depends(require_admin)):
    return store.save_settings(body.enabled, body.runTime, body.excludedBoardIds, actor_from_session(user)["username"])


@router.post("/run", status_code=202)
def run_learning(body: schemas.LearningRun, user: dict = Depends(require_admin)):
    """初次學習（從頭把現有的看板、留言與附件整理進知識庫）或立即學習（從上次學到的地方接著學，補跑用）。在背景執行。"""
    actor = actor_from_session(user)
    return {"run": learning_jobs.start(body.kind, "user", actor["username"], actor["name"])}


@router.get("/runs")
def runs(before: int | None = None, limit: int = 30, _admin: dict = Depends(require_admin)):
    return {"runs": store.list_runs(limit, before)}


@router.get("/runs/{run_id}")
def run_detail(run_id: int, _admin: dict = Depends(require_admin)):
    run = store.get_run(run_id)
    if run is None:
        raise ApiError("找不到這次學習", 404)
    return {"run": run, "items": store.list_items(run_id)}


@router.get("/admin-log")
def admin_log(limit: int = 60, _admin: dict = Depends(require_admin)):
    """管理者在 RAG 做的整理（沒有對應的學習工作）。"""
    return {"items": store.list_admin_items(limit)}


@router.get("/entries")
def entries(kind: str = "", state: str = "", managed: str = "", q: str = "", limit: int = 100, offset: int = 0, _admin: dict = Depends(require_admin)):
    return store.list_entries(kind=kind or None, state=state or None, managed=managed or None, query=q, limit=limit, offset=offset)


@router.post("/entries/{entry_id}/state")
def entry_state(entry_id: int, body: schemas.LearningEntryState, user: dict = Depends(require_admin)):
    """重新啟用（或停用）一條知識：管理者在 RAG 停用的條目，RAG 上就看不到了，要在這裡重新啟用。"""
    try:
        return knowledge_admin.set_state_from_page(entry_id, body.state, actor_from_session(user)["username"])
    except knowledge_admin.AdminError as error:
        raise ApiError(str(error), error.status) from None


@router.post("/rag/push")
def rag_push(body: schemas.LearningPush | None = None, _admin: dict = Depends(require_admin)):
    """重新把使用中的條目整份推送到 RAG（也用來「先建立空的知識庫」，好讓管理者先設好權限再開始學習）。
    force＝內容沒變也重送新的一版（RAG 那邊建索引失敗或卡住時用）。"""
    result = rag_client.push_now(force=bool(body and body.force))
    return {"ok": result.ok, "generation": result.generation, "message": result.message, "skipped": result.skipped, "state": store.rag_state()}


@router.post("/rag/test")
def rag_test(_admin: dict = Depends(require_admin)):
    """測試連線：只問一次這個知識庫在 RAG 的狀態，不寫任何資料。"""
    return rag_client.check_connection()
