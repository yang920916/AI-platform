"""一次性清理：把每個 collection 的舊 generation 修剪到只剩最近 N 個。

0006 之前的版本從來不清理舊 generation，每次 native 寫入都會把整個
collection 複製成新的一份，VM 上已經累積的資料靠這支腳本回收。之後新的
寫入會在啟用時自動修剪（snapshot_service.complete_generation），這支腳本
只需要跑一次。

    # 先看會刪多少（不寫入）
    python scripts/prune_generations.py --dry-run
    # 真的執行
    python scripts/prune_generations.py --keep 3

連線設定沿用服務本身的環境變數（DB_HOST／DB_USER／DB_PASSWORD／RAG_DB_SCHEMA）。
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import collections_repo, database  # noqa: E402
from backend.config import config  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--keep", type=int, default=config.keep_generations, help="每個 collection 保留最近幾個 generation")
    parser.add_argument("--dry-run", action="store_true", help="只列出會刪除的數量，不實際刪除")
    args = parser.parse_args()
    if args.keep < 2:
        print("--keep 至少要 2（active 加上前一版）", file=sys.stderr)
        return 2

    total = 0
    with database.db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, system, collection_key, active_generation FROM collections ORDER BY system, collection_key")
            collections = cur.fetchall()

        for collection_id, system, collection_key, active_generation in collections:
            if active_generation is None:
                continue
            if args.dry_run:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT count(*) FROM collection_generations
                        WHERE collection_id = %s AND generation < %s
                          AND generation NOT IN (
                              SELECT generation FROM collection_generations
                              WHERE collection_id = %s ORDER BY generation DESC LIMIT %s)
                        """,
                        (collection_id, active_generation, collection_id, args.keep),
                    )
                    removed = cur.fetchone()[0]
            else:
                removed = collections_repo.prune_old_generations(conn, collection_id, args.keep)
            total += removed
            if removed:
                print(f"{system}/{collection_key}: {'將刪除' if args.dry_run else '已刪除'} {removed} 個舊 generation")
        if args.dry_run:
            conn.rollback()

    print(f"合計 {'將刪除' if args.dry_run else '已刪除'} {total} 個 generation")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
