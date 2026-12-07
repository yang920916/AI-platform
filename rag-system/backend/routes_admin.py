"""Admin API backing backend/static/index.html (served via the explicit,
session-gated GET /admin route in main.py).

Deliberately kept under its own /v1/admin/* prefix, separate from the
tenant-scoped /v1/collections/{collection_key}/* API, and deliberately takes
no X-System-Key (a human browsing via a browser has no system key). Phase 1
shipped this with NO authentication, safe only because the port was bound to
127.0.0.1. Phase 2b Slice 1 closed that gap: every route here requires a
valid central-iam-issued session cookie carrying rag:user or rag:admin (see
session_auth.require_any_role), the same role gate as the /admin page itself
and the /portal card visibility check in central-iam.

Phase 2b Slice 2 added the write routes for write_mode='proxied' collections
(forwarded to the source system via write_proxy_client -- rag-system never
writes its own documents/chunks table for those). Phase 2b Slice 3 adds
write_mode='native' collections (rag-system is its own source of truth,
via native_write_service) and a route to create one. The three per-document
write routes serve both write_modes under the same URL/response shape --
only the request body's field names and which backing module handles the
write differ, chosen by the collection's own write_mode, not by anything
the client asserts."""

from types import SimpleNamespace

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query, Request
from starlette.concurrency import run_in_threadpool

from . import (
    collections_repo, database, doc_segments, embedding_cache_repo, extractors, folders_repo, iam_directory_client,
    native_write_service, permissions, query_service, suggestions_repo, write_proxy_client,
)
from .config import config
from .routes_snapshots import COLLECTION_KEY_PATTERN
from .session_auth import require_any_role

router = APIRouter(prefix="/v1/admin", tags=["admin"])

_require_viewer = require_any_role("rag:user", "rag:admin")
_require_editor = require_any_role("rag:admin")


def _require_view_access(
    system: str,
    collection_key: str = Path(..., pattern=COLLECTION_KEY_PATTERN),
    user: dict = Depends(_require_viewer),
):
    """Per-collection equivalent of _require_viewer: a role alone isn't
    enough any more, rag:user also needs to pass permissions.can_view() for
    THIS collection. 404 (not 403) on failure -- "exists but you can't see
    it" and "doesn't exist" must look identical to the caller, or a rag:user
    could enumerate which collection_keys exist just from the status code."""
    with database.db() as conn:
        row = collections_repo.get_collection_permission_context(
            conn, system, collection_key, user.get("subject_id"), permissions.department_chain(user),
        )
    if row is None or not permissions.can_view(user, row):
        raise HTTPException(status_code=404, detail="collection not found")
    return row


def _require_edit_access(
    system: str,
    collection_key: str = Path(..., pattern=COLLECTION_KEY_PATTERN),
    user: dict = Depends(_require_viewer),
):
    """Builds on _require_view_access: reaching here already proves the
    collection exists and is visible to this user, so a failed edit check
    is reported as 403, not 404 -- there's nothing left to hide."""
    row = _require_view_access(system, collection_key, user)
    if not permissions.can_edit(user, row):
        raise HTTPException(status_code=403, detail="沒有這個知識庫的編輯權限")
    if row.write_mode == "proxied" and not row.origin_ref:
        raise HTTPException(status_code=400, detail="這個 collection 缺少來源識別碼，無法編輯")
    return row


@router.get("/collections")
def list_collections(user: dict = Depends(_require_viewer)):
    with database.db() as conn:
        rows = collections_repo.list_collections_admin(conn, user)
        folders_by_id = folders_repo.index_folders(folders_repo.list_folders(conn))
        progress = collections_repo.indexing_progress(
            conn, [row.collection_id for row in rows if row.latest_status == "indexing"],
        )
    is_admin = permissions.RAG_ADMIN in user.get("roles", [])
    return {
        "is_admin": is_admin,
        # 目前部署設定的向量模型；換模型之後，舊模型算的知識庫要重算才查得到（見下面 vectors_stale）。
        "embedding": {"model": config.embedding_model, "revision": config.embedding_revision},
        "collections": [
            {
                "system": row.system,
                "collection_key": row.collection_key,
                "received_generation": row.received_generation,
                "active_generation": row.active_generation,
                "write_mode": row.write_mode,
                # 這個知識庫能不能從 RAG 寫入內容：自建的可以；來源系統是正本的要有來源識別碼
                # （例如寫作風格知識庫沒有，不接受手動新增），畫面用它決定要不要顯示上傳。
                "can_write_source": row.write_mode == "native" or bool(row.origin_ref),
                # visibility_scope 是「實際生效」的範圍；configured_scope 是這個
                # 知識庫自己設定的值（可能是 inherit＝沿用資料夾）。
                "visibility_scope": row.visibility_scope,
                "configured_scope": row.configured_scope,
                "inherited_from": row.inherited_from,
                "folder_id": row.folder_id,
                "folder_path": folders_repo.folder_path(row.folder_id, folders_by_id),
                # 這個使用者能不能編輯內容（管理者、個別授權、或資料夾維護授權），
                # 讓畫面只在真的能操作時顯示編輯按鈕。
                "can_edit": permissions.can_edit(user, row),
                "edit_via_folder": row.edit_via_folder,
                "department_grant_count": row.department_grant_count,
                "view_grant_count": row.view_grant_count,
                "latest_status": row.latest_status,
                "latest_document_count": row.latest_document_count,
                "latest_embedding_model": row.latest_embedding_model,
                # 生效那一版的向量是用哪個模型／版本算的，以及它跟目前設定符不符：不符（vectors_stale）時
                # 查詢會跳過這個知識庫（跟 query_service.execute_multi_query 同一個判斷）。
                "active_embedding_model": row.active_embedding_model,
                "active_embedding_revision": row.active_embedding_revision,
                "vectors_stale": row.active_generation is not None
                and not query_service.vectors_match_config(row.active_embedding_model, row.active_embedding_revision),
                # 最新一版正在建索引時，向量算到哪（沒有在建索引就是 None）。
                "indexing_done": progress[row.collection_id][0] if row.collection_id in progress else None,
                "indexing_total": progress[row.collection_id][1] if row.collection_id in progress else None,
                # 卡在「處理中」或「失敗」時，畫面要看得到停了多久、重試了幾次。
                # 失敗原因是例外訊息（可能含內部服務位址），只給管理者看；其他人只
                # 知道「有失敗紀錄」。
                "latest_attempts": row.latest_attempts,
                "latest_accepted_at": row.latest_accepted_at.isoformat() if row.latest_accepted_at else None,
                "latest_has_error": bool(row.latest_error),
                "latest_error": row.latest_error if is_admin else None,
            }
            for row in rows
        ]
    }


@router.post("/collections")
def create_collection(body: dict = Body(...), user: dict = Depends(_require_viewer)):
    """建立一個新的native知識庫（Phase 2b Slice 3）——固定歸在
    native_write_service.NATIVE_SYSTEM（"rag-system"）底下，管理者只需要
    取一個collection_key。跟meeting-system來源的proxied collection不同，
    這種collection沒有任何外部系統會推送snapshot過來，所以要有個明確的
    「建立」動作，不能像proxied那樣靠第一次snapshot ingest時
    順便get_or_create。"""
    collection_key = str(body.get("collection_key") or "").strip()
    folder_id = str(body.get("folder_id") or "").strip() or None
    is_admin = permissions.RAG_ADMIN in user.get("roles", [])
    if not is_admin:
        # 非管理者只能在自己持有維護權的資料夾底下建立知識庫（會沿用該資料夾的
        # 可見範圍）；頂層／未分類只有管理者可以建立。
        if not folder_id:
            raise HTTPException(status_code=401, detail="請先登入且需具備對應角色")
        with database.db() as conn:
            allowed = folders_repo.can_edit_folder(conn, user, folder_id, permissions.department_chain(user))
        if not allowed:
            raise HTTPException(status_code=403, detail="沒有在這個資料夾建立知識庫的權限")
    if not collection_key:
        raise HTTPException(status_code=400, detail="請填寫知識庫代稱")
    if folder_id:
        with database.db() as conn:
            if folder_id not in folders_repo.index_folders(folders_repo.list_folders(conn)):
                raise HTTPException(status_code=400, detail="找不到指定的資料夾")
    try:
        generation = native_write_service.create_collection(collection_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if folder_id:
        # 放進資料夾的新知識庫預設「沿用資料夾」的可見範圍，之後可以在權限
        # 管理改成自己的設定；沒指定資料夾時維持原本的全公司、未分類。
        with database.db() as conn:
            collection = collections_repo.get_active_generation_row(
                conn, native_write_service.NATIVE_SYSTEM, collection_key,
            )
            folders_repo.set_collection_folder(conn, collection.id, folder_id)
            collections_repo.set_visibility_scope(conn, collection.id, "inherit")
    result = {"generation": generation, "collection_key": collection_key}
    if folder_id:
        result["folder_id"] = folder_id
    return result


@router.get("/collections/{system}/{collection_key}/documents")
def list_documents(access: SimpleNamespace = Depends(_require_view_access)):
    with database.db() as conn:
        rows = collections_repo.list_documents_admin(conn, access.system, access.collection_key)
    return {
        "documents": [
            {
                "external_ref": row.external_ref,
                "content": row.content,
                "metadata": row.metadata,
                "has_embedding": row.has_embedding,
                "chunk_count": row.chunk_count,
            }
            for row in rows
        ]
    }


def _can_edit_somewhere(user: dict) -> bool:
    """檔案匯入是 CPU 與記憶體都不便宜的操作，只開放給「至少有一處可以編輯」
    的人：管理者、持有個別編輯授權或資料夾維護權的人。"""
    if permissions.RAG_ADMIN in user.get("roles", []):
        return True
    chain = permissions.department_chain(user)
    with database.db() as conn:
        rows = collections_repo.list_collections_admin(conn, user)
        if any(permissions.can_edit(user, row) for row in rows):
            return True
        return bool(folders_repo.editable_folder_ids(conn, user.get("subject_id"), chain))


@router.post("/documents/extract")
async def extract_document_text(
    request: Request,
    filename: str = Query(..., min_length=1, max_length=255),
    user: dict = Depends(_require_viewer),
):
    """把上傳的 PDF／Word／文字檔轉成文字（只轉換、不寫入）。請求本文就是
    檔案位元組（不用 multipart，少一個相依）；回傳標題與內文讓管理頁預覽、
    修改，使用者確認後才走一般的新增知識流程。"""
    if not await run_in_threadpool(_can_edit_somewhere, user):
        raise HTTPException(status_code=403, detail="沒有可以編輯的知識庫，無法匯入檔案")

    limit = config.max_upload_mb * 1024 * 1024
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise HTTPException(status_code=413, detail=f"檔案超過 {config.max_upload_mb} MB 的上限")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise HTTPException(status_code=413, detail=f"檔案超過 {config.max_upload_mb} MB 的上限")
        chunks.append(chunk)

    try:
        result = await run_in_threadpool(extractors.extract, filename, b"".join(chunks))
    except extractors.ExtractionError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {
        "filename": filename,
        "title": result.title,
        "text": result.text,
        "kind": result.kind,
        "pages": result.pages,
        "characters": result.characters,
        "warnings": result.warnings,
        "segment_max_chars": config.segment_max_chars,
    }


# 檔案放進「來源系統是正本」的知識庫（會議同步、管理部）：每一段變成一筆條目寫回來源系統，
# 條目的分類（會議系統）或類型（管理部）固定如下，備註寫明來源檔名。
_UPLOAD_CATEGORY = {"meeting-system": "rules", "todo": "附件知識"}


def _upload_items(body: dict) -> list[dict]:
    items = body.get("documents")
    if not isinstance(items, list) or not items:
        raise HTTPException(status_code=400, detail="沒有要新增的內容")
    if len(items) > 100:
        raise HTTPException(status_code=400, detail="一次最多匯入 100 份")
    if sum(len(str(item.get("body") or "")) for item in items if isinstance(item, dict)) > config.max_extract_chars * 4:
        raise HTTPException(status_code=400, detail="這一批的內容太多，請分批匯入")
    return [item for item in items if isinstance(item, dict)]


def _split_for_source(system: str, items: list[dict]) -> list[tuple[dict, list[doc_segments.Segment]]]:
    """預覽與實際寫入共用：同一個函式切段，預覽看到什麼、寫進去就是什麼。"""
    if system not in _UPLOAD_CATEGORY:
        raise HTTPException(status_code=400, detail="這個知識庫的來源系統還不支援從檔案匯入")
    split = []
    for index, item in enumerate(items, 1):
        segments = doc_segments.segment_document(str(item.get("title") or ""), str(item.get("body") or ""))
        if not segments:
            raise HTTPException(status_code=400, detail=f"第 {index} 份文件沒有內容，無法匯入")
        split.append((item, segments))
    total = sum(len(segments) for _item, segments in split)
    if total > config.max_segments_per_request:
        raise HTTPException(
            status_code=400,
            detail=f"這批檔案會切成 {total} 筆，超過一次 {config.max_segments_per_request} 筆的上限，請拆成較小的檔案或分批匯入",
        )
    return split


@router.post("/collections/{system}/{collection_key}/documents/preview")
def preview_documents(
    body: dict = Body(...),
    access: SimpleNamespace = Depends(_require_edit_access),
):
    """匯入前先看：每份文件會切成幾筆條目、每筆的標題與字數（只算不寫）。只有來源系統是正本的
    知識庫需要；RAG 內自建的知識庫整份存成一份文件，不切成條目。"""
    if access.write_mode != "proxied":
        raise HTTPException(status_code=400, detail="只有會議同步與管理部知識庫需要預覽切段")
    split = _split_for_source(access.system, _upload_items(body))
    return {
        "category": _UPLOAD_CATEGORY[access.system],
        "total": sum(len(segments) for _item, segments in split),
        "documents": [
            {
                "title": str(item.get("title") or ""),
                "segments": [{"term": segment.term, "characters": len(segment.definition)} for segment in segments],
            }
            for item, segments in split
        ],
    }


@router.post("/collections/{system}/{collection_key}/documents/bulk")
def create_documents_bulk(
    body: dict = Body(...),
    access: SimpleNamespace = Depends(_require_edit_access),
    user: dict = Depends(_require_viewer),
):
    """一次新增多份文件（批次匯入檔案）。RAG 內建立的知識庫（native）：整批只產生一個 generation、
    建一次索引。會議同步與管理部知識庫（proxied）：每份文件依標題與段落切成數段、每段一筆條目，
    整批一次寫回來源系統（來源系統只同步一次索引，任何一筆不合規整批都不寫）。"""
    items = _upload_items(body)
    if access.write_mode == "proxied":
        split = _split_for_source(access.system, items)
        records = [
            {
                "category": _UPLOAD_CATEGORY[access.system], "term": segment.term, "definition": segment.definition,
                "confidence": "人工確認", "status": "active",
                "reviewer_note": f"由檔案「{item.get('source_file')}」匯入" if item.get("source_file") else "由檔案匯入",
            }
            for item, segments in split for segment in segments
        ]
        ok, generation, message = write_proxy_client.create_bulk(
            access.system, access.origin_ref, {"acting_admin": user["username"], "records": records},
        )
        if not ok:
            raise HTTPException(status_code=502, detail=message)
        return {"generation": generation, "message": message, "created": len(records)}
    if access.write_mode != "native":
        raise HTTPException(status_code=400, detail="這個知識庫不支援從檔案匯入")
    try:
        generation, message, created = native_write_service.create_documents(access.collection_key, items)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"generation": generation, "message": message, "created": created}


@router.get("/collections/{system}/{collection_key}/status")
def collection_status(access: SimpleNamespace = Depends(_require_view_access)):
    """Given just after a proxied/native write returns a generation number,
    the UI polls this (not the tenant-scoped /v1/collections/.../status --
    that one requires an X-System-Key a browser session doesn't have) until
    active_generation catches up, before showing "已儲存". 長文件在背景分段
    建立索引時，額外回傳最新 generation 的狀態與「已算好幾段」讓 UI 顯示進度。"""
    latest_status = None
    progress = None
    with database.db() as conn:
        latest = collections_repo.get_generation_row(conn, access.id, access.received_generation)
        if latest is not None:
            latest_status = latest.status
            if latest.status == "indexing":
                progress = {
                    "total_chunks": collections_repo.count_chunks_for_generation(conn, access.id, latest.generation),
                    "missing_chunks": embedding_cache_repo.count_missing_for_generation(conn, access.id, latest.generation),
                }
    return {
        "active_generation": access.active_generation,
        "received_generation": access.received_generation,
        "latest_status": latest_status,
        "progress": progress,
    }


def _proxied_payload(body: dict, acting_admin: str) -> dict:
    return {
        "category": body.get("category", ""),
        "term": body.get("term", ""),
        "definition": body.get("definition", ""),
        "confidence": body.get("confidence", ""),
        "status": body.get("status", ""),
        "reviewer_note": body.get("reviewer_note", ""),
        "acting_admin": acting_admin,
    }


@router.post("/collections/{system}/{collection_key}/documents")
def create_document(
    body: dict = Body(...),
    access: SimpleNamespace = Depends(_require_edit_access),
    user: dict = Depends(_require_viewer),
):
    if access.write_mode == "native":
        try:
            generation, message = native_write_service.create_document(
                access.collection_key, body.get("title", ""), body.get("body", ""), body.get("source_file"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"generation": generation, "message": message}

    ok, generation, message = write_proxy_client.create(access.system, access.origin_ref, _proxied_payload(body, user["username"]))
    if not ok:
        raise HTTPException(status_code=502, detail=message)
    return {"generation": generation, "message": message}


@router.patch("/collections/{system}/{collection_key}/documents/{external_ref}")
def update_document(
    external_ref: str,
    body: dict = Body(...),
    access: SimpleNamespace = Depends(_require_edit_access),
    user: dict = Depends(_require_viewer),
):
    if access.write_mode == "native":
        try:
            generation, message = native_write_service.update_document(
                access.collection_key, external_ref, body.get("title", ""), body.get("body", "")
            )
        except LookupError:
            raise HTTPException(status_code=404, detail="record not found")
        return {"generation": generation, "message": message}

    ok, generation, message = write_proxy_client.update(
        access.system, access.origin_ref, external_ref, _proxied_payload(body, user["username"])
    )
    if not ok:
        raise HTTPException(status_code=502, detail=message)
    return {"generation": generation, "message": message}


@router.delete("/collections/{system}/{collection_key}/documents/{external_ref}")
def delete_document(
    external_ref: str,
    access: SimpleNamespace = Depends(_require_edit_access),
    user: dict = Depends(_require_viewer),
):
    if access.write_mode == "native":
        try:
            generation, message = native_write_service.delete_document(access.collection_key, external_ref)
        except LookupError:
            raise HTTPException(status_code=404, detail="record not found")
        return {"generation": generation, "message": message}

    ok, generation, message = write_proxy_client.delete(access.system, access.origin_ref, external_ref, {"acting_admin": user["username"]})
    if not ok:
        raise HTTPException(status_code=502, detail=message)
    return {"generation": generation, "message": message}


# -----------------------------------------------------------------------------
# 權限管理路由（RAG知識庫部門權限管理企劃書 V0.4 §五 5.2）：全部只有rag:admin
# 能呼叫（4.3：誰能管理權限本身不能被下放，沒有例外）。
# -----------------------------------------------------------------------------


def _get_collection_or_404(conn, system: str, collection_key: str):
    row = collections_repo.get_active_generation_row(conn, system, collection_key)
    if row is None:
        raise HTTPException(status_code=404, detail="collection not found")
    return row


@router.get("/collections/{system}/{collection_key}/permissions")
def get_permissions(
    system: str,
    collection_key: str = Path(..., pattern=COLLECTION_KEY_PATTERN),
    _user: dict = Depends(_require_editor),
):
    with database.db() as conn:
        collection = _get_collection_or_404(conn, system, collection_key)
        departments = collections_repo.list_department_grants(conn, collection.id)
        view_grants = collections_repo.list_view_grants(conn, collection.id)
        edit_grants = collections_repo.list_edit_grants(conn, collection.id)
        effective = folders_repo.resolve_effective(conn, collection)
    return {
        "visibility_scope": collection.visibility_scope,
        "effective": effective,
        "folder_id": str(collection.folder_id) if collection.folder_id else None,
        "departments": [row.department for row in departments],
        "view_grants": [
            {"subject_id": row.subject_id, "username": row.username_snapshot, "grant_type": row.grant_type}
            for row in view_grants
        ],
        "edit_grants": [
            {"subject_id": row.subject_id, "username": row.username_snapshot} for row in edit_grants
        ],
    }


@router.put("/collections/{system}/{collection_key}/permissions")
def put_permissions(
    system: str,
    body: dict = Body(...),
    collection_key: str = Path(..., pattern=COLLECTION_KEY_PATTERN),
    user: dict = Depends(_require_editor),
):
    visibility_scope = body.get("visibility_scope")
    if visibility_scope not in ("company", "restricted", "inherit"):
        raise HTTPException(status_code=400, detail="visibility_scope 必須是 company、restricted 或 inherit")
    departments = [str(d).strip() for d in body.get("departments", []) if str(d).strip()] if visibility_scope == "restricted" else []
    with database.db() as conn:
        collection = _get_collection_or_404(conn, system, collection_key)
        collections_repo.set_visibility_scope(conn, collection.id, visibility_scope)
        collections_repo.replace_department_grants(conn, collection.id, departments, user["subject_id"])
    return {"visibility_scope": visibility_scope, "departments": departments}


@router.post("/collections/{system}/{collection_key}/view-grants")
def add_view_grant(
    system: str,
    body: dict = Body(...),
    collection_key: str = Path(..., pattern=COLLECTION_KEY_PATTERN),
    user: dict = Depends(_require_editor),
):
    subject_id = str(body.get("subject_id") or "").strip()
    grant_type = body.get("grant_type")
    if not subject_id or grant_type not in ("allow", "deny"):
        raise HTTPException(status_code=400, detail="請提供 subject_id 跟合法的 grant_type")
    directory_user = iam_directory_client.find_user(subject_id)
    username_snapshot = directory_user.get("preferred_username") if directory_user else None
    with database.db() as conn:
        collection = _get_collection_or_404(conn, system, collection_key)
        collections_repo.upsert_view_grant(conn, collection.id, subject_id, grant_type, username_snapshot, user["subject_id"])
    return {"subject_id": subject_id, "grant_type": grant_type, "username": username_snapshot}


@router.delete("/collections/{system}/{collection_key}/view-grants/{subject_id}")
def remove_view_grant(
    system: str,
    subject_id: str,
    collection_key: str = Path(..., pattern=COLLECTION_KEY_PATTERN),
    _user: dict = Depends(_require_editor),
):
    with database.db() as conn:
        collection = _get_collection_or_404(conn, system, collection_key)
        collections_repo.delete_view_grant(conn, collection.id, subject_id)
    return {"removed": subject_id}


@router.post("/collections/{system}/{collection_key}/edit-grants")
def add_edit_grant(
    system: str,
    body: dict = Body(...),
    collection_key: str = Path(..., pattern=COLLECTION_KEY_PATTERN),
    user: dict = Depends(_require_editor),
):
    """授予編輯權時，若目標使用者依4.1判斷目前還看不到這個collection，在同一個
    transaction內自動補一筆view allow——避免「能編輯但看不到」這種矛盾狀態
    透過API直接呼叫也做得出來，不只是靠UI擋（企劃書§3.4）。"""
    subject_id = str(body.get("subject_id") or "").strip()
    if not subject_id:
        raise HTTPException(status_code=400, detail="請提供 subject_id")
    directory_user = iam_directory_client.find_user(subject_id)
    username_snapshot = directory_user.get("preferred_username") if directory_user else None
    target_department = permissions.department_chain(directory_user) if directory_user else []
    with database.db() as conn:
        collection = _get_collection_or_404(conn, system, collection_key)
        collections_repo.upsert_edit_grant(conn, collection.id, subject_id, username_snapshot, user["subject_id"])
        context = collections_repo.get_collection_permission_context(conn, system, collection_key, subject_id, target_department)
        target_user = {"roles": [], "department_path": target_department}
        if not permissions.can_view(target_user, context):
            collections_repo.upsert_view_grant(conn, collection.id, subject_id, "allow", username_snapshot, user["subject_id"])
    return {"subject_id": subject_id, "username": username_snapshot}


@router.delete("/collections/{system}/{collection_key}/edit-grants/{subject_id}")
def remove_edit_grant(
    system: str,
    subject_id: str,
    collection_key: str = Path(..., pattern=COLLECTION_KEY_PATTERN),
    _user: dict = Depends(_require_editor),
):
    with database.db() as conn:
        collection = _get_collection_or_404(conn, system, collection_key)
        collections_repo.delete_edit_grant(conn, collection.id, subject_id)
    return {"removed": subject_id}


@router.get("/directory/users")
def directory_users(_user: dict = Depends(_require_editor)):
    """給權限管理modal畫部門多選清單跟使用者挑選器用。部門清單優先使用
    central-iam 的組織樹（含沒有任何成員直接掛上去的上層部門，並帶層級
    深度讓畫面縮排）；舊版 central-iam 沒有 /api/departments 時退回從使用者
    名單推導（沒有層級）。使用者挑選器就是整份名單本身。"""
    users = iam_directory_client.list_client_users()
    try:
        tree = iam_directory_client.list_departments()
    except iam_directory_client.IamDirectoryError:
        tree = []
    if tree:
        department_tree = [
            {"name": item["name"], "depth": item.get("depth", 0), "path": item.get("path", [item["name"]])}
            for item in tree
        ]
        departments = [item["name"] for item in department_tree]
    else:
        departments = sorted({u.get("department") for u in users if u.get("department")})
        department_tree = [{"name": name, "depth": 0, "path": [name]} for name in departments]
    return {
        "departments": departments,
        "department_tree": department_tree,
        "users": [
            {"subject_id": u.get("sub"), "username": u.get("preferred_username"), "name": u.get("name"), "department": u.get("department")}
            for u in users
        ],
    }


# -----------------------------------------------------------------------------
# 知識樹（資料夾）：分類容器＋部門授權的繼承。建立／改名／移動／刪除／授權
# 都只有 rag:admin（跟其他權限管理路由同一個 4.3 原則）；rag:user 只能看到
# 「含有至少一個自己看得到的知識庫」的那些資料夾與其上層，結構才有意義，
# 又不會洩漏他看不到的資料夾名稱。
# -----------------------------------------------------------------------------


def _folder_error(exc: folders_repo.FolderError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


def _folder_json(folder, by_id, counts, visible_counts, grants, include_admin_fields: bool, can_edit: bool = False) -> dict:
    path = folders_repo.folder_path(folder.id, by_id)
    data = {
        "id": folder.id,
        "name": folder.name,
        "parent_id": folder.parent_id,
        "depth": len(path) - 1,
        "path": path,
        "owner_department": folder.owner_department,
        "collection_count": visible_counts.get(folder.id, 0),
        "can_edit": can_edit,
    }
    if include_admin_fields:
        data.update({
            "visibility_scope": folder.visibility_scope,
            "department_grant_count": grants.get(folder.id, 0),
            "total_collection_count": counts.get(folder.id, 0),
        })
    return data


@router.get("/folders")
def list_folders(user: dict = Depends(_require_viewer)):
    is_admin = permissions.RAG_ADMIN in user.get("roles", [])
    with database.db() as conn:
        folders = folders_repo.list_folders(conn)
        by_id = folders_repo.index_folders(folders)
        collections = collections_repo.list_collections_admin(conn, user)
        counts = folders_repo.collection_counts(conn)
        grants = folders_repo.grant_counts(conn)
        chain = permissions.department_chain(user)
        editable = folders_repo.editable_folder_ids(conn, user.get("subject_id"), chain, folders)
        editable_here = {
            folder_id for folder_id in editable
            if is_admin or folders_repo.folder_visible_to(conn, folder_id, chain, by_id)
        }

    def _with_ancestors(start_id: str, into: set[str]) -> None:
        node = by_id.get(start_id)
        while node is not None and node.id not in into:
            into.add(node.id)
            node = by_id.get(node.parent_id) if node.parent_id else None

    visible_counts: dict[str, int] = {}
    visible_ids: set[str] = set()
    for row in collections:
        if not row.folder_id:
            continue
        visible_counts[row.folder_id] = visible_counts.get(row.folder_id, 0) + 1
        # 看得到的知識庫所在的資料夾，連同它所有上層一起顯示
        _with_ancestors(row.folder_id, visible_ids)
    # 自己有維護權的資料夾即使還是空的也要出現，才能在裡面建立知識庫
    for folder_id in editable_here:
        _with_ancestors(folder_id, visible_ids)

    shown = folders if is_admin else [f for f in folders if f.id in visible_ids]
    ordered = sorted(shown, key=lambda f: [name.lower() for name in folders_repo.folder_path(f.id, by_id)])
    return {
        "is_admin": is_admin,
        "folders": [
            _folder_json(f, by_id, counts, visible_counts, grants, is_admin, can_edit=is_admin or f.id in editable_here)
            for f in ordered
        ],
    }


@router.post("/folders")
def create_folder(body: dict = Body(...), user: dict = Depends(_require_viewer)):
    is_admin = permissions.RAG_ADMIN in user.get("roles", [])
    parent_id = body.get("parent_id") or None
    try:
        with database.db() as conn:
            if not is_admin:
                # 持有資料夾維護權的人可以在自己的子樹裡建立子資料夾；頂層只有管理者。
                if not parent_id:
                    raise HTTPException(status_code=401, detail="請先登入且需具備對應角色")
                if not folders_repo.can_edit_folder(conn, user, parent_id, permissions.department_chain(user)):
                    raise HTTPException(status_code=403, detail="沒有在這個資料夾建立子資料夾的權限")
            folder_id = folders_repo.create_folder(
                conn, body.get("name", ""), parent_id,
                # 負責部門標示只有管理者能設定，避免被任意掛名
                owner_department=body.get("owner_department") if is_admin else None,
                created_by=user.get("subject_id"),
            )
    except folders_repo.FolderError as exc:
        raise _folder_error(exc)
    return {"id": folder_id}


@router.patch("/folders/{folder_id}")
def update_folder(folder_id: str, body: dict = Body(...), _user: dict = Depends(_require_editor)):
    try:
        with database.db() as conn:
            if "name" in body or "owner_department" in body:
                folders_repo.update_folder(
                    conn, folder_id, name=body.get("name"),
                    owner_department=body.get("owner_department"), set_owner="owner_department" in body,
                )
            if "parent_id" in body:
                folders_repo.move_folder(conn, folder_id, body.get("parent_id") or None)
    except folders_repo.FolderError as exc:
        raise _folder_error(exc)
    return {"id": folder_id}


@router.delete("/folders/{folder_id}")
def delete_folder(folder_id: str, _user: dict = Depends(_require_editor)):
    try:
        with database.db() as conn:
            folders_repo.delete_folder(conn, folder_id)
    except folders_repo.FolderError as exc:
        raise _folder_error(exc)
    return {"removed": folder_id}


@router.get("/folders/{folder_id}/permissions")
def get_folder_permissions(folder_id: str, _user: dict = Depends(_require_editor)):
    with database.db() as conn:
        by_id = folders_repo.index_folders(folders_repo.list_folders(conn))
        folder = by_id.get(folder_id)
        if folder is None:
            raise HTTPException(status_code=404, detail="folder not found")
        departments = folders_repo.list_grants(conn, folder_id)
        edit_grants = folders_repo.list_edit_grants(conn, folder_id)
        source = folders_repo._nearest_effective_folder(folder_id, by_id)
    return {
        "id": folder.id,
        "name": folder.name,
        "path": folders_repo.folder_path(folder.id, by_id),
        "visibility_scope": folder.visibility_scope,
        "departments": departments,
        # 維護權限（往下涵蓋整棵子樹）：部門（含下屬部門）與個人
        "edit_departments": edit_grants["departments"],
        "edit_grants": edit_grants["users"],
        "effective": {
            "scope": source.visibility_scope if source else "company",
            "source_folder": source.name if source and source.id != folder.id else None,
        },
    }


@router.put("/folders/{folder_id}/permissions")
def put_folder_permissions(folder_id: str, body: dict = Body(...), user: dict = Depends(_require_editor)):
    scope = body.get("visibility_scope")
    if scope not in folders_repo.VALID_SCOPES:
        raise HTTPException(status_code=400, detail="visibility_scope 必須是 company、restricted 或 inherit")
    departments = [str(d).strip() for d in body.get("departments", []) if str(d).strip()]
    try:
        with database.db() as conn:
            folders_repo.set_permissions(conn, folder_id, scope, departments, user["subject_id"])
    except folders_repo.FolderError as exc:
        raise _folder_error(exc)
    return {"visibility_scope": scope, "departments": departments if scope == "restricted" else []}


@router.put("/folders/{folder_id}/edit-departments")
def put_folder_edit_departments(folder_id: str, body: dict = Body(...), user: dict = Depends(_require_editor)):
    """整批覆蓋這個資料夾的「部門維護授權」。被授權部門（含下屬部門）的成員
    可以維護這個資料夾底下整棵子樹的知識內容；不含任何權限管理。"""
    departments = [str(d).strip() for d in body.get("departments", []) if str(d).strip()]
    try:
        with database.db() as conn:
            folders_repo.replace_edit_departments(conn, folder_id, departments, user["subject_id"])
    except folders_repo.FolderError as exc:
        raise _folder_error(exc)
    return {"departments": departments}


@router.post("/folders/{folder_id}/edit-grants")
def add_folder_edit_grant(folder_id: str, body: dict = Body(...), user: dict = Depends(_require_editor)):
    subject_id = str(body.get("subject_id") or "").strip()
    if not subject_id:
        raise HTTPException(status_code=400, detail="請提供 subject_id")
    directory_user = iam_directory_client.find_user(subject_id)
    username_snapshot = directory_user.get("preferred_username") if directory_user else None
    try:
        with database.db() as conn:
            folders_repo.add_edit_user(conn, folder_id, subject_id, username_snapshot, user["subject_id"])
    except folders_repo.FolderError as exc:
        raise _folder_error(exc)
    return {"subject_id": subject_id, "username": username_snapshot}


@router.delete("/folders/{folder_id}/edit-grants/{subject_id}")
def remove_folder_edit_grant(folder_id: str, subject_id: str, _user: dict = Depends(_require_editor)):
    with database.db() as conn:
        folders_repo.remove_edit_user(conn, folder_id, subject_id)
    return {"removed": subject_id}


@router.put("/collections/{system}/{collection_key}/folder")
def put_collection_folder(
    system: str,
    body: dict = Body(...),
    collection_key: str = Path(..., pattern=COLLECTION_KEY_PATTERN),
    _user: dict = Depends(_require_editor),
):
    folder_id = str(body.get("folder_id") or "").strip() or None
    try:
        with database.db() as conn:
            collection = _get_collection_or_404(conn, system, collection_key)
            folders_repo.set_collection_folder(conn, collection.id, folder_id)
    except folders_repo.FolderError as exc:
        raise _folder_error(exc)
    return {"folder_id": folder_id}


@router.post("/folders/from-departments")
def create_folders_from_departments(body: dict = Body(default={}), user: dict = Depends(_require_editor)):
    """依 central-iam 的組織架構建立部門資料夾：每個部門一個資料夾，上下層
    對應組織樹，全部放在一個根資料夾底下；新建的資料夾「限定該部門（含下屬
    部門）」並記錄 owner_department。冪等：同一層同名的資料夾已存在就略過、
    不動它現有的設定，所以重複執行或組織架構新增部門後再執行都安全。"""
    root_name = str(body.get("root_name") or "各部門知識庫").strip() or "各部門知識庫"
    # True＝同時讓各部門（含下屬部門）成員可以維護自己部門資料夾底下的知識；
    # 預設 False，維護權要由管理者明確授予。
    grant_edit = bool(body.get("grant_edit"))
    try:
        departments = iam_directory_client.list_departments()
    except iam_directory_client.IamDirectoryError as exc:
        raise HTTPException(status_code=502, detail=f"無法取得組織架構：{exc}")
    if not departments:
        raise HTTPException(status_code=400, detail="目前沒有任何部門資料可建立資料夾")

    created = 0
    skipped = 0
    with database.db() as conn:
        existing = {(f.parent_id, f.name) for f in folders_repo.list_folders(conn)}
        root_id = folders_repo.ensure_folder(conn, root_name, created_by=user.get("subject_id"))
        folder_by_department: dict[str, str] = {}
        # list_departments 是深度優先、上層一定在下層之前
        for item in departments:
            name = item["name"]
            parent_name = item.get("parent")
            parent_folder_id = folder_by_department.get(parent_name) if parent_name else root_id
            if parent_folder_id is None:
                parent_folder_id = root_id
            was_present = (parent_folder_id, name) in existing
            folder_id = folders_repo.ensure_folder(
                conn, name, parent_folder_id, owner_department=name, created_by=user.get("subject_id"),
            )
            folder_by_department[name] = folder_id
            if was_present:
                skipped += 1
                continue
            folders_repo.set_permissions(conn, folder_id, "restricted", [name], user["subject_id"])
            if grant_edit:
                folders_repo.replace_edit_departments(conn, folder_id, [name], user["subject_id"])
            created += 1
    return {"root_folder_id": root_id, "created": created, "skipped": skipped}


# -----------------------------------------------------------------------------
# collection_clients 管理路由（Phase 4 §3.5）：哪些子系統（例如meeting-system）
# 可以透過/v1/me/*代表自己的登入使用者查詢這個collection。只有rag:admin能
# 管理，跟其他權限管理路由同一個4.3原則。
# -----------------------------------------------------------------------------


@router.get("/collections/{system}/{collection_key}/clients")
def list_clients(
    system: str,
    collection_key: str = Path(..., pattern=COLLECTION_KEY_PATTERN),
    _user: dict = Depends(_require_editor),
):
    with database.db() as conn:
        collection = _get_collection_or_404(conn, system, collection_key)
        rows = collections_repo.list_collection_clients(conn, collection.id)
    return {
        "clients": [{"client_system": row.client_system, "granted_by": row.granted_by} for row in rows],
        # 畫面上「對系統開放」要列出所有可以接入的系統，以及它是否已經接上 RAG
        # （金鑰有設定才算）：沒接上就算打開開關也查不到，畫面要提醒。
        "available_systems": [
            {"client_system": name, "connected": bool(key)} for name, key in config.system_api_keys.items()
        ],
    }


@router.post("/collections/{system}/{collection_key}/clients")
def add_client(
    system: str,
    body: dict = Body(...),
    collection_key: str = Path(..., pattern=COLLECTION_KEY_PATTERN),
    user: dict = Depends(_require_editor),
):
    client_system = str(body.get("client_system") or "").strip()
    if not client_system:
        raise HTTPException(status_code=400, detail="請提供 client_system")
    with database.db() as conn:
        collection = _get_collection_or_404(conn, system, collection_key)
        collections_repo.ensure_collection_client(conn, collection.id, client_system, user["subject_id"])
    return {"client_system": client_system}


@router.delete("/collections/{system}/{collection_key}/clients/{client_system}")
def remove_client(
    system: str,
    client_system: str,
    collection_key: str = Path(..., pattern=COLLECTION_KEY_PATTERN),
    _user: dict = Depends(_require_editor),
):
    with database.db() as conn:
        collection = _get_collection_or_404(conn, system, collection_key)
        collections_repo.remove_collection_client(conn, collection.id, client_system)
    return {"removed": client_system}


@router.get("/suggestions/status")
def suggestions_status(_user: dict = Depends(_require_editor)):
    """建議問題（工具間助理 V1-S6）的進度，給管理者確認背景 worker 有沒有在做事：開放給助理的知識庫裡
    文件總數、已處理、失敗、等待中，與目前有效的問題數。不含任何文件或問題內容。"""
    with database.db() as conn:
        coverage =suggestions_repo.coverage(conn, config.suggest_client_system)
    return {
        "configured": config.suggest_ready, "client_system": config.suggest_client_system,
        "per_doc": config.suggest_per_doc, **coverage,
    }
