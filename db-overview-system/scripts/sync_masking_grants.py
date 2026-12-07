#!/usr/bin/env python3
"""依遮罩政策同步「專用唯讀帳號」的欄位層級權限（用 app_admin 這類有權限的帳號執行）。

  python scripts/sync_masking_grants.py            # 套用
  python scripts/sync_masking_grants.py --check    # 只檢查，不改權限；有被遮罩的欄位仍讀得到時以代碼 2 結束

連線用標準的 PG* 環境變數（PGHOST／PGPORT／PGDATABASE／PGUSER／PGPASSWORD）；
唯讀帳號名稱用 --role 或 DB_USER 指定（預設 db_overview_svc）。
每次有新的 migration 之後都要再跑一次。
"""

import argparse
import os
import sys
from pathlib import Path

import psycopg2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import grants  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--role", default=os.getenv("DB_USER", "db_overview_svc"))
    parser.add_argument("--check", action="store_true", help="只檢查，不改權限")
    args = parser.parse_args()

    conn = psycopg2.connect(
        host=os.getenv("PGHOST", "127.0.0.1"),
        port=os.getenv("PGPORT", "5432"),
        dbname=os.getenv("PGDATABASE", "platform"),
        user=os.getenv("PGUSER", "app_admin"),
        password=os.getenv("PGPASSWORD", ""),
    )
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (args.role,))
            if cur.fetchone() is None:
                # 唯讀帳號還沒建立（根目錄 .env 沒設資料庫總覽的密碼，migration 被略過）：
                # 沒有東西可以同步，不要讓它擋住 docker compose up。
                print(f"唯讀帳號 {args.role} 不存在（資料庫總覽的 migration 還沒執行？），略過權限同步。")
                return 0
        if args.check:
            report = grants.check(conn, args.role)
            print(f"遮罩欄位仍讀得到：{len(report['leaks'])}；尚未開放（待同步）：{len(report['pending'])}")
            for item in report["leaks"]:
                print(f"  [洩漏] {item['schema']}.{item['table']}.{item['column']}")
            for item in report["pending"][:50]:
                print(f"  [待同步] {item['schema']}.{item['table']}.{item['column']}")
            return 2 if report["leaks"] else 0
        summary = grants.sync(conn, args.role)
        print(f"已同步 {args.role} 的權限：共 {summary['columns']} 個欄位，開放 {summary['open']}，遮罩 {summary['masked']}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
