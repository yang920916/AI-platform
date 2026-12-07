import time
import traceback
from dataclasses import dataclass
from types import SimpleNamespace
from uuid import UUID

from . import chunker, collections_repo, database, embedding_cache_repo, folders_repo, hashing
from .config import config
from .embedding_client import embedding_client
from .errors import GenerationConflictError, HashMismatchError, StaleGenerationError
from .schemas import SnapshotDocumentIn, SnapshotRequest, SnapshotResponse


def plan_document_chunks(documents: list[SnapshotDocumentIn]) -> dict[str, list[chunker.ChunkDraft]]:
    """每份文件要存成哪些 chunk（chunker 是純函式，結果只取決於 content、
    metadata.title、chunking_strategy 與設定的字數）。strategy="none" 的
    原子記錄恆為單一 chunk、內容不變。"""
    plan: dict[str, list[chunker.ChunkDraft]] = {}
    for doc in documents:
        title = doc.metadata.get("title")
        plan[doc.external_ref] = chunker.plan_chunks(
            doc.content,
            strategy=doc.chunking_strategy,
            title=title if isinstance(title, str) else None,
            target_chars=config.chunk_target_chars,
            max_chars=config.chunk_max_chars,
            min_chars=config.chunk_min_chars,
        )
    return plan


def _draft_sha256(doc: SnapshotDocumentIn, draft: chunker.ChunkDraft) -> str:
    return doc.content_sha256 if draft.content == doc.content else hashing.compute_content_sha256(draft.content)


def verify_and_normalize_documents(documents: list[SnapshotDocumentIn]) -> None:
    """Pure validation gate; does not mutate its input. Raises
    HashMismatchError (422) listing every problem found in one shot."""
    bad_refs = [doc.external_ref for doc in documents if hashing.compute_content_sha256(doc.content) != doc.content_sha256]
    if bad_refs:
        raise HashMismatchError(f"content_sha256 does not match content for: {', '.join(bad_refs)}")

    seen = set()
    duplicates = set()
    for doc in documents:
        if doc.external_ref in seen:
            duplicates.add(doc.external_ref)
        seen.add(doc.external_ref)
    if duplicates:
        raise HashMismatchError(f"duplicate external_ref within one snapshot: {', '.join(sorted(duplicates))}")


def compute_and_verify_manifest(documents: list[SnapshotDocumentIn], claimed_manifest_sha256: str) -> str:
    server_hash = hashing.compute_manifest_sha256(documents)
    if server_hash != claimed_manifest_sha256:
        raise HashMismatchError("manifest_sha256 does not match the server-computed hash of the document set")
    return server_hash


def _replay_result(collection: SimpleNamespace, existing: SimpleNamespace, chunk_count: int) -> SnapshotResponse:
    """Same generation + same hash arriving again: a true idempotent no-op,
    no new work needed."""
    return SnapshotResponse(
        status="active" if collection.active_generation == existing.generation else "superseded",
        generation=existing.generation,
        active_generation=collection.active_generation,
        manifest_sha256=existing.manifest_sha256,
        document_count=existing.document_count,
        chunk_count=chunk_count,
        embedding_cache_hits=chunk_count,
        embedding_cache_misses=0,
        embedding_model=existing.embedding_model,
        embedding_revision=existing.embedding_revision,
        accepted_at=existing.accepted_at,
        completed_at=existing.completed_at,
        activated_at=existing.activated_at,
    )


@dataclass
class CompletionResult:
    cache_hits: int
    cache_misses: int
    became_active: bool


def complete_generation(
    collection_id: UUID, generation: int, chunk_rows: list[SimpleNamespace] | None = None,
    deadline_seconds: float | None = None,
) -> CompletionResult:
    """Phase B（算缺少的向量）＋Phase C（啟用）。同步路徑、RESUME、以及
    index_worker 共用這一份，所以三者的啟用規則不可能分岔。

    每算完一個向量就立刻寫進 embedding_cache（各自獨立的交易），所以中途
    逾時／失敗不會丟掉已完成的進度，下一次呼叫只會補剩下的。"""
    if chunk_rows is None:
        with database.db() as conn:
            chunk_rows = collections_repo.get_chunks_for_generation(conn, collection_id, generation)

    content_by_hash = {chunk.content_sha256: chunk.content for chunk in chunk_rows}
    with database.db() as conn:
        cached = embedding_cache_repo.lookup_cached(
            conn, list(content_by_hash), config.embedding_model, config.embedding_revision,
        )
    misses = [content_sha256 for content_sha256 in content_by_hash if content_sha256 not in cached]

    deadline = time.monotonic() + (deadline_seconds if deadline_seconds is not None else config.sync_accept_timeout_seconds)
    for content_sha256 in misses:
        if time.monotonic() > deadline:
            raise TimeoutError("sync accept timeout exceeded while computing embeddings")
        vector = embedding_client.embed(content_by_hash[content_sha256])
        if len(vector) != config.embedding_dim:
            raise RuntimeError(f"embedding dim mismatch: got {len(vector)}, configured {config.embedding_dim}")
        with database.db() as conn:
            embedding_cache_repo.insert_if_missing(
                conn, content_sha256, config.embedding_model, config.embedding_revision, config.embedding_dim, vector,
            )
    # On TimeoutError/EmbeddingUnavailableError/RuntimeError here the exception
    # propagates: generation stays "indexing", active_generation is untouched.
    # The sync caller gets a 5xx and a resend RESUMEs; index_worker records the
    # failure and retries with backoff.

    with database.db() as conn:
        still_missing = embedding_cache_repo.count_missing_for_generation(conn, collection_id, generation)
        if still_missing > 0:
            raise RuntimeError(f"{still_missing} chunks still missing embeddings after ingest")
        became_active = collections_repo.finalize_generation(conn, collection_id, generation)

    _prune_best_effort(collection_id)
    return CompletionResult(cache_hits=len(cached), cache_misses=len(misses), became_active=became_active)


def _prune_best_effort(collection_id: UUID) -> None:
    """清理舊 generation 失敗不該讓一次已經成功的寫入變成 5xx。"""
    try:
        with database.db() as conn:
            collections_repo.prune_old_generations(conn, collection_id, config.keep_generations)
    except Exception:
        traceback.print_exc()


def ingest_snapshot(system: str, collection_key: str, generation: int, request: SnapshotRequest) -> SnapshotResponse:
    """Top-level orchestrator for PUT /v1/collections/{collection_key}/snapshots/{generation}.

    Phase A -- one short, committed transaction (row accounting + idempotency/
    conflict checks + chunking; NO Ollama calls happen here).
    Phase B/C -- complete_generation(): cache lookup + Ollama on miss only,
    then activation. Skipped (left to index_worker) when the caller allowed
    async and the miss count is over config.sync_max_misses.
    """
    documents = request.documents
    verify_and_normalize_documents(documents)
    manifest_sha256 = compute_and_verify_manifest(documents, request.manifest_sha256)
    chunk_plan = plan_document_chunks(documents)

    deferred = False
    if request.allow_async:
        planned_hashes = {_draft_sha256(doc, draft) for doc in documents for draft in chunk_plan[doc.external_ref]}
        with database.db() as conn:
            cached_now = embedding_cache_repo.lookup_cached(
                conn, list(planned_hashes), config.embedding_model, config.embedding_revision,
            )
        deferred = len(planned_hashes - cached_now.keys()) > config.sync_max_misses

    # --- Phase A ---
    with database.db() as conn:
        # write_mode 只依 system 決定（已由 X-System-Key 解析、受信任），不
        # 採信 request body 裡任何欄位——目前只有 meeting-system 有對應的
        # 反向寫入 API（Phase 2b Slice 2），其餘呼叫端一律是 native（沒有
        # 實際使用情境，但保留這個預設值語意上仍然正確：沒有反向寫入代理
        # 就代表 rag-system 自己是唯一正本）。
        write_mode = "proxied" if system in config.proxied_systems else "native"
        collection = collections_repo.get_or_create_collection(
            conn, system, collection_key, write_mode=write_mode, origin_ref=request.origin_ref,
        )
        if write_mode == "proxied" and collection.just_created:
            # Phase 4 §3.5：第一次鏡像推送時自動授予來源系統自己查詢自己
            # collection的資格，省去管理者手動對每一個workspace操作一次的
            # 麻煩。刻意只在首次建立時做，不是每次推送都呼叫——否則管理者
            # 手動在/admin撤銷授權後，使用者下次編輯該workspace知識（觸發
            # 新一次推送)會悄悄把剛撤銷的授權復原，且管理者不會注意到，
            # 違反「明確撤銷動作要能持續生效」的基本預期。Native collection
            # （system="rag-system")不會觸發這個自動授予——system_api_keys
            # 裡根本沒有"rag-system"這個呼叫端身分，授予給它沒有意義。
            collections_repo.ensure_collection_client(conn, collection.id, system, granted_by="system:auto_mirror")
            if system in config.locked_on_create_systems:
                # 管理部知識庫：一建立就鎖住（限定部門、不給任何部門＝只有 rag:admin 看得到），也不放進任何預設資料夾；
                # 管理者放進「管理部」資料夾並設好可見範圍之後，才會有別人看得到。
                collections_repo.set_visibility_scope(conn, collection.id, "restricted")
            else:
                # 知識樹：鏡像進來的 workspace 一律放進「會議知識」資料夾（只做分類，
                # visibility_scope 維持 company，不改變任何人現在看得到什麼）。
                folders_repo.place_in_default_folder(conn, collection.id)
        existing = collections_repo.get_generation_row(conn, collection.id, generation)

        if existing is not None:
            if existing.manifest_sha256 != manifest_sha256:
                raise GenerationConflictError(generation, collection.received_generation)
            if existing.status == "ready":
                return _replay_result(
                    collection, existing, collections_repo.count_chunks_for_generation(conn, collection.id, generation),
                )
            # status is "indexing" (or "failed"): a previous attempt at this
            # exact generation+hash didn't finish. RESUME instead of redo --
            # Phase A's writes are already committed, so skip straight to
            # Phase B using the existing chunk rows.
            chunk_rows = collections_repo.get_chunks_for_generation(conn, collection.id, generation)
            already_deferred = bool(existing.deferred) and existing.status == "indexing"
        else:
            if generation <= collection.received_generation:
                raise StaleGenerationError(generation, collection.received_generation)
            collections_repo.insert_generation_row(
                conn, collection.id, generation, manifest_sha256, len(documents),
                config.embedding_model, config.embedding_revision, config.embedding_dim, deferred=deferred,
            )
            collections_repo.bump_received_generation(conn, collection.id, generation)
            chunk_rows = collections_repo.insert_documents_and_chunks(
                conn, collection.id, generation, documents, chunk_plan, config.embedding_model, config.embedding_revision,
            )
            already_deferred = deferred
    # Phase A's `with` block commits here.

    if request.allow_async and already_deferred:
        distinct_hashes = {c.content_sha256 for c in chunk_rows}
        with database.db() as conn:
            cached = embedding_cache_repo.lookup_cached(
                conn, list(distinct_hashes), config.embedding_model, config.embedding_revision,
            )
            generation_row = collections_repo.get_generation_row(conn, collection.id, generation)
            current = collections_repo.get_active_generation_row(conn, system, collection_key)
        return SnapshotResponse(
            status="indexing",
            generation=generation,
            active_generation=current.active_generation,
            manifest_sha256=manifest_sha256,
            document_count=len(documents),
            chunk_count=len(chunk_rows),
            embedding_cache_hits=len(cached),
            embedding_cache_misses=len(distinct_hashes) - len(cached),
            embedding_model=config.embedding_model,
            embedding_revision=config.embedding_revision,
            accepted_at=generation_row.accepted_at,
            completed_at=None,
            activated_at=None,
        )

    try:
        result = complete_generation(collection.id, generation, chunk_rows)
    except Exception as exc:
        # 呼叫端照舊收到 5xx（行為不變）；另外把原因記在這一版上，管理畫面才看得到
        # 為什麼停在「處理中」，之後 index_worker 也會接手重試。記錄本身失敗不能蓋掉
        # 原本的錯誤。
        try:
            with database.db() as conn:
                collections_repo.record_generation_error(
                    conn, collection.id, generation, f"{type(exc).__name__}: {exc}",
                )
        except Exception:
            traceback.print_exc()
        raise

    with database.db() as conn:
        final = collections_repo.get_active_generation_row(conn, system, collection_key)
        final_generation = collections_repo.get_generation_row(conn, collection.id, generation)

    return SnapshotResponse(
        status="active" if result.became_active else "superseded",
        generation=generation,
        active_generation=final.active_generation,
        manifest_sha256=manifest_sha256,
        document_count=len(documents),
        chunk_count=len(chunk_rows),
        embedding_cache_hits=result.cache_hits,
        embedding_cache_misses=result.cache_misses,
        embedding_model=config.embedding_model,
        embedding_revision=config.embedding_revision,
        accepted_at=final_generation.accepted_at,
        completed_at=final_generation.completed_at,
        activated_at=final_generation.activated_at,
    )
