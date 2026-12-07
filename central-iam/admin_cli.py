import argparse
import hashlib
import json
import os
import uuid

from iam.config import ISSUER, PASSWORD_RESET_LINK_TTL_SECONDS
from iam.db import db, init_db
from iam.email_utils import email_error, normalize_email
from iam.security import hash_password, utc_now
from routes.admin_users import issue_password_reset_token


def create_client(client_id, name, secret, redirect_uris):
    with db() as conn:
        conn.execute(
            """
            INSERT INTO clients(client_id,client_secret_hash,name,redirect_uris,created_at)
            VALUES(?,?,?,?,?)
            ON CONFLICT(client_id) DO UPDATE SET
                client_secret_hash=excluded.client_secret_hash,
                name=excluded.name,
                redirect_uris=excluded.redirect_uris
            """,
            (
                client_id,
                hashlib.sha256(secret.encode()).hexdigest(),
                name,
                json.dumps(redirect_uris),
                utc_now(),
            ),
        )


def create_user(username, display_name, password, active=True):
    with db() as conn:
        current = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
        user_id = current["id"] if current else str(uuid.uuid4())
        conn.execute(
            """
            INSERT INTO users(id,username,display_name,legal_name,password_hash,active,created_at)
            VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(username) DO UPDATE SET
                display_name=excluded.display_name,
                password_hash=excluded.password_hash,
                active=excluded.active
            """,
            (user_id, username, display_name, display_name, hash_password(password), int(active), utc_now()),
        )
    return user_id


def set_user_email(username, email):
    """工程師用：直接設定（或用空字串清除）某個帳號的公司信箱。一般情況請
    用中央平台的《更新員工檔案》；此命令只作為緊急資料修復用。"""
    normalized = normalize_email(email)
    if normalized and email_error(normalized):
        raise SystemExit(f"信箱不合格：{email_error(normalized)}")
    with db() as conn:
        user = conn.execute("SELECT id FROM users WHERE username=? AND deleted_at IS NULL", (username,)).fetchone()
        if not user:
            raise SystemExit(f"找不到使用者：{username}")
        if normalized:
            owner = conn.execute(
                "SELECT username FROM users WHERE email=? AND deleted_at IS NULL AND id<>?", (normalized, user["id"])
            ).fetchone()
            if owner:
                raise SystemExit(f"這個信箱已登記給其他帳號：{owner['username']}")
        conn.execute(
            "UPDATE users SET email=?, email_updated_at=?, email_updated_source='admin_edit' WHERE id=?",
            (normalized or None, utc_now(), user["id"]),
        )


def grant(username, client_id, role):
    with db() as conn:
        user = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
        if not user:
            raise SystemExit(f"找不到使用者：{username}")
        conn.execute(
            "INSERT INTO user_roles(user_id,client_id,role) VALUES(?,?,?) "
            "ON CONFLICT (user_id, client_id, role) DO NOTHING",
            (user["id"], client_id, role),
        )
    print(f"已新增 {username} 的 {client_id}:{role} 權限。")


def revoke(username, client_id, role):
    # 跟 app.py 的 admin_remove_role() 一樣，移除權限後順便把這個帳號目前
    # 的登入狀態清掉，讓異動立刻生效，不用等原本的 Session 自然過期。
    # iam:super_admin 這個最高權限只能透過這裡（或 grant()）異動，網頁上
    # 的《指派權限》頁面刻意擋掉了這兩個動作，避免管理者手滑。
    with db() as conn:
        user = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
        if not user:
            raise SystemExit(f"找不到使用者：{username}")
        conn.execute(
            "DELETE FROM user_roles WHERE user_id=? AND client_id=? AND role=?",
            (user["id"], client_id, role),
        )
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
    print(f"已移除 {username} 的 {client_id}:{role} 權限，並清除其現有登入狀態。")


def bootstrap_demo():
    # 部署到別台主機時用這兩個環境變數指到正確的網址，不用改程式碼；
    # 沒設就沿用本機開發預設值。
    meeting_redirect_uri = os.getenv(
        "IAM_BOOTSTRAP_MEETING_REDIRECT_URI", "http://127.0.0.1:8001/auth/callback"
    )
    pii_redirect_uri = os.getenv(
        "IAM_BOOTSTRAP_PII_REDIRECT_URI",
        "http://127.0.0.1:8002/api/auth/sso/callback",
    )
    meeting_secret = "meeting-client-dev-secret"
    create_client(
        "meeting-system",
        "AI 會議智慧整理",
        meeting_secret,
        [meeting_redirect_uri],
    )
    pii_secret = "pii-client-dev-secret"
    create_client(
        "pii-system",
        "PII 個資去識別化平台",
        pii_secret,
        [pii_redirect_uri],
    )
    create_user("meeting_user", "會議系統一般使用者", "UserDemo!2026")
    create_user("meeting_admin", "會議系統管理者", "AdminDemo!2026")
    grant("meeting_user", "meeting-system", "meeting:user")
    grant("meeting_admin", "meeting-system", "meeting:user")
    grant("meeting_admin", "meeting-system", "meeting:admin")
    grant("meeting_user", "pii-system", "pii:user")
    grant("meeting_admin", "pii-system", "pii:user")
    grant("meeting_admin", "pii-system", "pii:admin")
    grant("meeting_admin", "central-iam", "iam:super_admin")
    print("已建立 meeting-system、pii-system Client 與兩組測試帳號。")
    print(f"Meeting client secret: {meeting_secret}")
    print(f"PII client secret: {pii_secret}")
    print("meeting_admin 同時取得中央平台 iam:super_admin，可進入 /admin 帳號管理。")


def sync_redirect_uris():
    # 目前已知的部署環境（Mac 本機開發、公司桌機內網 IP、公司桌機主機名稱
    # app-server），與其每次切換環境就要手動改 .env 再重新註冊一次
    # redirect_uri，不如直接讓 meeting-system、pii-system 這兩個
    # client 同時合法擁有每個環境的 redirect_uri——app.py 的 /authorize
    # 本來就是用「在不在清單裡」做檢查（redirect_uris 存的是 JSON 陣列），
    # 所以同時註冊多筆完全合法。只更新 redirect_uris 欄位，不動
    # client_secret_hash/name，避免誤改密鑰。
    # 已知環境用逗號分隔存在 IAM_KNOWN_ORIGINS，之後多一個部署環境（例如
    # 換一台新機器）只要在這裡加一個來源、重新跑這個指令，不用改程式碼。
    known_origins = [
        origin.strip()
        for origin in os.getenv(
            "IAM_KNOWN_ORIGINS", "http://127.0.0.1,http://localhost,http://192.0.2.10,http://app-server"
        ).split(",")
        if origin.strip()
    ]
    # Port 不再寫死 8001/8002：裝了 deploy/nginx/ 反向代理的部署環境，對外
    # port 會改成 8444/8445，透過 compose.yaml 傳進來的
    # PLATFORM_MEETING_PUBLIC_PORT／PLATFORM_PII_PUBLIC_PORT 這兩個變數
    # （跟各系統自己組公開網址用的是同一組變數，維持整個平台只有一個地方
    # 需要改）。本機直接測試沒有這兩個變數時，維持原本的 8001/8002。
    meeting_port = os.getenv("PLATFORM_MEETING_PUBLIC_PORT", "8001")
    pii_port = os.getenv("PLATFORM_PII_PUBLIC_PORT", "8002")
    crm_port = os.getenv("PLATFORM_CRM_PUBLIC_PORT", "5173")
    edutrack_port = os.getenv("PLATFORM_EDUTRACK_PUBLIC_PORT", "8003")
    request_portal_port = os.getenv("PLATFORM_REQUEST_PORTAL_PUBLIC_PORT", "8004")
    rag_system_port = os.getenv("PLATFORM_RAG_SYSTEM_PUBLIC_PORT", "8005")
    db_overview_port = os.getenv("PLATFORM_DB_OVERVIEW_PUBLIC_PORT", "8007")
    compute_center_port = os.getenv("PLATFORM_COMPUTE_CENTER_PUBLIC_PORT", "8090")
    mk_dashboard_port = os.getenv("PLATFORM_MK_DASHBOARD_PUBLIC_PORT", "8008")
    todo_port = os.getenv("PLATFORM_TODO_PUBLIC_PORT", "8009")
    token_tracker_port = os.getenv("PLATFORM_TOKEN_TRACKER_PUBLIC_PORT", "8010")
    assistant_port = os.getenv("PLATFORM_ASSISTANT_PUBLIC_PORT", "8011")
    targets = {
        "meeting-system": "{origin}:" + meeting_port + "/auth/callback",
        "pii-system": "{origin}:" + pii_port + "/api/auth/sso/callback",
        "crm": "{origin}:" + crm_port + "/api/v1/auth/sso/callback",
        "edutrack": "{origin}:" + edutrack_port + "/auth/callback",
        "internal-request-portal": "{origin}:" + request_portal_port + "/auth/callback",
        "rag-system": "{origin}:" + rag_system_port + "/auth/callback",
        "db-overview": "{origin}:" + db_overview_port + "/auth/callback",
        "compute-center": "{origin}:" + compute_center_port + "/auth/callback",
        "mk-dashboard": "{origin}:" + mk_dashboard_port + "/auth/callback",
        "todo": "{origin}:" + todo_port + "/auth/callback",
        "token-tracker": "{origin}:" + token_tracker_port + "/auth/callback",
        "assistant": "{origin}:" + assistant_port + "/auth/callback",
    }
    with db() as conn:
        for client_id, path_template in targets.items():
            existing = conn.execute(
                "SELECT redirect_uris FROM clients WHERE client_id=?", (client_id,)
            ).fetchone()
            if not existing:
                print(f"找不到 client：{client_id}，略過（請先跑 bootstrap-demo 或 create-client）。")
                continue
            redirect_uris = [path_template.format(origin=origin) for origin in known_origins]
            conn.execute(
                "UPDATE clients SET redirect_uris=? WHERE client_id=?",
                (json.dumps(redirect_uris), client_id),
            )
            print(f"{client_id} redirect_uris 已更新為：{redirect_uris}")


def register_crm():
    """Register CRM without exposing its secret in shell history/process args."""
    secret = os.getenv("CRM_IAM_CLIENT_SECRET", "").strip()
    if not secret:
        raise SystemExit("請先在根目錄 .env 設定 CRM_IAM_CLIENT_SECRET。")
    known_origins = [
        origin.strip()
        for origin in os.getenv(
            "IAM_KNOWN_ORIGINS", "http://127.0.0.1,http://localhost,http://192.0.2.10,http://app-server"
        ).split(",")
        if origin.strip()
    ]
    crm_port = os.getenv("PLATFORM_CRM_PUBLIC_PORT", "5173")
    redirect_uris = [
        f"{origin}:{crm_port}/api/v1/auth/sso/callback" for origin in known_origins
    ]
    create_client("crm", "CRM", secret, redirect_uris)
    print(f"crm 已註冊，redirect_uris：{redirect_uris}")


def register_edutrack():
    """Register EduTrack without exposing its secret in shell history/process args."""
    secret = os.getenv("EDUTRACK_IAM_CLIENT_SECRET", "").strip()
    if not secret:
        raise SystemExit("請先在根目錄 .env 設定 EDUTRACK_IAM_CLIENT_SECRET。")
    known_origins = [
        origin.strip()
        for origin in os.getenv(
            "IAM_KNOWN_ORIGINS", "http://127.0.0.1,http://localhost,http://192.0.2.10,http://app-server"
        ).split(",")
        if origin.strip()
    ]
    edutrack_port = os.getenv("PLATFORM_EDUTRACK_PUBLIC_PORT", "8003")
    redirect_uris = [
        f"{origin}:{edutrack_port}/auth/callback" for origin in known_origins
    ]
    create_client("edutrack", "EduTrack 教育訓練時數管理系統", secret, redirect_uris)
    print(f"edutrack 已註冊，redirect_uris：{redirect_uris}")


def register_rag_system():
    """Register rag-system without exposing its secret in shell history/process args."""
    secret = os.getenv("RAG_SYSTEM_IAM_CLIENT_SECRET", "").strip()
    if not secret:
        raise SystemExit("請先在根目錄 .env 設定 RAG_SYSTEM_IAM_CLIENT_SECRET。")
    known_origins = [
        origin.strip()
        for origin in os.getenv(
            "IAM_KNOWN_ORIGINS", "http://127.0.0.1,http://localhost,http://192.0.2.10,http://app-server"
        ).split(",")
        if origin.strip()
    ]
    rag_system_port = os.getenv("PLATFORM_RAG_SYSTEM_PUBLIC_PORT", "8005")
    redirect_uris = [
        f"{origin}:{rag_system_port}/auth/callback" for origin in known_origins
    ]
    create_client("rag-system", "RAG 知識檢索子系統", secret, redirect_uris)
    print(f"rag-system 已註冊，redirect_uris：{redirect_uris}")


def register_db_overview():
    """Register db-overview without exposing its secret in shell history/process args.

    資料庫總覽沒有自己的角色可以授予（不需要 grant）：只有中央平台管理者
    （iam:admin／iam:super_admin）進得去，見 iam/session.py 的 user_has_client_access()。"""
    secret = os.getenv("DB_OVERVIEW_IAM_CLIENT_SECRET", "").strip()
    if not secret:
        raise SystemExit("請先在根目錄 .env 設定 DB_OVERVIEW_IAM_CLIENT_SECRET。")
    known_origins = [
        origin.strip()
        for origin in os.getenv(
            "IAM_KNOWN_ORIGINS", "http://127.0.0.1,http://localhost,http://192.0.2.10,http://app-server"
        ).split(",")
        if origin.strip()
    ]
    db_overview_port = os.getenv("PLATFORM_DB_OVERVIEW_PUBLIC_PORT", "8007")
    redirect_uris = [f"{origin}:{db_overview_port}/auth/callback" for origin in known_origins]
    create_client("db-overview", "資料庫總覽", secret, redirect_uris)
    print(f"db-overview 已註冊，redirect_uris：{redirect_uris}")


def register_compute_center():
    """Register compute-center without exposing its secret in shell history/process args.

    運算中心只有一個角色 compute:admin，要在中央平台「帳號管理」逐一授權給需要的管理者
    （或用 grant <帳號> compute-center compute:admin）；帳號存在不代表自動有權限。"""
    secret = os.getenv("COMPUTE_CENTER_IAM_CLIENT_SECRET", "").strip()
    if not secret:
        raise SystemExit("請先在根目錄 .env 設定 COMPUTE_CENTER_IAM_CLIENT_SECRET。")
    known_origins = [
        origin.strip()
        for origin in os.getenv(
            "IAM_KNOWN_ORIGINS", "http://127.0.0.1,http://localhost,http://192.0.2.10,http://app-server"
        ).split(",")
        if origin.strip()
    ]
    compute_center_port = os.getenv("PLATFORM_COMPUTE_CENTER_PUBLIC_PORT", "8090")
    redirect_uris = [f"{origin}:{compute_center_port}/auth/callback" for origin in known_origins]
    create_client("compute-center", "運算中心", secret, redirect_uris)
    print(f"compute-center 已註冊，redirect_uris：{redirect_uris}")


def register_request_portal():
    """Register the request portal without exposing its secret in process arguments."""
    secret = os.getenv("REQUEST_PORTAL_IAM_CLIENT_SECRET", "").strip()
    if not secret:
        raise SystemExit("請先在根目錄 .env 設定 REQUEST_PORTAL_IAM_CLIENT_SECRET。")
    known_origins = [
        origin.strip()
        for origin in os.getenv(
            "IAM_KNOWN_ORIGINS", "http://127.0.0.1,http://localhost,http://192.0.2.10,http://app-server"
        ).split(",")
        if origin.strip()
    ]
    port = os.getenv("PLATFORM_REQUEST_PORTAL_PUBLIC_PORT", "8004")
    redirect_uris = [f"{origin}:{port}/auth/callback" for origin in known_origins]
    create_client("internal-request-portal", "需求提報系統", secret, redirect_uris)
    print(f"internal-request-portal 已註冊，redirect_uris：{redirect_uris}")


def register_mk_dashboard():
    """Register mk-dashboard without exposing its secret in shell history/process args.

    MK_Dashboard（行銷課專案進度）有兩個角色，要在中央平台「帳號管理」逐一授權：
    MK_Dashboard:user（一般成員）與 MK_Dashboard:admin（主管）。"""
    secret = os.getenv("MK_DASHBOARD_IAM_CLIENT_SECRET", "").strip()
    if not secret:
        raise SystemExit("請先在根目錄 .env 設定 MK_DASHBOARD_IAM_CLIENT_SECRET。")
    known_origins = [
        origin.strip()
        for origin in os.getenv(
            "IAM_KNOWN_ORIGINS", "http://127.0.0.1,http://localhost,http://192.0.2.10,http://app-server"
        ).split(",")
        if origin.strip()
    ]
    mk_dashboard_port = os.getenv("PLATFORM_MK_DASHBOARD_PUBLIC_PORT", "8008")
    redirect_uris = [f"{origin}:{mk_dashboard_port}/auth/callback" for origin in known_origins]
    create_client("mk-dashboard", "行銷課專案管理平台", secret, redirect_uris)
    print(f"mk-dashboard 已註冊，redirect_uris：{redirect_uris}")


def register_token_tracker():
    """Register token-tracker（額度監控）without exposing its secret in shell history/process args.

    額度監控有兩個角色，要在中央平台「帳號管理」逐一授權：quota:user（連結自己的帳號、看自己的額度）
    與 quota:admin（看全公司總覽、停用連結、稽核紀錄）。批次匯入帳號不會自動核發。"""
    secret = os.getenv("TOKEN_TRACKER_IAM_CLIENT_SECRET", "").strip()
    if not secret:
        raise SystemExit("請先在根目錄 .env 設定 TOKEN_TRACKER_IAM_CLIENT_SECRET。")
    known_origins = [
        origin.strip()
        for origin in os.getenv(
            "IAM_KNOWN_ORIGINS", "http://127.0.0.1,http://localhost,http://192.0.2.10,http://app-server"
        ).split(",")
        if origin.strip()
    ]
    token_tracker_port = os.getenv("PLATFORM_TOKEN_TRACKER_PUBLIC_PORT", "8010")
    redirect_uris = [f"{origin}:{token_tracker_port}/auth/callback" for origin in known_origins]
    create_client("token-tracker", "額度監控", secret, redirect_uris)
    print(f"token-tracker 已註冊，redirect_uris：{redirect_uris}")


def register_assistant():
    """Register assistant（工具間助理）without exposing its secret in shell history/process args.

    助理有兩個角色：assistant:user（使用首頁的助理提問）與 assistant:admin（開關、上限、統計）。批次匯入帳號會自動核發
    assistant:user（目標是全公司）；企劃書 V1-S5 驗收期間，上線前先不要對全公司發放，只授權給開發與管理者。"""
    secret = os.getenv("ASSISTANT_IAM_CLIENT_SECRET", "").strip()
    if not secret:
        raise SystemExit("請先在根目錄 .env 設定 ASSISTANT_IAM_CLIENT_SECRET。")
    known_origins = [
        origin.strip()
        for origin in os.getenv(
            "IAM_KNOWN_ORIGINS", "http://127.0.0.1,http://localhost,http://192.0.2.10,http://app-server"
        ).split(",")
        if origin.strip()
    ]
    assistant_port = os.getenv("PLATFORM_ASSISTANT_PUBLIC_PORT", "8011")
    redirect_uris = [f"{origin}:{assistant_port}/auth/callback" for origin in known_origins]
    create_client("assistant", "工具間助理", secret, redirect_uris)
    print(f"assistant 已註冊，redirect_uris：{redirect_uris}")


def register_todo():
    """Register todo (管理部 TODO) without exposing its secret in shell history/process args.

    管理部 TODO 有兩個角色，要在中央平台「帳號管理」授權：TODO:user（只能看，批次匯入的帳號會自動核發）
    與 TODO:admin（管理部，可以新增與修改）。"""
    secret = os.getenv("TODO_IAM_CLIENT_SECRET", "").strip()
    if not secret:
        raise SystemExit("請先在根目錄 .env 設定 TODO_IAM_CLIENT_SECRET。")
    known_origins = [
        origin.strip()
        for origin in os.getenv(
            "IAM_KNOWN_ORIGINS", "http://127.0.0.1,http://localhost,http://192.0.2.10,http://app-server"
        ).split(",")
        if origin.strip()
    ]
    todo_port = os.getenv("PLATFORM_TODO_PUBLIC_PORT", "8009")
    redirect_uris = [f"{origin}:{todo_port}/auth/callback" for origin in known_origins]
    create_client("todo", "管理部 TODO", secret, redirect_uris)
    print(f"todo 已註冊，redirect_uris：{redirect_uris}")


def main():
    parser = argparse.ArgumentParser(description="中央 IAM 管理 CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("bootstrap-demo")
    sub.add_parser("sync-redirect-uris")
    sub.add_parser("register-crm")
    sub.add_parser("register-edutrack")
    sub.add_parser("register-request-portal")
    sub.add_parser("register-rag-system")
    sub.add_parser("register-db-overview")
    sub.add_parser("register-compute-center")
    sub.add_parser("register-mk-dashboard")
    sub.add_parser("register-todo")
    sub.add_parser("register-token-tracker")
    sub.add_parser("register-assistant")
    client = sub.add_parser("create-client")
    client.add_argument("client_id")
    client.add_argument("name")
    client.add_argument("secret")
    client.add_argument("redirect_uri", nargs="+")
    user = sub.add_parser("create-user")
    user.add_argument("username")
    user.add_argument("display_name")
    user.add_argument("password")
    role = sub.add_parser("grant")
    role.add_argument("username")
    role.add_argument("client_id")
    role.add_argument("role")
    revoke_role = sub.add_parser("revoke")
    revoke_role.add_argument("username")
    revoke_role.add_argument("client_id")
    revoke_role.add_argument("role")
    reset = sub.add_parser("create-reset-link")
    reset.add_argument("username")
    reset.add_argument("--minutes", type=int, default=PASSWORD_RESET_LINK_TTL_SECONDS // 60)
    user_email = sub.add_parser("set-user-email", help="設定帳號的公司信箱（空字串代表清除）")
    user_email.add_argument("username")
    user_email.add_argument("email")
    args = parser.parse_args()
    init_db()
    if args.command == "bootstrap-demo":
        bootstrap_demo()
    elif args.command == "sync-redirect-uris":
        sync_redirect_uris()
    elif args.command == "register-crm":
        register_crm()
    elif args.command == "register-edutrack":
        register_edutrack()
    elif args.command == "register-request-portal":
        register_request_portal()
    elif args.command == "register-rag-system":
        register_rag_system()
    elif args.command == "register-db-overview":
        register_db_overview()
    elif args.command == "register-compute-center":
        register_compute_center()
    elif args.command == "register-mk-dashboard":
        register_mk_dashboard()
    elif args.command == "register-todo":
        register_todo()
    elif args.command == "register-token-tracker":
        register_token_tracker()
    elif args.command == "register-assistant":
        register_assistant()
    elif args.command == "create-client":
        create_client(args.client_id, args.name, args.secret, args.redirect_uri)
    elif args.command == "create-user":
        create_user(args.username, args.display_name, args.password)
    elif args.command == "grant":
        grant(args.username, args.client_id, args.role)
    elif args.command == "revoke":
        revoke(args.username, args.client_id, args.role)
    elif args.command == "create-reset-link":
        minutes = max(1, min(args.minutes, 60))
        token = issue_password_reset_token(args.username, minutes * 60)
        print(f"一次性密碼重設連結（{minutes} 分鐘內有效）：")
        print(f"{ISSUER}/reset-password?token={token}")
    elif args.command == "set-user-email":
        set_user_email(args.username, args.email)
        print(f"{args.username} 的信箱已{'更新' if args.email.strip() else '清除'}。")


if __name__ == "__main__":
    main()
