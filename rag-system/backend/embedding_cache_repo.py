from uuid import UUID

import psycopg2.extras


def lookup_cached(conn, content_sha256_list: list[str], embedding_model: str, embedding_revision: int) -> dict[str, list[float]]:
    """Called BEFORE any Ollama call, over every DISTINCT content_sha256 in
    the incoming snapshot's chunks -- this is the "check the cache first"
    step. Returns {content_sha256: embedding}."""
    if not content_sha256_list:
        return {}
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT content_sha256, embedding
            FROM embedding_cache
            WHERE embedding_model = %s AND embedding_revision = %s AND content_sha256 = ANY(%s)
            """,
            (embedding_model, embedding_revision, content_sha256_list),
        )
        return {row["content_sha256"]: [float(v) for v in row["embedding"]] for row in cur.fetchall()}


def insert_if_missing(
    conn,
    content_sha256: str,
    embedding_model: str,
    embedding_revision: int,
    embedding_dim: int,
    embedding: list[float],
) -> None:
    """DO NOTHING (not DO UPDATE): two concurrent misses for identical content
    are expected to produce the same vector; first writer wins."""
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO embedding_cache (content_sha256, embedding_model, embedding_revision, embedding_dim, embedding)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (content_sha256, embedding_model, embedding_revision) DO NOTHING
            """,
            (content_sha256, embedding_model, embedding_revision, embedding_dim, embedding),
        )


def count_missing_for_generation(conn, collection_id: UUID, generation: int) -> int:
    """The exact "is this generation ready" predicate. Called as the
    activation gate right before finalize_generation."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT count(*)
            FROM chunks c
            JOIN documents d ON d.id = c.document_id
            LEFT JOIN embedding_cache ec
              ON ec.content_sha256 = c.content_sha256
             AND ec.embedding_model = c.embedding_model
             AND ec.embedding_revision = c.embedding_revision
            WHERE d.collection_id = %s AND d.generation = %s AND ec.content_sha256 IS NULL
            """,
            (str(collection_id), generation),
        )
        return cur.fetchone()[0]
