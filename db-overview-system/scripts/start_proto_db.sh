#!/bin/sh
# 在本機起一個「臨時」的 Postgres，專門用來開發與驗證資料庫總覽：
#   - 套上專案真正的 migration（database/ 與 rag-system/），結構與公司 VM 一致；
#   - 跑 db-overview-system 自己的 migration 管線（scripts/migrate.sh，跟正式環境同一支）：
#     唯讀帳號 db_overview_svc、紀錄帳號 db_overview_log_svc、檢視紀錄資料表；
#   - 跑 scripts/sync_masking_grants.py，把遮罩政策落實成欄位層級權限（需要 psycopg2，
#     可用 DBO_PYTHON 指定有裝 db-overview-system/requirements.txt 的 python）；
#   - 設 DBO_PROTO_DEMO=1 會多建一個 demo_orders schema，放十幾萬筆資料看容量顯示。
# 容器沒有掛 volume，docker rm 就整個消失；密碼是只在這個容器裡有效的暫時值，
# 可用 DBO_PROTO_ADMIN_PASSWORD／DBO_PROTO_VIEWER_PASSWORD／DBO_PROTO_LOG_PASSWORD 指定。
# 不會碰 compose 的 postgres（預設用 55432 埠，不是 5432）。
set -eu

cd "$(dirname "$0")/../.."

NAME="${DBO_PROTO_NAME:-dbo-proto-pg}"
PORT="${DBO_PROTO_PORT:-55432}"
PYTHON="${DBO_PYTHON:-python3}"
# 沒指定就每次隨機產生，結束時印在終端機；密碼不寫進任何檔案。
ADMIN_PASSWORD="${DBO_PROTO_ADMIN_PASSWORD:-$(openssl rand -hex 12)}"
VIEWER_PASSWORD="${DBO_PROTO_VIEWER_PASSWORD:-$(openssl rand -hex 12)}"
LOG_PASSWORD="${DBO_PROTO_LOG_PASSWORD:-$(openssl rand -hex 12)}"

docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" \
    -e POSTGRES_USER=app_admin -e POSTGRES_PASSWORD="$ADMIN_PASSWORD" -e POSTGRES_DB=platform \
    -p "127.0.0.1:${PORT}:5432" postgres:16 >/dev/null

# 官方映像初始化時會先起一個臨時伺服器再重啟，所以要等到第二次「ready」才算真的好了。
attempt=0
until [ "$(docker logs "$NAME" 2>&1 | grep -c 'ready to accept connections')" -ge 2 ]; do
    attempt=$((attempt + 1))
    if [ "$attempt" -ge 60 ]; then
        echo "PostgreSQL 沒有在 60 秒內準備好" >&2
        exit 1
    fi
    sleep 1
done

docker cp database "$NAME":/database
docker cp rag-system/migrations "$NAME":/rag-migrations
docker cp rag-system/scripts "$NAME":/rag-scripts
docker cp db-overview-system/migrations "$NAME":/db-overview-migrations
docker cp db-overview-system/sql "$NAME":/db-overview-sql
docker cp db-overview-system/scripts "$NAME":/db-overview-scripts

run_migrate() {
    docker exec -e PGHOST=127.0.0.1 -e PGDATABASE=platform -e PGUSER=app_admin -e PGPASSWORD="$ADMIN_PASSWORD" \
        "$@" 2>&1 | tail -1
}
run_migrate -e CENTRAL_IAM_DB_PASSWORD=proto-svc -e PII_DB_PASSWORD=proto-svc -e EDUTRACK_DB_PASSWORD=proto-svc \
    "$NAME" sh /database/scripts/migrate.sh
run_migrate -e RAG_SYSTEM_DB_PASSWORD=proto-svc "$NAME" sh /rag-scripts/migrate.sh

psql_admin() { docker exec -i "$NAME" psql -X -q -v ON_ERROR_STOP=1 -U app_admin -d platform; }

run_migrate -e DB_OVERVIEW_DB_PASSWORD="$VIEWER_PASSWORD" -e DB_OVERVIEW_LOG_DB_PASSWORD="$LOG_PASSWORD" \
    "$NAME" sh /db-overview-scripts/migrate.sh

if [ "${DBO_PROTO_DEMO:-0}" = "1" ]; then
    psql_admin <<'SQL'
CREATE SCHEMA demo_orders;
CREATE TABLE demo_orders.customers (id serial PRIMARY KEY, name text NOT NULL);
CREATE TABLE demo_orders.orders (
    id serial PRIMARY KEY,
    customer_id int NOT NULL REFERENCES demo_orders.customers(id),
    amount numeric(12,2),
    placed_at timestamptz DEFAULT now());
INSERT INTO demo_orders.customers (name) SELECT 'customer ' || g FROM generate_series(1, 20000) g;
INSERT INTO demo_orders.orders (customer_id, amount) SELECT (g % 20000) + 1, g FROM generate_series(1, 150000) g;
-- 統計資訊是延遲寫入的：等它寫完再 ANALYZE，筆數才不會被重複計算。
SELECT pg_sleep(2);
ANALYZE;
SQL
fi

# 遮罩權限同步：每次有新的 migration 之後都要再跑一次。
if ! PGHOST=127.0.0.1 PGPORT="$PORT" PGDATABASE=platform PGUSER=app_admin PGPASSWORD="$ADMIN_PASSWORD" \
    DB_USER=db_overview_svc "$PYTHON" db-overview-system/scripts/sync_masking_grants.py; then
    echo "（遮罩權限同步沒有成功：請確認 ${PYTHON} 已安裝 psycopg2，或用 DBO_PYTHON 指定，之後手動執行 sync_masking_grants.py）" >&2
fi

cat <<EOF

臨時資料庫已就緒：127.0.0.1:${PORT}（容器 ${NAME}）

跑測試：
  DB_OVERVIEW_TEST_PORT=${PORT} DB_OVERVIEW_TEST_PASSWORD=${ADMIN_PASSWORD} python -m pytest db-overview-system/tests

啟動總覽（唯讀帳號讀資料，紀錄帳號寫檢視紀錄）：
  cd db-overview-system && DB_PORT=${PORT} DB_USER=db_overview_svc DB_PASSWORD=${VIEWER_PASSWORD} \\
      LOG_DB_PASSWORD=${LOG_PASSWORD} python -m uvicorn backend.main:app --port 8007

之後有新的 migration，重新同步遮罩權限：
  PGPORT=${PORT} PGUSER=app_admin PGPASSWORD=${ADMIN_PASSWORD} python db-overview-system/scripts/sync_masking_grants.py

收掉：docker rm -f ${NAME}
EOF
