#!/usr/bin/env python3
"""查詢分數檢視（唯讀）：輸入一個問題，列出它跟知識庫每個段落的 cosine similarity。

用來回答「這個問題跟知識庫到底有多像？」、「門檻（RAG_ME_DEFAULT_MIN_SCORE）設多少才合理？」。
計分用的是 RAG 查詢時真正用的函式（backend.query_service.score_rows／keyword.annotate），
向量也是同一個 embedding 服務算的，所以看到的分數跟助理實際查詢時一模一樣；
**不經過權限判斷**（這支腳本在容器內直接讀資料庫，等於管理員視角），只用在你自己的檢查，不要把結果轉給沒有權限的人。

只做 SELECT，不寫任何資料、不改任何設定，也不會呼叫 LLM（只有一次 embedding 呼叫）。

在 VM 上用（不需要 rebuild；用容器內已有的環境變數、資料庫帳號與 embedding 位址）：

    sudo docker compose exec -T rag-system python - "年假怎麼請" < rag-system/scripts/query_scores.py
    sudo docker compose exec -T rag-system python - "年假怎麼請" --top 20 < rag-system/scripts/query_scores.py
    sudo docker compose exec -T rag-system python - "年假怎麼請" --collection native/hr < rag-system/scripts/query_scores.py
    sudo docker compose exec -T rag-system python - --list < rag-system/scripts/query_scores.py

說明：
  * 預設查所有「有已啟用世代、而且向量版本跟目前設定一致」的知識庫（跟 /v1/me/query 一樣，版本不同的向量分數不能比，會跳過並告知）。
  * `--collection` 可以重複，格式 `系統/知識庫代號`（`--list` 看有哪些）。
  * `cosine` 是向量相似度（-1～1，門檻與 top_score 都以它為準）；`keyword` 是關鍵字命中度；
    `hybrid` 是實際排序用的分數（cosine ＋ 關鍵字加成），所以表格依 hybrid 排。
  * 助理在查詢前會先把「請問」「是什麼」這類只在發問的字眼清掉（assistant-system 的 `clean_retrieval_query`）；
    這支腳本不會，所以想看跟助理一模一樣的分數，請自己把那些字拿掉再問。
"""
import argparse
import os
import sys

sys.path.insert(0, os.getcwd())

import psycopg2.extras  # noqa: E402

from backend import collections_repo, database, query_service  # noqa: E402
from backend.config import config  # noqa: E402
from backend.embedding_client import EmbeddingUnavailableError, embedding_client  # noqa: E402


def list_active_collections(conn) -> list:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT id, system, collection_key, active_generation
            FROM collections WHERE active_generation IS NOT NULL
            ORDER BY system, collection_key
            """
        )
        return [type("Collection", (), dict(row))() for row in cur.fetchall()]


def short(text: str, limit: int) -> str:
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def main() -> int:
    parser = argparse.ArgumentParser(description="列出一個問題跟知識庫各段落的 cosine similarity（唯讀）")
    parser.add_argument("query", nargs="?", help="要檢查的問題")
    parser.add_argument("--top", type=int, default=10, help="列出前幾名（預設 10）")
    parser.add_argument("--collection", action="append", default=[], metavar="系統/代號",
                        help="只查這個知識庫（可重複）；不給就查全部")
    parser.add_argument("--list", action="store_true", help="只列出有哪些知識庫與段落數，不查詢")
    parser.add_argument("--no-keyword", action="store_true", help="不做關鍵字比對，只看純 cosine")
    parser.add_argument("--width", type=int, default=48, help="內文預覽字數（預設 48）")
    args = parser.parse_args()

    with database.db() as conn:
        collections = list_active_collections(conn)
        infos = collections_repo.get_active_generation_infos(conn, [c.id for c in collections])

    if args.list:
        print(f"目前 embedding 設定：model={config.embedding_model} revision={config.embedding_revision} dim={config.embedding_dim}")
        with database.db() as conn:
            rows = collections_repo.fetch_ready_chunks_for_collections(conn, [c.id for c in collections])
        counts: dict[str, int] = {}
        for row in rows:
            counts[row.collection_id] = counts.get(row.collection_id, 0) + 1
        for c in collections:
            info = infos.get(str(c.id))
            same = bool(info) and query_service.vectors_match_config(info.embedding_model, info.embedding_revision)
            print(f"  {c.system}/{c.collection_key}  世代 {c.active_generation}  {counts.get(str(c.id), 0)} 段  "
                  f"{'可查' if same else '向量版本不同，會被跳過'}")
        return 0

    if not args.query or not args.query.strip():
        parser.error("請給一個問題，例如：python - \"年假怎麼請\"")

    if args.collection:
        wanted = set(args.collection)
        known = {f"{c.system}/{c.collection_key}" for c in collections}
        missing = sorted(wanted - known)
        if missing:
            print(f"找不到知識庫：{', '.join(missing)}（用 --list 看有哪些）", file=sys.stderr)
            return 2
        collections = [c for c in collections if f"{c.system}/{c.collection_key}" in wanted]

    searchable = [
        c for c in collections
        if str(c.id) in infos
        and query_service.vectors_match_config(infos[str(c.id)].embedding_model, infos[str(c.id)].embedding_revision)
    ]
    skipped = [f"{c.system}/{c.collection_key}" for c in collections if c not in searchable]
    if not searchable:
        print("沒有可查的知識庫（沒有已啟用的世代，或向量版本跟目前設定不同）。", file=sys.stderr)
        return 2

    try:
        query_vector = embedding_client.embed(args.query)
    except EmbeddingUnavailableError as exc:
        print(f"向量服務呼叫失敗：{exc}", file=sys.stderr)
        return 2

    with database.db() as conn:
        rows = collections_repo.fetch_ready_chunks_for_collections(conn, [c.id for c in searchable])
    by_id = {str(c.id): f"{c.system}/{c.collection_key}" for c in searchable}
    for row in rows:
        row.doc_key = (row.collection_id, row.external_ref)

    scored = query_service.score_rows(query_vector, rows)
    if not scored:
        print("這些知識庫裡沒有任何可檢索的段落。")
        return 0
    if not args.no_keyword:
        query_service.apply_keyword(scored, args.query, config.me_default_min_score)
    ordered = sorted(scored, key=lambda pair: getattr(pair[1], "hybrid_score", pair[0]), reverse=True)

    cosines = [score for score, _row in scored]
    threshold = config.me_default_min_score
    print(f"問題：{args.query}")
    print(f"向量：{config.embedding_model}（{len(query_vector)} 維）　查了 {len(searchable)} 個知識庫、{len(rows)} 個段落"
          + (f"　跳過 {len(skipped)} 個（向量版本不同）：{', '.join(skipped)}" if skipped else ""))
    print(f"最高 cosine：{max(cosines):.4f}　"
          f"設定的門檻 RAG_ME_DEFAULT_MIN_SCORE：{threshold if threshold is not None else '沒設（不過濾）'}"
          + ("" if threshold is None else f"　→ 最高分{'有' if max(cosines) >= threshold else '沒有'}達到門檻"))
    print()
    print(f"{'#':>2}  {'cosine':>7}  {'keyword':>7}  {'hybrid':>7}  {'命中':<8} 知識庫 ｜ 標題 ｜ 內文")
    for rank, (score, row) in enumerate(ordered[: max(args.top, 1)], start=1):
        title = query_service._title_of(row.metadata, row.external_ref)
        print(
            f"{rank:>2}  {score:>7.4f}  {getattr(row, 'keyword_score', 0.0):>7.3f}  "
            f"{getattr(row, 'hybrid_score', score):>7.4f}  {getattr(row, 'match_type', 'semantic'):<8} "
            f"{by_id[row.collection_id]} ｜ {short(title, 24)} ｜ {short(row.content, args.width)}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
