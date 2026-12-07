import base64
import hashlib
import os
import re
import sys
import tempfile
import threading
import time
import urllib.request
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parents[1]
IAM_DIR = ROOT / "central-iam"
MEETING_DIR = ROOT / "meeting-system"
MIGRATION_SQL = ROOT / "database" / "migrations" / "0001_init.sql"
TEST_SCHEMA = "iam_test"


def check(condition, message):
    if not condition:
        raise AssertionError(message)
    print(f"PASS: {message}")


def load_root_env() -> dict:
    """讀取根目錄 .env 檔案（純 KEY=VALUE 格式），取得 POSTGRES_ADMIN_PASSWORD。"""
    env_path = ROOT / ".env"
    values = {}
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, _, value = stripped.partition("=")
            values[key.strip()] = value.strip()
    return values


def test_database_url(admin_password: str) -> str:
    """本機預設連 127.0.0.1；從暫時測試容器執行時可改用 Compose 的
    postgres 服務名稱，不需要把測試資料混進應用容器或正式 schema。"""
    host = os.environ.get("POSTGRES_TEST_HOST", "127.0.0.1")
    port = os.environ.get("POSTGRES_TEST_PORT", "5432")
    return f"postgresql://app_admin:{admin_password}@{host}:{port}/platform"


def iam_test_ddl() -> str:
    """把 migration 檔案裡 iam schema 的建表 SQL 換成 iam_test，供測試用的獨立 schema。"""
    sql = MIGRATION_SQL.read_text(encoding="utf-8")
    start = sql.index("CREATE TABLE iam.users")
    end = sql.index("-- pii schema")
    iam_section = sql[start:end]
    return iam_section.replace("iam.", f"{TEST_SCHEMA}.")


def setup_iam_test_schema() -> str:
    """建立全新的 iam_test schema，回傳測試用的 DATABASE_URL（app_admin 帳號，
    有完整權限可以直接操作，不需要另外對 central_iam_svc 授權）。"""
    import psycopg2

    admin_password = os.environ.get("POSTGRES_ADMIN_PASSWORD") or load_root_env().get("POSTGRES_ADMIN_PASSWORD")
    if not admin_password:
        raise RuntimeError("找不到 POSTGRES_ADMIN_PASSWORD，請確認根目錄 .env 已建立（cp .env.example .env）。")
    database_url = test_database_url(admin_password)
    conn = psycopg2.connect(database_url)
    conn.autocommit = True
    with conn.cursor() as cursor:
        cursor.execute(f"DROP SCHEMA IF EXISTS {TEST_SCHEMA} CASCADE")
        cursor.execute(f"CREATE SCHEMA {TEST_SCHEMA}")
        cursor.execute(iam_test_ddl())
        # 只有 0001 的建表 SQL 會複製進測試 schema；之後每個會改到 iam schema
        # 結構、而且程式邏輯真的依賴該欄位存在的 migration，都要在這裡補一份
        # 對應的 ALTER，不然測試會因為欄位不存在直接炸掉（0002/0003 只加
        # constraint／index，不影響程式邏輯是否能執行，不需要補）。
        cursor.execute(f"ALTER TABLE {TEST_SCHEMA}.sessions ADD COLUMN last_seen_at BIGINT NOT NULL DEFAULT 0")  # 0004
        cursor.execute(f"ALTER TABLE {TEST_SCHEMA}.clients ADD COLUMN maintenance_mode BOOLEAN NOT NULL DEFAULT false")  # 0006
        cursor.execute(f"ALTER TABLE {TEST_SCHEMA}.users ADD COLUMN deleted_at BIGINT")  # 0007
        cursor.execute(f"ALTER TABLE {TEST_SCHEMA}.users ADD COLUMN password_reset_requested_at BIGINT")  # 0008
        cursor.execute(f"ALTER TABLE {TEST_SCHEMA}.users ADD COLUMN department TEXT")  # 0009
        cursor.execute(f"ALTER TABLE {TEST_SCHEMA}.users ADD COLUMN job_title TEXT")  # 0009
        cursor.execute(f"ALTER TABLE {TEST_SCHEMA}.users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0")  # 0009
        cursor.execute(f"ALTER TABLE {TEST_SCHEMA}.sessions ADD COLUMN revoked_reason TEXT")  # 0010
        # 0011 只改到 pii schema（pii.app_sessions.central_marker），
        # 不影響 iam_test schema，不需要補。
        cursor.execute(  # 0012：/portal 每次都會查 external_links 判斷維護狀態
            f"CREATE TABLE {TEST_SCHEMA}.external_links ("
            f"link_key TEXT PRIMARY KEY, "
            f"maintenance_mode BOOLEAN NOT NULL DEFAULT false, "
            f"updated_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        )
        cursor.execute(  # 0013+0014+0015：/portal 每次都會查 calendar_events 畫歡迎卡片月曆；
            # 直接建成三個 migration 疊加後的最終欄位形狀（tag 最終是顏色代碼，不是 0013 剛建時的語意值）
            f"CREATE TABLE {TEST_SCHEMA}.calendar_events ("
            f"id UUID PRIMARY KEY DEFAULT gen_random_uuid(), "
            f"owner_user_id UUID NOT NULL REFERENCES {TEST_SCHEMA}.users(id) ON DELETE CASCADE, "
            f"title TEXT NOT NULL, "
            f"starts_at BIGINT NOT NULL, "
            f"ends_at BIGINT NOT NULL, "
            f"visibility TEXT NOT NULL CHECK (visibility IN ('private', 'department', 'company')), "
            f"department TEXT, "
            f"created_at BIGINT NOT NULL, "
            f"updated_at BIGINT NOT NULL, "
            f"description TEXT, "
            f"related_content TEXT NOT NULL DEFAULT '', "
            f"is_all_day BOOLEAN NOT NULL DEFAULT false, "
            f"tag TEXT NOT NULL DEFAULT 'orange' CHECK (tag IN ('red', 'orange', 'yellow', 'green', 'blue')), "
            f"recurrence_group_id UUID, "
            f"status TEXT NOT NULL DEFAULT 'in_progress' CHECK (status IN ('in_progress', 'completed', 'cancelled')), "
            f"due_on DATE, "
            f"reminder_days_before INTEGER CHECK (reminder_days_before IS NULL OR reminder_days_before BETWEEN 0 AND 365), "
            f"completed_at BIGINT, "
            f"entry_type TEXT NOT NULL DEFAULT 'event' CHECK (entry_type IN ('event', 'memo')), "
            f"source_client_id TEXT, source_ref TEXT, source_label TEXT, source_path TEXT, "  # 0033：下游系統自動建立的項目
            f"CONSTRAINT calendar_events_source_pair CHECK ((source_client_id IS NULL) = (source_ref IS NULL)), "
            f"CONSTRAINT calendar_events_ends_after_starts CHECK (ends_at >= starts_at), "
            f"CONSTRAINT calendar_events_department_matches_visibility "
            f"CHECK ((visibility = 'department' AND department IS NOT NULL) OR (visibility <> 'department' AND department IS NULL)), "
            f"CHECK ((status = 'completed' AND completed_at IS NOT NULL) OR (status <> 'completed' AND completed_at IS NULL)), "
            f"CHECK (entry_type <> 'memo' OR (visibility='private' AND department IS NULL "
            f"AND recurrence_group_id IS NULL AND is_all_day=TRUE AND due_on IS NOT NULL)))"
        )
        cursor.execute(
            f"CREATE UNIQUE INDEX uq_calendar_events_source ON {TEST_SCHEMA}.calendar_events(source_client_id, source_ref) "
            f"WHERE source_client_id IS NOT NULL"
        )
        cursor.execute(
            f"CREATE TABLE {TEST_SCHEMA}.calendar_event_participants ("
            f"event_id UUID NOT NULL REFERENCES {TEST_SCHEMA}.calendar_events(id) ON DELETE CASCADE, "
            f"user_id UUID NOT NULL REFERENCES {TEST_SCHEMA}.users(id) ON DELETE CASCADE, "
            f"role TEXT NOT NULL CHECK (role IN ('collaborator', 'watcher')), "
            f"created_at BIGINT NOT NULL, PRIMARY KEY(event_id, user_id))"
        )
        cursor.execute(
            f"CREATE TABLE {TEST_SCHEMA}.calendar_event_links ("
            f"id UUID PRIMARY KEY DEFAULT gen_random_uuid(), "
            f"event_id UUID NOT NULL REFERENCES {TEST_SCHEMA}.calendar_events(id) ON DELETE CASCADE, "
            f"url TEXT NOT NULL, created_at BIGINT NOT NULL, UNIQUE(event_id, url))"
        )
        cursor.execute(
            f"CREATE TABLE {TEST_SCHEMA}.calendar_event_attachments ("
            f"id UUID PRIMARY KEY DEFAULT gen_random_uuid(), "
            f"event_id UUID NOT NULL REFERENCES {TEST_SCHEMA}.calendar_events(id) ON DELETE CASCADE, "
            f"uploader_user_id UUID NOT NULL REFERENCES {TEST_SCHEMA}.users(id) ON DELETE RESTRICT, "
            f"stored_name TEXT NOT NULL, original_name TEXT NOT NULL, content_type TEXT, "
            f"size_bytes BIGINT NOT NULL CHECK (size_bytes > 0), created_at BIGINT NOT NULL)"
        )
        cursor.execute(  # 0018：跨系統中央通知中心的最終欄位形狀
            f"CREATE TABLE {TEST_SCHEMA}.notifications ("
            f"id UUID PRIMARY KEY DEFAULT gen_random_uuid(), "
            f"user_id UUID NOT NULL REFERENCES {TEST_SCHEMA}.users(id) ON DELETE CASCADE, "
            f"source_client_id TEXT NOT NULL REFERENCES {TEST_SCHEMA}.clients(client_id) ON DELETE CASCADE, "
            f"external_ref TEXT NOT NULL, "
            f"category TEXT NOT NULL DEFAULT 'general', "
            f"title TEXT NOT NULL, "
            f"message TEXT NOT NULL, "
            f"target_path TEXT, "
            f"action_type TEXT NOT NULL DEFAULT 'none' CHECK (action_type IN ('none', 'approve_reject')), "
            f"response_value TEXT CHECK (response_value IS NULL OR response_value IN ('approved', 'rejected')), "
            f"created_at BIGINT NOT NULL, "
            f"read_at BIGINT, "
            f"responded_at BIGINT, "
            f"dismissed_at BIGINT, "
            f"UNIQUE (source_client_id, external_ref), "
            f"CHECK ((response_value IS NULL AND responded_at IS NULL) OR "
            f"(action_type = 'approve_reject' AND response_value IS NOT NULL AND responded_at IS NOT NULL)))"
        )
        cursor.execute(f"ALTER TABLE {TEST_SCHEMA}.users ADD COLUMN legal_name TEXT NOT NULL DEFAULT ''")  # 0023
        cursor.execute(f"ALTER TABLE {TEST_SCHEMA}.users ADD COLUMN desktop_notifications_enabled BOOLEAN NOT NULL DEFAULT false")  # 0026
        cursor.execute(f"ALTER TABLE {TEST_SCHEMA}.users ADD COLUMN desktop_notifications_enabled_at BIGINT")  # 0026
        cursor.execute(  # 0028：/profile 與 /api/profile/theme 都會寫入外觀偏好
            f"ALTER TABLE {TEST_SCHEMA}.users ADD COLUMN theme_preference TEXT "
            f"CHECK (theme_preference IS NULL OR theme_preference IN ('light', 'dark'))"
        )
        cursor.execute(  # 0029：員工電子郵件（帳號清單、信箱匯入、重設信、子系統信箱欄位都會用到）
            f"ALTER TABLE {TEST_SCHEMA}.users ADD COLUMN email TEXT, ADD COLUMN email_updated_at BIGINT, "
            f"ADD COLUMN email_updated_source TEXT, "
            f"ADD CONSTRAINT users_email_lowercase CHECK (email IS NULL OR email = lower(email)), "
            f"ADD CONSTRAINT users_email_format CHECK (email IS NULL OR email ~ '^[^@[:space:]]+@[^@[:space:]]+$'), "
            f"ADD CONSTRAINT users_email_source_valid CHECK (email_updated_source IS NULL OR "
            f"email_updated_source IN ('bulk_import', 'admin_edit', 'account_create'))"
        )
        cursor.execute(
            f"CREATE UNIQUE INDEX users_email_unique_idx ON {TEST_SCHEMA}.users (email) "
            f"WHERE email IS NOT NULL AND deleted_at IS NULL"
        )
        cursor.execute(
            f"ALTER TABLE {TEST_SCHEMA}.password_reset_tokens "
            f"ADD COLUMN issued_by UUID REFERENCES {TEST_SCHEMA}.users(id) ON DELETE SET NULL"
        )
        cursor.execute(
            f"CREATE TABLE {TEST_SCHEMA}.mail_log ("
            f"id UUID PRIMARY KEY DEFAULT gen_random_uuid(), created_at BIGINT NOT NULL, "
            f"kind TEXT NOT NULL CHECK (kind IN ('password_reset', 'password_changed', 'email_changed')), "
            f"recipient_user_id UUID REFERENCES {TEST_SCHEMA}.users(id) ON DELETE SET NULL, "
            f"recipient_masked TEXT, "
            f"sender_user_id UUID REFERENCES {TEST_SCHEMA}.users(id) ON DELETE SET NULL, "
            f"status TEXT NOT NULL CHECK (status IN ('sent', 'failed', 'skipped')), detail TEXT)"
        )
        cursor.execute(  # 排隊顯示姓名用：只建中央列表／管理頁查詢會用到的欄位
            f"CREATE TABLE {TEST_SCHEMA}.cases ("
            f"id UUID PRIMARY KEY DEFAULT gen_random_uuid(), client_id TEXT NOT NULL, "
            f"external_ref TEXT NOT NULL, seq_date DATE NOT NULL, priority INTEGER NOT NULL, "
            f"owner_username TEXT, status TEXT NOT NULL, created_at BIGINT NOT NULL)"
        )
        cursor.execute(  # 0031：組織樹；/userinfo、assertion 驗證、帳號寫入都會查這張表
            f"CREATE TABLE {TEST_SCHEMA}.departments ("
            f"id UUID PRIMARY KEY DEFAULT gen_random_uuid(), "
            f"name TEXT NOT NULL, "
            f"parent_id UUID REFERENCES {TEST_SCHEMA}.departments(id) ON DELETE RESTRICT, "
            f"sort_order INTEGER NOT NULL DEFAULT 0, "
            f"created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL, "
            f"CONSTRAINT departments_name_unique UNIQUE (name), "
            f"CONSTRAINT departments_name_not_blank CHECK (btrim(name) <> ''), "
            f"CONSTRAINT departments_not_own_parent CHECK (parent_id IS NULL OR parent_id <> id))"
        )
    conn.close()
    return database_url


def teardown_iam_test_schema(database_url: str) -> None:
    import psycopg2

    conn = psycopg2.connect(database_url)
    conn.autocommit = True
    with conn.cursor() as cursor:
        cursor.execute(f"DROP SCHEMA IF EXISTS {TEST_SCHEMA} CASCADE")
    conn.close()


QUEUE_MIGRATION_FILES = (
    ROOT / "database" / "migrations" / "0016_shared_priority_queue.sql",
    ROOT / "database" / "migrations" / "0017_queue_case_client_identity.sql",
    ROOT / "database" / "migrations" / "0022_queue_ownership_and_swap.sql",
)
QUEUE_TEST_SCHEMA = "queue_test"


def queue_test_ddl() -> str:
    """把 queue schema 相關 migration 的建表/變更 SQL 換成 queue_test，供
    測試用的獨立 schema——這幾個檔案只描述 queue schema，不像 0001_init.sql
    混雜多個 schema，直接整檔替換字串即可。0017 加的 FK 是寫死指向
    iam.clients，0022 的 swap_requests.notification_id 是寫死指向
    iam.notifications（字串裡不含 "queue"，不會被换掉），刻意讓測試也對著
    真正的 iam schema 驗證這兩個關聯是否成立。"""
    combined = "\n".join(path.read_text(encoding="utf-8") for path in QUEUE_MIGRATION_FILES)
    return combined.replace("queue", QUEUE_TEST_SCHEMA)


# migration 0017 加的 FK（queue.cases.client_id -> iam.clients.client_id）是
# 寫死指向真正的 iam schema，不會被 queue_test_ddl() 的字串替換動到——這是
# 刻意的：驗證 client_id 有沒有真的被 iam.clients 收錄，本來就該對著真正的
# iam schema 查，不需要為了測試另外複製一份 iam_test。所以這裡的測試 client
# 直接建在真正的 iam.clients，跑完立刻刪除。
QUEUE_TEST_CLIENT_A = "queue-test-client-a"
QUEUE_TEST_CLIENT_A_SECRET = "queue-test-secret-a"
QUEUE_TEST_CLIENT_B = "queue-test-client-b"
QUEUE_TEST_CLIENT_B_SECRET = "queue-test-secret-b"


def setup_queue_test_schema(database_url: str) -> None:
    import hashlib
    import json

    import psycopg2

    conn = psycopg2.connect(database_url)
    conn.autocommit = True
    with conn.cursor() as cursor:
        cursor.execute(f"DROP SCHEMA IF EXISTS {QUEUE_TEST_SCHEMA} CASCADE")
        cursor.execute(queue_test_ddl())
        for client_id, secret in (
            (QUEUE_TEST_CLIENT_A, QUEUE_TEST_CLIENT_A_SECRET),
            (QUEUE_TEST_CLIENT_B, QUEUE_TEST_CLIENT_B_SECRET),
        ):
            cursor.execute(
                """
                INSERT INTO iam.clients(client_id, client_secret_hash, name, redirect_uris, created_at)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (client_id) DO UPDATE SET client_secret_hash = excluded.client_secret_hash
                """,
                (client_id, hashlib.sha256(secret.encode()).hexdigest(), client_id, json.dumps([]), int(time.time())),
            )
    conn.close()


def teardown_queue_test_schema(database_url: str) -> None:
    import psycopg2

    conn = psycopg2.connect(database_url)
    conn.autocommit = True
    with conn.cursor() as cursor:
        cursor.execute(f"DROP SCHEMA IF EXISTS {QUEUE_TEST_SCHEMA} CASCADE")
        cursor.execute(
            "DELETE FROM iam.clients WHERE client_id = ANY(%s)",
            ([QUEUE_TEST_CLIENT_A, QUEUE_TEST_CLIENT_B],),
        )
    conn.close()


def test_queue_registration():
    """驗證 /internal/queue/register-case：身分用 client_id/client_secret
    驗證（不是自報 system 欄位＋共用密鑰）、密鑰錯誤或 client 不存在會被
    拒絕、不同 client 共用同一組當日序號原子遞增、同一個
    (client_id, external_ref) 重複註冊是冪等的（拿回同一筆既有登記，不會
    多算序號），以及不同 seq_date 是獨立的列，印證「記錄序號到幾，每日
    00:00 更新」用日期自然分桶、不需要額外排程 reset 的設計。"""
    admin_password = os.environ.get("POSTGRES_ADMIN_PASSWORD") or load_root_env().get("POSTGRES_ADMIN_PASSWORD")
    if not admin_password:
        raise RuntimeError("找不到 POSTGRES_ADMIN_PASSWORD，請確認根目錄 .env 已建立（cp .env.example .env）。")
    database_url = test_database_url(admin_password)
    setup_queue_test_schema(database_url)

    os.environ["DATABASE_URL"] = database_url
    sys.path.insert(0, str(IAM_DIR))
    import app as iam
    # app.py 拆成 iam/*.py + routes/*.py 之後，QUEUE_DB_SCHEMA／DB_SCHEMA
    # 不再是 app 模組本身的屬性——各自實際被讀取的地方是 routes/misc_api.py
    # （/internal/queue/register-case 用它組 SQL）和 iam/db.py（db() 每次
    # 連線都會 SET search_path 到這個值），要覆寫這兩個模組上的屬性才會
    # 真正生效，賦值到 app 模組本身不會影響到已經各自用 from-import 綁定
    # 同名變數的這兩個模組。
    import iam.db as iam_db_module
    import routes.misc_api as misc_api
    from iam.db import db

    # 不管 app 模組是不是這個 process 裡第一次載入，都直接覆寫這兩個模組
    # 屬性：QUEUE_DB_SCHEMA 指到 queue_test，不會動到真正的 queue schema；
    # DB_SCHEMA 明確設回 "iam"（如果 test_iam_flow 先跑過，模組上殘留的是
    # 已經被砍掉的 iam_test），確保 get_client() 查的是真正的 iam.clients。
    iam.close_db_pool()
    misc_api.QUEUE_DB_SCHEMA = QUEUE_TEST_SCHEMA
    iam_db_module.DB_SCHEMA = "iam"

    client = TestClient(iam.app)

    unknown_client = client.post(
        "/internal/queue/register-case",
        json={"client_id": "no-such-client", "client_secret": "whatever", "external_ref": "run-1"},
    )
    check(unknown_client.status_code == 401, "不存在的 client_id 會被拒絕")

    wrong_secret = client.post(
        "/internal/queue/register-case",
        json={"client_id": QUEUE_TEST_CLIENT_A, "client_secret": "wrong-secret", "external_ref": "run-1"},
    )
    check(wrong_secret.status_code == 401, "client_id 存在但密鑰錯誤會被拒絕")

    missing_ref = client.post(
        "/internal/queue/register-case",
        json={"client_id": QUEUE_TEST_CLIENT_A, "client_secret": QUEUE_TEST_CLIENT_A_SECRET, "external_ref": ""},
    )
    check(missing_ref.status_code == 400, "缺少 external_ref 會被拒絕")

    first = client.post(
        "/internal/queue/register-case",
        json={"client_id": QUEUE_TEST_CLIENT_A, "client_secret": QUEUE_TEST_CLIENT_A_SECRET, "external_ref": "run-1"},
    )
    check(first.status_code == 200, "合法請求成功註冊案件")
    first_priority = first.json()["priority"]
    first_case_id = first.json()["case_id"]

    second = client.post(
        "/internal/queue/register-case",
        json={"client_id": QUEUE_TEST_CLIENT_B, "client_secret": QUEUE_TEST_CLIENT_B_SECRET, "external_ref": "job-1"},
    )
    check(
        second.status_code == 200 and second.json()["priority"] == first_priority + 1,
        "不同 client 的案件共用同一組當日序號，第二個案件的 priority 緊接著第一個",
    )

    repeat = client.post(
        "/internal/queue/register-case",
        json={"client_id": QUEUE_TEST_CLIENT_A, "client_secret": QUEUE_TEST_CLIENT_A_SECRET, "external_ref": "run-1"},
    )
    check(
        repeat.status_code == 200
        and repeat.json()["case_id"] == first_case_id
        and repeat.json()["priority"] == first_priority,
        "同一個 (client_id, external_ref) 重複註冊是冪等的，拿回同一筆既有登記，不會多算一個新序號",
    )

    third = client.post(
        "/internal/queue/register-case",
        json={"client_id": QUEUE_TEST_CLIENT_A, "client_secret": QUEUE_TEST_CLIENT_A_SECRET, "external_ref": "run-2"},
    )
    check(
        third.status_code == 200 and third.json()["priority"] == first_priority + 2,
        "冪等重複呼叫不消耗序號，第三個真正新案件的 priority 緊接著第二個（不是第三個）",
    )

    yesterday = date.today() - timedelta(days=1)
    with db() as conn:
        conn.execute(
            f"INSERT INTO {QUEUE_TEST_SCHEMA}.daily_sequence (seq_date, last_seq) VALUES (?, 41) "
            "ON CONFLICT (seq_date) DO UPDATE SET last_seq = 41",
            (yesterday,),
        )
    fourth = client.post(
        "/internal/queue/register-case",
        json={"client_id": QUEUE_TEST_CLIENT_A, "client_secret": QUEUE_TEST_CLIENT_A_SECRET, "external_ref": "run-3"},
    )
    check(
        fourth.status_code == 200 and fourth.json()["priority"] == first_priority + 3,
        "今天的序號不受其他日期序號值影響——不同 seq_date 是各自獨立的列，即為每日重置的機制",
    )

    iam.close_db_pool()
    teardown_queue_test_schema(database_url)


def test_iam_flow():
    temp = tempfile.TemporaryDirectory()
    database_url = setup_iam_test_schema()
    os.environ["DATABASE_URL"] = database_url
    os.environ["IAM_DB_SCHEMA"] = TEST_SCHEMA
    os.environ["IAM_AVATAR_DIR"] = str(Path(temp.name) / "avatars")
    os.environ["IAM_CALENDAR_ATTACHMENT_DIR"] = str(Path(temp.name) / "calendar_attachments")
    os.environ["IAM_SIGNING_SECRET"] = "test-signing-secret-long-enough"
    os.environ["IAM_PASSWORD_MIN_LENGTH"] = "6"
    sys.path.insert(0, str(IAM_DIR))
    import app as iam
    import admin_cli
    # app.py 拆成 iam/*.py + routes/*.py 之後（commit 2944c0c），這些名字不再
    # 掛在 app 模組本身，底下呼叫點改成直接從真正定義的模組匯入/呼叫；監控／
    # 覆寫用的可變狀態（GATEWAY_QUEUE_URL 等）則要改指到實際讀取它的那個
    # 模組（iam.gateway_client／routes.misc_api），對 app 模組本身賦值不會
    # 影響到已經各自用 from-import 綁定同名變數的其他模組。
    import iam.gateway_client as iam_gateway_client
    import routes.admin_ops as admin_ops
    import routes.misc_api as misc_api
    from iam.db import db
    from iam.security import b64url, verify_password
    from iam.calendar_service import create_calendar_event, event_markers_in_range, list_visible_events, parse_event_form
    from iam.gateway_client import fetch_gateway_queue_summary
    from iam.config import LOGIN_LOCKOUT_MAX_ATTEMPTS
    from routes.admin_users import issue_password_reset_token
    from routes.notifications import ensure_calendar_notifications

    iam.init_db()
    misc_api.QUEUE_DB_SCHEMA = TEST_SCHEMA
    admin_ops.QUEUE_DB_SCHEMA = TEST_SCHEMA
    admin_cli.create_client(
        "meeting-system",
        "Meeting",
        "test-client-secret",
        ["http://127.0.0.1:8001/auth/callback"],
    )
    admin_cli.create_client(
        "crm",
        "CRM",
        "test-crm-client-secret",
        ["http://127.0.0.1:5173/api/v1/auth/sso/callback"],
    )
    admin_cli.create_client(
        "internal-request-portal",
        "需求提報系統",
        "test-request-portal-secret",
        ["http://127.0.0.1:8004/auth/callback"],
    )
    admin_cli.create_client(
        "rag-system",
        "RAG 知識檢索子系統",
        "test-rag-system-secret",
        ["http://127.0.0.1:8005/auth/callback"],
    )
    admin_cli.create_user("user1", "一般使用者", "CorrectHorse!2026")
    admin_cli.create_user("admin1", "管理者", "AdminHorse!2026")
    admin_cli.create_user("e0001", "e0001", "Employee123")
    admin_cli.grant("user1", "meeting-system", "meeting:user")
    admin_cli.grant("admin1", "meeting-system", "meeting:user")
    admin_cli.grant("admin1", "meeting-system", "meeting:admin")
    admin_cli.grant("e0001", "meeting-system", "meeting:user")
    admin_cli.grant("e0001", "crm", "crm:user")
    admin_cli.grant("e0001", "internal-request-portal", "request:user")

    client = TestClient(iam.app)

    with db() as conn:
        original_e0001 = conn.execute(
            "SELECT id, legal_name, department, job_title, theme_preference, avatar_filename FROM users WHERE username=?", ("e0001",)
        ).fetchone()
        user1_id = str(conn.execute("SELECT id FROM users WHERE username=?", ("user1",)).fetchone()["id"])
        conn.execute(
            "UPDATE users SET legal_name=?, department=?, job_title=? WHERE username=?",
            ("王小明", "業務部", "業務專員", "e0001"),
        )
    try:
        wrong_directory_secret = client.post(
            "/api/client-users", data={"client_id": "crm", "client_secret": "wrong-secret"}
        )
        check(wrong_directory_secret.status_code == 401, "人員目錄 API 必須通過 client 憑證驗證")
        crm_directory = client.post(
            "/api/client-users", data={"client_id": "crm", "client_secret": "test-crm-client-secret"}
        )
        crm_directory_users = {u["preferred_username"]: u for u in crm_directory.json()["users"]}
        check(
            crm_directory.status_code == 200 and set(crm_directory_users) == {"e0001"},
            "人員目錄只回傳在該系統有角色的帳號",
        )
        check(
            crm_directory_users["e0001"]["legal_name"] == "王小明"
            and crm_directory_users["e0001"]["department"] == "業務部"
            and crm_directory_users["e0001"]["job_title"] == "業務專員"
            and crm_directory_users["e0001"]["roles"] == ["crm:user"]
            and crm_directory_users["e0001"]["active"] is True,
            "人員目錄帶出本名、部門、身份與該系統角色",
        )

        e0001_id = str(original_e0001["id"])
        crm_credentials = {"client_id": "crm", "client_secret": "test-crm-client-secret"}
        check(
            client.post(
                "/api/client-user-theme",
                data={"client_id": "crm", "client_secret": "wrong-secret", "user_id": e0001_id},
            ).status_code == 401,
            "外觀偏好 API 必須通過 client 憑證驗證",
        )
        unset_theme = client.post("/api/client-user-theme", data={**crm_credentials, "user_id": e0001_id})
        with db() as conn:
            conn.execute("UPDATE users SET theme_preference=? WHERE username=?", ("light", "e0001"))
        chosen_theme = client.post("/api/client-user-theme", data={**crm_credentials, "user_id": e0001_id})
        check(
            unset_theme.status_code == 200 and unset_theme.json() == {"theme": None}
            and chosen_theme.status_code == 200 and chosen_theme.json() == {"theme": "light"},
            "下游系統讀得到帳號在中央平台選的外觀（未選過為 null）",
        )
        check(
            client.post("/api/client-user-theme", data={**crm_credentials, "user_id": user1_id}).status_code == 404
            and client.post("/api/client-user-theme", data={**crm_credentials, "user_id": "not-a-uuid"}).status_code == 404,
            "外觀偏好 API 只回答在該系統有角色的帳號",
        )

        # 大頭照：下游系統用 client 憑證取得同事的頭像（/avatar/{filename} 只給本人看）。
        from iam.config import AVATAR_DIR as avatar_dir
        avatar_dir.mkdir(parents=True, exist_ok=True)
        avatar_name = f"{e0001_id}.png"
        avatar_bytes = b"\x89PNG\r\n\x1a\n" + b"avatar-test"
        no_avatar = client.post("/api/client-user-avatar", data={**crm_credentials, "user_id": e0001_id})
        no_avatar_version = {
            user["preferred_username"]: user["avatar_version"]
            for user in client.post("/api/client-users", data=crm_credentials).json()["users"]
        }
        (avatar_dir / avatar_name).write_bytes(avatar_bytes)
        with db() as conn:
            conn.execute("UPDATE users SET avatar_filename=? WHERE username=?", (avatar_name, "e0001"))
        with_avatar = client.post("/api/client-user-avatar", data={**crm_credentials, "user_id": e0001_id})
        with_avatar_version = {
            user["preferred_username"]: user["avatar_version"]
            for user in client.post("/api/client-users", data=crm_credentials).json()["users"]
        }
        check(
            no_avatar.status_code == 404 and no_avatar_version["e0001"] is None
            and with_avatar.status_code == 200 and with_avatar.content == avatar_bytes
            and with_avatar.headers["content-type"] == "image/png"
            and isinstance(with_avatar_version["e0001"], int),
            "下游系統讀得到同事的大頭照與版本（沒有頭像是 404／null）",
        )
        check(
            client.post(
                "/api/client-user-avatar",
                data={"client_id": "crm", "client_secret": "wrong-secret", "user_id": e0001_id},
            ).status_code == 401
            and client.post("/api/client-user-avatar", data={**crm_credentials, "user_id": user1_id}).status_code == 404
            and client.post("/api/client-user-avatar", data={**crm_credentials, "user_id": "not-a-uuid"}).status_code == 404,
            "大頭照 API 要通過 client 憑證驗證，而且只回答在該系統有角色的帳號",
        )
    finally:
        try:
            (avatar_dir / avatar_name).unlink()
        except (NameError, FileNotFoundError):
            pass
        with db() as conn:
            conn.execute(
                "UPDATE users SET legal_name=?, department=?, job_title=?, theme_preference=?, avatar_filename=? WHERE username=?",
                (
                    original_e0001["legal_name"],
                    original_e0001["department"],
                    original_e0001["job_title"],
                    original_e0001["theme_preference"],
                    original_e0001["avatar_filename"],
                    "e0001",
                ),
            )

    register_page = client.get("/register")
    blocked_registration = client.post(
        "/register",
        data={
            "username": "outside1",
            "password": "Outside123",
            "password_confirm": "Outside123",
        },
    )
    home_page = client.get("/")
    check(
        'href="/static/favicon.png"' in home_page.text
        and client.get("/static/favicon.png").status_code == 200,
        "中央平台頁面載入品牌分頁圖示",
    )
    from iam.config import SUPPORT_CONTACTS as egg_support_contacts
    egg_contacts = [c for c in egg_support_contacts if c.get("easter_egg")]
    check(
        bool(egg_contacts)
        and home_page.text.count("data-egg=") == len(egg_contacts)
        and "contact-card[data-egg]" in home_page.text
        and all(
            f'data-egg="/static/{c["easter_egg"]}"' in home_page.text
            and client.get(f"/static/{c['easter_egg']}").status_code == 200
            for c in egg_contacts
        )
        and client.get("/static/not-in-whitelist.jpg").status_code == 404,
        "SOS 聯絡人卡片的彩蛋：只有設定了 easter_egg 的卡片帶彩蛋屬性，圖片可公開讀取、白名單外檔名仍 404",
    )
    check(
        register_page.status_code == 404
        and "公司帳號統一由系統管理員建立" in register_page.text
        and blocked_registration.status_code == 404
        and 'href="/register"' not in home_page.text,
        "自行註冊入口與後端均已停用",
    )
    with db() as conn:
        registered_user = conn.execute("SELECT * FROM users WHERE username='e0001'").fetchone()
        registered_roles = conn.execute("SELECT role FROM user_roles WHERE user_id=?", (registered_user["id"],)).fetchall()
    check(registered_user is not None and verify_password("Employee123", registered_user["password_hash"]), "管理員建立的帳號密碼只以雜湊形式保存")
    check(
        {row["role"] for row in registered_roles} == {"meeting:user", "crm:user", "request:user"},
        "管理員可替建立的帳號指派會議、CRM 與需求提報一般使用者權限",
    )

    forgot_password_page = client.get("/forgot-password")
    check(
        "尚未開放" not in forgot_password_page.text and 'name="username"' in forgot_password_page.text,
        "忘記密碼頁面顯示可送出申請的表單，而非過期的尚未開放訊息",
    )
    forgot_password_csrf = re.search(r'name="csrf_token" value="([^"]+)"', forgot_password_page.text).group(1)
    forgot_password_result = client.post(
        "/forgot-password",
        data={"csrf_token": forgot_password_csrf, "username": "E0001"},
    )
    check(forgot_password_result.status_code == 200 and "已收到申請" in forgot_password_result.text, "使用者可在忘記密碼頁面送出重設申請")
    forgot_password_bad_csrf = client.post("/forgot-password", data={"csrf_token": "invalid", "username": "E0001"})
    check(forgot_password_bad_csrf.status_code == 400, "忘記密碼申請驗證 CSRF token")

    reset_token = issue_password_reset_token("e0001", 900)
    reset_page = client.get("/reset-password", params={"token": reset_token})
    reset_csrf = re.search(r'name="csrf_token" value="([^"]+)"', reset_page.text).group(1)
    reset_result = client.post(
        "/reset-password",
        data={
            "csrf_token": reset_csrf,
            "token": reset_token,
            "password": "Changed123",
            "password_confirm": "Changed123",
        },
    )
    check(reset_result.status_code == 200 and "密碼更新完成" in reset_result.text, "一次性連結可重設密碼")
    check(client.get("/reset-password", params={"token": reset_token}).status_code == 400, "密碼重設連結不可重複使用")
    with db() as conn:
        changed_user = conn.execute("SELECT password_hash FROM users WHERE username='e0001'").fetchone()
    check(verify_password("Changed123", changed_user["password_hash"]), "重設後的新密碼可以通過驗證")

    verifier = "test-verifier-with-sufficient-entropy-123456789"
    challenge = b64url(hashlib.sha256(verifier.encode()).digest())
    authorize_params = {
        "client_id": "meeting-system",
        "redirect_uri": "http://127.0.0.1:8001/auth/callback",
        "state": "state-123",
        "scope": "openid profile roles",
        "nonce": "nonce-123",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "response_type": "code",
    }
    login_page = client.get("/authorize", params=authorize_params)
    check(
        login_page.status_code == 200
        and "中央登入" in login_page.text
        and 'href="/register"' not in login_page.text
        and '<div class="links login-recovery-link"><a href="/forgot-password">忘記密碼</a></div>' in login_page.text,
        "登入頁移除建立帳號並將忘記密碼單獨置中",
    )

    fresh_client = TestClient(iam.app)
    uppercase_login = fresh_client.post(
        "/login",
        data={**authorize_params, "username": "E0001", "password": "Changed123"},
        follow_redirects=False,
    )
    check(uppercase_login.status_code == 303, "員編大小寫不同仍可登入管理員建立的帳號")
    login_entry = fresh_client.get("/login", follow_redirects=False)
    check(
        login_entry.status_code == 200 and "登入AI 工具間" in login_entry.text,
        "中央登入入口提供獨立且完整的登入介面",
    )
    portal_csrf = re.search(r'name="csrf_token" value="([^"]+)"', login_entry.text).group(1)
    portal_login = fresh_client.post(
        "/login",
        data={"portal_login": "1", "csrf_token": portal_csrf, "username": "E0001", "password": "Changed123"},
        follow_redirects=False,
    )
    check(portal_login.status_code == 303 and portal_login.headers["location"] == "/portal", "中央登入成功後前往系統總覽")
    portal_page = fresh_client.get("/portal")
    check(
        "AI 會議整理系統" in portal_page.text
        and "CRM" in portal_page.text
        and 'href="http://testserver:5173/api/v1/auth/sso/start"' in portal_page.text
        and "需求提報系統" in portal_page.text
        and 'href="http://testserver:8004/login"' in portal_page.text
        and "去識別化系統" not in portal_page.text
        and "EduTrack 教育訓練時數管理系統" not in portal_page.text
        and "個人設定" in portal_page.text,
        "系統總覽只顯示已授權的應用，並提供開啟連結",
    )
    card_tags_by_title = {
        re.search(r"<h2>(.*?)</h2>", body).group(1): (
            data_tags,
            re.findall(r'<span class="system-tag is-[a-z]+">(.*?)</span>', body),
        )
        for data_tags, body in re.findall(
            r'<a class="system-card[^"]*" data-tags="([^"]*)"[^>]*>(.*?)</a>', portal_page.text, flags=re.S
        )
    }
    check(
        card_tags_by_title.get("AI 會議整理系統") == ("|全公司|", ["全公司"])
        and card_tags_by_title.get("CRM") == ("|範例|dept|dept:業務部|", ["範例", "業務部"])
        and card_tags_by_title.get("需求提報系統") == ("|全公司|dept|dept:管理部|", ["全公司", "管理部"])
        and card_tags_by_title.get("個人設定") == ("|設定|", ["設定"]),
        "系統總覽的每張卡片依 SYSTEM_TAGS 顯示標籤（全公司／範例＋部門／全公司＋部門／設定）",
    )
    filter_select = re.search(r'<select id="app-filter">(.*?)</select>', portal_page.text, flags=re.S)
    filter_values = re.findall(r'<option value="([^"]*)">', filter_select.group(1)) if filter_select else []
    check(
        filter_values == ["", "全公司", "範例", "dept", "dept:業務部", "dept:管理部", "設定"]
        and 'id="app-grid"' in portal_page.text
        and 'id="app-filter-empty"' in portal_page.text,
        "系統總覽提供依標籤篩選的選單，只列出使用者實際有卡片的分類",
    )
    check('id="notification-bell"' in portal_page.text and 'id="notification-panel"' in portal_page.text, "系統總覽右上角提供中央通知中心")
    check(
        '/static/theme.css' in portal_page.text
        and '/static/theme.js' in portal_page.text
        and 'class="portal-page"' in portal_page.text,
        "系統總覽載入全站共用的淺深色主題",
    )
    check(
        fresh_client.get("/static/theme.css").status_code == 200
        and fresh_client.get("/static/theme.js").status_code == 200,
        "淺深色主題的共用靜態資源可正常載入",
    )
    theme_js = fresh_client.get("/static/theme.js").text
    check(
        'document.cookie = "platform-theme=" + value' in theme_js and "SameSite=Lax" in theme_js
        and theme_js.index("writeThemeCookie(value)") < theme_js.index("document.documentElement.dataset.theme = value"),
        "切換外觀時 theme.js 會留下 platform-theme cookie，讓其他子系統（不同 port、共用主機名稱）能即時跟上",
    )
    theme_css = fresh_client.get("/static/theme.css").text
    check(
        '.portal-page .welcome' in theme_css
        and '.portal-page .welcome .weather-widget' in theme_css
        and '.account-page .error' in theme_css
        and '.recent-event-title' in theme_css
        and '.recent-event-status.is-ongoing' in theme_css
        and 'header .brand' in theme_css
        and '.account-page .logo-mark' in theme_css
        and '.event-edit-btn:hover' in theme_css,
        "淺色主題包含儀表板、行事曆卡片及編輯按鈕、Logo 與警告訊息的對比修正",
    )
    # 忘記密碼申請審核頁與核發完成頁的樣式（PASSWORD_RESET_REVIEW_CSS）是照深色寫的（白字、深色半透明底、淡綠／淡橘字）；
    # 這些 class 都要有淺色主題的覆寫，不然白色卡片上會是灰底配幾乎看不到的字（淺色下對比只有 1.0～1.6）。
    from routes.admin_users import PASSWORD_RESET_REVIEW_CSS
    dark_painted = [
        "request-chip", "preview-badge", "requester-summary", "requester-item", "requester-label", "requester-value",
        "review-panel", "mail-preview-panel", "panel-kicker", "step-dot", "submit-hint", "review-safety", "generated-link",
        "hint-ok", "hint-warn", "delivery-success", "delivery-success-details",
    ]
    check(
        all(f".{name}" in PASSWORD_RESET_REVIEW_CSS for name in dark_painted)
        and all(f'[data-theme="light"] .account-page .{name}' in theme_css for name in dark_painted),
        "忘記密碼申請審核頁與核發完成頁用到的深色配色，淺色主題都有對應的覆寫（有人新增樣式時要一併補）",
    )
    check('id="ai-queue-status-bar"' not in portal_page.text, "系統總覽暫時隱藏尚未設定的 AI 請求狀態列")
    class FakeGatewayResponse:
        def __init__(self, payload):
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return self.payload

    original_gateway_config = (
        iam_gateway_client.GATEWAY_QUEUE_URL,
        iam_gateway_client.GATEWAY_QUEUE_READ_API_KEY,
        urllib.request.urlopen,
    )
    captured_gateway_request = {}

    def fake_gateway_urlopen(request_obj, timeout):
        captured_gateway_request["url"] = request_obj.full_url
        captured_gateway_request["authorization"] = request_obj.headers.get("Authorization")
        captured_gateway_request["timeout"] = timeout
        return FakeGatewayResponse(b'{"queued": 2, "running": 1, "total": 3}')

    try:
        iam_gateway_client.GATEWAY_QUEUE_URL = "http://gateway.test"
        iam_gateway_client.GATEWAY_QUEUE_READ_API_KEY = "test-queue-read-key"
        urllib.request.urlopen = fake_gateway_urlopen
        check(
            fetch_gateway_queue_summary()
            == {"available": True, "total": 3, "queued": 2, "running": 1}
            and captured_gateway_request == {
                "url": "http://gateway.test/v2/tasks/summary",
                "authorization": "Bearer test-queue-read-key",
                "timeout": iam_gateway_client.GATEWAY_STATUS_REQUEST_TIMEOUT_SECONDS,
            },
            "Gateway 摘要以獨立 queue:read 服務金鑰查詢，不使用管理員密碼",
        )
    finally:
        (
            iam_gateway_client.GATEWAY_QUEUE_URL,
            iam_gateway_client.GATEWAY_QUEUE_READ_API_KEY,
            urllib.request.urlopen,
        ) = original_gateway_config

    original_gateway_queue_summary = misc_api.gateway_queue_summary
    misc_api.gateway_queue_summary = lambda: {"available": True, "total": 3, "queued": 2, "running": 1}
    try:
        queue_summary = fresh_client.get("/api/queue-summary")
        check(queue_summary.status_code == 200 and queue_summary.json()["total"] == 3, "已登入使用者可取得不含案件內容的 AI 請求摘要")
        check(TestClient(iam.app).get("/api/queue-summary").status_code == 401, "未登入使用者不能取得 AI 請求摘要")
    finally:
        misc_api.gateway_queue_summary = original_gateway_queue_summary

    # /portal 會議進度小工具：拿不到狀態時要回 unavailable，不能回成單純的
    # meeting: None——前端會把那當成「工作剛完成」跳出假的完成提示。
    original_my_status_config = (misc_api.fetch_meeting_status, misc_api.MEETING_INTERNAL_URL, misc_api.MEETING_INTERNAL_API_KEY)
    try:
        misc_api.MEETING_INTERNAL_URL = "http://meeting.test"
        misc_api.MEETING_INTERNAL_API_KEY = "test-internal-key"
        misc_api.fetch_meeting_status = lambda username: None
        check(
            fresh_client.get("/api/my-status").json() == {"meeting": None, "unavailable": True},
            "連不到會議系統時 /api/my-status 回 unavailable，小工具顯示狀態已中斷而不是假的完成提示",
        )
        check(
            TestClient(iam.app).get("/api/my-status").json() == {"meeting": None, "unavailable": True},
            "未登入／登入逾時時 /api/my-status 也回 unavailable",
        )
        misc_api.fetch_meeting_status = lambda username: {"active": False, "run_id": ""}
        check(
            fresh_client.get("/api/my-status").json() == {"meeting": {"active": False, "run_id": ""}},
            "會議系統有正常回應（沒有進行中的工作）時照常回傳，不標 unavailable",
        )
        misc_api.MEETING_INTERNAL_URL = ""
        misc_api.fetch_meeting_status = lambda username: None
        check(
            fresh_client.get("/api/my-status").json() == {"meeting": None},
            "沒設定會議系統連線時維持原本的 meeting: None（小工具本來就不會出現）",
        )
    finally:
        misc_api.fetch_meeting_status, misc_api.MEETING_INTERNAL_URL, misc_api.MEETING_INTERNAL_API_KEY = original_my_status_config
    from iam.templates_common import MEETING_STATUS_WIDGET_SCRIPT
    check(
        "data.unavailable" in MEETING_STATUS_WIDGET_SCRIPT and "狀態已中斷，請重新整理" in MEETING_STATUS_WIDGET_SCRIPT,
        "/portal 的會議進度小工具會處理 unavailable 並顯示狀態已中斷提示",
    )
    interrupted_branch = MEETING_STATUS_WIDGET_SCRIPT.split("meeting.interrupted", 1)[1].split("meeting.active", 1)[0]
    check(
        "showCompletionToast" not in interrupted_branch and "wasActive = false" in interrupted_branch,
        "/portal 小工具遇到中斷的工作時顯示中斷訊息，不會跳出分析完成的提示",
    )
    notification_csrf = re.search(r'id="notification-center" data-csrf="([^"]+)"', portal_page.text).group(1)

    bad_notification = client.post(
        "/internal/notifications",
        json={
            "client_id": "meeting-system",
            "client_secret": "wrong-secret",
            "username": "e0001",
            "external_ref": "meeting-analysis:test-run",
            "title": "會議分析完成",
            "message": "測試會議已完成。",
        },
    )
    check(bad_notification.status_code == 401, "通知來源必須通過既有 client 憑證驗證")

    notification_payload = {
        "client_id": "meeting-system",
        "client_secret": "test-client-secret",
        "username": "e0001",
        "external_ref": "meeting-analysis:test-run",
        "category": "meeting_analysis",
        "title": "會議分析完成",
        "message": "測試會議已完成。",
        "target_path": "/meeting/user/history/test-run",
    }
    created_notification = client.post("/internal/notifications", json=notification_payload)
    check(created_notification.status_code == 200, "會議系統可建立指定使用者的中央通知")
    retried_notification = client.post(
        "/internal/notifications",
        json={**notification_payload, "message": "測試會議已完成，可查看結果。"},
    )
    check(
        retried_notification.status_code == 200
        and retried_notification.json()["notification_id"] == created_notification.json()["notification_id"],
        "同一來源事件重試時更新既有通知，不會建立重複項目",
    )

    action_notification = client.post(
        "/internal/notifications",
        json={
            "client_id": "meeting-system",
            "client_secret": "test-client-secret",
            "username": "e0001",
            "external_ref": "queue-swap:test-1",
            "category": "queue",
            "title": "交換排隊順序",
            "message": "是否同意與下一筆案件交換順序？",
            "action_type": "approve_reject",
        },
    )
    check(action_notification.status_code == 200, "來源系統可建立需要同意或不同意的通知")

    notification_list = fresh_client.get("/api/notifications")
    check(
        notification_list.status_code == 200
        and notification_list.json()["unread_count"] == 2
        and len(notification_list.json()["notifications"]) == 2,
        "登入者可取得自己的持久通知與正確未讀數",
    )
    check("Notification.permission" not in portal_page.text, "純 HTTP 環境不載入瀏覽器原生通知功能")
    meeting_notice = next(item for item in notification_list.json()["notifications"] if item["category"] == "meeting_analysis")
    check(
        meeting_notice["source"] == "AI 會議整理系統"
        and meeting_notice["target_url"].endswith(":8001/meeting/user/history/test-run"),
        "通知顯示已驗證的來源名稱，並只產生來源系統內的安全連結",
    )

    action_id = action_notification.json()["notification_id"]
    approved = fresh_client.post(
        f"/api/notifications/{action_id}/respond",
        json={"csrf_token": notification_csrf, "decision": "approved"},
    )
    check(approved.status_code == 200 and approved.json()["response_value"] == "approved", "使用者可同意需要回覆的通知")
    source_status = client.get(
        "/internal/notifications/queue-swap:test-1",
        params={"client_id": "meeting-system"},
        headers={"Authorization": "Bearer test-client-secret"},
    )
    check(source_status.status_code == 200 and source_status.json()["action_status"] == "approved", "通知來源可查詢使用者的同意結果")
    changed_answer = fresh_client.post(
        f"/api/notifications/{action_id}/respond",
        json={"csrf_token": notification_csrf, "decision": "rejected"},
    )
    check(changed_answer.status_code == 409, "已處理的通知不可改成相反答案")

    marked_read = fresh_client.post(
        f"/api/notifications/{created_notification.json()['notification_id']}/read",
        json={"csrf_token": notification_csrf},
    )
    check(marked_read.status_code == 200, "使用者點擊一般通知時可標示已讀")
    check(fresh_client.get("/api/notifications").json()["unread_count"] == 0, "已查看或處理的通知不再計入未讀數")
    cleared_notifications = fresh_client.post(
        "/api/notifications/clear",
        json={"csrf_token": notification_csrf},
    )
    cleared_notification_list = fresh_client.get("/api/notifications").json()
    check(
        cleared_notifications.status_code == 200
        and cleared_notifications.json()["cleared_count"] == 2
        and cleared_notification_list["notifications"] == [],
        "通知中心可清除所有通知並立即隱藏",
    )
    with db() as conn:
        cleared_action = conn.execute(
            "SELECT response_value, dismissed_at FROM notifications WHERE id=?", (action_id,)
        ).fetchone()
    check(
        cleared_action["response_value"] == "approved" and cleared_action["dismissed_at"] is not None,
        "清除通知採軟清除，既有回覆與通知資料仍然保留",
    )

    # 行事曆第一階段：主要負責人、協助者、狀態、到期提醒、附件與連結。
    admin_cli.grant("e0001", "central-iam", "calendar:user")
    with db() as conn:
        # display_name 可由使用者自行改成暱稱；行事曆的負責人與參與名單應優先顯示
        # 管理端維護的 legal_name，這裡故意讓兩欄不同來驗證優先順序。
        conn.execute("UPDATE users SET legal_name='王小明', display_name='e0001' WHERE username='e0001'")
        conn.execute(
            "UPDATE users SET legal_name='陳小華', display_name='user1', "
            "department='測試部', job_title='測試專員' WHERE username='user1'"
        )
    calendar_page = fresh_client.get("/calendar")
    check(
        calendar_page.status_code == 200
        and 'name="status"' in calendar_page.text
        and 'name="collaborator_ids"' in calendar_page.text
        and 'name="related_content"' in calendar_page.text
        and 'name="attachments"' in calendar_page.text
        and 'id="entry-type-switch"' in calendar_page.text
        and 'name="memo_date"' in calendar_page.text
        and "新增事件／備忘錄" in calendar_page.text
        and 'id="recent-events-section"' in calendar_page.text
        and "body.event-panel-open .recent-event-grid" in calendar_page.text
        and "openModalForEvent" in calendar_page.text,
        "行事曆提供事件／備忘錄表單、近期事件卡片與側邊面板自適應版面",
    )
    check(
        "其他可查看對象" in calendar_page.text
        and "只有主要負責人、協助者與關注者會收到通知" in calendar_page.text
        and "syncPeopleOrder" in calendar_page.text,
        "表單清楚區分參與名單與額外瀏覽權，並支援勾選人員置頂",
    )
    check(
        "王小明" in calendar_page.text and "陳小華" in calendar_page.text,
        "行事曆頁首與參與人員選單優先顯示正式姓名，不顯示工號或暱稱",
    )
    with db() as conn:
        conn.execute(
            "INSERT INTO cases(client_id, external_ref, seq_date, priority, owner_username, status, created_at) "
            "VALUES('meeting-system', 'name-test-run', ?, 1, 'e0001', 'running', ?)",
            (date.today(), int(time.time())),
        )
    live_queue = fresh_client.get("/api/queue/live")
    check(
        live_queue.status_code == 200
        and live_queue.json()["cases"][0]["owner_display_name"] == "王小明"
        and live_queue.json()["cases"][0]["owner_username"] == "e0001",
        "排隊 API 保留工號作為身分判斷，顯示時優先回傳正式姓名",
    )
    calendar_csrf = re.search(r'id="event-form".*?name="csrf_token" value="([^"]+)"', calendar_page.text, re.S).group(1)
    today_text = date.today().isoformat()
    tomorrow_text = (date.today() + timedelta(days=1)).isoformat()
    with db() as conn:
        collaborator_user = conn.execute("SELECT id FROM users WHERE username='user1'").fetchone()
    created_event_response = fresh_client.post(
        "/calendar/events",
        data={
            "csrf_token": calendar_csrf,
            "title": "第一階段待辦測試",
            "description": "確認協作與附件",
            "status": "in_progress",
            "collaborator_ids": str(collaborator_user["id"]),
            "visibility": "private",
            "is_all_day": "on",
            "start_date": today_text,
            "end_date": today_text,
            "due_on": tomorrow_text,
            "reminder_days_before": "1",
            "tag": "orange",
            "related_content": "產品規格與會議備註：\nhttps://example.com/spec\n請先閱讀再處理。",
        },
        files=[("attachments", ("brief.txt", b"calendar attachment", "text/plain"))],
        follow_redirects=False,
    )
    created_event_location = created_event_response.headers.get("location", "")
    check(
        created_event_response.status_code == 303
        and created_event_location == f"/calendar?date={today_text}&saved=created",
        "新增事件後會導回原日期並帶入成功提示狀態",
    )
    with db() as conn:
        event_row = conn.execute(
            "SELECT * FROM calendar_events WHERE title='第一階段待辦測試'"
        ).fetchone()
        participant_row = conn.execute(
            "SELECT role FROM calendar_event_participants WHERE event_id=? AND user_id=?",
            (event_row["id"], collaborator_user["id"]),
        ).fetchone()
        link_row = conn.execute(
            "SELECT url FROM calendar_event_links WHERE event_id=?", (event_row["id"],)
        ).fetchone()
        attachment_row = conn.execute(
            "SELECT * FROM calendar_event_attachments WHERE event_id=?", (event_row["id"],)
        ).fetchone()
    check(
        participant_row["role"] == "collaborator"
        and event_row["entry_type"] == "event"
        and event_row["related_content"].startswith("產品規格與會議備註")
        and link_row["url"] == "https://example.com/spec"
        and attachment_row["original_name"] == "brief.txt",
        "協助者、備註、系統辨識的連結與附件中繼資料正確寫入資料庫",
    )
    recent_event_page = fresh_client.get("/calendar")
    recent_card_ids = re.findall(r'class="recent-event-card" data-event-id="([^"]+)"', recent_event_page.text)
    check(
        recent_event_page.status_code == 200
        and str(event_row["id"]) in recent_card_ids
        and len(recent_card_ids) <= 6
        and "第一階段待辦測試" in recent_event_page.text
        and "點擊卡片可從右側查看或編輯" in recent_event_page.text,
        "月曆下方最多顯示六張近期共用事件卡片，並可連動右側查看／編輯面板",
    )
    expired_event_id = create_calendar_event(
        str(event_row["owner_user_id"]), "已過期的共用事件測試", None, "", False,
        int(time.time()) - 3 * 86400, int(time.time()) - 3 * 86400 + 3600,
        "company", None, "blue", None,
    )
    upcoming_event_id = create_calendar_event(
        str(event_row["owner_user_id"]), "尚未開始的共用事件測試", None, "", False,
        int(time.time()) + 2 * 86400, int(time.time()) + 2 * 86400 + 3600,
        "company", None, "blue", None,
    )
    recent_after_expired = fresh_client.get("/calendar")
    recent_after_expired_ids = re.findall(
        r'class="recent-event-card" data-event-id="([^"]+)"', recent_after_expired.text
    )
    check(
        str(expired_event_id) not in recent_after_expired_ids
        and str(upcoming_event_id) in recent_after_expired_ids
        and str(event_row["id"]) in recent_after_expired_ids,
        "已過期的共用事件不再顯示在近期事件卡片，進行中與即將開始的仍保留",
    )
    day_start = int(time.mktime(date.today().timetuple()))
    visible_to_collaborator = list_visible_events(
        str(collaborator_user["id"]), None, day_start, day_start + 86400,
    )
    check(
        any(str(item["id"]) == str(event_row["id"]) for item in visible_to_collaborator),
        "協助者即使面對私人事件也能查看",
    )
    marker_probe = event_markers_in_range(
        [
            {"starts_at": day_start, "ends_at": day_start + 3600, "tag": "red"},
            {"starts_at": day_start, "ends_at": day_start + 3600, "tag": "blue"},
            {"starts_at": day_start, "ends_at": day_start + 3600, "tag": "red"},
        ],
        day_start,
        day_start + 86400,
    )
    check(
        marker_probe[today_text] == ["red", "blue"],
        "月曆日期可保留同一天不同事件的標記色，並排除重複色",
    )
    attachment_download = fresh_client.get(f"/calendar/attachments/{attachment_row['id']}/download")
    check(
        attachment_download.status_code == 200
        and attachment_download.content == b"calendar attachment"
        and "attachment" in attachment_download.headers.get("content-disposition", "").lower(),
        "附件下載會驗證事件權限並強制以附件形式回傳",
    )
    reminder_notifications = fresh_client.get("/api/notifications").json()
    calendar_reminder_notice = next(
        item for item in reminder_notifications["notifications"] if item["category"] == "calendar_reminder"
    )
    check(
        reminder_notifications["unread_count"] == 1
        and calendar_reminder_notice["target_url"].endswith(f"&event={event_row['id']}"),
        "自訂提前天數到達門檻時會建立可直達項目的提醒",
    )
    clear_calendar_notice = fresh_client.post(
        "/api/notifications/clear", json={"csrf_token": notification_csrf},
    )
    check(
        clear_calendar_notice.status_code == 200
        and fresh_client.get("/api/notifications").json()["notifications"] == [],
        "清除行事曆提醒後，通知輪詢不會立刻重新建立同一則提醒",
    )
    ensure_calendar_notifications(str(collaborator_user["id"]))
    with db() as conn:
        collaborator_notice = conn.execute(
            "SELECT category FROM notifications WHERE user_id=? AND category='calendar_reminder'",
            (collaborator_user["id"],),
        ).fetchone()
    check(collaborator_notice is not None, "協助者也會收到同一事件的提醒通知")

    due_today_response = fresh_client.post(
        f"/calendar/events/{event_row['id']}/update",
        data={
            "csrf_token": calendar_csrf,
            "title": "第一階段待辦測試",
            "description": "更新後的協作與附件內容",
            "status": "in_progress",
            "collaborator_ids": str(collaborator_user["id"]),
            "visibility": "private",
            "is_all_day": "on",
            "start_date": today_text,
            "end_date": today_text,
            "due_on": today_text,
            "reminder_days_before": "1",
            "tag": "blue",
            "related_content": "產品規格與會議備註：\nhttps://example.com/spec\n請先閱讀再處理。",
        },
        follow_redirects=False,
    )
    due_notifications = fresh_client.get("/api/notifications").json()
    updated_event_location = due_today_response.headers.get("location", "")
    updated_calendar_page = fresh_client.get(updated_event_location)
    calendar_due_notice = next(
        item for item in due_notifications["notifications"] if item["category"] == "calendar_due"
    )
    check(
        due_today_response.status_code == 303
        and updated_event_location == f"/calendar?date={today_text}&saved=updated"
        and "更新後的協作與附件內容" in updated_calendar_page.text
        and 'style="--event-dot:#4f8cff"' in updated_calendar_page.text
        and due_notifications["unread_count"] == 1
        and calendar_due_notice["target_url"].endswith(f"&event={event_row['id']}"),
        "編輯後會重開原日期、顯示更新內容與標記色，且到期通知可直達項目",
    )

    completed_response = fresh_client.post(
        f"/calendar/events/{event_row['id']}/update",
        data={
            "csrf_token": calendar_csrf,
            "title": "第一階段待辦測試",
            "description": "更新後的協作與附件內容",
            "status": "completed",
            "collaborator_ids": str(collaborator_user["id"]),
            "visibility": "private",
            "is_all_day": "on",
            "start_date": today_text,
            "end_date": today_text,
            "due_on": today_text,
            "reminder_days_before": "1",
            "tag": "blue",
            "related_content": "產品規格與會議備註：\nhttps://example.com/spec\n請先閱讀再處理。",
        },
        follow_redirects=False,
    )
    check(completed_response.status_code == 303, "主要負責人可將事件更新為已完成")
    with db() as conn:
        completed_event = conn.execute(
            "SELECT status, completed_at, description, tag FROM calendar_events WHERE id=?", (event_row["id"],)
        ).fetchone()
        remaining_attachment = conn.execute(
            "SELECT id FROM calendar_event_attachments WHERE event_id=?", (event_row["id"],)
        ).fetchone()
    check(
        completed_event["status"] == "completed"
        and completed_event["completed_at"] is not None
        and completed_event["description"] == "更新後的協作與附件內容"
        and completed_event["tag"] == "blue"
        and remaining_attachment is not None,
        "完成狀態與編輯內容、標記色會正確保存，未新增檔案不會刪除既有附件",
    )
    check(
        fresh_client.get("/api/notifications").json()["unread_count"] == 0,
        "事件完成後會清除舊的未讀到期通知且不再重新產生",
    )

    # 備忘錄與事件分流：備忘錄不需要 calendar 角色，後端固定為私人單日。
    parsed_memo_without_role, memo_without_role_error = parse_event_form(
        {
            "entry_type": "memo",
            "title": "沒有事件權限也能新增",
            "memo_date": today_text,
            "status": "in_progress",
            "tag": "yellow",
        },
        None,
        None,
        str(registered_user["id"]),
    )
    check(
        not memo_without_role_error
        and parsed_memo_without_role["visibility"] == "private"
        and parsed_memo_without_role["participants"] == [],
        "沒有共用事件權限的登入者仍可建立後端強制私人的備忘錄",
    )

    created_memo_response = fresh_client.post(
        "/calendar/events",
        data={
            "csrf_token": calendar_csrf,
            "entry_type": "memo",
            "title": "今天記得帶報價單",
            "description": "出門前再確認一次",
            "status": "in_progress",
            "memo_date": today_text,
            "memo_reminder_days_before": "",
            "tag": "red",
            # 以下是刻意偽造的分享／跨日欄位，後端必須全部忽略。
            "visibility": "company",
            "collaborator_ids": str(collaborator_user["id"]),
            "start_date": tomorrow_text,
            "end_date": tomorrow_text,
            "is_recurring": "on",
            "recurrence_frequency": "daily",
            "recurrence_until": tomorrow_text,
            "related_content": "私人提醒附件：https://example.com/private-note",
        },
        files=[("attachments", ("memo.txt", b"private memo attachment", "text/plain"))],
        follow_redirects=False,
    )
    memo_location = created_memo_response.headers.get("location", "")
    with db() as conn:
        memo_row = conn.execute(
            "SELECT * FROM calendar_events WHERE title='今天記得帶報價單'"
        ).fetchone()
        memo_participant_count = conn.execute(
            "SELECT COUNT(*) AS total FROM calendar_event_participants WHERE event_id=?",
            (memo_row["id"],),
        ).fetchone()["total"]
        memo_attachment = conn.execute(
            "SELECT * FROM calendar_event_attachments WHERE event_id=?", (memo_row["id"],)
        ).fetchone()
    check(
        created_memo_response.status_code == 303
        and memo_location == f"/calendar?date={today_text}&saved=created&entry=memo"
        and memo_row["entry_type"] == "memo"
        and memo_row["visibility"] == "private"
        and memo_row["department"] is None
        and memo_row["is_all_day"] is True
        and memo_row["due_on"].isoformat() == today_text
        and memo_row["recurrence_group_id"] is None
        and memo_participant_count == 0
        and memo_attachment["original_name"] == "memo.txt",
        "備忘錄會忽略偽造分享欄位，固定存成僅本人可見的單日提醒並保留附件",
    )
    collaborator_after_memo = list_visible_events(
        str(collaborator_user["id"]), None, day_start, day_start + 86400,
    )
    check(
        not any(str(item["id"]) == str(memo_row["id"]) for item in collaborator_after_memo),
        "備忘錄不會因偽造的協助者或管理可見規則洩漏給其他使用者",
    )
    portal_with_memo = fresh_client.get("/portal")
    check(
        "今日事項" in portal_with_memo.text
        and "今天記得帶報價單" in portal_with_memo.text
        and 'id="schedule-section"' in portal_with_memo.text
        and f'/calendar?date={today_text}&amp;event={memo_row["id"]}' in portal_with_memo.text,
        "當日備忘錄會顯示在系統總覽的「今日事項」與「行程總覽」，並連到行事曆那一筆",
    )
    memo_notifications = fresh_client.get("/api/notifications").json()
    memo_notice = next(
        item for item in memo_notifications["notifications"]
        if item["title"] == "今日備忘提醒"
    )
    check(
        "私人備忘錄" in memo_notice["message"]
        and memo_notice["target_url"] == f"/calendar?date={today_text}&event={memo_row['id']}",
        "備忘錄在設定日期會產生只屬於建立者的提醒，並可直接開啟正確項目",
    )
    fresh_client.post("/api/notifications/clear", json={"csrf_token": notification_csrf})

    # --- EduTrack 審核事件 → 中央通知中心（edutrack-system/backend/notification_client.py）---
    # 用專屬帳號，避免影響上面 e0001／admin1 的未讀數檢查
    admin_cli.create_client(
        "edutrack",
        "EduTrack",
        "test-edutrack-secret",
        ["http://127.0.0.1:8003/auth/callback"],
    )
    admin_cli.create_user("edu_hr", "教育訓練HR", "EduHr!2026")
    admin_cli.create_user("edu_emp", "教育訓練同仁", "EduEmp!2026")
    admin_cli.grant("edu_hr", "edutrack", "edutrack:admin")
    admin_cli.grant("edu_emp", "edutrack", "edutrack:user")
    os.environ["EDUTRACK_CLIENT_SECRET"] = "test-edutrack-secret"
    edutrack_dir = str(ROOT / "edutrack-system")
    sys.path.insert(0, edutrack_dir)
    from backend import notification_client as edutrack_notify
    sys.path.remove(edutrack_dir)

    original_httpx_post = edutrack_notify.httpx.post
    # EduTrack 對 central-iam 的伺服器呼叫改導到測試中的 IAM app（只保留路徑）
    edutrack_notify.httpx.post = lambda url, **kwargs: client.post(urlparse(url).path, **kwargs)
    try:
        edu_record = {
            "recordId": "R-edu-test-1",
            "employeeId": "EDU_EMP",
            "employeeName": "教育訓練同仁",
            "title": "ISO 9001 內部稽核",
            "totalHours": 3.0,
            "status": "pending",
        }
        edutrack_notify.notify_review_requested(edu_record)
        edutrack_notify.notify_review_requested(edu_record)
        edutrack_notify.notify_review_result({
            **edu_record,
            "status": "rejected",
            "reviewerId": "EDU_HR",
            "reviewerName": "教育訓練HR",
            "reviewComment": "缺少簽到表",
        })
    finally:
        edutrack_notify.httpx.post = original_httpx_post

    with db() as conn:
        edu_rows = conn.execute(
            """
            SELECT users.username, notifications.category, notifications.message, notifications.target_path
            FROM notifications JOIN users ON users.id = notifications.user_id
            WHERE notifications.source_client_id=?
            """,
            ("edutrack",),
        ).fetchall()
    edu_requests = [row for row in edu_rows if row["category"] == "edutrack_review_request"]
    edu_results = [row for row in edu_rows if row["category"] == "edutrack_review_rejected"]
    check(
        [row["username"] for row in edu_requests] == ["edu_hr"]
        and edu_requests[0]["target_path"] == "/?tab=review",
        "EduTrack 新申報只通知中央 IAM 上有 edutrack:admin 的帳號，重送不重複，連結開啟審核區",
    )
    check(
        len(edu_results) == 1
        and edu_results[0]["username"] == "edu_emp"
        and "原因：缺少簽到表" in edu_results[0]["message"],
        "EduTrack 駁回結果通知申報人並附上駁回原因",
    )
    from types import SimpleNamespace
    from iam.config import EDUTRACK_PUBLIC_PORT
    from iam.oauth_clients import notification_source_label, notification_target_url

    fake_request = SimpleNamespace(url=SimpleNamespace(scheme="http"), headers={"host": "ai.test:8000"})
    check(
        notification_target_url(fake_request, "edutrack", "/?tab=review").endswith(f":{EDUTRACK_PUBLIC_PORT}/?tab=review")
        and notification_source_label("edutrack", "EduTrack") == "EduTrack 教育訓練時數管理系統",
        "中央通知中心可把 EduTrack 通知連回 EduTrack 的公開網址",
    )

    profile_page = fresh_client.get("/profile")
    profile_csrf = re.search(r'name="csrf_token" value="([^"]+)"', profile_page.text).group(1)
    check(
        'id="desktop-notification-switch"' not in profile_page.text
        and "Notification.requestPermission()" not in profile_page.text,
        "個人設定不顯示目前 HTTP 環境無法使用的桌面通知開關",
    )
    check(
        'data-theme-option="light"' in profile_page.text
        and 'data-theme-option="dark"' in profile_page.text
        and "外觀偏好會自動儲存在個人設定，並同步到其他裝置" in profile_page.text
        and 'id="profile-theme-preference" type="hidden" name="theme_preference" value=""' in profile_page.text,
        "個人設定提供淺色與深色外觀切換，偏好存在個人設定以跨裝置同步",
    )
    check(TestClient(iam.app).get("/api/profile/theme").status_code == 401, "未登入不能讀取外觀偏好")
    theme_state = fresh_client.get("/api/profile/theme")
    check(
        theme_state.status_code == 200 and theme_state.json()["theme"] is None and theme_state.json()["csrf_token"],
        "尚未設定外觀偏好時回傳 null，讓前端把原本存在瀏覽器的選擇搬進個人設定",
    )
    theme_csrf = theme_state.json()["csrf_token"]
    check(
        fresh_client.post("/api/profile/theme", data={"csrf_token": "invalid", "theme": "light"}).status_code == 400
        and fresh_client.post("/api/profile/theme", data={"csrf_token": theme_csrf, "theme": "sepia"}).status_code == 400,
        "儲存外觀偏好會驗證 CSRF token，且只接受淺色或深色",
    )
    saved_theme = fresh_client.post("/api/profile/theme", data={"csrf_token": theme_csrf, "theme": "light"})
    with db() as conn:
        stored_theme = conn.execute("SELECT theme_preference FROM users WHERE username='e0001'").fetchone()
    check(
        saved_theme.status_code == 200
        and saved_theme.json()["theme"] == "light"
        and stored_theme["theme_preference"] == "light"
        and fresh_client.get("/api/profile/theme").json()["theme"] == "light",
        "外觀偏好寫入使用者資料，之後任何裝置讀取都拿到同一個設定",
    )
    png_bytes = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
    profile_update = fresh_client.post(
        "/profile",
        data={
            "csrf_token": profile_csrf,
            "display_name": "測試同仁",
            "avatar_data": "data:image/png;base64," + base64.b64encode(png_bytes).decode(),
        },
        follow_redirects=False,
    )
    check(profile_update.status_code == 303, f"個人設定可儲存顯示名稱與照片大頭照（HTTP {profile_update.status_code}）")
    with db() as conn:
        avatar_user = conn.execute("SELECT avatar_filename, theme_preference FROM users WHERE username='e0001'").fetchone()
    check(avatar_user["theme_preference"] == "light", "儲存個人設定表單時沒帶外觀欄位，會保留既有外觀偏好")
    avatar_response = fresh_client.get(f"/avatar/{avatar_user['avatar_filename']}")
    check(avatar_response.status_code == 200 and avatar_response.content == png_bytes, "照片大頭照只提供給目前登入使用者顯示")
    security_page = fresh_client.get("/security")
    check("修改密碼" in security_page.text and "登出所有裝置" in security_page.text and "最近登入紀錄" in security_page.text, "個人設定提供密碼與登入安全功能")
    check("中央平台" in security_page.text and "成功" in security_page.text, "最近登入紀錄顯示登入系統與結果")
    password_csrf = re.search(r'action="/change-password".*?name="csrf_token" value="([^"]+)"', security_page.text, re.S).group(1)
    wrong_current = fresh_client.post(
        "/change-password",
        data={"csrf_token": password_csrf, "current_password": "wrong", "new_password": "Changed456", "new_password_confirm": "Changed456"},
    )
    check(wrong_current.status_code == 400, "修改密碼會驗證目前密碼")
    changed_password = fresh_client.post(
        "/change-password",
        data={"csrf_token": password_csrf, "current_password": "Changed123", "new_password": "Changed456", "new_password_confirm": "Changed456"},
        follow_redirects=False,
    )
    check(changed_password.status_code == 200 and "密碼更新完成" in changed_password.text, "使用者可修改密碼")
    check(fresh_client.get("/portal", follow_redirects=False).headers["location"] == "/login", "修改密碼後撤銷原有登入狀態")

    def portal_sign_in(target_client):
        page = target_client.get("/login")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        return target_client.post(
            "/login",
            data={"portal_login": "1", "csrf_token": csrf, "username": "E0001", "password": "Changed456"},
            follow_redirects=False,
        )

    second_device = TestClient(iam.app)
    check(portal_sign_in(fresh_client).status_code == 303, "使用者可在裝置一登入")
    check(fresh_client.get("/portal", follow_redirects=False).status_code == 200, "裝置一登入後可進入系統總覽")
    check(portal_sign_in(second_device).status_code == 303, "同一帳號可在裝置二登入")
    check(
        fresh_client.get("/portal", follow_redirects=False).headers["location"] == "/login",
        "裝置二登入後，裝置一原本的登入狀態立即被撤銷（單一裝置登入）",
    )
    check(second_device.get("/portal", follow_redirects=False).status_code == 200, "裝置二的登入狀態仍然有效")
    security_page = second_device.get("/security")
    logout_all_csrf = re.search(r'action="/logout-all".*?name="csrf_token" value="([^"]+)"', security_page.text, re.S).group(1)
    logout_all = second_device.post("/logout-all", data={"csrf_token": logout_all_csrf}, follow_redirects=False)
    check(logout_all.status_code == 303 and logout_all.headers["location"] == "/login", "使用者可登出所有裝置")
    logout_all_cleared = " ".join(logout_all.headers.get_list("set-cookie"))
    check(
        all(f"{name}=" in logout_all_cleared for name in ("iam_session", "todo_session", "token_tracker_session", "rag_system_session", "assistant_session")),
        "登出所有裝置也會清掉各下游系統的 session cookie，不只中央平台自己的",
    )
    check(second_device.get("/portal", follow_redirects=False).headers["location"] == "/login", "登出所有裝置後，目前這個裝置的登入狀態也一併撤銷")

    admin_cli.create_user("locktest1", "鎖定測試", "LockTest!2026")

    def attempt_login(username, password):
        target_client = TestClient(iam.app)
        page = target_client.get("/login")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        return target_client.post(
            "/login",
            data={"portal_login": "1", "csrf_token": csrf, "username": username, "password": password},
            follow_redirects=False,
        )

    for attempt_index in range(LOGIN_LOCKOUT_MAX_ATTEMPTS):
        failed_attempt = attempt_login("locktest1", "wrong-password")
        check(failed_attempt.status_code == 401, "鎖定門檻內的登入失敗回傳一般的登入失敗訊息")
        expected_remaining = LOGIN_LOCKOUT_MAX_ATTEMPTS - attempt_index - 1
        check(
            f"還剩 {expected_remaining} 次嘗試機會" in failed_attempt.text,
            f"登入失敗訊息正確顯示剩餘次數（第 {attempt_index + 1} 次失敗後應顯示還剩 {expected_remaining} 次）",
        )
    blocked_with_correct_password = attempt_login("locktest1", "LockTest!2026")
    check(blocked_with_correct_password.status_code == 429, "累積失敗次數達到門檻後，即使密碼正確也會被擋下")
    check("登入嘗試過多" in blocked_with_correct_password.text, "鎖定訊息清楚說明是嘗試次數過多")
    other_user_unaffected = attempt_login("e0001", "Changed456")
    check(other_user_unaffected.status_code == 303, "鎖定只影響被攻擊的帳號，不影響其他帳號登入")

    admin_cli.grant("admin1", "central-iam", "iam:super_admin")
    admin_cli.create_user("auditor1", "稽核人員", "AuditorPass!2026")
    admin_cli.grant("auditor1", "central-iam", "iam:admin")

    def sign_in(target_client, username, password):
        page = target_client.get("/login")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        return target_client.post(
            "/login",
            data={"portal_login": "1", "csrf_token": csrf, "username": username, "password": password},
            follow_redirects=False,
        )

    unauth_client = TestClient(iam.app)
    check(unauth_client.get("/admin/users", follow_redirects=False).status_code == 303, "未登入使用者存取帳號管理會被導向登入頁")

    plain_client = TestClient(iam.app)
    check(sign_in(plain_client, "user1", "CorrectHorse!2026").status_code == 303, "一般使用者可登入")
    plain_portal = plain_client.get("/portal")
    check("系統管理" not in plain_portal.text, "一般使用者看不到系統管理入口")
    check(
        "AI 會議整理系統" in plain_portal.text
        and "CRM" not in plain_portal.text
        and "需求提報系統" not in plain_portal.text
        and "RAG 知識檢索子系統" not in plain_portal.text
        and "尚未取得權限" not in plain_portal.text,
        "系統總覽只顯示使用者已獲授權的子系統",
    )

    admin_cli.create_user("rag_viewer1", "RAG 瀏覽測試帳號", "RagViewer!2026")
    admin_cli.grant("rag_viewer1", "rag-system", "rag:user")
    rag_viewer_client = TestClient(iam.app)
    check(sign_in(rag_viewer_client, "rag_viewer1", "RagViewer!2026").status_code == 303, "具備 rag:user 角色的帳號可登入")
    rag_viewer_portal = rag_viewer_client.get("/portal")
    check(
        "RAG 知識檢索子系統" in rag_viewer_portal.text and "AI 會議整理系統" not in rag_viewer_portal.text,
        "具備 rag:user 角色時系統總覽顯示 RAG 卡片，且不會顯示未獲授權的其他系統",
    )
    crm_authorize_params = {
        **authorize_params,
        "client_id": "crm",
        "redirect_uri": "http://127.0.0.1:5173/api/v1/auth/sso/callback",
    }
    crm_access_denied = plain_client.get("/authorize", params=crm_authorize_params, follow_redirects=False)
    check(
        crm_access_denied.status_code == 403
        and "權限不足" in crm_access_denied.text
        and "CRM" in crm_access_denied.text,
        "沒有 CRM 權限的使用者直接輸入網址也會被中央 IAM 擋下",
    )
    from iam.config import SUPPORT_CONTACTS
    check(
        "請洽系統管理員協助開通" in crm_access_denied.text
        and all(c["name"] in crm_access_denied.text and f"分機 {c['extension']}" in crm_access_denied.text for c in SUPPORT_CONTACTS),
        "權限不足頁面列出 SOS 聯絡窗口（姓名與分機），一般系統仍說「請洽系統管理員協助開通」",
    )
    crm_login_denied = plain_client.post(
        "/login",
        data={**crm_authorize_params, "username": "user1", "password": "CorrectHorse!2026"},
        follow_redirects=False,
    )
    check(
        crm_login_denied.status_code == 403
        and "權限不足" in crm_login_denied.text
        and "CRM" in crm_login_denied.text,
        "從 CRM 網址開始登入的未授權使用者不會獲得 OAuth 授權碼",
    )
    plain_progress = plain_client.get("/progress", follow_redirects=False)
    check(
        plain_progress.status_code == 303 and plain_progress.headers["location"].endswith(":8009/login"),
        "一般使用者點施工進度會導向管理部 TODO 的登入入口（由該系統依 TODO 角色決定能不能進去）",
    )
    check(
        plain_client.get("/admin/progress", follow_redirects=False).headers["location"].endswith(":8009/login"),
        "舊的施工進度後台網址（書籤）也導向管理部 TODO，不再有第二個管理入口",
    )
    check(plain_client.get("/admin/users").status_code == 403, "一般使用者無法檢視帳號管理頁面")
    check(plain_client.get("/admin/audit").status_code == 403, "一般使用者無法檢視稽核紀錄")
    check(plain_client.get("/admin/queue").status_code == 403, "一般使用者無法檢視 API 排隊狀態頁面")
    check(
        plain_client.post("/admin/users/new", data={"csrf_token": "x", "username": "hack1", "display_name": "x", "password": "whatever123"}).status_code == 403,
        "一般使用者無法建立新帳號",
    )

    auditor_client = TestClient(iam.app)
    check(sign_in(auditor_client, "auditor1", "AuditorPass!2026").status_code == 303, "稽核角色帳號可登入")
    check(auditor_client.get("/admin/audit").status_code == 200, "稽核角色可以查看稽核紀錄")
    check(auditor_client.get("/admin/users").status_code == 403, "稽核角色沒有帳號管理權限，無法檢視帳號清單")
    auditor_progress = auditor_client.get("/progress", follow_redirects=False)
    check(
        auditor_progress.status_code == 303 and auditor_progress.headers["location"].endswith(":8009/login"),
        "有 IAM 管理權限的人點施工進度也導向管理部 TODO（編輯權限看的是 TODO:admin，不是 IAM 管理者）",
    )
    check(
        "施工進度管理" not in auditor_client.get("/admin").text,
        "系統管理選單不再顯示重複的施工進度管理入口",
    )

    super_client = TestClient(iam.app)
    check(sign_in(super_client, "admin1", "AdminHorse!2026").status_code == 303, "最高級管理者帳號可登入")
    check("系統管理" in super_client.get("/portal").text, "擁有管理角色的使用者在系統總覽看得到系統管理入口")
    users_page = super_client.get("/admin/users")
    check(users_page.status_code == 200 and "admin1" in users_page.text, "最高級管理者可檢視帳號清單")
    check(
        'href="/admin/users/bulk-system-permissions"' in users_page.text,
        "帳號管理頁提供批次管理系統權限入口",
    )
    check(
        'href="/admin/users/grant-calendar-access"' not in users_page.text,
        "帳號管理頁不再顯示重複的開通行事曆權限入口",
    )
    legacy_calendar_access = super_client.get("/admin/users/grant-calendar-access", follow_redirects=False)
    check(
        legacy_calendar_access.status_code == 303
        and legacy_calendar_access.headers["location"] == "/admin/users/bulk-system-permissions",
        "舊行事曆權限網址不再提供獨立功能，會導向統一批次管理頁",
    )

    bulk_page = super_client.get("/admin/users/bulk-system-permissions")
    bulk_preview_csrf = re.search(r'name="csrf_token" value="([^"]+)"', bulk_page.text).group(1)
    bulk_markers = (
        'data-user-role="meeting:user"',
        'data-user-role="crm:user"',
        'data-user-role="calendar:user"',
    )
    missing_bulk_markers = [marker for marker in bulk_markers if marker not in bulk_page.text]
    check(
        bulk_page.status_code == 200
        and not missing_bulk_markers
        and 'data-user-role="iam:user"' not in bulk_page.text,
        "批次權限頁會動態列出已註冊子系統與行事曆，不開放中央管理權限"
        f"（status={bulk_page.status_code}, missing={missing_bulk_markers}）",
    )
    check(
        'class="bulk-select"' in bulk_page.text and "appearance:none" in bulk_page.text,
        "批次權限頁使用符合管理介面的自訂下拉選單樣式",
    )
    bulk_preview = super_client.post(
        "/admin/users/bulk-system-permissions/preview",
        data={
            "csrf_token": bulk_preview_csrf,
            "client_id": "crm",
            "role": "crm:user",
            "action": "grant",
            "department": "",
        },
    )
    check(
        bulk_preview.status_code == 200 and "確認批次權限異動" in bulk_preview.text,
        "批次權限異動會先顯示實際受影響人員預覽",
    )
    bulk_confirm_csrf = re.search(r'name="csrf_token" value="([^"]+)"', bulk_preview.text).group(1)
    bulk_confirm = super_client.post(
        "/admin/users/bulk-system-permissions/confirm",
        data={
            "csrf_token": bulk_confirm_csrf,
            "client_id": "crm",
            "role": "crm:user",
            "action": "grant",
            "department": "",
        },
    )
    with db() as conn:
        missing_crm_access = conn.execute(
            """
            SELECT COUNT(*) AS total FROM users
            WHERE active=1 AND deleted_at IS NULL
              AND NOT EXISTS (
                SELECT 1 FROM user_roles
                WHERE user_roles.user_id=users.id
                  AND user_roles.client_id='crm' AND user_roles.role='crm:user'
              )
            """
        ).fetchone()["total"]
    check(
        bulk_confirm.status_code == 200 and missing_crm_access == 0,
        "批次管理可一次為所有啟用帳號補齊指定系統權限",
    )
    revoke_page = super_client.get("/admin/users/bulk-system-permissions")
    revoke_preview_csrf = re.search(r'name="csrf_token" value="([^"]+)"', revoke_page.text).group(1)
    revoke_preview = super_client.post(
        "/admin/users/bulk-system-permissions/preview",
        data={
            "csrf_token": revoke_preview_csrf,
            "client_id": "crm",
            "role": "crm:user",
            "action": "revoke",
            "department": "測試部",
        },
    )
    revoke_confirm_csrf = re.search(r'name="csrf_token" value="([^"]+)"', revoke_preview.text).group(1)
    revoke_confirm = super_client.post(
        "/admin/users/bulk-system-permissions/confirm",
        data={
            "csrf_token": revoke_confirm_csrf,
            "client_id": "crm",
            "role": "crm:user",
            "action": "revoke",
            "department": "測試部",
        },
    )
    with db() as conn:
        revoked_user = conn.execute("SELECT id FROM users WHERE username='user1'").fetchone()
        revoked_role_count = conn.execute(
            "SELECT COUNT(*) AS total FROM user_roles WHERE user_id=? AND client_id='crm' AND role='crm:user'",
            (revoked_user["id"],),
        ).fetchone()["total"]
        revoked_session_count = conn.execute(
            "SELECT COUNT(*) AS total FROM sessions WHERE user_id=?", (revoked_user["id"],)
        ).fetchone()["total"]
    check(
        revoke_confirm.status_code == 200 and revoked_role_count == 0 and revoked_session_count == 0,
        "批次收回可依部門限定影響範圍，並撤銷受影響帳號的現有中央登入狀態",
    )

    original_admin_queue_gateway_config = (
        iam_gateway_client.GATEWAY_QUEUE_URL,
        iam_gateway_client.GATEWAY_QUEUE_READ_API_KEY,
        urllib.request.urlopen,
    )
    original_gateway_summary_cache = dict(iam_gateway_client._GATEWAY_SUMMARY_CACHE)

    def fake_admin_queue_urlopen(request_obj, timeout):
        return FakeGatewayResponse(b'{"queued": 3, "running": 2, "total": 5}')

    try:
        iam_gateway_client._GATEWAY_SUMMARY_CACHE["fetched_at"] = 0.0
        unavailable_queue_page = super_client.get("/admin/queue")
        check(
            unavailable_queue_page.status_code == 200 and "暫時無法取得" in unavailable_queue_page.text,
            "未設定 GATEWAY_QUEUE_URL 時，API 排隊狀態頁面顯示無法取得而不是報錯",
        )

        iam_gateway_client.GATEWAY_QUEUE_URL = "http://gateway.test"
        iam_gateway_client.GATEWAY_QUEUE_READ_API_KEY = "test-queue-read-key"
        urllib.request.urlopen = fake_admin_queue_urlopen
        iam_gateway_client._GATEWAY_SUMMARY_CACHE["fetched_at"] = 0.0
        available_queue_page = super_client.get("/admin/queue")
        check(
            available_queue_page.status_code == 200
            and "<td>3</td><td>2</td><td>5</td>" in available_queue_page.text,
            "設定 GATEWAY_QUEUE_URL／GATEWAY_QUEUE_READ_API_KEY 後，API 排隊狀態頁面顯示即時等待中／執行中／總數",
        )
        check("王小明" in available_queue_page.text, "管理者排隊狀態頁也以正式姓名顯示案件擁有者")
    finally:
        (
            iam_gateway_client.GATEWAY_QUEUE_URL,
            iam_gateway_client.GATEWAY_QUEUE_READ_API_KEY,
            urllib.request.urlopen,
        ) = original_admin_queue_gateway_config
        iam_gateway_client._GATEWAY_SUMMARY_CACHE.clear()
        iam_gateway_client._GATEWAY_SUMMARY_CACHE.update(original_gateway_summary_cache)

    new_user_page = super_client.get("/admin/users/new")
    create_csrf = re.search(r'name="csrf_token" value="([^"]+)"', new_user_page.text).group(1)
    created = super_client.post(
        "/admin/users/new",
        data={"csrf_token": create_csrf, "username": "newhire1", "display_name": "新進同仁", "password": "NewHire!2026"},
        follow_redirects=False,
    )
    check(created.status_code == 303 and created.headers["location"].endswith("/roles"), "最高級管理者可以直接建立新帳號並導向指派權限頁面")
    with db() as conn:
        newhire = conn.execute("SELECT * FROM users WHERE username='newhire1'").fetchone()
    check(newhire is not None and newhire["active"] == 1, "新帳號預設為啟用狀態")

    # 忘記密碼審核頁：管理者在同一畫面看得到申請資訊、管理日誌欄位與
    # 即將交付的公司郵件預覽；真正核發後才把一次性連結帶進郵件稿。
    with db() as conn:
        conn.execute(
            "UPDATE users SET password_reset_requested_at=? WHERE id=?",
            (int(time.time()), newhire["id"]),
        )
    reset_review_page = super_client.get(f"/admin/users/{newhire['id']}/reset-password")
    check(
        reset_review_page.status_code == 200
        and "忘記密碼申請審核" in reset_review_page.text
        and "電子郵件預覽" in reset_review_page.text
        and "【示範AI工具間】密碼重設通知" in reset_review_page.text
        and 'name="verification_note"' in reset_review_page.text
        and "核發重設連結" in reset_review_page.text,
        "忘記密碼審核頁同時顯示郵件預覽與必填審核紀錄",
    )
    reset_review_csrf = re.search(r'name="csrf_token" value="([^"]+)"', reset_review_page.text).group(1)
    missing_review_note = super_client.post(
        f"/admin/users/{newhire['id']}/reset-password",
        data={"csrf_token": reset_review_csrf, "verification_note": ""},
    )
    check(missing_review_note.status_code == 400 and "請填寫身分確認方式" in missing_review_note.text, "後端仍強制要求審核文字")
    reset_review_page = super_client.get(f"/admin/users/{newhire['id']}/reset-password")
    reset_review_csrf = re.search(r'name="csrf_token" value="([^"]+)"', reset_review_page.text).group(1)
    verification_note = "致電本人，核對員工編號、所屬部門與分機後確認身分"
    reset_mail_ready = super_client.post(
        f"/admin/users/{newhire['id']}/reset-password",
        data={"csrf_token": reset_review_csrf, "verification_note": verification_note},
    )
    check(
        reset_mail_ready.status_code == 200
        and "審核完成，重設連結已核發" in reset_mail_ready.text
        and "安全交付稿" in reset_mail_ready.text
        and verification_note in reset_mail_ready.text
        and "/reset-password?token=" in reset_mail_ready.text,
        "核發後顯示含一次性連結與審核紀錄的完整郵件稿",
    )
    check(
        "完成，返回帳號管理" in reset_mail_ready.text
        and 'id="send-reset-email"' not in reset_mail_ready.text
        and "目前無法由系統寄信" in reset_mail_ready.text
        and "mail-toolbar" not in reset_mail_ready.text,
        "無寄信條件時保留安全交付稿，不顯示會誤導管理者的寄信按鈕",
    )
    with db() as conn:
        reset_audit = conn.execute(
            "SELECT detail FROM audit_logs WHERE event='admin_issue_password_reset' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        reset_request_cleared = conn.execute(
            "SELECT password_reset_requested_at FROM users WHERE id=?", (newhire["id"],)
        ).fetchone()
    check(
        reset_audit is not None and verification_note in reset_audit["detail"]
        and reset_request_cleared["password_reset_requested_at"] is None,
        "核發時保留管理日誌並清除已處理的忘記密碼申請",
    )

    roles_page = super_client.get(f"/admin/users/{newhire['id']}/roles")
    check(
        "行事曆使用者" in roles_page.text and "calendar:user" in roles_page.text,
        "新建帳號預設取得行事曆使用權限",
    )
    check(
        all(
            f'<option value="{client_id}">{label}</option>' in roles_page.text
            for client_id, label in (
                ("central-iam", "中央平台管理"),
                ("meeting-system", "會議系統"),
                ("pii-system", "去識別化系統"),
                ("crm", "CRM"),
                ("edutrack", "EduTrack 教育訓練時數管理系統"),
                ("internal-request-portal", "需求提報系統"),
                ("rag-system", "RAG 知識檢索子系統"),
                ("calendar", "行事曆"),
            )
        ),
        "指派權限頁面的系統選單包含中央平台、會議、去識別化、CRM、EduTrack、需求提報、RAG 知識檢索與行事曆",
    )
    check(
        'data-role="calendar:admin"' in roles_page.text
        and '<span>管理者</span>' in roles_page.text
        and "可發布給任何部門或公司全部人" in roles_page.text,
        "指派權限頁面提供清楚的行事曆管理者選項與說明",
    )
    check(
        all(
            marker in roles_page.text
            for marker in (
                'data-client-picker="central-iam"',
                'data-role="" data-role-label="使用者" data-automatic="true"',
                'data-role="iam:admin"',
                'data-client-picker="meeting-system"',
                'data-role="meeting:user"',
                'data-role="meeting:admin"',
                'data-client-picker="pii-system"',
                'data-role="pii:user"',
                'data-role="pii:admin"',
                'data-client-picker="crm"',
                'data-role="crm:user"',
                'data-role="crm:admin"',
                'data-client-picker="edutrack"',
                'data-role="edutrack:user"',
                'data-role="edutrack:admin"',
                'data-client-picker="internal-request-portal"',
                'data-role="request:user"',
                'data-role="request:admin"',
                'data-client-picker="rag-system"',
                'data-role="rag:user"',
                'data-role="rag:admin"',
                'data-client-picker="calendar"',
                'data-role="calendar:user"',
            )
        ),
        "各系統都有符合各自權限的使用者與管理者角色卡片",
    )
    add_role_csrf = re.search(r'action="/admin/users/[^"]+/roles/add".*?name="csrf_token" value="([^"]+)"', roles_page.text, re.S).group(1)
    grant_response = super_client.post(
        f"/admin/users/{newhire['id']}/roles/add",
        data={"csrf_token": add_role_csrf, "client_id": "meeting-system", "role": "meeting:user"},
        follow_redirects=False,
    )
    check(grant_response.status_code == 303, "最高級管理者可以指派其他系統的權限")
    with db() as conn:
        granted = conn.execute(
            "SELECT role FROM user_roles WHERE user_id=? AND client_id='meeting-system'", (newhire["id"],)
        ).fetchall()
    check([r["role"] for r in granted] == ["meeting:user"], "指派的權限正確寫入資料庫")

    invalid_calendar_grant = super_client.post(
        f"/admin/users/{newhire['id']}/roles/add",
        data={"csrf_token": add_role_csrf, "client_id": "calendar", "role": "meeting:admin"},
        follow_redirects=False,
    )
    check(invalid_calendar_grant.status_code == 400, "後端會阻擋與所選系統不相符的角色")

    calendar_grant_response = super_client.post(
        f"/admin/users/{newhire['id']}/roles/add",
        data={"csrf_token": add_role_csrf, "client_id": "calendar", "role": "calendar:admin"},
        follow_redirects=False,
    )
    check(calendar_grant_response.status_code == 303, "可從獨立的行事曆分類指派管理者權限")
    with db() as conn:
        calendar_grant = conn.execute(
            "SELECT role FROM user_roles WHERE user_id=? AND client_id='central-iam' AND role='calendar:admin'",
            (newhire["id"],),
        ).fetchone()
    check(calendar_grant is not None, "行事曆介面分類會正確對應至既有的中央平台角色資料")

    newhire_client = TestClient(iam.app)
    check(sign_in(newhire_client, "newhire1", "NewHire!2026").status_code == 303, "被指派權限的新帳號可以登入")

    roles_page = super_client.get(f"/admin/users/{newhire['id']}/roles")
    remove_role_csrf = re.search(r'action="/admin/users/[^"]+/roles/remove".*?name="csrf_token" value="([^"]+)"', roles_page.text, re.S).group(1)
    remove_response = super_client.post(
        f"/admin/users/{newhire['id']}/roles/remove",
        data={"csrf_token": remove_role_csrf, "client_id": "meeting-system", "role": "meeting:user"},
        follow_redirects=False,
    )
    check(remove_response.status_code == 303, "最高級管理者可以移除已指派的權限")
    check(newhire_client.get("/portal", follow_redirects=False).headers["location"] == "/login", "移除權限後會撤銷該帳號現有登入狀態")

    with db() as conn:
        admin1_row = conn.execute("SELECT id FROM users WHERE username='admin1'").fetchone()
    toggle_csrf = re.search(r'name="csrf_token" value="([^"]+)"', super_client.get("/admin/users").text).group(1)
    self_disable = super_client.post(f"/admin/users/{admin1_row['id']}/toggle-active", data={"csrf_token": toggle_csrf})
    check(self_disable.status_code == 400, "最高級管理者不能停用自己的帳號")

    roles_page_self = super_client.get(f"/admin/users/{admin1_row['id']}/roles")
    remove_self_csrf = re.search(r'action="/admin/users/[^"]+/roles/remove".*?name="csrf_token" value="([^"]+)"', roles_page_self.text, re.S).group(1)
    self_remove = super_client.post(
        f"/admin/users/{admin1_row['id']}/roles/remove",
        data={"csrf_token": remove_self_csrf, "client_id": "central-iam", "role": "iam:super_admin"},
    )
    check(self_remove.status_code == 400, "最高級管理者不能移除自己的最高級管理者權限")

    disable_response = super_client.post(
        f"/admin/users/{newhire['id']}/toggle-active", data={"csrf_token": toggle_csrf}, follow_redirects=False
    )
    check(disable_response.status_code == 303, "最高級管理者可以停用其他帳號")
    disabled_login = TestClient(iam.app)
    blocked = sign_in(disabled_login, "newhire1", "NewHire!2026")
    check(blocked.status_code == 403 and "帳號已停用" in blocked.text, "停用後的帳號無法登入，並顯示明確的停用提示而非帳號密碼錯誤")

    default_logout = fresh_client.get("/logout", follow_redirects=False)
    check(
        default_logout.status_code == 303 and default_logout.headers["location"] == "/login",
        "中央登出未指定回跳位置時會前往登入入口",
    )

    bad = client.post(
        "/login",
        data={**authorize_params, "username": "user1", "password": "wrong"},
        follow_redirects=False,
    )
    check(bad.status_code == 401, "錯誤密碼遭拒絕")

    logged_in = client.post(
        "/login",
        data={**authorize_params, "username": "user1", "password": "CorrectHorse!2026"},
        follow_redirects=False,
    )
    check(logged_in.status_code == 303, "正確帳密完成登入")
    check(logged_in.cookies.get("iam_session") is not None, "中央 Session 使用獨立 HttpOnly Cookie")
    location = logged_in.headers["location"]
    query = parse_qs(urlparse(location).query)
    check(query["state"][0] == "state-123" and query.get("code"), "授權結果保留 state 並簽發授權碼")
    code = query["code"][0]

    token = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": "meeting-system",
            "client_secret": "test-client-secret",
            "redirect_uri": "http://127.0.0.1:8001/auth/callback",
            "code": code,
            "code_verifier": verifier,
        },
    )
    check(token.status_code == 200, "正確 Client 與 PKCE 可交換 Token")
    access_token = token.json()["access_token"]
    userinfo = client.get("/userinfo", headers={"Authorization": f"Bearer {access_token}"})
    check(userinfo.status_code == 200, "有效 Token 可取得 UserInfo")
    check(userinfo.json()["roles"] == ["meeting:user"], "一般使用者只取得 meeting:user")
    check(userinfo.json()["legal_name"] == "陳小華", "OAuth UserInfo 同時提供正式姓名給子系統顯示")
    check(userinfo.json()["department"] == "測試部", "OAuth UserInfo 提供人員部門給子系統同步")
    check(userinfo.json()["job_title"] == "測試專員", "OAuth UserInfo 提供人員職稱給子系統同步")

    reused = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": "meeting-system",
            "client_secret": "test-client-secret",
            "redirect_uri": "http://127.0.0.1:8001/auth/callback",
            "code": code,
            "code_verifier": verifier,
        },
    )
    check(reused.status_code == 400, "授權碼不可重複使用")

    wrong_redirect = client.get(
        "/authorize",
        params={**authorize_params, "redirect_uri": "http://attacker.invalid/callback"},
    )
    check(wrong_redirect.status_code == 400, "未註冊 Redirect URI 遭拒絕")
    invalid_logout = client.get(
        "/logout",
        params={"post_logout_redirect_uri": "https://attacker.invalid/"},
        follow_redirects=False,
    )
    check(invalid_logout.status_code == 400, "中央登出拒絕未註冊來源的回跳網址")
    valid_logout = client.get(
        "/logout",
        params={"post_logout_redirect_uri": "http://127.0.0.1:8001/logged-out"},
        follow_redirects=False,
    )
    check(valid_logout.status_code == 303, "中央登出允許已註冊應用來源")
    check(
        valid_logout.headers["location"] == "http://127.0.0.1:8001/logged-out",
        "中央登出回到會議系統完成頁",
    )
    logout_cookies = valid_logout.headers.get_list("set-cookie")
    # 預期清單不是在這裡重寫一份，而是直接讀每個下游系統 session_auth.py 裡實際使用的 cookie 名稱：
    # 之後哪個系統新增或改名 cookie 卻忘了加進中央登出的清單，這裡就會失敗（見 iam.config.LOGOUT_COOKIE_NAMES）。
    from iam.config import LOGOUT_COOKIE_NAMES

    downstream_cookie_names = set()
    for session_auth_file in sorted([*ROOT.glob("*/backend/session_auth.py"), *ROOT.glob("*/app/session_auth.py")]):
        for name in re.findall(r'^(?:SESSION_COOKIE_NAME|OAUTH_STATE_COOKIE_NAME)\s*=\s*"([^"]+)"', session_auth_file.read_text(encoding="utf-8"), re.M):
            downstream_cookie_names.add(name)
    check(
        {"todo_session", "token_tracker_session", "rag_system_session", "assistant_session"} <= downstream_cookie_names,
        "能從各下游系統的 session_auth.py 讀到它們實際使用的 cookie 名稱",
    )
    for cookie_name in sorted({
        "iam_session",
        "meeting_session",
        "meeting_oauth_state",
        "pii_session",
        "pii_sso_tx",
        "edutrack_session",
        "edutrack_oauth_state",
        "request_portal_session",
        "request_portal_oauth_state",
        *downstream_cookie_names,
    }):
        check(
            any(
                cookie.startswith(f"{cookie_name}=") and "Max-Age=0" in cookie
                for cookie in logout_cookies
            ),
            f"中央登出會清除 {cookie_name}",
        )
        check(cookie_name in LOGOUT_COOKIE_NAMES, f"{cookie_name} 在共用的登出 cookie 清單裡（登出所有裝置、改密碼也用同一份）")
    iam.close_db_pool()
    teardown_iam_test_schema(database_url)
    temp.cleanup()


def test_user_assertion_issue_and_verify():
    """Phase 4 §五 5.4：POST /api/user-assertion（核發）跟POST
    /api/verify-user-assertion（驗證）——重用既有session_marker機制判斷
    使用者目前central這邊的登入是否還有效、重用既有sign_jwt/decode_jwt/
    authenticate_api_client，這兩支新路由本身只是把這些既有元件接起來，不是
    全新的密碼學/信任設計。這個測試在test_iam_flow()之後執行，複用同一個
    app/iam.db模組（已經在這個process裡import過），所以跟test_queue_
    registration()一樣直接覆寫DB_SCHEMA模組屬性，不能只靠設環境變數
    （import只會在第一次真正執行模組層級程式碼時讀一次環境變數）。"""
    database_url = setup_iam_test_schema()
    sys.path.insert(0, str(IAM_DIR))
    import app as iam
    import admin_cli
    import iam.db as iam_db_module
    import iam.security as iam_security
    from iam.db import db

    iam.close_db_pool()
    iam_db_module.DB_SCHEMA = TEST_SCHEMA
    os.environ["DATABASE_URL"] = database_url

    admin_cli.create_client("meeting-system", "Meeting", "test-client-secret", ["http://127.0.0.1:8001/auth/callback"])
    admin_cli.create_client("rag-system", "RAG 知識檢索子系統", "test-rag-system-secret", ["http://127.0.0.1:8005/auth/callback"])
    admin_cli.create_user("user1", "一般使用者", "CorrectHorse!2026")
    admin_cli.grant("user1", "rag-system", "rag:user")

    with db() as conn:
        user_row = conn.execute("SELECT id FROM users WHERE username=?", ("user1",)).fetchone()
    user_id = str(user_row["id"])

    now = int(time.time())
    valid_marker = "test-session-marker-abc"
    with db() as conn:
        conn.execute(
            "INSERT INTO sessions(token_hash, user_id, expires_at, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?)",
            (valid_marker, user_id, now + 3600, now, now),
        )

    client = TestClient(iam.app)

    # (a) 核發：client_id/secret 驗證、session_marker 必須對得上目前唯一
    # 有效登入才核發（覆蓋已登出／被踢除／過期／帳號不存在幾種情況）。
    issue_body = {
        "client_id": "meeting-system", "client_secret": "test-client-secret",
        "user_id": user_id, "session_marker": valid_marker, "audience": "rag-system",
    }
    issued = client.post("/api/user-assertion", data=issue_body)
    check(issued.status_code == 200, f"合法核發請求成功：{issued.text}")
    assertion = issued.json()["assertion"]

    wrong_secret = client.post("/api/user-assertion", data={**issue_body, "client_secret": "wrong"})
    check(wrong_secret.status_code == 401, "client_secret 錯誤時核發被拒絕")

    wrong_marker = client.post("/api/user-assertion", data={**issue_body, "session_marker": "not-the-real-marker"})
    check(wrong_marker.status_code == 401, "session_marker 跟目前有效登入對不上時核發被拒絕（涵蓋已登出/被踢除/過期的情境）")

    unknown_audience = client.post("/api/user-assertion", data={**issue_body, "audience": "no-such-system"})
    check(unknown_audience.status_code == 400, "audience 不是已註冊的 client 時核發被拒絕")

    # (b) 驗證：aud 必須等於呼叫驗證端自己的 client_id，回傳的 roles 是
    # audience 系統(rag-system)自己核發的角色，不是呼叫端(meeting-system)
    # 自己的角色。
    verify_body = {"client_id": "rag-system", "client_secret": "test-rag-system-secret", "assertion": assertion}
    verified = client.post("/api/verify-user-assertion", data=verify_body)
    check(verified.status_code == 200, f"合法 assertion 驗證成功：{verified.text}")
    payload = verified.json()
    check(
        payload["sub"] == user_id and payload["azp"] == "meeting-system" and payload["roles"] == ["rag:user"],
        "驗證回傳的 sub/azp/roles 正確",
    )

    wrong_verifier = client.post("/api/verify-user-assertion", data={
        "client_id": "meeting-system", "client_secret": "test-client-secret", "assertion": assertion,
    })
    check(wrong_verifier.status_code == 401, "aud 跟驗證呼叫端的 client_id 不符時驗證被拒絕（不能冒用核發給別的系統的 assertion）")

    wrong_verifier_secret = client.post("/api/verify-user-assertion", data={
        "client_id": "rag-system", "client_secret": "wrong-secret", "assertion": assertion,
    })
    check(wrong_verifier_secret.status_code == 401, "驗證端用錯的 client_secret 時一樣 401，不能繞過 authenticate_api_client")

    # (c) 過期 assertion：直接竄改 payload 的 exp 重新簽一張來模擬，不用真的
    # 等 IAM_USER_ASSERTION_TTL_SECONDS 那麼久。
    expired_payload = iam_security.decode_jwt(assertion)
    expired_assertion = iam_security.sign_jwt({**expired_payload, "exp": now - 10})
    expired_result = client.post("/api/verify-user-assertion", data={
        "client_id": "rag-system", "client_secret": "test-rag-system-secret", "assertion": expired_assertion,
    })
    check(expired_result.status_code == 401, "過期的 assertion 驗證被拒絕")

    iam.close_db_pool()
    teardown_iam_test_schema(database_url)


def test_admin_only_client():
    """資料庫總覽（IAM_ADMIN_ONLY_CLIENTS）沒有自己的角色：只有中央平台管理者
    （iam:admin／iam:super_admin）進得去，/portal 才看得到卡片；token 與
    /userinfo 另外帶 iam_roles，其他系統完全拿不到這個欄位。"""
    database_url = setup_iam_test_schema()
    os.environ["DATABASE_URL"] = database_url  # 單獨執行時，app 第一次 import 就要讀得到
    sys.path.insert(0, str(IAM_DIR))
    import app as iam
    import admin_cli
    import iam.db as iam_db_module
    import iam.security as iam_security

    iam.close_db_pool()
    iam_db_module.DB_SCHEMA = TEST_SCHEMA
    os.environ["DATABASE_URL"] = database_url

    iam_db_module.init_db()  # 中央平台自己的 client（central-iam），iam:admin 這類角色掛在它底下
    redirects = {
        "db-overview": "http://127.0.0.1:8007/auth/callback",
        "meeting-system": "http://127.0.0.1:8001/auth/callback",
    }
    secrets_by_client = {"db-overview": "test-db-overview-secret", "meeting-system": "test-client-secret"}
    admin_cli.create_client("db-overview", "資料庫總覽", secrets_by_client["db-overview"], [redirects["db-overview"]])
    admin_cli.create_client("meeting-system", "Meeting", secrets_by_client["meeting-system"], [redirects["meeting-system"]])
    for username, display in (("boss", "最高管理者"), ("auditor", "稽核管理者"), ("staff", "一般員工"), ("meeter", "會議使用者")):
        admin_cli.create_user(username, display, "CorrectHorse!2026")
    admin_cli.grant("boss", "central-iam", "iam:super_admin")
    admin_cli.grant("auditor", "central-iam", "iam:admin")
    admin_cli.grant("meeter", "meeting-system", "meeting:user")
    # 就算有人手動替資料庫總覽授予「角色」，也不會因此取得權限（這個系統不看自己的角色）。
    admin_cli.grant("staff", "db-overview", "db-overview:admin")

    verifier = "v" * 64
    challenge = iam_security.b64url(hashlib.sha256(verifier.encode()).digest())

    def oauth_login(username, client_id):
        target = TestClient(iam.app)
        params = {
            "client_id": client_id, "redirect_uri": redirects[client_id], "state": "state-1",
            "code_challenge": challenge, "code_challenge_method": "S256", "response_type": "code",
            "scope": "openid profile roles", "nonce": "nonce-1",
        }
        response = target.post(
            "/login", data={**params, "username": username, "password": "CorrectHorse!2026"}, follow_redirects=False
        )
        return target, params, response

    def userinfo_for(client_id, response):
        code = parse_qs(urlparse(response.headers["location"]).query)["code"][0]
        token = TestClient(iam.app).post("/oauth/token", data={
            "grant_type": "authorization_code", "client_id": client_id, "client_secret": secrets_by_client[client_id],
            "redirect_uri": redirects[client_id], "code": code, "code_verifier": verifier,
        })
        check(token.status_code == 200, f"{client_id} 的授權碼可以換 Token")
        info = TestClient(iam.app).get("/userinfo", headers={"Authorization": f"Bearer {token.json()['access_token']}"})
        check(info.status_code == 200, f"{client_id} 的 Token 可以取得 UserInfo")
        return info.json(), iam_security.decode_jwt(token.json()["access_token"])

    boss_client, boss_params, boss_login = oauth_login("boss", "db-overview")
    check(boss_login.status_code == 303 and "code=" in boss_login.headers["location"], "最高管理者可以登入資料庫總覽")
    boss_info, boss_claims = userinfo_for("db-overview", boss_login)
    check(boss_info["iam_roles"] == ["iam:super_admin"], "資料庫總覽的 UserInfo 帶中央平台角色（最高管理者）")
    check(boss_claims["iam_roles"] == ["iam:super_admin"], "資料庫總覽的 access token 帶中央平台角色")
    check(boss_info["roles"] == [], "資料庫總覽沒有自己的角色，roles 是空的")

    _, _, auditor_login = oauth_login("auditor", "db-overview")
    check(auditor_login.status_code == 303 and "code=" in auditor_login.headers["location"], "稽核管理者（iam:admin）可以登入資料庫總覽")
    auditor_info, _ = userinfo_for("db-overview", auditor_login)
    check(auditor_info["iam_roles"] == ["iam:admin"], "稽核管理者的 UserInfo 帶 iam:admin")

    from iam.config import SUPPORT_CONTACTS
    for username, label in (("staff", "一般使用者（即使被手動授予資料庫總覽角色）"), ("meeter", "有其他系統權限的使用者")):
        _, _, denied = oauth_login(username, "db-overview")
        check(denied.status_code == 403 and "權限不足" in denied.text, f"{label}不能進資料庫總覽")
        check("code=" not in denied.headers.get("location", ""), f"{label}拿不到資料庫總覽的授權碼")
        check(
            "僅限中央平台管理者使用" in denied.text and "協助開通" not in denied.text
            and all(c["name"] in denied.text for c in SUPPORT_CONTACTS),
            f"{label}看到的資料庫總覽權限不足頁說明僅限管理者（不叫人開通），並列出聯絡窗口",
        )

    # 已經有中央 session 的人直接打 /authorize，走同一個伺服器端檢查。
    check(boss_client.get("/authorize", params=boss_params, follow_redirects=False).status_code == 303, "已登入的最高管理者 /authorize 核發授權碼")
    staff_client = TestClient(iam.app)
    _portal_login = staff_client.get("/login")
    staff_csrf = re.search(r'name="csrf_token" value="([^"]+)"', _portal_login.text).group(1)
    staff_client.post("/login", data={"portal_login": "1", "csrf_token": staff_csrf, "username": "staff", "password": "CorrectHorse!2026"}, follow_redirects=False)
    check(staff_client.get("/authorize", params=boss_params, follow_redirects=False).status_code == 403, "已登入的一般使用者 /authorize 被擋下")

    # 其他系統完全拿不到 iam_roles；中央平台管理者也不會因此取得其他系統的權限。
    _, _, meeter_login = oauth_login("meeter", "meeting-system")
    meeter_info, meeter_claims = userinfo_for("meeting-system", meeter_login)
    check("iam_roles" not in meeter_info and "iam_roles" not in meeter_claims, "其他系統的 UserInfo 與 token 沒有 iam_roles 欄位")
    check(meeter_info["roles"] == ["meeting:user"], "其他系統的角色行為不變")
    _, _, boss_meeting = oauth_login("boss", "meeting-system")
    check(boss_meeting.status_code == 403, "中央平台管理者不會因此取得其他系統（會議系統）的權限")

    # /portal 卡片：只有中央平台管理者看得到。
    def portal_text(username):
        target = TestClient(iam.app)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', target.get("/login").text).group(1)
        target.post("/login", data={"portal_login": "1", "csrf_token": csrf, "username": username, "password": "CorrectHorse!2026"}, follow_redirects=False)
        return target.get("/portal").text

    boss_portal = portal_text("boss")
    check("資料庫總覽" in boss_portal and ":8007/login" in boss_portal, "最高管理者的系統總覽有資料庫總覽卡片，連到它的登入入口")
    db_card = re.search(r"<h2>資料庫總覽</h2>.*?</a>", boss_portal, re.S)
    check(db_card is not None and "設定" in db_card.group(0) and "管理部" in db_card.group(0), "資料庫總覽卡片的標籤有「設定」與「管理部」")
    check("資料庫總覽" in portal_text("auditor"), "稽核管理者的系統總覽也有資料庫總覽卡片")
    check("資料庫總覽" not in portal_text("staff"), "一般使用者的系統總覽沒有資料庫總覽卡片")
    check("資料庫總覽" not in portal_text("meeter"), "有其他系統權限的使用者也看不到資料庫總覽卡片")
    public_home = TestClient(iam.app).get("/").text
    check(re.search(r'<a class="menu-tile" href="[^"]*:8007/login">.*?資料庫總覽</a>', public_home, re.S) is not None, "未登入的首頁公司系統選單有資料庫總覽，連到它的登入入口")

    iam.close_db_pool()
    teardown_iam_test_schema(database_url)


def test_compute_center_client():
    """運算中心（ADMIN_ROLE_ONLY_CLIENTS）只有 compute:admin 一個角色：被授權的人進得去，
    /portal 才看得到卡片；其他人（包含中央平台管理者、有其他系統權限的人）都不行。
    與資料庫總覽不同，它有自己的角色，所以批次匯入不能替每個人核發 compute:user。"""
    database_url = setup_iam_test_schema()
    os.environ["DATABASE_URL"] = database_url  # 單獨執行時，app 第一次 import 就要讀得到
    sys.path.insert(0, str(IAM_DIR))
    import app as iam
    import admin_cli
    import iam.db as iam_db_module
    import iam.security as iam_security
    from iam.roles import permission_role_choices, role_prefix_for_client, suggested_roles_for_client
    from iam.user_import import import_default_user_roles

    iam.close_db_pool()
    iam_db_module.DB_SCHEMA = TEST_SCHEMA
    os.environ["DATABASE_URL"] = database_url

    iam_db_module.init_db()
    redirects = {
        "compute-center": "http://127.0.0.1:8090/auth/callback",
        "meeting-system": "http://127.0.0.1:8001/auth/callback",
    }
    secrets_by_client = {"compute-center": "test-compute-center-secret", "meeting-system": "test-client-secret"}
    admin_cli.create_client("compute-center", "運算中心", secrets_by_client["compute-center"], [redirects["compute-center"]])
    admin_cli.create_client("meeting-system", "Meeting", secrets_by_client["meeting-system"], [redirects["meeting-system"]])
    for username, display in (("ops", "運算管理者"), ("boss", "最高管理者"), ("meeter", "會議使用者"), ("nobody", "沒有任何權限")):
        admin_cli.create_user(username, display, "CorrectHorse!2026")
    admin_cli.grant("ops", "compute-center", "compute:admin")
    admin_cli.grant("boss", "central-iam", "iam:super_admin")
    admin_cli.grant("meeter", "meeting-system", "meeting:user")

    verifier = "v" * 64
    challenge = iam_security.b64url(hashlib.sha256(verifier.encode()).digest())

    def oauth_login(username, client_id):
        target = TestClient(iam.app)
        params = {
            "client_id": client_id, "redirect_uri": redirects[client_id], "state": "state-1",
            "code_challenge": challenge, "code_challenge_method": "S256", "response_type": "code",
            "scope": "openid profile roles", "nonce": "nonce-1",
        }
        response = target.post(
            "/login", data={**params, "username": username, "password": "CorrectHorse!2026"}, follow_redirects=False
        )
        return target, params, response

    def userinfo_for(client_id, response):
        code = parse_qs(urlparse(response.headers["location"]).query)["code"][0]
        token = TestClient(iam.app).post("/oauth/token", data={
            "grant_type": "authorization_code", "client_id": client_id, "client_secret": secrets_by_client[client_id],
            "redirect_uri": redirects[client_id], "code": code, "code_verifier": verifier,
        })
        check(token.status_code == 200, f"{client_id} 的授權碼可以換 Token")
        info = TestClient(iam.app).get("/userinfo", headers={"Authorization": f"Bearer {token.json()['access_token']}"})
        check(info.status_code == 200, f"{client_id} 的 Token 可以取得 UserInfo")
        return info.json(), iam_security.decode_jwt(token.json()["access_token"])

    ops_client, ops_params, ops_login = oauth_login("ops", "compute-center")
    check(ops_login.status_code == 303 and "code=" in ops_login.headers["location"], "被授予 compute:admin 的管理者可以登入運算中心")
    ops_info, ops_claims = userinfo_for("compute-center", ops_login)
    check(ops_info["roles"] == ["compute:admin"], "運算中心的 UserInfo 帶 compute:admin")
    check(ops_claims["roles"] == ["compute:admin"], "運算中心的 access token 帶 compute:admin")
    check("iam_roles" not in ops_info and "iam_roles" not in ops_claims, "運算中心有自己的角色，不需要也拿不到 iam_roles")

    from iam.config import SUPPORT_CONTACTS
    for username, label in (
        ("boss", "中央平台最高管理者（沒有 compute:admin）"),
        ("meeter", "有其他系統權限的使用者"),
        ("nobody", "沒有任何權限的使用者"),
    ):
        _, _, denied = oauth_login(username, "compute-center")
        check(denied.status_code == 403 and "權限不足" in denied.text, f"{label}不能進運算中心")
        check("code=" not in denied.headers.get("location", ""), f"{label}拿不到運算中心的授權碼")
        check(
            "僅限管理者使用" in denied.text and "另外授權" in denied.text
            and all(c["name"] in denied.text for c in SUPPORT_CONTACTS),
            f"{label}看到的運算中心權限不足頁說明僅限管理者、需另外授權，並列出聯絡窗口",
        )

    # 已經有中央 session 的人直接打 /authorize，走同一個伺服器端檢查。
    check(ops_client.get("/authorize", params=ops_params, follow_redirects=False).status_code == 303, "已登入的 compute:admin /authorize 核發授權碼")
    boss_client = TestClient(iam.app)
    boss_csrf = re.search(r'name="csrf_token" value="([^"]+)"', boss_client.get("/login").text).group(1)
    boss_client.post("/login", data={"portal_login": "1", "csrf_token": boss_csrf, "username": "boss", "password": "CorrectHorse!2026"}, follow_redirects=False)
    check(boss_client.get("/authorize", params=ops_params, follow_redirects=False).status_code == 403, "已登入的中央平台管理者 /authorize 運算中心被擋下")

    # 運算中心的角色不影響其他系統：授權碼只在自己的 client 有效，compute:admin 也不會變成會議系統權限。
    _, _, ops_meeting = oauth_login("ops", "meeting-system")
    check(ops_meeting.status_code == 403, "compute:admin 不會因此取得會議系統的權限")

    # /portal 卡片：只有被授權的人看得到。
    def portal_text(username):
        target = TestClient(iam.app)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', target.get("/login").text).group(1)
        target.post("/login", data={"portal_login": "1", "csrf_token": csrf, "username": username, "password": "CorrectHorse!2026"}, follow_redirects=False)
        return target.get("/portal").text

    ops_portal = portal_text("ops")
    check("運算中心" in ops_portal and ":8090/login" in ops_portal, "被授權者的系統總覽有運算中心卡片，連到它的登入入口")
    compute_card = re.search(r"<h2>運算中心</h2>.*?</a>", ops_portal, re.S)
    check(compute_card is not None and "設定" in compute_card.group(0) and "管理部" in compute_card.group(0), "運算中心卡片的標籤有「設定」與「管理部」")
    for username, label in (("boss", "中央平台管理者"), ("meeter", "有其他系統權限的使用者"), ("nobody", "沒有任何權限的使用者")):
        check("運算中心" not in portal_text(username), f"{label}的系統總覽沒有運算中心卡片")
    public_home = TestClient(iam.app).get("/").text
    check(re.search(r'<a class="menu-tile" href="[^"]*:8090/login">.*?運算中心</a>', public_home, re.S) is not None, "未登入的首頁公司系統選單有運算中心，連到它的登入入口")

    # 角色設定：只有管理者角色；批次匯入不會替每個帳號核發不存在的 compute:user。
    check(role_prefix_for_client("compute-center") == "compute", "運算中心的角色前綴是 compute（不是 compute-center）")
    check(suggested_roles_for_client("compute-center") == ["compute:admin"], "指派權限只允許 compute:admin")
    check([role for role, *_ in permission_role_choices("compute-center")] == ["compute:admin"], "角色卡片只列管理者")
    default_roles = import_default_user_roles()
    check(("compute-center", "compute:user") not in default_roles, "批次匯入不會自動核發 compute:user")
    check(("meeting-system", "meeting:user") in default_roles, "批次匯入照舊核發其他系統的 :user")

    iam.close_db_pool()
    teardown_iam_test_schema(database_url)


def patch_meeting_attr(meeting, name, value):
    """meeting-system 的 app.py 拆成 app/ 套件之後（commit bd26cfb），各子模組
    都用 from-import 各自綁定同名常數／函式／狀態，只改 app 套件本身的屬性，
    真正讀取它的子模組（run_lifecycle、knowledge_base、pipeline…）完全不受
    影響——測試會讀寫到真正的 outputs/、knowledge_base/，或呼叫到真的 Ollama。
    這裡把套件和每個已經綁定這個名字的 app.* 子模組一起改掉，回傳還原用的函式。
    底線開頭的名字（_JOB_SEMAPHORE、計數器）不會被 import * 帶到套件上，只會
    改到子模組本身，套件的 __getattr__ 轉發仍然有效。"""
    prefix = f"{meeting.__name__}."
    modules = [meeting] + [module for module_name, module in list(sys.modules.items()) if module_name.startswith(prefix)]
    targets = [module for module in modules if name in vars(module)]
    if not targets:
        raise AttributeError(f"{meeting.__name__} 套件與子模組都沒有定義 {name}")
    originals = [(module, vars(module)[name]) for module in targets]
    for module in targets:
        setattr(module, name, value)

    def restore():
        for module, original in originals:
            setattr(module, name, original)

    return restore


def test_meeting_role_gate():
    for name in ("app", "admin_cli"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway

    client = TestClient(gateway.gateway)
    public = client.get("/", follow_redirects=False)
    check(public.status_code == 200 and "中央登入" in public.text, "未登入只能看到會議系統登入入口")
    check(
        'href="/favicon.ico?v=20260904"' in public.text
        and 'href="/meeting/static/favicon.png?v=20260904"' in public.text
        and client.get("/favicon.ico").status_code == 200
        and client.get("/meeting/static/favicon.png").status_code == 200,
        "會議系統頁面載入品牌分頁圖示",
    )

    user_cookie = gateway.sign_data(
        {
            "sub": "u1",
            "username": "user1",
            "name": "一般使用者",
            "roles": ["meeting:user"],
            "exp": int(__import__("time").time()) + 300,
        }
    )
    client.cookies.set("meeting_session", user_cookie)
    portal = client.get("/", follow_redirects=False)
    check(portal.status_code == 303 and portal.headers["location"] == "/meeting/user/", "一般使用者登入後直接進入使用者端")
    admin_denied = client.get("/meeting/admin/", follow_redirects=False)
    check(admin_denied.status_code in (401, 403), "一般使用者無法進入管理者 Gradio")

    admin_cookie = gateway.sign_data(
        {
            "sub": "a1",
            "username": "admin1",
            "name": "管理者",
            "roles": ["meeting:user", "meeting:admin"],
            "exp": int(__import__("time").time()) + 300,
        }
    )
    client.cookies.set("meeting_session", admin_cookie)
    portal = client.get("/", follow_redirects=False)
    check(portal.status_code == 303 and portal.headers["location"] == "/meeting/admin/", "管理者登入後直接進入管理者端")
    central_home = client.get("/home", follow_redirects=False)
    check(central_home.status_code == 303 and central_home.headers["location"].endswith("/portal"), "會議系統可返回中央平台主頁")
    user_allowed = client.get("/meeting/user/", follow_redirects=False)
    check(user_allowed.status_code == 200, "管理者亦可進入使用者端")
    admin_allowed = client.get("/meeting/admin/", follow_redirects=False)
    check(admin_allowed.status_code == 200, "管理者可進入管理者端")
    signed_out = client.get("/logout", follow_redirects=False)
    check(signed_out.status_code == 303, "會議系統登出會導向中央 IAM")
    check("/logout?" in signed_out.headers["location"], "登出流程包含中央 IAM 登出端點")
    complete = client.get("/logged-out")
    check("使用其他帳號登入" in complete.text, "登出完成頁提供切換帳號入口")

    client.cookies.set("meeting_session", user_cookie)
    switched = client.get("/switch", follow_redirects=False)
    check(switched.status_code == 303 and switched.headers["location"] == "/login", "跨系統切換會重新同步中央身分")
    check(
        "meeting_session=" in switched.headers.get("set-cookie", "")
        and "Max-Age=0" in switched.headers.get("set-cookie", ""),
        "跨系統切換會清除目標系統的舊 Session",
    )

    gateway.meeting_admin_app.set_runtime_ollama_settings(
        "http://192.0.2.11:8090",
        "qwen3:14b",
        "server-side-test-key",
    )
    headers = gateway.meeting_admin_app.build_ollama_headers()
    check(
        headers.get("Authorization") == "Bearer server-side-test-key",
        "管理者套用的 Ollama Key 成為伺服器端共用憑證",
    )
    captured = {}
    original_process = gateway.meeting_admin_app.process_meeting_audio

    def fake_process(*args, **kwargs):
        captured["args"] = args
        return tuple(f"value-{index}" for index in range(20))

    gateway.meeting_admin_app.process_meeting_audio = fake_process
    try:
        import routes_user

        routes_user.run_user_meeting_background(
            "audio.m4a",
            "title",
            "2026-07-30",
            "project",
            "例行會議",
            "default",
            "user1",
            "陳小華",
        )
    finally:
        gateway.meeting_admin_app.process_meeting_audio = original_process
    check(captured["args"][7] == "qwen3:14b", "使用者流程取得管理者套用的模型")
    check(captured["args"][8] == "http://192.0.2.11:8090", "使用者流程取得管理者套用的 Ollama 位址")
    check(captured["args"][9] == "server-side-test-key", "使用者流程在伺服器內取得 API Key")
    check(
        captured["args"][16] == "user1" and captured["args"][17] == "陳小華",
        "使用者流程保留工號作為案件擁有者，並把正式姓名傳給排隊顯示",
    )

    check(
        gateway.meeting_admin_app.is_breeze_asr_model(
            "MediaTek-Research/Breeze-ASR-25"
        ),
        "可辨識 Breeze ASR 25 模型選項",
    )
    from breeze_asr.runner import normalize_segments

    breeze_segments = normalize_segments(
        {
            "text": "大家用 open mind 討論",
            "chunks": [
                {
                    "timestamp": (0.0, 2.5),
                    "text": "大家用 open mind 討論",
                }
            ],
        }
    )
    check(
        breeze_segments == [
            {
                "start": 0.0,
                "end": 2.5,
                "text": "大家用 open mind 討論",
            }
        ],
        "Breeze 時間戳輸出可轉成既有會議 Pipeline 格式",
    )
    check(
        "pcm_s16le"
        in (ROOT / "meeting-system" / "breeze_asr" / "runner.py").read_text(
            encoding="utf-8"
        ),
        "Breeze 執行前會先統一轉成 16kHz 單聲道 WAV",
    )

    with tempfile.TemporaryDirectory() as shared_dir:
        restore_paths = [
            patch_meeting_attr(gateway.meeting_admin_app, "OUTPUT_DIR", shared_dir),
            patch_meeting_attr(gateway.meeting_admin_app, "RUN_STATUS_JSON", str(Path(shared_dir) / "run_status.json")),
            patch_meeting_attr(gateway.meeting_admin_app, "USER_STATE_DIR", str(Path(shared_dir) / "user_state")),
        ]
        try:
            resumable_audio = Path(shared_dir) / "uploaded-audio.m4a"
            resumable_audio.write_bytes(b"test-audio")
            resumable_payload = {
                "run_id": "active-run",
                "meeting_title": "可恢復測試會議",
                "meeting_date": "2026-07-31",
                "project_name": "SSO",
                "meeting_type": "例行會議",
                "workspace": "default",
                "audio_file": "uploaded-audio.m4a",
                "saved_audio_path": str(resumable_audio),
                "started_at": "2026-07-31 09:00:00+08:00",
                "updated_at": "2026-07-31 09:01:00+08:00",
                "server_instance_id": gateway.meeting_admin_app.SERVER_INSTANCE_ID,
                "stage": "1/8 轉錄中",
                "progress_percent": 12,
                "message": "正在轉錄",
            }
            Path(gateway.meeting_admin_app.RUN_STATUS_JSON).write_text(
                __import__("json").dumps(resumable_payload, ensure_ascii=False),
                encoding="utf-8",
            )
            # resumable_run_view() 現在直接吃 owner_username 字串（已經是驗證過的
            # 登入者身分），不再需要 gr.Request 包裝——身分判斷交給呼叫端（路由）
            # 先解出 username 再傳進來，這裡直接用字串模擬。
            recovered = gateway.meeting_admin_app.resumable_run_view("")
            check(recovered["audio"] == str(resumable_audio), "刷新後可恢復伺服器端音檔")
            check(recovered["payload"]["meeting_title"] == "可恢復測試會議", "刷新後可恢復會議表單資料")
            check("12%" in recovered["progress_html"], "刷新後可恢復視覺化進度條百分比")
            check(
                "is-complete" in gateway.meeting_admin_app.render_pipeline_progress("8/8 完成", 100),
                "完成 100% 後進度條切換為完成樣式",
            )
            check(
                recovered["progress"] == "1/8 轉錄中 | 12%"
                and "後端工作仍在執行" in recovered["banner"],
                "刷新後可恢復目前階段、進度與執行狀態",
            )
            check(
                gateway.meeting_admin_app.load_latest_run_outputs("bob")[0] == "",
                "不同帳號不會自動載入別人的分析結果",
            )
            alice_payload = dict(resumable_payload)
            alice_payload.update({"owner_username": "alice"})
            alice_status_path = Path(
                gateway.meeting_admin_app.user_status_path("alice")
            )
            alice_status_path.parent.mkdir(parents=True, exist_ok=True)
            alice_status_path.write_text(
                __import__("json").dumps(alice_payload, ensure_ascii=False),
                encoding="utf-8",
            )
            check(
                "可恢復測試會議"
                in gateway.meeting_admin_app.resumable_run_view("alice")["payload"]["meeting_title"],
                "帳號只能恢復自己的工作狀態",
            )
            check(
                "尚無可恢復工作"
                in gateway.meeting_admin_app.resumable_run_view("bob")["banner"],
                "其他帳號無法觀看前一位使用者的工作狀態",
            )

            resumable_payload["server_instance_id"] = "previous-server"
            Path(gateway.meeting_admin_app.RUN_STATUS_JSON).write_text(
                __import__("json").dumps(resumable_payload, ensure_ascii=False),
                encoding="utf-8",
            )
            interrupted = gateway.meeting_admin_app.resumable_run_view("")
            check(
                "服務曾重新啟動" in interrupted["banner"],
                "Gateway 重啟後不會把舊工作誤判為仍在執行",
            )

            candidate_payload = {
                "glossary_candidates": [
                    {
                        "candidate_id": "test-1",
                        "term": "IAM",
                        "definition": "中央身分管理",
                        "confidence": "高",
                    }
                ]
            }
            (Path(shared_dir) / "knowledge_candidates.json").write_text(
                __import__("json").dumps(candidate_payload, ensure_ascii=False),
                encoding="utf-8",
            )
            (Path(shared_dir) / "run_status.json").write_text(
                __import__("json").dumps(
                    {"stage": "5/8 議題聚類", "progress_percent": 76, "message": "分析中"},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            live_status_active = gateway.meeting_admin_app.load_admin_live_status()
            check(
                "5/8 議題聚類" in live_status_active and "76%" in live_status_active,
                "管理者可跨瀏覽器監看共享執行狀態（工作進行中）",
            )

            (Path(shared_dir) / "run_status.json").write_text(
                __import__("json").dumps(
                    {"stage": "8/8 完成", "progress_percent": 100, "message": "分析完成"},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            candidate_result = gateway.meeting_admin_app.load_candidate_review_shared_output()
            check(len(gateway.meeting_admin_app.flatten_candidates(candidate_result[0])) == 1, "管理者可從共享 outputs 載入使用者候選資料")
            live_status_done = gateway.meeting_admin_app.load_admin_live_status()
            check(
                "目前沒有工作在執行" in live_status_done,
                "工作結束後共享執行狀態不會繼續顯示已完成的舊資料",
            )

            candidate_payload["_run"] = {
                "run_id": "older-run",
                "meeting_title": "上一場會議",
            }
            (Path(shared_dir) / "knowledge_candidates.json").write_text(
                __import__("json").dumps(candidate_payload, ensure_ascii=False),
                encoding="utf-8",
            )
            (Path(shared_dir) / "run_status.json").write_text(
                __import__("json").dumps(
                    {
                        "run_id": "latest-run",
                        "meeting_title": "最新會議",
                        "stage": "8/8 完成",
                        "progress_percent": 100,
                        "message": "分析完成",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            mismatch_result = gateway.meeting_admin_app.load_candidate_review_shared_output()
            check(
                len(gateway.meeting_admin_app.flatten_candidates(mismatch_result[0])) == 0
                and "不是目前最新會議" in mismatch_result[-1],
                "管理者端拒絕載入不同執行編號的舊候選資料",
            )
        finally:
            for restore in reversed(restore_paths):
                restore()


def test_meeting_glass_pages():
    """整個會議系統（使用者端與管理端）都用毛玻璃版型（獨立的膠囊側欄 + 玻璃視窗）；
    使用者與管理者的側欄內容、強調色不同，兩種角色都要套得到。"""
    for name in ("app", "admin_cli"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway

    client = TestClient(gateway.gateway)

    def session(roles):
        return gateway.sign_data(
            {"sub": "33333333-3333-3333-3333-333333333333", "username": "glass_user", "name": "玻璃測試", "roles": roles, "exp": int(time.time()) + 300}
        )

    client.cookies.set("meeting_session", session(["meeting:user"]))
    user_page = client.get("/meeting/user/")
    check(
        user_page.status_code == 200 and '<body class="role-user glass">' in user_page.text and "body.glass .sidebar" in user_page.text,
        "使用者的「開始整理」頁套用毛玻璃版型",
    )
    check(
        'href="/meeting/user/results"' in user_page.text and 'href="/meeting/admin/jobs"' not in user_page.text,
        "使用者的側欄只有使用者功能，沒有管理功能",
    )
    client.cookies.set("meeting_session", session(["meeting:user", "meeting:admin"]))
    admin_page = client.get("/meeting/user/")
    check(
        '<body class="role-admin glass">' in admin_page.text and "body.glass.role-admin" in admin_page.text,
        "管理者進入「開始整理」頁時套用毛玻璃版型，並帶有管理者專用的側欄縮放規則",
    )
    check(
        'href="/meeting/admin/jobs"' in admin_page.text and 'href="/meeting/admin/settings"' in admin_page.text,
        "管理者的側欄包含管理功能與系統設定",
    )
    glass_paths = ("/meeting/user/", "/meeting/user/results", "/meeting/user/history", "/meeting/user/history/not-a-real-run")
    check(
        all(' glass">' in client.get(path).text for path in glass_paths),
        "使用者端的開始整理、整理結果、歷史結果（含找不到紀錄的頁面）都套用毛玻璃版型",
    )
    admin_paths = (
        "/meeting/admin/", "/meeting/admin/jobs", "/meeting/admin/candidates", "/meeting/admin/knowledge-base",
        "/meeting/admin/knowledge-base/new", "/meeting/admin/audit", "/meeting/admin/history", "/meeting/admin/logs",
        "/meeting/admin/settings",
    )
    admin_responses = {path: client.get(path) for path in admin_paths}
    check(
        all(r.status_code == 200 and '<body class="role-admin glass">' in r.text for r in admin_responses.values()),
        "管理端所有頁面（總覽、工作佇列、候選審核、知識庫、管理日誌、歷史上傳、錯誤紀錄、系統設定）都套用毛玻璃版型",
    )
    check(
        all("body.glass .stat-card" in r.text and "[style*=\"#f8d7da\"]" in r.text for r in admin_responses.values()),
        "管理端元件（統計卡、重複候選列）的玻璃樣式有一起帶上",
    )
    # 搜尋按鈕要緊貼在搜尋欄右邊（不是被推到整排工具列最右邊）；右側的 actions 只留次要動作。
    import re as _re

    def toolbar_of(path):
        return _re.search(r'<form class="card admin-toolbar.*?</form>', admin_responses[path].text, _re.S).group(0)

    kb_bar = toolbar_of("/meeting/admin/knowledge-base")
    check(
        _re.search(r'<input id="knowledge_q"[^>]*><button type="submit">搜尋</button></div>', kb_bar)
        and 'class="admin-toolbar-actions"><a class="button" href="/meeting/admin/knowledge-base/new' in kb_bar,
        "知識庫：搜尋按鈕緊貼在搜尋欄右邊，右側只留「新增知識」",
    )
    cand_bar = toolbar_of("/meeting/admin/candidates")
    check(
        _re.search(r'<input id="candidate_q"[^>]*><button type="submit">搜尋</button></div>', cand_bar)
        and "admin-toolbar-actions" not in cand_bar,
        "知識候選審核：搜尋按鈕緊貼在搜尋欄右邊，不留空的右側按鈕區",
    )
    logs_bar = toolbar_of("/meeting/admin/logs")
    check(
        _re.search(r'<input id="run_id_lookup"[^>]*><button type="submit">查詢</button></div>', logs_bar)
        and 'class="admin-toolbar-actions"><a class="button secondary" href="/meeting/admin/logs">顯示目前紀錄</a>' in logs_bar,
        "錯誤與執行紀錄：查詢按鈕緊貼在欄位右邊，右側只留「顯示目前紀錄」",
    )
    check(
        all('class="admin-toolbar-actions"><button type="submit">套用篩選</button>' in toolbar_of(path)
            and "admin-toolbar-searchbox" not in toolbar_of(path)
            for path in ("/meeting/admin/audit", "/meeting/admin/history")),
        "管理日誌與歷史上傳的「套用篩選」要管日期、狀態等所有條件，維持在整排最右邊",
    )
    check(
        'class="history-table"' in client.get("/meeting/user/history").text,
        "歷史結果清單帶有玻璃列樣式用的 class",
    )


def test_meeting_results_reading_layout():
    """整理結果頁的閱讀版面：「議題與重點」的清單要真的渲染成清單（過去因為 Markdown 清單前沒有空行，
    整串擠成「確認事項 - 項目一 - 項目二」一個段落）、三種小標籤、以及「本頁內容＋下載」從主內容
    拆出來放到主視窗外面的右側懸浮面板。"""
    for name in ("app", "admin_cli"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway
    import web_layout

    # ---- render_markdown：清單前沒有空行也要能正確變成清單 ----
    rendered = web_layout.render_markdown("**確認事項**\n- 項目一\n- 項目二\n\n**決議**\n- 決議一")
    check(
        "<ul>" in rendered and "<li>項目一</li>" in rendered and "<li>決議一</li>" in rendered
        and "<p><strong>確認事項</strong></p>" in rendered,
        "標籤後面緊接著的清單會被渲染成清單，不再擠成同一個段落",
    )
    check(
        "- not a list" in web_layout.render_markdown("```\ntext\n- not a list\n```\n結束")
        and "<ul>" not in web_layout.render_markdown("```\ntext\n- not a list\n```\n結束"),
        "程式碼區塊裡的「- 」不會被誤判成清單",
    )
    check(
        web_layout.render_markdown("| a | b |\n| -- | -- |\n| 1 | 2 |").count("<table>") == 1
        and web_layout.render_markdown("- a\n  續行\n- b").count("<li>") == 2,
        "表格與已經是清單的內容不受影響",
    )

    # ---- 整理結果頁 ----
    meeting = gateway.meeting_admin_app
    outputs = list(meeting.empty_run_outputs())
    outputs[0] = "原始逐字稿內容"
    outputs[3] = "## 客戶關係管理\n\n**確認事項**\n- 客戶資料來自拜訪\n- 以對外管理為主\n\n**決議**\n- 拜訪時即建檔\n\n**待確認事項**\n- 是否整合 ISO 流程？\n"
    outputs[4] = "# 正式會議紀錄\n\n## 會議主題\n\nCRM 流程討論\n"
    for index in (13, 14, 16, 17, 18):
        outputs[index] = "/tmp/fake-result-file"
    originals = (meeting.load_run_status_payload, meeting.load_latest_run_outputs)
    meeting.load_run_status_payload = lambda username="": {
        "run_id": "layout-test", "meeting_title": "版面測試", "stage": "8/8 完成", "progress_percent": 100,
    }
    meeting.load_latest_run_outputs = lambda username="": tuple(outputs)
    try:
        client = TestClient(gateway.gateway)
        client.cookies.set(
            "meeting_session",
            gateway.sign_data(
                {"sub": "44444444-4444-4444-4444-444444444444", "username": "layout_user", "name": "版面", "roles": ["meeting:user"], "exp": int(time.time()) + 300}
            ),
        )
        page = client.get("/meeting/user/results").text
    finally:
        meeting.load_run_status_payload, meeting.load_latest_run_outputs = originals

    panel_at = page.find('<aside class="float-panel"')
    check(panel_at > 0 and "result-aside" not in page, "「本頁內容＋下載」是獨立的右側懸浮面板，不再塞在主內容旁邊")
    check(
        0 < page.find('id="result-minutes"') < page.find('id="result-topics"') < panel_at,
        "所有章節都在主視窗內容裡、在側邊面板之前，會議紀錄可以橫跨整個主視窗",
    )
    panel_html = page[panel_at : page.find("</aside>", panel_at)]
    check(
        'href="#result-minutes"' in panel_html and 'href="#result-topics"' in panel_html
        and "/meeting/user/download/cleaned_transcript.txt" in panel_html and "本頁內容" in panel_html
        and "<h3>下載</h3>" in panel_html and panel_html.index("<h3>下載</h3>") < panel_html.index("/meeting/user/download/cleaned_transcript.txt"),
        "懸浮面板包含章節導覽、「下載」小標題與下載連結",
    )
    download_labels = re.findall(r'<a class="button secondary" href="/meeting/user/download/([^"]+)">([^<]+)</a>', panel_html)
    check(
        download_labels == [
            ("meeting_minutes_template.docx", "會議記錄"),
            ("cleaned_transcript.txt", "逐字稿"),
            ("meeting_minutes_ai_suggestions.docx", "AI議題"),
            ("chunk_summaries.md", "分段摘要"),
        ],
        f"下載面板只有四個按鈕，「會議記錄」（公司範本 Word）排第一個套主色：{download_labels}",
    )
    check(
        'class="topic-label is-fact"' in page and 'class="topic-label is-decision"' in page and 'class="topic-label is-open"' in page,
        "「確認事項／決議／待確認事項」各有自己的標籤樣式",
    )
    check(
        "<li>客戶資料來自拜訪</li>" in page and "確認事項</strong>\n- " not in page,
        "議題的確認事項實際渲染成清單項目",
    )
    app_js = client.get("/meeting/static/app.js").text
    check(
        "/meeting/static/app.js?v=" in page and "a.is-current" in page
        and "initResultScrollSpy" in app_js and 'setAttribute("aria-current", "location")' in app_js,
        "結果頁載入 app.js，內含捲動時亮起目前章節（scroll-spy）的邏輯與對應的亮起樣式",
    )
    check(
        "window.requestAnimationFrame(" not in app_js[app_js.index("initResultScrollSpy"):],
        "scroll-spy 不依賴 requestAnimationFrame（背景分頁的 rAF 會被暫停，節流旗標會卡住）",
    )
    check(
        web_layout.decorate_topic_labels("<p><strong>決議</strong></p>") == '<p class="topic-label is-decision"><strong>決議</strong></p>'
        and web_layout.decorate_topic_labels("<p>決議</p>") == "<p>決議</p>"
        and ":is(.result-body,.markdown-body)" in page,
        "標籤裝飾是共用的（管理端一樣使用），閱讀版面樣式同時涵蓋使用者端與管理端的 Markdown 內容",
    )


def test_meeting_theme_sync():
    """會議系統的淺色／深色外觀跟著 central-iam 的個人設定走：theme_sync.py
    是直接測真正的函式（只把對 central-iam 的 HTTP 呼叫換成 MockTransport），
    gateway 端則測 middleware → contextvar → 頁面輸出 這整條路。"""
    import httpx

    for name in ("app", "admin_cli"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway
    import theme_sync

    user_a = "11111111-1111-1111-1111-111111111111"
    user_b = "22222222-2222-2222-2222-222222222222"
    calls = []
    state = {"status": 200, "json": {"theme": "light"}, "error": None}

    def handler(request):
        form = parse_qs(request.content.decode())
        calls.append({"path": request.url.path, "form": {k: v[0] for k, v in form.items()}})
        if state["error"]:
            raise state["error"]
        return httpx.Response(state["status"], json=state["json"])

    real_async_client = httpx.AsyncClient
    httpx.AsyncClient = lambda **kwargs: real_async_client(transport=httpx.MockTransport(handler), **kwargs)

    def expire(user_id):
        value = theme_sync._cache[user_id][1]
        theme_sync._cache[user_id] = (time.monotonic() - theme_sync.CACHE_TTL_SECONDS - 1, value)

    def fetch(user_id):
        import asyncio

        return asyncio.run(theme_sync.fetch_user_theme("http://iam.test", "meeting-system", "s3cret", user_id))

    theme_sync._cache.clear()
    try:
        check(fetch(user_a) == "light", "會議系統向 central-iam 查到使用者選的淺色外觀")
        check(
            calls[0]["path"] == "/api/client-user-theme"
            and calls[0]["form"] == {"client_id": "meeting-system", "client_secret": "s3cret", "user_id": user_a},
            "查詢外觀時帶上會議系統自己的 client 憑證與使用者 id",
        )
        check(fetch(user_a) == "light" and len(calls) == 1, "快取有效期間內不會重複呼叫 central-iam")
        state["json"] = {"theme": "dark"}
        check(fetch(user_b) == "dark" and len(calls) == 2, "不同使用者各自查詢、各自快取")
        expire(user_a)
        check(fetch(user_a) == "dark" and len(calls) == 3, "快取過期後會重新查詢，使用者換了外觀就跟著換")

        import asyncio

        def fetch_fresh(user_id):
            return asyncio.run(
                theme_sync.fetch_user_theme("http://iam.test", "meeting-system", "s3cret", user_id, use_cache=False)
            )

        before_fresh = len(calls)
        state["json"] = {"theme": "light"}
        check(
            fetch_fresh(user_a) == "light" and len(calls) == before_fresh + 1,
            "use_cache=False 會略過快取、直接問 central-iam（剛快取下來的舊值蓋不住新偏好）",
        )
        check(fetch(user_a) == "light" and len(calls) == before_fresh + 1, "新鮮查詢的結果也會更新快取，後續一般查詢直接用新值")
        state["json"] = {"theme": "dark"}
        fetch_fresh(user_a)

        state["status"], state["json"] = 500, {}
        expire(user_a)
        check(fetch(user_a) == "dark", "central-iam 回應異常時沿用上一次查到的外觀")
        before = len(calls)
        check(fetch(user_a) == "dark" and len(calls) == before, "查詢失敗也算一次檢查，不會每個請求都重打")
        state["status"], state["error"] = 200, httpx.ConnectError("central-iam down")
        expire(user_a)
        check(fetch(user_a) == "dark", "central-iam 連不上時沿用上一次查到的外觀")
        theme_sync._cache.clear()
        check(fetch(user_a) is None, "連不上又沒有舊值時回傳 None（不確定），不硬套深色")

        state["error"] = None
        state["json"] = {"theme": None}
        theme_sync._cache.clear()
        check(fetch(user_a) is None, "帳號還沒選過外觀（theme 為 null）回傳 None")
        state["json"] = {"theme": "blue"}
        theme_sync._cache.clear()
        check(fetch(user_a) is None, "不認得的外觀值一律視為不確定")
        before = len(calls)
        check(fetch("") is None and len(calls) == before, "沒有使用者 id 時不會呼叫 central-iam")
    finally:
        httpx.AsyncClient = real_async_client
        theme_sync._cache.clear()

    # ---- gateway：middleware → contextvar → 頁面輸出 ----
    seen = []
    forced = {"theme": "light"}

    cache_modes = []

    async def fake_fetch(iam_url, client_id, client_secret, user_id, use_cache=True):
        seen.append((client_id, user_id))
        cache_modes.append(use_cache)
        return forced["theme"]

    original_fetch = gateway.fetch_user_theme
    gateway.fetch_user_theme = fake_fetch
    try:
        client = TestClient(gateway.gateway)
        cookie = gateway.sign_data(
            {
                "sub": user_a,
                "username": "theme_admin",
                "name": "外觀測試",
                "roles": ["meeting:user", "meeting:admin"],
                "exp": int(time.time()) + 300,
            }
        )
        client.cookies.set("meeting_session", cookie)
        light_pages = {path: client.get(path) for path in ("/meeting/user/", "/meeting/admin/", "/meeting/admin/settings")}
        check(
            all(r.status_code == 200 and "dataset.theme='light'" in r.text for r in light_pages.values())
            and all("localStorage.setItem('platform-theme','light')" in r.text for r in light_pages.values()),
            "central-iam 選淺色時，使用者端與管理者端頁面都直接以淺色輸出並更新本機快取",
        )
        check(seen and all(entry == ("meeting-system", user_a) for entry in seen), "gateway 用目前登入者的 sub 查外觀")
        forced["theme"] = "dark"
        dark_page = client.get("/meeting/user/")
        check(
            "dataset.theme='dark'" in dark_page.text and "dataset.theme='light'" not in dark_page.text
            and "getItem('platform-theme')" not in dark_page.text,
            "central-iam 選深色時頁面以深色輸出",
        )
        forced["theme"] = None
        unknown_page = client.get("/meeting/user/")
        check(
            "getItem('platform-theme')" in unknown_page.text and "dataset.theme='light'" not in unknown_page.text,
            "查不到外觀時頁面退回瀏覽器本機快取（預設深色），不影響頁面能開",
        )
        check(
            "function applyTheme" in unknown_page.text and "visibilitychange" in unknown_page.text,
            "頁面內含讓已開著的分頁跟著外觀切換的輪詢腳本",
        )

        forced["theme"] = "light"
        cache_modes.clear()
        session_state = client.get("/session-check").json()
        check(
            session_state == {"kicked": False, "theme": "light"},
            "/session-check 順便回報目前的外觀，讓已開著的分頁即時跟著切換",
        )
        check(
            False in cache_modes,
            "/session-check 直接問 central-iam、不吃快取，才不會被剛快取下來的舊外觀蓋住",
        )
        cache_modes.clear()
        client.get("/meeting/user/")
        check(cache_modes and cache_modes[0] is True, "一般頁面渲染的外觀查詢仍然走短快取，不會每個請求都打 central-iam")
        check(
            "watchThemeCookie" in client.get("/meeting/user/").text and "platform-theme=(light|dark)" in client.get("/meeting/user/").text,
            "頁面帶有監看 platform-theme cookie 的腳本（central-iam 切換外觀時即時跟上）",
        )

        before = len(seen)
        client.get("/meeting/static/favicon.png")
        client.get("/health")
        client.cookies.clear()
        public_home = client.get("/")
        check(len(seen) == before, "靜態檔案、健康檢查與未登入頁面不會去查外觀")
        check("getItem('platform-theme')" in public_home.text, "未登入的公開頁沿用瀏覽器本機快取的外觀")
        check(client.get("/session-check").json() == {"kicked": False}, "未登入時 /session-check 維持原本的回應")
    finally:
        gateway.fetch_user_theme = original_fetch


def test_meeting_concurrency():
    for name in ("app", "admin_cli", "gateway", "user_portal"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway

    meeting = gateway.meeting_admin_app
    # _run_context／_JOB_SEMAPHORE 是底線開頭的名字，不會被 import * 帶到套件上，
    # 要直接對定義它們的 run_lifecycle 子模組操作。
    run_lifecycle = sys.modules[f"{meeting.__name__}.run_lifecycle"]
    temp = tempfile.TemporaryDirectory()
    restores = [patch_meeting_attr(meeting, "RUN_WORK_ROOT", os.path.join(temp.name, "active"))]
    os.makedirs(meeting.RUN_WORK_ROOT, exist_ok=True)
    try:
        run_a = meeting.new_run_paths()
        run_b = meeting.new_run_paths()
        check(run_a.run_dir != run_b.run_dir, "每個工作會取得各自獨立的工作目錄")
        check(os.path.isdir(run_a.run_dir) and os.path.isdir(run_b.run_dir), "工作目錄建立時已經存在")

        results = {}

        def worker(label, run_paths, message):
            run_lifecycle._run_context.paths = run_paths
            meeting.write_run_status("處理中", 50, message, {"run_id": run_paths.run_id})
            results[label] = meeting.read_text(run_paths.run_status_json, "")

        thread_a = threading.Thread(target=worker, args=("a", run_a, "工作 A 的訊息"))
        thread_b = threading.Thread(target=worker, args=("b", run_b, "工作 B 的訊息"))
        thread_a.start()
        thread_a.join()
        thread_b.start()
        thread_b.join()

        check(
            "工作 A 的訊息" in results["a"] and "工作 B 的訊息" not in results["a"],
            "工作 A 的狀態檔只包含自己的訊息",
        )
        check(
            "工作 B 的訊息" in results["b"] and "工作 A 的訊息" not in results["b"],
            "工作 B 的狀態檔只包含自己的訊息，兩個工作的輸出互不污染",
        )

        # 工作登記表：管理者多工作清單畫面與精確排隊位置都是靠這個登記表。
        seq_a = meeting.register_job(run_a, "user_a", "會議 A")
        seq_b = meeting.register_job(run_b, "user_b", "會議 B")
        check(seq_b > seq_a, "登記表依序給每個工作遞增的序號")
        check(meeting.jobs_ahead_of(seq_a) == 0, "最早登記的工作前面沒有其他工作")
        check(meeting.jobs_ahead_of(seq_b) == 1, "第二個登記的工作前面剛好有一個工作")

        registered = meeting.list_registered_jobs()
        check(
            [job["run_id"] for job in registered] == [run_a.run_id, run_b.run_id],
            "登記表依照排隊序號回傳工作清單",
        )
        check(
            all(job["state"] == "queued" for job in registered),
            "新登記的工作預設狀態是排隊中",
        )

        meeting.mark_job_active(run_a.run_id)
        active_markdown = meeting.render_active_jobs_markdown()
        check(
            "處理中" in active_markdown and "會議 A" in active_markdown and "會議 B" in active_markdown,
            "管理者的工作清單畫面同時顯示排隊中與處理中的工作",
        )

        meeting.unregister_job(run_a.run_id)
        check(meeting.jobs_ahead_of(seq_b) == 0, "工作結束離開登記表後，後面工作的排隊位置會即時更新")
        meeting.unregister_job(run_b.run_id)
        check("目前沒有工作在排隊或處理中" in meeting.render_active_jobs_markdown(), "所有工作結束後清單畫面顯示目前沒有工作")

        # 併發閘門：把上限模擬設成 1（一個工作正在處理中），確認第二個工作
        # 會先看到排隊人數、並且真的被阻塞，直到第一個工作釋放才能接續。
        semaphore = threading.Semaphore(1)
        restores.append(patch_meeting_attr(meeting, "_JOB_SEMAPHORE", semaphore))
        restores.append(patch_meeting_attr(meeting, "_ACTIVE_JOB_COUNT", 0))
        restores.append(patch_meeting_attr(meeting, "_WAITING_JOB_COUNT", 0))
        semaphore.acquire()
        meeting.leave_queue_enter_active()

        ahead = meeting.enter_job_queue()
        check(ahead >= 1, "併發上限用滿時，新工作進入佇列會看到前面已經有工作")

        acquired_flag = {"done": False}

        def wait_and_acquire():
            semaphore.acquire()
            acquired_flag["done"] = True

        waiter = threading.Thread(target=wait_and_acquire)
        waiter.start()
        time.sleep(0.2)
        check(not acquired_flag["done"], "併發上限用滿時，排隊中的工作會被阻塞，不會馬上開始處理")

        meeting.leave_active_job()
        semaphore.release()
        waiter.join(timeout=2)
        check(acquired_flag["done"], "第一個工作釋放後，排隊中的工作能接續取得執行權")
    finally:
        for restore in reversed(restores):
            restore()
        run_lifecycle._run_context.paths = None
        temp.cleanup()


def test_meeting_same_user_queue():
    """同一使用者分析中可以再排下一場：用真正的 process_meeting_audio 跑排隊與
    狀態更新，只把實際的語音／LLM 處理換成可控制結束時機的假函式。"""
    import json

    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway
    import queue_client
    import routes_user

    meeting = gateway.meeting_admin_app
    run_lifecycle = sys.modules[f"{meeting.__name__}.run_lifecycle"]
    temp = tempfile.TemporaryDirectory()
    gates = {title: threading.Event() for title in ("A", "B", "C", "D")}
    started = []
    run_ids = {}

    def fake_locked(*args):
        title, owner, run_id = args[1], args[16], args[18]
        run_ids[title] = run_id
        started.append(title)
        meeting.write_run_status("1/8 轉錄中", 12, "處理中", {"run_id": run_id, "meeting_title": title, "owner_username": owner, "server_instance_id": meeting.SERVER_INSTANCE_ID})
        gates[title].wait(10)
        meeting.write_run_status("8/8 完成", 100, "完成")

    restores = [
        patch_meeting_attr(meeting, "RUN_WORK_ROOT", os.path.join(temp.name, "active")),
        patch_meeting_attr(meeting, "USER_STATE_DIR", os.path.join(temp.name, "user_state")),
        patch_meeting_attr(meeting, "FAILED_RUN_ARCHIVE_DIR", os.path.join(temp.name, "failed")),
        patch_meeting_attr(meeting, "_JOB_SEMAPHORE", threading.Semaphore(2)),
        patch_meeting_attr(meeting, "_JOB_QUEUE_POLL_SECONDS", 0.05),
        patch_meeting_attr(meeting, "_ACTIVE_JOB_COUNT", 0),
        patch_meeting_attr(meeting, "_WAITING_JOB_COUNT", 0),
        patch_meeting_attr(meeting, "_process_meeting_audio_locked", fake_locked),
        patch_meeting_attr(meeting, "deliver_terminal_notification", lambda *args, **kwargs: None),
        patch_meeting_attr(meeting, "unload_ollama_model", lambda *args, **kwargs: None),
        patch_meeting_attr(meeting, "RAG_REMOTE_QUERY_ENABLED", False),
    ]
    os.makedirs(meeting.RUN_WORK_ROOT, exist_ok=True)
    original_register_case = queue_client.register_case
    original_mark_case_status = queue_client.mark_case_status
    original_background = routes_user.run_user_meeting_background
    queue_client.register_case = lambda *args, **kwargs: (None, None)
    queue_client.mark_case_status = lambda *args, **kwargs: None

    def submit(title, owner):
        thread = threading.Thread(
            target=meeting.process_meeting_audio,
            args=("audio.m4a", title, "2026-11-02", "", "例行會議", "small", False, "m", "h", "k", 1000, 100, False, False, "示範", False, owner, owner),
            daemon=True,
        )
        thread.start()
        return thread

    def wait_until(condition):
        deadline = time.time() + 5
        while time.time() < deadline:
            if condition():
                return True
            time.sleep(0.02)
        return False

    def titles(owner):
        return [job["meeting_title"] for job in meeting.list_user_jobs(owner)]

    def pointer_title(owner):
        return json.loads(meeting.read_text(meeting.user_status_path(owner), "{}")).get("meeting_title")

    threads = []
    try:
        threads.append(submit("A", "queue_alice"))
        check(wait_until(lambda: started == ["A"]), "第一場會議直接開始處理")
        threads.append(submit("B", "queue_alice"))
        check(wait_until(lambda: titles("queue_alice") == ["A", "B"]), "第一場處理中可以再排第二場")
        threads.append(submit("C", "queue_alice"))
        check(wait_until(lambda: titles("queue_alice") == ["A", "B", "C"]), "可以繼續往後排，依送出順序")

        # 上限 2 個名額：Alice 排了三場也只佔一個，Bob 不用等她的排隊。
        threads.append(submit("D", "queue_bob"))
        check(wait_until(lambda: "D" in started), "同一人排多場只佔一個處理名額，其他使用者不會被擠掉")
        time.sleep(0.2)
        check("B" not in started and "C" not in started, "前一場還沒結束，同一人的下一場不會開始，即使全系統還有名額")
        check(pointer_title("queue_alice") == "A", "排隊中的會議不會蓋掉使用者畫面上正在處理的那一場")

        queue_html = meeting.render_user_queue("queue_alice")
        check(
            "第 1 順位" in queue_html and "第 2 順位" in queue_html and ">B<" in queue_html and ">C<" in queue_html and ">A<" not in queue_html,
            "排隊清單只列後面排隊的會議和順位，正在處理的那場不重複列出",
        )
        check(meeting.render_user_queue("queue_nobody") == "", "沒有排隊時不顯示排隊清單")

        # 取消排隊中的會議：只影響它自己，處理中的那一場和計數都不受影響。
        queued_c = next(job for job in meeting.list_user_jobs("queue_alice") if job["meeting_title"] == "C")
        meeting.request_job_cancellation(queued_c["run_id"])
        check(wait_until(lambda: titles("queue_alice") == ["A", "B"]), "排隊中的會議可以取消，而且會離開排隊清單")
        check(pointer_title("queue_alice") == "A", "取消排隊中的會議不會蓋掉處理中那一場的狀態")
        check(
            meeting.read_run_status_by_id(queued_c["run_id"]).get("stage") == "已取消",
            "被取消的排隊會議留下已取消紀錄",
        )
        check(run_lifecycle._WAITING_JOB_COUNT == 1, "取消排隊中的會議後，等待人數會扣掉它")

        # 網頁層：分析中照樣有上傳表單，可以送出下一場；超過上限才擋。
        def fake_background(audio_file, *args, **kwargs):
            os.remove(audio_file)

        routes_user.run_user_meeting_background = fake_background
        client = TestClient(gateway.gateway)
        client.cookies.set(
            "meeting_session",
            gateway.sign_data({"sub": "66666666-6666-6666-6666-666666666666", "username": "queue_alice", "name": "佇列", "roles": ["meeting:user"], "exp": int(time.time()) + 300}),
        )
        page = client.get("/meeting/user/").text
        check('id="meeting-upload-form"' in page and "加入排隊" in page, "分析中的上傳頁仍有表單，按鈕改成加入排隊")
        check("接下來要處理的會議" in page, "上傳頁顯示接下來要處理的會議")
        check('value="A"' not in page, "分析中的表單不預填正在處理的那場標題")
        files = {"audio": ("next.m4a", b"fake-audio", "audio/mp4")}
        accepted = client.post("/meeting/user/", data={"title": "下一場"}, files=files, follow_redirects=False)
        check(accepted.status_code == 303 and "error=" not in accepted.headers["location"], "分析中送出下一場不會被擋")
        # 前面的測試會重新載入 app 套件，routes_user 手上的可能是較舊的套件物件，
        # 要改它實際讀的那一個。
        limit_restore = patch_meeting_attr(routes_user.meeting, "MEETING_MAX_JOBS_PER_USER", 2)
        try:
            rejected = client.post("/meeting/user/", data={"title": "太多場"}, files=files, follow_redirects=False)
        finally:
            limit_restore()
        check("error=" in rejected.headers["location"], "超過每人排隊上限時擋下並說明")

        # 前一場結束，下一場自動接手；前端可以查到前一場的結果。
        gates["A"].set()
        check(wait_until(lambda: "B" in started), "前一場結束後，排隊的下一場自動開始")
        check(wait_until(lambda: pointer_title("queue_alice") == "B"), "下一場開始後，使用者畫面改顯示這一場")
        check(meeting.finished_run_status(run_ids["A"], "queue_alice").get("stage") == "8/8 完成", "查得到前一場結束時的狀態")
        check(meeting.finished_run_status(run_ids["A"], "queue_bob") == {}, "查不到別人的會議狀態")
        check(meeting.finished_run_status("../" + run_ids["A"], "queue_alice") == {}, "run_id 不接受路徑")
        check(meeting.finished_run_status(run_ids["B"], "queue_alice") == {}, "還在處理的會議不算已結束")
        polled = client.get("/meeting/api/runs/resumable", params={"previous_run_id": run_ids["A"]}).json()
        check(
            polled["run_id"] == run_ids["B"] and polled["previous_stage"] == "8/8 完成" and polled["previous_meeting_title"] == "A",
            "輪詢回傳前一場的結果，讓前端補跳完成通知",
        )
        same_run = client.get("/meeting/api/runs/resumable", params={"previous_run_id": run_ids["B"]}).json()
        check(same_run["previous_stage"] == "", "上次看到的就是目前這一場時不會重複通知")

        for gate in gates.values():
            gate.set()
        for thread in threads:
            thread.join(timeout=5)
        check(started == ["A", "D", "B"], "被取消的會議不會開始處理，其餘依序跑完")
        check(meeting.list_user_jobs("queue_alice") == [], "全部結束後排隊清單是空的")
        check(run_lifecycle._WAITING_JOB_COUNT == 0 and run_lifecycle._ACTIVE_JOB_COUNT == 0, "全部結束後計數歸零")
    finally:
        for gate in gates.values():
            gate.set()
        for thread in threads:
            thread.join(timeout=5)
        routes_user.run_user_meeting_background = original_background
        queue_client.register_case = original_register_case
        queue_client.mark_case_status = original_mark_case_status
        for restore in reversed(restores):
            restore()
        temp.cleanup()


def test_meeting_cancel_front_keeps_queue():
    """取消正在處理的那一場時，排在後面的會議要繼續：實際上不能被取消，畫面上也
    不能看起來像被取消。前一場收尾（通知、卸載模型）期間下一場還沒接手，這段
    空檔用卡住 unload_ollama_model 重現。"""
    import json

    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway
    import queue_client

    meeting = gateway.meeting_admin_app
    run_lifecycle = sys.modules[f"{meeting.__name__}.run_lifecycle"]
    temp = tempfile.TemporaryDirectory()
    finish_b = threading.Event()
    unload_gate = threading.Event()
    started = []
    notified = []

    def fake_locked(*args):
        title, owner, run_id = args[1], args[16], args[18]
        started.append(title)
        meeting.write_run_status("1/8 轉錄中", 12, "處理中", {"run_id": run_id, "meeting_title": title, "owner_username": owner, "server_instance_id": meeting.SERVER_INSTANCE_ID})
        deadline = time.time() + 10
        while time.time() < deadline and not (title == "B" and finish_b.is_set()):
            meeting.write_run_status("1/8 轉錄中", 12, "處理中")  # 取消的檢查點
            time.sleep(0.02)
        meeting.write_run_status("8/8 完成", 100, "完成")

    restores = [
        patch_meeting_attr(meeting, "RUN_WORK_ROOT", os.path.join(temp.name, "active")),
        patch_meeting_attr(meeting, "USER_STATE_DIR", os.path.join(temp.name, "user_state")),
        patch_meeting_attr(meeting, "FAILED_RUN_ARCHIVE_DIR", os.path.join(temp.name, "failed")),
        patch_meeting_attr(meeting, "_JOB_SEMAPHORE", threading.Semaphore(2)),
        patch_meeting_attr(meeting, "_JOB_QUEUE_POLL_SECONDS", 0.05),
        patch_meeting_attr(meeting, "_ACTIVE_JOB_COUNT", 0),
        patch_meeting_attr(meeting, "_WAITING_JOB_COUNT", 0),
        patch_meeting_attr(meeting, "_process_meeting_audio_locked", fake_locked),
        patch_meeting_attr(meeting, "deliver_terminal_notification", lambda owner, run_id, stage, title: notified.append((title, stage))),
        patch_meeting_attr(meeting, "unload_ollama_model", lambda *args, **kwargs: unload_gate.wait(10)),
    ]
    os.makedirs(meeting.RUN_WORK_ROOT, exist_ok=True)
    original_register_case = queue_client.register_case
    original_mark_case_status = queue_client.mark_case_status
    queue_client.register_case = lambda *args, **kwargs: (None, None)
    queue_client.mark_case_status = lambda *args, **kwargs: None

    def submit(title):
        thread = threading.Thread(
            target=meeting.process_meeting_audio,
            args=("audio.m4a", title, "2026-11-02", "", "例行會議", "small", False, "m", "h", "k", 1000, 100, False, False, "示範", False, "cancel_alice", "佇列"),
            daemon=True,
        )
        thread.start()
        return thread

    def wait_until(condition):
        deadline = time.time() + 5
        while time.time() < deadline:
            if condition():
                return True
            time.sleep(0.02)
        return False

    def pointer():
        return json.loads(meeting.read_text(meeting.user_status_path("cancel_alice"), "{}"))

    threads = []
    try:
        threads.append(submit("A"))
        check(wait_until(lambda: started == ["A"]), "第一場開始處理")
        threads.append(submit("B"))
        check(wait_until(lambda: len(meeting.list_user_jobs("cancel_alice")) == 2), "第二場排在後面")
        run_a = meeting.list_user_jobs("cancel_alice")[0]["run_id"]
        run_b = meeting.list_user_jobs("cancel_alice")[1]["run_id"]

        meeting.request_job_cancellation(run_a)
        check(wait_until(lambda: pointer().get("stage") == "已取消"), "取消正在處理的那一場會生效")

        # 空檔：前一場已取消、還在收尾，下一場還沒接手。
        client = TestClient(gateway.gateway)
        client.cookies.set(
            "meeting_session",
            gateway.sign_data({"sub": "44444444-4444-4444-4444-444444444444", "username": "cancel_alice", "name": "佇列", "roles": ["meeting:user"], "exp": int(time.time()) + 300}),
        )
        polled = client.get("/meeting/api/runs/resumable").json()
        check(polled["active"] is False and polled["run_id"] == run_a, "空檔期間卡片顯示已取消的前一場")
        check(">B<" in polled["queue_html"] and "第 1 順位" in polled["queue_html"], "空檔期間排隊清單仍列出下一場，不會看起來跟著被取消")
        check("即將自動開始" in polled["queue_html"], "空檔期間告訴使用者下一場即將開始")
        check(">A<" not in polled["queue_html"], "已取消的前一場不會列進排隊清單")
        page = client.get("/meeting/user/").text
        check("加入排隊" in page and ">B<" in page, "空檔期間重新整理頁面，仍是排隊中的版面")
        check(page.index('id="user-queue"') < page.index('id="meeting-upload-form"'), "空檔期間排隊清單在表單上方，不會被擠到看不到的地方")
        check('value="A"' not in page, "空檔期間表單不預填被取消那場的標題")

        # 收尾完成：下一場真的接手處理。
        unload_gate.set()
        check(wait_until(lambda: "B" in started), "取消前一場之後，排隊的下一場會自動開始")
        check(wait_until(lambda: pointer().get("run_id") == run_b and pointer().get("stage") == "1/8 轉錄中"), "下一場接手後卡片改顯示這一場")
        check(not meeting.is_job_cancelled(run_b), "下一場沒有被標成取消")
        polled = client.get("/meeting/api/runs/resumable", params={"previous_run_id": run_a}).json()
        check(polled["active"] is True and polled["queue_html"] == "", "下一場開始後排隊清單是空的，不重複列出")
        check(polled["previous_stage"] == "已取消" and polled["previous_meeting_title"] == "A", "輪詢回報的是前一場已取消")

        finish_b.set()
        for thread in threads:
            thread.join(timeout=5)
        check(pointer().get("stage") == "8/8 完成", "下一場正常跑完")
        check(notified == [("A", "已取消")], "只有被取消的那一場收到已取消通知，排隊的下一場沒有")
    finally:
        finish_b.set()
        unload_gate.set()
        for thread in threads:
            thread.join(timeout=5)
        queue_client.register_case = original_register_case
        queue_client.mark_case_status = original_mark_case_status
        for restore in reversed(restores):
            restore()
        temp.cleanup()


def test_meeting_interrupted_display():
    """服務重啟後，狀態還停在進行中的工作其實已經沒在跑：各畫面都要說清楚已中斷，
    不能看起來還在跑或像卡住。用真正的路由，狀態檔則寫成重啟前留下的樣子。"""
    import json

    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway
    import routes_api

    meeting = gateway.meeting_admin_app
    temp = tempfile.TemporaryDirectory()
    restores = [
        patch_meeting_attr(meeting, "USER_STATE_DIR", os.path.join(temp.name, "user_state")),
        patch_meeting_attr(meeting, "RUN_WORK_ROOT", os.path.join(temp.name, "active")),
        patch_meeting_attr(meeting, "RUN_HISTORY_DIR", os.path.join(temp.name, "history")),
        patch_meeting_attr(meeting, "FAILED_RUN_ARCHIVE_DIR", os.path.join(temp.name, "failed")),
    ]
    run_id = "interrupted-run"
    status = {
        "run_id": run_id, "stage": "1/8 轉錄中", "progress_percent": 22, "owner_username": "stale_user",
        "message": "正在轉錄音檔", "meeting_title": "中斷的會議", "audio_file": "中斷的會議.m4a",
        "started_at": "2026-11-02 10:15:22+08:00", "updated_at": "2026-11-02 10:25:25+08:00",
        "server_instance_id": "before-the-restart",
    }
    original_api_key_check = routes_api.meeting.verify_internal_api_key
    try:
        status_path = meeting.user_status_path("stale_user")
        os.makedirs(os.path.dirname(status_path), exist_ok=True)
        Path(status_path).write_text(json.dumps(status, ensure_ascii=False), encoding="utf-8")

        client = TestClient(gateway.gateway)
        client.cookies.set(
            "meeting_session",
            gateway.sign_data({"sub": "33333333-3333-3333-3333-333333333333", "username": "stale_user", "name": "中斷", "roles": ["meeting:user"], "exp": int(time.time()) + 300}),
        )

        page = client.get("/meeting/user/").text
        card = page[page.index('id="run-progress"'):page.index('id="user-queue"')]
        check("has-notice" in card and "服務曾重新啟動，這筆工作已中斷" in card, "上傳頁卡片帶出中斷說明")
        check(".pipeline-progress-card:not(.has-notice) .pipeline-status-message{display:none}" in page, "中斷說明不會被隱藏訊息的樣式蓋掉")
        check("已中斷：1/8 轉錄中" in card and "目前進度" not in card, "進度標籤直接寫已中斷")
        check("pipeline-cancel-button" not in card, "已中斷的工作不顯示取消按鈕")
        check("10 分 3 秒" in card, "已耗時停在中斷的時間，不會繼續累加")
        check(page.index('id="run-progress"') < page.index('id="meeting-upload-form"'), "中斷說明在上傳表單上方，不用往下捲才看得到")
        check('id="meeting-upload-submit-label">開始分析會議' in page, "已中斷時沒有工作在跑，可以直接重新上傳")

        results = client.get("/meeting/user/results").text
        check("分析已中斷" in results and "分析完成" not in results and "分析處理中" not in results, "整理結果頁標示已中斷，不寫完成或處理中")
        check("目前這場會議還在整理中" not in results and "這場會議沒有完成" in results, "整理結果頁不再說還在整理中")

        routes_api.meeting.verify_internal_api_key = lambda key: True
        portal_status = client.get("/meeting/api/internal/user-status", params={"username": "stale_user"}).json()
        check(portal_status["active"] is False and portal_status["interrupted"] is True, "給 portal 的狀態回報已中斷，不是進行中")
        check("已中斷" in portal_status["message"], "給 portal 的訊息是中斷說明，不是中斷前最後一句")

        # 管理者的歷史上傳紀錄：用真正的歸檔函式，跟服務啟動時清理殘留工作走同一條路。
        orphan_dir = os.path.join(meeting.RUN_WORK_ROOT, run_id)
        os.makedirs(orphan_dir, exist_ok=True)
        Path(orphan_dir, "run_status.json").write_text(json.dumps(status, ensure_ascii=False), encoding="utf-8")
        meeting.archive_failed_run(run_id, orphan_dir, "服務重啟中斷")
        client.cookies.set(
            "meeting_session",
            gateway.sign_data({"sub": "22222222-2222-2222-2222-222222222222", "username": "history_admin", "name": "管理", "roles": ["meeting:admin", "meeting:user"], "exp": int(time.time()) + 300}),
        )
        history = client.get("/meeting/admin/history").text
        check("服務重啟中斷" in history and 'is-rejected">服務重啟中斷' in history, "管理者的歷史上傳紀錄把中斷的工作標成服務重啟中斷，不是處理中")
        check("中斷的會議" in client.get("/meeting/admin/history", params={"status": "failed"}).text, "中斷的工作歸在失敗篩選裡")
        check("中斷的會議" not in client.get("/meeting/admin/history", params={"status": "active"}).text, "中斷的工作不會出現在處理中篩選裡")
        client.cookies.set(
            "meeting_session",
            gateway.sign_data({"sub": "33333333-3333-3333-3333-333333333333", "username": "stale_user", "name": "中斷", "roles": ["meeting:user"], "exp": int(time.time()) + 300}),
        )

        running = dict(status, server_instance_id=meeting.SERVER_INSTANCE_ID)
        Path(status_path).write_text(json.dumps(running, ensure_ascii=False), encoding="utf-8")
        check(not meeting.run_was_interrupted(running), "目前服務上還在跑的工作不算中斷")
        running_card = client.get("/meeting/api/runs/resumable").json()["progress_html"]
        check("has-notice" not in running_card and "處理中：1/8 轉錄中" in running_card, "還在跑的工作照常顯示處理中")
        portal_status = client.get("/meeting/api/internal/user-status", params={"username": "stale_user"}).json()
        check(portal_status["active"] is True and portal_status["interrupted"] is False, "還在跑的工作回報給 portal 時仍是進行中")

        failed = dict(status, stage="錯誤", progress_percent=0, message="這次會議分析發生非預期的錯誤")
        failed_card = meeting.render_pipeline_progress("錯誤", 0, False, failed, failed["message"])
        check("has-notice" in failed_card and "非預期的錯誤" in failed_card, "分析失敗時的原因也會留在卡片上")
        done = dict(status, stage="8/8 完成", progress_percent=100)
        check("has-notice" not in meeting.render_pipeline_progress("8/8 完成", 100, False, done, "完成"), "正常完成不顯示提醒樣式")
    finally:
        routes_api.meeting.verify_internal_api_key = original_api_key_check
        for restore in reversed(restores):
            restore()
        temp.cleanup()


def test_meeting_gateway_v2_llm():
    """用真正的 call_ollama_api 對本機 HTTP 服務連線，回應內容照 Gateway 實測到的
    格式：思考放在 delta.reasoning，content 才是輸出。"""
    import json
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway

    meeting = gateway.meeting_admin_app
    run_lifecycle = sys.modules[f"{meeting.__name__}.run_lifecycle"]

    def sse(*deltas, finish="stop"):
        lines = [json.dumps({"id": "chatcmpl-615", "object": "chat.completion.chunk", "model": "qwen3:14b", "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}, ensure_ascii=False) for delta in deltas]
        lines.append(json.dumps({"id": "chatcmpl-615", "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": finish}]}))
        return "".join(f"data: {line}\n\n" for line in lines) + "data: [DONE]\n\n"

    state = {"requests": [], "reply": None}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, body, content_type="application/json"):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._send(200, json.dumps({"models": [{"name": "qwen3:14b"}, {"name": "qwen3:32b"}]}))

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["requests"].append((self.path, body, self.headers.get("Authorization")))
            self._send(*state["reply"])

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    host = f"http://127.0.0.1:{server.server_address[1]}"
    restores = [
        patch_meeting_attr(meeting, "OLLAMA_502_RETRY_ATTEMPTS", 1),
        patch_meeting_attr(meeting, "OLLAMA_CHUNK_MODEL", ""),
        patch_meeting_attr(meeting, "OLLAMA_FINAL_MODEL", ""),
    ]
    mode_restore = patch_meeting_attr(meeting, "OLLAMA_API_MODE", "v2")
    temp = tempfile.TemporaryDirectory()
    restores.append(patch_meeting_attr(meeting, "RUN_WORK_ROOT", os.path.join(temp.name, "active")))
    os.makedirs(meeting.RUN_WORK_ROOT, exist_ok=True)

    def error_of(call):
        try:
            call()
        except Exception as exc:
            return str(exc)
        return ""

    try:
        state["reply"] = (200, sse({"role": "assistant", "content": "", "reasoning": "好的，用户"}, {"role": "assistant", "content": "會議"}, {"role": "assistant", "content": "紀錄"}), "text/event-stream; charset=utf-8")
        text = meeting.call_ollama_api("提示內容", "qwen3:14b", host, api_key="k", num_predict_override=650)
        check(text == "會議紀錄", "V2 串流只取 content，思考內容不會混進輸出")
        path, body, auth = state["requests"][-1]
        check(path == "/v2/chat/completions" and auth == "Bearer k", "LLM 呼叫走 V2 路徑並帶金鑰")
        check(body["messages"] == [{"role": "user", "content": "提示內容"}] and body["stream"] is True, "提示內容以 user 訊息送出，並維持串流")
        check(body["max_tokens"] == 650, "輸出上限對應到 max_tokens")
        check(body["reasoning_effort"] == "none", "關閉思考時要求模型不要思考")

        state["reply"] = (200, sse({"content": "中文內容"}), "text/event-stream")
        check(meeting.call_ollama_api("p", "qwen3:14b", host, api_key="k") == "中文內容", "回應沒帶 charset 時中文一樣正確")

        state["reply"] = (200, sse({"role": "assistant", "content": "", "reasoning": "好的"}, finish="length"), "text/event-stream; charset=utf-8")
        message = error_of(lambda: meeting.call_ollama_api("p", "qwen3:14b", host, api_key="k"))
        check("沒有輸出內容" in message and "length" in message and "思考" in message, "輸出額度被思考用完時明確報錯，不會回空字串")

        state["reply"] = (200, 'data: {"error": "out of memory"}\n\n', "text/event-stream")
        check("out of memory" in error_of(lambda: meeting.call_ollama_api("p", "qwen3:14b", host, api_key="k")), "串流中途的錯誤會報出來")

        run = meeting.new_run_paths()
        run_lifecycle._run_context.paths = run
        meeting.request_job_cancellation(run.run_id)
        state["reply"] = (200, sse({"content": "不該讀到"}), "text/event-stream; charset=utf-8")
        cancelled = False
        try:
            meeting.call_ollama_api("p", "qwen3:14b", host, api_key="k")
        except meeting.JobCancelledError:
            cancelled = True
        finally:
            meeting.clear_job_cancellation(run.run_id)
            run_lifecycle._run_context.paths = None
        check(cancelled, "V2 串流途中一樣能取消")

        # 錯誤訊息：Gateway 的 404 不能講成找不到模型。
        state["reply"] = (404, json.dumps({"detail": "Not Found"}))
        message = error_of(lambda: meeting.call_ollama_api("p", "qwen3:14b", host, api_key="k"))
        check("ollama pull" not in message and "HTTP 404" in message and "Not Found" in message, "Gateway 回 404 時顯示實際回覆，不叫人去 ollama pull")
        state["reply"] = (404, json.dumps({"error": "model 'qwen3:14b' not found"}))
        check("ollama pull qwen3:14b" in error_of(lambda: meeting.call_ollama_api("p", "qwen3:14b", host, api_key="k")), "Ollama 明確說模型不存在時才提示 ollama pull")
        state["reply"] = (502, json.dumps({"detail": "無法連接到客體算力節點 (test-node): "}))
        check("test-node" in error_of(lambda: meeting.call_ollama_api("p", "qwen3:14b", host, api_key="k")), "502 時顯示 Gateway 的實際原因")
        check("test-node" in error_of(lambda: meeting.call_ollama_embeddings("t", "nomic-embed-text", host, api_key="k")), "向量呼叫失敗時也顯示實際原因")

        # 系統設定的連線測試：模型清單列得出來不代表呼叫得了。
        count = len(state["requests"])
        check(meeting.check_ollama_status(host, "qwen3:14b", "k")[0] is True and len(state["requests"]) == count, "一般狀態查詢只看模型清單，不會實際呼叫模型")
        ok, status = meeting.check_ollama_status(host, "qwen3:14b", "k", verify_generation=True)
        check(ok is False and "test-node" in status and "qwen3:14b" in status, "連線測試實際呼叫模型，節點連不上就算失敗並顯示原因")
        state["reply"] = (200, json.dumps({"choices": [{"message": {"content": ""}, "finish_reason": "length"}]}))
        check(meeting.check_ollama_status(host, "qwen3:14b", "k", verify_generation=True)[0] is True, "模型呼叫得通就算連線成功，輸出被思考用掉也不算失敗")
        probe = state["requests"][-1]
        check(probe[0] == "/v2/chat/completions" and probe[1]["max_tokens"] == 1 and probe[1]["stream"] is False, "連線測試只要求一個 token，不用串流")
        final_restore = patch_meeting_attr(meeting, "OLLAMA_FINAL_MODEL", "qwen3:32b")
        count = len(state["requests"])
        try:
            meeting.check_ollama_status(host, "qwen3:14b", "k", verify_generation=True)
        finally:
            final_restore()
        check(sorted(item[1]["model"] for item in state["requests"][count:]) == ["qwen3:14b", "qwen3:32b"], "連線測試涵蓋分段和最終階段實際用的模型")

        state["reply"] = (502, json.dumps({"detail": "無法連接到客體算力節點 (test-node): "}))
        admin = TestClient(gateway.gateway)
        admin.cookies.set(
            "meeting_session",
            gateway.sign_data({"sub": "11111111-1111-1111-1111-111111111111", "username": "settings_admin", "name": "管理", "roles": ["meeting:admin", "meeting:user"], "exp": int(time.time()) + 300}),
        )
        config_before = Path(meeting.CONFIG_PATH).read_text(encoding="utf-8") if os.path.exists(meeting.CONFIG_PATH) else None
        saved = admin.post("/meeting/admin/settings", data={"whisper_size": "small", "ollama_host": host, "ollama_model": "qwen3:14b", "ollama_api_key": "k"}, follow_redirects=False)
        config_after = Path(meeting.CONFIG_PATH).read_text(encoding="utf-8") if os.path.exists(meeting.CONFIG_PATH) else None
        check("設定未儲存" in saved.text and "test-node" in saved.text and config_before == config_after, "系統設定：模型呼叫失敗時不儲存，並顯示原因")

        # 卸載模型：經過 Gateway 時不送請求，直接連 Ollama 才需要。
        count = len(state["requests"])
        meeting.unload_ollama_model("qwen3:14b", host, "k")
        check(len(state["requests"]) == count, "經過 Gateway 時不呼叫卸載模型，下一場會議不用白等重試")

        # 直接連 Ollama 的舊路徑維持可用。
        mode_restore()
        mode_restore = patch_meeting_attr(meeting, "OLLAMA_API_MODE", "native")
        state["reply"] = (200, '{"response":"原生"}\n{"response":"路徑","done":true}\n', "application/x-ndjson")
        check(meeting.call_ollama_api("提示", "qwen3:14b", host, api_key="k", num_predict_override=650) == "原生路徑", "native 模式仍可讀 /api/generate 的串流")
        path, body, _auth = state["requests"][-1]
        check(path == "/api/generate" and body["prompt"] == "提示" and body["options"]["num_predict"] == 650 and "messages" not in body, "native 模式維持 Ollama 原生格式")
        count = len(state["requests"])
        meeting.unload_ollama_model("qwen3:14b", host, "k")
        check(len(state["requests"]) == count + 1 and state["requests"][-1][1]["keep_alive"] == 0, "native 模式仍會卸載模型")
    finally:
        mode_restore()
        for restore in reversed(restores):
            restore()
        run_lifecycle._run_context.paths = None
        server.shutdown()
        temp.cleanup()


def test_transcription_progress_reporting():
    """轉錄期間要定期更新狀態：以前開始寫 12%、轉完寫 34%，中間可能二、三十
    分鐘沒有任何更新，使用者頁面與 /portal 小工具看起來像卡住。這裡用真正的
    report_transcription_progress、faster-whisper 的逐段收集函式、Breeze 的
    子行程輪詢迴圈與遠端 API 的分段迴圈，確認狀態檔（工作本身那份和使用者
    那份）都有跟著更新。"""
    import json
    import subprocess
    import types

    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway

    meeting = gateway.meeting_admin_app
    run_lifecycle = sys.modules[f"{meeting.__name__}.run_lifecycle"]
    transcription = sys.modules[f"{meeting.__name__}.transcription"]
    temp = tempfile.TemporaryDirectory()
    restores = [
        patch_meeting_attr(meeting, "RUN_WORK_ROOT", os.path.join(temp.name, "active")),
        patch_meeting_attr(meeting, "USER_STATE_DIR", os.path.join(temp.name, "user_state")),
    ]
    os.makedirs(meeting.RUN_WORK_ROOT, exist_ok=True)
    original_interval = run_lifecycle.TRANSCRIPTION_PROGRESS_INTERVAL_SECONDS
    original_breeze_python = os.environ.get("BREEZE_ASR_PYTHON")
    original_requests_post = transcription.requests.post
    original_chunk_seconds = transcription.REMOTE_ASR_MAX_CHUNK_SECONDS
    try:
        run = meeting.new_run_paths()
        run_lifecycle._run_context.paths = run
        meeting.write_run_status("1/8 轉錄中", 12, "開始轉錄", {"run_id": run.run_id, "owner_username": "progress_user"})

        def both_payloads():
            run_payload = json.loads(meeting.read_text(run.run_status_json, "{}"))
            user_payload = json.loads(meeting.read_text(meeting.user_status_path("progress_user"), "{}"))
            return run_payload, user_payload

        # ---- 沒有開始追蹤時什麼都不做 ----
        run_lifecycle.TRANSCRIPTION_PROGRESS_INTERVAL_SECONDS = 0
        meeting.report_transcription_progress(0.5)
        check(both_payloads()[0]["message"] == "開始轉錄", "沒有呼叫 begin_transcription_progress 時，回報不會寫入狀態")

        # ---- faster-whisper：逐段收集時依「辨識到第幾秒」回報 ----
        meeting.begin_transcription_progress("週會.m4a")
        fake_segments = [types.SimpleNamespace(start=0.0, end=end, text=f"第{index}句") for index, end in enumerate((25.0, 50.0), start=1)]
        collected = meeting.collect_transcription_segments(iter(fake_segments), run.run_id, 100.0)
        check(len(collected) == 2, "逐段收集仍然回傳全部片段")
        run_payload, user_payload = both_payloads()
        check(
            run_payload["stage"] == "1/8 轉錄中" and run_payload["progress_percent"] == 22 and "已辨識約 50% 的音檔" in run_payload["message"],
            "辨識到音檔一半時，狀態更新成 22%（12%～33% 之間依比例換算）並寫出已辨識比例",
        )
        check(
            user_payload["progress_percent"] == run_payload["progress_percent"] and user_payload["message"] == run_payload["message"],
            "使用者自己那份狀態檔同步更新（使用者頁面與 /portal 小工具讀的就是這份）",
        )
        check("轉錄已進行" in run_payload["message"] and "週會.m4a" in run_payload["message"], "訊息包含音檔名稱與轉錄已進行時間")

        meeting.report_transcription_progress(0.1)
        check(both_payloads()[0]["progress_percent"] == 22, "進度只會往前，不會因為較小的比例倒退")
        meeting.report_transcription_progress()
        check(both_payloads()[0]["progress_percent"] == 22, "沒有新的比例時只更新已進行時間，百分比維持不變")

        run_lifecycle.TRANSCRIPTION_PROGRESS_INTERVAL_SECONDS = 3600
        meeting.report_transcription_progress(0.9)
        check(both_payloads()[0]["progress_percent"] == 22, "未到更新間隔時不寫狀態檔（限流）")

        run_lifecycle.TRANSCRIPTION_PROGRESS_INTERVAL_SECONDS = 0
        meeting.request_job_cancellation(run.run_id)
        try:
            meeting.report_transcription_progress(1.0)
        finally:
            meeting.clear_job_cancellation(run.run_id)
        check(both_payloads()[0]["progress_percent"] == 22, "工作已取消時回報不丟例外、也不寫狀態，交給轉錄迴圈自己的取消檢查收尾")
        meeting.end_transcription_progress()
        meeting.report_transcription_progress(1.0)
        check(both_payloads()[0]["progress_percent"] == 22, "end_transcription_progress 之後的回報不再寫入")
        leftovers = [name for root, _, files in os.walk(temp.name) for name in files if ".tmp-" in name]
        check(not leftovers, "狀態檔整檔替換寫入，不留下暫存檔")

        # ---- Breeze：子行程沒有細部進度，輪詢迴圈裡定期更新已進行時間 ----
        fake_breeze = os.path.join(temp.name, "fake_breeze.sh")
        with open(fake_breeze, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\nsleep 1.2\necho '{\"segments\": [{\"start\": 0, \"end\": 1, \"text\": \"測試\"}]}'\n")
        os.chmod(fake_breeze, 0o755)
        os.environ["BREEZE_ASR_PYTHON"] = fake_breeze
        meeting.write_run_status("1/8 轉錄中", 12, "開始轉錄")
        meeting.begin_transcription_progress("breeze.m4a")
        try:
            segments, *_ = transcription.transcribe_breeze_audio("unused.wav", False, lambda *args, **kwargs: None)
        finally:
            meeting.end_transcription_progress()
        run_payload = both_payloads()[0]
        check(segments and segments[0]["text"] == "測試", "Breeze 子行程結果照常回傳")
        check(
            run_payload["progress_percent"] == 12 and "語音辨識進行中" in run_payload["message"] and "breeze.m4a" in run_payload["message"],
            "Breeze 轉錄期間定期更新狀態（量不到進度，百分比維持 12%，只更新已進行時間）",
        )

        # ---- 遠端 API：切成多段時，每完成一段就回報 ----
        audio_path = os.path.join(temp.name, "three_seconds.wav")
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-ar", "16000", audio_path, "-y"],
            check=True,
        )
        transcription.REMOTE_ASR_MAX_CHUNK_SECONDS = 1

        def fake_post(url, headers=None, files=None, data=None, timeout=None):
            return types.SimpleNamespace(
                status_code=200,
                headers={},
                text="",
                json=lambda: {"segments": [{"start": 0.0, "end": 0.5, "text": "甲"}, {"start": 0.5, "end": 1.0, "text": "乙"}]},
            )

        transcription.requests.post = fake_post
        meeting.write_run_status("1/8 轉錄中", 12, "開始轉錄")
        meeting.begin_transcription_progress("remote.m4a")
        try:
            segments, *_ = transcription.transcribe_remote_api_audio(audio_path, "test-asr", "http://gateway.test", "", lambda *args, **kwargs: None)
        finally:
            meeting.end_transcription_progress()
        run_payload = both_payloads()[0]
        check(len(segments) == 6, "遠端 API 三段的結果照常合併")
        check(
            run_payload["progress_percent"] == 33 and "已完成第 3/3 段" in run_payload["message"],
            "遠端 API 分段轉錄時每完成一段就更新，最後一段完成時到 33%（轉錄完成那筆才是 34%）",
        )
    finally:
        transcription.requests.post = original_requests_post
        transcription.REMOTE_ASR_MAX_CHUNK_SECONDS = original_chunk_seconds
        run_lifecycle.TRANSCRIPTION_PROGRESS_INTERVAL_SECONDS = original_interval
        if original_breeze_python is None:
            os.environ.pop("BREEZE_ASR_PYTHON", None)
        else:
            os.environ["BREEZE_ASR_PYTHON"] = original_breeze_python
        run_lifecycle._run_context.transcription_progress = None
        run_lifecycle._run_context.paths = None
        for restore in reversed(restores):
            restore()
        temp.cleanup()

    app_js = (MEETING_DIR / "static" / "app.js").read_text(encoding="utf-8")
    check(
        "new DataTransfer()" in app_js and "selected-file-remove" in app_js and 'removeButton.type = "button"' in app_js,
        "上傳表單選好的檔案可以逐一取消，取消按鈕不會送出表單",
    )
    check(
        "狀態已中斷，請重新整理" in app_js and 'redirect: "manual"' in app_js,
        "使用者上傳頁輪詢失敗時會顯示狀態已中斷提示，且不會跟著轉址到登入頁",
    )


def test_knowledge_retrieval():
    for name in ("app", "admin_cli", "gateway", "user_portal"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway

    meeting = gateway.meeting_admin_app
    temp = tempfile.TemporaryDirectory()

    # 用「關鍵字出現次數」當作假的向量，不需要真的連 Ollama，
    # 但仍然能反映「內容越相關，向量越接近」這個檢索邏輯要驗證的行為。
    vocab = ["伺服器", "貓咪", "會議", "維護", "排程", "辦公室", "機房"]

    def fake_embedding(text, model, host, api_key=None, timeout=60):
        return [float(text.count(word)) for word in vocab]

    restores = [
        patch_meeting_attr(meeting, "KNOWLEDGE_BASE_DIR", os.path.join(temp.name, "knowledge_base")),
        patch_meeting_attr(meeting, "call_ollama_embeddings", fake_embedding),
    ]

    try:
        workspace = "test_ws"
        base_record = {
            "confidence": "人工確認",
            "status": "active",
            "target_file": "glossary.md",
            "source_meeting": "m1",
            "source_date": "2026-01-01",
            "source_chunks": [],
            "source_evidence": [],
            "reviewer_note": "",
            "created_at": "x",
            "updated_at": "x",
        }
        records = [
            {**base_record, "id": "r1", "workspace": workspace, "category": "glossary",
             "term": "伺服器維護", "definition": "機房裡的伺服器主機需要定期維護排程"},
            {**base_record, "id": "r2", "workspace": workspace, "category": "glossary",
             "term": "辦公室貓咪", "definition": "辦公室養的貓咪叫小橘"},
        ]
        meeting.save_structured_knowledge(workspace, records)

        check(abs(meeting.cosine_similarity([1.0, 0.0], [1.0, 0.0]) - 1.0) < 1e-9, "完全相同方向的向量餘弦相似度為 1")
        check(abs(meeting.cosine_similarity([1.0, 0.0], [0.0, 1.0]) - 0.0) < 1e-9, "正交向量的餘弦相似度為 0")

        ranked = meeting.rank_candidates_by_similarity(
            [{"id": "a", "embedding": [1.0, 0.0]}, {"id": "b", "embedding": [0.0, 1.0]}, {"id": "c", "embedding": [0.9, 0.1]}],
            [1.0, 0.0], top_k=2,
        )
        check(
            [record["id"] for _, record in ranked] == ["a", "c"],
            "rank_candidates_by_similarity 依相似度由高到低排序，只回傳前 top_k 筆",
        )
        check(
            meeting.rank_candidates_by_similarity([], [1.0, 0.0], top_k=3) == [],
            "rank_candidates_by_similarity 候選清單為空時回傳空清單",
        )
        check(
            meeting.rank_candidates_by_similarity([{"id": "z"}], [1.0, 0.0], top_k=1)[0][0] == 0.0,
            "rank_candidates_by_similarity 候選記錄缺 embedding 欄位時視為相似度 0，不拋例外",
        )

        timing_spy = []
        spy_timing = lambda stage, started_at, detail="": timing_spy.append((stage, detail))

        result_md = meeting.retrieve_relevant_knowledge(
            workspace, "我們今天討論了伺服器維護排程", "fake-embed-model", "http://fake-host", None, 1, spy_timing
        )
        check(
            "伺服器維護" in result_md and "辦公室貓咪" not in result_md,
            "檢索結果依相似度排序，只回傳最相關的前 top_k 筆",
        )

        saved_records = meeting.load_structured_knowledge(workspace)
        check(
            all(record.get("embedding") for record in saved_records),
            "缺向量的舊記錄在檢索時會被就地補算並存回檔案",
        )
        check(
            all(
                record.get("content_hash") == meeting.content_hash(record.get("term", ""), record.get("definition", ""))
                for record in saved_records
            ),
            "補算向量的同時會記下對應的 content_hash",
        )
        check(
            any(stage == "知識檢索向量補算" for stage, _ in timing_spy)
            and any(stage == "知識檢索相似度掃描" for stage, _ in timing_spy),
            "直接呼叫 retrieve_relevant_knowledge() 會記錄向量補算與相似度掃描的計時",
        )

        restores.append(patch_meeting_attr(meeting, "ENABLE_KNOWLEDGE_RETRIEVAL", True))
        timing_spy.clear()
        success_result = meeting.build_knowledge_context(
            workspace, "我們今天討論了伺服器維護排程", True, "fake-embed-model", "http://fake-host", None, spy_timing
        )
        check(
            "伺服器維護" in success_result,
            "透過 build_knowledge_context() 走成功檢索路徑時，也能正確檢索到相關知識",
        )
        check(
            any(stage == "知識庫內容組裝" and "path=retrieval" in detail for stage, detail in timing_spy),
            "build_knowledge_context() 成功檢索時會記錄 path=retrieval 的內容組裝計時",
        )

        callback_calls = []

        def spy_result_callback(workspace_name, query, scored, top_k, local_ms):
            callback_calls.append((workspace_name, query, scored, top_k, local_ms))

        meeting.retrieve_relevant_knowledge(
            workspace, "我們今天討論了伺服器維護排程", "fake-embed-model", "http://fake-host", None, 1,
            None, spy_result_callback,
        )
        check(len(callback_calls) == 1, "retrieval_result_callback 在成功檢索時恰好被呼叫一次")
        called_workspace, called_query, called_scored, called_top_k, called_local_ms = callback_calls[0]
        expected_query = meeting.sample_head_middle_tail(
            "我們今天討論了伺服器維護排程", meeting.KNOWLEDGE_RETRIEVAL_QUERY_CHAR_LIMIT
        )
        check(called_workspace == workspace, "retrieval_result_callback 收到正確的 workspace_name")
        check(called_query == expected_query, "retrieval_result_callback 收到的是取樣後的查詢文字，不是原始逐字稿")
        check(
            called_top_k == 1 and isinstance(called_scored, list) and len(called_scored) >= 1,
            "retrieval_result_callback 收到結構化的 (score, record) 清單",
        )
        check(isinstance(called_local_ms, float), "retrieval_result_callback 收到 local 檢索花費的毫秒數")

        def broken_result_callback(*args, **kwargs):
            raise Exception("callback 自己的 bug，不該影響正式流程")

        result_with_broken_callback = meeting.retrieve_relevant_knowledge(
            workspace, "我們今天討論了伺服器維護排程", "fake-embed-model", "http://fake-host", None, 1,
            None, broken_result_callback,
        )
        check(
            result_with_broken_callback == result_md,
            "retrieval_result_callback 拋出例外不影響 retrieve_relevant_knowledge() 本身的回傳結果",
        )

        broken_callback_via_build_context = meeting.build_knowledge_context(
            workspace, "我們今天討論了伺服器維護排程", True, "fake-embed-model", "http://fake-host", None,
            None, broken_result_callback,
        )
        check(
            "伺服器維護" in broken_callback_via_build_context,
            "retrieval_result_callback 拋出例外時，build_knowledge_context() 仍回傳正常的檢索結果，"
            "不會被外層 except 誤判成 retrieve_relevant_knowledge 本身失敗而退回整包知識庫",
        )

        restores.append(patch_meeting_attr(meeting, "ENABLE_KNOWLEDGE_RETRIEVAL", False))
        timing_spy.clear()
        fallback_result = meeting.build_knowledge_context(
            workspace, "任意逐字稿", True, "fake-embed-model", "http://fake-host", None, spy_timing
        )
        check(
            fallback_result == meeting.load_knowledge_base(workspace),
            "關閉檢索功能（預設狀態）時，行為跟改動前完全一致",
        )
        check(
            any(stage == "知識庫內容組裝" and "path=full_dump" in detail for stage, detail in timing_spy),
            "檢索關閉時的整包知識庫路徑也會記錄計時",
        )

        restores.append(patch_meeting_attr(meeting, "ENABLE_KNOWLEDGE_RETRIEVAL", True))

        def broken_embedding(*args, **kwargs):
            raise Exception("模擬 Ollama 連線失敗")

        restores.append(patch_meeting_attr(meeting, "call_ollama_embeddings", broken_embedding))
        timing_spy.clear()
        fallback_on_error = meeting.build_knowledge_context(
            workspace, "任意逐字稿", True, "fake-embed-model", "http://fake-host", None, spy_timing
        )
        check(
            fallback_on_error == meeting.load_knowledge_base(workspace),
            "檢索呼叫失敗時會自動退回完整知識庫模式，不會讓整個會議流程出錯",
        )
        check(
            any(stage == "知識庫內容組裝" and "path=exception_fallback" in detail for stage, detail in timing_spy),
            "檢索例外退回路徑也會記錄計時，並標明是哪一條路徑",
        )

        disabled_result = meeting.build_knowledge_context(
            workspace, "任意逐字稿", False, "fake-embed-model", "http://fake-host", None
        )
        check(disabled_result == "（本次未啟用 knowledge_base。）", "未啟用知識庫時維持原本的提示文字")

        # Phase 4 Slice 2的回歸測試核心：旗標預設關閉，上面這整段既有行為
        # （含fallback_on_error那條既有驗證）完全不受這次改動影響——這是
        # 「旗標關閉時零行為差異」這個專案一貫原則最直接的證明。
        check(meeting.RAG_REMOTE_QUERY_ENABLED is False, "RAG_REMOTE_QUERY_ENABLED 預設讀到 False")
    finally:
        for restore in reversed(restores):
            restore()
        temp.cleanup()


def test_build_knowledge_context_remote_query_path():
    """Phase 4 Slice 2：build_knowledge_context() 的 remote 分支——
    RAG_REMOTE_QUERY_ENABLED 開啟時完全取代本地檢索，任何失敗（沒有
    actor/resolved_collection_id、assertion 核發失敗、not_ready）一律回
    「本次未套用知識庫」，絕不等於 load_knowledge_base() 的輸出（這是對
    「舊回退不能悄悄生效」最直接的斷言）；成功時回傳內容包含預期的
    content/score。"""
    for name in ("app", "admin_cli", "gateway", "user_portal"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway
    import iam_assertion_client
    import rag_shadow_query_client

    meeting = gateway.meeting_admin_app
    temp = tempfile.TemporaryDirectory()

    restores = [
        patch_meeting_attr(meeting, "KNOWLEDGE_BASE_DIR", os.path.join(temp.name, "knowledge_base")),
        patch_meeting_attr(meeting, "RAG_REMOTE_QUERY_ENABLED", True),
    ]
    # iam_assertion_client/rag_shadow_query_client是根目錄底下的獨立模組，
    # 不屬於app套件，patch_meeting_attr()找不到它們，這裡直接手動存回、
    # 還原它們自己的函式（比照test_rag_shadow_query_client/
    # test_iam_assertion_client既有的手動monkeypatch手法）。
    original_fetch_assertion = iam_assertion_client.fetch_user_assertion
    original_query_remote_as_user = rag_shadow_query_client.query_remote_as_user

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("這個分支不該真的呼叫網路函式")

    try:
        workspace = "test_ws_remote"
        full_load_result = meeting.load_knowledge_base(workspace)

        # (a) 沒有actor：不該呼叫任何網路函式，直接回「未被授權」。
        iam_assertion_client.fetch_user_assertion = fail_if_called
        rag_shadow_query_client.query_remote_as_user = fail_if_called
        result_no_actor = meeting.build_knowledge_context(
            workspace, "任意逐字稿", True, "fake-embed-model", "http://fake-host", None,
        )
        check("未套用知識庫" in result_no_actor, "沒有actor時標示未套用知識庫")
        check(result_no_actor != full_load_result, "沒有actor時絕不等於load_knowledge_base()的輸出")

        # (b) 有actor但resolved_collection_id是None（使用者未被授權）：同樣
        # 不該呼叫任何網路函式。
        actor_unauthorized = meeting.ActorContext("sub-1", "業務部", ["rag:user"], "marker-1", None)
        result_unauthorized = meeting.build_knowledge_context(
            workspace, "任意逐字稿", True, "fake-embed-model", "http://fake-host", None,
            None, None, actor_unauthorized,
        )
        check("未套用知識庫" in result_unauthorized, "resolved_collection_id為None時標示未套用知識庫")
        check(result_unauthorized != full_load_result, "resolved_collection_id為None時絕不等於load_knowledge_base()的輸出")

        # (c) 有授權的collection_id，但assertion核發失敗：標示未套用，不crash。
        actor_ready = meeting.ActorContext("sub-1", "業務部", ["rag:user"], "marker-1", "11111111-1111-1111-1111-111111111111")

        def raise_unavailable(*_args, **_kwargs):
            raise iam_assertion_client.UserAssertionUnavailable("模擬核發失敗")

        iam_assertion_client.fetch_user_assertion = raise_unavailable
        result_assertion_failed = meeting.build_knowledge_context(
            workspace, "任意逐字稿", True, "fake-embed-model", "http://fake-host", None,
            None, None, actor_ready,
        )
        check("未套用知識庫" in result_assertion_failed, "assertion核發失敗時標示未套用知識庫")
        check(result_assertion_failed != full_load_result, "assertion核發失敗時絕不等於load_knowledge_base()的輸出")

        # (d) assertion成功，但rag-system回not_ready：標示未套用，不crash。
        iam_assertion_client.fetch_user_assertion = lambda *a, **k: "fake-assertion-token"
        rag_shadow_query_client.query_remote_as_user = lambda *a, **k: {"state": "not_ready", "matches": []}
        result_not_ready = meeting.build_knowledge_context(
            workspace, "任意逐字稿", True, "fake-embed-model", "http://fake-host", None,
            None, None, actor_ready,
        )
        check("未套用知識庫" in result_not_ready, "rag-system回not_ready時標示未套用知識庫")
        check(result_not_ready != full_load_result, "not_ready時絕不等於load_knowledge_base()的輸出")

        # (e) assertion成功，查詢也成功：回傳內容包含預期的content/score，
        # 且走的是remote_query這條path（不是本地檢索）。
        rag_shadow_query_client.query_remote_as_user = lambda *a, **k: {
            "state": "ok",
            "matches": [
                {"external_ref": "r1", "content": "伺服器維護排程說明", "score": 0.873,
                 "metadata": {"term": "伺服器維護"}},
            ],
        }
        timing_spy = []
        result_ok = meeting.build_knowledge_context(
            workspace, "任意逐字稿", True, "fake-embed-model", "http://fake-host", None,
            lambda stage, started_at, detail="": timing_spy.append((stage, detail)), None, actor_ready,
        )
        check("伺服器維護" in result_ok and "0.873" in result_ok, "查詢成功時內容包含預期的term與score")
        check(result_ok != full_load_result, "查詢成功時內容是rag-system回傳的matches，不是本地整包知識庫")
        check(
            any(stage == "知識庫內容組裝" and "path=remote_query" in detail for stage, detail in timing_spy),
            "查詢成功時記錄path=remote_query的內容組裝計時",
        )

        # (f) VM實測發現：rag-system的embedding model對過長的中文查詢文字
        # 會回"context length exceeded"（2080字已確認會炸）。remote路徑
        # 送出的查詢文字要用RAG_REMOTE_QUERY_TEXT_CHAR_LIMIT（保守值），
        # 不是本機檢索既有的KNOWLEDGE_RETRIEVAL_QUERY_CHAR_LIMIT(4000)。
        captured_query_calls = []

        def spy_query_remote_as_user(collection_id, query, assertion, top_k, request_id, timeout):
            captured_query_calls.append(query)
            return {"state": "ok", "matches": []}

        rag_shadow_query_client.query_remote_as_user = spy_query_remote_as_user
        long_transcript = "這是一段很長的逐字稿內容，用來測試查詢文字長度限制。" * 200
        meeting.build_knowledge_context(
            workspace, long_transcript, True, "fake-embed-model", "http://fake-host", None,
            None, None, actor_ready,
        )
        check(len(captured_query_calls) == 1, "remote分支真的呼叫了query_remote_as_user")
        check(
            len(captured_query_calls[0]) <= meeting.RAG_REMOTE_QUERY_TEXT_CHAR_LIMIT,
            f"remote查詢文字長度（{len(captured_query_calls[0])}）不超過RAG_REMOTE_QUERY_TEXT_CHAR_LIMIT"
            f"（{meeting.RAG_REMOTE_QUERY_TEXT_CHAR_LIMIT}），不是本機檢索用的4000字上限",
        )
    finally:
        iam_assertion_client.fetch_user_assertion = original_fetch_assertion
        rag_shadow_query_client.query_remote_as_user = original_query_remote_as_user
        for restore in reversed(restores):
            restore()
        temp.cleanup()


def test_actor_context_threading():
    """Phase 4 Slice 2：routes_user.py::run_user_meeting_background() 把
    這個slice新增的actor參數原封不動往下傳給process_meeting_audio()——這是
    這個slice唯一新增的「跨檔案」資料傳遞；process_meeting_audio內部到
    build_knowledge_context之間純粹是同一個函式簽名多一個尾端參數的機械式
    修改，風險低，不需要另外跑一次重量級pipeline驗證。"""
    for name in ("app", "admin_cli", "gateway", "user_portal", "routes_user"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway
    import routes_user

    meeting = gateway.meeting_admin_app
    captured = {}

    def fake_process_meeting_audio(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs

    restores = [patch_meeting_attr(meeting, "process_meeting_audio", fake_process_meeting_audio)]
    try:
        sentinel_actor = meeting.ActorContext("sub-1", "業務部", ["rag:user"], "marker-1", None)
        sentinel_attachments = [{"filename": "筆記.txt", "kind": "notes", "text": "重點", "source_path": ""}]
        routes_user.run_user_meeting_background(
            "fake_audio_does_not_exist.wav", "測試會議", "2026-01-01", "規劃會議", "ws-test",
            "user1", "測試使用者", "original.wav", 12.0, sentinel_actor,
            reference_attachments=sentinel_attachments,
        )
        all_values = list(captured["args"]) + list(captured["kwargs"].values())
        check(sentinel_actor in all_values, "run_user_meeting_background 把 actor 原封不動傳給 process_meeting_audio")
        check(sentinel_attachments in all_values, "run_user_meeting_background 把使用者附上的筆記／簡報傳給 process_meeting_audio")
    finally:
        for restore in reversed(restores):
            restore()


def test_knowledge_retrieval_samples_head_middle_tail():
    for name in ("app", "admin_cli", "gateway", "user_portal"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway

    meeting = gateway.meeting_admin_app

    check(
        meeting.sample_head_middle_tail("短文字", 4000) == "短文字",
        "sample_head_middle_tail 對未超過上限的文字原樣回傳",
    )

    long_text = ("A" * 100) + ("B" * 100) + ("C" * 100)
    sampled = meeting.sample_head_middle_tail(long_text, 30)
    check(
        "A" in sampled and "B" in sampled and "C" in sampled,
        "sample_head_middle_tail 對超過上限的文字會同時保留頭／中／尾三個位置的內容",
    )
    check(
        len(sampled.replace("\n", "")) <= 30,
        "sample_head_middle_tail 合併頭中尾後仍守住原本的字元預算，不會變相超支",
    )

    temp = tempfile.TemporaryDirectory()
    vocab = ["伺服器", "貓咪", "深夜決議"]

    def fake_embedding(text, model, host, api_key=None, timeout=60):
        return [float(text.count(word)) for word in vocab]

    restores = [
        patch_meeting_attr(meeting, "KNOWLEDGE_BASE_DIR", os.path.join(temp.name, "knowledge_base")),
        patch_meeting_attr(meeting, "call_ollama_embeddings", fake_embedding),
    ]
    try:
        workspace = "test_ws_tail"
        base_record = {
            "confidence": "人工確認", "status": "active", "target_file": "glossary.md",
            "source_meeting": "m1", "source_date": "2026-01-01",
            "source_chunks": [], "source_evidence": [], "reviewer_note": "",
            "created_at": "x", "updated_at": "x",
        }
        # r1（貓咪）刻意排在 r2（深夜決議）前面：修正前 text[:4000] 會把 query
        # 截成跟兩筆記錄都無關的填充文字，相似度全部同分變成 0，Python 的
        # stable sort 會讓「排在前面的」r1 贏得 top_k=1，掩蓋掉真正該被
        # 檢索到的 r2——這個排列方式才能讓測試在修正前是真的會失敗的。
        records = [
            {**base_record, "id": "r1", "workspace": workspace, "category": "glossary",
             "term": "辦公室貓咪", "definition": "辦公室養的貓咪叫小橘"},
            {**base_record, "id": "r2", "workspace": workspace, "category": "glossary",
             "term": "深夜決議", "definition": "會議最後大家決定深夜決議延後上線"},
        ]
        meeting.save_structured_knowledge(workspace, records)

        # 前面塞超過字元上限的無關寒暄，真正的關鍵詞只出現在逐字稿結尾——
        # 修正前的 text[:KNOWLEDGE_RETRIEVAL_QUERY_CHAR_LIMIT] 會把這裡整段
        # 切掉，導致這筆知識永遠檢索不到。
        padding = "今天天氣很好，大家先聊聊近況。" * 300
        check(
            len(padding) > meeting.KNOWLEDGE_RETRIEVAL_QUERY_CHAR_LIMIT,
            "測試前提：填充文字長度確實超過檢索的字元上限",
        )
        transcript = padding + "會議尾聲，主席宣布深夜決議延後上線。"

        result_md = meeting.retrieve_relevant_knowledge(
            workspace, transcript, "fake-embed-model", "http://fake-host", None, 1
        )
        check(
            "深夜決議" in result_md,
            "只出現在逐字稿結尾（超過字元上限）的主題，修正後仍能被正確檢索到",
        )
    finally:
        for restore in reversed(restores):
            restore()
        temp.cleanup()


def test_filter_out_existing_knowledge():
    """filter_out_existing_knowledge()（transcript_cleaning.py）——目前為止
    完全沒有測試覆蓋過這支既有函式。驗證：同分類詞彙完全相同（既有行為）
    會被濾掉；noise_terms分類的候選現在也參與比對，但不要求分類相同，只要
    詞彙本身完全相同（不分大小寫）就濾掉——這是修正「LLM把早就存在的知識
    誤分類成雜訊詞」這個真實案例（詞彙"飛騰"）新增的行為；詞彙不同的
    noise_terms候選不受影響；非active狀態（例如noise/rejected）的既有
    記錄不會卡住候選重新出現。"""
    for name in ("app", "admin_cli", "gateway", "user_portal"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway

    meeting = gateway.meeting_admin_app
    temp = tempfile.TemporaryDirectory()
    restores = [patch_meeting_attr(meeting, "KNOWLEDGE_BASE_DIR", os.path.join(temp.name, "knowledge_base"))]
    try:
        workspace = "test_ws_exact_filter"
        base_record = {
            "confidence": "人工確認", "status": "active", "target_file": "glossary.md",
            "source_meeting": "m1", "source_date": "2026-01-01", "source_chunks": [],
            "source_evidence": [], "reviewer_note": "", "created_at": "x", "updated_at": "x",
        }
        meeting.save_structured_knowledge(workspace, [
            {**base_record, "id": "r1", "workspace": workspace, "category": "glossary",
             "term": "飛騰", "definition": "本公司HR系統，負責用來給員工請假、查詢班況等等人資系統"},
            {**base_record, "id": "r2", "workspace": workspace, "category": "glossary", "status": "noise",
             "term": "已下架系統", "definition": "舊系統，已經停用"},
        ])

        candidate_obj = {
            "glossary_candidates": [
                # 同分類＋詞彙完全相同（既有行為，第一次有測試覆蓋）：應該被濾掉。
                {"term": "飛騰", "definition": "隨便亂寫的定義，不影響比對（只比對詞彙）"},
                # 跟一筆status=="noise"（不是active）的舊紀錄同名：不該被卡住，照樣進候選區。
                {"term": "已下架系統", "definition": "這次重新判斷"},
            ],
            "noise_terms": [
                # 詞彙跟既有glossary記錄完全相同，但分類是noise_terms（不是
                # glossary）：這是修正的核心案例——即使分類不同，詞彙完全
                # 相同時一樣該被濾掉。
                {"term": "飛騰", "reason": "語意不明，疑似語音辨識錯誤。"},
                # 詞彙不同、真正的雜訊：不受影響，照樣保留。
                {"term": "嗯嗯啊啊語助詞", "reason": "純粹口語贅字，不是知識"},
            ],
        }

        result = meeting.filter_out_existing_knowledge(candidate_obj, workspace)

        glossary_terms = [item["term"] for item in result["glossary_candidates"]]
        check("飛騰" not in glossary_terms, "同分類詞彙完全相同的候選被濾掉（既有行為）")
        check("已下架系統" in glossary_terms, "跟status!=active的舊紀錄同名，不會被卡住，照樣進候選區")

        noise_terms = [item["term"] for item in result["noise_terms"]]
        check(
            "飛騰" not in noise_terms,
            "noise_terms分類的候選跟既有glossary候選詞彙完全相同時，一樣被濾掉（跨分類比對，這次新增的行為）",
        )
        check(noise_terms == ["嗯嗯啊啊語助詞"], "詞彙不同的noise_terms候選不受影響，照樣保留")
    finally:
        for restore in reversed(restores):
            restore()
        temp.cleanup()


def test_detect_similar_candidates():
    """detect_similar_candidates()（transcript_cleaning.py）：filter_out_
    existing_knowledge()做完字面完全比對之後，用embedding cosine similarity
    抓「用詞不同但意思相同」的候選。極高相似度直接濾掉、中等相似度保留但
    標記duplicate_warning、不相似的完全不受影響；noise_terms候選完全不做
    語意比對（VM實測發現：雜訊詞只有詞彙本身的短文字embedding，對這個
    model來說跟長定義比對會產生不可靠的高相似度，噪訊詞的重複偵測改成
    只靠filter_out_existing_knowledge()的字面完全比對）；Ollama呼叫失敗
    時候選照樣保留、不拋例外。"""
    for name in ("app", "admin_cli", "gateway", "user_portal"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway

    meeting = gateway.meeting_admin_app
    temp = tempfile.TemporaryDirectory()

    # 跟test_knowledge_retrieval同樣的「關鍵字出現次數當假向量」手法——
    # 不需要真的連Ollama，但cosine similarity的高低仍然反映「用詞重疊越多
    # 越相似」這個要驗證的行為，刻意設計成讓三種候選分別落在
    # 自動濾除/警示/完全不相似三個區間（見PR說明裡的手算過程）。
    vocab = ["伺服器", "貓咪", "會議", "維護", "排程", "辦公室", "機房"]

    def fake_embedding(text, model, host, api_key=None, timeout=60):
        return [float(text.count(word)) for word in vocab]

    restores = [
        patch_meeting_attr(meeting, "KNOWLEDGE_BASE_DIR", os.path.join(temp.name, "knowledge_base")),
        patch_meeting_attr(meeting, "call_ollama_embeddings", fake_embedding),
    ]
    try:
        workspace = "test_ws_dedup"
        base_record = {
            "confidence": "人工確認", "status": "active", "target_file": "glossary.md",
            "source_meeting": "m1", "source_date": "2026-01-01", "source_chunks": [],
            "source_evidence": [], "reviewer_note": "", "created_at": "x", "updated_at": "x",
        }
        meeting.save_structured_knowledge(workspace, [
            {**base_record, "id": "r1", "workspace": workspace, "category": "glossary",
             "term": "伺服器維護排程", "definition": "機房裡的伺服器主機需要定期維護排程"},
        ])

        candidate_obj = {
            "glossary_candidates": [
                # cosine similarity ≈1.0（用詞統計跟既有記錄完全重疊）：應該被自動濾掉。
                {"term": "伺服器維護排程表", "definition": "機房裡的伺服器主機需要定期維護排程安排"},
                # cosine similarity ≈0.92（用詞大量重疊但不是完全一樣）：應該保留＋標記。
                {"term": "機房伺服器定期維護", "definition": "機房內伺服器需要定期維護，維護排程是重點"},
                # 完全不相似：應該保留、不標記。
                {"term": "辦公室貓咪", "definition": "辦公室養的貓咪叫小橘"},
            ],
            "noise_terms": [
                # 即使詞彙跟既有記錄完全相同（字面比對應該要抓到，但這裡
                # 繞過filter_out_existing_knowledge、直接呼叫
                # detect_similar_candidates本身)，這支函式對noise_terms
                # 完全不做語意比對，所以這筆應該原封不動被保留、不會被
                # 濾掉或標記——證明語意比對這條路徑真的不會動到noise_terms，
                # 不是「濾掉了但巧合看起來沒標記」。
                {"term": "伺服器維護排程", "reason": "辦公室會議常提到貓咪，可能跟飛騰設備搬遷到機房有關的雜訊內容"},
                {"term": "嗯嗯啊啊語助詞", "reason": "純粹口語贅字，不是知識"},
            ],
        }
        candidate_obj = meeting.ensure_candidate_review_fields(candidate_obj)

        result = meeting.detect_similar_candidates(
            candidate_obj, workspace, "fake-embed-model", "http://fake-host", None,
        )

        glossary_terms = [item["term"] for item in result["glossary_candidates"]]
        check(
            "伺服器維護排程表" not in glossary_terms,
            "極高相似度的候選被自動濾掉，不出現在結果裡",
        )
        check("機房伺服器定期維護" in glossary_terms, "中等相似度的候選有被保留")
        warned_item = next(item for item in result["glossary_candidates"] if item["term"] == "機房伺服器定期維護")
        check(
            isinstance(warned_item.get("duplicate_warning"), dict)
            and warned_item["duplicate_warning"].get("similar_term") == "伺服器維護排程"
            and 0.90 <= warned_item["duplicate_warning"].get("similarity", 0) < 0.95,
            f"中等相似度的候選被標記duplicate_warning，且similar_term/similarity正確：{warned_item.get('duplicate_warning')}",
        )
        check("辦公室貓咪" in glossary_terms, "完全不相似的候選被保留")
        unrelated_item = next(item for item in result["glossary_candidates"] if item["term"] == "辦公室貓咪")
        check(unrelated_item.get("duplicate_warning") is None, "完全不相似的候選沒有被標記duplicate_warning")

        noise_terms_result = [item["term"] for item in result["noise_terms"]]
        check(
            set(noise_terms_result) == {"伺服器維護排程", "嗯嗯啊啊語助詞"},
            "detect_similar_candidates()完全不動noise_terms——即使詞彙跟既有記錄完全相同，也不會被這支函式濾掉或標記（交給filter_out_existing_knowledge的字面比對處理）",
        )
        check(
            all(item.get("duplicate_warning") is None for item in result["noise_terms"]),
            "noise_terms候選一律不會被標記duplicate_warning（語意比對完全跳過noise_terms）",
        )

        # Ollama呼叫失敗（回傳None）時，候選項目照樣保留、不拋例外。
        restores.append(patch_meeting_attr(meeting, "call_ollama_embeddings", lambda *a, **k: None))
        result_on_failure = meeting.detect_similar_candidates(
            candidate_obj, workspace, "fake-embed-model", "http://fake-host", None,
        )
        failure_terms = [item["term"] for item in result_on_failure["glossary_candidates"]]
        check(
            set(failure_terms) == {"伺服器維護排程表", "機房伺服器定期維護", "辦公室貓咪"},
            "Ollama呼叫失敗時所有候選照樣保留，不拋例外、不中斷",
        )

        # candidate_table_rows()的「疑似重複」欄位要正確顯示相似詞跟百分比，
        # 且該列要帶有醒目的inline背景色樣式（不是只有純文字欄位）。
        table_html = meeting.candidate_table_rows(result)
        check(
            "疑似重複" in table_html and "伺服器維護排程" in table_html and "%" in table_html,
            "審核表格的疑似重複欄位正確顯示相似的既有知識跟相似度百分比",
        )
        check(
            "background-color" in table_html and "border-left" in table_html,
            "疑似重複的那一列帶有醒目的背景色/左側色條樣式，不只是純文字欄位",
        )
        check(
            "#e0a800" in meeting.duplicate_warning_row_style(warned_item),
            "相似度0.915（門檻拉高到0.90後，區間中點變成0.925，0.915落在下半段)用黃色提醒樣式，不是紅色",
        )
        check(
            meeting.duplicate_warning_row_style(unrelated_item) == "",
            "完全不相似的候選沒有任何列樣式",
        )
    finally:
        for restore in reversed(restores):
            restore()
        temp.cleanup()


def test_knowledge_candidates_embedding_down():
    """第 7 步知識庫候選：向量服務回錯誤（Gateway 實測的巢狀 404）時，候選照樣
    產生，整場分析不會因此失敗。用真正的 generate_knowledge_candidates 與
    call_ollama_embeddings 對本機 HTTP 服務連線。"""
    import json
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway

    meeting = gateway.meeting_admin_app
    run_lifecycle = sys.modules[f"{meeting.__name__}.run_lifecycle"]
    candidates = {"glossary_candidates": [{"term": "機房伺服器定期維護", "definition": "機房內伺服器需要定期維護"}]}
    chunk = {"choices": [{"index": 0, "delta": {"content": json.dumps(candidates, ensure_ascii=False)}, "finish_reason": "stop"}]}
    sse = f"data: {json.dumps(chunk, ensure_ascii=False)}\n\ndata: [DONE]\n\n"
    embedding_calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            if self.path == "/v2/chat/completions":
                code, body, content_type = 200, sse, "text/event-stream; charset=utf-8"
            else:
                embedding_calls.append(self.path)
                code, body, content_type = 404, json.dumps({"detail": json.dumps({"detail": "Not Found"})}), "application/json"
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    host = f"http://127.0.0.1:{server.server_address[1]}"
    temp = tempfile.TemporaryDirectory()
    restores = [
        patch_meeting_attr(meeting, "OLLAMA_API_MODE", "v2"),
        patch_meeting_attr(meeting, "KNOWLEDGE_BASE_DIR", os.path.join(temp.name, "knowledge_base")),
        patch_meeting_attr(meeting, "RUN_WORK_ROOT", os.path.join(temp.name, "active")),
    ]
    os.makedirs(meeting.RUN_WORK_ROOT, exist_ok=True)
    run = meeting.new_run_paths()
    run_lifecycle._run_context.paths = run
    try:
        workspace = "test_ws_embed_down"
        record = {
            "id": "r1", "workspace": workspace, "category": "glossary", "status": "active",
            "term": "伺服器維護排程", "definition": "機房裡的伺服器主機需要定期維護排程",
            "confidence": "人工確認", "target_file": "glossary.md", "source_meeting": "m1",
            "source_date": "2026-01-01", "source_chunks": [], "source_evidence": [],
            "reviewer_note": "", "created_at": "x", "updated_at": "x",
        }
        # VM 上既有知識的向量多半在舊 Gateway 算好了，這時只有新候選要算向量。
        computed = {**record, "embedding": [1.0, 0.0], "content_hash": meeting.content_hash(record["term"], record["definition"])}
        for label, existing in (("既有知識已有向量", computed), ("既有知識還沒算向量", record)):
            meeting.save_structured_knowledge(workspace, [existing])
            embedding_calls.clear()
            candidate_json, _ = meeting.generate_knowledge_candidates(
                {"core_topics": []}, "會議紀錄", "清洗報告", "qwen3:32b", host, "k", workspace,
            )
            terms = [item.get("term") for item in json.loads(candidate_json).get("glossary_candidates", [])]
            check(terms == ["機房伺服器定期維護"], f"{label}：向量服務回 404 時候選照樣產生，整場分析不會失敗：{terms}")
            check(len(embedding_calls) == 1, f"{label}：第一次向量失敗就停，不逐筆再試：{embedding_calls}")
        with open(run.run_events_log, encoding="utf-8") as f:
            check("略過重複比對" in f.read(), "略過重複比對有寫進這場的執行紀錄")
    finally:
        run_lifecycle._run_context.paths = None
        for restore in reversed(restores):
            restore()
        server.shutdown()
        temp.cleanup()


def test_candidate_admin_pages_show_duplicate_warning():
    """routes_admin.py的/meeting/admin/candidates（清單）跟
    /meeting/admin/candidates/{candidate_id}（單筆審核頁）——這兩支才是
    真正在用的頁面，跟candidate_review.py的candidate_table_rows()是完全
    獨立的另一份手刻HTML（VM實測發現：改candidate_table_rows()完全不會
    反映在這兩支真正的頁面上）。驗證這兩支頁面都正確重用
    duplicate_warning_label()/duplicate_warning_row_style()顯示疑似重複
    標記跟背景色，沒有標記的候選/頁面則完全不受影響。"""
    import json

    for name in ("app", "admin_cli", "gateway", "user_portal"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway

    meeting = gateway.meeting_admin_app
    temp = tempfile.TemporaryDirectory()
    run_history_dir = os.path.join(temp.name, "run_history")
    restores = [patch_meeting_attr(meeting, "RUN_HISTORY_DIR", run_history_dir)]
    try:
        run_id = "test-run-duplicate-warning"
        results_dir = os.path.join(run_history_dir, run_id, "results")
        os.makedirs(results_dir, exist_ok=True)
        meeting.write_text(
            os.path.join(run_history_dir, run_id, "metadata.json"),
            json.dumps({"run_id": run_id, "archived_at": "2026-01-01 00:00:00+08:00"}, ensure_ascii=False),
        )
        meeting.write_text(
            os.path.join(results_dir, "run_status.json"),
            json.dumps({"run_id": run_id, "workspace": "test_ws", "meeting_title": "測試會議"}, ensure_ascii=False),
        )
        candidate_obj = meeting.ensure_candidate_review_fields({
            "noise_terms": [
                {"term": "飛騰", "reason": "語意不明", "duplicate_warning": {"similar_term": "飛騰", "similarity": 1.0}},
                {"term": "無關雜訊", "reason": "真的是雜訊"},
            ],
        })
        meeting.write_text(
            os.path.join(results_dir, "knowledge_candidates.json"),
            json.dumps(candidate_obj, ensure_ascii=False, indent=2),
        )

        client = TestClient(gateway.gateway)
        admin_cookie = gateway.sign_data({
            "sub": "a1", "username": "admin1", "name": "管理者",
            "roles": ["meeting:user", "meeting:admin"], "exp": int(time.time()) + 300,
        })
        client.cookies.set("meeting_session", admin_cookie)

        list_page = client.get(f"/meeting/admin/candidates?run_id={run_id}&status=all")
        check(list_page.status_code == 200, f"候選清單頁面正常載入：{list_page.status_code}")
        check("疑似重複" in list_page.text, "候選清單頁面的表頭有「疑似重複」欄位")
        check(
            "跟「飛騰」相似度100%" in list_page.text,
            "候選清單頁面正確顯示「飛騰」這筆的疑似重複標記內容",
        )
        check(
            "background-color" in list_page.text and "border-left" in list_page.text,
            "候選清單頁面「飛騰」那一列帶有醒目的背景色樣式",
        )
        check(
            "無關雜訊" in list_page.text,
            "沒有標記的候選一樣正常顯示在清單上",
        )

        loaded_candidate_obj = meeting.ensure_candidate_review_fields(
            json.loads(meeting.read_text(os.path.join(results_dir, "knowledge_candidates.json"), "{}"))
        )
        flagged_candidate_id = next(
            item["candidate_id"] for item in loaded_candidate_obj["noise_terms"] if item["term"] == "飛騰"
        )
        unflagged_candidate_id = next(
            item["candidate_id"] for item in loaded_candidate_obj["noise_terms"] if item["term"] == "無關雜訊"
        )

        detail_page = client.get(f"/meeting/admin/candidates/{flagged_candidate_id}?run_id={run_id}")
        check(detail_page.status_code == 200, f"單筆審核頁正常載入：{detail_page.status_code}")
        check(
            "跟「飛騰」相似度100%" in detail_page.text,
            "單筆審核頁正確顯示疑似重複提示",
        )

        unflagged_detail_page = client.get(f"/meeting/admin/candidates/{unflagged_candidate_id}?run_id={run_id}")
        check(
            unflagged_detail_page.status_code == 200 and "疑似重複" not in unflagged_detail_page.text,
            "沒有duplicate_warning的候選，單筆審核頁完全不顯示疑似重複提示區塊",
        )
    finally:
        for restore in reversed(restores):
            restore()
        temp.cleanup()


def test_knowledge_aliases_and_mishearing_candidates():
    """詞條的「常見誤聽（別名）」欄位，以及審核候選時標示「疑似為既有詞的誤聽」並一鍵加為
    別名：別名存取與向量／雜湊、傳給 AI 的知識內容、候選的別名過濾與誤聽標示、
    編輯表單與 add-alias 路由。只用英文案例，不需要拼音套件。"""
    import hashlib
    import json

    for name in ("app", "admin_cli", "gateway", "user_portal"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway

    meeting = gateway.meeting_admin_app
    temp = tempfile.TemporaryDirectory()
    run_history_dir = os.path.join(temp.name, "run_history")
    embedded_texts = []

    def fake_embeddings(text, model, host, api_key=None):
        embedded_texts.append(text)
        return [float(len(text)), 1.0, 0.0]

    restores = [
        patch_meeting_attr(meeting, "KNOWLEDGE_BASE_DIR", os.path.join(temp.name, "knowledge_base")),
        patch_meeting_attr(meeting, "RUN_HISTORY_DIR", run_history_dir),
        patch_meeting_attr(meeting, "call_ollama_embeddings", fake_embeddings),
    ]
    try:
        workspace = "alias_ws"
        glossary_label = meeting.display_knowledge_category("glossary")
        active_label = meeting.display_knowledge_status("active")

        # ---- 沒有別名時，雜湊跟加入別名功能之前完全一樣（既有詞條不會被判定過期而全部重算）----
        check(
            meeting.content_hash("SQL", "查詢語言") == hashlib.sha256("SQL\n查詢語言".encode("utf-8")).hexdigest()
            and meeting.content_hash("SQL", "查詢語言", []) == meeting.content_hash("SQL", "查詢語言"),
            "沒有別名時 content_hash 與舊版完全相同",
        )
        check(
            meeting.content_hash("SQL", "查詢語言", ["SEQUEL"]) != meeting.content_hash("SQL", "查詢語言"),
            "有別名時 content_hash 不同（編輯別名會讓向量重算）",
        )

        # ---- 新增含別名的詞條 ----
        _, _, message, _ = meeting.create_knowledge_record(
            workspace, [], glossary_label, "SQL", "結構化查詢語言", "人工確認", active_label, "", "all", aliases="西闊、SQL、 西闊 ",
        )
        meeting.create_knowledge_record(workspace, meeting.load_structured_knowledge(workspace), glossary_label, "Oracle", "甲骨文資料庫", "人工確認", active_label, "", "all")
        records = meeting.load_structured_knowledge(workspace)
        sql_record = next(r for r in records if r["term"] == "SQL")
        oracle_record = next(r for r in records if r["term"] == "Oracle")
        check(sql_record["aliases"] == ["西闊"], f"別名去重、排除與詞條相同者：{sql_record.get('aliases')}")
        check("aliases" not in oracle_record, "沒有填別名的詞條不多存空欄位")
        check(any("常見誤聽：西闊" in text for text in embedded_texts), "別名會一起算進這筆詞條的向量")
        check(not meeting.embedding_is_stale(sql_record), "新增後的向量與雜湊對得上（不是過期狀態）")
        check("常見誤聽（出現時請視為「SQL」）：西闊" in meeting.render_structured_knowledge_markdown(records), "傳給 AI 的知識內容列出別名")
        check("常見誤聽" not in meeting.render_structured_knowledge_markdown([oracle_record]), "沒有別名的詞條不多出這一行")

        # ---- 加為別名 ----
        added, add_message = meeting.add_alias_to_record(workspace, sql_record["id"], "SEQUEL")
        check(added and "已把「SEQUEL」加為「SQL」的別名" in add_message, add_message)
        sql_record = next(r for r in meeting.load_structured_knowledge(workspace) if r["term"] == "SQL")
        check(sql_record["aliases"] == ["西闊", "SEQUEL"] and not meeting.embedding_is_stale(sql_record), "別名加入後向量同步更新")
        check(meeting.add_alias_to_record(workspace, sql_record["id"], "sequel")[0] is False, "重複的別名（不分大小寫）不會再加")
        check(meeting.add_alias_to_record(workspace, sql_record["id"], "SQL")[0] is False, "跟詞條本身相同的不加")
        check(meeting.add_alias_to_record(workspace, "no-such-id", "x")[0] is False and meeting.add_alias_to_record(workspace, sql_record["id"], "  ")[0] is False, "找不到詞條／空白別名都回報失敗")

        # ---- 候選：已記錄的別名直接過濾、唸得像既有詞的標示誤聽 ----
        candidate_obj = {
            "glossary_candidates": [{"term": "Sequel", "definition": "疑似 SQL", "confidence": "中"}],
            "noise_terms": [{"term": "Orocle", "reason": "疑似辨識錯誤"}, {"term": "Oracal", "reason": "疑似辨識錯誤"},
                            {"term": "SEQUEL 語法差異很大的那個說法", "reason": "很長的詞"}, {"term": "完全無關", "reason": "雜訊"}],
        }
        filtered = meeting.filter_out_existing_knowledge(json.loads(json.dumps(candidate_obj)), workspace)
        check([i["term"] for i in filtered["glossary_candidates"]] == [], "候選「Sequel」已是 SQL 的別名（不分大小寫），直接濾掉不用再審核")
        flagged = meeting.flag_mishearing_candidates(filtered, workspace)
        marks = {i["term"]: i.get("mishearing_of", {}).get("term") for i in flagged["noise_terms"]}
        check(marks == {"Orocle": "Oracle", "Oracal": "Oracle", "SEQUEL 語法差異很大的那個說法": None, "完全無關": None}, f"唸得像的標示為既有詞的誤聽，長詞與無關詞不標：{marks}")
        orocle = next(i for i in flagged["noise_terms"] if i["term"] == "Orocle")
        check("疑似為既有詞「Oracle」的誤聽" in meeting.duplicate_warning_label(orocle) and meeting.duplicate_warning_row_style(orocle), "審核清單的標示文字與醒目底色")
        orocle["duplicate_warning"] = {"similar_term": "Oracle", "similarity": 0.92}
        check("疑似重複（跟「Oracle」相似度92%）" in meeting.duplicate_warning_label(orocle), "同時有語意重複與誤聽時，語意重複的提示優先（行為不變）")

        # ---- 管理頁面 ----
        run_id = "test-run-alias"
        results_dir = os.path.join(run_history_dir, run_id, "results")
        os.makedirs(results_dir, exist_ok=True)
        meeting.write_text(os.path.join(run_history_dir, run_id, "metadata.json"), json.dumps({"run_id": run_id, "archived_at": "2026-01-01 00:00:00+08:00"}))
        meeting.write_text(os.path.join(results_dir, "run_status.json"), json.dumps({"run_id": run_id, "workspace": workspace, "meeting_title": "別名測試"}, ensure_ascii=False))
        stored = meeting.ensure_candidate_review_fields({"_run": {"workspace": workspace, "meeting_title": "別名測試"}, "noise_terms": [
            {"term": "Orocle", "reason": "疑似辨識錯誤", "mishearing_of": {"term": "Oracle", "record_id": oracle_record["id"], "kind": "en_sound"}},
            {"term": "完全無關", "reason": "雜訊"},
        ]})
        meeting.write_text(os.path.join(results_dir, "knowledge_candidates.json"), json.dumps(stored, ensure_ascii=False, indent=2))
        loaded = meeting.ensure_candidate_review_fields(json.loads(meeting.read_text(os.path.join(results_dir, "knowledge_candidates.json"), "{}")))
        orocle_id = next(i["candidate_id"] for i in loaded["noise_terms"] if i["term"] == "Orocle")
        plain_id = next(i["candidate_id"] for i in loaded["noise_terms"] if i["term"] == "完全無關")

        client = TestClient(gateway.gateway)
        client.cookies.set("meeting_session", gateway.sign_data({
            "sub": "a1", "username": "admin1", "name": "管理者", "roles": ["meeting:user", "meeting:admin"], "exp": int(time.time()) + 300,
        }))
        detail = client.get(f"/meeting/admin/candidates/{orocle_id}?run_id={run_id}&status=all")
        check(detail.status_code == 200 and "疑似為既有詞「Oracle」的誤聽" in detail.text and "加為「Oracle」的別名" in detail.text, "候選詳情頁顯示誤聽提示與「加為別名」按鈕")
        plain = client.get(f"/meeting/admin/candidates/{plain_id}?run_id={run_id}&status=all")
        check("加為" not in plain.text and "誤聽" not in plain.text, "沒有被標示的候選頁面完全不變")
        listing = client.get(f"/meeting/admin/candidates?run_id={run_id}&status=all")
        check("疑似為既有詞「Oracle」的誤聽" in listing.text, "候選清單也顯示誤聽標示")

        category_label = meeting.CANDIDATE_CATEGORY_LABELS["noise_terms"]
        form = {"category": category_label, "title": "Orocle", "definition": "", "confidence": "", "target_file": "", "reviewer_note": ""}
        response = client.post(f"/meeting/admin/candidates/{orocle_id}/add-alias?run_id={run_id}&status=all", data=form, follow_redirects=False)
        check(response.status_code == 303, f"add-alias 成功後導回清單：{response.status_code}")
        oracle_after = next(r for r in meeting.load_structured_knowledge(workspace) if r["term"] == "Oracle")
        check(oracle_after["aliases"] == ["Orocle"], f"Oracle 多了別名：{oracle_after.get('aliases')}")
        after_obj = json.loads(meeting.read_text(os.path.join(results_dir, "knowledge_candidates.json"), "{}"))
        check([i["term"] for i in after_obj["noise_terms"]] == ["完全無關"], "加為別名後，這筆候選從清單移除（比照「不採用」），其他候選不受影響")
        check("已把「Orocle」加為「Oracle」的別名" in unquote(response.headers["location"]), "導回清單並顯示加別名的結果訊息")
        again = client.post(f"/meeting/admin/candidates/{orocle_id}/add-alias?run_id={run_id}&status=all", data=form, follow_redirects=False)
        check(again.status_code == 303 and "已經處理過" in unquote(again.headers["location"])
              and next(r for r in meeting.load_structured_knowledge(workspace) if r["term"] == "Oracle")["aliases"] == ["Orocle"], "重複按不會重複加，並說明已處理過")
        not_flagged = client.post(f"/meeting/admin/candidates/{plain_id}/add-alias?run_id={run_id}&status=all", data={**form, "title": "完全無關"}, follow_redirects=False)
        check(not_flagged.status_code == 303 and "沒有被標示為既有詞的誤聽" in unquote(not_flagged.headers["location"]), "沒有被標示為誤聽的候選不能加別名")

        edit_page = client.get(f"/meeting/admin/knowledge-base/{sql_record['id']}?workspace={workspace}")
        check('name="aliases"' in edit_page.text and "西闊、SEQUEL" in edit_page.text, "編輯頁顯示並可修改別名")
        saved = client.post(
            f"/meeting/admin/knowledge-base/{sql_record['id']}?workspace={workspace}",
            data={"category": glossary_label, "term": "SQL", "definition": "結構化查詢語言", "confidence": "人工確認", "status": active_label,
                  "reviewer_note": "", "aliases": "西闊, 色闊"},
            follow_redirects=False,
        )
        sql_final = next(r for r in meeting.load_structured_knowledge(workspace) if r["term"] == "SQL")
        check(saved.status_code == 303 and sql_final["aliases"] == ["西闊", "色闊"] and not meeting.embedding_is_stale(sql_final), "編輯表單儲存別名，向量同步更新")
        client.post(
            f"/meeting/admin/knowledge-base/{sql_record['id']}?workspace={workspace}",
            data={"category": glossary_label, "term": "SQL", "definition": "結構化查詢語言", "confidence": "人工確認", "status": active_label, "reviewer_note": "", "aliases": ""},
            follow_redirects=False,
        )
        check("aliases" not in next(r for r in meeting.load_structured_knowledge(workspace) if r["term"] == "SQL"), "清空別名欄位會移除別名")
        new_page = client.get(f"/meeting/admin/knowledge-base/new?workspace={workspace}")
        created = client.post(
            f"/meeting/admin/knowledge-base/new?workspace={workspace}",
            data={"workspace_field": workspace, "category": glossary_label, "term": "MySQL", "definition": "開源資料庫", "confidence": "人工確認", "status": active_label, "reviewer_note": "", "aliases": "My SEQUEL"},
            follow_redirects=False,
        )
        check('name="aliases"' in new_page.text and next(r for r in meeting.load_structured_knowledge(workspace) if r["term"] == "MySQL")["aliases"] == ["My SEQUEL"], "新增表單可直接填別名")
    finally:
        for restore in reversed(restores):
            restore()
        temp.cleanup()


def test_stale_embedding_recompute():
    for name in ("app", "admin_cli", "gateway", "user_portal"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway

    meeting = gateway.meeting_admin_app
    temp = tempfile.TemporaryDirectory()

    def fake_embedding(text, model, host, api_key=None, timeout=60):
        return [float(len(text))]

    restores = [
        patch_meeting_attr(meeting, "KNOWLEDGE_BASE_DIR", os.path.join(temp.name, "knowledge_base")),
        patch_meeting_attr(meeting, "call_ollama_embeddings", fake_embedding),
    ]

    try:
        check(
            meeting.content_hash("A", "B") == meeting.content_hash("A", "B"),
            "相同 term/definition 算出相同的 content_hash",
        )
        check(
            meeting.content_hash("A", "B") != meeting.content_hash("A", "C"),
            "不同的 definition 算出不同的 content_hash",
        )

        no_embedding = {"term": "A", "definition": "B"}
        check(meeting.embedding_is_stale(no_embedding), "沒有 embedding 的記錄視為 stale")

        legacy_shaped = {"term": "A", "definition": "B", "embedding": [1.0]}
        check(
            meeting.embedding_is_stale(legacy_shaped),
            "有 embedding 但沒有 content_hash 的舊資料，視為 stale（強制重算一次）",
        )

        fresh = {"term": "A", "definition": "B"}
        meeting.ensure_record_embedding(fresh, "fake-embed-model", "http://fake-host")
        check(not meeting.embedding_is_stale(fresh), "剛算完向量的記錄不是 stale")

        fresh["definition"] = "changed"
        check(meeting.embedding_is_stale(fresh), "改了 definition 之後，舊向量對應的 content_hash 對不上，視為 stale")

        # 端到端重現「編輯後向量沒失效」這個 bug 本身。
        workspace = "stale_ws"
        original_record = {
            "id": "r1",
            "workspace": workspace,
            "category": "glossary",
            "term": "原始詞條",
            "definition": "原始說明",
            "confidence": "人工確認",
            "status": "active",
            "target_file": "glossary.md",
            "source_meeting": "m1",
            "source_date": "2026-01-01",
            "source_chunks": [],
            "source_evidence": [],
            "reviewer_note": "",
            "created_at": "x",
            "updated_at": "x",
        }
        meeting.ensure_record_embedding(original_record, "fake-embed-model", "http://fake-host")
        original_embedding = list(original_record["embedding"])
        meeting.save_structured_knowledge(workspace, [original_record])

        seed_records = [dict(original_record)]
        selector = meeting.knowledge_choices(seed_records, "all")[0]
        meeting.save_knowledge_detail(
            workspace,
            seed_records,
            selector,
            meeting.display_knowledge_category(original_record["category"]),
            "原始詞條",
            "修改後的說明文字",
            "人工確認",
            meeting.display_knowledge_status(original_record["status"]),
            "",
            "all",
        )

        reloaded = meeting.load_structured_knowledge(workspace)
        check(len(reloaded) == 1, "編輯後記錄數量不變")
        check(reloaded[0]["definition"] == "修改後的說明文字", "編輯後的說明文字確實寫入")
        check(
            reloaded[0]["embedding"] != original_embedding,
            "編輯 definition 後，向量真的被重算，不是沿用舊向量（回歸 stale-embedding 這個 bug）",
        )
        check(
            reloaded[0]["content_hash"] == meeting.content_hash(reloaded[0]["term"], reloaded[0]["definition"]),
            "編輯後 content_hash 跟最新的 term/definition 一致",
        )
    finally:
        for restore in reversed(restores):
            restore()
        temp.cleanup()


def test_structured_knowledge_concurrent_writes():
    for name in ("app", "admin_cli", "gateway", "user_portal"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway

    meeting = gateway.meeting_admin_app
    temp = tempfile.TemporaryDirectory()
    restores = [patch_meeting_attr(meeting, "KNOWLEDGE_BASE_DIR", os.path.join(temp.name, "knowledge_base"))]

    try:
        workspace = "concurrent_ws"
        meeting.save_structured_knowledge(workspace, [])

        started_first = threading.Event()

        def slow_mutate(records):
            started_first.set()
            time.sleep(0.3)
            records.append({"id": "first", "term": "first", "definition": "first"})
            return True

        def fast_mutate(records):
            records.append({"id": "second", "term": "second", "definition": "second"})
            return True

        first_thread = threading.Thread(target=lambda: meeting.update_structured_knowledge(workspace, slow_mutate))
        first_thread.start()
        check(started_first.wait(timeout=2), "背景寫入執行緒真的開始執行了（已進入鎖保護的 mutate）")

        second_started_at = time.time()
        meeting.update_structured_knowledge(workspace, fast_mutate)
        elapsed = time.time() - second_started_at
        first_thread.join(timeout=2)

        check(elapsed >= 0.2, "第二個呼叫真的被鎖擋住，等到第一個寫完才繼續，不是恰好比較快而已")

        final_records = meeting.load_structured_knowledge(workspace)
        ids = {record["id"] for record in final_records}
        check(
            ids == {"first", "second"},
            "兩個併發寫入者各自的修改最後都在，不是後寫的把先寫的覆蓋掉（回歸 backfill 競態這個 bug）",
        )

        workspace_dir = os.path.dirname(meeting.structured_knowledge_path(workspace))
        check(
            not any(name.endswith(".tmp") for name in os.listdir(workspace_dir)),
            "寫入完成後不會留下未清理的臨時檔",
        )
    finally:
        for restore in reversed(restores):
            restore()
        temp.cleanup()


def test_rag_mirror_push():
    for name in ("app", "admin_cli", "gateway", "user_portal"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import json

    import gateway
    import rag_mirror_client

    meeting = gateway.meeting_admin_app
    temp = tempfile.TemporaryDirectory()

    def fake_embedding(text, model, host, api_key=None, timeout=60):
        return [float(len(text))]

    knowledge_base_dir = os.path.join(temp.name, "knowledge_base")
    restores = [
        patch_meeting_attr(meeting, "KNOWLEDGE_BASE_DIR", knowledge_base_dir),
        patch_meeting_attr(meeting, "call_ollama_embeddings", fake_embedding),
    ]
    # rag_mirror_client 是 meeting-system 根目錄底下的獨立模組，不屬於 app
    # 套件（刻意避免循環匯入），patch_meeting_attr() 找不到它，這裡直接手動
    # 存回、還原它自己的模組級常數。
    original_kb_dir = rag_mirror_client.KNOWLEDGE_BASE_DIR
    original_enabled = rag_mirror_client.RAG_MIRROR_ENABLED
    original_key = rag_mirror_client.RAG_MEETING_SYSTEM_KEY
    original_put = rag_mirror_client.requests.put
    rag_mirror_client.KNOWLEDGE_BASE_DIR = knowledge_base_dir

    try:
        workspace = "rag_mirror_ws"
        record = {
            "id": "r1", "workspace": workspace, "category": "glossary",
            "term": "詞條A", "definition": "說明A", "confidence": "人工確認",
            "status": "active", "target_file": "glossary.md",
            "source_meeting": "m1", "source_date": "2026-01-01",
            "source_chunks": [1, 2], "source_evidence": ["逐字稿片段"],
            "reviewer_note": "不應出現在鏡像 metadata 裡",
            "created_at": "x", "updated_at": "x",
        }
        meeting.save_structured_knowledge(workspace, [record])
        seed_records = [dict(record)]
        selector = meeting.knowledge_choices(seed_records, "all")[0]
        state_path = os.path.join(knowledge_base_dir, "workspaces", workspace, "rag_mirror_state.json")

        # (a) 旗標關閉（預設狀態）：完全不應該有任何 HTTP 呼叫，也不該
        # 建立世代狀態檔，知識寫入本身仍要正常成功。
        rag_mirror_client.RAG_MIRROR_ENABLED = False
        put_calls = []

        def spy_put(*args, **kwargs):
            put_calls.append((args, kwargs))
            raise AssertionError("RAG_MIRROR_ENABLED=false 時不應該呼叫 requests.put")

        rag_mirror_client.requests.put = spy_put

        records_v1, _, message1, _ = meeting.save_knowledge_detail(
            workspace, seed_records, selector,
            meeting.display_knowledge_category("glossary"),
            "詞條A", "說明A", "人工確認",
            meeting.display_knowledge_status("active"), "", "all",
        )
        check("✅" in message1, "RAG_MIRROR_ENABLED=false 時，知識寫入本身仍正常成功")
        check(len(put_calls) == 0, "RAG_MIRROR_ENABLED=false 時，zero HTTP 呼叫")
        check(not os.path.exists(state_path), "RAG_MIRROR_ENABLED=false 時，不會建立世代狀態檔")

        # (b) 旗標開啟：世代編號從 1 開始遞增，payload 的 manifest_sha256
        # 跟獨立重算的結果一致，metadata 只有白名單欄位。
        rag_mirror_client.RAG_MIRROR_ENABLED = True
        rag_mirror_client.RAG_MEETING_SYSTEM_KEY = "test-key"
        captured = []
        push_event = threading.Event()

        class FakeResponse:
            def raise_for_status(self):
                return None

        def fake_put(url, json=None, headers=None, timeout=None):
            captured.append((url, json, headers, timeout))
            push_event.set()
            return FakeResponse()

        rag_mirror_client.requests.put = fake_put

        push_event.clear()
        records_v2, _, message2, _ = meeting.save_knowledge_detail(
            workspace, records_v1, selector,
            meeting.display_knowledge_category("glossary"),
            "詞條A", "說明A－第一次修改", "人工確認",
            meeting.display_knowledge_status("active"), "", "all",
        )
        check("✅" in message2, "RAG_MIRROR_ENABLED=true 時，知識寫入本身仍正常成功")
        check(push_event.wait(timeout=2), "背景執行緒真的呼叫了 requests.put")
        check(len(captured) == 1, "一次觸發的寫入恰好對應一次鏡像推送")

        url, body, headers, timeout = captured[0]
        expected_collection_key = rag_mirror_client._collection_key_for_workspace(workspace)
        check(
            url == f"{rag_mirror_client.RAG_SYSTEM_INTERNAL_URL}/v1/collections/{expected_collection_key}/snapshots/1",
            "推送網址帶正確的 collection_key，且第一次成功推送使用 generation=1",
        )
        check(headers.get("X-System-Key") == "test-key", "推送帶正確的 X-System-Key")
        check(timeout == rag_mirror_client.RAG_MIRROR_TIMEOUT_SECONDS, "使用設定的逾時秒數")

        active_record = records_v2[0]
        expected_content = f"{active_record['term']}\n{active_record['definition']}".strip()
        expected_content_sha256 = hashlib.sha256(expected_content.encode("utf-8")).hexdigest()
        expected_metadata = {
            "category": active_record["category"], "term": active_record["term"],
            "definition": active_record["definition"], "confidence": active_record["confidence"],
            "status": active_record["status"], "source_meeting": active_record["source_meeting"],
            "source_date": active_record["source_date"],
        }
        expected_line = (
            f"r1\0{expected_content_sha256}\0"
            f"{json.dumps(expected_metadata, sort_keys=True, separators=(',', ':'), ensure_ascii=False)}\0"
            f"none\0meeting-record-v1"
        )
        expected_manifest = hashlib.sha256(expected_line.encode("utf-8")).hexdigest()
        check(body["manifest_sha256"] == expected_manifest, "payload 的 manifest_sha256 跟獨立重算的結果一致")
        check(body["documents"][0]["content_sha256"] == expected_content_sha256, "文件的 content_sha256 正確")
        check(
            set(body["documents"][0]["metadata"].keys()) == set(expected_metadata.keys()),
            "metadata 只包含白名單欄位，不含 reviewer_note／source_chunks／source_evidence 等審核內部欄位",
        )

        with open(state_path, "r", encoding="utf-8") as f:
            check(json.load(f)["generation"] == 1, "第一次成功推送後，世代狀態檔記錄為 1")

        # 再觸發一次寫入，世代編號應該剛好 +1。
        push_event.clear()
        captured.clear()
        records_v3, _, message3, _ = meeting.save_knowledge_detail(
            workspace, records_v2, selector,
            meeting.display_knowledge_category("glossary"),
            "詞條A", "說明A－第二次修改", "人工確認",
            meeting.display_knowledge_status("active"), "", "all",
        )
        check(push_event.wait(timeout=2), "第二次寫入也觸發了背景推送")
        check(captured[0][0].endswith("/snapshots/2"), "世代編號對每一次觸發的寫入恰好遞增 1")

        # (c) 模擬 rag-system 逾時／無法連線：呼叫端函式仍必須正常回傳
        # （JSON 已經寫入成功），不能把例外丟回呼叫端；世代編號已經提前
        # 持久化，送出失敗也不會被重用。
        push_event.clear()
        captured.clear()

        recovered = threading.Event()

        def failing_put(url, **kwargs):
            if url.endswith("/snapshots/3"):
                push_event.set()
                raise rag_mirror_client.requests.exceptions.ConnectTimeout("模擬 rag-system 逾時")
            if url.endswith("/snapshots/4"):
                recovered.set()
                return FakeResponse()
            raise AssertionError(f"非預期的鏡像世代：{url}")

        rag_mirror_client.requests.put = failing_put
        records_v4, _, message4, _ = meeting.save_knowledge_detail(
            workspace, records_v3, selector,
            meeting.display_knowledge_category("glossary"),
            "詞條A", "說明A－第三次修改（模擬逾時）", "人工確認",
            meeting.display_knowledge_status("active"), "", "all",
        )
        check("✅" in message4, "rag-system 逾時／失敗不會讓 save_knowledge_detail() 失敗或拋出例外")
        check(push_event.wait(timeout=2), "確認背景執行緒真的嘗試呼叫了 requests.put")
        check(recovered.wait(timeout=5), "第一次送出逾時後，以新的世代重推")
        with open(state_path, "r", encoding="utf-8") as f:
            check(json.load(f)["generation"] == 4, "送出失敗的世代編號沒有被重用")

    finally:
        rag_mirror_client.KNOWLEDGE_BASE_DIR = original_kb_dir
        rag_mirror_client.RAG_MIRROR_ENABLED = original_enabled
        rag_mirror_client.RAG_MEETING_SYSTEM_KEY = original_key
        rag_mirror_client.requests.put = original_put
        for restore in reversed(restores):
            restore()
        temp.cleanup()


def test_rag_shadow_query_client():
    """Phase 3 Slice 2：對一小部分真實請求額外打一次 rag-system /query
    的 shadow query，純觀察用、不影響正式回應。"""
    for name in ("app", "admin_cli", "gateway", "user_portal"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import json

    import rag_shadow_query_client

    temp = tempfile.TemporaryDirectory()
    log_path = os.path.join(temp.name, "shadow.log")

    # rag_shadow_query_client 是 meeting-system 根目錄底下的獨立模組，不屬於
    # app 套件（刻意避免循環匯入，比照 rag_mirror_client.py），patch_meeting_attr()
    # 找不到它，這裡直接手動存回、還原它自己的模組級常數。
    original_enabled = rag_shadow_query_client.RAG_SHADOW_QUERY_ENABLED
    original_percent = rag_shadow_query_client.RAG_SHADOW_QUERY_SAMPLE_PERCENT
    original_log_path = rag_shadow_query_client.RAG_SHADOW_QUERY_LOG_PATH
    original_get = rag_shadow_query_client.requests.get
    original_post = rag_shadow_query_client.requests.post
    rag_shadow_query_client.RAG_SHADOW_QUERY_LOG_PATH = log_path

    def read_log_entries():
        if not os.path.exists(log_path):
            return []
        with open(log_path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    try:
        check(
            rag_shadow_query_client.classify({"a"}, {"a"}) == "match",
            "classify() 在local/remote id完全相同時回傳match",
        )
        check(
            rag_shadow_query_client.classify({"a", "b"}, {"a", "c"}) == "partial",
            "classify() 在local/remote id有交集但不完全相同時回傳partial",
        )
        check(
            rag_shadow_query_client.classify({"a"}, {"b"}) == "mismatch",
            "classify() 在local/remote id完全不同時回傳mismatch",
        )
        check(
            rag_shadow_query_client.classify(set(), set()) == "empty",
            "classify() 在local/remote都沒有任何id時回傳empty",
        )

        # (a) 旗標關閉：完全不應該有任何HTTP呼叫。
        rag_shadow_query_client.RAG_SHADOW_QUERY_ENABLED = False
        rag_shadow_query_client.RAG_SHADOW_QUERY_SAMPLE_PERCENT = 100
        get_calls = []
        rag_shadow_query_client.requests.get = lambda *a, **k: get_calls.append((a, k))
        scored = [(0.9, {"id": "r1"})]
        rag_shadow_query_client.maybe_shadow_query("示範", "query", scored, 3, 12.0, run_id="run-a")
        check(len(get_calls) == 0, "RAG_SHADOW_QUERY_ENABLED=false 時完全不會發出HTTP請求")

        # (b) 旗標開但沒抽中：RAG_SHADOW_QUERY_SAMPLE_PERCENT=0時，
        # random.randint(1,100)必定>0，永遠不會抽中。
        rag_shadow_query_client.RAG_SHADOW_QUERY_ENABLED = True
        rag_shadow_query_client.RAG_SHADOW_QUERY_SAMPLE_PERCENT = 0
        rag_shadow_query_client.maybe_shadow_query("示範", "query", scored, 3, 12.0, run_id="run-b")
        check(len(get_calls) == 0, "SAMPLE_PERCENT=0時必定不會抽中，不會發出HTTP請求")

        # (c) 旗標開且強制必中：真的開背景thread、呼叫/status+/query、
        # 寫出一行結構完整的log。
        class FakeStatusResponse:
            def raise_for_status(self):
                return None

            def json(self):
                return {"active_generation": 7, "latest_generation": {"generation": 7, "manifest_sha256": "abc123"}}

        class FakeQueryResponse:
            status_code = 200

            def json(self):
                return {
                    "matches": [{"external_ref": "r1", "score": 0.95, "chunk_index": 0, "content": "x", "metadata": {}}],
                    "active_generation": 7, "manifest_sha256": "abc123",
                    "embedding_model": "nomic-embed-text", "embedding_revision": 1,
                    "truncated": False, "query_ms": 10.0, "embedding_ms": 5.0,
                }

        # post_event只確認/query真的被呼叫；log_event才確認背景執行緒走完
        # 剩下組log／寫檔的步驟——只等post_event就讀檔會有競態，_log_event
        # 還沒真的執行完，檔案可能還沒寫進這一行。
        post_event = threading.Event()
        log_event = threading.Event()
        original_log_event_fn = rag_shadow_query_client._log_event

        def spy_log_event(entry):
            original_log_event_fn(entry)
            log_event.set()

        rag_shadow_query_client.RAG_SHADOW_QUERY_SAMPLE_PERCENT = 100
        rag_shadow_query_client.requests.get = lambda *a, **k: FakeStatusResponse()
        rag_shadow_query_client.requests.post = lambda *a, **k: (post_event.set(), FakeQueryResponse())[1]
        rag_shadow_query_client._log_event = spy_log_event

        rag_shadow_query_client.maybe_shadow_query("示範", "query", scored, 3, 12.0, run_id="run-c")
        check(post_event.wait(timeout=2), "強制必中時背景執行緒真的呼叫了/query")
        check(log_event.wait(timeout=2), "強制必中時背景執行緒真的寫出log")
        rag_shadow_query_client._log_event = original_log_event_fn

        entries = read_log_entries()
        check(len(entries) == 1, "一次成功的shadow query恰好寫出一行log")
        entry = entries[0]
        check(entry["run_id"] == "run-c", "log內容正確帶出呼叫端傳入的run_id")
        check(entry["state"] == "match", "local record id跟remote external_ref相同時分類為match")
        check(entry["local_ms"] == 12.0, "log內容正確記錄呼叫端傳入的local檢索耗時")
        check(entry["remote_ms"] is not None and entry["remote_embedding_ms"] == 5.0, "log內容正確記錄remote的耗時與embedding耗時")

        # (d) concurrency=1：兩個幾乎同時的呼叫搶同一把鎖，較慢的那個要記
        # skipped_busy、不是真的再發一次請求。用sleep讓第一個呼叫故意
        # 握著鎖久一點，製造出第二個呼叫一定會搶輸的時間窗。
        post_calls = []

        def slow_fake_post(*a, **k):
            post_calls.append((a, k))
            time.sleep(0.3)
            return FakeQueryResponse()

        rag_shadow_query_client.requests.post = slow_fake_post
        t1 = threading.Thread(target=rag_shadow_query_client._run_shadow_query, args=("示範", "query", [{"id": "r1", "score": 0.9}], 3, 12.0, "run-d1"))
        t1.start()
        time.sleep(0.05)  # 確保t1已經搶到鎖，t2晚一點才會真的搶輸
        t2 = threading.Thread(target=rag_shadow_query_client._run_shadow_query, args=("示範", "query", [{"id": "r1", "score": 0.9}], 3, 12.0, "run-d2"))
        t2.start()
        t1.join(timeout=3)
        t2.join(timeout=3)

        d_entries = [e for e in read_log_entries() if e["run_id"] in ("run-d1", "run-d2")]
        states = {e["run_id"]: e["state"] for e in d_entries}
        check(len(post_calls) == 1, "搶輸鎖的呼叫不會真的再發一次/query請求")
        check(states.get("run-d2") == "skipped_busy", "搶輸全域鎖的呼叫記錄skipped_busy，不是真的查詢")
        check(states.get("run-d1") == "match", "搶到鎖的呼叫正常完成並分類")
    finally:
        rag_shadow_query_client.RAG_SHADOW_QUERY_ENABLED = original_enabled
        rag_shadow_query_client.RAG_SHADOW_QUERY_SAMPLE_PERCENT = original_percent
        rag_shadow_query_client.RAG_SHADOW_QUERY_LOG_PATH = original_log_path
        rag_shadow_query_client.requests.get = original_get
        rag_shadow_query_client.requests.post = original_post
        temp.cleanup()


def test_iam_assertion_client():
    """Phase 4 Slice 1：iam_assertion_client.fetch_user_assertion()本身的
    行為——缺session_marker、連線失敗、central-iam回非200都要拋
    UserAssertionUnavailable（不能靜默回傳None，呼應fetch_session_marker
    既有的同一個設計原則），成功時回傳assertion字串且送出正確的POST
    body欄位。"""
    for name in ("app", "admin_cli", "gateway", "user_portal"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.chdir(MEETING_DIR)

    import iam_assertion_client

    # iam_assertion_client是meeting-system根目錄底下的獨立模組，不屬於app
    # 套件（刻意避免循環匯入，比照rag_mirror_client.py／rag_shadow_query_
    # client.py)，這裡直接手動存回、還原它自己的requests.post。
    original_post = iam_assertion_client.requests.post

    try:
        # (a) 缺session_marker：不應該發出任何HTTP請求就直接拋例外。
        post_calls = []
        iam_assertion_client.requests.post = lambda *a, **k: post_calls.append((a, k))
        try:
            iam_assertion_client.fetch_user_assertion("user-1", None)
            check(False, "缺session_marker應該拋UserAssertionUnavailable")
        except iam_assertion_client.UserAssertionUnavailable:
            check(len(post_calls) == 0, "缺session_marker時完全不會發出HTTP請求")

        # (b) 連線失敗：requests.RequestException要轉成UserAssertionUnavailable。
        import requests

        def raise_connection_error(*a, **k):
            raise requests.RequestException("boom")

        iam_assertion_client.requests.post = raise_connection_error
        try:
            iam_assertion_client.fetch_user_assertion("user-1", "marker-1")
            check(False, "連線失敗應該拋UserAssertionUnavailable")
        except iam_assertion_client.UserAssertionUnavailable:
            check(True, "central-iam連線失敗時拋UserAssertionUnavailable，不是未捕捉的requests例外")

        # (c) 非200：central-iam拒絕核發（例如session_marker不符）要拋例外。
        class FakeResponse401:
            status_code = 401
            text = "使用者登入狀態已失效"

        iam_assertion_client.requests.post = lambda *a, **k: FakeResponse401()
        try:
            iam_assertion_client.fetch_user_assertion("user-1", "marker-1")
            check(False, "central-iam回401時應該拋UserAssertionUnavailable")
        except iam_assertion_client.UserAssertionUnavailable:
            check(True, "central-iam回非200時拋UserAssertionUnavailable")

        # (d) 成功：回傳assertion字串，且POST body帶對正確的欄位。
        captured = {}

        class FakeResponse200:
            status_code = 200

            def json(self):
                return {"assertion": "fake-jwt-token", "expires_in": 300}

        def fake_post(url, data=None, timeout=None):
            captured["url"] = url
            captured["data"] = data
            return FakeResponse200()

        iam_assertion_client.requests.post = fake_post
        result = iam_assertion_client.fetch_user_assertion("user-1", "marker-1", audience="rag-system")
        check(result == "fake-jwt-token", "核發成功時回傳assertion字串")
        check(captured["url"].endswith("/api/user-assertion"), "打到正確的central-iam端點")
        check(
            captured["data"] == {
                "client_id": iam_assertion_client.CLIENT_ID, "client_secret": iam_assertion_client.CLIENT_SECRET,
                "user_id": "user-1", "session_marker": "marker-1", "audience": "rag-system",
            },
            "POST body帶對client_id/client_secret/user_id/session_marker/audience",
        )
    finally:
        iam_assertion_client.requests.post = original_post


def test_rag_knowledge_write_api():
    """Phase 2b Slice 2：rag-system 反向寫入代理呼叫的三支內部 API
    （POST/PATCH/DELETE /meeting/api/internal/knowledge/...）。RAG_MIRROR_ENABLED
    刻意保持關閉（預設狀態）——這個測試只驗證寫入 API 本身（金鑰驗證、
    id→selector 轉換、稽核歸屬、JSON 真的被改到），鏡像推送本身的行為已經
    由上面的 test_rag_mirror_push() 涵蓋。這裡確認同步關閉時仍回報正本結果，
    generation 為 null 且訊息註明無法確認同步。"""
    for name in ("app", "admin_cli", "gateway", "user_portal"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import json

    import admin_audit_logger
    import gateway
    import rag_mirror_client

    meeting = gateway.meeting_admin_app
    temp = tempfile.TemporaryDirectory()

    def fake_embedding(text, model, host, api_key=None, timeout=60):
        return [float(len(text))]

    knowledge_base_dir = os.path.join(temp.name, "knowledge_base")
    restores = [
        patch_meeting_attr(meeting, "KNOWLEDGE_BASE_DIR", knowledge_base_dir),
        patch_meeting_attr(meeting, "call_ollama_embeddings", fake_embedding),
        patch_meeting_attr(meeting, "MEETING_KNOWLEDGE_WRITE_API_KEY", "test-write-key"),
    ]
    original_kb_dir = rag_mirror_client.KNOWLEDGE_BASE_DIR
    rag_mirror_client.KNOWLEDGE_BASE_DIR = knowledge_base_dir
    audit_log_path = os.path.join(temp.name, "admin_audit.log")
    # admin_audit_logger 是 meeting-system 根目錄底下的獨立模組（不屬於 app
    # 套件），跟 rag_mirror_client 一樣 patch_meeting_attr() 找不到它，直接
    # 手動存回/還原它自己的模組級常數。
    original_audit_log_path = admin_audit_logger.AUDIT_LOG_PATH
    admin_audit_logger.AUDIT_LOG_PATH = audit_log_path

    workspace = "rag_write_api_ws"
    client = TestClient(gateway.gateway)
    base = f"/meeting/api/internal/knowledge/{workspace}"
    valid_payload = {
        "category": "詞彙", "term": "測試詞條", "definition": "測試說明",
        "confidence": "人工確認", "status": "啟用", "reviewer_note": "",
        "acting_admin": "rag_admin1",
    }

    try:
        meeting.save_structured_knowledge(workspace, [])

        # (a) 沒帶金鑰／帶錯金鑰一律 401，不管哪個動作。
        check(client.post(base, json=valid_payload).status_code == 401, "沒帶 X-Internal-Api-Key 時新增知識回 401")
        wrong_headers = {"X-Internal-Api-Key": "wrong-key"}
        check(client.post(base, json=valid_payload, headers=wrong_headers).status_code == 401, "帶錯金鑰時新增知識回 401")

        headers = {"X-Internal-Api-Key": "test-write-key"}

        # (b) 缺 acting_admin 回 400。
        incomplete = dict(valid_payload)
        incomplete.pop("acting_admin")
        check(client.post(base, json=incomplete, headers=headers).status_code == 400, "缺 acting_admin 時新增知識回 400")

        # (c) 正常建立：JSON 真的寫入、稽核紀錄正確歸屬、鏡像關閉時
        # generation 為 null 且訊息註明無法確認同步狀態。
        r = client.post(base, json=valid_payload, headers=headers)
        check(r.status_code == 200, f"正常帶金鑰＋acting_admin 新增知識成功：{r.text}")
        body = r.json()
        check(
            body["generation"] is None and "無法確認" in body["message"],
            "RAG_MIRROR_ENABLED 關閉時 generation 為 null 且訊息註明無法確認同步狀態",
        )

        records = meeting.load_structured_knowledge(workspace)
        check(
            any(rec.get("term") == "測試詞條" and rec.get("definition") == "測試說明" for rec in records),
            "新增知識的 API 呼叫真的把記錄寫進 structured_knowledge.json",
        )
        record_id = next(rec["id"] for rec in records if rec.get("term") == "測試詞條")

        with open(audit_log_path, "r", encoding="utf-8") as f:
            audit_lines = [json.loads(line) for line in f if line.strip()]
        check(
            any(entry["username"] == "rag_admin1" and entry["action"] == "rag_proxied_create" for entry in audit_lines),
            "稽核紀錄正確歸屬給 acting_admin，不是服務帳號",
        )

        # (d) 修改：record_id 正確轉換成既有函式需要的 selector，內容真的被改掉。
        update_payload = dict(valid_payload, definition="已修改的說明", acting_admin="rag_admin2")
        r = client.patch(f"{base}/{record_id}", json=update_payload, headers=headers)
        check(r.status_code == 200, f"修改知識成功：{r.text}")
        records = meeting.load_structured_knowledge(workspace)
        updated = next(rec for rec in records if rec["id"] == record_id)
        check(updated["definition"] == "已修改的說明", "PATCH 真的改到指定的記錄")

        # (e) 找不到的 record_id 回 404（新增/修改/刪除都共用同一套
        # id→selector 轉換，這裡只需驗證一次）。
        r = client.patch(f"{base}/not-a-real-id", json=valid_payload, headers=headers)
        check(r.status_code == 404, "PATCH 不存在的 record_id 回 404")

        # (f) 刪除：記錄真的消失，稽核紀錄正確記錄是誰刪的。DELETE 帶 body
        # 要用 client.request()——Starlette TestClient 的 .delete() 捷徑
        # 跟 httpx 自己的一樣不支援 json 參數。
        r = client.request("DELETE", f"{base}/{record_id}", json={"acting_admin": "rag_admin3"}, headers=headers)
        check(r.status_code == 200, f"刪除知識成功：{r.text}")
        records = meeting.load_structured_knowledge(workspace)
        check(not any(rec["id"] == record_id for rec in records), "DELETE 真的把記錄從 structured_knowledge.json 移除")
        with open(audit_log_path, "r", encoding="utf-8") as f:
            audit_lines = [json.loads(line) for line in f if line.strip()]
        check(
            any(entry["username"] == "rag_admin3" and entry["action"] == "rag_proxied_delete" for entry in audit_lines),
            "刪除操作的稽核紀錄正確歸屬給 acting_admin",
        )
    finally:
        rag_mirror_client.KNOWLEDGE_BASE_DIR = original_kb_dir
        admin_audit_logger.AUDIT_LOG_PATH = original_audit_log_path
        for restore in reversed(restores):
            restore()
        temp.cleanup()


def _template_test_clusters() -> dict:
    return {"core_topics": [
        {
            "topic": "年度設備採購預算",
            "confirmed_facts": ["總預算上限為 480 萬元", {"item": "伺服器汰換優先", "reason": "保固到期"}],
            "decisions": ["採購案以 480 萬元為上限"],
            "action_items": [
                {"item": "取得三家報價", "owner": "資訊部", "contact_target": "廠商窗口", "related_units": ["採購部", "財務部"],
                 "deadline": "2026-10-20", "notes": "含三年保固"},
                {"item": "待確認", "owner": "待確認", "deadline": "未依逐字稿提及", "notes": "無明確行動語句作為依據"},
            ],
        },
        {"topic": "教育訓練安排", "confirmed_facts": ["十月第三週辦理資安課程"], "decisions": ["課程線上與實體並行"],
         "action_items": [{"item": "確認講師檔期", "owner": "人資部", "deadline": "未依逐字稿提及"}]},
        {"topic": "沒有任何內容的議題", "confirmed_facts": [], "decisions": [], "action_items": []},
    ]}


def _template_section(document, start_heading, end_heading):
    """body 裡兩個章節標題之間的所有元素（段落與表格），回傳 (tag, 文字, element)。"""
    from docx.text.paragraph import Paragraph

    # 不能用 lxml 的 itertext()：python-docx 的自訂元素類別會讓同一段文字被
    # 段落、run、文字節點各收集一次，標題會變成重複三遍。
    found, collecting = [], False
    for child in document.element.body.iterchildren():
        tag = child.tag.split("}")[1]
        text = Paragraph(child, document).text.strip() if tag == "p" else ""
        if tag == "p" and text == start_heading:
            collecting = True
            continue
        if tag == "p" and text == end_heading:
            break
        if collecting:
            found.append((tag, text, child))
    return found


def test_docx_template_export():
    """公司「會議紀錄範本」填寫：直接測真正的 docx_template_export（用專案內附的
    真範本、把產出的 .docx 讀回來檢查），不重新實作任何邏輯。"""
    import io
    import zipfile

    from docx import Document
    from docx.oxml.ns import qn

    for name in ("app", "admin_cli"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.chdir(MEETING_DIR)
    import docx_template_export as export

    # ---- 資料整理（純函式）----
    content = export.extract_minutes_content(_template_test_clusters())
    check([t["name"] for t in content["topics"]] == ["年度設備採購預算", "教育訓練安排", "沒有任何內容的議題"], "議題名稱依序取出")
    check(content["topics"][0]["facts"][1] == "item: 伺服器汰換優先；reason: 保固到期", "dict 型別的已確認事項不會遺失或讓匯出失敗")
    check(content["decisions"] == ["採購案以 480 萬元為上限", "課程線上與實體並行"], "各議題的決議合併成一份清單")
    check(len(content["action_rows"]) == 2, "「待確認/待確認」佔位列不算待追蹤事項")
    check(
        content["action_rows"][0] == ["取得三家報價\n備註：接洽對象：廠商窗口；相關單位：採購部、財務部；含三年保固", "資訊部", "2026-10-20"],
        "接洽對象／相關單位／備註併進事項說明，不丟失",
    )
    check(content["action_rows"][1][2] == "", "「未依逐字稿提及」的期限留白，不印在正式格式裡")
    check(export.extract_minutes_content({}) == {"topics": [], "decisions": [], "action_rows": []}, "空的 cluster 不會出錯")

    # ---- 填範本 ----
    data = export.build_minutes_from_template("第四季協調會議", "2026/10/06", _template_test_clusters(), "楊小明")
    document = Document(io.BytesIO(data))
    info = next(t for t in document.tables if t.rows[0].cells[0].text.strip() == "會議名稱")
    check(info.rows[0].cells[1].text == "第四季協調會議", "會議名稱填入基本資訊表")
    check(info.rows[1].cells[1].text == "2026年10月06日", "會議日期（斜線格式）轉成範本的「xxxx年xx月xx日」")
    check("xx:xx" in info.rows[1].cells[3].text and info.rows[2].cells[1].text.strip() == "xxx", "逐字稿沒有的會議時間／地點維持範本原樣")
    check(any(p.text.strip() == "紀錄人：楊小明" for p in document.paragraphs), "紀錄人欄位填入使用者姓名")
    check(any(p.text.strip().startswith("主席：姓名") for p in document.paragraphs), "主席維持範本原樣（系統無從得知）")

    issues = next(t for t in document.tables if [c.text.strip() for c in t.rows[0].cells][1:2] == ["議題內容"])
    check([[c.text for c in r.cells][:2] for r in issues.rows[1:]] == [["1", "年度設備採購預算"], ["2", "教育訓練安排"], ["3", "沒有任何內容的議題"]], "討論議題表每個議題一列、編號依序")

    summary = _template_section(document, "二、討論過程摘要", "三、決議事項")
    check(
        [text for tag, text, _ in summary] == [
            "年度設備採購預算", "總預算上限為 480 萬元", "item: 伺服器汰換優先；reason: 保固到期",
            "教育訓練安排", "十月第三週辦理資安課程", "沒有任何內容的議題",
        ],
        "討論摘要：每個議題一個列點，已確認事項是底下的小標",
    )
    check(all(tag == "p" for tag, _, _ in summary), "範本裡的示範表格與示範文字（列點1／小標1／表格1）已清除")
    num_ids = [el.find(qn("w:pPr")).find(qn("w:numPr")).find(qn("w:numId")).get(qn("w:val")) for _, _, el in summary]
    check(num_ids[0] == num_ids[3] == num_ids[5] and num_ids[1] == num_ids[2] == num_ids[4] and num_ids[0] != num_ids[1],
          "議題用同一個編號清單（連號）、小標用範本的圓點清單")

    decisions = _template_section(document, "三、決議事項", "四、待追蹤事項")
    check([text for _, text, _ in decisions] == ["採購案以 480 萬元為上限", "課程線上與實體並行"], "決議事項依序列出")

    actions = next(t for t in document.tables if [c.text.strip() for c in t.rows[0].cells][1:2] == ["事項說明"])
    check(
        [[c.text for c in r.cells] for r in actions.rows[1:]] == [
            ["1", "取得三家報價\n備註：接洽對象：廠商窗口；相關單位：採購部、財務部；含三年保固", "資訊部", "2026-10-20"],
            ["2", "確認講師檔期", "人資部", ""],
        ],
        "待追蹤事項表：編號、事項說明、負責單位、日期",
    )
    signoff = next(t for t in document.tables if any(c.text.strip().startswith("董事長") for c in t.rows[0].cells))
    check(signoff.rows[0].cells[5].text == "楊小明\n2026.10.06", "簽核欄的紀錄人與日期填入")

    # ---- 範本本身的格式保留 ----
    body_xml = zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode("utf-8")
    para_ids = re.findall(r'w14:paraId="([0-9A-F]+)"', body_xml)
    check(len(para_ids) == len(set(para_ids)), "複製出來的段落／列沒有重複的 w14:paraId")
    template_zip, output_zip = zipfile.ZipFile(export.TEMPLATE_PATH), zipfile.ZipFile(io.BytesIO(data))
    template_media = [name for name in template_zip.namelist() if name.startswith("word/media/")]
    check(
        template_media and all(name in output_zip.namelist() and output_zip.read(name) == template_zip.read(name) for name in template_media),
        "公司信頭 logo 圖片與範本逐位元相同、沒有被丟掉或重新壓縮",
    )
    check(
        len(document.paragraphs[0]._p.findall(".//" + qn("w:drawing"))) == 1 and document.paragraphs[0].text.strip() == "示範科技股份有限公司",
        "信頭段落（logo＋公司名稱）原樣保留在文件最上方",
    )
    sample_run = issues.rows[1].cells[1]._tc.find(qn("w:p")).find(qn("w:r"))
    fonts = sample_run.find(qn("w:rPr")).find(qn("w:rFonts"))
    check(
        fonts.get(qn("w:ascii")) == "Times New Roman" and sample_run.find(qn("w:rPr")).find(qn("w:sz")).get(qn("w:val")) == "28",
        "原本空白的儲存格填字後沿用範本的字型與字級",
    )

    # ---- 會議地點／主席（上傳表單選填）----
    located = Document(io.BytesIO(export.build_minutes_from_template(
        "x", "2026/10/06", {}, "楊小明", meeting_location="3 樓大會議室", meeting_chair="王大明 總經理",
    )))
    located_info = next(t for t in located.tables if t.rows[0].cells[0].text.strip() == "會議名稱")
    check(located_info.rows[2].cells[1].text == "3 樓大會議室", "會議地點填入基本資訊表")
    chair_paragraph = next(p for p in located.paragraphs if p.text.strip().startswith("主席："))
    check(chair_paragraph.text.strip() == "主席：王大明 總經理", "主席填入，範本的「姓名 職稱」提示被取代")
    check(
        all(run.font.underline for run in chair_paragraph.runs[1:]) and chair_paragraph.runs[0].text == "主席：",
        "主席的填空文字沿用範本的底線格式，標籤本身不變",
    )
    check(any(p.text.strip() == "紀錄人：楊小明" for p in located.paragraphs), "填主席不影響紀錄人欄位")

    # ---- 空內容與日期缺漏 ----
    empty = Document(io.BytesIO(export.build_minutes_from_template("", "", {}, "")))
    empty_actions = next(t for t in empty.tables if [c.text.strip() for c in t.rows[0].cells][1:2] == ["事項說明"])
    check([c.text for c in empty_actions.rows[1].cells] == ["", "無", "", ""], "沒有待辦時顯示一列「無」")
    check(
        [text for _, text, _ in _template_section(empty, "三、決議事項", "四、待追蹤事項")] == ["無明確決議事項。"],
        "沒有決議時顯示「無明確決議事項。」",
    )
    empty_info = next(t for t in empty.tables if t.rows[0].cells[0].text.strip() == "會議名稱")
    check("xxxx" in empty_info.rows[1].cells[1].text, "沒有會議日期時保留範本的日期欄位原樣")

    # ---- 範本被改壞時要明確報錯，不能悄悄產出缺章節的文件 ----
    temp = tempfile.TemporaryDirectory()
    try:
        broken_path = os.path.join(temp.name, "broken.docx")
        broken = Document(export.TEMPLATE_PATH)
        for paragraph in broken.paragraphs:
            if paragraph.text.strip() == "三、決議事項":
                paragraph.runs[0].text = "三、結論"
                for extra in paragraph.runs[1:]:
                    extra.text = ""
        broken.save(broken_path)
        try:
            export.build_minutes_from_template("x", "", {}, "", template_path=broken_path)
            check(False, "章節標題被改掉時應該報錯")
        except ValueError as exc:
            check("三、決議事項" in str(exc), f"範本缺章節時 ValueError 指出缺哪一個：{exc}")
        try:
            export.build_minutes_from_template("x", "", {}, "", template_path=os.path.join(temp.name, "missing.docx"))
            check(False, "範本檔不存在時應該報錯")
        except FileNotFoundError as exc:
            check("missing.docx" in str(exc), "範本檔不存在時丟 FileNotFoundError（不是 python-docx 自己的例外型別）")
        not_a_docx = os.path.join(temp.name, "not-a-docx.docx")
        with open(not_a_docx, "w", encoding="utf-8") as f:
            f.write("this is not a zip file")
        try:
            export.build_minutes_from_template("x", "", {}, "", template_path=not_a_docx)
            check(False, "不是有效 .docx 的檔案應該報錯")
        except FileNotFoundError:
            check(True, "範本檔損壞（不是有效 .docx）同樣轉成 FileNotFoundError，路由可以統一處理")
    finally:
        temp.cleanup()


_TEMPLATE_TEST_MINUTES = """# 正式會議紀錄

## 會議主題
年度設備採購與教育訓練

## 會議時間與出席人員
逐字稿未提及

## 會議摘要
本次會議確認年度設備採購預算上限，並安排第四季資安教育訓練。

## 已確認事項
1. 總預算上限為 480 萬元。
2. 伺服器汰換優先。

## 合理推論事項
1. 廠商可能於月底前報價，信心中。

## 主要討論事項
### 年度設備採購
- 討論三家廠商報價比較方式
- 伺服器保固即將到期
### 教育訓練安排
- 十月第三週辦理資安課程
  - 線上與實體並行

## 決議事項
- **採購案以 480 萬元為上限**

## 待辦事項
| 項目 | 負責人 | 期限 | 備註 |
| -- | --- | -- | -- |
| 取得三家報價 | 資訊部 | 2026-10-20 | 含三年保固 |
| 待確認 | 待確認 | 未依逐字稿提及 | 無明確行動語句作為依據 |

## 待確認事項
- 是否需要董事會核准？

## 疑似語音辨識錯誤或雜訊
- 城市馬

## 後續建議
1. 建議提早詢價。
"""


def test_docx_template_export_from_minutes():
    """範本內容以結果頁的會議紀錄（meeting_minutes.md）為主：會議摘要、主要討論
    事項、已確認事項、決議都要進 Word；AI 推論／待確認／雜訊／建議不能進正式格式；
    cluster 沒內容（JSON 解析失敗）時議題與待辦改從會議紀錄取。"""
    import io

    from docx import Document

    sys.path.insert(0, str(MEETING_DIR))
    os.chdir(MEETING_DIR)
    import docx_template_export as export

    # ---- cluster 解析失敗（core_topics 空），只剩會議紀錄 ----
    failed_cluster = {"core_topics": [], "pending_questions": ["topic_clusters JSON 解析失敗"], "markdown_summary": "..."}
    content = export.compose_template_content(failed_cluster, _TEMPLATE_TEST_MINUTES)
    check(content["title"] == "年度設備採購與教育訓練", "會議主題取自會議紀錄")
    check(content["issues"] == ["年度設備採購", "教育訓練安排"], f"cluster 沒有議題時，議題改用主要討論事項的小標：{content['issues']}")
    check(
        content["summary_groups"] == [
            ("會議摘要", ["本次會議確認年度設備採購預算上限，並安排第四季資安教育訓練。"]),
            ("主要討論事項", [
                "年度設備採購\n討論三家廠商報價比較方式\n伺服器保固即將到期",
                "教育訓練安排\n十月第三週辦理資安課程\n線上與實體並行",
            ]),
            ("已確認事項", ["總預算上限為 480 萬元。", "伺服器汰換優先。"]),
        ],
        f"討論過程摘要依序放會議摘要、主要討論事項（### 小標底下的內容併進同一條）、已確認事項：{content['summary_groups']}",
    )
    check(content["decisions"] == ["採購案以 480 萬元為上限"], "決議取自會議紀錄，粗體記號去掉")
    check(
        content["action_rows"] == [["取得三家報價\n備註：含三年保固", "資訊部", "2026-10-20"]],
        f"cluster 沒有待辦時，待辦改從會議紀錄的表格取，佔位列略過：{content['action_rows']}",
    )
    everything = repr(content)
    check(
        all(text not in everything for text in ("廠商可能於月底前報價", "董事會核准", "城市馬", "建議提早詢價", "逐字稿未提及")),
        "合理推論、待確認、疑似雜訊、後續建議與「逐字稿未提及」都不進正式格式",
    )

    # ---- cluster 有內容時：議題名稱與結構化待辦以 cluster 為準 ----
    content = export.compose_template_content(_template_test_clusters(), _TEMPLATE_TEST_MINUTES)
    check(content["issues"] == ["年度設備採購預算", "教育訓練安排", "沒有任何內容的議題"], "cluster 有議題時議題表用 cluster 的議題名稱")
    check(len(content["action_rows"]) == 2 and content["action_rows"][0][1] == "資訊部", "cluster 有待辦時用 cluster 的結構化待辦（含接洽對象／相關單位）")
    check(content["summary_groups"][0][0] == "會議摘要", "有會議紀錄時討論過程摘要仍以會議紀錄為主")

    # ---- 佔位句 ----
    placeholder_minutes = "## 會議摘要\n逐字稿未提及\n\n## 決議事項\n無明確決議事項。\n\n## 已確認事項\n- 沒有反對意見，通過預算案\n"
    content = export.compose_template_content({}, placeholder_minutes)
    check(content["decisions"] == [], "「無明確決議事項。」是佔位句，不算決議")
    check(content["summary_groups"] == [("已確認事項", ["沒有反對意見，通過預算案"])], "以「沒有」開頭但有實際內容的句子不會被當成佔位句濾掉")
    check(export.compose_template_content({}, "")["summary_groups"] == [], "沒有會議紀錄也沒有 cluster 時不會出錯")

    # ---- 實際填進範本 ----
    data = export.build_minutes_from_template("", "2026/10/06", failed_cluster, "楊小明", minutes_markdown=_TEMPLATE_TEST_MINUTES)
    document = Document(io.BytesIO(data))
    info = next(t for t in document.tables if t.rows[0].cells[0].text.strip() == "會議名稱")
    check(info.rows[0].cells[1].text == "年度設備採購與教育訓練", "上傳時沒填會議名稱，用會議紀錄的會議主題")
    summary = [text for _, text, _ in _template_section(document, "二、討論過程摘要", "三、決議事項")]
    check(
        summary[:3] == ["會議摘要", "本次會議確認年度設備採購預算上限，並安排第四季資安教育訓練。", "主要討論事項"]
        and "已確認事項" in summary and "總預算上限為 480 萬元。" in summary,
        f"Word 的討論過程摘要有會議摘要、主要討論事項與已確認事項：{summary}",
    )
    check(
        [text for _, text, _ in _template_section(document, "三、決議事項", "四、待追蹤事項")] == ["採購案以 480 萬元為上限"],
        "Word 的決議事項來自會議紀錄",
    )
    actions = next(t for t in document.tables if [c.text.strip() for c in t.rows[0].cells][1:2] == ["事項說明"])
    check(
        [[c.text for c in r.cells] for r in actions.rows[1:]] == [["1", "取得三家報價\n備註：含三年保固", "資訊部", "2026-10-20"]],
        "Word 的待追蹤事項來自會議紀錄的待辦表格",
    )
    issues = next(t for t in document.tables if [c.text.strip() for c in t.rows[0].cells][1:2] == ["議題內容"])
    check([[c.text for c in r.cells][:2] for r in issues.rows[1:]] == [["1", "年度設備採購"], ["2", "教育訓練安排"]], "Word 的討論議題表有內容")


def test_download_file_names():
    """下載檔名：「會議日期_會議名稱[_標籤].副檔名」，例如 20261007_季末會議.docx。
    純函式（日期各種寫法、沒填日期的退路、特殊字元）加上使用者端每一個下載連結的實際檔名。"""
    import json

    for name in ("app", "admin_cli", "gateway", "user_portal", "routes_user"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway

    meeting = gateway.meeting_admin_app
    name_of = meeting.download_filename

    # ---- 日期 ----
    for written in ("2026/10/07", "2026-10-07", "2026.10.07", "20261007", "2026年10月7日", "2026/10/7", "2026-10-07 14:30"):
        check(name_of({"meeting_title": "季末會議", "meeting_date": written}, ".docx") == "20261007_季末會議.docx", f"會議日期寫成「{written}」都轉成 20261007")
    check(name_of({"meeting_title": "季末會議", "meeting_date": "", "started_at": "2026-10-05 11:51:52+08:00"}, ".docx") == "20261005_季末會議.docx", "沒填會議日期時，用開始分析的那一天")
    check(name_of({"meeting_title": "季末會議", "meeting_date": "下週三", "started_at": "2026-10-05 11:51:52+08:00"}, ".docx") == "20261005_季末會議.docx", "看不懂的日期文字也退回開始分析的那一天")
    check(name_of({"meeting_title": "季末會議", "meeting_date": "2026/13/45", "started_at": "2026-10-05 11:51:52+08:00"}, ".docx") == "20261005_季末會議.docx", "不存在的日期不會被當成日期")
    check(name_of({"meeting_title": "季末會議"}, ".docx") == "季末會議.docx", "完全沒有日期資訊時檔名不加日期")
    # ---- 會議名稱與標籤 ----
    check(name_of({"meeting_title": "Q3 檢討/規劃: 預算?", "meeting_date": "2026-10-07"}, ".docx") == "20261007_Q3_檢討_規劃__預算.docx", f"檔名不允許的字元換掉、空白變底線：{name_of({'meeting_title': 'Q3 檢討/規劃: 預算?', 'meeting_date': '2026-10-07'}, '.docx')}")
    check(name_of({"audio_file": "CRM調查.m4a", "meeting_date": "2026-10-07"}, ".docx") == "20261007_CRM調查.docx", "沒填會議名稱時用音檔名稱（去掉副檔名）")
    check(name_of({}, ".docx") == "meeting.docx", "什麼資訊都沒有時用 meeting")
    check(name_of({"meeting_title": "季末會議", "meeting_date": "2026-10-07"}, ".docx", "AI議題") == "20261007_季末會議_AI議題.docx", "標籤接在會議名稱後面")
    check(len(name_of({"meeting_title": "長" * 200, "meeting_date": "2026-10-07"}, ".docx")) <= len("20261007_") + 60 + len(".docx"), "太長的會議名稱截短")

    # ---- 實際下載 ----
    temp = tempfile.TemporaryDirectory()
    originals = (meeting.load_run_status_payload, meeting.resolve_user_history_run, meeting.load_latest_run_outputs)
    try:
        results_dir = os.path.join(temp.name, "results")
        os.makedirs(results_dir)
        for filename, content in (("transcript.txt", "原始"), ("cleaned_transcript.txt", "整理後"), ("topic_clusters.md", "議題"), ("meeting_minutes.md", "# 正式會議紀錄\n\n## 決議事項\n- 通過"), ("chunk_summaries.md", "分段")):
            with open(os.path.join(results_dir, filename), "w", encoding="utf-8") as f:
                f.write(content)
        with open(os.path.join(results_dir, "topic_clusters.json"), "w", encoding="utf-8") as f:
            json.dump(_template_test_clusters(), f, ensure_ascii=False)
        metadata = {"meeting_title": "季末會議", "meeting_date": "2026/10/07", "results_dir": results_dir, "run_id": "run-1"}
        meeting.load_run_status_payload = lambda username="": dict(metadata)
        meeting.resolve_user_history_run = lambda run_id, owner: dict(metadata) if run_id == "run-1" else None
        # load_latest_run_outputs 在自己的模組裡呼叫 load_run_status_payload，換掉 meeting 上的名稱管不到它
        meeting.load_latest_run_outputs = lambda owner_username="": meeting.load_run_outputs_from_dir(results_dir, dict(metadata))

        client = TestClient(gateway.gateway)
        client.cookies.set("meeting_session", gateway.sign_data({"sub": "77777777-7777-7777-7777-777777777777", "username": "name_user", "name": "楊小明", "roles": ["meeting:user"], "exp": int(time.time()) + 300}))
        expected = {
            "meeting_minutes_template.docx": "20261007_季末會議.docx",
            "meeting_minutes_ai_suggestions.docx": "20261007_季末會議_AI議題.docx",
            "meeting_minutes.docx": "20261007_季末會議_會議紀錄正式稿.docx",
            "cleaned_transcript.txt": "20261007_季末會議_逐字稿.txt",
            "chunk_summaries.md": "20261007_季末會議_分段摘要.md",
            "transcript.txt": "20261007_季末會議_原始逐字稿.txt",
            "topic_clusters.md": "20261007_季末會議_議題分析.md",
            "meeting_minutes.md": "20261007_季末會議_會議紀錄.md",
        }
        for base in ("/meeting/user/download", "/meeting/user/history/run-1/download"):
            where = "最新一次" if base.endswith("/download") and "history" not in base else "歷史紀錄"
            for filename, want in expected.items():
                r = client.get(f"{base}/{filename}")
                disposition = r.headers.get("content-disposition", "")
                got = unquote(disposition.split("filename*=utf-8''", 1)[1]) if "filename*=utf-8''" in disposition else disposition
                check(r.status_code == 200 and got == want, f"{where}／{filename} 下載檔名是「{want}」：{r.status_code} {got}")
        names = list(expected.values())
        check(len(names) == len(set(names)), "同一場會議的各個下載檔案名稱彼此不重複")
    finally:
        meeting.load_run_status_payload, meeting.resolve_user_history_run, meeting.load_latest_run_outputs = originals
        temp.cleanup()


def test_kb_reminder_section():
    """結果頁「知識庫修正提醒」只列出系統實際改成知識庫寫法的地方：沒有勾選、沒有表單；
    沒有改任何東西就不顯示這個區塊；較早版本存下來的結果也能正確顯示。走真的 gateway 與簽名 cookie。"""
    import json

    for name in ("app", "admin_cli", "gateway", "user_portal", "routes_user", "routes_admin", "routes_api"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway

    meeting = gateway.meeting_admin_app
    originals = (meeting.resolve_user_history_run,)
    temp = tempfile.TemporaryDirectory()
    try:
        results_dir = os.path.join(temp.name, "results")
        os.makedirs(results_dir)
        for name, content in (("transcript.txt", "[00:00:00 - 00:00:05] 用 SEQUEL"), ("cleaned_transcript.txt", "[00:00:00 - 00:00:05] 用 SQL"), ("meeting_minutes.md", "# 正式會議紀錄")):
            with open(os.path.join(results_dir, name), "w", encoding="utf-8") as f:
                f.write(content)
        metadata = {"run_id": "run-1", "meeting_title": "季末會議", "meeting_date": "2026/10/07", "workspace": "示範", "results_dir": results_dir, "owner_username": "kb_user"}
        meeting.resolve_user_history_run = lambda run_id, owner: dict(metadata) if run_id == "run-1" and owner == "kb_user" else None

        def save(summary):
            with open(os.path.join(results_dir, "kb_assist.json"), "w", encoding="utf-8") as f:
                json.dump(summary, f, ensure_ascii=False)

        client = TestClient(gateway.gateway)
        client.cookies.set("meeting_session", gateway.sign_data({"sub": "88888888-8888-8888-8888-888888888888", "username": "kb_user", "name": "楊小明", "roles": ["meeting:user"], "exp": int(time.time()) + 300}))
        page = "/meeting/user/history/run-1"

        save({"version": 3, "items": [
            {"time": "00:00:12", "span": "SEQUEL", "term": "SQL", "kind": "alias", "context": "報表是用 SEQUEL 去撈 <b>資料</b>"},
            {"time": "00:03:41", "span": "Orocle", "term": "Oracle", "kind": "alias", "context": "從 Orocle 匯出"},
        ], "counts": {"changed": 2}})
        r = client.get(page)
        check(r.status_code == 200 and 'id="result-kb-assist"' in r.text and "知識庫修正提醒" in r.text, "有被系統改的詞：顯示「知識庫修正提醒」區塊")
        check("<strong>2</strong> 處已登錄的常見誤聽" in r.text and "SEQUEL → <strong>SQL</strong>" in r.text and "Orocle → <strong>Oracle</strong>" in r.text, "列出每一處：原本的寫法 → 知識庫的詞")
        check("報表是用 SEQUEL 去撈 &lt;b&gt;資料&lt;/b&gt;" in r.text, "原句有跳脫，不能夾帶 HTML")
        section = r.text.split('id="result-kb-assist"', 1)[1].split("</section>", 1)[0]
        check(not any(word in section for word in ("<form", "<input", "<button", "重新產生", "不再提示")), "只有提醒：沒有勾選、沒有表單、沒有按鈕")
        check("kb-revise" not in r.text and client.post(page + "/kb-revise", data={"shown": ["x"]}, follow_redirects=False).status_code in (404, 405), "已經沒有還原／重新產生的功能")
        check("請管理者到知識庫" in section, "說明怎麼避免某個詞被自動修正")

        save({"version": 3, "items": [], "counts": {"changed": 0}})
        check('id="result-kb-assist"' not in client.get(page).text, "沒有改任何東西就不顯示區塊")
        os.remove(os.path.join(results_dir, "kb_assist.json"))
        check('id="result-kb-assist"' not in client.get(page).text, "沒有校正紀錄也不顯示區塊")

        save({"version": 2, "items": [
            {"time": "00:00:52", "span": "人事", "term": "人資", "tier": "suggested", "applied": False, "context": "人事課一起寄"},
            {"time": "00:01:24", "span": "仁自", "term": "人資", "tier": "suggested", "applied": False, "blocked": True, "context": "同仁自己"},
        ], "counts": {"hits": 2}})
        check('id="result-kb-assist"' not in client.get(page).text, "第二版的結果：只有建議、沒有系統改的，不顯示（建議不列）")
        save({"version": 2, "items": [
            {"time": "00:00:12", "span": "SEQUEL", "term": "SQL", "tier": "certain", "applied": True, "context": "用 SEQUEL"},
            {"time": "00:00:30", "span": "Orocle", "term": "Oracle", "tier": "suggested", "applied": True, "context": "使用者自己套用的建議"},
        ]})
        section = client.get(page).text.split('id="result-kb-assist"', 1)[1].split("</section>", 1)[0]
        check("<strong>1</strong> 處" in section and "SEQUEL" in section and "使用者自己套用" not in section, "第二版的結果：只列系統自己改的")
        save({"generated_at": "x", "hits": [
            {"time": "00:00:12", "span": "代辦事項", "term": "待辦事項", "status": "已修正"},
            {"time": "00:07:20", "span": "清達", "term": "示範", "status": "未修正"},
        ], "repairs": [{"time": "00:00:12", "original": "a", "revised": "b", "basis": "c"}], "counts": {}})
        section = client.get(page).text.split('id="result-kb-assist"', 1)[1].split("</section>", 1)[0]
        check("代辦事項 → <strong>待辦事項</strong>" in section and "清達" not in section and "語句修補" not in section, "第一版的結果：只列「已修正」的，不再顯示未修正與語句修補")
    finally:
        meeting.resolve_user_history_run, = originals
        temp.cleanup()


def test_final_minutes_routes():
    """結果頁「繳交最終版會議記錄」：表單、繳交（各種格式與拒絕情境）、學習狀態顯示、只有擁有者能繳交；
    管理者在知識庫頁面看到學到的寫法並可停用／刪除。背景學習換成記錄呼叫的假函式，走真的 gateway 與簽名 cookie。"""
    import io
    import json

    from docx import Document

    for name in ("app", "admin_cli", "gateway", "user_portal", "routes_user", "routes_admin", "routes_api"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway

    meeting = gateway.meeting_admin_app
    learning = sys.modules[meeting.load_submission.__module__]
    originals = {
        "resolve_user_history_run": meeting.resolve_user_history_run, "start_learning": meeting.start_learning,
        "style_path": meeting.style_path, "sync_to_rag_async": meeting.sync_to_rag_async,
        "MINUTES_STYLE_LEARNING_ENABLED": meeting.MINUTES_STYLE_LEARNING_ENABLED,
        "run_history_dir": learning.RUN_HISTORY_DIR, "load_run_status_payload": meeting.load_run_status_payload,
        "learning_style_path": learning.style_path,
    }
    temp = tempfile.TemporaryDirectory()
    try:
        run_history = os.path.join(temp.name, "run_history")
        results_dir = os.path.join(run_history, "run-1", "results")
        os.makedirs(results_dir)
        for name, content in (("meeting_minutes.md", "# 正式會議紀錄"), ("transcript.txt", "原始"), ("cleaned_transcript.txt", "整理後")):
            with open(os.path.join(results_dir, name), "w", encoding="utf-8") as f:
                f.write(content)
        metadata = {"run_id": "run-1", "meeting_title": "季末會議", "meeting_date": "2026/10/13", "workspace": "示範",
                    "results_dir": results_dir, "owner_username": "final_user", "stage": "8/8 完成", "progress_percent": 100}
        style_file = os.path.join(temp.name, "kb", "minutes_style.json")
        learning.RUN_HISTORY_DIR = run_history
        meeting.resolve_user_history_run = lambda run_id, owner: dict(metadata) if run_id == "run-1" and owner == "final_user" else None
        started = []
        meeting.start_learning = lambda run_id: started.append(run_id)
        meeting.load_run_status_payload = lambda username="": dict(metadata)
        meeting.style_path = lambda workspace=None: style_file
        learning.style_path = lambda workspace=None: style_file          # list_style_entries 在自己的模組裡呼叫 style_path
        synced = []
        meeting.sync_to_rag_async = lambda workspace: synced.append(workspace)

        client = TestClient(gateway.gateway)
        client.cookies.set("meeting_session", gateway.sign_data({"sub": "99999999-0000-0000-0000-000000000001", "username": "final_user", "name": "楊小明", "roles": ["meeting:user"], "exp": int(time.time()) + 300}))
        page, post_url = "/meeting/user/history/run-1", "/meeting/user/history/run-1/final-minutes"
        good_text = (
            "本次會議確認年度設備採購預算，並安排第四季資安教育訓練，由資訊部負責。決議事項如下，請各單位依時程辦理，並於下次會議回報進度。"
            "另請總務部於月底前提供場地與設備清單，供下次會議討論，特此紀錄。"
        )

        def post(filename, data, content_type="text/plain"):
            files = {"final_file": (filename, data, content_type)} if filename is not None else {}
            return client.post(post_url, files=files, follow_redirects=False)

        def notice_of(response):
            return unquote(parse_qs(urlparse(response.headers["location"]).query).get("final_notice", [""])[0])

        # ---- 還沒繳交：表單 ----
        r = client.get(page)
        section = r.text.split('id="result-final-minutes"', 1)[1].split("</section>", 1)[0] if 'id="result-final-minutes"' in r.text else ""
        check(r.status_code == 200 and "繳交最終版會議記錄" in r.text, "歷史結果頁有「繳交最終版會議記錄」區塊")
        check(f'action="{post_url}"' in section and 'enctype="multipart/form-data"' in section and 'name="final_file"' in section, "有上傳表單，送往這一場的網址")
        check("繳交修改後的最終版會議記錄，系統會學習你們的寫法。" in section and "目前繳交" not in section, "一句話說明用途、尚未繳交時沒有狀態")
        check(len(section.split("<form", 1)[0]) < 400, "說明文字很短（表單之前沒有一大段說明）")
        # 位置：放在最後（原始逐字稿之後）；入口只有右側「本頁內容」目錄的連結，下載區不另放按鈕
        order = [r.text.index(f'id="{name}"') for name in ("result-minutes", "result-topics", "result-cleaned-transcript", "result-raw-transcript", "result-final-minutes")]
        check(order == sorted(order), "「繳交最終版會議記錄」在原始逐字稿之後（最後一區）")
        nav = r.text.split('class="result-nav"', 1)[1].split("</nav>", 1)[0]
        check('href="#result-final-minutes"' in nav and "繳交最終版會議記錄" in nav, "右側「本頁內容」目錄有連結，連到這一區")
        downloads_block = r.text.split('class="result-downloads-block"', 1)[1]
        check("result-final-link" not in r.text and "繳交最終版</a>" not in downloads_block, "下載區沒有重複的「繳交最終版」按鈕")
        r = client.get(page + "?final_notice=%3Cb%3Ehi%3C%2Fb%3E")
        check("&lt;b&gt;hi" in r.text and "<b>hi" not in r.text, "提示文字會做跳脫")
        check(f'action="{post_url}"' in client.get("/meeting/user/results").text, "最新結果頁（沒有進行中的工作）也有表單")

        # ---- 繳交 ----
        r = post("最終版.txt", good_text.encode("utf-8"))
        check(r.status_code == 303 and "已收到「最終版.txt」" in notice_of(r), f"繳交成功並說明：{r.status_code} {notice_of(r)}")
        check(started == ["run-1"], "排進背景學習")
        record = json.load(open(os.path.join(run_history, "run-1", "final_submission.json"), encoding="utf-8"))
        check((record["state"], record["filename"], record["submitted_by"]) == ("learning", "最終版.txt", "final_user"), f"狀態紀錄：{record}")
        check(os.path.isfile(os.path.join(run_history, "run-1", "final_minutes", "最終版.txt")), "原始檔存在這場會議的資料夾裡")
        section = client.get(page).text.split('id="result-final-minutes"', 1)[1].split("</section>", 1)[0]
        check("學習中" in section and "最終版.txt" in section and 'name="final_file"' not in section, "學習中：顯示狀態、不能重複繳交")
        started.clear()
        r = post("再一次.txt", good_text.encode("utf-8"))
        check("還在學習中" in notice_of(r) and not started, "學習中再繳交會被擋下")

        # ---- 學習完成與重新繳交 ----
        record.update({"state": "learned", "rules": ["摘要使用書面語", "決議事項一律條列 <b>"], "summary": "摘要改成書面語"})
        json.dump(record, open(os.path.join(run_history, "run-1", "final_submission.json"), "w", encoding="utf-8"), ensure_ascii=False)
        with open(os.path.join(results_dir, "minutes_style_used.json"), "w", encoding="utf-8") as f:
            json.dump({"rules": ["日期寫成年月日"]}, f, ensure_ascii=False)
        section = client.get(page).text.split('id="result-final-minutes"', 1)[1].split("</section>", 1)[0]
        check("已學習" in section and "摘要使用書面語" in section and "決議事項一律條列 &lt;b&gt;" in section and "這次學到 <strong>2</strong>" in section, "學習完成：列出學到的寫法（有跳脫）")
        check("重新繳交" in section and 'name="final_file"' in section, "學習完成後可以重新繳交")
        check("參考了 1 條單位的寫作習慣" in section and "日期寫成年月日" in section, "列出這份會議紀錄產生時參考了哪些寫法")
        for state, label in (("nothing_new", "沒有新的寫法"), ("failed", "學習失敗")):
            record.update({"state": state, "message": "測試說明", "rules": []})
            json.dump(record, open(os.path.join(run_history, "run-1", "final_submission.json"), "w", encoding="utf-8"), ensure_ascii=False)
            check(label in client.get(page).text and "測試說明" in client.get(page).text, f"狀態「{label}」與說明")

        # ---- Word 檔也能繳交 ----
        document = Document()
        document.add_heading("會議紀錄", level=1)
        document.add_paragraph(good_text)
        buffer = io.BytesIO()
        document.save(buffer)
        started.clear()
        r = post("最終版.docx", buffer.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        check("已收到" in notice_of(r) and started == ["run-1"], "Word 檔可以繳交")

        # ---- 拒絕情境（先讓上一份學習結束，不然會先被「還在學習中」擋下）----
        record.update({"state": "failed", "message": "測試", "rules": []})
        json.dump(record, open(os.path.join(run_history, "run-1", "final_submission.json"), "w", encoding="utf-8"), ensure_ascii=False)
        started.clear()
        check("請先選擇" in notice_of(post(None, b"")), "沒選檔案")
        check("文字太少" in notice_of(post("短.txt", "太短".encode("utf-8"))), "內容太短")
        check("不是支援的" in notice_of(post("圖.png", b"\x89PNG" + b"0" * 300, "image/png")), "不支援的格式")
        check("不是純文字檔" in notice_of(post("壞.txt", b"\x00\x01\x02" * 100)) or "無法" in notice_of(post("壞.txt", b"\x00\x01\x02" * 100)), "損毀或無法讀取的檔案")
        check(not started, "被拒絕的都不會啟動學習")
        meeting.MINUTES_STYLE_LEARNING_ENABLED = False
        r = post("最終版.txt", good_text.encode("utf-8"))
        check("沒有開放繳交" in notice_of(r) and not started, "管理者關閉學習時不能繳交")
        closed = client.get(page).text
        check('id="result-final-minutes"' not in closed and "繳交最終版會議記錄" not in closed.split('class="result-nav"', 1)[1].split("</nav>", 1)[0], "關閉時結果頁不顯示這個區塊，目錄也沒有連結")
        meeting.MINUTES_STYLE_LEARNING_ENABLED = True

        # ---- 授權 ----
        r = client.post("/meeting/user/history/run-someone-elses/final-minutes", files={"final_file": ("a.txt", good_text.encode("utf-8"), "text/plain")}, follow_redirects=False)
        check(r.status_code == 404 and not started, "不屬於自己的紀錄回 404")
        anonymous = TestClient(gateway.gateway)
        r = anonymous.post(post_url, files={"final_file": ("a.txt", good_text.encode("utf-8"), "text/plain")}, follow_redirects=False)
        check(r.status_code != 200 and not started, "沒登入不能繳交")

        # ---- 管理者：檢視、停用、啟用、刪除 ----
        ms = meeting
        ms.upsert_entry(style_file, ms.new_entry("run-1", "final_user", "季末會議", ["摘要使用書面語", "決議事項一律條列"]))
        ms.upsert_entry(style_file, ms.new_entry("run-2", "amy", "週會", ["日期寫成年月日 <i>"]))
        admin = TestClient(gateway.gateway)
        admin.cookies.set("meeting_session", gateway.sign_data({"sub": "99999999-0000-0000-0000-000000000002", "username": "final_admin", "name": "管理者", "roles": ["meeting:user", "meeting:admin"], "exp": int(time.time()) + 300}))
        r = admin.get("/meeting/admin/knowledge-base?workspace=" + "示範")
        check(r.status_code == 200 and "會議紀錄寫作風格" in r.text and "季末會議" in r.text and "摘要使用書面語" in r.text, "管理者看得到每一場學到的寫法")
        check("日期寫成年月日 &lt;i&gt;" in r.text, "內容有跳脫")
        r = admin.post("/meeting/admin/knowledge-base/minutes-style/disable", data={"workspace": "示範", "entry_id": "run-1"}, follow_redirects=False)
        check(r.status_code == 303 and "已停用" in unquote(r.headers["location"]) and synced == ["示範"], "停用並同步 RAG")
        check(meeting.effective_rules(meeting.load_style(style_file)) == ["日期寫成年月日 <i>"], "停用的不再生效")
        r = admin.post("/meeting/admin/knowledge-base/minutes-style/enable", data={"workspace": "示範", "entry_id": "run-1"}, follow_redirects=False)
        check("已啟用" in unquote(r.headers["location"]) and len(synced) == 2, "重新啟用")
        r = admin.post("/meeting/admin/knowledge-base/minutes-style/delete", data={"workspace": "示範", "entry_id": "run-2"}, follow_redirects=False)
        check("已刪除" in unquote(r.headers["location"]) and len(synced) == 3, "刪除")
        r = admin.post("/meeting/admin/knowledge-base/minutes-style/delete", data={"workspace": "示範", "entry_id": "run-2"}, follow_redirects=False)
        check("找不到" in unquote(r.headers["location"]) and len(synced) == 3, "重複刪除說明找不到，也不重複同步")
        check(admin.post("/meeting/admin/knowledge-base/minutes-style/explode", data={"workspace": "示範", "entry_id": "run-1"}, follow_redirects=False).status_code == 404, "不認得的動作回 404")
        before = [entry["id"] for entry in meeting.load_style(style_file)["entries"]]
        r = client.post("/meeting/admin/knowledge-base/minutes-style/delete", data={"workspace": "示範", "entry_id": "run-1"}, follow_redirects=False)
        check([entry["id"] for entry in meeting.load_style(style_file)["entries"]] == before, "一般使用者不能刪除")
    finally:
        meeting.resolve_user_history_run = originals["resolve_user_history_run"]
        meeting.start_learning = originals["start_learning"]
        meeting.style_path = originals["style_path"]
        meeting.sync_to_rag_async = originals["sync_to_rag_async"]
        meeting.MINUTES_STYLE_LEARNING_ENABLED = originals["MINUTES_STYLE_LEARNING_ENABLED"]
        meeting.load_run_status_payload = originals["load_run_status_payload"]
        learning.style_path = originals["learning_style_path"]
        learning.RUN_HISTORY_DIR = originals["run_history_dir"]
        temp.cleanup()


def test_meeting_minutes_template_download():
    """公司範本 Word 的下載端點：最新一次／歷史紀錄兩個路由、授權、各種失敗情況。
    走真的 gateway 與簽名 cookie，只把「讀使用者目前的 run 狀態」換成測試資料。"""
    import io
    import json

    from docx import Document

    for name in ("app", "admin_cli", "gateway", "user_portal", "routes_user"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import gateway
    import docx_template_export

    meeting = gateway.meeting_admin_app
    docx_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    temp = tempfile.TemporaryDirectory()
    originals = (meeting.load_run_status_payload, meeting.resolve_user_history_run, docx_template_export.TEMPLATE_PATH)
    try:
        results_dir = os.path.join(temp.name, "results")
        os.makedirs(results_dir)
        with open(os.path.join(results_dir, "topic_clusters.json"), "w", encoding="utf-8") as f:
            json.dump(_template_test_clusters(), f, ensure_ascii=False)
        with open(os.path.join(results_dir, "meeting_minutes.md"), "w", encoding="utf-8") as f:
            f.write(_TEMPLATE_TEST_MINUTES)
        empty_dir = os.path.join(temp.name, "empty_results")
        os.makedirs(empty_dir)
        minutes_only_dir = os.path.join(temp.name, "minutes_only")
        os.makedirs(minutes_only_dir)
        with open(os.path.join(minutes_only_dir, "meeting_minutes.md"), "w", encoding="utf-8") as f:
            f.write(_TEMPLATE_TEST_MINUTES)
        metadata = {
            "meeting_title": "範本下載測試", "meeting_date": "2026/10/06", "results_dir": results_dir,
            "meeting_location": "2 樓小會議室", "meeting_chair": "李主任",
        }
        state = {"payload": dict(metadata), "history": dict(metadata)}
        meeting.load_run_status_payload = lambda username="": state["payload"]
        meeting.resolve_user_history_run = lambda run_id, owner: state["history"] if run_id == "run-1" else None

        client = TestClient(gateway.gateway)
        client.cookies.set(
            "meeting_session",
            gateway.sign_data({"sub": "55555555-5555-5555-5555-555555555555", "username": "tpl_user", "name": "楊小明", "roles": ["meeting:user"], "exp": int(time.time()) + 300}),
        )
        latest_url = "/meeting/user/download/meeting_minutes_template.docx"
        history_url = "/meeting/user/history/run-1/download/meeting_minutes_template.docx"

        r = client.get(latest_url)
        check(r.status_code == 200 and r.headers["content-type"] == docx_type, f"最新一次：下載到 Word 檔（{r.status_code}）")
        check(
            "filename*=utf-8''" in r.headers["content-disposition"] and unquote(r.headers["content-disposition"].split("filename*=utf-8''", 1)[1]) == "20261006_範本下載測試.docx",
            f"下載檔名是「會議日期_會議名稱.docx」（中文用 RFC 5987 編碼）：{r.headers['content-disposition']}",
        )
        document = Document(io.BytesIO(r.content))
        check(any(p.text.strip() == "紀錄人：楊小明" for p in document.paragraphs), "紀錄人是下載者本人")
        check(any(t.rows[0].cells[1].text == "範本下載測試" for t in document.tables if t.rows[0].cells[0].text.strip() == "會議名稱"), "會議名稱帶入")
        check(any(p.text.strip() == "主席：李主任" for p in document.paragraphs), "最新一次下載：主席帶入")
        check(any(t.rows[2].cells[1].text == "2 樓小會議室" for t in document.tables if t.rows[0].cells[0].text.strip() == "會議名稱"), "最新一次下載：會議地點帶入")
        check(
            any(p.text == "本次會議確認年度設備採購預算上限，並安排第四季資安教育訓練。" for p in document.paragraphs),
            "下載的 Word 有會議紀錄的會議摘要（不是只有議題名稱）",
        )

        r = client.get(history_url)
        check(r.status_code == 200 and r.headers["content-type"] == docx_type, "歷史紀錄：下載到 Word 檔")
        history_doc = Document(io.BytesIO(r.content))
        check(any(p.text.strip() == "主席：李主任" for p in history_doc.paragraphs), "歷史紀錄下載：從 metadata.json 帶出當時填的主席")
        check(client.get("/meeting/user/history/run-someone-elses/download/meeting_minutes_template.docx").status_code == 404, "不屬於自己（或不存在）的歷史會議回 404")

        state["payload"] = {**metadata, "results_dir": minutes_only_dir}
        r = client.get(latest_url)
        check(
            r.status_code == 200 and any(p.text == "採購案以 480 萬元為上限" for p in Document(io.BytesIO(r.content)).paragraphs),
            "只有會議紀錄、沒有 topic_clusters.json 時仍可下載，內容來自會議紀錄",
        )
        state["payload"] = {**metadata, "results_dir": empty_dir}
        check(client.get(latest_url).status_code == 404, "沒有 topic_clusters.json 也沒有會議紀錄（分析沒完成）回 404")
        state["payload"] = {}
        check(client.get(latest_url).status_code == 404, "沒有任何分析結果回 404")
        state["payload"] = dict(metadata)

        docx_template_export.TEMPLATE_PATH = os.path.join(temp.name, "no-such-template.docx")
        r = client.get(latest_url)
        check(r.status_code == 500 and "會議紀錄範本無法使用" in r.text, "範本檔不存在時回 500 與清楚的訊息，不是空白錯誤頁")
        docx_template_export.TEMPLATE_PATH = originals[2]

        anonymous = TestClient(gateway.gateway)
        r = anonymous.get(latest_url, follow_redirects=False)
        check(r.status_code != 200 and "wordprocessingml" not in r.headers.get("content-type", ""), "沒登入不能下載")
        no_role = TestClient(gateway.gateway)
        no_role.cookies.set(
            "meeting_session",
            gateway.sign_data({"sub": "66666666-6666-6666-6666-666666666666", "username": "no_role", "name": "無權限", "roles": [], "exp": int(time.time()) + 300}),
        )
        r = no_role.get(latest_url, follow_redirects=False)
        check(r.status_code != 200, "沒有 meeting:user 角色不能下載")
    finally:
        meeting.load_run_status_payload, meeting.resolve_user_history_run, docx_template_export.TEMPLATE_PATH = originals
        temp.cleanup()


def test_meeting_location_and_chair_fields():
    """上傳表單的「會議地點」「主席」選填欄位：表單輸出與預填、輸入清理、
    原封不動傳進 process_meeting_audio、以及真正的 write_run_status 在後續各階段
    更新時不會把這兩個欄位洗掉（它只保留一份固定清單的欄位）。"""
    for name in ("app", "admin_cli", "gateway", "user_portal", "routes_user"):
        sys.modules.pop(name, None)
    sys.path.insert(0, str(MEETING_DIR))
    os.environ.setdefault("DEFAULT_WORKSPACE", "示範")
    os.chdir(MEETING_DIR)
    import json

    import gateway
    import routes_user

    meeting = gateway.meeting_admin_app

    # ---- 表單 ----
    blank_form = routes_user.upload_form_html()
    check('name="meeting_location"' in blank_form and 'name="meeting_chair"' in blank_form, "上傳表單有「會議地點」「主席」欄位")
    check(blank_form.count(f'maxlength="{routes_user.MEETING_FIELD_MAX_LENGTH}"') == 2, "兩個欄位都限制長度")
    check(blank_form.index('id="meeting_type"') < blank_form.index('id="meeting_location"') < blank_form.index('id="audio"'), "欄位在會議類型之後、音檔上傳之前")
    filled_form = routes_user.upload_form_html(meeting_location="3 樓 <script>", meeting_chair="王大明 總經理")
    check('value="3 樓 &lt;script&gt;"' in filled_form and "3 樓 <script>" not in filled_form, "預填的地點有做 HTML 跳脫")
    check('value="王大明 總經理"' in filled_form, "預填的主席帶回表單")

    # ---- 輸入清理 ----
    check(routes_user.clean_meeting_field("  3 樓\n大會議室\t ") == "3 樓 大會議室", "換行與多餘空白合併成單一空白")
    check(len(routes_user.clean_meeting_field("長" * 500)) == routes_user.MEETING_FIELD_MAX_LENGTH, "超過長度上限會截斷")
    check(routes_user.clean_meeting_field(None) == "", "沒有值回空字串")

    # ---- 傳進分析流程 ----
    captured = {}
    restores = [patch_meeting_attr(meeting, "process_meeting_audio", lambda *args, **kwargs: captured.update(args=args))]
    try:
        routes_user.run_user_meeting_background(
            "fake_audio_does_not_exist.wav", "測試會議", "2026-10-06", "", "例行會議", "default",
            "user1", "測試使用者", "a.wav", 1.0, None, "3 樓大會議室", "王大明 總經理",
        )
    finally:
        for restore in reversed(restores):
            restore()
    check(captured["args"][-2:] == ("3 樓大會議室", "王大明 總經理"), "地點與主席原封不動傳給 process_meeting_audio")

    # ---- 真正的狀態檔：後續階段更新不會洗掉欄位 ----
    run_lifecycle = sys.modules[f"{meeting.__name__}.run_lifecycle"]
    temp = tempfile.TemporaryDirectory()
    restores = [patch_meeting_attr(meeting, "RUN_WORK_ROOT", os.path.join(temp.name, "active"))]
    os.makedirs(meeting.RUN_WORK_ROOT, exist_ok=True)
    try:
        run = meeting.new_run_paths()
        run_lifecycle._run_context.paths = run
        meeting.write_run_status("0/8 初始化", 0, "開始", {"run_id": run.run_id, "meeting_location": "3 樓大會議室", "meeting_chair": "王大明 總經理"})
        meeting.write_run_status("5/8 產生會議紀錄", 80, "後面的階段沒有再帶這兩個欄位")
        payload = json.loads(meeting.read_text(run.run_status_json, "{}"))
        check(
            payload.get("meeting_location") == "3 樓大會議室" and payload.get("meeting_chair") == "王大明 總經理",
            "後續階段更新狀態檔後，會議地點與主席仍然保留（歸檔到 metadata.json 的就是這份）",
        )
    finally:
        run_lifecycle._run_context.paths = None
        for restore in reversed(restores):
            restore()
        temp.cleanup()

    # ---- 上傳頁：預填上一場的值 ----
    restores = [patch_meeting_attr(meeting, "resumable_run_view", lambda username="": {
        "payload": {"workspace": "示範", "meeting_location": "上次的會議室", "meeting_chair": "上次的主席"},
        "active": False, "progress_html": "<div></div>",
    })]
    try:
        client = TestClient(gateway.gateway)
        client.cookies.set(
            "meeting_session",
            gateway.sign_data({"sub": "77777777-7777-7777-7777-777777777777", "username": "form_user", "name": "表單", "roles": ["meeting:user"], "exp": int(time.time()) + 300}),
        )
        page = client.get("/meeting/user/").text
    finally:
        for restore in reversed(restores):
            restore()
    check('value="上次的會議室"' in page and 'value="上次的主席"' in page, "上傳頁預填上一場會議的地點與主席（跟名稱／日期同樣的行為）")


class _SmtpSink:
    """測試用的最小 SMTP 伺服器：真的在本機開 TCP 埠、講 SMTP 協定，讓 mailer
    用真實的 smtplib 走完整段連線，而不是把 smtplib 換成假物件。行為刻意
    跟公司郵件閘道的 25 埠一致——只提供 8BITMIME，沒有 STARTTLS、沒有 AUTH。"""

    def __init__(self, reject_recipients=()):
        import socketserver

        self.messages = []
        self.ehlo_names = []  # 每次打招呼（EHLO／HELO）時自報的名稱
        self.reject = {a.lower() for a in reject_recipients}
        sink = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                def say(line):
                    self.wfile.write((line + "\r\n").encode())
                    self.wfile.flush()

                say("220 sink.test ESMTP")
                mail_from, rcpts = None, []
                while True:
                    raw = self.rfile.readline()
                    if not raw:
                        return
                    line = raw.decode(errors="replace").strip()
                    cmd = line.upper()
                    if cmd.startswith(("EHLO", "HELO")):
                        sink.ehlo_names.append(line.split(None, 1)[1] if " " in line else "")
                        say("250-sink.test")
                        say("250 8BITMIME")
                    elif cmd.startswith("MAIL FROM"):
                        mail_from = re.search(r"<([^>]*)>", line).group(1).lower()
                        rcpts = []
                        say("250 OK")
                    elif cmd.startswith("RCPT TO"):
                        addr = re.search(r"<([^>]*)>", line).group(1).lower()
                        if addr in sink.reject:
                            say("550 5.1.1 no such user")
                        else:
                            rcpts.append(addr)
                            say("250 OK")
                    elif cmd == "DATA":
                        say("354 end with <CRLF>.<CRLF>")
                        chunks = []
                        while True:
                            data_line = self.rfile.readline()
                            if data_line in (b".\r\n", b".\n", b""):
                                break
                            chunks.append(data_line)
                        sink.messages.append({"mail_from": mail_from, "rcpt_to": rcpts, "data": b"".join(chunks)})
                        say("250 queued")
                    elif cmd == "QUIT":
                        say("221 bye")
                        return
                    else:
                        say("250 OK")

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def parsed(self, index=-1):
        import email
        import email.policy

        return email.message_from_bytes(self.messages[index]["data"], policy=email.policy.default)

    def text_of(self, index=-1) -> str:
        return self.parsed(index).get_body(preferencelist=("plain",)).get_content()


def test_role_summary():
    """帳號清單「目前權限」欄：每個系統只留一顆標籤、取最高那級，權限開再多
    也不會拉得很長；認不得的角色不丟掉，原樣顯示。純函式，不需要資料庫。"""
    sys.path.insert(0, str(IAM_DIR))
    from iam.roles import summarize_role_assignments

    everything = [
        "central-iam:calendar:admin", "central-iam:calendar:user",
        "central-iam:iam:admin", "central-iam:iam:super_admin",
        "pii-system:pii:admin", "pii-system:pii:user",
        "crm:crm:admin",
        "edutrack:edutrack:admin", "edutrack:edutrack:user",
        "internal-request-portal:request:admin", "internal-request-portal:request:user",
        "meeting-system:meeting:admin", "meeting-system:meeting:user",
        "rag-system:rag:admin", "rag-system:rag:user",
    ]
    chips = summarize_role_assignments(everything)
    check(len(everything) == 15 and len(chips) == 8, "15 個角色收斂成 8 顆標籤（每個系統一顆）")
    check(chips[0]["level"] == "super" and chips[0]["label"] == "中央平台・最高管理", "最高管理員標籤排在最前面")
    check(
        "中央平台稽核管理員" in chips[0]["title"] and "中央平台最高管理員" in chips[0]["title"],
        "同一系統的完整角色名稱放在提示文字裡，沒有資訊被藏起來",
    )
    levels = [c["level"] for c in chips]
    check(levels == sorted(levels, key=["super", "admin", "user", "other"].index), "標籤依權限高低排序（管理者在前）")
    calendar_chip = next(c for c in chips if c["label"].startswith("行事曆"))
    check(
        calendar_chip["label"] == "行事曆" and calendar_chip["level"] == "admin"
        and "行事曆使用者" in calendar_chip["title"] and "行事曆管理者" in calendar_chip["title"],
        "同時有管理者與使用者時只顯示管理者，提示列出兩個角色",
    )
    check(
        summarize_role_assignments(["meeting-system:meeting:user"]) == [
            {"label": "會議系統", "level": "user", "title": "會議系統使用者"}
        ],
        "只有使用者權限時顯示系統名稱",
    )
    unknown = summarize_role_assignments(["mystery-system:mystery:user", "meeting-system:meeting:viewer"])
    check(
        {c["label"] for c in unknown} == {"mystery-system:mystery:user", "meeting-system:meeting:viewer"}
        and all(c["level"] == "other" for c in unknown),
        "認不得的系統或角色原樣顯示，不會被吃掉",
    )
    check(summarize_role_assignments([]) == [], "沒有任何權限時回傳空清單")


def test_employee_email():
    """員工電子郵件：欄位與驗證、批次匯入（預覽／確認／變更需勾選／互換）、
    帳號清單唯讀顯示、核准後寄送重設信（寄件者為核准的管理者）、
    寄送失敗與各種退回路徑、密碼已變更通知、舊連結作廢、申請頻率限制、
    多個子系統固定取得信箱。寄信走真實 smtplib 連到本機的 SMTP 模擬器。"""
    import html as html_lib
    import io

    import openpyxl

    database_url = setup_iam_test_schema()
    # 單獨執行這個測試時 app 還沒被 import 過，設定要在 import 之前就位；
    # 跟在 test_iam_flow() 之後執行時，下面的 DB_SCHEMA 覆寫才是生效的那一行。
    os.environ["DATABASE_URL"] = database_url
    os.environ["IAM_DB_SCHEMA"] = TEST_SCHEMA
    os.environ.setdefault("IAM_SIGNING_SECRET", "test-signing-secret-long-enough")
    sys.path.insert(0, str(IAM_DIR))
    import app as iam
    import admin_cli
    import iam.db as iam_db_module
    import iam.mailer as iam_mailer
    import iam.security as iam_security
    import routes.admin_users as admin_users
    import routes.auth_pages as auth_pages
    from iam.db import db
    from iam.email_utils import email_error, mask_email, normalize_email
    from iam.oauth_clients import issue_code
    from iam.user_import import parse_profile_csv_text, parse_profile_xlsx_bytes, validate_profile_update_rows

    iam.close_db_pool()
    iam_db_module.DB_SCHEMA = TEST_SCHEMA
    os.environ["DATABASE_URL"] = database_url
    iam.init_db()

    admin_cli.create_client("meeting-system", "Meeting", "test-client-secret", ["http://127.0.0.1:8001/auth/callback"])
    admin_cli.create_client("crm", "CRM", "test-crm-client-secret", ["http://127.0.0.1:5173/cb"])
    for username, name in (("admin1", "管理者"), ("admin2", "第二管理者"), ("e0001", "e0001"), ("e0002", "e0002"), ("e0003", "e0003")):
        admin_cli.create_user(username, name, "Initial123")
    admin_cli.grant("admin1", "central-iam", "iam:super_admin")
    admin_cli.grant("admin2", "central-iam", "iam:super_admin")
    admin_cli.grant("e0001", "meeting-system", "meeting:user")
    admin_cli.grant("e0001", "crm", "crm:user")
    with db() as conn:
        for username, legal in (("admin1", "陳管理"), ("admin2", "林管理"), ("e0001", "王小明"), ("e0002", "李小華"), ("e0003", "張小美")):
            conn.execute("UPDATE users SET legal_name=? WHERE username=?", (legal, username))
        ids = {r["username"]: str(r["id"]) for r in conn.execute("SELECT id, username FROM users").fetchall()}

    def login_as(client, username):
        raw = f"test-session-{username}"
        now = int(time.time())
        with db() as conn:
            conn.execute(
                "INSERT INTO sessions(token_hash, user_id, expires_at, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (token_hash) DO UPDATE SET expires_at=excluded.expires_at, last_seen_at=excluded.last_seen_at",
                (hashlib.sha256(raw.encode()).hexdigest(), ids[username], now + 3600, now, now),
            )
        client.cookies.set("iam_session", raw)

    def csrf_of(response_text):
        return re.search(r'name="csrf_token" value="([^"]+)"', response_text).group(1)

    def rows_json_of(response_text):
        return html_lib.unescape(re.search(r'<textarea name="rows_json" style="display:none">(.*?)</textarea>', response_text, re.S).group(1))

    def user_email(username):
        with db() as conn:
            return conn.execute("SELECT email FROM users WHERE username=?", (username,)).fetchone()["email"]

    def mail_log_rows(kind=None):
        with db() as conn:
            sql = "SELECT * FROM mail_log" + (" WHERE kind=?" if kind else "") + " ORDER BY created_at, id"
            return conn.execute(sql, (kind,) if kind else ()).fetchall()

    # ── (a) 驗證、正規化、遮罩 ────────────────────────────────────────────
    check(normalize_email("  ﻿Wang.Xiao@Example.COM.tw ") == "wang.xiao@corp.example", "信箱去除隱形字元與空白並轉小寫")
    check(normalize_email("<mailto:a@corp.example>") == "a@corp.example" and normalize_email("mailto:a@corp.example") == "a@corp.example", "信箱容忍 mailto: 與 <> 包裝寫法")
    check(email_error("wang@corp.example") is None, "公司網域信箱格式合格")
    check(email_error("wang@gmail.com") and "公司網域" in email_error("wang@gmail.com"), "非公司網域被擋下並說明原因")
    check(
        email_error("chen@corp2.example") is None
        and email_error("chen@evil-corp2.example") and email_error("chen@sub.corp2.example"),
        "範例（corp2.example）信箱也視為公司網域，長得像的網域與子網域仍被擋下",
    )
    check(email_error("wang@@corp.example") == "信箱格式錯誤" and email_error("wang") == "信箱格式錯誤", "格式錯誤被擋下")
    check(mask_email("wang.xiaoming@corp.example") == "w***@corp.example", "信箱遮罩只保留首字與網域")
    changed_subject, changed_text, changed_html = iam_mailer.build_email_changed_mail(
        display_name="王小明", username="e0001", new_email_masked="w***@corp.example", operator_name="陳管理"
    )
    changed_message = iam_mailer._compose(
        "a@corp.example", changed_subject, changed_text, changed_html, "b@corp.example", "陳管理"
    )
    check(
        changed_message.get_body(preferencelist=("plain",)).get_content().rstrip().endswith(
            "本訊息由知識管理系統自動發送，請勿直接回信\n\n© 2026 Example Corp All Rights Reserved"
        )
        and "© 2026 Example Corp All Rights Reserved" in changed_message.get_body(preferencelist=("html",)).get_content(),
        "信箱變更通知（純文字與 HTML）同樣附上著作權聲明",
    )

    # ── (b) 解析：標題別名、位置退路、Excel ─────────────────────────────
    parsed = parse_profile_csv_text("﻿工號,電子郵件\nE0001,Wang@Corp.example\n\nE0002,lee@corp.example\n")
    check(
        [(r["username"], r["email"]) for r in parsed] == [("e0001", "wang@corp.example"), ("e0002", "lee@corp.example")],
        "名單解析：工號轉小寫、信箱正規化、略過空白列、容忍 BOM",
    )
    full_row = parse_profile_csv_text("工號,姓名,部門,身份,電子郵件\nA001,王小明,業務部,業務專員,A@Corp.example\n")[0]
    check(
        (full_row["username"], full_row["display_name"], full_row["department"], full_row["job_title"], full_row["email"])
        == ("a001", "王小明", "業務部", "業務專員", "a@corp.example"),
        "五個欄位（工號、姓名、部門、身份、電子郵件）都能解析",
    )
    partial_row = parse_profile_csv_text("帳號,部門\ne0001,資訊部\n")[0]
    check(partial_row["department"] == "資訊部" and partial_row["email"] == "" and partial_row["display_name"] == "", "沒有的欄位視為空白（不變更）")
    positional = parse_profile_csv_text("Col_1,Col_2,Col_3,Col_4,Col_5\ne0001,王小明,工程師,資訊部,a@corp.example\n")[0]
    check(
        (positional["username"], positional["display_name"], positional["job_title"], positional["department"], positional["email"])
        == ("e0001", "王小明", "工程師", "資訊部", "a@corp.example"),
        "標題認不得時依序視為工號、姓名、身份、部門、電子郵件",
    )
    english = parse_profile_csv_text("Email;Employee ID;Name\nb@corp.example;e0002;Lee\n")[0]
    check(english["username"] == "e0002" and english["email"] == "b@corp.example" and english["display_name"] == "Lee", "英文標題與分號分隔可辨識")
    workbook = openpyxl.Workbook()
    workbook.active.append(["工號", "信箱"])
    workbook.active.append([1234, "num@corp.example"])
    xlsx_buffer = io.BytesIO()
    workbook.save(xlsx_buffer)
    xlsx_rows = parse_profile_xlsx_bytes(xlsx_buffer.getvalue())
    check(xlsx_rows[0]["username"] == "1234" and xlsx_rows[0]["email"] == "num@corp.example", "Excel 匯入：數字工號轉成字串")
    for bad_text, expected in (
        ("只有一欄\nx\n", "除了工號之外"),
        ("姓名,部門\n王小明,業務部\n", "找不到「工號」欄位"),
        ("工號\ne0001\n", "除了工號之外"),
    ):
        try:
            parse_profile_csv_text(bad_text)
            check(False, f"應該被拒絕：{bad_text!r}")
        except ValueError as exc:
            check(expected in str(exc), f"缺少必要欄位的表格被拒絕並說明原因（{expected}）")

    # ── (c) 逐列驗證與狀態判定 ───────────────────────────────────────────
    results = validate_profile_update_rows(parse_profile_csv_text(
        "工號,電子郵件\n"
        "e0001,wang@corp.example\n"      # 2 新增
        "e0002,wang@corp.example\n"      # 3 檔案內信箱重複
        "e0001,other@corp.example\n"     # 4 檔案內工號重複
        "nobody,nobody@corp.example\n"   # 5 工號不存在
        "e0003,x@gmail.com\n"              # 6 非公司網域
        "e0003,not-an-email\n"             # 7 格式錯誤
        "e0003,\n"                         # 8 沒有要更新的內容
    ))
    by_line = {r["line_no"]: r for r in results}
    check(by_line[2]["status"] == "changed" and by_line[2]["fields"]["email"]["state"] == "fill", "原本沒有信箱的帳號判定為新增（fill）")
    check("檔案內信箱重複" in by_line[3]["reason"], "檔案內信箱重複被擋下")
    check("檔案內工號重複" in by_line[4]["reason"], "檔案內工號重複被擋下")
    check(by_line[5]["reason"] == "工號不存在", "不存在的工號被擋下")
    check(
        "公司網域" in by_line[6]["reason"] and by_line[7]["reason"] == "信箱格式錯誤" and "沒有要更新的內容" in by_line[8]["reason"],
        "非公司網域／格式錯誤／整列空白各有明確原因",
    )
    too_long = validate_profile_update_rows(parse_profile_csv_text("工號,部門\ne0001," + "部" * 101 + "\n"))
    check(too_long[0]["status"] == "error" and "不可超過 100" in too_long[0]["reason"], "部門過長被擋下")

    client = TestClient(iam.app)
    check(client.get("/admin/users/update-profiles", follow_redirects=False).status_code in (303, 307), "未登入不能開啟更新員工檔案頁")
    login_as(client, "e0001")
    check(client.get("/admin/users/update-profiles").status_code == 403, "沒有管理權限的帳號不能開啟更新員工檔案頁")
    login_as(client, "admin1")

    # ── (d) 帳號清單：欄位、涵蓋率 ──────────────────────────────────────
    listing = client.get("/admin/users")
    check(
        "電子郵件" in listing.text
        and "信箱涵蓋率" not in listing.text
        and "全部信箱狀態" not in listing.text
        and ">維護</a>" not in listing.text,
        "帳號清單不顯示信箱涵蓋率、維護入口與信箱缺漏篩選",
    )

    # ── (e) 批次匯入：預覽、確認（只有信箱兩欄的名單，沿用原本批次匯入信箱的流程） ──
    import_csv = (
        "工號,電子郵件\n"
        "e0001,Wang.XiaoMing@Corp.example\n"
        "e0002,lee@corp.example\n"
        "nobody,nobody@corp.example\n"
        "e0003,outsider@gmail.com\n"
        "=2+2,formula@corp.example\n"
    )
    form_page = client.get("/admin/users/update-profiles")
    preview = client.post("/admin/users/update-profiles/preview", data={"csrf_token": csrf_of(form_page.text), "csv_data": import_csv})
    check(preview.status_code == 200 and "工號不存在" in preview.text and "公司網域" in preview.text, "預覽列出有問題的列與原因")
    error_form = re.search(r'<form method="post" action="/admin/users/update-profiles/errors\.csv"[^>]*>(.*?)</form>', preview.text, re.S)
    check(error_form is not None, "預覽頁提供錯誤清單下載")
    error_form_html = error_form.group(1)
    errors_json_match = re.search(r'<textarea name="errors_json"[^>]*>(.*?)</textarea>', error_form_html, re.S)
    import html as html_module
    error_csv = client.post(
        "/admin/users/update-profiles/errors.csv",
        data={"csrf_token": csrf_of(error_form_html), "errors_json": html_module.unescape(errors_json_match.group(1))},
    )
    check(
        error_csv.status_code == 200
        and error_csv.content.startswith(b"\xef\xbb\xbf")
        and "工號不存在" in error_csv.content.decode("utf-8-sig")
        and "'=2+2" in error_csv.content.decode("utf-8-sig")
        and "attachment" in error_csv.headers.get("content-disposition", ""),
        "錯誤清單可下載為 Excel 能直接開啟且不會執行公式的 UTF-8 CSV",
    )
    check(user_email("e0001") is None, "預覽階段不會寫入任何資料")
    confirm = client.post(
        "/admin/users/update-profiles/confirm",
        data={"csrf_token": csrf_of(preview.text), "rows_json": rows_json_of(preview.text)},
    )
    check(confirm.status_code == 200 and "更新員工檔案：完成" in confirm.text, "確認後寫入通過檢查的列")
    check(user_email("e0001") == "wang.xiaoming@corp.example" and user_email("e0002") == "lee@corp.example", "信箱以小寫寫入")
    check(user_email("e0003") is None, "非公司網域的列不會寫入")
    with db() as conn:
        written = conn.execute("SELECT email_updated_at, email_updated_source FROM users WHERE username='e0001'").fetchone()
    check(written["email_updated_at"] and written["email_updated_source"] == "bulk_import", "寫入時記錄異動時間與來源")
    listing = client.get("/admin/users")
    check("wang.xiaoming@corp.example" in listing.text and "信箱涵蓋率" not in listing.text, "清單顯示信箱，不顯示涵蓋率")
    check(
        "role-chip" in listing.text and "中央平台・最高管理" in listing.text and "會議系統" in listing.text
        and "role-pill" not in listing.text,
        "帳號清單的目前權限改成每個系統一顆標籤",
    )
    check("wang.xiaoming@corp.example" in client.get("/admin/users?q=wang.xiao").text, "可用信箱關鍵字搜尋帳號")

    # ── (f) 信箱變更需勾選確認；已被別人使用的信箱不可登記 ────────────────
    change_csv = (
        "工號,電子郵件\n"
        "e0001,wang.new@corp.example\n"     # 變更
        "e0002,lee@corp.example\n"          # 無變更
    )
    occupied = validate_profile_update_rows(parse_profile_csv_text("工號,電子郵件\ne0003,lee@corp.example\n"))
    check(
        occupied[0]["status"] == "error" and "信箱已被其他帳號使用（工號 e0002）" == occupied[0]["reason"],
        "信箱已登記給檔案外的其他帳號時被擋下，並指出是哪個工號",
    )
    unchanged_only = validate_profile_update_rows(parse_profile_csv_text("工號,電子郵件\ne0002,lee@corp.example\ne0003,lee@corp.example\n"))
    check(
        unchanged_only[0]["status"] == "unchanged" and unchanged_only[1]["status"] == "error",
        "無變更的帳號仍持有信箱，不會被當成釋放給同檔案的其他帳號",
    )
    preview = client.post("/admin/users/update-profiles/preview", data={"csrf_token": csrf_of(client.get("/admin/users/update-profiles").text), "csv_data": change_csv})
    check("信箱變更" in preview.text and "wang.xiaoming@corp.example" in preview.text and "無變更" in preview.text, "變更列顯示舊信箱，相同的列標示為無變更")
    client.post("/admin/users/update-profiles/confirm", data={"csrf_token": csrf_of(preview.text), "rows_json": rows_json_of(preview.text)})
    check(user_email("e0001") == "wang.xiaoming@corp.example", "沒有勾選確認覆蓋時，不會變更既有信箱")
    preview = client.post("/admin/users/update-profiles/preview", data={"csrf_token": csrf_of(client.get("/admin/users/update-profiles").text), "csv_data": change_csv})
    client.post("/admin/users/update-profiles/confirm", data={"csrf_token": csrf_of(preview.text), "rows_json": rows_json_of(preview.text), "confirm__2": "on"})
    check(user_email("e0001") == "wang.new@corp.example" and user_email("e0003") is None, "勾選確認後才覆蓋；被占用的信箱仍不寫入")

    # 兩個人互換信箱：兩段式寫入，不會撞到唯一性限制
    swap_csv = "工號,電子郵件\ne0001,lee@corp.example\ne0002,wang.new@corp.example\n"
    preview = client.post("/admin/users/update-profiles/preview", data={"csrf_token": csrf_of(client.get("/admin/users/update-profiles").text), "csv_data": swap_csv})
    swap_confirm = client.post(
        "/admin/users/update-profiles/confirm",
        data={"csrf_token": csrf_of(preview.text), "rows_json": rows_json_of(preview.text), "confirm__2": "on", "confirm__3": "on"},
    )
    check(
        swap_confirm.status_code == 200 and user_email("e0001") == "lee@corp.example" and user_email("e0002") == "wang.new@corp.example",
        "兩個帳號互換信箱可一次完成",
    )
    admin_cli.set_user_email("e0001", "wang.xiaoming@corp.example")
    admin_cli.set_user_email("e0002", "lee@corp.example")

    # ── (g) 資料庫限制 ──────────────────────────────────────────────────
    import psycopg2.errors

    try:
        with db() as conn:
            conn.execute("UPDATE users SET email='UPPER@corp.example' WHERE username='e0003'")
        check(False, "大寫信箱應該被資料庫拒絕")
    except psycopg2.errors.CheckViolation:
        check(True, "資料庫限制信箱必須是小寫")
    try:
        with db() as conn:
            conn.execute("UPDATE users SET email='lee@corp.example' WHERE username='e0003'")
        check(False, "重複信箱應該被資料庫拒絕")
    except psycopg2.errors.UniqueViolation:
        check(True, "資料庫限制同一信箱只能登記給一個未刪除帳號")

    # ── (h) 單筆維護與舊信箱通知（需要寄信功能） ────────────────────────
    sink = _SmtpSink()
    iam_mailer.MAIL_ENABLED = True
    iam_mailer.SMTP_HOST = "127.0.0.1"
    iam_mailer.SMTP_PORT = sink.port
    iam_mailer.SMTP_HELO_DOMAIN = "corp.example"  # 比照公司既有系統寄信時的 smtp_domain
    admin_users.ISSUER = "http://iam.test"
    admin_cli.set_user_email("admin1", "chen.admin@corp.example")
    admin_cli.set_user_email("admin2", "lin.admin@corp.example")
    try:
        check(client.get(f"/admin/users/{ids['e0003']}/email").status_code == 404, "已移除單筆電子郵件維護頁")

        # ── (i) 核准後寄送重設信 ────────────────────────────────────────
        sink.messages.clear()
        public = TestClient(iam.app)
        forgot = public.get("/forgot-password")
        reply = public.post("/forgot-password", data={"csrf_token": csrf_of(forgot.text), "username": "e0001"})
        check("核准後" in reply.text and "公司信箱" in reply.text, "申請後顯示核准後寄到公司信箱的說明")
        approve_page = client.get(f"/admin/users/{ids['e0001']}/reset-password")
        check(
            "核准並寄送" in approve_page.text and "w***@corp.example" in approve_page.text and "陳管理" in approve_page.text and "30 分鐘" in approve_page.text,
            "核准頁顯示遮罩後的收件信箱、寄件者與 30 分鐘效期",
        )
        approved = client.post(
            f"/admin/users/{ids['e0001']}/reset-password",
            data={"csrf_token": csrf_of(approve_page.text), "verification_note": "電話確認本人"},
        )
        check(
            approved.status_code == 200
            and "已寄出重設密碼連結" in approved.text
            and "已完成郵件送出" in approved.text
            and "返回AI 工具間" in approved.text,
            "核准後以新版完成畫面顯示郵件已實際寄出",
        )
        check("reset-password?token=" not in approved.text and "token=" not in approved.text, "核准後畫面上看不到重設連結")
        check(len(sink.messages) == 1, "核准後系統寄出一封信")
        check(sink.ehlo_names[-1] == "corp.example", "寄信時用設定的網域打招呼（比照公司既有的 smtp_domain）")
        iam_mailer.SMTP_HELO_DOMAIN = ""
        default_ok, _ = iam_mailer.send_mail(
            to_addr="x@corp.example", subject="t", text_body="t", html_body="<p>t</p>",
            from_addr="y@corp.example", from_name="y",
        )
        check(default_ok and sink.ehlo_names[-1] != "corp.example", "沒有設定打招呼網域時，沿用系統預設的主機名稱")
        iam_mailer.SMTP_HELO_DOMAIN = "corp.example"
        sink.messages.pop()  # 上面那封只是為了觀察打招呼名稱，不計入後面對信件數量的檢查
        message = sink.parsed(0)
        check(
            sink.messages[0]["rcpt_to"] == ["wang.xiaoming@corp.example"] and sink.messages[0]["mail_from"] == "chen.admin@corp.example",
            "收件者是員工登記的信箱，信封寄件者是核准的管理者",
        )
        check("chen.admin@corp.example" in str(message["From"]) and "陳管理" in str(message["From"]), "信件寄件者顯示為核准的管理者")
        check(str(message["Subject"]) == "【示範AI工具間】密碼重設通知", "信件主旨符合約定")
        body = sink.text_of(0)
        check("王小明" in body and "e0001" in body and "30 分鐘" in body and "公司網路環境" in body and "陳管理 核准後經系統寄出" in body, "信件內容包含姓名、工號、效期、網路環境提醒與核准者")
        token_match = re.search(r"http://iam\.test/reset-password\?token=([A-Za-z0-9_\-]+)", body)
        check(token_match is not None, "信件內有完整的重設連結")
        html_body = message.get_body(preferencelist=("html",)).get_content()
        check(token_match.group(1) in html_body and "若按鈕無法點擊" in html_body, "HTML 版同時提供按鈕與完整網址")
        footer_notice = "本訊息由知識管理系統自動發送，請勿直接回信"
        footer_copyright = "© 2026 Example Corp All Rights Reserved"
        check(
            body.rstrip().endswith(f"{footer_notice}\n\n{footer_copyright}") and footer_notice in html_body and footer_copyright in html_body,
            "重設信結尾附上自動發送與著作權聲明（純文字版在最後，HTML 版也有）",
        )
        reset_token = token_match.group(1)
        with db() as conn:
            token_row = conn.execute(
                "SELECT issued_by, expires_at, created_at FROM password_reset_tokens WHERE token_hash=?",
                (hashlib.sha256(reset_token.encode()).hexdigest(),),
            ).fetchone()
            pending = conn.execute("SELECT password_reset_requested_at FROM users WHERE username='e0001'").fetchone()
        check(str(token_row["issued_by"]) == ids["admin1"], "重設連結記錄了核准的管理者")
        check(token_row["expires_at"] - token_row["created_at"] == 1800, "重設連結有效時間為 30 分鐘")
        check(pending["password_reset_requested_at"] is None, "核准後待處理申請被清除")
        sent_log = mail_log_rows("password_reset")
        check(len(sent_log) == 1 and sent_log[0]["status"] == "sent" and "wang" not in (sent_log[0]["recipient_masked"] or "").replace("w***", ""), "寄送紀錄只保存遮罩後的收件信箱")
        with db() as conn:
            audit_row = conn.execute("SELECT detail FROM audit_logs WHERE event='admin_issue_password_reset' ORDER BY id DESC LIMIT 1").fetchone()
        check("delivery=email" in audit_row["detail"] and reset_token not in audit_row["detail"], "稽核紀錄記錄寄送方式，且不含連結")

        # 員工用信中的連結重設密碼 → 登出所有連線、寄密碼已變更通知
        with db() as conn:
            conn.execute(
                "INSERT INTO sessions(token_hash, user_id, expires_at, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?)",
                ("e0001-old-session", ids["e0001"], int(time.time()) + 3600, int(time.time()), int(time.time())),
            )
        reset_page = public.get("/reset-password", params={"token": reset_token})
        done = public.post(
            "/reset-password",
            data={"csrf_token": csrf_of(reset_page.text), "token": reset_token, "password": "BrandNew123", "password_confirm": "BrandNew123"},
        )
        check(done.status_code == 200 and "密碼更新完成" in done.text, "用信中的連結可完成密碼重設")
        with db() as conn:
            remaining = conn.execute("SELECT COUNT(*) AS n FROM sessions WHERE user_id=?", (ids["e0001"],)).fetchone()["n"]
            pw = conn.execute("SELECT password_hash FROM users WHERE username='e0001'").fetchone()
        check(remaining == 0 and iam_security.verify_password("BrandNew123", pw["password_hash"]), "重設後密碼生效且舊登入全部登出")
        check(len(sink.messages) == 2, "重設完成後再寄一封密碼已變更通知")
        check(
            sink.messages[1]["rcpt_to"] == ["wang.xiaoming@corp.example"] and sink.messages[1]["mail_from"] == "chen.admin@corp.example"
            and str(sink.parsed(1)["Subject"]) == "【示範AI工具間】您的密碼已變更",
            "密碼已變更通知寄給本人，寄件者沿用當初核准的管理者",
        )
        check("BrandNew123" not in sink.text_of(1) and "BrandNew123" not in sink.text_of(0), "任何信件都不含密碼")
        check(
            sink.text_of(1).rstrip().endswith(f"{footer_notice}\n\n{footer_copyright}"),
            "密碼已變更通知結尾同樣附上著作權聲明",
        )
        check(public.get("/reset-password", params={"token": reset_token}).status_code == 400, "用過的連結失效")

        # ── (j) 新連結作廢舊連結 ───────────────────────────────────────
        first = admin_users.issue_password_reset_token("e0001", issued_by_user_id=ids["admin1"])
        second = admin_users.issue_password_reset_token("e0001", issued_by_user_id=ids["admin1"])
        check(public.get("/reset-password", params={"token": first}).status_code == 400, "同一帳號核發新連結後，舊連結立即作廢")
        check(public.get("/reset-password", params={"token": second}).status_code == 200, "最新的連結仍然有效")

        # ── (k) 寄送失敗：退回在畫面顯示連結 ──────────────────────────
        sink.reject = {"lee@corp.example"}
        sink.messages.clear()
        forgot = public.get("/forgot-password")
        public.post("/forgot-password", data={"csrf_token": csrf_of(forgot.text), "username": "e0002"})
        approve_page = client.get(f"/admin/users/{ids['e0002']}/reset-password")
        failed = client.post(
            f"/admin/users/{ids['e0002']}/reset-password",
            data={"csrf_token": csrf_of(approve_page.text), "verification_note": "電話確認本人"},
        )
        check(
            failed.status_code == 200 and "寄送失敗" in failed.text and "http://iam.test/reset-password?token=" in failed.text,
            "寄送失敗時顯示失敗原因，並退回在畫面上顯示連結讓管理者親自交付",
        )
        failed_log = [r for r in mail_log_rows("password_reset") if r["status"] == "failed"]
        check(len(failed_log) == 1 and "550" in (failed_log[0]["detail"] or ""), "寄送失敗寫入紀錄並保留伺服器回應")
        check(len(sink.messages) == 0, "被拒絕的收件者沒有信件送出")

        # ── (l) 退回路徑：員工沒信箱／管理者沒信箱 ────────────────────
        forgot = public.get("/forgot-password")
        public.post("/forgot-password", data={"csrf_token": csrf_of(forgot.text), "username": "e0003"})
        approve_page = client.get(f"/admin/users/{ids['e0003']}/reset-password")
        check("尚未登記電子郵件" in approve_page.text and "核發重設連結" in approve_page.text, "員工沒有信箱時，核准頁提示並維持親自交付")
        manual = client.post(
            f"/admin/users/{ids['e0003']}/reset-password",
            data={"csrf_token": csrf_of(approve_page.text), "verification_note": "當面確認"},
        )
        check("http://iam.test/reset-password?token=" in manual.text and "沒有寄信" in manual.text, "員工沒有信箱時連結顯示在畫面上")
        check(any(r["status"] == "skipped" and "尚未登記" in (r["detail"] or "") for r in mail_log_rows("password_reset")), "略過寄信也寫入紀錄")

        admin_cli.set_user_email("admin1", "")
        sink.reject = set()
        forgot = public.get("/forgot-password")
        public.post("/forgot-password", data={"csrf_token": csrf_of(forgot.text), "username": "e0002"})
        approve_page = client.get(f"/admin/users/{ids['e0002']}/reset-password")
        check("您的帳號尚未登記電子郵件" in approve_page.text, "核准的管理者沒有信箱時，核准頁提示無法以其名義寄出")
        no_admin_mail = client.post(
            f"/admin/users/{ids['e0002']}/reset-password",
            data={"csrf_token": csrf_of(approve_page.text), "verification_note": "電話確認本人"},
        )
        check("http://iam.test/reset-password?token=" in no_admin_mail.text and len(sink.messages) == 0, "管理者沒有信箱時不寄信，連結顯示在畫面上")

        # ── (m) 固定寄件帳號模式（IT 不允許以個人名義寄出時的備案） ────
        iam_mailer.MAIL_SENDER_MODE = "fixed"
        iam_mailer.MAIL_FIXED_FROM = "iam-noreply@corp.example"
        forgot = public.get("/forgot-password")
        public.post("/forgot-password", data={"csrf_token": csrf_of(forgot.text), "username": "e0002"})
        approve_page = client.get(f"/admin/users/{ids['e0002']}/reset-password")
        fixed_result = client.post(
            f"/admin/users/{ids['e0002']}/reset-password",
            data={"csrf_token": csrf_of(approve_page.text), "verification_note": "電話確認本人"},
        )
        check(fixed_result.status_code == 200 and "已寄出重設密碼連結" in fixed_result.text and len(sink.messages) == 1, "固定寄件帳號模式下，管理者沒有信箱也能寄出")
        check(
            sink.messages[0]["mail_from"] == "iam-noreply@corp.example" and "陳管理 核准後經系統寄出" in sink.text_of(0),
            "固定模式的寄件者是固定帳號，信件內文仍註明核准者",
        )
        # created_at 以秒為單位，同一秒內可能有數筆紀錄；UUID id 不能代表
        # 寫入先後，因此不可假設排序後最後一筆就是剛寄出的信。
        check(
            any(
                r["status"] == "sent" and r["sender_user_id"] is None
                for r in mail_log_rows("password_reset")
            ),
            "固定模式的寄送紀錄不記成以管理者名義寄出",
        )
        iam_mailer.MAIL_SENDER_MODE = "approver"
        iam_mailer.MAIL_FIXED_FROM = ""
    finally:
        iam_mailer.MAIL_ENABLED = False
        iam_mailer.SMTP_HOST = ""
        iam_mailer.SMTP_HELO_DOMAIN = ""
        sink.close()

    # ── (n) 寄信功能關閉時完全維持原本行為 ──────────────────────────────
    sink_messages_before = len(sink.messages)
    forgot = public.get("/forgot-password")
    public.post("/forgot-password", data={"csrf_token": csrf_of(forgot.text), "username": "e0001"})
    approve_page = client.get(f"/admin/users/{ids['e0001']}/reset-password")
    check("核發重設連結" in approve_page.text and "核准並寄送" not in approve_page.text, "寄信功能關閉時，核准頁維持原本的核發畫面")
    legacy = client.post(
        f"/admin/users/{ids['e0001']}/reset-password",
        data={"csrf_token": csrf_of(approve_page.text), "verification_note": "電話確認本人"},
    )
    check("http://iam.test/reset-password?token=" in legacy.text and len(sink.messages) == sink_messages_before, "寄信功能關閉時連結顯示在畫面上、不寄信")

    # ── (o) 申請頻率限制 ────────────────────────────────────────────────
    original_ip_limit = auth_pages.PASSWORD_RESET_REQUESTS_PER_IP_PER_HOUR
    original_account_limit = auth_pages.PASSWORD_RESET_REQUESTS_PER_ACCOUNT_PER_HOUR
    with db() as conn:
        conn.execute("DELETE FROM audit_logs WHERE event='password_reset_requested'")
        conn.execute("UPDATE users SET password_reset_requested_at=NULL")
    auth_pages.PASSWORD_RESET_REQUESTS_PER_IP_PER_HOUR = 2
    try:
        replies = []
        for username in ("e0001", "e0002", "e0003"):
            forgot = public.get("/forgot-password")
            replies.append(public.post("/forgot-password", data={"csrf_token": csrf_of(forgot.text), "username": username}))
        with db() as conn:
            flagged = {r["username"] for r in conn.execute("SELECT username FROM users WHERE password_reset_requested_at IS NOT NULL").fetchall()}
        check(flagged == {"e0001", "e0002"}, "同一來源超過申請上限後，不再留下待核准紀錄")
        check(len({r.text for r in replies}) == 1, "被限流的申請與正常申請的畫面訊息完全相同")
    finally:
        auth_pages.PASSWORD_RESET_REQUESTS_PER_IP_PER_HOUR = original_ip_limit

    with db() as conn:
        conn.execute("DELETE FROM audit_logs WHERE event IN ('password_reset_requested','password_reset_rate_limited')")
        conn.execute("UPDATE users SET password_reset_requested_at=NULL")
    auth_pages.PASSWORD_RESET_REQUESTS_PER_IP_PER_HOUR = 100
    auth_pages.PASSWORD_RESET_REQUESTS_PER_ACCOUNT_PER_HOUR = 2
    try:
        replies = []
        for _ in range(3):
            forgot = public.get("/forgot-password")
            replies.append(public.post("/forgot-password", data={"csrf_token": csrf_of(forgot.text), "username": "e0001"}))
        with db() as conn:
            accepted = conn.execute(
                "SELECT COUNT(*) AS n FROM audit_logs WHERE event='password_reset_requested' AND username='e0001'"
            ).fetchone()["n"]
            limited = conn.execute(
                "SELECT COUNT(*) AS n FROM audit_logs WHERE event='password_reset_rate_limited' AND username='e0001'"
            ).fetchone()["n"]
        check(accepted == 2 and limited == 1, "同一帳號即使來源限制尚未用完，超過帳號上限仍會被擋下")
        check(len({r.text for r in replies}) == 1, "帳號限流的畫面訊息也與正常申請相同")
    finally:
        auth_pages.PASSWORD_RESET_REQUESTS_PER_IP_PER_HOUR = original_ip_limit
        auth_pages.PASSWORD_RESET_REQUESTS_PER_ACCOUNT_PER_HOUR = original_account_limit

    # ── (p) 子系統取得信箱 ──────────────────────────────────────────────
    verifier = "email-claim-verifier-with-enough-entropy-1234567890"
    challenge = iam_security.b64url(hashlib.sha256(verifier.encode()).digest())

    def exchange_token(client_id, secret, redirect_uri):
        code = issue_code(ids["e0001"], client_id, redirect_uri, "openid profile roles", "n", challenge)
        response = public.post("/oauth/token", data={
            "grant_type": "authorization_code", "client_id": client_id, "client_secret": secret,
            "code": code, "code_verifier": verifier, "redirect_uri": redirect_uri,
        })
        check(response.status_code == 200, f"授權碼可換取 token：{response.text}")
        return response.json()

    tokens = exchange_token("meeting-system", "test-client-secret", "http://127.0.0.1:8001/auth/callback")
    check(iam_security.decode_jwt(tokens["id_token"])["email"] == "wang.xiaoming@corp.example", "ID token 帶有員工信箱")
    userinfo = public.get("/userinfo", headers={"Authorization": f"Bearer {tokens['access_token']}"})
    check(userinfo.json()["email"] == "wang.xiaoming@corp.example", "/userinfo 回傳員工信箱")
    directory = public.post("/api/client-users", data={"client_id": "meeting-system", "client_secret": "test-client-secret"}).json()
    check(
        {u["preferred_username"]: u["email"] for u in directory["users"]} == {"e0001": "wang.xiaoming@corp.example"},
        "人員同步介面回傳信箱，且範圍仍只限該系統有授權的帳號",
    )
    crm_directory = public.post("/api/client-users", data={"client_id": "crm", "client_secret": "test-crm-client-secret"}).json()
    check(
        crm_directory["users"][0]["email"] == "wang.xiaoming@corp.example",
        "不同子系統的人員同步介面都固定回傳信箱",
    )
    crm_tokens = exchange_token("crm", "test-crm-client-secret", "http://127.0.0.1:5173/cb")
    check(
        iam_security.decode_jwt(crm_tokens["id_token"])["email"] == "wang.xiaoming@corp.example",
        "不同子系統的 ID token 都固定帶入信箱",
    )
    crm_userinfo = public.get("/userinfo", headers={"Authorization": f"Bearer {crm_tokens['access_token']}"})
    check(
        crm_userinfo.json()["email"] == "wang.xiaoming@corp.example",
        "不同子系統的 /userinfo 都固定回傳信箱",
    )
    check(client.get("/admin/email-settings").status_code == 404, "不提供多餘的子系統信箱開關設定頁")

    # ── (q) 個人頁唯讀顯示 ──────────────────────────────────────────────
    login_as(public, "e0001")
    profile = public.get("/profile")
    check("wang.xiaoming@corp.example" in profile.text and "由管理者維護" in profile.text, "個人設定頁唯讀顯示自己的登記信箱")
    check('name="email"' not in profile.text, "個人設定頁沒有可修改信箱的欄位")

    # ── (r) 帳號建立時帶入信箱 ──────────────────────────────────────────
    new_page = client.get("/admin/users/new")
    created = client.post("/admin/users/new", data={
        "csrf_token": csrf_of(new_page.text), "username": "e0100", "display_name": "新同仁", "password": "Initial123",
        "email": "New.Hire@corp.example", "must_change_password": "1",
    }, follow_redirects=False)
    check(created.status_code == 303 and user_email("e0100") == "new.hire@corp.example", "建立帳號時可一併帶入信箱")
    duplicate = client.post("/admin/users/new", data={
        "csrf_token": csrf_of(client.get("/admin/users/new").text), "username": "e0101", "display_name": "重複信箱", "password": "Initial123",
        "email": "new.hire@corp.example",
    })
    check(duplicate.status_code == 400 and "已登記給其他帳號" in duplicate.text, "建立帳號時信箱不可與他人重複")

    # ── (s) 初始密碼：留空＝工號，不受長度限制；工號通常只有 5 碼 ──────────
    def create_account(username, **fields):
        form = {
            "csrf_token": csrf_of(client.get("/admin/users/new").text), "username": username,
            "display_name": f"測試{username}", **fields,
        }
        return client.post("/admin/users/new", data=form, follow_redirects=False)

    def account_row(username):
        with db() as conn:
            return conn.execute("SELECT password_hash, must_change_password FROM users WHERE username=?", (username,)).fetchone()

    blank = create_account("a1234")  # 5 碼工號、不填初始密碼
    blank_row = account_row("a1234")
    check(blank.status_code == 303 and blank_row is not None, "初始密碼留空也能建立帳號（5 碼工號不被密碼長度擋下）")
    check(iam_security.verify_password("a1234", blank_row["password_hash"]), "初始密碼留空時，初始密碼就是工號")
    check(blank_row["must_change_password"] == 1, "初始密碼留空時一律強制首次登入變更密碼")
    blank_unchecked = create_account("a1235", password="   ")  # 只有空白也視為沒填，且沒勾強制變更
    check(
        blank_unchecked.status_code == 303 and account_row("a1235")["must_change_password"] == 1,
        "只填空白視為沒填；即使沒勾強制變更，留空的初始密碼仍強制變更",
    )
    short_forced = create_account("a1236", password="abc", must_change_password="1")
    check(
        short_forced.status_code == 303 and iam_security.verify_password("abc", account_row("a1236")["password_hash"]),
        "強制首次變更時，自訂的初始密碼不受長度限制",
    )
    short_permanent = create_account("a1237", password="abc")  # 沒勾強制變更：這組密碼會一直用
    check(
        short_permanent.status_code == 400 and "至少" in short_permanent.text and account_row("a1237") is None,
        "不強制變更時，自訂密碼仍須符合長度規則（避免留下過短的長期密碼）",
    )
    long_permanent = create_account("a1238", password="LongEnough123")
    check(
        long_permanent.status_code == 303 and account_row("a1238")["must_change_password"] == 0,
        "不強制變更且密碼符合規則時可以建立",
    )
    forced_page = client.get("/admin/users/new")
    check("初始密碼（選填）" in forced_page.text and "required" not in re.search(r'<input id="password"[^>]*>', forced_page.text).group(0), "建立帳號頁的初始密碼欄不再是必填")

    # ── (t) 更新員工檔案：三個舊功能合成一個入口 ─────────────────────────────
    def user_row(username):
        with db() as conn:
            return conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()

    def preview_of(csv_text):
        return client.post(
            "/admin/users/update-profiles/preview",
            data={"csrf_token": csrf_of(client.get("/admin/users/update-profiles").text), "csv_data": csv_text},
        )

    def confirm_of(preview_response, **ticks):
        return client.post(
            "/admin/users/update-profiles/confirm",
            data={"csrf_token": csrf_of(preview_response.text), "rows_json": rows_json_of(preview_response.text), **ticks},
        )

    for legacy, target in (
        ("/admin/users/import/update-info", "/admin/users/update-profiles"),
        ("/admin/users/import/email", "/admin/users/update-profiles"),
        ("/admin/users/fill-missing-info", "/admin/users/update-profiles?mode=fill"),
    ):
        legacy_response = client.get(legacy, follow_redirects=False)
        check(
            legacy_response.status_code == 303 and legacy_response.headers["location"] == target,
            f"舊網址 {legacy} 導向新的更新員工檔案頁",
        )
    listing = client.get("/admin/users")
    check(
        "更新員工檔案" in listing.text
        and all(old not in listing.text for old in ("批次更新帳號資訊", "批次匯入電子郵件", "補齊帳號空值欄位")),
        "帳號管理只剩一個「更新員工檔案」入口",
    )
    entry = client.get("/admin/users/update-profiles")
    check(
        all(label in entry.text for label in ("工號（必要）", "姓名", "部門", "身份", "電子郵件", "匯入名單", "逐筆補齊")),
        "入口頁說明可更新的欄位，並提供「匯入名單」與「逐筆補齊」兩個分頁",
    )
    check(public.get("/admin/users/update-profiles").status_code == 403, "沒有管理權限的帳號開不了更新員工檔案頁")

    # 一份名單同時更新多個欄位
    for username, legal in (("p0001", "舊名一"), ("p0002", "舊名二"), ("p0003", "舊名三")):
        admin_cli.create_user(username, legal, "Initial123")
    with db() as conn:
        conn.execute("UPDATE users SET legal_name='舊名一', department='舊部門', job_title='舊職稱' WHERE username='p0001'")
        conn.execute("UPDATE users SET legal_name='舊名二' WHERE username='p0002'")
        conn.execute("UPDATE users SET legal_name='舊名三', email='p0003.old@corp.example' WHERE username='p0003'")
    mixed_csv = (
        "工號,姓名,部門,身份,電子郵件\n"
        "p0001,新名一,新部門,,\n"                        # 2：姓名、部門覆蓋；身份空白＝不變更
        "p0002,,資訊部,工程師,p0002@corp.example\n"    # 3：部門、身份、信箱都是補上空白
        "p0003,新名三,,,p0003.new@corp.example\n"      # 4：姓名覆蓋＋信箱變更（不勾選）
        "p0001,,,,\n"                                     # 5：整列空白
    )
    mixed_preview = preview_of(mixed_csv)
    check(
        mixed_preview.status_code == 200 and "將更新" in mixed_preview.text
        and "舊部門" in mixed_preview.text and "新部門" in mixed_preview.text and "＋ 資訊部" in mixed_preview.text
        and "（不變更）" in mixed_preview.text and "沒有要更新的內容" in mixed_preview.text,
        "預覽逐欄顯示補上（＋）、覆蓋（舊→新）、不變更，並指出空白列",
    )
    check(user_row("p0001")["legal_name"] == "舊名一", "預覽階段不會寫入任何資料")
    mixed_confirm = confirm_of(mixed_preview)
    p1, p2, p3 = user_row("p0001"), user_row("p0002"), user_row("p0003")
    check(
        p1["legal_name"] == "新名一" and p1["department"] == "新部門" and p1["job_title"] == "舊職稱",
        "姓名、部門有填就覆蓋；身份空白不變更",
    )
    check(
        p2["department"] == "資訊部" and p2["job_title"] == "工程師" and p2["email"] == "p0002@corp.example"
        and p2["email_updated_source"] == "bulk_import",
        "原本空白的部門、身份、信箱一次補上，信箱記錄異動來源",
    )
    check(
        p3["legal_name"] == "新名三" and p3["email"] == "p0003.old@corp.example"
        and "信箱未覆蓋" in mixed_confirm.text and "同一列的其他欄位已更新" in mixed_confirm.text,
        "信箱變更沒勾選時只有信箱不更新，同一列的姓名照常更新，並在結果頁說明",
    )
    with db() as conn:
        department_names = {r["name"] for r in conn.execute("SELECT name FROM departments").fetchall()}
    check({"新部門", "資訊部"} <= department_names, "名單裡新出現的部門自動加入組織樹")
    unchanged_preview = preview_of("工號,姓名,部門\np0001,新名一,新部門\n")
    check("沒有需要寫入的資料" in unchanged_preview.text, "名單內容與現況完全相同時不需要寫入")
    audit_page = client.get("/admin/audit")
    check(audit_page.status_code == 200 and "更新員工檔案" in audit_page.text, "管理日誌會顯示「更新員工檔案」")

    # 勾選後覆蓋信箱，並通知原本的信箱
    notice_sink = _SmtpSink()
    iam_mailer.MAIL_ENABLED = True
    iam_mailer.SMTP_HOST = "127.0.0.1"
    iam_mailer.SMTP_PORT = notice_sink.port
    admin_cli.set_user_email("admin1", "chen.admin@corp.example")
    try:
        ticked = confirm_of(preview_of("工號,電子郵件\np0003,p0003.new@corp.example\n"), confirm__2="on")
        check(user_row("p0003")["email"] == "p0003.new@corp.example", "勾選確認後覆蓋既有信箱")
        check(
            len(notice_sink.messages) == 1 and notice_sink.messages[0]["rcpt_to"] == ["p0003.old@corp.example"]
            and notice_sink.messages[0]["mail_from"] == "chen.admin@corp.example",
            "信箱被覆蓋時，通知寄到原本的信箱，寄件者是操作的管理者",
        )
    finally:
        iam_mailer.MAIL_ENABLED = False
        iam_mailer.SMTP_HOST = ""
        notice_sink.close()

    # 逐筆補齊
    for username in ("a1234", "a1235", "a1236"):
        check(user_row(username)["department"] is None, f"{username} 還是空白，供逐筆補齊測試")
    fill_page = client.get("/admin/users/update-profiles?mode=fill")
    check(
        "a1234" in fill_page.text and "department_new__" in fill_page.text and "p0002" not in fill_page.text,
        "逐筆補齊列出還有空白欄位的帳號；已補齊的帳號不再出現",
    )
    email_filter_page = client.get("/admin/users/update-profiles?mode=fill&missing=email")
    check('name="email__' in email_filter_page.text and "a1235" in email_filter_page.text, "可以改列出缺信箱的帳號")
    a1234_id, a1235_id, a1236_id = (str(user_row(u)["id"]) for u in ("a1234", "a1235", "a1236"))
    fill_response = client.post("/admin/users/update-profiles/fill", data={
        "csrf_token": csrf_of(fill_page.text),
        "user_ids": [a1234_id, a1235_id, a1236_id],
        f"department_new__{a1234_id}": "補齊部門",
        f"job_title_new__{a1234_id}": "助理",
        f"email__{a1234_id}": "a1234@corp.example",
        f"email__{a1235_id}": "a1234@corp.example",   # 與 a1234 同信箱
        f"email__{a1236_id}": "outsider@gmail.com",      # 非公司網域
    })
    filled = user_row("a1234")
    check(
        filled["department"] == "補齊部門" and filled["job_title"] == "助理" and filled["email"] == "a1234@corp.example"
        and filled["email_updated_source"] == "admin_edit",
        "逐筆補齊可一次補上部門、身份、信箱",
    )
    check(
        user_row("a1235")["email"] is None and user_row("a1236")["email"] is None
        and "信箱已被其他帳號使用（工號 a1234）" in fill_response.text and "公司網域" in fill_response.text,
        "有問題的信箱不會寫入，結果頁說明原因，其餘照常儲存",
    )
    overwrite = client.post("/admin/users/update-profiles/fill", data={
        "csrf_token": csrf_of(client.get("/admin/users/update-profiles?mode=fill&missing=email").text),
        "user_ids": [a1234_id],
        f"department_new__{a1234_id}": "想蓋掉的部門",
    })
    check(user_row("a1234")["department"] == "補齊部門" and "部門已經有值" in overwrite.text, "逐筆補齊只補空白欄位，不會蓋掉已有的值")
    with db() as conn:
        check("補齊部門" in {r["name"] for r in conn.execute("SELECT name FROM departments").fetchall()}, "補上的新部門也加入組織樹")

    iam.close_db_pool()
    teardown_iam_test_schema(database_url)


def test_department_tree():
    """組織樹：服務層（建立／移動／改名／刪除與各種拒絕）、部門鏈出現在
    /userinfo／assertion 驗證／client-users、/api/departments、管理頁，
    以及帳號寫入時自動補節點。全部呼叫真正的函式與路由。"""
    import html as html_lib

    database_url = setup_iam_test_schema()
    os.environ["DATABASE_URL"] = database_url
    os.environ["IAM_DB_SCHEMA"] = TEST_SCHEMA
    os.environ.setdefault("IAM_SIGNING_SECRET", "test-signing-secret-long-enough")
    sys.path.insert(0, str(IAM_DIR))
    import app as iam
    import admin_cli
    import iam.db as iam_db_module
    import iam.departments as departments
    import iam.security as iam_security
    from iam.db import db
    from iam.oauth_clients import issue_code

    iam.close_db_pool()
    iam_db_module.DB_SCHEMA = TEST_SCHEMA
    os.environ["DATABASE_URL"] = database_url
    iam.init_db()

    admin_cli.create_client("meeting-system", "Meeting", "test-client-secret", ["http://127.0.0.1:8001/auth/callback"])
    admin_cli.create_client("rag-system", "RAG", "test-rag-system-secret", ["http://127.0.0.1:8005/auth/callback"])
    for username, name in (("admin1", "管理者"), ("u1", "化工課員工"), ("u2", "生產課員工"), ("u3", "無部門員工")):
        admin_cli.create_user(username, name, "Initial123")
    admin_cli.grant("admin1", "central-iam", "iam:super_admin")
    admin_cli.grant("u1", "rag-system", "rag:user")
    admin_cli.grant("u2", "rag-system", "rag:user")
    with db() as conn:
        conn.execute("UPDATE users SET department=? WHERE username=?", ("化工課", "u1"))
        conn.execute("UPDATE users SET department=? WHERE username=?", ("生產課", "u2"))
        ids = {r["username"]: str(r["id"]) for r in conn.execute("SELECT id, username FROM users").fetchall()}

    # ── (a) 服務層 ───────────────────────────────────────────────────────
    with db() as conn:
        departments.ensure_department(conn, " 化工課 ")
        departments.ensure_department(conn, "化工課")
        departments.ensure_department(conn, "")
        count = conn.execute("SELECT count(*) AS n FROM departments").fetchone()["n"]
        chemistry_department_id = str(conn.execute("SELECT id FROM departments WHERE name = ?", ("化工課",)).fetchone()["id"])
    check(count == 1, "ensure_department 會 trim、重複呼叫不重複建立、空白不建立")

    with db() as conn:
        departments.create_department(conn, "研發部")
        departments.move_department(conn, "化工課", "研發部")
        departments.create_department(conn, "製程組", "化工課")
    check(departments.department_path("製程組") == ["研發部", "化工課", "製程組"], "三層部門鏈由根到葉")
    check(departments.department_path("不在樹內的課") == ["不在樹內的課"], "不在樹內的名稱只有自己這一層（等同上線前行為）")
    check(departments.department_path("  ") == [] and departments.department_path(None) == [], "空白部門回傳空鏈")
    with db() as conn:
        check(departments.descendants("研發部", conn) == ["化工課", "製程組"], "descendants 列出所有下層")

    def expect_error(fn, fragment, message):
        try:
            with db() as conn:
                fn(conn)
        except departments.DepartmentError as exc:
            check(fragment in str(exc), f"{message}（{exc}）")
            return
        raise AssertionError(f"{message}：預期被拒絕卻成功了")

    expect_error(lambda c: departments.move_department(c, "研發部", "製程組"), "自己的下層", "不能把部門移到自己的下層底下")
    expect_error(lambda c: departments.move_department(c, "研發部", "研發部"), "自己", "不能把部門移到自己底下")
    expect_error(lambda c: departments.create_department(c, "研發部"), "已經存在", "部門名稱全公司不可重複")
    expect_error(lambda c: departments.create_department(c, "新課", "沒有這個上層"), "找不到上層", "上層不存在時拒絕建立")
    expect_error(lambda c: departments.delete_department(c, "研發部"), "下層部門", "仍有下層時不能刪除")
    expect_error(lambda c: departments.delete_department(c, "化工課"), "下層部門", "有下層的部門不能刪除")

    # 層級上限：另外用一棵獨立的鏈來測，不污染後面使用的組織結構
    deep_parent = "深度測試根"
    with db() as conn:
        departments.create_department(conn, deep_parent)
    refused_at_limit = False
    for index in range(departments.MAX_DEPTH + 2):
        try:
            with db() as conn:
                departments.create_department(conn, f"深度{index}", deep_parent)
        except departments.DepartmentError as exc:
            refused_at_limit = "最多" in str(exc)
            break
        deep_parent = f"深度{index}"
    check(refused_at_limit and len(departments.department_path(deep_parent)) == departments.MAX_DEPTH, "部門層級最多 MAX_DEPTH 層，超過時拒絕")

    # 改名：帳號與行事曆事件上的文字一起更新
    now = int(time.time())
    with db() as conn:
        conn.execute(
            "INSERT INTO calendar_events(owner_user_id, title, starts_at, ends_at, visibility, department, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (ids["u1"], "部門會議", now, now + 3600, "department", "化工課", now, now),
        )
        departments.rename_department(conn, "化工課", "化學課")
    with db() as conn:
        user_dept = conn.execute("SELECT department FROM users WHERE username='u1'").fetchone()["department"]
        event_dept = conn.execute("SELECT department FROM calendar_events").fetchone()["department"]
    check(user_dept == "化學課" and event_dept == "化學課", "改名同時更新帳號與行事曆事件的部門文字")
    check(departments.department_path("化學課") == ["研發部", "化學課"], "改名後仍在原本的上層底下")
    expect_error(lambda c: departments.delete_department(c, "化學課"), "下層部門", "改名後仍受刪除規則保護")

    with db() as conn:
        departments.create_department(conn, "暫時部門")
    expect_error(
        lambda c: (c.execute("UPDATE users SET department='暫時部門' WHERE username='u3'"), departments.delete_department(c, "暫時部門")),
        "位成員", "仍有成員的部門不能刪除",
    )
    with db() as conn:
        conn.execute("UPDATE users SET department=NULL WHERE username='u3'")
        departments.delete_department(conn, "暫時部門")
        remaining = conn.execute("SELECT count(*) AS n FROM departments WHERE name='暫時部門'").fetchone()["n"]
    check(remaining == 0, "空的葉節點可以刪除")

    # ── (b) 部門鏈出現在 /userinfo、assertion 驗證、client-users ─────────
    public = TestClient(iam.app)
    verifier = "department-claim-verifier-with-enough-entropy-1234"
    challenge = iam_security.b64url(hashlib.sha256(verifier.encode()).digest())
    redirect_uri = "http://127.0.0.1:8001/auth/callback"
    code = issue_code(ids["u1"], "meeting-system", redirect_uri, "openid profile roles", "n", challenge)
    token = public.post("/oauth/token", data={
        "grant_type": "authorization_code", "client_id": "meeting-system", "client_secret": "test-client-secret",
        "code": code, "code_verifier": verifier, "redirect_uri": redirect_uri,
    })
    check(token.status_code == 200, "授權碼可換取 token" if token.status_code == 200 else f"授權碼換取 token 失敗：{token.text}")
    userinfo = public.get("/userinfo", headers={"Authorization": f"Bearer {token.json()['access_token']}"}).json()
    check(userinfo["department"] == "化學課" and userinfo["department_path"] == ["研發部", "化學課"], "/userinfo 帶部門鏈")

    legacy_token = iam_security.sign_jwt({
        "iss": iam_security.ISSUER, "sub": ids["u2"], "aud": "meeting-system", "iat": now, "exp": now + 600,
        "username": "u2", "name": "生產課員工", "department": "生產課", "roles": [],
    })
    legacy_info = public.get("/userinfo", headers={"Authorization": f"Bearer {legacy_token}"}).json()
    check(legacy_info["department_path"] == ["生產課"], "部署前簽發、沒有 department_path 的舊 token 退回只有自己")

    marker = "department-test-session-marker"
    with db() as conn:
        conn.execute(
            "INSERT INTO sessions(token_hash, user_id, expires_at, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?)",
            (marker, ids["u1"], now + 3600, now, now),
        )
    issued = public.post("/api/user-assertion", data={
        "client_id": "meeting-system", "client_secret": "test-client-secret",
        "user_id": ids["u1"], "session_marker": marker, "audience": "rag-system",
    })
    check(issued.status_code == 200, "核發 assertion" if issued.status_code == 200 else f"核發 assertion 失敗：{issued.text}")
    verify_body = {"client_id": "rag-system", "client_secret": "test-rag-system-secret", "assertion": issued.json()["assertion"]}
    verified = public.post("/api/verify-user-assertion", data=verify_body).json()
    check(verified["department_path"] == ["研發部", "化學課"], "assertion 驗證回傳部門鏈")

    # 組織異動在已簽發的 assertion 上立刻生效（驗證當下才計算）
    with db() as conn:
        departments.create_department(conn, "總公司")
        departments.move_department(conn, "研發部", "總公司")
    reverified = public.post("/api/verify-user-assertion", data=verify_body).json()
    check(reverified["department_path"] == ["總公司", "研發部", "化學課"], "組織調整後同一張 assertion 重新驗證即反映新的部門鏈")

    directory = public.post("/api/client-users", data={"client_id": "rag-system", "client_secret": "test-rag-system-secret"}).json()
    by_name = {u["preferred_username"]: u for u in directory["users"]}
    check(by_name["u1"]["department_path"] == ["總公司", "研發部", "化學課"], "/api/client-users 每筆帶部門鏈")
    check(by_name["u2"]["department_path"] == ["生產課"], "沒有上層的部門只有自己")

    tree = public.post("/api/departments", data={"client_id": "rag-system", "client_secret": "test-rag-system-secret"})
    check(tree.status_code == 200, "/api/departments 以 client 憑證可取得整棵樹")
    listing = {d["name"]: d for d in tree.json()["departments"]}
    check(listing["研發部"]["child_count"] >= 1 and listing["研發部"]["user_count"] == 0, "沒有任何成員的上層部門也在清單裡")
    check(listing["化學課"]["path"] == ["總公司", "研發部", "化學課"] and listing["化學課"]["user_count"] == 1, "清單每筆帶完整路徑與成員數")
    check(listing["總公司"]["depth"] == 0 and listing["化學課"]["depth"] == 2, "清單帶層級深度")
    check(listing["化學課"]["id"] == chemistry_department_id, "清單帶可用於重用部門標籤的穩定編號，改名後仍使用同一個 ID")
    bad = public.post("/api/departments", data={"client_id": "rag-system", "client_secret": "wrong"})
    check(bad.status_code == 401, "/api/departments 憑證錯誤時拒絕")

    # ── (c) 管理頁 ───────────────────────────────────────────────────────
    admin_client = TestClient(iam.app)
    raw = "test-session-admin1"
    with db() as conn:
        conn.execute(
            "INSERT INTO sessions(token_hash, user_id, expires_at, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?)",
            (hashlib.sha256(raw.encode()).hexdigest(), ids["admin1"], now + 3600, now, now),
        )
    admin_client.cookies.set("iam_session", raw)

    anon = TestClient(iam.app).get("/admin/departments", follow_redirects=False)
    check(anon.status_code == 303, "未登入存取部門架構頁會被導向登入")

    page = admin_client.get("/admin/departments")
    check(page.status_code == 200 and "化學課" in page.text and "總公司" in page.text, "管理者可開啟部門架構頁")
    check('href="/admin/departments"' in page.text, "系統管理分頁列有「部門架構」")
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)

    created = admin_client.post("/admin/departments/create", data={"csrf_token": csrf, "name": "品管部", "parent": "總公司"}, follow_redirects=False)
    check(created.status_code == 303 and "ok=" in created.headers["location"], "管理頁可新增部門")
    check(departments.department_path("品管部") == ["總公司", "品管部"], "新增的部門掛在指定上層底下")

    moved = admin_client.post("/admin/departments/move", data={"csrf_token": csrf, "name": "品管部", "parent": ""}, follow_redirects=False)
    check(moved.status_code == 303 and departments.department_path("品管部") == ["品管部"], "管理頁可把部門移到頂層")

    cyclic = admin_client.post("/admin/departments/move", data={"csrf_token": csrf, "name": "總公司", "parent": "化學課"}, follow_redirects=False)
    check(cyclic.status_code == 303 and "error=" in cyclic.headers["location"], "管理頁移動造成循環時回報錯誤而不是 500")

    bad_csrf = admin_client.post("/admin/departments/create", data={"csrf_token": "bogus", "name": "壞部門"}, follow_redirects=False)
    check(bad_csrf.status_code == 400, "CSRF token 無效時拒絕")

    with db() as conn:
        audit_events = {r["event"] for r in conn.execute("SELECT event FROM audit_logs").fetchall()}
    check({"admin_department_create", "admin_department_move"} <= audit_events, "部門異動寫入管理日誌")

    # ── (d) 帳號寫入時自動補節點（不再無聲漂移在樹外）────────────────────
    def csrf_for_new_user():
        return re.search(r'name="csrf_token" value="([^"]+)"', admin_client.get("/admin/users/new").text).group(1)

    created_user = admin_client.post("/admin/users/new", data={
        "csrf_token": csrf_for_new_user(), "username": "e9001", "display_name": "新同仁", "password": "Initial123Abc",
        "department": "__new__", "department_new": "全新業務課", "job_title": "專員",
    }, follow_redirects=False)
    check(created_user.status_code in (200, 303), "建立帳號（輸入新部門名稱）成功" if created_user.status_code in (200, 303) else f"建立帳號失敗：{created_user.text[:200]}")
    with db() as conn:
        auto = conn.execute("SELECT parent_id FROM departments WHERE name='全新業務課'").fetchone()
    check(auto is not None and auto["parent_id"] is None, "建立帳號時新的部門名稱自動補成頂層節點")

    # 組織樹裡還沒有任何成員的上層部門，也能直接被選為帳號的部門
    placed = admin_client.post("/admin/users/new", data={
        "csrf_token": csrf_for_new_user(), "username": "e9002", "display_name": "品管新人", "password": "Initial123Abc",
        "department": "品管部", "job_title": "專員",
    }, follow_redirects=False)
    check(placed.status_code in (200, 303), "樹內的部門（目前沒有成員）可直接選為帳號部門" if placed.status_code in (200, 303) else f"選樹內部門失敗：{placed.text[:200]}")
    with db() as conn:
        placed_dept = conn.execute("SELECT department FROM users WHERE username='e9002'").fetchone()["department"]
    check(placed_dept == "品管部", "帳號的部門文字與樹節點名稱一致")

    iam.close_db_pool()
    teardown_iam_test_schema(database_url)


def test_mk_dashboard_client():
    """MK_Dashboard（行銷課專案進度）有兩個角色 MK_Dashboard:user／MK_Dashboard:admin（角色前綴沿用
    部門指定的名稱，不是 client_id）：被授權的人進得去，/portal 才看得到卡片；其他人（包含中央平台
    管理者、有其他系統權限的人）都不行。MK_Dashboard 用 /api/client-users 取回「在它這裡有角色的帳號」
    給主管挑選人員，所以也確認這支只回傳有 MK_Dashboard 角色的人。"""
    database_url = setup_iam_test_schema()
    os.environ["DATABASE_URL"] = database_url  # 單獨執行時，app 第一次 import 就要讀得到
    sys.path.insert(0, str(IAM_DIR))
    import app as iam
    import admin_cli
    import iam.db as iam_db_module
    import iam.security as iam_security
    from iam.roles import permission_role_choices, role_prefix_for_client, suggested_roles_for_client
    from iam.user_import import import_default_user_roles

    iam.close_db_pool()
    iam_db_module.DB_SCHEMA = TEST_SCHEMA
    os.environ["DATABASE_URL"] = database_url

    iam_db_module.init_db()
    redirects = {
        "mk-dashboard": "http://127.0.0.1:8008/auth/callback",
        "meeting-system": "http://127.0.0.1:8001/auth/callback",
    }
    secrets_by_client = {"mk-dashboard": "test-mk-dashboard-secret", "meeting-system": "test-client-secret"}
    admin_cli.create_client("mk-dashboard", "行銷課專案管理平台", secrets_by_client["mk-dashboard"], [redirects["mk-dashboard"]])
    admin_cli.create_client("meeting-system", "Meeting", secrets_by_client["meeting-system"], [redirects["meeting-system"]])
    for username, display in (("mkuser", "行銷成員"), ("mkboss", "行銷主管"), ("boss", "最高管理者"), ("meeter", "會議使用者"), ("nobody", "沒有任何權限")):
        admin_cli.create_user(username, display, "CorrectHorse!2026")
    admin_cli.grant("mkuser", "mk-dashboard", "MK_Dashboard:user")
    admin_cli.grant("mkboss", "mk-dashboard", "MK_Dashboard:admin")
    admin_cli.grant("boss", "central-iam", "iam:super_admin")
    admin_cli.grant("meeter", "meeting-system", "meeting:user")

    verifier = "v" * 64
    challenge = iam_security.b64url(hashlib.sha256(verifier.encode()).digest())

    def oauth_login(username, client_id):
        target = TestClient(iam.app)
        params = {
            "client_id": client_id, "redirect_uri": redirects[client_id], "state": "state-1",
            "code_challenge": challenge, "code_challenge_method": "S256", "response_type": "code",
            "scope": "openid profile roles", "nonce": "nonce-1",
        }
        response = target.post(
            "/login", data={**params, "username": username, "password": "CorrectHorse!2026"}, follow_redirects=False
        )
        return target, params, response

    def userinfo_for(client_id, response):
        code = parse_qs(urlparse(response.headers["location"]).query)["code"][0]
        token = TestClient(iam.app).post("/oauth/token", data={
            "grant_type": "authorization_code", "client_id": client_id, "client_secret": secrets_by_client[client_id],
            "redirect_uri": redirects[client_id], "code": code, "code_verifier": verifier,
        })
        check(token.status_code == 200, f"{client_id} 的授權碼可以換 Token")
        info = TestClient(iam.app).get("/userinfo", headers={"Authorization": f"Bearer {token.json()['access_token']}"})
        check(info.status_code == 200, f"{client_id} 的 Token 可以取得 UserInfo")
        return info.json(), iam_security.decode_jwt(token.json()["access_token"])

    mkuser_client, mkuser_params, mkuser_login = oauth_login("mkuser", "mk-dashboard")
    check(mkuser_login.status_code == 303 and "code=" in mkuser_login.headers["location"], "被授予 MK_Dashboard:user 的成員可以登入 MK_Dashboard")
    mkuser_info, mkuser_claims = userinfo_for("mk-dashboard", mkuser_login)
    check(mkuser_info["roles"] == ["MK_Dashboard:user"], "MK_Dashboard 的 UserInfo 帶 MK_Dashboard:user（大小寫與底線原樣保留）")
    check(mkuser_claims["roles"] == ["MK_Dashboard:user"], "MK_Dashboard 的 access token 帶 MK_Dashboard:user")
    _, _, mkboss_login = oauth_login("mkboss", "mk-dashboard")
    mkboss_info, _ = userinfo_for("mk-dashboard", mkboss_login)
    check(mkboss_info["roles"] == ["MK_Dashboard:admin"], "MK_Dashboard 的 UserInfo 帶 MK_Dashboard:admin")

    for username, label in (
        ("boss", "中央平台最高管理者（沒有 MK_Dashboard 角色）"),
        ("meeter", "有其他系統權限的使用者"),
        ("nobody", "沒有任何權限的使用者"),
    ):
        _, _, denied = oauth_login(username, "mk-dashboard")
        check(denied.status_code == 403 and "權限不足" in denied.text, f"{label}不能進 MK_Dashboard")
        check("code=" not in denied.headers.get("location", ""), f"{label}拿不到 MK_Dashboard 的授權碼")
        check("請洽系統管理員協助開通" in denied.text, f"{label}看到的 MK_Dashboard 權限不足頁仍說「請洽系統管理員協助開通」（有角色可授予的系統）")

    # 已經有中央 session 的人直接打 /authorize，走同一個伺服器端檢查。
    check(mkuser_client.get("/authorize", params=mkuser_params, follow_redirects=False).status_code == 303, "已登入的 MK_Dashboard 成員 /authorize 核發授權碼")
    boss_client = TestClient(iam.app)
    boss_csrf = re.search(r'name="csrf_token" value="([^"]+)"', boss_client.get("/login").text).group(1)
    boss_client.post("/login", data={"portal_login": "1", "csrf_token": boss_csrf, "username": "boss", "password": "CorrectHorse!2026"}, follow_redirects=False)
    check(boss_client.get("/authorize", params=mkuser_params, follow_redirects=False).status_code == 403, "已登入的中央平台管理者 /authorize MK_Dashboard 被擋下")

    # MK_Dashboard 的角色不影響其他系統。
    _, _, mk_meeting = oauth_login("mkuser", "meeting-system")
    check(mk_meeting.status_code == 403, "MK_Dashboard 的角色不會變成會議系統權限")

    # /portal 卡片：只有被授權的人看得到。
    def portal_text(username):
        target = TestClient(iam.app)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', target.get("/login").text).group(1)
        target.post("/login", data={"portal_login": "1", "csrf_token": csrf, "username": username, "password": "CorrectHorse!2026"}, follow_redirects=False)
        return target.get("/portal").text

    for username, label in (("mkuser", "成員"), ("mkboss", "主管")):
        text = portal_text(username)
        check("行銷課專案管理平台" in text and ":8008/login" in text, f"MK_Dashboard {label}的系統總覽有卡片，連到它的登入入口")
    card = re.search(r"<h2>行銷課專案管理平台</h2>.*?</a>", portal_text("mkuser"), re.S)
    tags = re.findall(r'<span class="system-tag[^>]*>([^<]+)</span>', card.group(0)) if card else []
    check(tags == ["示範", "行銷部"], "MK_Dashboard 卡片的標籤是「示範」與「行銷部」，沒有別的")
    for username, label in (("boss", "中央平台管理者"), ("meeter", "有其他系統權限的使用者"), ("nobody", "沒有任何權限的使用者")):
        check("行銷課專案管理平台" not in portal_text(username), f"{label}的系統總覽沒有 MK_Dashboard 卡片")
    public_home = TestClient(iam.app).get("/").text
    check(re.search(r'<a class="menu-tile" href="[^"]*:8008/login">.*?行銷課專案管理平台</a>', public_home, re.S) is not None, "未登入的首頁公司系統選單有 MK_Dashboard，連到它的登入入口")

    # 角色設定：帳號管理頁只允許這兩個角色；批次匯入不會自動核發（要由管理者逐一授權）。
    check(role_prefix_for_client("mk-dashboard") == "MK_Dashboard", "MK_Dashboard 的角色前綴是 MK_Dashboard（不是 mk-dashboard）")
    check(suggested_roles_for_client("mk-dashboard") == ["MK_Dashboard:user", "MK_Dashboard:admin"], "指派權限只允許 MK_Dashboard:user／:admin")
    check([role for role, *_ in permission_role_choices("mk-dashboard")] == ["MK_Dashboard:user", "MK_Dashboard:admin"], "角色卡片列出使用者與主管")
    default_roles = import_default_user_roles()
    check(all(client != "mk-dashboard" for client, _role in default_roles), "批次匯入不會自動核發 MK_Dashboard 的角色（部門專用，要逐一授權）")
    check(("meeting-system", "meeting:user") in default_roles, "批次匯入照舊核發其他系統的 :user")

    # /api/client-users：MK_Dashboard 用自己的 client 憑證取回「在它這裡有角色」的帳號，給主管挑選人員。
    listing = TestClient(iam.app).post("/api/client-users", data={"client_id": "mk-dashboard", "client_secret": secrets_by_client["mk-dashboard"]})
    check(listing.status_code == 200, "MK_Dashboard 可以用自己的 client 憑證取得帳號清單")
    listed = {user["preferred_username"]: user["roles"] for user in listing.json()["users"]}
    check(listed == {"mkuser": ["MK_Dashboard:user"], "mkboss": ["MK_Dashboard:admin"]}, "帳號清單只有在 MK_Dashboard 有角色的人，不含其他系統的人員")
    wrong = TestClient(iam.app).post("/api/client-users", data={"client_id": "mk-dashboard", "client_secret": "wrong"})
    check(wrong.status_code == 401, "用錯的 client_secret 取不到帳號清單")

    # 每日提醒：MK_Dashboard 用自己的 client 憑證替使用者建立站內通知，點進去回到 MK_Dashboard 自己的頁面。
    reminder = {
        "client_id": "mk-dashboard", "client_secret": secrets_by_client["mk-dashboard"],
        "external_ref": "mk-reminder:2026-11-04:mkuser", "category": "mk-reminder", "action_type": "none",
        "title": "今日提醒：1 項任務需要注意（已逾期 1）", "message": "【已逾期】\n• 主視覺（海外展覽）｜逾期 2 天",
        "target_path": "/?task=abc", "username": "mkuser",
    }
    created = TestClient(iam.app).post("/internal/notifications", json=reminder)
    check(created.status_code == 200, "MK_Dashboard 可以替使用者建立每日提醒的站內通知")
    again = TestClient(iam.app).post("/internal/notifications", json={**reminder, "message": "【已逾期】\n• 重送"})
    check(again.status_code == 200 and again.json()["notification_id"] == created.json()["notification_id"], "同一天重送只更新同一則通知，不會重複")
    check(TestClient(iam.app).post("/internal/notifications", json={**reminder, "username": "ghost"}).status_code == 404, "收件人不存在時回 404（MK_Dashboard 據此放棄重試）")
    check(TestClient(iam.app).post("/internal/notifications", json={**reminder, "client_secret": "wrong"}).status_code == 401, "用錯的 client_secret 不能建立通知")
    mk_session = TestClient(iam.app)
    mk_csrf = re.search(r'name="csrf_token" value="([^"]+)"', mk_session.get("/login").text).group(1)
    mk_session.post("/login", data={"portal_login": "1", "csrf_token": mk_csrf, "username": "mkuser", "password": "CorrectHorse!2026"}, follow_redirects=False)
    mine = mk_session.get("/api/notifications").json()["notifications"]
    item = next((n for n in mine if n["category"] == "mk-reminder"), None)
    check(item is not None and item["source"] == "行銷課專案管理平台", "使用者在通知中心看到來源是 MK_Dashboard")
    check(item["message"].endswith("• 重送") and ":8008/?task=abc" in (item["target_url"] or ""), "通知的連結指到 MK_Dashboard 自己的入口，並帶著任務編號")

    iam.close_db_pool()
    teardown_iam_test_schema(database_url)


def test_token_tracker_client():
    """額度監控（token-tracker）有兩個角色 quota:user／quota:admin（角色前綴是 quota，不是 client_id）：
    被授權的人進得去，/portal 才看得到卡片；其他人（包含中央平台管理者、有其他系統權限的人）都不行。
    它是個人使用資訊，批次匯入帳號不會自動核發（企劃書 3.5），要由管理者逐一授權。額度監控用
    /api/client-users 取回「在它這裡有角色的帳號」（失去角色後清除成員的連結）、用 /internal/notifications
    送額度提醒，所以也確認這兩支，以及 admin_cli.py register-token-tracker 註冊出來的 client 能登入。"""
    database_url = setup_iam_test_schema()
    os.environ["DATABASE_URL"] = database_url
    sys.path.insert(0, str(IAM_DIR))
    import app as iam
    import admin_cli
    import iam.db as iam_db_module
    import iam.security as iam_security
    from iam.roles import permission_role_choices, role_prefix_for_client, suggested_roles_for_client
    from iam.user_import import import_default_user_roles

    iam.close_db_pool()
    iam_db_module.DB_SCHEMA = TEST_SCHEMA
    os.environ["DATABASE_URL"] = database_url

    iam_db_module.init_db()
    # 用真正的 admin_cli 註冊指令建立 client（secret 從環境變數讀，不經命令列）。
    os.environ["TOKEN_TRACKER_IAM_CLIENT_SECRET"] = "test-token-tracker-secret"
    admin_cli.register_token_tracker()
    redirects = {
        "token-tracker": "http://127.0.0.1:8010/auth/callback",
        "meeting-system": "http://127.0.0.1:8001/auth/callback",
    }
    secrets_by_client = {"token-tracker": "test-token-tracker-secret", "meeting-system": "test-client-secret"}
    admin_cli.create_client("meeting-system", "Meeting", secrets_by_client["meeting-system"], [redirects["meeting-system"]])
    for username, display in (("quser", "額度成員"), ("qadmin", "額度管理者"), ("boss", "最高管理者"), ("meeter", "會議使用者"), ("nobody", "沒有任何權限")):
        admin_cli.create_user(username, display, "CorrectHorse!2026")
    admin_cli.grant("quser", "token-tracker", "quota:user")
    admin_cli.grant("qadmin", "token-tracker", "quota:admin")
    admin_cli.grant("boss", "central-iam", "iam:super_admin")
    admin_cli.grant("meeter", "meeting-system", "meeting:user")

    verifier = "v" * 64
    challenge = iam_security.b64url(hashlib.sha256(verifier.encode()).digest())

    def oauth_login(username, client_id):
        target = TestClient(iam.app)
        params = {
            "client_id": client_id, "redirect_uri": redirects[client_id], "state": "state-1",
            "code_challenge": challenge, "code_challenge_method": "S256", "response_type": "code",
            "scope": "openid profile roles", "nonce": "nonce-1",
        }
        response = target.post(
            "/login", data={**params, "username": username, "password": "CorrectHorse!2026"}, follow_redirects=False
        )
        return target, params, response

    def userinfo_for(client_id, response):
        code = parse_qs(urlparse(response.headers["location"]).query)["code"][0]
        token = TestClient(iam.app).post("/oauth/token", data={
            "grant_type": "authorization_code", "client_id": client_id, "client_secret": secrets_by_client[client_id],
            "redirect_uri": redirects[client_id], "code": code, "code_verifier": verifier,
        })
        check(token.status_code == 200, f"{client_id} 的授權碼可以換 Token")
        info = TestClient(iam.app).get("/userinfo", headers={"Authorization": f"Bearer {token.json()['access_token']}"})
        check(info.status_code == 200, f"{client_id} 的 Token 可以取得 UserInfo")
        return info.json()

    quser_client, quser_params, quser_login = oauth_login("quser", "token-tracker")
    check(quser_login.status_code == 303 and "code=" in quser_login.headers["location"], "被授予 quota:user 的成員可以登入額度監控（register-token-tracker 註冊的 redirect_uri 有效）")
    check(userinfo_for("token-tracker", quser_login)["roles"] == ["quota:user"], "額度監控的 UserInfo 帶 quota:user")
    _, _, qadmin_login = oauth_login("qadmin", "token-tracker")
    check(userinfo_for("token-tracker", qadmin_login)["roles"] == ["quota:admin"], "額度監控的 UserInfo 帶 quota:admin")

    for username, label in (
        ("boss", "中央平台最高管理者（沒有額度監控角色）"),
        ("meeter", "有其他系統權限的使用者"),
        ("nobody", "沒有任何權限的使用者"),
    ):
        _, _, denied = oauth_login(username, "token-tracker")
        check(denied.status_code == 403 and "權限不足" in denied.text, f"{label}不能進額度監控")
        check("code=" not in denied.headers.get("location", ""), f"{label}拿不到額度監控的授權碼")

    _, _, token_meeting = oauth_login("quser", "meeting-system")
    check(token_meeting.status_code == 403, "額度監控的角色不會變成會議系統權限")

    # /portal 卡片：只有被授權的人看得到。
    def portal_text(username):
        target = TestClient(iam.app)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', target.get("/login").text).group(1)
        target.post("/login", data={"portal_login": "1", "csrf_token": csrf, "username": username, "password": "CorrectHorse!2026"}, follow_redirects=False)
        return target.get("/portal").text

    for username, label in (("quser", "成員"), ("qadmin", "管理者")):
        text = portal_text(username)
        check("額度監控" in text and ":8010/login" in text, f"額度監控{label}的系統總覽有卡片，連到它的登入入口")
    card = re.search(r"<h2>額度監控</h2>.*?</a>", portal_text("quser"), re.S)
    tags = re.findall(r'<span class="system-tag[^>]*>([^<]+)</span>', card.group(0)) if card else []
    check(tags == ["全公司", "管理部"], "額度監控卡片的標籤是「全公司」與「管理部」，沒有別的")
    for username, label in (("boss", "中央平台管理者"), ("meeter", "有其他系統權限的使用者"), ("nobody", "沒有任何權限的使用者")):
        check("額度監控" not in portal_text(username), f"{label}的系統總覽沒有額度監控卡片")
    public_home = TestClient(iam.app).get("/").text
    check(re.search(r'<a class="menu-tile" href="[^"]*:8010/login">.*?額度監控</a>', public_home, re.S) is not None, "未登入的首頁公司系統選單有額度監控，連到它的登入入口")

    # 角色設定：帳號管理頁只允許這兩個角色；批次匯入不會自動核發（要由管理者逐一授權）。
    check(role_prefix_for_client("token-tracker") == "quota", "額度監控的角色前綴是 quota（不是 token-tracker）")
    check(suggested_roles_for_client("token-tracker") == ["quota:user", "quota:admin"], "指派權限只允許 quota:user／:admin")
    check([role for role, *_ in permission_role_choices("token-tracker")] == ["quota:user", "quota:admin"], "角色卡片列出使用者與管理者")
    default_roles = import_default_user_roles()
    check(all(client != "token-tracker" for client, _role in default_roles), "批次匯入不會自動核發額度監控的角色（個人使用資訊，要逐一授權）")
    check(("meeting-system", "meeting:user") in default_roles, "批次匯入照舊核發其他系統的 :user")

    # /api/client-users：額度監控用自己的 client 憑證取回「在它這裡有角色」的帳號，失去角色的成員才能被清掉連結。
    listing = TestClient(iam.app).post("/api/client-users", data={"client_id": "token-tracker", "client_secret": secrets_by_client["token-tracker"]})
    check(listing.status_code == 200, "額度監控可以用自己的 client 憑證取得帳號清單")
    listed = {user["preferred_username"]: user["roles"] for user in listing.json()["users"]}
    check(listed == {"quser": ["quota:user"], "qadmin": ["quota:admin"]}, "帳號清單只有在額度監控有角色的人，不含其他系統的人員")
    check(TestClient(iam.app).post("/api/client-users", data={"client_id": "token-tracker", "client_secret": "wrong"}).status_code == 401, "用錯的 client_secret 取不到帳號清單")

    # 額度提醒：額度監控用自己的 client 憑證替成員建立站內通知，點進去回到額度監控自己的頁面。
    alert = {
        "client_id": "token-tracker", "client_secret": secrets_by_client["token-tracker"],
        "external_ref": "tt-alert:acc-1:five_hour:80:1900000000", "category": "token-tracker", "action_type": "none",
        "title": "額度提醒｜Codex 主帳號 5 小時額度已用 80%", "message": "你的 Codex 帳號「Codex 主帳號」5 小時額度目前已用 82%，剩餘 18%。",
        "target_path": "/", "username": "quser",
    }
    created = TestClient(iam.app).post("/internal/notifications", json=alert)
    check(created.status_code == 200, "額度監控可以替成員建立額度提醒的站內通知")
    again = TestClient(iam.app).post("/internal/notifications", json={**alert, "message": "你的 Codex 帳號「Codex 主帳號」5 小時額度目前已用 83%，剩餘 17%。"})
    check(again.status_code == 200 and again.json()["notification_id"] == created.json()["notification_id"], "網路逾時後重送同一則提醒只更新同一則通知，不會重複")
    check(TestClient(iam.app).post("/internal/notifications", json={**alert, "username": "ghost"}).status_code == 404, "收件人不存在時回 404（額度監控據此放棄重試）")
    check(TestClient(iam.app).post("/internal/notifications", json={**alert, "client_secret": "wrong"}).status_code == 401, "用錯的 client_secret 不能建立通知")
    session = TestClient(iam.app)
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', session.get("/login").text).group(1)
    session.post("/login", data={"portal_login": "1", "csrf_token": csrf, "username": "quser", "password": "CorrectHorse!2026"}, follow_redirects=False)
    mine = session.get("/api/notifications").json()["notifications"]
    item = next((n for n in mine if n["category"] == "token-tracker"), None)
    check(item is not None and item["source"] == "額度監控", "成員在通知中心看到來源是額度監控")
    check("83%" in item["message"] and ":8010/" in (item["target_url"] or ""), "通知的連結指到額度監控自己的入口")

    iam.close_db_pool()
    teardown_iam_test_schema(database_url)


def test_assistant_client():
    """工具間助理（assistant）：角色 assistant:user／assistant:admin（前綴就是 client_id）；批次匯入自動核發 :user（目標是
    全公司；企劃書 V1-S5 驗收期間先不要對全公司發放，只授權給開發與管理者）。admin_cli.py register-assistant 註冊出來的 client
    能登入，登入只看得到它自己的角色。助理用自己的 client 憑證向中央 IAM 換「核發給 RAG」的身分斷言，azp 必須是 assistant——
    RAG 以 azp 對應系統名稱（兩邊不同就會一律 401），這是助理能不能查到知識庫的關鍵。"""
    database_url = setup_iam_test_schema()
    os.environ["DATABASE_URL"] = database_url
    sys.path.insert(0, str(IAM_DIR))
    import app as iam
    import admin_cli
    import iam.db as iam_db_module
    import iam.security as iam_security
    from iam.db import db
    from iam.roles import permission_role_choices, role_prefix_for_client, suggested_roles_for_client
    from iam.user_import import import_default_user_roles

    iam.close_db_pool()
    iam_db_module.DB_SCHEMA = TEST_SCHEMA
    os.environ["DATABASE_URL"] = database_url

    iam_db_module.init_db()
    os.environ["ASSISTANT_IAM_CLIENT_SECRET"] = "test-assistant-secret"
    admin_cli.register_assistant()
    admin_cli.create_client("rag-system", "RAG 知識檢索子系統", "test-rag-system-secret", ["http://127.0.0.1:8005/auth/callback"])
    redirect = "http://127.0.0.1:8011/auth/callback"
    for username, display in (("auser", "助理使用者"), ("aadmin", "助理管理者"), ("nobody", "沒有任何權限")):
        admin_cli.create_user(username, display, "CorrectHorse!2026")
    admin_cli.grant("auser", "assistant", "assistant:user")
    admin_cli.grant("aadmin", "assistant", "assistant:admin")

    verifier = "v" * 64
    challenge = iam_security.b64url(hashlib.sha256(verifier.encode()).digest())

    def oauth_login(username):
        params = {
            "client_id": "assistant", "redirect_uri": redirect, "state": "state-1", "code_challenge": challenge,
            "code_challenge_method": "S256", "response_type": "code", "scope": "openid profile roles", "nonce": "nonce-1",
        }
        return TestClient(iam.app).post(
            "/login", data={**params, "username": username, "password": "CorrectHorse!2026"}, follow_redirects=False)

    def userinfo(response):
        code = parse_qs(urlparse(response.headers["location"]).query)["code"][0]
        token = TestClient(iam.app).post("/oauth/token", data={
            "grant_type": "authorization_code", "client_id": "assistant", "client_secret": "test-assistant-secret",
            "redirect_uri": redirect, "code": code, "code_verifier": verifier,
        })
        check(token.status_code == 200, "助理的授權碼可以換 Token")
        info = TestClient(iam.app).get("/userinfo", headers={"Authorization": f"Bearer {token.json()['access_token']}"})
        check(info.status_code == 200, "助理的 Token 可以取得 UserInfo")
        return info.json()

    login = oauth_login("auser")
    check(login.status_code == 303 and "code=" in login.headers["location"], "被授予 assistant:user 的員工可以登入助理（register-assistant 註冊的 redirect_uri 有效）")
    check(userinfo(login)["roles"] == ["assistant:user"], "助理的 UserInfo 帶 assistant:user")
    check(userinfo(oauth_login("aadmin"))["roles"] == ["assistant:admin"], "助理的 UserInfo 帶 assistant:admin")
    denied = oauth_login("nobody")
    check(denied.status_code == 403 and "code=" not in denied.headers.get("location", ""), "沒有助理角色的人不能登入助理")

    check(role_prefix_for_client("assistant") == "assistant", "助理的角色前綴就是 assistant")
    check(suggested_roles_for_client("assistant") == ["assistant:user", "assistant:admin"], "指派權限只允許 assistant:user／:admin")
    check([role for role, *_ in permission_role_choices("assistant")] == ["assistant:user", "assistant:admin"], "角色卡片列出使用者與管理者")
    check(("assistant", "assistant:user") in import_default_user_roles(), "批次匯入會自動核發 assistant:user（全公司）")

    # 身分斷言：助理以自己的 client 憑證換一張核發給 RAG 的斷言；RAG 驗證後看到 azp＝assistant、sub＝提問者。
    with db() as conn:
        user_id = str(conn.execute("SELECT id FROM users WHERE username=?", ("auser",)).fetchone()["id"])
        now = int(time.time())
        conn.execute(
            "INSERT INTO sessions(token_hash, user_id, expires_at, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?)",
            # 前面 OAuth 登入已經替這個人建了一筆真的登入紀錄，而 /api/session-marker 回傳「最新一筆」，所以這筆要比它新。
            ("assistant-session-marker", user_id, now + 3600, now + 100, now + 100),
        )
    creds = {"client_id": "assistant", "client_secret": "test-assistant-secret"}
    api = TestClient(iam.app)
    marker = api.post("/api/session-marker", data={**creds, "user_id": user_id})
    check(marker.status_code == 200 and marker.json()["marker"] == "assistant-session-marker", "助理可以查到提問者目前有效的登入")
    issued = api.post("/api/user-assertion", data={**creds, "user_id": user_id, "session_marker": marker.json()["marker"], "audience": "rag-system"})
    check(issued.status_code == 200, f"助理可以換到核發給 RAG 的身分斷言：{issued.text}")
    verified = api.post("/api/verify-user-assertion", data={
        "client_id": "rag-system", "client_secret": "test-rag-system-secret", "assertion": issued.json()["assertion"]})
    check(verified.status_code == 200, f"RAG 可以驗證這張斷言：{verified.text}")
    claims = verified.json()
    check(claims.get("azp") == "assistant" and claims.get("sub") == user_id, "斷言的 azp 是 assistant、sub 是提問者（RAG 用 azp 對應系統名稱）")
    check(api.post("/api/session-marker", data={**creds, "client_secret": "wrong", "user_id": user_id}).status_code == 401, "用錯的 client_secret 查不到登入狀態")

    iam.close_db_pool()
    teardown_iam_test_schema(database_url)


def test_todo_client():
    """管理部 TODO（todo-system，原「施工進度」）有兩個角色 TODO:user（檢視）／TODO:admin（管理部）：
    被授權的人進得去，/portal 才看得到卡片；其他人（包含中央平台管理者、有其他系統權限的人）都不行。
    TODO:user 跟其他系統一樣，批次匯入帳號時自動核發（讓全公司都看得到進度）；TODO:admin 要逐一授權。
    管理部 TODO 用 /api/client-users 取回人員清單、用 /api/client-user-theme 跟著中央平台的主題，
    舊的 /progress 與 /admin/progress 網址則導向 管理部 TODO。"""
    database_url = setup_iam_test_schema()
    os.environ["DATABASE_URL"] = database_url
    sys.path.insert(0, str(IAM_DIR))
    import app as iam
    import admin_cli
    import iam.db as iam_db_module
    import iam.security as iam_security
    from iam.roles import permission_role_choices, role_prefix_for_client, suggested_roles_for_client
    from iam.user_import import import_default_user_roles

    iam.close_db_pool()
    iam_db_module.DB_SCHEMA = TEST_SCHEMA
    os.environ["DATABASE_URL"] = database_url

    iam_db_module.init_db()
    redirects = {
        "todo": "http://127.0.0.1:8009/auth/callback",
        "meeting-system": "http://127.0.0.1:8001/auth/callback",
    }
    secrets_by_client = {"todo": "test-todo-secret", "meeting-system": "test-client-secret"}
    admin_cli.create_client("todo", "管理部 TODO", secrets_by_client["todo"], [redirects["todo"]])
    admin_cli.create_client("meeting-system", "Meeting", secrets_by_client["meeting-system"], [redirects["meeting-system"]])
    for username, display in (("viewer", "一般同仁"), ("staff", "管理部同仁"), ("boss", "最高管理者"), ("meeter", "會議使用者"), ("nobody", "沒有任何權限")):
        admin_cli.create_user(username, display, "CorrectHorse!2026")
    admin_cli.grant("viewer", "todo", "TODO:user")
    admin_cli.grant("staff", "todo", "TODO:admin")
    admin_cli.grant("boss", "central-iam", "iam:super_admin")
    admin_cli.grant("meeter", "meeting-system", "meeting:user")

    verifier = "v" * 64
    challenge = iam_security.b64url(hashlib.sha256(verifier.encode()).digest())

    def oauth_login(username, client_id):
        target = TestClient(iam.app)
        params = {
            "client_id": client_id, "redirect_uri": redirects[client_id], "state": "state-1",
            "code_challenge": challenge, "code_challenge_method": "S256", "response_type": "code",
            "scope": "openid profile roles", "nonce": "nonce-1",
        }
        response = target.post(
            "/login", data={**params, "username": username, "password": "CorrectHorse!2026"}, follow_redirects=False
        )
        return target, params, response

    def userinfo_for(client_id, response):
        code = parse_qs(urlparse(response.headers["location"]).query)["code"][0]
        token = TestClient(iam.app).post("/oauth/token", data={
            "grant_type": "authorization_code", "client_id": client_id, "client_secret": secrets_by_client[client_id],
            "redirect_uri": redirects[client_id], "code": code, "code_verifier": verifier,
        })
        check(token.status_code == 200, f"{client_id} 的授權碼可以換 Token")
        info = TestClient(iam.app).get("/userinfo", headers={"Authorization": f"Bearer {token.json()['access_token']}"})
        check(info.status_code == 200, f"{client_id} 的 Token 可以取得 UserInfo")
        return info.json(), iam_security.decode_jwt(token.json()["access_token"])

    viewer_client, viewer_params, viewer_login = oauth_login("viewer", "todo")
    check(viewer_login.status_code == 303 and "code=" in viewer_login.headers["location"], "被授予 TODO:user 的同仁可以登入管理部 TODO")
    viewer_info, viewer_claims = userinfo_for("todo", viewer_login)
    check(viewer_info["roles"] == ["TODO:user"], "管理部 TODO 的 UserInfo 帶 TODO:user（大寫原樣保留）")
    check(viewer_claims["roles"] == ["TODO:user"], "管理部 TODO 的 access token 帶 TODO:user")
    _, _, staff_login = oauth_login("staff", "todo")
    staff_info, _ = userinfo_for("todo", staff_login)
    check(staff_info["roles"] == ["TODO:admin"], "管理部 TODO 的 UserInfo 帶 TODO:admin")

    for username, label in (
        ("boss", "中央平台最高管理者（沒有 TODO 角色）"),
        ("meeter", "有其他系統權限的使用者"),
        ("nobody", "沒有任何權限的使用者"),
    ):
        _, _, denied = oauth_login(username, "todo")
        check(denied.status_code == 403 and "權限不足" in denied.text, f"{label}不能進管理部 TODO")
        check("code=" not in denied.headers.get("location", ""), f"{label}拿不到 管理部 TODO 的授權碼")
    check(viewer_client.get("/authorize", params=viewer_params, follow_redirects=False).status_code == 303, "已登入的 TODO:user /authorize 核發授權碼")
    _, _, viewer_meeting = oauth_login("viewer", "meeting-system")
    check(viewer_meeting.status_code == 403, "TODO 的角色不會變成會議系統權限")

    # /portal 卡片與首頁選單
    def portal_text(username):
        target = TestClient(iam.app)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', target.get("/login").text).group(1)
        target.post("/login", data={"portal_login": "1", "csrf_token": csrf, "username": username, "password": "CorrectHorse!2026"}, follow_redirects=False)
        return target.get("/portal").text

    # 系統總覽不放 管理部 TODO 大卡片，入口只留「SOS 求救站」裡的「施工進度」小卡片（連到 /progress）。
    for username, label in (("viewer", "檢視者"), ("staff", "管理部"), ("boss", "中央平台管理者"), ("meeter", "有其他系統權限的使用者"), ("nobody", "沒有任何權限的使用者")):
        text = portal_text(username)
        check("<h2>管理部 TODO</h2>" not in text, f"{label}的系統總覽沒有 管理部 TODO 大卡片")
        check('href="/progress"' in text and "施工進度" in text, f"{label}的系統總覽「SOS 求救站」仍有施工進度小卡片，連到 /progress")
    public_home = TestClient(iam.app).get("/").text
    check(re.search(r'<a class="menu-tile" href="[^"]*:8009/login">.*?管理部 TODO</a>', public_home, re.S) is not None, "未登入的首頁公司系統選單有管理部 TODO，連到它的登入入口")
    check('href="/progress"' in public_home and "施工進度" in public_home, "首頁「SOS 求救站」的施工進度卡片仍在，連到 /progress")
    check("目前開發到哪裡" not in public_home, "施工進度卡片沒有多餘的灰字說明")

    # 舊網址導向 管理部 TODO（主機名稱沿用使用者連進來的網址）
    for path in ("/progress", "/admin/progress"):
        moved = TestClient(iam.app).get(path, headers={"host": "app-server:8000"}, follow_redirects=False)
        check(moved.status_code == 303 and moved.headers["location"] == "http://app-server:8009/login", f"{path} 導向管理部 TODO 的登入入口，主機名稱沿用使用者連進來的")

    # 角色設定
    check(role_prefix_for_client("todo") == "TODO", "管理部 TODO 的角色前綴是 TODO（大寫）")
    check(suggested_roles_for_client("todo") == ["TODO:user", "TODO:admin"], "指派權限只允許 TODO:user／:admin")
    check([role for role, *_ in permission_role_choices("todo")] == ["TODO:user", "TODO:admin"], "角色卡片列出檢視者與管理部")
    default_roles = import_default_user_roles()
    check(("todo", "TODO:user") in default_roles, "批次匯入自動核發 TODO:user（全公司都能看進度）")
    check(("todo", "TODO:admin") not in default_roles, "TODO:admin 不會自動核發（要逐一授權給管理部）")

    # /api/client-users：只回傳在 管理部 TODO 有角色的人（給管理部替卡片挑成員）
    listing = TestClient(iam.app).post("/api/client-users", data={"client_id": "todo", "client_secret": secrets_by_client["todo"]})
    check(listing.status_code == 200, "管理部 TODO 可以用自己的 client 憑證取得帳號清單")
    listed = {user["preferred_username"]: user["roles"] for user in listing.json()["users"]}
    check(listed == {"viewer": ["TODO:user"], "staff": ["TODO:admin"]}, "帳號清單只有在 管理部 TODO 有角色的人，不含其他系統的人員")
    check(TestClient(iam.app).post("/api/client-users", data={"client_id": "todo", "client_secret": "wrong"}).status_code == 401, "用錯的 client_secret 取不到帳號清單")

    # /api/client-user-theme：管理部 TODO 跟著使用者在中央平台選的深色／淺色
    with iam_db_module.db() as conn:
        viewer_id = conn.execute("SELECT id FROM users WHERE username='viewer'").fetchone()["id"]
        conn.execute("UPDATE users SET theme_preference='light' WHERE username='viewer'")
        meeter_id = conn.execute("SELECT id FROM users WHERE username='meeter'").fetchone()["id"]
    theme = TestClient(iam.app).post("/api/client-user-theme", data={"client_id": "todo", "client_secret": secrets_by_client["todo"], "user_id": str(viewer_id)})
    check(theme.status_code == 200 and theme.json() == {"theme": "light"}, "管理部 TODO 查得到使用者在中央平台選的主題")
    other = TestClient(iam.app).post("/api/client-user-theme", data={"client_id": "todo", "client_secret": secrets_by_client["todo"], "user_id": str(meeter_id)})
    check(other.status_code == 404, "沒有 TODO 角色的人，管理部 TODO 查不到他的主題")

    # 中央登出要一併清掉 管理部 TODO 自己的 cookie
    cleared = " ".join(viewer_client.get("/logout", follow_redirects=False).headers.get_list("set-cookie"))
    check("todo_session=" in cleared and "todo_oauth_state=" in cleared, "中央登出會一併清掉 管理部 TODO 的 session 與登入狀態 cookie")

    iam.close_db_pool()
    teardown_iam_test_schema(database_url)


def test_calendar_external_sync():
    """下游系統（管理部 TODO）把卡片到期日同步成使用者行事曆的個人備忘錄：工具間首頁的「今日備忘」直接看得到，
    使用者只能看、不能改或刪；清單整批對帳（重送沒有變動、日期或完成狀態變了就更新、不再出現就移除），
    只動這個系統自己建立的項目。"""
    database_url = setup_iam_test_schema()
    os.environ["DATABASE_URL"] = database_url
    sys.path.insert(0, str(IAM_DIR))
    import app as iam
    import admin_cli
    import iam.db as iam_db_module
    from iam.calendar_service import get_calendar_event, list_personal_memos_for_date, user_can_modify_event
    from iam.weather import weather_widget_html
    from routes.notifications import ensure_calendar_notifications

    iam.close_db_pool()
    iam_db_module.DB_SCHEMA = TEST_SCHEMA
    os.environ["DATABASE_URL"] = database_url
    iam_db_module.init_db()
    from iam.db import db

    secrets_by_client = {"todo": "test-todo-secret", "meeting-system": "test-client-secret"}
    admin_cli.create_client("todo", "管理部 TODO", secrets_by_client["todo"], ["http://127.0.0.1:8009/auth/callback"])
    admin_cli.create_client("meeting-system", "Meeting", secrets_by_client["meeting-system"], ["http://127.0.0.1:8001/auth/callback"])
    for username, display in (("viewer", "一般同仁"), ("staff", "管理部同仁"), ("boss", "最高管理者"), ("nobody", "沒有權限")):
        admin_cli.create_user(username, display, "CorrectHorse!2026")
    admin_cli.grant("viewer", "todo", "TODO:user")
    admin_cli.grant("staff", "todo", "TODO:admin")
    admin_cli.grant("boss", "central-iam", "iam:super_admin")
    with db() as conn:
        ids = {row["username"]: str(row["id"]) for row in conn.execute("SELECT id, username FROM users").fetchall()}

    today = date.today()
    soon = today + timedelta(days=3)

    def sync(entries, client="todo", secret=None):
        return TestClient(iam.app).post(
            "/api/client-calendar-sync",
            json={"client_id": client, "client_secret": secret or secrets_by_client[client], "entries": entries},
        )

    def entry(ref, username, title, day, done=False, path="/?board=1&card=7"):
        return {"ref": ref, "username": username, "title": title, "date": day.isoformat(), "done": done, "path": path}

    def rows(client="todo"):
        with db() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT * FROM calendar_events WHERE source_client_id=? ORDER BY source_ref", (client,)
            ).fetchall()]

    # 驗證與輸入檢查
    check(sync([], secret="wrong").status_code == 401, "client 密鑰不對不能同步行事曆")
    check(TestClient(iam.app).post("/api/client-calendar-sync", content=b"not json").status_code == 400, "不是 JSON 的請求被拒絕")
    for bad, message in (
        ([entry("a", "viewer", "x", today) | {"date": "2026-13-40"}], "日期格式不對"),
        ([entry("a", "viewer", "x", today), entry("a", "staff", "x", today)], "ref 重複"),
        ([entry("a", "viewer", " ", today)], "沒有標題"),
        ([entry("a", "viewer", "x", today, path="https://evil.example/")], "path 不是相對路徑"),
        ([entry("a", "viewer", "x", today) | {"done": "yes"}], "done 不是布林值"),
        ("not a list", "entries 不是清單"),
    ):
        check(sync(bad).status_code == 400, f"同步清單有問題整批拒絕（{message}）")
    check(rows() == [], "被拒絕的清單不會寫入任何項目")

    # 新增：帳號必須在這個系統有角色，對不上的略過
    first = sync([
        entry("card-7:viewer", "viewer", "撰寫部署手冊", today),
        entry("card-7:staff", "staff", "撰寫部署手冊", today),
        entry("card-8:staff", "staff", "月底備份檢查", soon),
        entry("card-7:nobody", "nobody", "撰寫部署手冊", today),
        entry("card-7:ghost", "ghost", "撰寫部署手冊", today),
    ])
    check(first.status_code == 200 and first.json() == {"created": 3, "updated": 0, "removed": 0, "skipped": ["ghost", "nobody"]},
          "三位有 TODO 角色的帳號各建立備忘錄，沒有角色或不存在的帳號略過並回報")
    stored = {row["source_ref"]: row for row in rows()}
    viewer_row = stored["card-7:viewer"]
    check(
        viewer_row["entry_type"] == "memo" and viewer_row["visibility"] == "private" and viewer_row["is_all_day"] is True
        and viewer_row["due_on"] == today and viewer_row["status"] == "in_progress" and viewer_row["tag"] == "blue"
        and viewer_row["source_label"] == "管理部 TODO" and viewer_row["source_path"] == "/?board=1&card=7"
        and str(viewer_row["owner_user_id"]) == ids["viewer"],
        "備忘錄是只有本人看得到的整天項目，到期日就是那一天，並標示來源系統與回到卡片的路徑",
    )

    # 工具間首頁「今日備忘」
    memos = list_personal_memos_for_date(ids["viewer"], today)
    check([memo["title"] for memo in memos] == ["撰寫部署手冊"], "今天到期的卡片出現在本人的「今日備忘」")
    check(list_personal_memos_for_date(ids["viewer"], soon) == [], "還沒到期的卡片不會出現在今天的備忘")
    check([memo["title"] for memo in list_personal_memos_for_date(ids["staff"], soon)] == ["月底備份檢查"], "到期那天才出現在備忘")
    widget = weather_widget_html(memos)
    check("撰寫部署手冊" in widget and "今天還沒有備忘錄" not in widget and "今天沒有排定的事項" not in widget, "首頁小工具顯示這筆備忘")

    # 重送：沒有變動就什麼都不做
    same = sync([entry("card-7:viewer", "viewer", "撰寫部署手冊", today), entry("card-7:staff", "staff", "撰寫部署手冊", today), entry("card-8:staff", "staff", "月底備份檢查", soon)])
    check(same.json() == {"created": 0, "updated": 0, "removed": 0, "skipped": []}, "清單沒有變動時重送不會改任何東西")
    check({row["source_ref"] for row in rows()} == set(stored), "重送後還是同樣三筆，沒有重複")

    # 到期日當天會依既有規則在通知中心提醒；日期改了或完成後，舊的提醒要清掉
    ensure_calendar_notifications(ids["viewer"])
    with db() as conn:
        count_before = conn.execute("SELECT count(*) AS n FROM notifications WHERE user_id=? AND external_ref LIKE ?", (ids["viewer"], f"calendar-%:{viewer_row['id']}:%")).fetchone()["n"]
    check(count_before == 1, "到期當天通知中心有一則提醒")

    # 更新：標題與日期改了；卡片完成
    moved = today + timedelta(days=5)
    changed = sync([
        entry("card-7:viewer", "viewer", "撰寫部署手冊（改名）", moved),
        entry("card-7:staff", "staff", "撰寫部署手冊", today, done=True),
        entry("card-8:staff", "staff", "月底備份檢查", soon),
    ])
    check(changed.json() == {"created": 0, "updated": 2, "removed": 0, "skipped": []}, "標題或日期變了、完成了的項目被更新，沒變的不動")
    stored = {row["source_ref"]: row for row in rows()}
    check(stored["card-7:viewer"]["title"] == "撰寫部署手冊（改名）" and stored["card-7:viewer"]["due_on"] == moved, "日期與標題同步更新")
    check(stored["card-7:staff"]["status"] == "completed" and stored["card-7:staff"]["completed_at"] is not None, "卡片完成就把備忘錄標成完成")
    check(list_personal_memos_for_date(ids["staff"], today) == [], "完成的卡片不再出現在今日備忘")
    check(list_personal_memos_for_date(ids["viewer"], today) == [], "改到別天的卡片今天不再出現")
    with db() as conn:
        count_after = conn.execute("SELECT count(*) AS n FROM notifications WHERE user_id=? AND external_ref LIKE ?", (ids["viewer"], f"calendar-%:{viewer_row['id']}:%")).fetchone()["n"]
    check(count_after == 0, "日期改了，舊的到期提醒通知一併清掉")
    reopened = sync([entry("card-7:viewer", "viewer", "撰寫部署手冊（改名）", moved), entry("card-7:staff", "staff", "撰寫部署手冊", today, done=False), entry("card-8:staff", "staff", "月底備份檢查", soon)])
    check(reopened.json()["updated"] == 1 and rows()[1]["status"] == "in_progress" and rows()[1]["completed_at"] is None, "取消完成會把備忘錄改回進行中")

    # 使用者自己的行事曆項目、其他系統的項目都不受影響
    with db() as conn:
        conn.execute(
            "INSERT INTO calendar_events(owner_user_id, title, starts_at, ends_at, visibility, is_all_day, tag, status, due_on, entry_type, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (ids["viewer"], "自己的備忘", int(time.time()), int(time.time()) + 60, "private", True, "orange", "in_progress", today, "memo", int(time.time()), int(time.time())),
        )
    admin_cli.grant("viewer", "meeting-system", "meeting:user")
    other = sync([entry("run-1:viewer", "viewer", "會議待辦", today, path="/history")], client="meeting-system")
    check(other.status_code == 200 and other.json()["created"] == 1, "另一個系統可以用自己的身分建立自己的項目")
    check(sync([], client="meeting-system").json()["removed"] == 1 and len(rows()) == 3, "清單是各系統自己的：送空清單只清掉自己建立的，不影響 TODO 的項目")
    with db() as conn:
        mine = conn.execute("SELECT count(*) AS n FROM calendar_events WHERE title='自己的備忘'").fetchone()["n"]
    check(mine == 1, "使用者自己建立的備忘錄不受同步影響")

    # 使用者只能看，不能改或刪（包含 IAM 管理者）
    viewer_event = get_calendar_event(str(stored["card-7:viewer"]["id"]))
    check(
        not user_can_modify_event({"id": ids["viewer"]}, viewer_event, False) and not user_can_modify_event({"id": ids["boss"]}, viewer_event, True),
        "自動建立的備忘錄連本人與 IAM 管理者都不能改或刪",
    )
    client = TestClient(iam.app)
    raw = "test-session-viewer"
    now = int(time.time())
    with db() as conn:
        conn.execute(
            "INSERT INTO sessions(token_hash, user_id, expires_at, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?)",
            (hashlib.sha256(raw.encode()).hexdigest(), ids["viewer"], now + 3600, now, now),
        )
    client.cookies.set("iam_session", raw)
    page = client.get(f"/calendar?date={today.isoformat()}")
    check(page.status_code == 200 and "管理部 TODO" in page.text and '"source_label"' in page.text, "行事曆頁面標示這筆來自管理部 TODO")
    check(re.search(r'"source_url": "https?://[^"]+card=7', page.text) is not None, "行事曆頁面帶有回到 TODO 卡片的完整連結")
    csrf = re.search(r'id="event-form".*?name="csrf_token" value="([^"]+)"', page.text, re.S).group(1)
    delete = client.post(f"/calendar/events/{viewer_event['id']}/delete", data={"csrf_token": csrf}, follow_redirects=False)
    check(delete.status_code == 403 and len(rows()) == 3, "直接送刪除請求也被擋下，項目還在")

    # 清單裡不再出現（卡片刪了、日期清掉了、成員移除了）就移除
    removed = sync([entry("card-8:staff", "staff", "月底備份檢查", soon)])
    check(removed.json() == {"created": 0, "updated": 0, "removed": 2, "skipped": []}, "不再出現的項目被移除")
    check([row["source_ref"] for row in rows()] == ["card-8:staff"], "只剩還在清單裡的項目")

    iam.close_db_pool()
    teardown_iam_test_schema(database_url)


def test_client_systems():
    """系統控管板（管理部 TODO）用 /api/client-systems 取得「中央 IAM 登記的所有系統」：包含中央 IAM 自己；名稱與標籤跟 /portal
    同一份來源；維護模式一起帶；只有名單內的系統（SYSTEM_DIRECTORY_CLIENTS）問得到，其他系統與錯誤的密鑰都被擋下；
    回傳內容沒有任何密鑰、網址或人員資料。"""
    database_url = setup_iam_test_schema()
    os.environ["DATABASE_URL"] = database_url
    sys.path.insert(0, str(IAM_DIR))
    import app as iam
    import admin_cli
    import iam.db as iam_db_module
    from iam.maintenance import set_maintenance_mode

    iam.close_db_pool()
    iam_db_module.DB_SCHEMA = TEST_SCHEMA
    os.environ["DATABASE_URL"] = database_url
    iam_db_module.init_db()

    admin_cli.create_client("todo", "管理部 TODO", "test-todo-secret", ["http://127.0.0.1:8009/auth/callback"])
    admin_cli.create_client("meeting-system", "Meeting", "test-client-secret", ["http://127.0.0.1:8001/auth/callback"])
    admin_cli.create_client("brand-new", "新登記的系統", "brand-new-secret", ["http://127.0.0.1:9999/auth/callback"])
    set_maintenance_mode("meeting-system", True)
    http = TestClient(iam.app)

    def ask(client_id, secret):
        return http.post("/api/client-systems", data={"client_id": client_id, "client_secret": secret})

    ok = ask("todo", "test-todo-secret")
    check(ok.status_code == 200, "管理部 TODO 可以取得系統清單")
    systems = {item["client_id"]: item for item in ok.json()["systems"]}
    check({"central-iam", "todo", "meeting-system", "brand-new"} <= set(systems), "清單包含中央 IAM 自己與所有登記的系統")
    check(systems["central-iam"]["name"].startswith("中央 IAM") and systems["todo"]["name"] == "管理部 TODO", "名稱跟 /portal 同一份來源")
    check(systems["todo"]["tags"] == ["全公司", "管理部"] and systems["brand-new"]["tags"] == [], "標籤同一份來源；沒有登記標籤的系統是空的")
    check(systems["meeting-system"]["maintenance_mode"] is True and systems["todo"]["maintenance_mode"] is False, "維護模式一起帶")
    check(systems["brand-new"]["name"] == "新登記的系統", "還沒有顯示名稱的新系統用登記時的名稱")
    check(len([item for item in ok.json()["systems"] if item["client_id"] == "central-iam"]) == 1, "中央 IAM 只出現一次")
    raw = ok.text
    check("client_secret" not in raw and "redirect" not in raw and "http://" not in raw, "回傳內容沒有任何密鑰或網址")
    check(ask("todo", "wrong").status_code == 401, "錯誤的密鑰被擋下")
    check(ask("nobody", "x").status_code == 401, "不存在的系統被擋下")
    check(ask("meeting-system", "test-client-secret").status_code == 403, "不在名單內的系統即使密鑰正確也問不到系統清單")

    iam.close_db_pool()
    teardown_iam_test_schema(database_url)


if __name__ == "__main__":
    test_iam_flow()
    test_user_assertion_issue_and_verify()
    test_admin_only_client()
    test_compute_center_client()
    test_mk_dashboard_client()
    test_token_tracker_client()
    test_assistant_client()
    test_todo_client()
    test_calendar_external_sync()
    test_client_systems()
    from test_portal_schedule import test_portal_schedule  # 系統總覽的「行程總覽」與「今日事項」（獨立檔案，見該檔開頭）

    test_portal_schedule()
    from test_portal_live import test_portal_live, test_portal_live_script  # 首頁開著不動時的自動更新（獨立檔案，見該檔開頭）

    test_portal_live()
    test_portal_live_script()
    from test_notification_links import test_notification_links  # 行事曆到期通知連回來源系統（獨立檔案，見該檔開頭）

    test_notification_links()
    test_role_summary()
    test_employee_email()
    test_department_tree()
    test_queue_registration()
    test_meeting_role_gate()
    test_meeting_glass_pages()
    test_meeting_results_reading_layout()
    test_meeting_theme_sync()
    test_meeting_concurrency()
    test_meeting_same_user_queue()
    test_meeting_cancel_front_keeps_queue()
    test_meeting_interrupted_display()
    test_meeting_gateway_v2_llm()
    test_transcription_progress_reporting()
    test_knowledge_retrieval()
    test_build_knowledge_context_remote_query_path()
    test_actor_context_threading()
    test_knowledge_retrieval_samples_head_middle_tail()
    test_filter_out_existing_knowledge()
    test_detect_similar_candidates()
    test_knowledge_candidates_embedding_down()
    test_candidate_admin_pages_show_duplicate_warning()
    test_knowledge_aliases_and_mishearing_candidates()
    test_stale_embedding_recompute()
    test_structured_knowledge_concurrent_writes()
    test_rag_mirror_push()
    test_rag_shadow_query_client()
    test_iam_assertion_client()
    test_rag_knowledge_write_api()
    test_docx_template_export()
    test_docx_template_export_from_minutes()
    test_download_file_names()
    test_kb_reminder_section()
    test_final_minutes_routes()
    test_meeting_minutes_template_download()
    test_meeting_location_and_chair_fields()
    print("\n所有 IAM 與角色隔離測試均通過。")
