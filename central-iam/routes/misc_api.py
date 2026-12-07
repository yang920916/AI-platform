import hashlib
import hmac
import os
import secrets
import uuid
from datetime import date
from fastapi import APIRouter, HTTPException, Request
from iam.config import DOWNSTREAM_AUDIT_EVENT_LABELS, DOWNSTREAM_SYSTEM_LABELS, IAM_CLIENT_ID, ISSUER, MEETING_INTERNAL_API_KEY, MEETING_INTERNAL_URL, QUEUE_DB_SCHEMA
from iam.db import db
from iam.departments import department_path
from iam.gateway_client import fetch_meeting_status, gateway_queue_summary, queue_position_for_case
from iam.security import decode_jwt, form_data, sign_jwt, utc_now, verify_form_token
from iam.oauth_clients import authenticate_api_client, get_client
from iam.maintenance import get_maintenance_mode
from iam.session import session_is_valid_without_touch, user_from_session


router = APIRouter()


@router.get("/api/maintenance-status/{client_id}")
def maintenance_status(client_id: str):
    """讓下游系統查詢自己目前是否處於維護模式，不需要登入——這只是一個
    布林旗標，不含任何敏感資訊，下游系統會用這個結果決定要不要對一般
    使用者顯示「系統維護中」畫面。"""
    return {"client_id": client_id, "maintenance_mode": get_maintenance_mode(client_id)}


@router.get("/api/session-check")
def session_check(request: Request):
    """給前端（SESSION_WATCH_SCRIPT）輪詢用：只在「這個裝置的登入被同帳號
    另一個裝置的登入頂替掉」這個具體情況才回 kicked:true，其他情況（沒
    登入、單純逾時、帳號被停用…）一律回 false——這個端點的用途只是偵測
    single_device_login 這一種原因，不是通用的登入狀態檢查，才不會在
    使用者本來就沒登入的頁面上誤觸發跳轉。"""
    token = request.cookies.get("iam_session")
    if not token:
        return {"kicked": False}
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    with db() as conn:
        row = conn.execute(
            "SELECT revoked_reason FROM sessions WHERE token_hash=?", (token_hash,)
        ).fetchone()
    kicked = bool(row and row["revoked_reason"] == "single_device_login")
    return {"kicked": kicked}


@router.get("/api/my-status")
def my_status(request: Request):
    """給 /portal 歡迎卡片的工作進度小工具輪詢用——回傳目前登入者自己在
    會議系統裡的工作進度。沒登入或查不到時回 unavailable，前端只把畫面
    標成「狀態已中斷」，不另外導去登入頁（這支端點只是裝飾性資訊，不是
    受保護的功能）。"""
    user = user_from_session(request)
    # 沒登入／登入逾時、或連不到會議系統時，都不能回成單純的
    # {"meeting": None}——前端會把「上次還在跑、這次沒有」當成剛完成，
    # 跳出「會議分析已完成」的假提示。改成明確標示 unavailable，前端
    # 就知道是「拿不到狀態」，顯示「狀態已中斷」而不是完成。
    if not user:
        return {"meeting": None, "unavailable": True}
    meeting = fetch_meeting_status(user["username"])
    if meeting is None and MEETING_INTERNAL_URL and MEETING_INTERNAL_API_KEY:
        return {"meeting": None, "unavailable": True}
    if meeting and meeting.get("run_id"):
        meeting = {**meeting, "queue": queue_position_for_case("meeting-system", meeting["run_id"])}
    return {"meeting": meeting}


@router.get("/api/queue-summary")
def queue_summary(request: Request):
    """給 /portal 狀態列輪詢全平台目前 AI 請求數。只讓已登入使用者取得
    queued/running 聚合數字；Gateway queue:read 金鑰永遠留在 central-iam 後端，
    不會傳到瀏覽器，也不回傳任何可辨識其他案件的欄位。"""
    if not session_is_valid_without_touch(request):
        raise HTTPException(status_code=401, detail="Not authenticated")
    return gateway_queue_summary()


@router.post("/api/session-marker")
async def session_marker(request: Request):
    """讓下游系統（會議系統、PII…）拿自己的 client_id／client_secret
    查詢「這個帳號目前中央這邊唯一有效的登入是哪一次」（用該筆 session 的
    token_hash 當識別碼，不是可以拿來冒充登入的東西，純粹當比對用）。

    下游系統各自維護自己的本地登入狀態（cookie／JWT），沒辦法直接感知
    中央這邊的 SINGLE_DEVICE_LOGIN 踢人邏輯；作法是下游系統在使用者登入
    當下把這個識別碼存進自己的本地 session，之後定期回頭問這裡「我當初
    拿到的識別碼還是不是目前唯一有效的」，不是的話代表帳號在別的地方用
    新裝置登入過，下游系統就跟著讓自己的本地登入失效——判斷「誰是最新
    登入」這個邏輯只在中央這裡維護一份，下游系統不用各自重新實作一次、
    也不會三邊對不起來。

    驗證方式跟 /oauth/token 完全一樣（client_id + client_secret），因為
    這支是伺服器對伺服器呼叫，不是給瀏覽器用的，不需要額外的 CSRF 防護。
    """
    data = await form_data(request)
    client = get_client(data.get("client_id", ""))
    if not client:
        raise HTTPException(status_code=401, detail="Invalid client")
    supplied_hash = hashlib.sha256(data.get("client_secret", "").encode()).hexdigest()
    if not hmac.compare_digest(supplied_hash, client["client_secret_hash"]):
        raise HTTPException(status_code=401, detail="Invalid client")
    user_id = data.get("user_id", "")
    if not user_id:
        raise HTTPException(status_code=400, detail="Missing user_id")
    with db() as conn:
        row = conn.execute(
            """
            SELECT token_hash FROM sessions
            WHERE user_id=? AND revoked_reason IS NULL AND expires_at>?
            ORDER BY created_at DESC LIMIT 1
            """,
            (user_id, utc_now()),
        ).fetchone()
    return {"marker": row["token_hash"] if row else None}


ASSERTION_TTL_SECONDS = int(os.getenv("IAM_USER_ASSERTION_TTL_SECONDS", "300"))


@router.post("/api/user-assertion")
async def issue_user_assertion(request: Request):
    """呼叫系統（meeting-system）用自己既有的 OAuth client_id/client_secret
    （跟 /oauth/token、/api/session-marker 共用同一組憑證），代表某個已登入
    使用者換一張核發給另一個 audience 系統（例如 rag-system）的短效身分斷言
    （Phase 4：跨系統代理查詢）。

    重用 session_marker 完全相同的「這個 user_id 目前唯一有效登入」查詢，
    證明使用者沒有被登出/踢除/停用；額外查 audience 系統自己授予這個使用者
    的角色（不是呼叫端自己的角色）——這是這支 API 存在的核心理由：
    meeting-system 不能自己宣稱「這個人在 rag-system 有 rag:user」，必須由
    central-iam 查 user_roles 表確認。刻意不檢查 roles 是否為空就拒絕核發：
    核發只負責誠實回報這個人在 audience 系統的角色現況，"沒有對應角色就
    拒絕" 是 audience 系統自己驗證完 assertion 之後的判斷，不是這裡的責任。
    """
    data = await form_data(request)
    caller = authenticate_api_client(
        str(data.get("client_id", "")).strip(), str(data.get("client_secret", "")).strip()
    )
    user_id = str(data.get("user_id", "")).strip()
    session_marker = str(data.get("session_marker", "")).strip()
    audience = str(data.get("audience", "")).strip()
    if not user_id or not audience:
        raise HTTPException(status_code=400, detail="Missing user_id or audience")
    if not get_client(audience):
        raise HTTPException(status_code=400, detail="Unknown audience")

    with db() as conn:
        session_row = conn.execute(
            """
            SELECT token_hash FROM sessions
            WHERE user_id=? AND revoked_reason IS NULL AND expires_at>?
            ORDER BY created_at DESC LIMIT 1
            """,
            (user_id, utc_now()),
        ).fetchone()
        if not session_row or not hmac.compare_digest(session_row["token_hash"], session_marker):
            # 查不到、或呼叫端帶來的 marker 已經跟中央現在這筆有效登入對不上
            # ——涵蓋「已登出」「被踢出」「session 過期」全部情況，統一回
            # 401，不逐一區分理由（避免洩漏具體原因）。
            raise HTTPException(status_code=401, detail="使用者登入狀態已失效，無法核發憑證")

        user_row = conn.execute(
            "SELECT department, active, deleted_at FROM users WHERE id=?", (user_id,)
        ).fetchone()
        if not user_row or not user_row["active"] or user_row["deleted_at"] is not None:
            raise HTTPException(status_code=401, detail="使用者帳號目前無法使用")

        roles = [
            row["role"] for row in conn.execute(
                "SELECT role FROM user_roles WHERE user_id=? AND client_id=? ORDER BY role",
                (user_id, audience),
            )
        ]

    now = utc_now()
    assertion = sign_jwt({
        "iss": ISSUER, "sub": user_id, "aud": audience, "azp": caller["client_id"],
        "department": user_row["department"], "roles": roles,
        "iat": now, "exp": now + ASSERTION_TTL_SECONDS, "jti": secrets.token_urlsafe(16),
    })
    return {"assertion": assertion, "expires_in": ASSERTION_TTL_SECONDS}


@router.post("/api/verify-user-assertion")
async def verify_user_assertion(request: Request):
    """Audience 系統（例如 rag-system）用自己的 client_id/client_secret 驗證
    一張聲稱核發給自己的 assertion。decode_jwt() 本身只檢查簽章／iss／exp，
    不檢查 aud——這裡就是那個「自己做」的地方：assertion 的 aud 必須等於
    來呼叫這支 API 的 client_id 本身，不能讓 A 系統核發的 assertion 被 B
    系統拿去當自己的驗證結果使用。

    為什麼 audience 系統不能自己本機 decode_jwt()：IAM_SIGNING_SECRET 只存在
    central-iam 自己的環境變數裡，不分發給任何下游系統（分發簽章密鑰會
    大幅擴大外洩時的影響範圍），所以驗證必須是一次對 central-iam 的伺服器
    對伺服器呼叫，不是本機驗證。
    """
    data = await form_data(request)
    caller = authenticate_api_client(
        str(data.get("client_id", "")).strip(), str(data.get("client_secret", "")).strip()
    )
    assertion = str(data.get("assertion", "")).strip()
    payload = decode_jwt(assertion)
    if payload.get("aud") != caller["client_id"]:
        raise HTTPException(status_code=401, detail="assertion 不是核發給你的")
    return {
        "sub": payload["sub"], "azp": payload.get("azp"), "department": payload.get("department"),
        # 驗證當下才計算部門鏈（不是簽進 assertion）：組織異動最慢隨下一次
        # 查詢生效，不必等已簽發的 assertion 過期。
        "department_path": department_path(payload.get("department")),
        "roles": payload.get("roles", []), "jti": payload.get("jti"), "exp": payload.get("exp"),
    }


@router.post("/internal/queue/register-case")
async def register_queue_case(request: Request):
    """meeting-system／pii-system／WebUI 共用的案件註冊入口：呼叫一次
    代表「開始一個新案件」，換回今天的序號當 priority，之後這個案件觸發的
    每一次 Gateway 呼叫都帶著同一個 priority 一起打——同一案件的多次呼叫
    因此在 Gateway 的 V2 佇列裡被當同一個優先權處理，符合「以案件為單位」
    的排隊設計。序號用 INSERT ... ON CONFLICT ... RETURNING 在單一敘述裡
    原子遞增，多個系統同時註冊也不會搶到重複的序號；用日期當
    daily_sequence 的 primary key，隔天自然是新的一列，序號重新從 1 起算，
    不需要另外寫排程在每天 00:00 做 reset。

    身分用 client_secret 驗證（見上面的說明），不是 body 裡自報的欄位。
    同一個 (client_id, external_ref, seq_date) 重複呼叫（例如呼叫端逾時後
    重試，不確定第一次有沒有成功）要拿回同一筆既有的 priority，不能每次
    都多算一個新序號——所以先查有沒有既有登記，沒有才去真的領號碼；
    uq_queue_cases_client_ref_date 這個 unique constraint 是併發下的最後
    防線，真的撞到的話直接讓例外傳出去讓呼叫端重試就好，不必為了這麼罕見
    的競態多寫一層重查邏輯。"""
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON body")
    client_id = str(body.get("client_id", "")).strip()
    client_secret = str(body.get("client_secret", "")).strip()
    external_ref = str(body.get("external_ref", "")).strip()
    username = str(body.get("username", "")).strip() or None
    if not external_ref:
        raise HTTPException(status_code=400, detail="Missing external_ref")
    client = get_client(client_id)
    if not client:
        raise HTTPException(status_code=401, detail="Invalid client")
    supplied_hash = hashlib.sha256(client_secret.encode()).hexdigest()
    if not hmac.compare_digest(supplied_hash, client["client_secret_hash"]):
        raise HTTPException(status_code=401, detail="Invalid client")

    seq_date = date.today()
    with db() as conn:
        existing = conn.execute(
            f"SELECT id, priority FROM {QUEUE_DB_SCHEMA}.cases WHERE client_id=? AND external_ref=? AND seq_date=?",
            (client_id, external_ref, seq_date),
        ).fetchone()
        if existing:
            return {"case_id": str(existing["id"]), "priority": existing["priority"], "seq_date": seq_date.isoformat()}
        seq_row = conn.execute(
            f"INSERT INTO {QUEUE_DB_SCHEMA}.daily_sequence (seq_date, last_seq) VALUES (?, 1) "
            f"ON CONFLICT (seq_date) DO UPDATE SET last_seq = {QUEUE_DB_SCHEMA}.daily_sequence.last_seq + 1 "
            "RETURNING last_seq",
            (seq_date,),
        ).fetchone()
        priority = seq_row["last_seq"]
        case_row = conn.execute(
            f"INSERT INTO {QUEUE_DB_SCHEMA}.cases (client_id, external_ref, seq_date, priority, owner_username, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
            (client_id, external_ref, seq_date, priority, username, utc_now()),
        ).fetchone()
    return {"case_id": str(case_row["id"]), "priority": priority, "seq_date": seq_date.isoformat()}


def _parse_case_id(case_id: str) -> str:
    try:
        return str(uuid.UUID(case_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Case not found")


@router.post("/internal/queue/cases/{case_id}/status")
async def update_queue_case_status(case_id: str, request: Request):
    """案件所屬系統回報案件目前的生命週期狀態——即時儀表板（GET
    /api/queue/live）只挑 status IN ('queued','running') 的案件顯示，案件
    所屬系統應該在真正開始觸發 Gateway 呼叫時回報 running，結束（成功／
    失敗／取消）時回報 completed／cancelled，案件結束後就不再出現在
    清單裡。身分驗證比照 register-case，只有登記這筆案件的同一個
    client_id 能更新它的狀態，避免其他系統誤動到別人的案件。"""
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON body")
    client = authenticate_api_client(str(body.get("client_id", "")).strip(), str(body.get("client_secret", "")).strip())
    status = str(body.get("status", "")).strip()
    if status not in {"queued", "running", "completed", "cancelled"}:
        raise HTTPException(status_code=400, detail="Invalid status")
    parsed_id = _parse_case_id(case_id)
    with db() as conn:
        row = conn.execute(
            f"UPDATE {QUEUE_DB_SCHEMA}.cases SET status=? WHERE id=? AND client_id=? RETURNING id",
            (status, parsed_id, client["client_id"]),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Case not found")
    return {"ok": True}


@router.post("/internal/queue/cases/{case_id}/tasks")
async def report_queue_case_task(case_id: str, request: Request):
    """案件所屬系統回報這個案件觸發的一次 Gateway 呼叫拿到的 task_id，
    累積進 gateway_task_ids 陣列，供之後可視化／除錯使用。身分驗證與
    案件歸屬檢查比照 status 端點。"""
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON body")
    client = authenticate_api_client(str(body.get("client_id", "")).strip(), str(body.get("client_secret", "")).strip())
    task_id = str(body.get("task_id", "")).strip()
    if not task_id:
        raise HTTPException(status_code=400, detail="Missing task_id")
    parsed_id = _parse_case_id(case_id)
    with db() as conn:
        row = conn.execute(
            f"""
            UPDATE {QUEUE_DB_SCHEMA}.cases
            SET gateway_task_ids = array_append(gateway_task_ids, ?)
            WHERE id=? AND client_id=?
            RETURNING id
            """,
            (task_id, parsed_id, client["client_id"]),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Case not found")
    return {"ok": True}


@router.get("/api/queue/live")
def queue_live(request: Request):
    """/portal 排隊狀態小節用的即時佇列清單：今天所有還在排隊中或執行中的
    案件，依 priority 排序。只有登入者才能看；每一列只包含案件擁有者
    姓名與帳號、所屬系統顯示名稱、序號與狀態，不含 external_ref、task_id 等內部
    識別碼。同時標出「目前登入者自己是哪一筆」，前端用這個判斷要在哪些
    列顯示插隊按鈕——只有排在自己前面（priority 數字更小）的案件才能
    插隊。"""
    user = user_from_session(request)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    with db() as conn:
        rows = conn.execute(
            f"""
            SELECT queue_case.id, queue_case.client_id, queue_case.priority,
                   queue_case.owner_username, queue_case.status,
                   COALESCE(NULLIF(owner.legal_name, ''), NULLIF(owner.display_name, ''),
                            queue_case.owner_username) AS owner_display_name
            FROM {QUEUE_DB_SCHEMA}.cases queue_case
            LEFT JOIN users owner
              ON lower(owner.username)=lower(queue_case.owner_username)
             AND owner.deleted_at IS NULL
            WHERE queue_case.seq_date=? AND queue_case.status IN ('queued','running')
            ORDER BY queue_case.priority ASC
            """,
            (date.today(),),
        ).fetchall()

    self_username = user["username"]
    self_priority = next((row["priority"] for row in rows if row["owner_username"] == self_username), None)

    cases = []
    current = None
    waiting_count = 0
    for row in rows:
        is_self = row["owner_username"] == self_username
        entry = {
            "case_id": str(row["id"]),
            "priority": row["priority"],
            "owner_username": row["owner_username"],
            "owner_display_name": row["owner_display_name"],
            "system_label": DOWNSTREAM_SYSTEM_LABELS.get(row["client_id"], row["client_id"]),
            "status": row["status"],
            "is_self": is_self,
            "can_cut_in": bool(self_priority is not None and not is_self and row["priority"] < self_priority),
        }
        cases.append(entry)
        if row["status"] == "running" and current is None:
            current = entry
        if row["status"] == "queued":
            waiting_count += 1

    return {"current": current, "waiting_count": waiting_count, "cases": cases, "self_priority": self_priority}


@router.post("/api/queue/swap-requests")
async def create_swap_request(request: Request):
    """插隊請求：目前登入者想跟 target_case_id 交換 priority，需要對方在
    通知中心按下同意才會真的執行（見 notifications.py 的
    respond_to_notification）。只能對今天「排在自己前面」的案件發起——
    數字比自己小的才叫插隊，不能對排在後面的案件發起。同一對案件同時
    只能有一筆待處理的請求（uq_swap_requests_pending），重複發起回
    409。"""
    user = user_from_session(request)
    if not user:
        raise HTTPException(status_code=401, detail="Not signed in")
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON body") from exc
    purpose = f"notifications-{user['id']}"
    if not isinstance(body, dict) or not verify_form_token(str(body.get("csrf_token") or ""), purpose):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")
    target_case_id = _parse_case_id(str(body.get("target_case_id") or "").strip())

    today = date.today()
    with db() as conn:
        requester_case = conn.execute(
            f"""
            SELECT id, priority FROM {QUEUE_DB_SCHEMA}.cases
            WHERE owner_username=? AND seq_date=? AND status IN ('queued','running')
            ORDER BY priority ASC LIMIT 1
            """,
            (user["username"], today),
        ).fetchone()
        if not requester_case:
            raise HTTPException(status_code=404, detail="You have no active case today")
        target_case = conn.execute(
            f"""
            SELECT id, priority, owner_username FROM {QUEUE_DB_SCHEMA}.cases
            WHERE id=? AND seq_date=? AND status IN ('queued','running')
            """,
            (target_case_id, today),
        ).fetchone()
        if not target_case:
            raise HTTPException(status_code=404, detail="Target case not found")
        if str(target_case["id"]) == str(requester_case["id"]):
            raise HTTPException(status_code=400, detail="Cannot swap with your own case")
        if target_case["priority"] >= requester_case["priority"]:
            raise HTTPException(status_code=400, detail="Target case is not ahead of you")
        if not target_case["owner_username"]:
            raise HTTPException(status_code=409, detail="Target case has no owner to notify")

        existing_pending = conn.execute(
            f"""
            SELECT id FROM {QUEUE_DB_SCHEMA}.swap_requests
            WHERE requester_case_id=? AND target_case_id=? AND status='pending'
            """,
            (requester_case["id"], target_case["id"]),
        ).fetchone()
        if existing_pending:
            raise HTTPException(status_code=409, detail="Swap request already pending")

        target_user = conn.execute(
            "SELECT id FROM users WHERE lower(username)=? AND active=1 AND deleted_at IS NULL",
            (target_case["owner_username"].lower(),),
        ).fetchone()
        if not target_user:
            raise HTTPException(status_code=404, detail="Target case owner not found")

        now = utc_now()
        swap_row = conn.execute(
            f"""
            INSERT INTO {QUEUE_DB_SCHEMA}.swap_requests
                (requester_case_id, target_case_id, status, created_at)
            VALUES (?, ?, 'pending', ?)
            RETURNING id
            """,
            (requester_case["id"], target_case["id"], now),
        ).fetchone()
        swap_id = swap_row["id"]

        requester_label = user["legal_name"] or user["display_name"] or user["username"]
        notif_row = conn.execute(
            """
            INSERT INTO notifications(
                user_id, source_client_id, external_ref, category, title, message,
                target_path, action_type, created_at
            ) VALUES(?,?,?,?,?,?,?,?,?)
            RETURNING id
            """,
            (
                str(target_user["id"]), IAM_CLIENT_ID, f"queue-swap:{swap_id}",
                "queue_swap_request", "插隊請求",
                f"{requester_label} 想跟你交換 AI 請求排隊順序（目前排在第 {target_case['priority']} 號之後）。",
                "/portal", "approve_reject", now,
            ),
        ).fetchone()
        conn.execute(
            f"UPDATE {QUEUE_DB_SCHEMA}.swap_requests SET notification_id=? WHERE id=?",
            (notif_row["id"], swap_id),
        )
    return {"ok": True, "swap_request_id": str(swap_id)}


@router.get("/api/audit-logs/{client_id}")
def internal_client_audit_logs(client_id: str, request: Request, limit: int = 100):
    """讓下游系統把跟自己相關的中央平台事件併進自己本地的管理日誌畫面，
    不需要每個系統管理者都額外登入中央平台。用該系統既有的 OAuth
    client_secret 當驗證憑證——這是它跟中央平台已經共享的信任基礎，
    不需要另外發一組內部金鑰。只回傳這個 client_id 自己「被操作」的
    事件（目前只有維護模式開關），不含帳號權限異動這類 IAM 自己的
    管理範圍，也絕不外洩其他系統的資料。"""
    client = get_client(client_id)
    if not client:
        raise HTTPException(status_code=404, detail="Unknown client")
    auth_header = request.headers.get("authorization", "")
    supplied_secret = auth_header[7:] if auth_header.lower().startswith("bearer ") else ""
    supplied_hash = hashlib.sha256(supplied_secret.encode()).hexdigest()
    if not hmac.compare_digest(supplied_hash, client["client_secret_hash"]):
        raise HTTPException(status_code=401, detail="Invalid client credentials")
    limit = max(1, min(limit, 200))
    with db() as conn:
        rows = conn.execute(
            """
            SELECT created_at, event, username, success, source_ip, detail
            FROM audit_logs WHERE client_id=? AND event = ANY(?) ORDER BY id DESC LIMIT ?
            """,
            (client_id, list(DOWNSTREAM_AUDIT_EVENT_LABELS), limit),
        ).fetchall()
    return {
        "client_id": client_id,
        "logs": [
            {
                "created_at": r["created_at"],
                "event": r["event"],
                "label": DOWNSTREAM_AUDIT_EVENT_LABELS.get(r["event"], r["event"]),
                "username": r["username"],
                "success": bool(r["success"]),
                "source_ip": r["source_ip"],
                "detail": r["detail"],
            }
            for r in rows
        ],
    }


@router.get("/health")
def health():
    return {"status": "ok", "issuer": ISSUER}
