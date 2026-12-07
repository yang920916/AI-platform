"""Phase 2b Slice 3: native (write_mode='native') collections -- rag-system
is its own source of truth here, not a mirror of some external system. All
native collections live under the fixed system name "rag-system" (the
honest answer to "which external system pushed this" for something rag-
system authored itself); the admin only picks a collection_key.

Every create/update/delete re-submits the FULL current document set as a
brand new generation through the *existing* snapshot_service.ingest_snapshot()
-- the same synchronous, embedding-cache-aware, activation-handling pipeline
Phase 1 already built and Phase 2 Slice 1's rag_mirror_client.py already
reuses this same "always send a complete snapshot, never a diff" pattern
from the other side of that same relationship. No separate native write
path is invented; this module is a thin caller of that one pipeline,
in-process (a plain function call, not a real HTTP round trip to itself)."""

import time
import uuid

from . import collections_repo, database, hashing, snapshot_service
from . import config as config_module
from .schemas import SnapshotDocumentIn, SnapshotRequest

NATIVE_SYSTEM = "rag-system"
CHUNKING_STRATEGY = "heading-v1"


def _chunking_version() -> str:
    """字數設定也放進版本字串：manifest hash 含 chunking_version，調整
    RAG_CHUNK_*_CHARS 之後同一份內容會得到新的 manifest，下一次寫入會
    依新設定重新切塊，而不是沿用舊切法。"""
    cfg = config_module.config
    # v2：標題偵測多認得「第一章／第一節」（法規、規章類文件）
    return f"rag-native-heading-v2:{cfg.chunk_target_chars}-{cfg.chunk_max_chars}-{cfg.chunk_min_chars}"


def _build_document(external_ref: str, title: str, body: str, source_file: str | None = None) -> SnapshotDocumentIn:
    content = f"{title}\n{body}".strip()
    metadata = {"title": title, "body": body}
    if source_file:
        # 檔案匯入的來源檔名：只當出處顯示，不參與內容與向量
        metadata["source_file"] = source_file
    return SnapshotDocumentIn(
        external_ref=external_ref,
        content=content,
        content_sha256=hashing.compute_content_sha256(content),
        metadata=metadata,
        chunking_strategy=CHUNKING_STRATEGY,
        chunking_version=_chunking_version(),
    )


def _ingest(collection_key: str, generation: int, documents: list[SnapshotDocumentIn]) -> tuple[int, bool]:
    """回傳 (這次的 generation 編號, 是否仍在背景建索引)。長文件的未命中
    chunk 數超過門檻時走非同步（allow_async）：這個 request 不等 embedding，
    由 index_worker 完成；UI 輪詢 active_generation 追上這個編號即可。"""
    manifest_sha256 = hashing.compute_manifest_sha256(documents)
    request = SnapshotRequest(manifest_sha256=manifest_sha256, documents=documents, allow_async=True)
    response = snapshot_service.ingest_snapshot(NATIVE_SYSTEM, collection_key, generation, request)
    return response.generation, response.status == "indexing"


def _saved_message(text: str, indexing: bool) -> str:
    if indexing:
        return f"✅ {text}（內容較長，索引建立中，完成後即可被檢索）"
    return f"✅ {text}"


def create_collection(collection_key: str) -> int:
    with database.db() as conn:
        existing = collections_repo.get_active_generation_row(conn, NATIVE_SYSTEM, collection_key)
    if existing is not None:
        raise ValueError(f"知識庫「{collection_key}」已經存在")
    generation, _indexing = _ingest(collection_key, 1, [])
    return generation


def _current_documents(collection_key: str) -> tuple[int, list[SnapshotDocumentIn]]:
    """以最近一次已收下的存檔為底，連同還在建索引的修改一併保留。

    下一版編號和讀取的版本綁在一起。若兩筆寫入同時基於同一版，
    ingest_snapshot 會用版本衝突擋下較晚送達的不同內容。
    """
    with database.db() as conn:
        row = collections_repo.get_active_generation_row(conn, NATIVE_SYSTEM, collection_key)
        generation = row.received_generation if row is not None else 0
        rows = collections_repo.list_documents_admin(conn, NATIVE_SYSTEM, collection_key, generation=generation)
    documents = []
    for row in rows:
        metadata = row.metadata or {}
        documents.append(_build_document(
            row.external_ref, metadata.get("title", ""), metadata.get("body", ""), metadata.get("source_file"),
        ))
    return generation, documents


def create_document(collection_key: str, title: str, body: str, source_file: str | None = None) -> tuple[int, str]:
    title = (title or "").strip()
    body = (body or "").strip()
    if not title:
        raise ValueError("請填寫標題。")
    base_generation, documents = _current_documents(collection_key)
    external_ref = f"native-{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
    documents.append(_build_document(external_ref, title, body, source_file))
    generation, indexing = _ingest(collection_key, base_generation + 1, documents)
    return generation, _saved_message(f"已新增知識：「{title}」", indexing)


def create_documents(collection_key: str, items: list[dict]) -> tuple[int, str, int]:
    """一次新增多份文件（例如批次匯入檔案）：整批只產生一個 generation、一次
    建立索引，而不是每份各自重寫一次整個知識庫。items 每筆需有 title，body
    與 source_file 選填；任一筆沒有標題就整批拒絕，不會寫入一半。"""
    if not items:
        raise ValueError("沒有要新增的內容。")
    prepared = []
    for index, item in enumerate(items, start=1):
        title = str(item.get("title") or "").strip()
        body = str(item.get("body") or "").strip()
        if not title:
            raise ValueError(f"第 {index} 筆沒有標題。")
        prepared.append((title, body, (str(item.get("source_file") or "").strip() or None)))

    base_generation, documents = _current_documents(collection_key)
    stamp = int(time.time() * 1000)
    for offset, (title, body, source_file) in enumerate(prepared):
        external_ref = f"native-{stamp}-{offset}-{uuid.uuid4().hex[:8]}"
        documents.append(_build_document(external_ref, title, body, source_file))
    generation, indexing = _ingest(collection_key, base_generation + 1, documents)
    return generation, _saved_message(f"已新增 {len(prepared)} 份知識", indexing), len(prepared)


def update_document(collection_key: str, external_ref: str, title: str, body: str) -> tuple[int, str]:
    title = (title or "").strip()
    body = (body or "").strip()
    base_generation, documents = _current_documents(collection_key)
    index = next((i for i, doc in enumerate(documents) if doc.external_ref == external_ref), None)
    if index is None:
        raise LookupError("record not found")
    # 更新內容時保留原本的來源檔名
    documents[index] = _build_document(external_ref, title, body, documents[index].metadata.get("source_file"))
    generation, indexing = _ingest(collection_key, base_generation + 1, documents)
    return generation, _saved_message(f"已儲存：{title}", indexing)


def delete_document(collection_key: str, external_ref: str) -> tuple[int, str]:
    base_generation, documents = _current_documents(collection_key)
    index = next((i for i, doc in enumerate(documents) if doc.external_ref == external_ref), None)
    if index is None:
        raise LookupError("record not found")
    removed_title = documents[index].metadata.get("title", external_ref)
    del documents[index]
    generation, indexing = _ingest(collection_key, base_generation + 1, documents)
    return generation, _saved_message(f"已刪除：{removed_title}", indexing)
