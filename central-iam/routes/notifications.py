import re
import threading
import uuid
from datetime import date, datetime, timedelta
from fastapi import APIRouter, HTTPException, Request
from iam.calendar_service import EVENT_PARTICIPANT_ROLE_LABELS
from iam.config import CALENDAR_SYNC_NO_REMINDER_CLIENTS, IAM_CLIENT_ID, QUEUE_DB_SCHEMA
from iam.gateway_client import notify_case_priority_changed
from iam.oauth_clients import authenticate_api_client, notification_source_label, notification_target_path_is_safe
from iam.db import db
from iam.notification_links import notification_link, source_links_for
from iam.session import user_from_session
from iam.security import utc_now, verify_form_token


router = APIRouter()


@router.post("/internal/notifications")
async def create_internal_notification(request: Request):
    """讓已註冊的下游系統替指定使用者建立中央通知。

    呼叫端用既有 OAuth client_id／client_secret 驗證；資料庫永遠以驗證後
    的 client_id 當來源。external_ref 在同一來源內唯一，所以網路逾時後
    重送只會更新同一筆，不會讓使用者看到重複通知。
    """
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON body") from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    client_id = str(body.get("client_id") or "").strip()
    client_secret = str(body.get("client_secret") or "").strip()
    authenticate_api_client(client_id, client_secret)

    external_ref = str(body.get("external_ref") or "").strip()
    title = str(body.get("title") or "").strip()
    message = str(body.get("message") or "").strip()
    category = str(body.get("category") or "general").strip().lower()
    action_type = str(body.get("action_type") or "none").strip().lower()
    target_path = str(body.get("target_path") or "").strip() or None
    user_id = str(body.get("user_id") or "").strip()
    username = str(body.get("username") or "").strip().lower()

    if not external_ref or len(external_ref) > 200:
        raise HTTPException(status_code=400, detail="external_ref must be 1-200 characters")
    if not title or len(title) > 120:
        raise HTTPException(status_code=400, detail="title must be 1-120 characters")
    if not message or len(message) > 1200:
        raise HTTPException(status_code=400, detail="message must be 1-1200 characters")
    if not re.fullmatch(r"[a-z0-9._-]{1,50}", category):
        raise HTTPException(status_code=400, detail="Invalid category")
    if action_type not in {"none", "approve_reject"}:
        raise HTTPException(status_code=400, detail="Invalid action_type")
    if target_path and not notification_target_path_is_safe(target_path):
        raise HTTPException(status_code=400, detail="target_path must be a safe relative path")
    if bool(user_id) == bool(username):
        raise HTTPException(status_code=400, detail="Provide exactly one of user_id or username")

    with db() as conn:
        if user_id:
            target_user = conn.execute(
                "SELECT id FROM users WHERE id=? AND active=1 AND deleted_at IS NULL",
                (user_id,),
            ).fetchone()
        else:
            target_user = conn.execute(
                "SELECT id FROM users WHERE lower(username)=? AND active=1 AND deleted_at IS NULL",
                (username,),
            ).fetchone()
        if not target_user:
            raise HTTPException(status_code=404, detail="Notification recipient not found")

        existing = conn.execute(
            "SELECT id, user_id FROM notifications WHERE source_client_id=? AND external_ref=?",
            (client_id, external_ref),
        ).fetchone()
        if existing and str(existing["user_id"]) != str(target_user["id"]):
            raise HTTPException(status_code=409, detail="external_ref already belongs to another recipient")

        row = conn.execute(
            """
            INSERT INTO notifications(
                user_id, source_client_id, external_ref, category, title, message,
                target_path, action_type, created_at
            ) VALUES(?,?,?,?,?,?,?,?,?)
            ON CONFLICT (source_client_id, external_ref) DO UPDATE SET
                category=excluded.category,
                title=excluded.title,
                message=excluded.message,
                target_path=excluded.target_path,
                action_type=CASE
                    WHEN notifications.response_value IS NULL THEN excluded.action_type
                    ELSE notifications.action_type
                END
            RETURNING id, created_at, read_at, response_value, responded_at
            """,
            (
                str(target_user["id"]), client_id, external_ref, category, title,
                message, target_path, action_type, utc_now(),
            ),
        ).fetchone()
    return {
        "notification_id": str(row["id"]),
        "created_at": row["created_at"],
        "read_at": row["read_at"],
        "response_value": row["response_value"],
        "responded_at": row["responded_at"],
    }


@router.get("/internal/notifications/{external_ref}")
def internal_notification_status(external_ref: str, request: Request, client_id: str):
    """讓通知來源查詢使用者是否已讀，以及同意／不同意的處理結果。"""
    auth_header = request.headers.get("authorization", "")
    client_secret = auth_header[7:] if auth_header.lower().startswith("bearer ") else ""
    authenticate_api_client(client_id.strip(), client_secret)
    with db() as conn:
        row = conn.execute(
            """
            SELECT id, action_type, response_value, created_at, read_at, responded_at
            FROM notifications WHERE source_client_id=? AND external_ref=?
            """,
            (client_id.strip(), external_ref),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Notification not found")
    return {
        "notification_id": str(row["id"]),
        "action_type": row["action_type"],
        "action_status": row["response_value"] or ("pending" if row["action_type"] == "approve_reject" else "not_required"),
        "response_value": row["response_value"],
        "created_at": row["created_at"],
        "read_at": row["read_at"],
        "responded_at": row["responded_at"],
    }


def ensure_calendar_notifications(user_id: str) -> None:
    """在通知中心輪詢時補建已到提醒門檻的事件通知。

    不需要常駐排程器：系統總覽本來就會輪詢通知 API，第一次達到門檻的
    輪詢以固定 external_ref 寫入通知，之後重複輪詢只會更新同一筆。只有
    主要負責人、協助者與關注者會收到，部門／公司可見不代表每個人都要被
    通知。若使用者直到到期後才開啟系統，只補到期通知，不補過期的提前
    提醒，避免一次冒出兩則近似內容。
    """
    today = date.today()
    with db() as conn:
        rows = conn.execute(
            """
            SELECT calendar_events.id, calendar_events.title, calendar_events.starts_at,
                   calendar_events.due_on, calendar_events.reminder_days_before,
                   calendar_events.owner_user_id, calendar_events.entry_type,
                   participant.role AS participant_role
            FROM calendar_events
            LEFT JOIN calendar_event_participants participant
              ON participant.event_id=calendar_events.id AND participant.user_id=?
            WHERE calendar_events.status='in_progress'
              AND calendar_events.due_on IS NOT NULL
              AND calendar_events.due_on <= ?
              AND COALESCE(calendar_events.source_client_id, '') <> ALL(?::text[])
              AND (calendar_events.owner_user_id=? OR participant.user_id IS NOT NULL)
            """,
            (user_id, today + timedelta(days=365), sorted(CALENDAR_SYNC_NO_REMINDER_CLIENTS), user_id),
        ).fetchall()

        now = utc_now()
        for event in rows:
            due_on = event["due_on"]
            reminder_days = event["reminder_days_before"]
            if today >= due_on:
                kind = "due"
                category = "calendar_due"
                if event["entry_type"] == "memo":
                    title = "今日備忘提醒" if today == due_on else "備忘錄尚未完成"
                else:
                    title = "待辦今天到期" if today == due_on else "待辦已逾期"
                timing_text = f"今天（{due_on.isoformat()}）到期" if today == due_on else f"已於 {due_on.isoformat()} 到期"
            elif reminder_days is not None and today >= due_on - timedelta(days=reminder_days):
                kind = "reminder"
                category = "calendar_reminder"
                title = "備忘錄即將提醒" if event["entry_type"] == "memo" else "待辦即將到期"
                timing_text = f"將於 {due_on.isoformat()} 到期（提前 {reminder_days} 天提醒）"
            else:
                continue

            if event["entry_type"] == "memo":
                relation = "私人備忘錄"
            elif str(event["owner_user_id"]) == str(user_id):
                relation = "你是主要負責人"
            else:
                relation = EVENT_PARTICIPANT_ROLE_LABELS.get(event["participant_role"], "你已加入此事件")
            event_date = datetime.fromtimestamp(event["starts_at"]).strftime("%Y-%m-%d")
            external_ref = f"calendar-{kind}:{event['id']}:{due_on.isoformat()}:{user_id}"
            conn.execute(
                """
                INSERT INTO notifications(
                    user_id, source_client_id, external_ref, category, title, message,
                    target_path, action_type, created_at
                ) VALUES(?,?,?,?,?,?,?,?,?)
                ON CONFLICT (source_client_id, external_ref) DO UPDATE SET
                    category=excluded.category,
                    title=excluded.title,
                    message=excluded.message,
                    target_path=excluded.target_path
                """,
                (
                    user_id, IAM_CLIENT_ID, external_ref, category, title,
                    f"{event['title']}｜{timing_text}｜{relation}",
                    f"/calendar?date={event_date}&event={event['id']}", "none", now,
                ),
            )


@router.get("/api/notifications")
def list_my_notifications(request: Request, limit: int = 30):
    user = user_from_session(request)
    if not user:
        raise HTTPException(status_code=401, detail="Not signed in")
    ensure_calendar_notifications(str(user["id"]))
    limit = max(1, min(limit, 100))
    with db() as conn:
        rows = conn.execute(
            """
            SELECT n.*, c.name AS source_name
            FROM notifications n
            JOIN clients c ON c.client_id=n.source_client_id
            WHERE n.user_id=? AND n.dismissed_at IS NULL
            ORDER BY n.created_at DESC, n.id DESC
            LIMIT ?
            """,
            (str(user["id"]), limit),
        ).fetchall()
        unread = conn.execute(
            "SELECT COUNT(*) AS total FROM notifications WHERE user_id=? AND read_at IS NULL AND dismissed_at IS NULL",
            (str(user["id"]),),
        ).fetchone()["total"]

    # 行事曆到期／提醒通知：項目若是下游系統同步進來的，連回來源系統那一筆（見 iam/notification_links.py）
    source_links = source_links_for(rows)
    notifications = []
    for row in rows:
        response_value = row["response_value"]
        notifications.append({
            "id": str(row["id"]),
            "source_client_id": row["source_client_id"],
            "source": notification_source_label(row["source_client_id"], row["source_name"]),
            "category": row["category"],
            "title": row["title"],
            "message": row["message"],
            "created_at": row["created_at"],
            "read_at": row["read_at"],
            "is_unread": row["read_at"] is None,
            "action_type": row["action_type"],
            "action_status": response_value or ("pending" if row["action_type"] == "approve_reject" else "not_required"),
            "response_value": response_value,
            "responded_at": row["responded_at"],
            "target_url": notification_link(request, row, source_links),
        })
    return {"unread_count": unread, "notifications": notifications}


async def notification_user_action(request: Request) -> tuple[dict, object]:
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
    return body, user


@router.post("/api/notifications/read-all")
async def read_all_notifications(request: Request):
    _body, user = await notification_user_action(request)
    now = utc_now()
    with db() as conn:
        conn.execute(
            "UPDATE notifications SET read_at=? WHERE user_id=? AND read_at IS NULL AND dismissed_at IS NULL",
            (now, str(user["id"])),
        )
    return {"ok": True, "read_at": now}


@router.post("/api/notifications/clear")
async def clear_notifications(request: Request):
    """將目前使用者的通知軟清除。保留資料列才能讓待回覆通知仍可被來源
    系統查詢，也能避免行事曆輪詢立刻重建使用者剛清除的到期提醒。"""
    _body, user = await notification_user_action(request)
    now = utc_now()
    with db() as conn:
        cleared = conn.execute(
            """
            UPDATE notifications SET dismissed_at=?
            WHERE user_id=? AND dismissed_at IS NULL
            RETURNING id
            """,
            (now, str(user["id"])),
        ).fetchall()
    return {"ok": True, "dismissed_at": now, "cleared_count": len(cleared)}


@router.post("/api/notifications/{notification_id}/read")
async def read_notification(notification_id: str, request: Request):
    _body, user = await notification_user_action(request)
    try:
        parsed_id = str(uuid.UUID(notification_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Notification not found") from exc
    now = utc_now()
    with db() as conn:
        row = conn.execute(
            """
            UPDATE notifications SET read_at=COALESCE(read_at, ?)
            WHERE id=? AND user_id=? RETURNING read_at
            """,
            (now, parsed_id, str(user["id"])),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Notification not found")
    return {"ok": True, "read_at": row["read_at"]}


@router.post("/api/notifications/{notification_id}/respond")
async def respond_to_notification(notification_id: str, request: Request):
    body, user = await notification_user_action(request)
    decision = str(body.get("decision") or "").strip().lower()
    if decision not in {"approved", "rejected"}:
        raise HTTPException(status_code=400, detail="Invalid decision")
    try:
        parsed_id = str(uuid.UUID(notification_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Notification not found") from exc

    now = utc_now()
    with db() as conn:
        existing = conn.execute(
            "SELECT action_type, response_value FROM notifications WHERE id=? AND user_id=?",
            (parsed_id, str(user["id"])),
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Notification not found")
        if existing["action_type"] != "approve_reject":
            raise HTTPException(status_code=409, detail="Notification does not accept a response")
        if existing["response_value"] and existing["response_value"] != decision:
            raise HTTPException(status_code=409, detail="Notification was already answered")
        row = conn.execute(
            """
            UPDATE notifications
            SET response_value=COALESCE(response_value, ?),
                responded_at=COALESCE(responded_at, ?),
                read_at=COALESCE(read_at, ?)
            WHERE id=? AND user_id=?
            RETURNING response_value, responded_at, read_at
            """,
            (decision, now, now, parsed_id, str(user["id"])),
        ).fetchone()

        # 插隊請求：這筆通知如果連著一筆待處理的 swap_requests，同意時要
        # 立即交換兩筆案件的 priority（見 misc_api.py 的
        # create_swap_request），不同意就把請求標成 rejected、不動
        # priority。用 swap_requests.status='pending' 當唯一的執行門檻
        # （而不是判斷這次 UPDATE 是不是第一次生效）：重複點擊同一個
        # 決定時，上面的 UPDATE 是 no-op，但這裡查到的 swap_requests 早已
        # 不是 pending，自然不會重複交換。
        swap_sync_targets: list[tuple] = []
        swap_request = conn.execute(
            f"""
            SELECT id, requester_case_id, target_case_id FROM {QUEUE_DB_SCHEMA}.swap_requests
            WHERE notification_id=? AND status='pending'
            """,
            (parsed_id,),
        ).fetchone()
        if swap_request:
            # 不管同意或不同意，發起插隊的人（requester）都要知道結果——
            # 原本只有被要求插隊的人（target，也就是這裡按下同意／不同意的
            # user）自己的通知會顯示結果，requester 完全看不到任何回應，
            # 只能自己盯著儀表板猜。這裡另外寫一筆「none」型的資訊通知給
            # requester，跟 target 收到的那則插隊請求通知是分開的兩筆。
            requester_owner = conn.execute(
                f"SELECT owner_username FROM {QUEUE_DB_SCHEMA}.cases WHERE id=?",
                (swap_request["requester_case_id"],),
            ).fetchone()
            requester_username = requester_owner["owner_username"] if requester_owner else None
            responder_label = user["display_name"] or user["username"]
            requester_message = None

            if decision == "approved":
                case_rows = conn.execute(
                    f"""
                    SELECT id, priority, client_id, external_ref FROM {QUEUE_DB_SCHEMA}.cases
                    WHERE id IN (?, ?) FOR UPDATE
                    """,
                    (swap_request["requester_case_id"], swap_request["target_case_id"]),
                ).fetchall()
                cases_by_id = {str(case["id"]): case for case in case_rows}
                requester_id = str(swap_request["requester_case_id"])
                target_id = str(swap_request["target_case_id"])
                if requester_id in cases_by_id and target_id in cases_by_id:
                    requester_case = cases_by_id[requester_id]
                    target_case = cases_by_id[target_id]
                    conn.execute(
                        f"UPDATE {QUEUE_DB_SCHEMA}.cases SET priority=? WHERE id=?",
                        (target_case["priority"], requester_id),
                    )
                    conn.execute(
                        f"UPDATE {QUEUE_DB_SCHEMA}.cases SET priority=? WHERE id=?",
                        (requester_case["priority"], target_id),
                    )
                    conn.execute(
                        f"UPDATE {QUEUE_DB_SCHEMA}.swap_requests SET status='executed', resolved_at=? WHERE id=?",
                        (now, swap_request["id"]),
                    )
                    swap_sync_targets = [
                        (requester_case["client_id"], requester_case["external_ref"], target_case["priority"]),
                        (target_case["client_id"], target_case["external_ref"], requester_case["priority"]),
                    ]
                    requester_message = f"{responder_label} 已同意你的插隊請求，排隊順序已經交換。"
                else:
                    # 案件在核准前已經消失（例如已完成／取消），沒有東西
                    # 可以交換，直接把請求標成 rejected，不能留在 pending
                    # 狀態一直讓通知看起來還能按同意。
                    conn.execute(
                        f"UPDATE {QUEUE_DB_SCHEMA}.swap_requests SET status='rejected', resolved_at=? WHERE id=?",
                        (now, swap_request["id"]),
                    )
                    requester_message = f"{responder_label} 的案件已經結束，插隊請求已自動取消。"
            else:
                conn.execute(
                    f"UPDATE {QUEUE_DB_SCHEMA}.swap_requests SET status='rejected', resolved_at=? WHERE id=?",
                    (now, swap_request["id"]),
                )
                requester_message = f"{responder_label} 婉拒了你的插隊請求，排隊順序維持不變。"

            if requester_username:
                requester_user = conn.execute(
                    "SELECT id FROM users WHERE lower(username)=? AND active=1 AND deleted_at IS NULL",
                    (requester_username.lower(),),
                ).fetchone()
                if requester_user:
                    conn.execute(
                        """
                        INSERT INTO notifications(
                            user_id, source_client_id, external_ref, category, title, message,
                            target_path, action_type, created_at
                        ) VALUES(?,?,?,?,?,?,?,?,?)
                        """,
                        (
                            str(requester_user["id"]), IAM_CLIENT_ID, f"queue-swap-result:{swap_request['id']}",
                            "queue_swap_result", "插隊結果", requester_message,
                            "/portal", "none", now,
                        ),
                    )

    # Gateway 同步：交易已經 commit，priority 交換本身已經生效，這裡是
    # 額外的最佳努力動作（見 notify_case_priority_changed 的說明），放
    # 背景執行緒，不讓使用者按下同意的這次請求等網路呼叫逾時。
    for client_id, external_ref, new_priority in swap_sync_targets:
        threading.Thread(
            target=notify_case_priority_changed,
            args=(client_id, external_ref, new_priority),
            daemon=True,
        ).start()

    return {
        "ok": True,
        "response_value": row["response_value"],
        "responded_at": row["responded_at"],
        "read_at": row["read_at"],
    }
