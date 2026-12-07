"""建議問題（doc_suggestions／doc_suggestion_runs）的資料庫存取，見 migration 0010。

讀取一律 JOIN「目前 active generation 裡同一份文件、同一個 content_sha256」：文件改過或刪掉的那一刻，
舊的建議問題就不會再出現（不用等清理）；purge_orphans 只是把已經沒用的列清掉，省空間。"""

import psycopg2.extras

from .collections_repo import _rows


def purge_orphans(conn) -> int:
    """刪掉對不上任何現存文件的列：文件被刪（S6-03）、文件內容改了（舊雜湊）、知識庫沒有 active generation。"""
    with conn.cursor() as cur:
        cur.execute(
            """
            DELETE FROM doc_suggestions s
            WHERE NOT EXISTS (
                SELECT 1 FROM collections col
                JOIN documents d ON d.collection_id = col.id AND d.generation = col.active_generation
                WHERE col.id = s.collection_id AND d.external_ref = s.external_ref
                  AND d.content_sha256 = s.content_sha256
            )
            """
        )
        removed = cur.rowcount
        cur.execute(
            """
            DELETE FROM doc_suggestion_runs r
            WHERE NOT EXISTS (
                SELECT 1 FROM collections col
                JOIN documents d ON d.collection_id = col.id AND d.generation = col.active_generation
                WHERE col.id = r.collection_id AND d.external_ref = r.external_ref
            )
            """
        )
        return removed + cur.rowcount


_PENDING_WHERE = """
    col.active_generation IS NOT NULL
    AND EXISTS (SELECT 1 FROM collection_clients cc WHERE cc.collection_id = col.id AND cc.client_system = %(client)s)
    AND (r.collection_id IS NULL
         OR r.content_sha256 <> d.content_sha256
         OR (r.status = 'failed' AND r.attempts < %(max_attempts)s
             AND r.updated_at < now() - make_interval(secs => %(retry_seconds)s)))
"""


def pending_collection(conn, client_system: str, max_attempts: int, retry_seconds: float):
    """下一個還有文件待處理的知識庫（含 collection_id、active_generation）或 None。"""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            f"""
            SELECT col.id AS collection_id, col.active_generation
            FROM collections col
            JOIN documents d ON d.collection_id = col.id AND d.generation = col.active_generation
            LEFT JOIN doc_suggestion_runs r ON r.collection_id = col.id AND r.external_ref = d.external_ref
            WHERE {_PENDING_WHERE}
            ORDER BY col.id LIMIT 1
            """,
            {"client": client_system, "max_attempts": max_attempts, "retry_seconds": float(retry_seconds)},
        )
        rows = _rows(cur)
    return rows[0] if rows else None


def pending_documents(conn, collection_id, client_system: str, max_attempts: int, retry_seconds: float, limit: int):
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            f"""
            SELECT d.external_ref, d.content, d.content_sha256, d.metadata
            FROM collections col
            JOIN documents d ON d.collection_id = col.id AND d.generation = col.active_generation
            LEFT JOIN doc_suggestion_runs r ON r.collection_id = col.id AND r.external_ref = d.external_ref
            WHERE col.id = %(collection_id)s AND {_PENDING_WHERE}
            ORDER BY d.external_ref LIMIT %(limit)s
            """,
            {
                "collection_id": str(collection_id), "client": client_system, "max_attempts": max_attempts,
                "retry_seconds": float(retry_seconds), "limit": limit,
            },
        )
        return _rows(cur)


def save_done(conn, collection_id, external_ref: str, content_sha256: str, questions: list[str]) -> None:
    with conn.cursor() as cur:
        # 這份文件舊版本留下的問題一併清掉（內容雜湊對不上的本來就讀不到，這裡只是不留垃圾）
        cur.execute(
            "DELETE FROM doc_suggestions WHERE collection_id = %s AND external_ref = %s AND content_sha256 <> %s",
            (str(collection_id), external_ref, content_sha256),
        )
        for question in questions:
            cur.execute(
                """
                INSERT INTO doc_suggestions (collection_id, external_ref, content_sha256, question)
                VALUES (%s, %s, %s, %s) ON CONFLICT (collection_id, external_ref, question) DO NOTHING
                """,
                (str(collection_id), external_ref, content_sha256, question),
            )
        cur.execute(
            """
            INSERT INTO doc_suggestion_runs (collection_id, external_ref, content_sha256, status, attempts, kept_count, updated_at)
            VALUES (%s, %s, %s, 'done', 0, %s, now())
            ON CONFLICT (collection_id, external_ref) DO UPDATE
               SET content_sha256 = EXCLUDED.content_sha256, status = 'done', attempts = 0,
                   kept_count = EXCLUDED.kept_count, last_error = NULL, updated_at = now()
            """,
            (str(collection_id), external_ref, content_sha256, len(questions)),
        )


def save_failed(conn, collection_id, external_ref: str, content_sha256: str, error: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO doc_suggestion_runs (collection_id, external_ref, content_sha256, status, attempts, last_error, updated_at)
            VALUES (%s, %s, %s, 'failed', 1, %s, now())
            ON CONFLICT (collection_id, external_ref) DO UPDATE
               SET attempts = CASE WHEN doc_suggestion_runs.content_sha256 = EXCLUDED.content_sha256
                                   THEN doc_suggestion_runs.attempts + 1 ELSE 1 END,
                   content_sha256 = EXCLUDED.content_sha256, status = 'failed',
                   last_error = EXCLUDED.last_error, updated_at = now()
            """,
            (str(collection_id), external_ref, content_sha256, error[:300]),
        )


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_for_collections(
    conn, collection_ids: list, *, docs: list[tuple[str, str]] | None = None, terms: list[str] | None = None,
    limit: int = 50,
) -> list:
    """呼叫端已經完成「資格＋觀看權」過濾的知識庫裡，目前有效的建議問題（隨機順序）。
    docs：只要這幾份文件（collection_id, external_ref）的；terms：問題文字要含其中任一個詞（輸入預測用）。"""
    if not collection_ids:
        return []
    sql = """
        SELECT s.id, s.question, s.collection_id, s.external_ref, d.metadata
        FROM doc_suggestions s
        JOIN collections col ON col.id = s.collection_id
        JOIN documents d ON d.collection_id = col.id AND d.generation = col.active_generation
                        AND d.external_ref = s.external_ref AND d.content_sha256 = s.content_sha256
        WHERE s.collection_id = ANY(%s::uuid[])
    """
    params: list = [[str(collection_id) for collection_id in collection_ids]]
    if docs:
        sql += " AND (s.collection_id::text, s.external_ref) IN %s"
        params.append(tuple((str(collection_id), ref) for collection_id, ref in docs))
    if terms:
        sql += " AND s.question ILIKE ANY(%s)"
        params.append([f"%{_like_escape(term)}%" for term in terms])
    sql += " ORDER BY random() LIMIT %s"
    params.append(limit)
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql, params)
        return _rows(cur)


def coverage(conn, client_system: str) -> dict:
    """給管理者看進度：開放給助理的知識庫裡，文件總數、處理過幾份、失敗幾份、目前有效的問題數。"""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT count(*) AS documents,
                   count(*) FILTER (WHERE r.status = 'done' AND r.content_sha256 = d.content_sha256) AS done,
                   count(*) FILTER (WHERE r.status = 'failed' AND r.content_sha256 = d.content_sha256) AS failed,
                   count(*) FILTER (WHERE r.collection_id IS NULL OR r.content_sha256 <> d.content_sha256) AS waiting
            FROM collections col
            JOIN documents d ON d.collection_id = col.id AND d.generation = col.active_generation
            LEFT JOIN doc_suggestion_runs r ON r.collection_id = col.id AND r.external_ref = d.external_ref
            WHERE EXISTS (SELECT 1 FROM collection_clients cc WHERE cc.collection_id = col.id AND cc.client_system = %s)
            """,
            (client_system,),
        )
        totals = _rows(cur)[0]
        cur.execute(
            """
            SELECT count(*) AS suggestions
            FROM doc_suggestions s
            JOIN collections col ON col.id = s.collection_id
            JOIN documents d ON d.collection_id = col.id AND d.generation = col.active_generation
                            AND d.external_ref = s.external_ref AND d.content_sha256 = s.content_sha256
            WHERE EXISTS (SELECT 1 FROM collection_clients cc WHERE cc.collection_id = col.id AND cc.client_system = %s)
            """,
            (client_system,),
        )
        total_suggestions = _rows(cur)[0].suggestions
    result = {name: int(getattr(totals, name)) for name in ("documents", "done", "failed", "waiting")}
    result["suggestions"] = int(total_suggestions)
    return result
