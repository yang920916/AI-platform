import os
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://central_iam_svc@127.0.0.1:5432/platform")
# 測試會把這個換成獨立的 iam_test schema，避免污染開發用的 iam schema。
DB_SCHEMA = os.getenv("IAM_DB_SCHEMA", "iam")
DB_CONNECT_MAX_ATTEMPTS = max(1, int(os.getenv("DB_CONNECT_MAX_ATTEMPTS", "10")))
DB_CONNECT_RETRY_SECONDS = max(0.1, float(os.getenv("DB_CONNECT_RETRY_SECONDS", "1")))
AVATAR_DIR = Path(os.getenv("IAM_AVATAR_DIR", BASE_DIR / "data" / "avatars"))
CALENDAR_ATTACHMENT_DIR = Path(
    os.getenv("IAM_CALENDAR_ATTACHMENT_DIR", BASE_DIR / "data" / "calendar_attachments")
)
STATIC_DIR = BASE_DIR / "static"
ISSUER = os.getenv("IAM_ISSUER", "http://127.0.0.1:8000").rstrip("/")
SIGNING_SECRET = os.getenv("IAM_SIGNING_SECRET", "dev-only-change-this-signing-secret")
SESSION_TTL = int(os.getenv("IAM_SESSION_TTL_SECONDS", "28800"))
# 跟 SESSION_TTL（登入起算的固定到期時間）分開判斷：session 閒置超過這個秒數
# 沒有任何請求驗證過，就視為逾時，即使還沒到 SESSION_TTL 的絕對到期時間。
SESSION_IDLE_TIMEOUT = int(os.getenv("IAM_SESSION_IDLE_TIMEOUT_SECONDS", "3600"))
# 同一帳號只允許一個裝置同時登入：開啟時，每次登入成功都會先把這個帳號
# 原本在其他裝置上的 session 全部清掉，逼對方裝置下次操作時被導回登入
# 頁，達到「後登入的裝置頂替掉前一個」的效果。預設開啟；要恢復允許多裝置
# 同時登入，把 IAM_SINGLE_DEVICE_LOGIN 設成 false 再重啟即可。
SINGLE_DEVICE_LOGIN = os.getenv("IAM_SINGLE_DEVICE_LOGIN", "true").lower() == "true"
TOKEN_TTL = int(os.getenv("IAM_TOKEN_TTL_SECONDS", "600"))
COOKIE_SECURE = os.getenv("IAM_COOKIE_SECURE", "false").lower() == "true"
# 下游系統的公開網址不再寫死成單一固定值：port 是固定的（依部署設定），但
# 主機名稱那段要看使用者「這次」是打哪個網址進來，用同一個網址組出來，這樣
# 不管是用 app-server 還是用 IP 連進中央系統，點「開啟系統」都會停留在同一個
# 網址、不會被硬轉去另一個，Session Cookie 才不會對不上而被登出。
MEETING_PUBLIC_PORT = os.getenv("PLATFORM_MEETING_PUBLIC_PORT", "8001")
PII_PUBLIC_PORT = os.getenv("PLATFORM_PII_PUBLIC_PORT", "8002")
CRM_PUBLIC_PORT = os.getenv("PLATFORM_CRM_PUBLIC_PORT", "5173")
EDUTRACK_PUBLIC_PORT = os.getenv("PLATFORM_EDUTRACK_PUBLIC_PORT", "8003")
REQUEST_PORTAL_PUBLIC_PORT = os.getenv("PLATFORM_REQUEST_PORTAL_PUBLIC_PORT", "8004")
RAG_SYSTEM_PUBLIC_PORT = os.getenv("PLATFORM_RAG_SYSTEM_PUBLIC_PORT", "8005")
DB_OVERVIEW_PUBLIC_PORT = os.getenv("PLATFORM_DB_OVERVIEW_PUBLIC_PORT", "8007")
COMPUTE_CENTER_PUBLIC_PORT = os.getenv("PLATFORM_COMPUTE_CENTER_PUBLIC_PORT", "8090")
MK_DASHBOARD_PUBLIC_PORT = os.getenv("PLATFORM_MK_DASHBOARD_PUBLIC_PORT", "8008")
TOKEN_TRACKER_PUBLIC_PORT = os.getenv("PLATFORM_TOKEN_TRACKER_PUBLIC_PORT", "8010")
TODO_PUBLIC_PORT = os.getenv("PLATFORM_TODO_PUBLIC_PORT", "8009")
ASSISTANT_PUBLIC_PORT = os.getenv("PLATFORM_ASSISTANT_PUBLIC_PORT", "8011")


# /portal 歡迎卡片要顯示「這個使用者自己在會議系統裡的工作進度」，central-iam
# 得主動打一支伺服器對伺服器的內部 API 去問——這是 central-iam 第一次真的
# 對外發 HTTP request（先前都是產生連結讓瀏覽器自己跳轉），不是走 OAuth，
# 是走 Docker 內部網路（服務名稱可以互相解析）+ 一組兩邊都要設成一樣值的
# 共用密鑰。MEETING_INTERNAL_URL 沒設定就代表這個環境沒有部署會議系統，
# 或還沒接這個功能，直接跳過查詢，不是錯誤。
MEETING_INTERNAL_URL = os.getenv("MEETING_INTERNAL_URL", "").rstrip("/")
MEETING_INTERNAL_API_KEY = os.getenv("MEETING_INTERNAL_API_KEY", "").strip()
MEETING_STATUS_REQUEST_TIMEOUT_SECONDS = 3

# 插隊交換 priority 生效時，central-iam 要通知案件所屬系統「已經送出去的
# Gateway 請求」也套用新 priority——同一組 X-Internal-Api-Key 共用密鑰
# 模式，PII_INTERNAL_URL 沒設定就代表這個環境沒有部署去識別化系統，或
# 還沒接這個功能，直接跳過通知（插隊本身仍會在 queue.cases 生效，只是
# 「已經送出去的那幾個請求」可能來不及套用新順序）。
PII_INTERNAL_URL = os.getenv("PII_INTERNAL_URL", "").rstrip("/")
PII_INTERNAL_API_KEY = os.getenv("PII_INTERNAL_API_KEY", "").strip()
QUEUE_PRIORITY_SYNC_TIMEOUT_SECONDS = 5


# meeting-system／pii-system／WebUI 都會打同一台 Gateway 跑 LLM／STT，
# 人多的時候誰先誰後只看 TCP 先到誰——Gateway 本身雖然有 V2 priority 佇列，
# 但沒有人在幫三邊算出一致的 priority。這裡central-iam 當成三邊共用的序號
# 發放者：每個系統開始一個新案件時打這支內部 API 換一個今天的序號當
# priority，同一案件後續所有 Gateway 呼叫都帶著同一個 priority。
#
# 認證方式：直接沿用 iam.clients 既有的 OAuth client_id／client_secret
# （跟 /oauth/token、/api/session-marker 同一套 get_client()／
# client_secret_hash 驗證），不是另外發一把共用密鑰——用共用密鑰時呼叫端
# 在 body 裡自報 system 是哪個系統完全沒有跟認證憑證綁定，任何一個持有
# 密鑰的呼叫端理論上都能謊報自己是別的系統；改用 client_secret 驗證後，
# case 的身分就是密鑰驗證過的 client_id，不是自報欄位。往後新增系統
# （例如 webui）只需要用 admin_cli 註冊一個新 client，不需要改這裡的程式碼。
#
# 跟 DB_SCHEMA／IAM_DB_SCHEMA 同一個理由可設定：測試時可以指到一個獨立的
# 丟棄式 schema（例如 queue_test），不會碰到真正的 queue schema。db() 把
# 連線的 search_path 釘在 DB_SCHEMA（iam），所以底下查詢一律要完整寫
# "{schema}.table"，不能依賴 search_path 解析。
QUEUE_DB_SCHEMA = os.getenv("QUEUE_DB_SCHEMA", "queue")
# 選填：Gateway 提供只回傳 queued/running/total 的專用摘要端點，
# central-iam 用獨立的 queue:read 服務金鑰查詢。這把金鑰不能呼叫
# LLM、不能看任務內容，也不能取消／插隊；一般使用者瀏覽器也永遠
# 不會拿到這把金鑰。
GATEWAY_QUEUE_URL = os.getenv("GATEWAY_QUEUE_URL", "").rstrip("/")
GATEWAY_QUEUE_READ_API_KEY = os.getenv("GATEWAY_QUEUE_READ_API_KEY", "").strip()
GATEWAY_STATUS_REQUEST_TIMEOUT_SECONDS = 3


PASSWORD_MIN_LENGTH = max(4, int(os.getenv("IAM_PASSWORD_MIN_LENGTH", "6")))
LOGIN_LOCKOUT_MAX_ATTEMPTS = max(1, int(os.getenv("IAM_LOGIN_LOCKOUT_MAX_ATTEMPTS", "5")))
LOGIN_LOCKOUT_WINDOW_SECONDS = max(1, int(os.getenv("IAM_LOGIN_LOCKOUT_WINDOW_SECONDS", "900")))
# 使用者提出忘記密碼申請後，這筆申請能讓管理者核發重設連結的有效期限——
# 逾期未處理就當作沒有申請過，管理者的核發按鈕不會再對這個帳號顯示，避免
# 一筆很久以前的申請被無限期拿來當作核發理由。
PASSWORD_RESET_REQUEST_TTL_SECONDS = max(60, int(os.getenv("IAM_PASSWORD_RESET_REQUEST_TTL_SECONDS", "172800")))

# 重設連結本身的有效時間：管理者核准後寄到員工信箱，員工需要時間收信，
# 預設 30 分鐘（改成命令列核發時，--minutes 仍可指定，上限 60 分鐘）。
PASSWORD_RESET_LINK_TTL_SECONDS = min(3600, max(60, int(os.getenv("IAM_PASSWORD_RESET_LINK_TTL_SECONDS", "1800"))))
# 同一帳號即使從不同來源送出，一小時內也只接受有限次申請，避免有人透過
# 多個來源反覆灌同一位員工的待核准項目。這個限制與來源 IP 限制分開計算。
PASSWORD_RESET_REQUESTS_PER_ACCOUNT_PER_HOUR = max(
    1, int(os.getenv("IAM_PASSWORD_RESET_REQUESTS_PER_ACCOUNT_PER_HOUR", "5"))
)
# 同一個來源 IP 一小時內最多能送出幾次「忘記密碼」申請；超過的申請畫面
# 一樣顯示同一則訊息，但不會留下待核准紀錄，避免待處理清單被灌爆。
PASSWORD_RESET_REQUESTS_PER_IP_PER_HOUR = max(1, int(os.getenv("IAM_PASSWORD_RESET_REQUESTS_PER_IP_PER_HOUR", "20")))

# ── 員工電子郵件與系統寄信 ───────────────────────────────────────────────
# 信箱只允許公司網域；逗號分隔可設定多個網域。示範（corp.example）與
# 範例（corp2.example）的信箱在同一套郵件系統上（收信都指向
# mail.corp.example），因此都視為公司網域。
EMAIL_ALLOWED_DOMAINS = tuple(
    d.strip().lower()
    for d in os.getenv("IAM_EMAIL_ALLOWED_DOMAINS", "corp.example,corp2.example").split(",")
    if d.strip()
)
# 寄信總開關。預設關閉：關閉時所有流程與沒有信箱功能前完全相同，管理者
# 核發重設連結後仍在畫面上取得連結、親自交付。IT 確認郵件伺服器放行
# 之後，再把這個值打開。
MAIL_ENABLED = os.getenv("IAM_MAIL_ENABLED", "false").lower() == "true"
# 郵件伺服器（SMTP）。目前公司閘道的 25 埠不提供加密與帳密登入，依來源
# IP 放行，因此帳密與 STARTTLS 預設都是關的；IT 若改成需要登入，才設定
# 下面幾個值。
SMTP_HOST = os.getenv("IAM_SMTP_HOST", "").strip()
SMTP_PORT = int(os.getenv("IAM_SMTP_PORT", "25"))
SMTP_STARTTLS = os.getenv("IAM_SMTP_STARTTLS", "false").lower() == "true"
SMTP_USERNAME = os.getenv("IAM_SMTP_USERNAME", "").strip()
SMTP_PASSWORD = os.getenv("IAM_SMTP_PASSWORD", "")
# 打招呼（EHLO）時自報的網域。容器裡預設的主機名稱是一串亂碼，公司既有的
# 資料庫寄信設定用的是 corp.example（smtp_domain），要比照就設定這個值；
# 空白代表使用系統預設。
SMTP_HELO_DOMAIN = os.getenv("IAM_SMTP_HELO_DOMAIN", "").strip()
SMTP_TIMEOUT_SECONDS = max(1, int(os.getenv("IAM_SMTP_TIMEOUT_SECONDS", "10")))
# 寄件者模式：
#   approver（預設）：誰按「核准並寄送」，信就以那位管理者的公司信箱名義寄出。
#   fixed：一律使用 IAM_MAIL_FIXED_FROM（IT 不允許以個人名義寄出時的備案），
#          信件內仍會註明核准者。
MAIL_SENDER_MODE = os.getenv("IAM_MAIL_SENDER_MODE", "approver").strip().lower()
MAIL_FIXED_FROM = os.getenv("IAM_MAIL_FIXED_FROM", "").strip().lower()
MAIL_FIXED_FROM_NAME = os.getenv("IAM_MAIL_FIXED_FROM_NAME", "示範AI工具間").strip() or "示範AI工具間"
MAIL_SUBJECT_PREFIX = "【示範AI工具間】"
IAM_CLIENT_ID = "central-iam"
IAM_SUPER_ADMIN_ROLE = "iam:super_admin"
IAM_ADMIN_ROLE = "iam:admin"

# 系統總覽（/portal）給使用者看的系統名稱，跟 clients.name（註冊 OAuth
# client 時填的內部名稱，例如審核紀錄裡看到的名稱）是分開的兩件事——這裡
# 是唯一的來源，系統維護設定（/admin/maintenance）也共用同一份，確保
# 兩個畫面上的系統名稱一定對得起來，不會各寫各的名稱造成不一致。之後新增
# 系統時，把 client_id 對應的顯示名稱加進這裡就好。
DOWNSTREAM_SYSTEM_LABELS = {
    "meeting-system": "AI 會議整理系統",
    "pii-system": "去識別化系統",
    "crm": "CRM",
    "edutrack": "EduTrack 教育訓練時數管理系統",
    "internal-request-portal": "需求提報系統",
    "rag-system": "RAG 知識檢索子系統",
    "db-overview": "資料庫總覽",
    "compute-center": "運算中心",
    "mk-dashboard": "行銷課專案管理平台",
    "todo": "管理部 TODO",
    "token-tracker": "額度監控",
    "assistant": "工具間助理",
}

# 中央登出、登出所有裝置、改完密碼時要一併清掉的 cookie：中央平台自己的 session，加上每個下游系統
# 自己的 session 與登入狀態 cookie。瀏覽器的 cookie 只認主機名稱、不認 port，所有系統（只差 port）
# 共用同一個 cookie 罐，少清一個，換帳號後那個系統就還留著上一個人的登入。
# 新增下游系統時，把它的 SESSION_COOKIE_NAME／OAUTH_STATE_COOKIE_NAME（該系統 session_auth.py）加進這裡；
# tests/run_tests.py 會對照每個系統目錄裡實際的名稱，漏了會失敗。
LOGOUT_COOKIE_NAMES = (
    "iam_session",
    "meeting_session",
    "meeting_oauth_state",
    "pii_session",
    "pii_sso_tx",
    "edutrack_session",
    "edutrack_oauth_state",
    "request_portal_session",
    "request_portal_oauth_state",
    "rag_system_session",
    "rag_system_oauth_state",
    "db_overview_session",
    "db_overview_oauth_state",
    "compute_center_session",
    "compute_center_oauth_state",
    "mk_dashboard_session",
    "mk_dashboard_oauth_state",
    "todo_session",
    "todo_oauth_state",
    "token_tracker_session",
    "token_tracker_oauth_state",
    "assistant_session",
    "assistant_oauth_state",
)

# 只開放給「中央平台管理者」（iam:admin／iam:super_admin）的系統。這類系統
# 沒有自己的角色可以授予：能不能進、/portal 看不看得到卡片，都看使用者在
# 中央平台自己（IAM_CLIENT_ID）的角色（見 iam/session.py 的
# user_has_client_access）。登入時 token 與 /userinfo 另外帶一個 iam_roles
# 欄位（使用者在中央平台自己的角色），讓系統自己再確認一次；只有這個名單裡
# 的系統拿得到，其他系統看不到使用者的中央平台角色。
IAM_ADMIN_ONLY_CLIENTS = frozenset({"db-overview"})

# 只有管理者角色的系統（例如運算中心：只有 compute:admin，沒有 :user）。跟上面不同，
# 這類系統有自己的角色、要由管理者逐一授權，所以只是「沒有 :user 角色」：批次匯入帳號
# 不會自動替每個人核發它的 :user，指派權限頁與批次權限頁也只列管理者角色。
ADMIN_ROLE_ONLY_CLIENTS = frozenset({"compute-center"})

# 部門專用的系統：批次匯入帳號時「不」自動核發它的 :user，要由管理者在帳號管理逐一授權
# （MK_Dashboard 是行銷課的專案進度，沒有角色就看不到入口；額度監控是個人使用資訊，
# 企劃書規定逐一授權）。跟上面不同，這類系統仍然同時有 :user 與 :admin 兩個角色可以指派。
NO_AUTO_USER_ROLE_CLIENTS = frozenset({"mk-dashboard", "token-tracker"})

# 下游系統用 /api/client-calendar-sync 把「有日期的內容」同步進使用者行事曆時，項目到期當天與逾期後，
# 通知中心預設會依行事曆既有的規則提醒（管理部 TODO 要這個）。這裡列出的系統自己已經有更完整的提醒
# （MK_Dashboard 每天 08:30 會彙整通知任務到期），行事曆就只顯示、不再另外提醒，避免同一件事收到兩次。
CALENDAR_SYNC_NO_REMINDER_CLIENTS = frozenset({"mk-dashboard"})

# 可以向 /api/client-systems 取得「中央 IAM 登記的系統清單」的下游系統（管理部 TODO 的系統控管板用）。
# 清單只有代號、顯示名稱、標籤與維護模式，沒有任何網址、密鑰或人員資料；仍然限定名單，
# 不是每個下游系統都需要知道平台上有哪些系統。
SYSTEM_DIRECTORY_CLIENTS = frozenset({"todo"})

# 系統卡片上的「標籤」（hash tag 樣式，僅供顯示與篩選，不影響權限）。
# 「全公司」「範例」「示範」「設定」是固定的分類；除此之外的文字一律當作
# 部門標籤（例如 "業務部"），新增部門直接寫部門名稱即可。一個系統可以有
# 多個標籤，例如 CRM 同時是「範例」與「業務部」。
#
# key 跟 DOWNSTREAM_SYSTEM_LABELS 一樣是 client_id；平台內建功能用
# "calendar"／"profile"／"admin"；OTHER_COMPANY_SYSTEMS 的外部捷徑則直接
# 在該項目裡放 "tags"。沒有列在這裡的系統不顯示標籤，只會出現在篩選的
# 「全部」。
TAG_COMPANY_WIDE = "全公司"
TAG_COMPANIES = ("範例", "示範")
TAG_SETTINGS = "設定"
SYSTEM_TAGS: dict[str, tuple[str, ...]] = {
    "meeting-system": (TAG_COMPANY_WIDE,),
    "pii-system": (TAG_COMPANY_WIDE,),
    "crm": ("範例", "業務部"),
    "edutrack": (TAG_COMPANY_WIDE, "人資部"),
    "internal-request-portal": (TAG_COMPANY_WIDE, "管理部"),
    "rag-system": (TAG_COMPANY_WIDE, "管理部"),
    "db-overview": (TAG_SETTINGS, "管理部"),
    "compute-center": (TAG_SETTINGS, "管理部"),
    "mk-dashboard": ("示範", "行銷部"),
    "todo": (TAG_COMPANY_WIDE, "管理部"),
    "token-tracker": (TAG_COMPANY_WIDE, "管理部"),
    "assistant": (TAG_COMPANY_WIDE, "管理部"),
    "calendar": (TAG_COMPANY_WIDE,),
    "profile": (TAG_SETTINGS,),
    "admin": (TAG_SETTINGS,),
}

# 首頁選單裡「公司其他系統」「常用資訊」這兩塊，目前還沒有實際的網址／
# 資料可以放，先留空、畫面上就不會顯示對應區塊。之後有實際內容時，直接
# 在這裡照範例格式加項目即可，不需要改版面 HTML。"key" 是這個項目的固定
# 識別碼，用來在 iam.external_links 存維護模式狀態、以及組維護中頁面的
# 網址（見 get_external_link_maintenance／maintenance_notice_page），
# 改了就等於變成不同項目，既有的維護設定會對不起來，之後要改網址或名稱
# 直接改其他欄位就好，不要動 key。
OTHER_COMPANY_SYSTEMS: list[dict] = [
    {
        "key": "web-ui",
        "icon_key": "link",
        "label": "Web UI",
        "description": "公司內部語言模型操作介面，協助員工提升日常工作效率。",
        "url": "http://app-server1.corp.example:3000",
        "tags": (TAG_COMPANY_WIDE,),
    },
]
EXTENSION_DIRECTORY: list[dict] = [
    # {"department": "業務部", "extension": "1234"},
]

# 使用者操作各系統時遇到問題可以求助的管理員窗口——首頁（未登入）跟
# /portal（已登入後的系統總覽）都會顯示同一份資料，之後異動聯絡人，只
# 需要改這裡，兩個版面會一起更新，不用分別改 HTML。
#
# 選填的 "easter_egg"：點這張聯絡人卡片時要彈出的圖片檔名（放在
# central-iam/static/，並加進 routes/static_assets.py 的白名單）。沒有這個
# 欄位的卡片就是一般卡片，完全不受影響。
SUPPORT_CONTACTS: list[dict] = [
    {"name": "Admin A", "department": "管理部", "extension": "0001"},
    {"name": "Admin B", "department": "管理部", "extension": "0002", "easter_egg": "easter-egg.png"},
    {"name": "Admin C", "department": "管理部", "extension": "0003"},
]

# 管理日誌要給人看的事件名稱，而不是內部事件代碼。中央平台的《管理
# 日誌》（/admin/audit）只顯示帳號本身的異動，用這份清單的 key 當白
# 名單去過濾；下游系統要在自己的管理日誌裡合併中央平台事件時，也是
# 拿同一份對照表把事件代碼轉成看得懂的文字（見 /api/audit-logs 的
# 說明），只是那邊只挑得到系統維護模式的事件。
ACCOUNT_AUDIT_EVENT_LABELS = {
    "login": "登入",
    "login_blocked": "登入嘗試過多，暫時鎖定",
    "register": "註冊新帳號",
    "logout_all": "登出所有裝置",
    "password_change": "變更密碼",
    "password_reset_requested": "申請重設密碼",
    "password_reset_rate_limited": "重設密碼申請超過頻率限制",
    "password_reset_completed": "完成重設密碼",
    "profile_update": "更新個人資料",
    "admin_create_user": "新增帳號",
    "admin_bulk_import_users": "批次匯入帳號",
    "admin_bulk_import_email": "批次匯入電子郵件",
    "admin_update_employee_profiles": "更新員工檔案",
    "admin_activate_user": "啟用帳號",
    "admin_deactivate_user": "停用帳號",
    "admin_delete_user": "刪除帳號",
    "admin_grant_role": "指派權限",
    "admin_revoke_role": "收回權限",
    "admin_bulk_grant_role": "批次指派權限",
    "admin_bulk_revoke_role": "批次收回權限",
    "admin_issue_password_reset": "管理者核發重設密碼連結",
    # 舊「施工進度」頁面（已改版成管理部 TODO）留下的歷史稽核紀錄，保留中文名稱讓它們仍然看得懂。
    "admin_progress_create": "新增施工進度項目（舊版）",
    "admin_progress_update": "編輯施工進度項目（舊版）",
    "admin_progress_delete": "刪除施工進度項目（舊版）",
}

# 下游系統操作紀錄：目前只有維護模式開關會影響到「其他系統」，其餘都是
# 帳號本身的事，不下放給下游系統的管理日誌。
DOWNSTREAM_AUDIT_EVENT_LABELS = {
    "admin_department_create": "新增部門",
    "admin_department_rename": "部門改名",
    "admin_department_move": "調整部門上層",
    "admin_department_delete": "刪除部門",
    "admin_maintenance_enabled": "系統維護模式已啟用",
    "admin_maintenance_disabled": "系統維護模式已解除",
}
