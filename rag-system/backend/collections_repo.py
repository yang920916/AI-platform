import json
from types import SimpleNamespace
from uuid import UUID

import psycopg2.extras

from . import folders_repo, permissions
from .chunker import ChunkDraft
from .hashing import compute_content_sha256
from .schemas import SnapshotDocumentIn


def _row(cur) -> SimpleNamespace | None:
    record = cur.fetchone()
    return SimpleNamespace(**record) if record is not None else None


def _chain(department) -> list[str]:
    """接受部門鏈（list）、單一部門名稱（舊呼叫端）或 None，一律轉成 list，
    供 `dg.department = ANY(%s::text[])` 使用。"""
    if department is None or department == "":
        return []
    if isinstance(department, (list, tuple)):
        return [str(name) for name in department if name]
    return [str(department)]


def _rows(cur) -> list[SimpleNamespace]:
    return [SimpleNamespace(**record) for record in cur.fetchall()]


def get_or_create_collection(
    conn, system: str, collection_key: str, write_mode: str = "native", origin_ref: str | None = None,
) -> SimpleNamespace:
    """The FOR UPDATE is what serializes two concurrent PUTs to the SAME
    collection_key so "generation must be strictly increasing" is race-free
    -- must be called inside Phase A's transaction, never on its own.

    write_mode/origin_ref (Phase 2b Slice 2) only apply on first creation --
    ON CONFLICT DO NOTHING means an existing row's write_mode never gets
    silently changed by a later snapshot push, and origin_ref is refreshed
    separately below since a caller might rename/re-derive it without the
    collection itself being new (harmless either way, it's purely informational
    for the reverse-write proxy, never part of the collection_key identity)."""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            INSERT INTO collections (system, collection_key, write_mode, origin_ref)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (system, collection_key) DO NOTHING
            """,
            (system, collection_key, write_mode, origin_ref),
        )
        just_created = cur.rowcount == 1
        if origin_ref is not None:
            cur.execute(
                """
                UPDATE collections SET origin_ref = %s
                WHERE system = %s AND collection_key = %s AND origin_ref IS DISTINCT FROM %s
                """,
                (origin_ref, system, collection_key, origin_ref),
            )
        cur.execute(
            "SELECT * FROM collections WHERE system = %s AND collection_key = %s FOR UPDATE",
            (system, collection_key),
        )
        row = _row(cur)
        row.just_created = just_created
        return row


def get_generation_row(conn, collection_id: UUID, generation: int) -> SimpleNamespace | None:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            "SELECT * FROM collection_generations WHERE collection_id = %s AND generation = %s",
            (str(collection_id), generation),
        )
        return _row(cur)


def insert_generation_row(
    conn, collection_id: UUID, generation: int, manifest_sha256: str, document_count: int,
    embedding_model: str, embedding_revision: int, embedding_dim: int, deferred: bool = False,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO collection_generations
                (collection_id, generation, manifest_sha256, status, document_count,
                 embedding_model, embedding_revision, embedding_dim, accepted_at, deferred)
            VALUES (%s, %s, %s, 'indexing', %s, %s, %s, %s, now(), %s)
            """,
            (str(collection_id), generation, manifest_sha256, document_count,
             embedding_model, embedding_revision, embedding_dim, deferred),
        )


def bump_received_generation(conn, collection_id: UUID, generation: int) -> None:
    """Always called in the same Phase-A transaction as insert_generation_row,
    keeping the invariant "received_generation == the highest generation with
    a collection_generations row" atomic."""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE collections SET received_generation = %s, updated_at = now() WHERE id = %s",
            (generation, str(collection_id)),
        )


def insert_documents_and_chunks(
    conn, collection_id: UUID, generation: int, documents: list[SnapshotDocumentIn],
    chunk_plan: dict[str, list[ChunkDraft]], embedding_model: str, embedding_revision: int,
) -> list[SimpleNamespace]:
    """批次寫入：一次寫入所有 documents、再一次寫入所有 chunks（長文件一份
    就可能有幾十個 chunk，逐筆 INSERT 會讓每次編輯的寫入量跟著放大）。
    chunk_plan 以 external_ref 為鍵，由 snapshot_service 依 chunker 算好；
    strategy="none" 的文件恰好一個 chunk、內容與 document 相同。"""
    if not documents:
        return []

    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        document_rows = psycopg2.extras.execute_values(
            cur,
            """
            INSERT INTO documents
                (collection_id, generation, external_ref, content, content_sha256,
                 metadata, chunking_strategy, chunking_version)
            VALUES %s
            RETURNING id, external_ref
            """,
            [
                (str(collection_id), generation, doc.external_ref, doc.content, doc.content_sha256,
                 json.dumps(doc.metadata, ensure_ascii=False), doc.chunking_strategy, doc.chunking_version)
                for doc in documents
            ],
            fetch=True,
        )
        document_id_by_ref = {row["external_ref"]: row["id"] for row in document_rows}

        chunk_values = []
        for doc in documents:
            for draft in chunk_plan[doc.external_ref]:
                chunk_values.append((
                    str(document_id_by_ref[doc.external_ref]), draft.index, draft.content,
                    compute_content_sha256(draft.content) if draft.content != doc.content else doc.content_sha256,
                    doc.chunking_version, embedding_model, embedding_revision, list(draft.heading_path),
                ))
        chunk_rows = psycopg2.extras.execute_values(
            cur,
            """
            INSERT INTO chunks
                (document_id, chunk_index, content, content_sha256, chunking_version,
                 embedding_model, embedding_revision, heading_path)
            VALUES %s
            RETURNING id, chunk_index, content, content_sha256
            """,
            chunk_values,
            fetch=True,
        )
    return [SimpleNamespace(**row) for row in chunk_rows]


def get_chunks_for_generation(conn, collection_id: UUID, generation: int) -> list[SimpleNamespace]:
    """Used only on RESUME (existing generation found in 'indexing' status --
    see snapshot_service): re-fetches the chunk rows Phase A already wrote,
    instead of re-inserting them."""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT c.id, c.chunk_index, c.content, c.content_sha256
            FROM chunks c
            JOIN documents d ON d.id = c.document_id
            WHERE d.collection_id = %s AND d.generation = %s
            """,
            (str(collection_id), generation),
        )
        return _rows(cur)


def finalize_generation(conn, collection_id: UUID, generation: int) -> bool:
    """Called in Phase C, inside the caller's already-open transaction, only
    after count_missing_for_generation == 0. Returns True if this generation
    just became active, False if a higher generation already won the race
    (this one is marked superseded instead)."""
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE collection_generations SET status = 'ready', completed_at = now(), error = NULL
            WHERE collection_id = %s AND generation = %s
            """,
            (str(collection_id), generation),
        )
        cur.execute(
            """
            UPDATE collections SET active_generation = %s, updated_at = now()
            WHERE id = %s AND (active_generation IS NULL OR active_generation < %s)
            """,
            (generation, str(collection_id), generation),
        )
        became_active = cur.rowcount == 1

        if became_active:
            cur.execute(
                "UPDATE collection_generations SET activated_at = now() WHERE collection_id = %s AND generation = %s",
                (str(collection_id), generation),
            )
            cur.execute(
                """
                UPDATE collection_generations SET status = 'superseded'
                WHERE collection_id = %s AND generation < %s AND status = 'ready'
                """,
                (str(collection_id), generation),
            )
        else:
            cur.execute("SELECT active_generation FROM collections WHERE id = %s", (str(collection_id),))
            if cur.fetchone()[0] == generation:
                # 並行的另一個呼叫（同一 generation 的重送、或 index_worker）已經
                # 把它啟用了：這次是冪等的重複確認，不是「被更高 generation
                # 取代」，不可以把正在 active 的 generation 標成 superseded。
                return True
            cur.execute(
                "UPDATE collection_generations SET status = 'superseded' WHERE collection_id = %s AND generation = %s",
                (str(collection_id), generation),
            )
    return became_active


def count_chunks_for_generation(conn, collection_id: UUID, generation: int) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT count(*) FROM chunks c JOIN documents d ON d.id = c.document_id
            WHERE d.collection_id = %s AND d.generation = %s
            """,
            (str(collection_id), generation),
        )
        return cur.fetchone()[0]


def claim_pending_generation(conn, lease_seconds: int, stale_seconds: int) -> SimpleNamespace | None:
    """index_worker 認領一個還沒建好索引的 generation：
    FOR UPDATE SKIP LOCKED 讓多個 worker 不會拿到同一筆，租約到期（worker
    當機）後可被重新認領。最舊的先處理。可認領的有三種：

    1. indexing 且 deferred：呼叫端同意非同步，本來就是交給 worker 的。
    2. indexing 且不是 deferred，但收下超過 stale_seconds 還沒完成：同步推送
       算向量失敗／逾時後被丟著（呼叫端不會重試），由 worker 接手補完。
       時間還沒到的同步請求仍在自己處理，不搶。
    3. failed 且仍是這個 collection 的最新一版：暫時性問題（例如 Ollama 掛了
       一陣子）超過重試上限後，仍以租約的退避間隔（最久 5 分鐘）繼續慢慢重試，
       等服務恢復就自己補完。不是最新的 failed 版本永遠不會被啟用，不重試。"""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            UPDATE collection_generations g
            SET locked_until = now() + make_interval(secs => %s)
            WHERE (g.collection_id, g.generation) = (
                SELECT cg.collection_id, cg.generation FROM collection_generations cg
                WHERE (
                        (cg.status = 'indexing'
                         AND (cg.deferred OR cg.accepted_at < now() - make_interval(secs => %s)))
                     OR (cg.status = 'failed'
                         AND cg.generation = (SELECT received_generation FROM collections c WHERE c.id = cg.collection_id))
                  )
                  AND (cg.locked_until IS NULL OR cg.locked_until < now())
                ORDER BY cg.accepted_at, cg.generation
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            RETURNING g.collection_id, g.generation, g.attempts
            """,
            (lease_seconds, stale_seconds),
        )
        return _row(cur)


def record_generation_error(conn, collection_id: UUID, generation: int, error: str) -> None:
    """同步路徑算向量失敗時，只把原因記下來讓管理畫面看得到：不增加 attempts、
    不動租約（重試與退避由 index_worker 之後接手時才開始算）。已經 ready／
    superseded 的不覆寫。"""
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE collection_generations SET error = %s
            WHERE collection_id = %s AND generation = %s AND status IN ('indexing', 'failed')
            """,
            (error[:500], str(collection_id), generation),
        )


def record_generation_failure(conn, collection_id: UUID, generation: int, error: str, max_attempts: int) -> str:
    """暫時性失敗：attempts+1、記錄錯誤、以指數退避重設租約；達到上限標成
    failed（呼叫端之後重送同一 generation 仍可 RESUME）。回傳新的 status。"""
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE collection_generations
            SET attempts = attempts + 1,
                error = %s,
                status = CASE WHEN attempts + 1 >= %s THEN 'failed' ELSE status END,
                locked_until = now() + make_interval(secs => LEAST(300, 5 * power(2, attempts)))
            WHERE collection_id = %s AND generation = %s
            RETURNING status
            """,
            (error[:500], max_attempts, str(collection_id), generation),
        )
        return cur.fetchone()[0]


def get_collection_row_by_id(conn, collection_id: UUID) -> SimpleNamespace | None:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT * FROM collections WHERE id = %s", (str(collection_id),))
        return _row(cur)


def release_generation_lease(conn, collection_id: UUID, generation: int) -> None:
    """worker 這一輪只是時間用完（已經算好的向量都已落地），不是失敗：立刻
    釋放租約讓下一輪接著做，不增加 attempts。"""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE collection_generations SET locked_until = NULL WHERE collection_id = %s AND generation = %s",
            (str(collection_id), generation),
        )


def mark_generation_superseded(conn, collection_id: UUID, generation: int) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE collection_generations SET status = 'superseded', completed_at = now()
            WHERE collection_id = %s AND generation = %s AND status = 'indexing'
            """,
            (str(collection_id), generation),
        )


def prune_old_generations(conn, collection_id: UUID, keep: int) -> int:
    """只保留最新的 `keep` 個 generation，並且絕不刪除 active 或比 active 更
    新的（仍在建索引的）generation。documents／chunks 由外鍵 CASCADE 一併
    刪除；embedding_cache 是內容定址、與 generation 無關，不受影響。
    回傳刪除的 generation 數。"""
    with conn.cursor() as cur:
        cur.execute(
            """
            DELETE FROM collection_generations
            WHERE collection_id = %s
              AND generation < (SELECT active_generation FROM collections WHERE id = %s)
              AND generation NOT IN (
                  SELECT generation FROM collection_generations
                  WHERE collection_id = %s ORDER BY generation DESC LIMIT %s
              )
            """,
            (str(collection_id), str(collection_id), str(collection_id), keep),
        )
        return cur.rowcount


def get_active_generation_row(conn, system: str, collection_key: str) -> SimpleNamespace | None:
    """Used by both the status endpoint and query_service's freshness gate."""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            "SELECT * FROM collections WHERE system = %s AND collection_key = %s",
            (system, collection_key),
        )
        return _row(cur)


def get_active_generation_infos(conn, collection_ids: list) -> dict[str, SimpleNamespace]:
    """多知識庫查詢用：每個知識庫目前 active generation 的向量版本與建立時間，
    以 str(collection_id) 為鍵。沒有 active generation 的不會出現在結果裡。"""
    if not collection_ids:
        return {}
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT c.id AS collection_id, g.embedding_model, g.embedding_revision, g.activated_at, g.generation
            FROM collections c
            JOIN collection_generations g ON g.collection_id = c.id AND g.generation = c.active_generation
            WHERE c.id = ANY(%s::uuid[])
            """,
            ([str(collection_id) for collection_id in collection_ids],),
        )
        return {str(row.collection_id): row for row in _rows(cur)}


def fetch_ready_chunks_for_collections(conn, collection_ids: list) -> list[SimpleNamespace]:
    """一次取回多個知識庫「目前 active generation」的全部可檢索 chunk（單一
    查詢，不是每個知識庫各查一次）。每一列帶 collection_id 供出處使用。"""
    if not collection_ids:
        return []
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT col.id AS collection_id, c.id AS chunk_id, c.chunk_index, c.content, c.heading_path,
                   d.external_ref, d.metadata, ec.embedding
            FROM collections col
            JOIN documents d ON d.collection_id = col.id AND d.generation = col.active_generation
            JOIN chunks c ON c.document_id = d.id
            JOIN embedding_cache ec
              ON ec.content_sha256 = c.content_sha256
             AND ec.embedding_model = c.embedding_model
             AND ec.embedding_revision = c.embedding_revision
            WHERE col.id = ANY(%s::uuid[])
            """,
            ([str(collection_id) for collection_id in collection_ids],),
        )
        rows = _rows(cur)
    for row in rows:
        row.collection_id = str(row.collection_id)
        row.embedding = [float(v) for v in row.embedding]
    return rows


def fetch_ready_chunks_for_active_generation(
    conn, collection_id: UUID, active_generation: int, metadata_filter: dict | None,
) -> list[SimpleNamespace]:
    """INNER JOIN (not LEFT) is intentional: by the time a generation is
    active, every one of its chunks is guaranteed to have a cache row (the
    activation invariant), so this is a correctness assertion as much as a
    query. Phase 1 metadata_filter is a single JSONB @> containment check --
    naturally ANDs every key the caller supplies, no server-side key
    whitelist yet (nothing concrete to whitelist against without a real
    caller)."""
    query = """
        SELECT c.id AS chunk_id, c.chunk_index, c.content, c.heading_path, d.external_ref, d.metadata, ec.embedding
        FROM chunks c
        JOIN documents d ON d.id = c.document_id
        JOIN embedding_cache ec
          ON ec.content_sha256 = c.content_sha256
         AND ec.embedding_model = c.embedding_model
         AND ec.embedding_revision = c.embedding_revision
        WHERE d.collection_id = %s AND d.generation = %s
    """
    params: list = [str(collection_id), active_generation]
    if metadata_filter:
        query += " AND d.metadata @> %s::jsonb"
        params.append(json.dumps(metadata_filter, ensure_ascii=False))

    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(query, params)
        rows = _rows(cur)
    for row in rows:
        row.embedding = [float(v) for v in row.embedding]
    return rows


def list_collections_admin(conn, user: dict) -> list[SimpleNamespace]:
    """Cross-tenant listing for the admin page (backend/routes_admin.py).
    Includes the latest (highest-generation) row's status/document_count/
    embedding_model for each collection, if any exists, plus write_mode
    (Phase 2b Slice 2) and visibility_scope/grant counts (permission
    management) so the UI knows whether to show edit controls and badges.

    The department/view-grant JOINs happen once, in SQL, across every row
    (not fetch-then-filter per row); the actual allow/deny branching stays
    in permissions.can_view() so this and get_collection_permission_context()
    share one predicate instead of two implementations drifting apart."""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT c.id AS collection_id, c.system, c.collection_key, c.received_generation, c.active_generation,
                   c.write_mode, c.origin_ref, c.visibility_scope, c.folder_id,
                   g.status AS latest_status, g.document_count AS latest_document_count,
                   g.embedding_model AS latest_embedding_model,
                   ag.embedding_model AS active_embedding_model, ag.embedding_revision AS active_embedding_revision,
                   g.error AS latest_error, g.accepted_at AS latest_accepted_at, g.attempts AS latest_attempts,
                   vg.grant_type AS view_grant_type,
                   (eg.subject_id IS NOT NULL) AS has_edit_grant,
                   EXISTS (
                       SELECT 1 FROM collection_department_grants dg
                       WHERE dg.collection_id = c.id AND dg.department = ANY(%s::text[])
                   ) AS department_matches,
                   (SELECT count(*) FROM collection_department_grants dg WHERE dg.collection_id = c.id) AS department_grant_count,
                   (SELECT count(*) FROM collection_view_grants ivg WHERE ivg.collection_id = c.id) AS view_grant_count
            FROM collections c
            LEFT JOIN collection_generations g
              ON g.collection_id = c.id AND g.generation = c.received_generation
            LEFT JOIN collection_generations ag
              ON ag.collection_id = c.id AND ag.generation = c.active_generation
            LEFT JOIN collection_view_grants vg
              ON vg.collection_id = c.id AND vg.subject_id = %s
            LEFT JOIN collection_edit_grants eg
              ON eg.collection_id = c.id AND eg.subject_id = %s
            ORDER BY c.system, c.collection_key
            """,
            (permissions.department_chain(user), user.get("subject_id"), user.get("subject_id")),
        )
        rows = _rows(cur)
    for row in rows:
        row.collection_id = str(row.collection_id)
        row.folder_id = str(row.folder_id) if row.folder_id else None
    # 沿用資料夾的 collection 先解析成實際生效的範圍，再套同一個 can_view
    folders_repo.apply_inheritance(conn, rows, permissions.department_chain(user))
    folders_repo.apply_folder_edit(conn, rows, user.get("subject_id"), permissions.department_chain(user))
    if permissions.RAG_ADMIN in user.get("roles", []):
        return rows
    return [row for row in rows if permissions.can_view(user, row)]


def indexing_progress(conn, collection_ids: list) -> dict[str, tuple[int, int]]:
    """正在建索引（status=indexing）的最新一版，向量算到哪：{collection_id: (已算好的段數, 全部段數)}。
    已算好＝這一段在 embedding_cache 裡已經有它那個模型／版本的向量（跟啟用前的檢查是同一個條件）。
    只回傳真的在建索引的知識庫；後台列表用它顯示「重新計算中 45/89 段」。"""
    if not collection_ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT c.id, count(ch.id) AS total, count(ec.content_sha256) AS done
            FROM collections c
            JOIN collection_generations g
              ON g.collection_id = c.id AND g.generation = c.received_generation AND g.status = 'indexing'
            JOIN documents d ON d.collection_id = c.id AND d.generation = g.generation
            JOIN chunks ch ON ch.document_id = d.id
            LEFT JOIN embedding_cache ec
              ON ec.content_sha256 = ch.content_sha256
             AND ec.embedding_model = ch.embedding_model
             AND ec.embedding_revision = ch.embedding_revision
            WHERE c.id = ANY(%s::uuid[])
            GROUP BY c.id
            """,
            ([str(collection_id) for collection_id in collection_ids],),
        )
        return {str(row[0]): (int(row[2]), int(row[1])) for row in cur.fetchall()}


def get_collection_permission_context(
    conn, system: str, collection_key: str, subject_id: str | None, department: str | list[str] | None,
) -> SimpleNamespace | None:
    """Everything permissions.can_view()/can_edit() need for ONE collection,
    in one query: the base collections row plus this subject's own
    view_grant (if any), whether they have an edit_grant, and whether their
    department matches ANY department_grant row. Column names match
    list_collections_admin's query so both feed the same predicates."""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT c.*,
                   vg.grant_type AS view_grant_type,
                   (eg.subject_id IS NOT NULL) AS has_edit_grant,
                   EXISTS (
                       SELECT 1 FROM collection_department_grants dg
                       WHERE dg.collection_id = c.id AND dg.department = ANY(%s::text[])
                   ) AS department_matches
            FROM collections c
            LEFT JOIN collection_view_grants vg ON vg.collection_id = c.id AND vg.subject_id = %s
            LEFT JOIN collection_edit_grants eg ON eg.collection_id = c.id AND eg.subject_id = %s
            WHERE c.system = %s AND c.collection_key = %s
            """,
            (_chain(department), subject_id, subject_id, system, collection_key),
        )
        row = _row(cur)
    if row is not None:
        folders_repo.apply_inheritance(conn, [row], _chain(department))
        folders_repo.apply_folder_edit(conn, [row], subject_id, _chain(department))
    return row


def list_department_grants(conn, collection_id: UUID) -> list[SimpleNamespace]:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            "SELECT department FROM collection_department_grants WHERE collection_id = %s ORDER BY department",
            (str(collection_id),),
        )
        return _rows(cur)


def replace_department_grants(conn, collection_id: UUID, departments: list[str], granted_by: str) -> None:
    """Batch overwrite, not incremental add/remove -- matches the UI's own
    "勾一勾、按儲存" checklist shape (企劃書§五 5.2), not a series of
    individual add/remove calls."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM collection_department_grants WHERE collection_id = %s", (str(collection_id),))
        for department in departments:
            cur.execute(
                "INSERT INTO collection_department_grants (collection_id, department, granted_by) VALUES (%s, %s, %s)",
                (str(collection_id), department, granted_by),
            )


def set_visibility_scope(conn, collection_id: UUID, visibility_scope: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE collections SET visibility_scope = %s, updated_at = now() WHERE id = %s",
            (visibility_scope, str(collection_id)),
        )


def list_view_grants(conn, collection_id: UUID) -> list[SimpleNamespace]:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            "SELECT subject_id, username_snapshot, grant_type FROM collection_view_grants WHERE collection_id = %s ORDER BY username_snapshot",
            (str(collection_id),),
        )
        return _rows(cur)


def upsert_view_grant(
    conn, collection_id: UUID, subject_id: str, grant_type: str, username_snapshot: str | None, granted_by_subject_id: str,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO collection_view_grants (collection_id, subject_id, grant_type, username_snapshot, granted_by_subject_id)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (collection_id, subject_id) DO UPDATE SET
                grant_type = excluded.grant_type,
                username_snapshot = excluded.username_snapshot,
                granted_by_subject_id = excluded.granted_by_subject_id,
                granted_at = now()
            """,
            (str(collection_id), subject_id, grant_type, username_snapshot, granted_by_subject_id),
        )


def delete_view_grant(conn, collection_id: UUID, subject_id: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM collection_view_grants WHERE collection_id = %s AND subject_id = %s",
            (str(collection_id), subject_id),
        )


def list_edit_grants(conn, collection_id: UUID) -> list[SimpleNamespace]:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            "SELECT subject_id, username_snapshot FROM collection_edit_grants WHERE collection_id = %s ORDER BY username_snapshot",
            (str(collection_id),),
        )
        return _rows(cur)


def upsert_edit_grant(
    conn, collection_id: UUID, subject_id: str, username_snapshot: str | None, granted_by_subject_id: str,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO collection_edit_grants (collection_id, subject_id, username_snapshot, granted_by_subject_id)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (collection_id, subject_id) DO UPDATE SET
                username_snapshot = excluded.username_snapshot,
                granted_by_subject_id = excluded.granted_by_subject_id,
                granted_at = now()
            """,
            (str(collection_id), subject_id, username_snapshot, granted_by_subject_id),
        )


def delete_edit_grant(conn, collection_id: UUID, subject_id: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM collection_edit_grants WHERE collection_id = %s AND subject_id = %s",
            (str(collection_id), subject_id),
        )


def list_collection_clients(conn, collection_id: UUID) -> list[SimpleNamespace]:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            "SELECT client_system, granted_by, granted_at FROM collection_clients WHERE collection_id = %s ORDER BY client_system",
            (str(collection_id),),
        )
        return _rows(cur)


def ensure_collection_client(conn, collection_id: UUID, client_system: str, granted_by: str) -> None:
    """Idempotent -- shared by the admin-UI grant route and
    snapshot_service's first-mirror auto-grant (see its own comment for why
    that caller only invokes this on just_created, not on every push)."""
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO collection_clients (collection_id, client_system, granted_by)
            VALUES (%s, %s, %s)
            ON CONFLICT (collection_id, client_system) DO NOTHING
            """,
            (str(collection_id), client_system, granted_by),
        )


def remove_collection_client(conn, collection_id: UUID, client_system: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM collection_clients WHERE collection_id = %s AND client_system = %s",
            (str(collection_id), client_system),
        )


def get_collection_permission_context_by_id(
    conn, collection_id: UUID, subject_id: str | None, department: str | list[str] | None, client_system: str,
) -> SimpleNamespace | None:
    """/v1/me/* equivalent of get_collection_permission_context -- same
    columns (so permissions.can_view/can_edit work unchanged), keyed by
    collection_id instead of (system, collection_key) since a client system
    querying a native collection has no "system" of its own to match on,
    plus one extra column: client_allowed (was this collection granted to
    this calling client_system at all -- checked before can_view, see
    routes_me.py)."""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT c.*,
                   vg.grant_type AS view_grant_type,
                   (eg.subject_id IS NOT NULL) AS has_edit_grant,
                   EXISTS (
                       SELECT 1 FROM collection_department_grants dg
                       WHERE dg.collection_id = c.id AND dg.department = ANY(%s::text[])
                   ) AS department_matches,
                   EXISTS (
                       SELECT 1 FROM collection_clients cc
                       WHERE cc.collection_id = c.id AND cc.client_system = %s
                   ) AS client_allowed
            FROM collections c
            LEFT JOIN collection_view_grants vg ON vg.collection_id = c.id AND vg.subject_id = %s
            LEFT JOIN collection_edit_grants eg ON eg.collection_id = c.id AND eg.subject_id = %s
            WHERE c.id = %s
            """,
            (_chain(department), client_system, subject_id, subject_id, str(collection_id)),
        )
        row = _row(cur)
    if row is not None:
        folders_repo.apply_inheritance(conn, [row], _chain(department))
        folders_repo.apply_folder_edit(conn, [row], subject_id, _chain(department))
    return row


def list_collections_for_client(conn, client_system: str, subject_id: str | None, department: str | list[str] | None) -> list[SimpleNamespace]:
    """GET /v1/me/collections: first narrow to collections this calling
    client_system has any standing to query at all (the collection_clients
    gate), then let the caller filter the result with permissions.can_view
    -- same predicate list_collections_admin uses, so a user sees the same
    answer through /v1/me/* as they would through /admin. Does NOT shortcut
    rag:admin past the client_system gate: a user having rag:admin in
    rag-system doesn't mean meeting-system itself is allowed to surface that
    collection to them (the client gate and the per-user ACL are orthogonal
    checks, per §4.4's ordering)."""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT c.*,
                   vg.grant_type AS view_grant_type,
                   EXISTS (
                       SELECT 1 FROM collection_department_grants dg
                       WHERE dg.collection_id = c.id AND dg.department = ANY(%s::text[])
                   ) AS department_matches
            FROM collections c
            JOIN collection_clients cc ON cc.collection_id = c.id AND cc.client_system = %s
            LEFT JOIN collection_view_grants vg ON vg.collection_id = c.id AND vg.subject_id = %s
            ORDER BY c.system, c.collection_key
            """,
            (_chain(department), client_system, subject_id),
        )
        rows = _rows(cur)
    return folders_repo.apply_inheritance(conn, rows, _chain(department))


def insert_query_audit_log(
    conn, *, request_id: str | None, client_system: str, subject_id: str | None,
    department_snapshot: str | None, collection_id: UUID | None, collection_key_snapshot: str | None,
    decision: str, deny_reason: str | None = None, match_count: int | None = None, query_ms: float | None = None,
    collections_searched: int | None = None, top_score: float | None = None,
) -> None:
    """§6.7：每一次 /v1/me/* 代理查詢的稽核紀錄，不記chunk實際內容、不記
    bearer token（見0005migration的table comment）。"""
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO query_audit_log
                (request_id, client_system, subject_id, department_snapshot,
                 collection_id, collection_key_snapshot, decision, deny_reason,
                 match_count, query_ms, collections_searched, top_score)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (request_id, client_system, subject_id, department_snapshot,
             str(collection_id) if collection_id else None, collection_key_snapshot,
             decision, deny_reason, match_count, query_ms, collections_searched, top_score),
        )


def list_documents_admin(conn, system: str, collection_key: str, *, generation: int | None = None) -> list[SimpleNamespace]:
    """List documents and vector status, defaulting to the active generation."""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT d.external_ref, d.content, d.metadata,
                   count(ch.id) AS chunk_count,
                   bool_and(ec.content_sha256 IS NOT NULL) AS has_embedding
            FROM collections c
            JOIN documents d ON d.collection_id = c.id AND d.generation = COALESCE(%s, c.active_generation)
            JOIN chunks ch ON ch.document_id = d.id
            LEFT JOIN embedding_cache ec
              ON ec.content_sha256 = ch.content_sha256
             AND ec.embedding_model = ch.embedding_model
             AND ec.embedding_revision = ch.embedding_revision
            WHERE c.system = %s AND c.collection_key = %s
            GROUP BY d.id, d.external_ref, d.content, d.metadata
            ORDER BY d.external_ref
            """,
            (generation, system, collection_key),
        )
        return _rows(cur)


def count_active_documents(conn, collection_ids: list) -> dict[str, int]:
    """每個知識庫目前 active generation 裡有幾份文件（以 str(collection_id) 為鍵；沒有 active generation 的是 0）。"""
    if not collection_ids:
        return {}
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT c.id AS collection_id, count(d.id) AS n
            FROM collections c
            LEFT JOIN documents d ON d.collection_id = c.id AND d.generation = c.active_generation
            WHERE c.id = ANY(%s::uuid[])
            GROUP BY c.id
            """,
            ([str(collection_id) for collection_id in collection_ids],),
        )
        return {str(row.collection_id): int(row.n) for row in _rows(cur)}


def list_active_documents(conn, collection_id: UUID, limit: int) -> list[SimpleNamespace]:
    """目前 active generation 裡的文件（只有編號與 metadata，不含全文），依編號排序；limit 之外的不取。"""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT d.external_ref, d.metadata
            FROM collections c
            JOIN documents d ON d.collection_id = c.id AND d.generation = c.active_generation
            WHERE c.id = %s
            ORDER BY d.external_ref LIMIT %s
            """,
            (str(collection_id), limit),
        )
        return _rows(cur)


def get_active_document(conn, collection_id: UUID, external_ref: str) -> SimpleNamespace | None:
    """目前 active generation 裡的一份文件（全文）；沒有 active generation 或文件不在就是 None。"""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT d.external_ref, d.content, d.metadata
            FROM collections c
            JOIN documents d ON d.collection_id = c.id AND d.generation = c.active_generation
            WHERE c.id = %s AND d.external_ref = %s
            """,
            (str(collection_id), external_ref),
        )
        return _row(cur)
