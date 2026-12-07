"""Phase 4 (RAG知識庫部門權限管理企劃書 V0.4 §五 5.4)：meeting-system（或任何
其他已被central-iam核發assertion的子系統）代表自己的登入使用者查詢
rag-system，而不是像/v1/collections/*那樣只證明「呼叫者是哪個系統」。每個
路由都用require_user_assertion（同時驗證X-System-Key＋Bearer assertion），
回傳的dict鍵名跟session_auth.py一致，所以permissions.can_view/can_edit可以
直接重用，判斷邏輯只有一份。

使用者不需要持有 rag 角色（見 user_assertion_auth.require_user_assertion）：
查詢資格是「呼叫系統被授權」加上「使用者看得到」，不是「使用者有 rag 角色」。"""

from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query

from . import collections_repo, database, folders_repo, permissions, query_service, suggestions_repo
from .schemas import MultiQueryRequest, MultiQueryResponse, UserQueryResponse
from .user_assertion_auth import require_user_assertion

router = APIRouter(prefix="/v1/me", tags=["me"])

MAX_SUGGESTIONS = 200
MAX_SUGGESTION_DOCS = 20
SUGGESTION_POOL = 300
MAX_QUERY_CHARS = 60


def _visible_collections(user: dict) -> list:
    """這個使用者「資格（子系統被授權）＋觀看權」都過的知識庫。每次呼叫都重新判斷，不快取：
    權限被收回之後，下一次請求就看不到（工具間助理 V1-S6-07）。"""
    with database.db() as conn:
        rows = collections_repo.list_collections_for_client(
            conn, user["client_system"], user["subject_id"], permissions.department_chain(user),
        )
    return [row for row in rows if permissions.can_view(user, row)]


def query_terms(text: str) -> list[str]:
    """輸入預測用的比對詞：中文沒有空白可切，所以每個空白分隔的片段取連續兩字（一字的片段就用它自己）。"""
    terms: list[str] = []
    for piece in text.lower().split():
        if len(piece) <= 2:
            candidates = [piece]
        else:
            candidates = [piece[index : index + 2] for index in range(len(piece) - 1)]
        for candidate in candidates:
            if candidate not in terms:
                terms.append(candidate)
    return terms[:12]


@router.get("/collections")
def list_my_collections(user: dict = Depends(require_user_assertion)):
    with database.db() as conn:
        rows = collections_repo.list_collections_for_client(
            conn, user["client_system"], user["subject_id"], permissions.department_chain(user),
        )
    visible = [row for row in rows if permissions.can_view(user, row)]
    with database.db() as conn:
        by_id = folders_repo.index_folders(folders_repo.list_folders(conn))
        counts = collections_repo.count_active_documents(conn, [row.id for row in visible])
    return {
        "collections": [
            {
                "collection_id": str(row.id), "system": row.system, "collection_key": row.collection_key,
                "folder_id": str(row.folder_id) if row.folder_id else None,
                "folder_path": folders_repo.folder_path(row.folder_id, by_id),
                # 給挑選畫面（工具間助理的按鈕目錄）用：來源系統自己認得的名稱（例如會議的工作區名稱）與文件數
                "origin_ref": getattr(row, "origin_ref", None) or "", "write_mode": getattr(row, "write_mode", None) or "",
                "document_count": counts.get(str(row.id), 0),
            }
            for row in visible
        ]
    }


@router.post("/suggestions")
def my_suggestions(body: dict = Body(default={}), user: dict = Depends(require_user_assertion)):
    """建議問題（工具間助理 V1-S6-04／05／06／07）。只回「使用者看得到、且該子系統有資格查詢」的知識庫裡、
    目前仍然有效（文件還在、內容沒改）的問題，順序隨機。
      limit  最多幾個（預設 30、上限 200）
      q      員工正在輸入的文字：只回問題文字含相近詞的，依吻合程度排序（只比對現成清單，不呼叫 AI）
      docs   只要這幾份文件的 [{"collection_id","external_ref"}]（回答後的追問用，最多 20 份）
    範圍外的知識庫／文件一律靜默忽略，不洩漏它是否存在。"""
    try:
        limit = min(max(int(body.get("limit") or 30), 1), MAX_SUGGESTIONS)
    except (TypeError, ValueError):
        limit = 30
    query = str(body.get("q") or "").strip()[:MAX_QUERY_CHARS]
    visible = _visible_collections(user)
    visible_ids = {str(row.id) for row in visible}

    docs: list[tuple[str, str]] = []
    raw_docs = body.get("docs")
    if isinstance(raw_docs, list):
        for item in raw_docs[:MAX_SUGGESTION_DOCS]:
            if isinstance(item, dict) and str(item.get("collection_id")) in visible_ids and item.get("external_ref"):
                docs.append((str(item["collection_id"]), str(item["external_ref"])))
        if not docs:
            return {"suggestions": []}  # 指定了文件但都不在範圍內：不能退回「全部」
    terms = query_terms(query) if query else []

    with database.db() as conn:
        rows = suggestions_repo.list_for_collections(
            conn, [row.id for row in visible], docs=docs or None, terms=terms or None,
            limit=SUGGESTION_POOL if terms else limit,
        )
    if terms:
        need = 1 if len(terms) <= 2 else 2
        scored = []
        for row in rows:
            lowered = row.question.lower()
            hits = sum(1 for term in terms if term in lowered)
            if hits >= need:
                scored.append((hits, row))
        scored.sort(key=lambda pair: -pair[0])  # 同分維持隨機順序（排序是穩定的）
        rows = [row for _hits, row in scored[:limit]]
    return {
        "suggestions": [
            {
                "id": str(row.id), "question": row.question, "collection_id": str(row.collection_id),
                "external_ref": row.external_ref, "title": query_service._title_of(row.metadata, row.external_ref),
            }
            for row in rows
        ]
    }


def _viewable_collection(collection_id: UUID, user: dict, not_found: str):
    """子系統資格（403）→ 觀看權（404，跟「根本不存在」看不出差異）。查詢、查看原文、文件清單共用同一套。"""
    with database.db() as conn:
        row = collections_repo.get_collection_permission_context_by_id(
            conn, collection_id, user["subject_id"], permissions.department_chain(user), user["client_system"],
        )
    if row is None or not row.client_allowed:
        raise HTTPException(status_code=403, detail="這個子系統沒有被授權查詢這個知識庫")
    if not permissions.can_view(user, row):
        raise HTTPException(status_code=404, detail=not_found)
    return row


MAX_PICKER_DOCUMENTS = 500
MAX_PICKER_SCAN = 5000


@router.get("/collections/{collection_id}/documents")
def list_my_documents(
    collection_id: UUID, q: str = Query(default="", max_length=100), ref: list[str] = Query(default=[], max_length=50),
    limit: int = Query(default=MAX_PICKER_DOCUMENTS, ge=1, le=MAX_PICKER_DOCUMENTS), user: dict = Depends(require_user_assertion),
):
    """文件「挑選清單」（工具間助理的按鈕目錄）：只有文件編號與標題，沒有內容。權限與查看原文相同。
      q    標題或編號含這串字才列（不分大小寫）
      ref  只要這幾份（可重複，最多 50 份）：用來把已經綁好的文件編號換成標題
    truncated＝符合的比 limit 多，請輸入關鍵字縮小範圍。"""
    _viewable_collection(collection_id, user, "collection not found")
    with database.db() as conn:
        rows = collections_repo.list_active_documents(conn, collection_id, MAX_PICKER_SCAN)
    wanted = set(ref)
    needle = q.strip().lower()
    documents = []
    for row in rows:
        title = query_service._title_of(row.metadata, row.external_ref)
        if wanted and row.external_ref not in wanted:
            continue
        if needle and needle not in title.lower() and needle not in row.external_ref.lower():
            continue
        documents.append({"external_ref": row.external_ref, "title": title})
    documents.sort(key=lambda item: (item["title"].lower(), item["external_ref"]))
    return {"documents": documents[:limit], "truncated": len(documents) > limit}


@router.get("/collections/{collection_id}/documents/{external_ref:path}")
def read_my_document(collection_id: UUID, external_ref: str, user: dict = Depends(require_user_assertion)):
    """「查看原文」（工具間助理 V1-S6-11）：回傳使用者看得到的那份文件的全文。權限與查詢同一套：先過子系統資格
    （403），再過觀看權（404，跟「根本不存在」看不出差異）；文件不在目前版本裡也是 404。"""
    row = _viewable_collection(collection_id, user, "document not found")
    with database.db() as conn:
        document = collections_repo.get_active_document(conn, collection_id, external_ref)
        if document is not None:
            collections_repo.insert_query_audit_log(
                conn, request_id=None, client_system=user["client_system"], subject_id=user["subject_id"],
                department_snapshot=user["department"], collection_id=row.id,
                collection_key_snapshot=row.collection_key, decision="allowed", match_count=1,
            )
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")
    return {
        "collection_id": str(row.id), "system": row.system, "collection_key": row.collection_key,
        "external_ref": document.external_ref,
        "title": query_service._title_of(document.metadata, document.external_ref),
        "content": document.content,
    }


@router.post("/query", response_model=MultiQueryResponse)
def query_my_collections(body: MultiQueryRequest, user: dict = Depends(require_user_assertion)):
    """一次查詢使用者看得到的多個知識庫。存取順序與單一知識庫查詢相同：
    先過子系統資格（collection_clients），再過使用者的觀看權（can_view，含
    資料夾繼承）；縮小範圍的 collection_ids／folder_id 只能在這之後再縮小，
    絕不能擴大——範圍裡看不到的知識庫靜默忽略，不洩漏它是否存在。"""
    with database.db() as conn:
        rows = collections_repo.list_collections_for_client(
            conn, user["client_system"], user["subject_id"], permissions.department_chain(user),
        )
        folders = folders_repo.list_folders(conn)
    by_id = folders_repo.index_folders(folders)
    visible = [row for row in rows if permissions.can_view(user, row)]

    if body.collection_ids:
        wanted = {str(collection_id) for collection_id in body.collection_ids}
        visible = [row for row in visible if str(row.id) in wanted]
    if body.folder_id:
        in_scope = {body.folder_id} | folders_repo.descendant_ids(body.folder_id, folders)
        visible = [row for row in visible if row.folder_id and str(row.folder_id) in in_scope]

    folder_paths = {folder_id: folders_repo.folder_path(folder_id, by_id) for folder_id in by_id}
    result = query_service.execute_multi_query(visible, body, folder_paths)

    decision = {"ok": "allowed", "no_answer": "no_answer", "not_ready": "not_ready", "no_collections": "no_collections"}[result.state]
    with database.db() as conn:
        collections_repo.insert_query_audit_log(
            conn, request_id=body.request_id, client_system=user["client_system"], subject_id=user["subject_id"],
            department_snapshot=user["department"], collection_id=None,
            collection_key_snapshot=f"{len(visible)}個知識庫", decision=decision,
            match_count=len(result.matches), query_ms=result.query_ms,
            collections_searched=result.collections_searched, top_score=result.top_score,
        )
    return result


@router.post("/collections/{collection_id}/query", response_model=UserQueryResponse)
def query_my_collection(
    collection_id: UUID,
    body: dict = Body(...),
    user: dict = Depends(require_user_assertion),
):
    request_id = body.get("request_id")
    query_text = str(body.get("query_text") or "").strip()
    top_k = int(body.get("top_k") or 5)
    min_score = body.get("min_score")
    min_score = float(min_score) if min_score is not None else None
    use_keyword = body.get("keyword", True) is not False  # 預設混合檢索，明確給 false 才退回純向量

    # 權限檢查本身只讀不寫，一次短交易拿完；稽核紀錄的寫入刻意放進自己
    # 獨立的 with database.db() 區塊、在任何 raise HTTPException 之前就
    # 讓它的 with 區塊自然結束（= 已經commit）——database.db()的設計是
    # exception傳出該區塊就rollback，如果把INSERT INTO query_audit_log
    # 跟後面的raise HTTPException放在同一個with區塊內，這筆稽核紀錄會
    # 隨著exception傳出而被悄悄rollback掉，變成「本來要記401/403/404卻
    # 一筆都沒留下」。
    with database.db() as conn:
        row = collections_repo.get_collection_permission_context_by_id(
            conn, collection_id, user["subject_id"], permissions.department_chain(user), user["client_system"],
        )

    if row is None or not row.client_allowed:
        with database.db() as conn:
            collections_repo.insert_query_audit_log(
                conn, request_id=request_id, client_system=user["client_system"], subject_id=user["subject_id"],
                department_snapshot=user["department"], collection_id=row.id if row else None,
                collection_key_snapshot=row.collection_key if row else None, decision="denied_client",
            )
        raise HTTPException(status_code=403, detail="這個子系統沒有被授權查詢這個知識庫")

    if not permissions.can_view(user, row):
        with database.db() as conn:
            collections_repo.insert_query_audit_log(
                conn, request_id=request_id, client_system=user["client_system"], subject_id=user["subject_id"],
                department_snapshot=user["department"], collection_id=row.id,
                collection_key_snapshot=row.collection_key, decision="denied_acl",
            )
        # 404,不是403——沒通過client_allowed的那個分支，使用者已經知道這個
        # 子系統能查到一些collection,只是這一個不行；但can_view失敗這裡
        # 要跟「這個collection_id根本不存在」看不出差異,不能讓代理查詢的
        # 呼叫端用狀態碼的差異反推出哪些collection_id存在（跟
        # _require_view_access同一個理由）。
        raise HTTPException(status_code=404, detail="collection not found")

    if not query_text:
        raise HTTPException(status_code=400, detail="缺少 query_text")

    result = query_service.execute_user_query(row, query_text, top_k, min_score, use_keyword)
    with database.db() as conn:
        collections_repo.insert_query_audit_log(
            conn, request_id=request_id, client_system=user["client_system"], subject_id=user["subject_id"],
            department_snapshot=user["department"], collection_id=row.id, collection_key_snapshot=row.collection_key,
            decision={"ok": "allowed", "no_answer": "no_answer"}.get(result.state, "not_ready"),
            match_count=len(result.matches) if result.state == "ok" else None,
            query_ms=result.query_ms, top_score=result.top_score,
        )
    return result
