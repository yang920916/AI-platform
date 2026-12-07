#!/bin/sh
# 在本機起一個「臨時」的 Postgres，專門用來開發與驗證額度監控：
#   - 跑 token-tracker 自己的 migration 管線（scripts/migrate.sh，跟正式環境同一支）：
#     建好 token_tracker schema、資料表與專用帳號 token_tracker_svc；
#   - 容器沒有掛 volume，docker rm 就整個消失；密碼是只在這個容器裡有效的暫時值。
# 不會碰 compose 的 postgres（預設用 55434 埠，不是 5432），也不會動資料庫總覽的 dbo-proto-pg。
set -eu

cd "$(dirname "$0")/.."

NAME="${TT_PROTO_NAME:-tt-proto-pg}"
PORT="${TT_PROTO_PORT:-55434}"
# 沒指定就每次隨機產生，結束時印在終端機；密碼不寫進任何檔案。
ADMIN_PASSWORD="${TT_PROTO_ADMIN_PASSWORD:-$(openssl rand -hex 12)}"
SVC_PASSWORD="${TT_PROTO_SVC_PASSWORD:-$(openssl rand -hex 12)}"

docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" \
    -e POSTGRES_USER=app_admin -e POSTGRES_PASSWORD="$ADMIN_PASSWORD" -e POSTGRES_DB=platform \
    -p "127.0.0.1:${PORT}:5432" "${TT_PROTO_IMAGE:-postgres:16}" >/dev/null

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

docker cp migrations "$NAME":/token-tracker-migrations
docker cp sql "$NAME":/token-tracker-sql
docker cp scripts "$NAME":/token-tracker-scripts

docker exec -e PGHOST=127.0.0.1 -e PGDATABASE=platform -e PGUSER=app_admin -e PGPASSWORD="$ADMIN_PASSWORD" \
    -e TOKEN_TRACKER_DB_PASSWORD="$SVC_PASSWORD" "$NAME" sh /token-tracker-scripts/migrate.sh

cat <<EOF

臨時資料庫已就緒：127.0.0.1:${PORT}（容器 ${NAME}）
  管理帳號 app_admin   密碼 ${ADMIN_PASSWORD}
  應用程式 token_tracker_svc 密碼 ${SVC_PASSWORD}

跑整合測試：
  cd token-tracker && python -m pytest tests \\
    (先 export TOKEN_TRACKER_TEST_PORT=${PORT} TOKEN_TRACKER_TEST_PASSWORD=<管理密碼>)

啟動本機服務（登入要走中央 IAM；本機沒接上時，用 backend/session_auth.py 的 sign_data()
簽一個測試 cookie 放進瀏覽器的 token_tracker_session）：
  DB_PORT=${PORT} DB_PASSWORD=<應用程式密碼> TOKEN_TRACKER_GATEWAY_SECRET=<隨意長字串> \\
    python -m uvicorn backend.main:app --port 8010

收掉臨時資料庫：docker rm -f ${NAME}
EOF
