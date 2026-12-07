"""查詢延遲基準：合成 N 個 chunk，量取回向量與計分的時間。

企劃書 §6.5 的原則是「實測超過預算才換 pgvector／加快取」，這支腳本就是
那個實測。只量資料庫取回（fetch_ready_chunks_for_active_generation）與
Python 端計分（score_and_rank），不含 Ollama 的 embedding 呼叫。

    python scripts/bench_query.py --sizes 1000 10000 --dim 768

會在一個一次性的 schema 裡建資料，結束後刪除，不碰 rag_system。需要
POSTGRES_ADMIN_PASSWORD（同 tests/conftest.py 的讀法，來自根目錄 .env）。
"""

import argparse
import os
import random
import statistics
import sys
import time
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "rag-system"))

BENCH_SCHEMA = "rag_system_bench"


def _admin_password() -> str:
    env_path = ROOT / ".env"
    for line in env_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("POSTGRES_ADMIN_PASSWORD="):
            return line.partition("=")[2].strip()
    raise SystemExit("找不到 POSTGRES_ADMIN_PASSWORD（根目錄 .env）")


def _build_schema(cur) -> None:
    migrations = sorted((ROOT / "rag-system" / "migrations").glob("*.sql"))
    parts = []
    for index, path in enumerate(migrations):
        text = path.read_text(encoding="utf-8")
        if index == 0:
            text = text[text.index("CREATE TABLE"):]
        parts.append(text.replace("rag_system.", f"{BENCH_SCHEMA}."))
    cur.execute(f"DROP SCHEMA IF EXISTS {BENCH_SCHEMA} CASCADE")
    cur.execute(f"CREATE SCHEMA {BENCH_SCHEMA}")
    cur.execute("\n".join(parts))


def _populate(cur, chunks: int, dim: int) -> str:
    cur.execute(f"SET search_path TO {BENCH_SCHEMA}")
    cur.execute("INSERT INTO collections (system, collection_key, received_generation, active_generation) VALUES ('bench','bench',1,1) RETURNING id")
    collection_id = cur.fetchone()[0]
    cur.execute(
        """INSERT INTO collection_generations (collection_id, generation, manifest_sha256, status, document_count,
                  embedding_model, embedding_revision, embedding_dim) VALUES (%s,1,%s,'ready',%s,'bench',1,%s)""",
        (collection_id, "0" * 64, chunks, dim),
    )
    rng = random.Random(7)
    per_doc = 20
    for doc_index in range((chunks + per_doc - 1) // per_doc):
        cur.execute(
            """INSERT INTO documents (collection_id, generation, external_ref, content, content_sha256, metadata,
                      chunking_strategy, chunking_version) VALUES (%s,1,%s,'x',%s,'{}','heading-v1','bench') RETURNING id""",
            (collection_id, f"doc-{doc_index}", f"{doc_index:064x}"),
        )
        document_id = cur.fetchone()[0]
        for chunk_index in range(min(per_doc, chunks - doc_index * per_doc)):
            sha = f"{doc_index * per_doc + chunk_index:064x}"
            cur.execute(
                """INSERT INTO chunks (document_id, chunk_index, content, content_sha256, chunking_version,
                          embedding_model, embedding_revision) VALUES (%s,%s,'段落內容',%s,'bench','bench',1)""",
                (document_id, chunk_index, sha),
            )
            cur.execute(
                """INSERT INTO embedding_cache (content_sha256, embedding_model, embedding_revision, embedding_dim, embedding)
                   VALUES (%s,'bench',1,%s,%s)""",
                (sha, dim, [rng.uniform(-1, 1) for _ in range(dim)]),
            )
    return str(collection_id)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sizes", type=int, nargs="+", default=[1000, 10000])
    parser.add_argument("--dim", type=int, default=768)
    parser.add_argument("--repeat", type=int, default=5)
    args = parser.parse_args()

    os.environ.update({
        "DB_HOST": "127.0.0.1", "DB_PORT": "5432", "DB_NAME": "platform", "DB_USER": "app_admin",
        "DB_PASSWORD": _admin_password(), "RAG_DB_SCHEMA": BENCH_SCHEMA,
    })
    from backend import collections_repo, database, query_service

    admin = psycopg2.connect(host="127.0.0.1", port=5432, dbname="platform", user="app_admin", password=os.environ["DB_PASSWORD"])
    admin.autocommit = True
    try:
        rng = random.Random(11)
        print(f"{'chunks':>8} {'fetch p50':>10} {'fetch p95':>10} {'score p50':>10} {'score p95':>10}   (ms, dim={args.dim})")
        for size in args.sizes:
            with admin.cursor() as cur:
                _build_schema(cur)
                collection_id = _populate(cur, size, args.dim)
            fetch_ms, score_ms = [], []
            query_vector = [rng.uniform(-1, 1) for _ in range(args.dim)]
            for _ in range(args.repeat):
                started = time.perf_counter()
                with database.db() as conn:
                    rows = collections_repo.fetch_ready_chunks_for_active_generation(conn, collection_id, 1, None)
                fetch_ms.append((time.perf_counter() - started) * 1000)
                started = time.perf_counter()
                query_service.score_and_rank(query_vector, rows, 5, None)
                score_ms.append((time.perf_counter() - started) * 1000)

            def pct(values, p):
                ordered = sorted(values)
                return ordered[min(len(ordered) - 1, int(round(p * (len(ordered) - 1))))]

            print(f"{size:>8} {statistics.median(fetch_ms):>10.0f} {pct(fetch_ms, .95):>10.0f} "
                  f"{statistics.median(score_ms):>10.0f} {pct(score_ms, .95):>10.0f}")
    finally:
        database.close_db_pool()
        with admin.cursor() as cur:
            cur.execute(f"DROP SCHEMA IF EXISTS {BENCH_SCHEMA} CASCADE")
        admin.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
