import calendar
import re
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse
from iam.config import CALENDAR_ATTACHMENT_DIR, IAM_CLIENT_ID
from iam.db import db
from iam.session import iam_roles_for
from iam.security import utc_now


# ---------------------------------------------------------------------------
# 行事曆事件：/portal 歡迎卡片的行事曆從純裝飾升級成使用者可以自建事件、
# 設定可見範圍的功能，資料表定義見 database/migrations/0013_calendar_events.sql
# ＋ 0014_calendar_events_v2.sql——只有自己（private）、指定一個部門
# （department，比對 iam.users.department 的自由文字）、或公司全部人
# （company）都看得到；事件可以橫跨多天、可以是全天事件、可以標記
# 工作／私人行程／重複行程（選重複行程會依頻率展開成好幾筆獨立事件）。
#
# 行事曆權限（calendar:user／calendar:admin，跟 iam:super_admin／
# iam:admin 一樣掛在 central-iam 這個 client 底下）：calendar:user 只能
# 建立私人或自己部門的事件；calendar:admin 可以指定任何部門或公司全部
# 人；完全沒有這兩個角色的人不能建立事件（但仍然看得到別人分享出來的
# 事件）。建立者自己可編輯／刪除，管理者可以刪除任何人的（例如離職後
# 清理）。
# ---------------------------------------------------------------------------

EVENT_VISIBILITY_LABELS = {
    "private": "僅負責人與參與名單",
    "department": "參與名單＋指定部門",
    "company": "參與名單＋全公司",
}
# 標記是純視覺用的顏色，不帶語意——預設文字只是給還沒自訂圖例的人一個
# 合理的起點，使用者可以在 /calendar 頁面的圖例卡片改成自己想要的意思，
# 存在瀏覽器 localStorage（見 EVENT_MODAL_SCRIPT 的 applyCustomTagLabels），
# 伺服器只認顏色代碼。
EVENT_TAG_COLORS = {"red": "#e5484d", "orange": "#eb670e", "yellow": "#e8b93d", "green": "#3ba55c", "blue": "#4f8cff"}
EVENT_TAG_DEFAULT_LABELS = {"red": "紅色", "orange": "橘色", "yellow": "黃色", "green": "綠色", "blue": "藍色"}
RECURRENCE_FREQUENCY_LABELS = {"daily": "每天", "weekly": "每週", "monthly": "每月"}
EVENT_STATUS_LABELS = {"in_progress": "進行中", "completed": "已完成", "cancelled": "取消"}
CALENDAR_ENTRY_TYPE_LABELS = {"event": "事件", "memo": "備忘錄"}
EVENT_PARTICIPANT_ROLE_LABELS = {"collaborator": "協助者", "watcher": "關注者"}
EVENT_TITLE_MAX_LENGTH = 100
EVENT_DESCRIPTION_MAX_LENGTH = 2000
EVENT_RELATED_CONTENT_MAX_LENGTH = 5000
EVENT_LINK_MAX_COUNT = 10
EVENT_LINK_MAX_LENGTH = 2000
EVENT_ATTACHMENT_MAX_COUNT = 5
EVENT_ATTACHMENT_MAX_BYTES = 10 * 1024 * 1024
EVENT_ATTACHMENT_ALLOWED_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".csv", ".txt", ".md",
    ".ppt", ".pptx", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".zip",
}
# 單一事件時間範圍、行事曆格子展開日期點的安全上限，避免打錯年份這類
# 手誤讓迴圈跑非常多次；重複行程另外用 MAX_RECURRENCE_OCCURRENCES 限制
# 「總共展開幾筆事件」，兩個是不同層面的保護。
EVENT_MAX_SPAN_DAYS = 366
MAX_RECURRENCE_OCCURRENCES = 200


def calendar_role_for(user_id: str) -> Optional[str]:
    """行事曆權限身份組，跟 iam:super_admin／iam:admin 一樣掛在
    central-iam 這個 client 底下（見 iam_roles_for 的說明）。回傳
    "admin"／"user"／None——None 代表完全沒有建立行事曆事件的權限，但
    不影響「看不看得到別人分享的事件」，這個函式只管「能不能建立」。"""
    roles = iam_roles_for(user_id)
    if "calendar:admin" in roles:
        return "admin"
    if "calendar:user" in roles:
        return "user"
    return None


def calendar_department_choices() -> list[str]:
    with db() as conn:
        return [
            r["department"]
            for r in conn.execute(
                "SELECT DISTINCT department FROM users WHERE deleted_at IS NULL AND department IS NOT NULL ORDER BY department"
            ).fetchall()
        ]


def calendar_user_choices() -> list[dict]:
    """事件表單可加入的有效帳號；停用或軟刪除帳號不再出現在選單。"""
    with db() as conn:
        rows = conn.execute(
            """
            SELECT id, username, display_name, legal_name, department
            FROM users
            WHERE active=1 AND deleted_at IS NULL
            ORDER BY COALESCE(NULLIF(legal_name, ''), NULLIF(display_name, ''), username), username
            """
        ).fetchall()
    return [dict(row) for row in rows]


# 「這個 viewer 看得到這個事件嗎」的判斷邏輯——company 一定看得到、
# department 要部門對得起來、private 要是自己建立的；協助者／關注者即使
# 事件是私人也必須看得到。list_visible_events
# 的月曆查詢、/portal 小工具的本週行程查詢都要用到同一個判斷，抽成常數
# 共用，不要各寫一份、以後改壞其中一份卻忘了改另一份。欄位一律加
# calendar_events. 前綴，因為查詢會 JOIN users，而 users 表剛好也有一個
# department 欄位，不加前綴會被 Postgres 當成模糊欄位直接拒絕查詢
# （曾經真的因為這樣壞過一次）。
_EVENT_VISIBLE_TO_VIEWER_SQL = """(
        (calendar_events.entry_type = 'memo' AND calendar_events.owner_user_id = ?)
        OR (
            calendar_events.entry_type = 'event'
            AND (
                calendar_events.visibility = 'company'
                OR (calendar_events.visibility = 'department' AND calendar_events.department = ?)
                OR (calendar_events.visibility = 'private' AND calendar_events.owner_user_id = ?)
                OR EXISTS (
                    SELECT 1 FROM calendar_event_participants visible_participant
                    WHERE visible_participant.event_id = calendar_events.id
                      AND visible_participant.user_id = ?
                )
            )
        )
      )"""


_CALENDAR_EVENT_RELATED_SELECT_SQL = """
    COALESCE((
        SELECT json_agg(json_build_object(
            'user_id', participant.user_id,
            'role', participant.role,
            'username', participant_user.username,
            'display_name', COALESCE(NULLIF(participant_user.legal_name, ''),
                                     NULLIF(participant_user.display_name, ''), participant_user.username),
            'department', participant_user.department
        ) ORDER BY participant.role, COALESCE(NULLIF(participant_user.legal_name, ''),
                                              NULLIF(participant_user.display_name, ''), participant_user.username))
        FROM calendar_event_participants participant
        JOIN users participant_user ON participant_user.id = participant.user_id
        WHERE participant.event_id = calendar_events.id
    ), '[]'::json) AS participants,
    COALESCE((
        SELECT json_agg(json_build_object('id', event_link.id, 'url', event_link.url) ORDER BY event_link.created_at, event_link.id)
        FROM calendar_event_links event_link
        WHERE event_link.event_id = calendar_events.id
    ), '[]'::json) AS links,
    COALESCE((
        SELECT json_agg(json_build_object(
            'id', attachment.id,
            'original_name', attachment.original_name,
            'size_bytes', attachment.size_bytes
        ) ORDER BY attachment.created_at, attachment.id)
        FROM calendar_event_attachments attachment
        WHERE attachment.event_id = calendar_events.id
    ), '[]'::json) AS attachments
"""


def list_visible_events(viewer_user_id: str, viewer_department: Optional[str], range_start: int, range_end: int) -> list[dict]:
    """viewer 在 [range_start, range_end) 這段時間內看得到的所有事件，
    依開始時間排序——用「事件時間範圍跟查詢範圍有重疊」判斷
    （starts_at < range_end AND ends_at > range_start），不是只看開始
    時間有沒有落在範圍內：事件現在可能橫跨多天（例如月底開始、下個月
    才結束），只看開始時間會漏掉「這個月有出現、但上個月才開始」的
    事件。"""
    with db() as conn:
        rows = conn.execute(
            f"""
            SELECT calendar_events.*, users.username AS owner_username,
                   COALESCE(NULLIF(users.legal_name, ''), NULLIF(users.display_name, ''), users.username) AS owner_display_name,
                   {_CALENDAR_EVENT_RELATED_SELECT_SQL}
            FROM calendar_events
            JOIN users ON users.id = calendar_events.owner_user_id
            WHERE calendar_events.starts_at < ? AND calendar_events.ends_at > ?
              AND {_EVENT_VISIBLE_TO_VIEWER_SQL}
            ORDER BY calendar_events.starts_at
            """,
            (range_end, range_start, viewer_user_id, viewer_department, viewer_user_id, viewer_user_id),
        ).fetchall()
    return [dict(r) for r in rows]


def list_recent_visible_events(
    viewer_user_id: str,
    viewer_department: Optional[str],
    now_timestamp: Optional[int] = None,
    limit: int = 6,
) -> list[dict]:
    """行事曆主頁月曆下方的近期共用事件。

    先列出正在進行的事件，再列即將開始的事件；已經結束（過期）的事件
    不再顯示，不足 ``limit`` 筆就是不足，不用過期事件補。私人備忘錄維持
    個人提醒定位，不混進這個共用事件區塊；取消事件也不占用近期卡片名額。
    """
    now_value = int(now_timestamp if now_timestamp is not None else time.time())
    safe_limit = max(1, min(12, int(limit)))
    with db() as conn:
        rows = conn.execute(
            f"""
            SELECT calendar_events.*, users.username AS owner_username,
                   COALESCE(NULLIF(users.legal_name, ''), NULLIF(users.display_name, ''), users.username) AS owner_display_name,
                   {_CALENDAR_EVENT_RELATED_SELECT_SQL}
            FROM calendar_events
            JOIN users ON users.id = calendar_events.owner_user_id
            WHERE calendar_events.entry_type = 'event'
              AND calendar_events.status <> 'cancelled'
              AND calendar_events.ends_at >= ?
              AND {_EVENT_VISIBLE_TO_VIEWER_SQL}
            ORDER BY
              CASE WHEN calendar_events.starts_at <= ? THEN 0 ELSE 1 END,
              CASE WHEN calendar_events.starts_at <= ? THEN calendar_events.ends_at END,
              CASE WHEN calendar_events.starts_at > ? THEN calendar_events.starts_at END,
              calendar_events.id
            LIMIT ?
            """,
            (
                now_value,
                viewer_user_id, viewer_department, viewer_user_id, viewer_user_id,
                now_value, now_value, now_value,
                safe_limit,
            ),
        ).fetchall()
    return [dict(row) for row in rows]


def list_personal_memos_for_date(owner_user_id: str, target_date: date) -> list[dict]:
    """系統總覽日期卡片使用的當日私人備忘錄。只查建立者本人且只顯示
    尚未完成／取消的項目；即使未來事件分享規則擴充，也不會把別人的
    備忘錄帶進總覽卡片。"""
    range_start = int(datetime.combine(target_date, datetime.min.time()).timestamp())
    range_end = int(datetime.combine(target_date + timedelta(days=1), datetime.min.time()).timestamp())
    with db() as conn:
        rows = conn.execute(
            """
            SELECT id, title, tag, starts_at, status
            FROM calendar_events
            WHERE owner_user_id=? AND entry_type='memo' AND status='in_progress'
              AND starts_at < ? AND ends_at > ?
            ORDER BY created_at, id
            """,
            (owner_user_id, range_end, range_start),
        ).fetchall()
    return [dict(row) for row in rows]


def event_markers_in_range(events: list[dict], range_start: int, range_end: int) -> dict[str, list[str]]:
    """把事件展開成「日期 -> 標記色」對照。同一天保留最多三種不同顏色，
    讓月曆格子可以直接反映使用者設定的標記，而不是固定顯示品牌橘色。"""
    markers: dict[str, list[str]] = {}
    for event in events:
        day = date.fromtimestamp(event["starts_at"])
        last_day = date.fromtimestamp(max(event["ends_at"] - 1, event["starts_at"]))
        tag = event.get("tag") if event.get("tag") in EVENT_TAG_COLORS else "orange"
        span_days = 0
        while day <= last_day and span_days < EVENT_MAX_SPAN_DAYS:
            day_start_ts = int(datetime.combine(day, datetime.min.time()).timestamp())
            if range_start <= day_start_ts < range_end:
                day_tags = markers.setdefault(day.isoformat(), [])
                if tag not in day_tags and len(day_tags) < 3:
                    day_tags.append(tag)
            day += timedelta(days=1)
            span_days += 1
    return markers


def visibility_permission_error(calendar_role: Optional[str], viewer_department: Optional[str], visibility: str, department: Optional[str]) -> str:
    """calendar:user 只能建立私人或自己部門的事件；calendar:admin 沒有
    限制；完全沒有行事曆權限的人不能建立任何事件。只在建立／編輯的
    路由呼叫，不影響「看不看得到別人分享的事件」。"""
    if calendar_role is None:
        return "你目前沒有建立行事曆事件的權限，請洽管理者指派「行事曆」權限。"
    if calendar_role == "admin":
        return ""
    if visibility == "company":
        return "沒有權限建立公司全部人可見的事件，請洽管理者升級為行事曆管理者。"
    if visibility == "department" and department != viewer_department:
        return "只能建立自己部門的事件。"
    return ""


def event_time_error(
    title: str,
    starts_at: int,
    ends_at: int,
    visibility: str,
    department: Optional[str],
    tag: str,
    is_recurring: bool,
    recurrence_frequency: Optional[str],
    recurrence_until: Optional[int],
    status: str = "in_progress",
    due_on: Optional[date] = None,
    reminder_days_before: Optional[int] = None,
    require_recurrence_fields: bool = True,
) -> str:
    """伺服器端驗證——資料庫的 CHECK constraint 也會擋幾個基本規則（見
    migration 0013／0014／0015），但那邊噴出來的是原始 SQL 錯誤，這裡先
    擋一次才能顯示白話錯誤訊息，不用讓使用者看到資料庫例外。"""
    if not title.strip():
        return "請輸入標題。"
    if len(title) > EVENT_TITLE_MAX_LENGTH:
        return f"標題不能超過 {EVENT_TITLE_MAX_LENGTH} 字。"
    if ends_at < starts_at:
        return "結束時間不能早於開始時間。"
    if ends_at - starts_at > EVENT_MAX_SPAN_DAYS * 86400:
        return f"單一事件時間範圍不能超過 {EVENT_MAX_SPAN_DAYS} 天。"
    if visibility not in EVENT_VISIBILITY_LABELS:
        return "請選擇有效的可見範圍。"
    if visibility == "department" and not department:
        return "選擇「指定部門」時要選一個部門。"
    if tag not in EVENT_TAG_COLORS:
        return "請選擇有效的標記顏色。"
    if status not in EVENT_STATUS_LABELS:
        return "請選擇有效的處理狀態。"
    if reminder_days_before is not None:
        if due_on is None:
            return "設定提前提醒前，請先選擇到期日。"
        if reminder_days_before < 0 or reminder_days_before > 365:
            return "提前提醒天數必須介於 0 到 365 天。"
    if is_recurring and require_recurrence_fields:
        if recurrence_frequency not in RECURRENCE_FREQUENCY_LABELS:
            return "設為重複行程時要指定重複頻率。"
        if recurrence_until is None:
            return "設為重複行程時要指定重複到什麼時候。"
        if recurrence_until < starts_at:
            return "重複結束日期不能早於事件開始時間。"
    return ""


def create_calendar_event(
    owner_user_id: str,
    title: str,
    description: Optional[str],
    related_content: str,
    is_all_day: bool,
    starts_at: int,
    ends_at: int,
    visibility: str,
    department: Optional[str],
    tag: str,
    recurrence_group_id: Optional[str],
    status: str = "in_progress",
    due_on: Optional[date] = None,
    reminder_days_before: Optional[int] = None,
    entry_type: str = "event",
) -> str:
    now = utc_now()
    with db() as conn:
        row = conn.execute(
            """
            INSERT INTO calendar_events(
                owner_user_id, title, description, related_content, is_all_day, starts_at, ends_at,
                visibility, department, tag, recurrence_group_id, status, due_on,
                reminder_days_before, completed_at, entry_type, created_at, updated_at
            )
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id
            """,
            (
                owner_user_id, title, description, related_content, is_all_day, starts_at, ends_at,
                visibility, department, tag, recurrence_group_id, status, due_on,
                reminder_days_before, now if status == "completed" else None, entry_type, now, now,
            ),
        ).fetchone()
    return str(row["id"])


def _nth_month_anchored(start_date: date, months_ahead: int) -> date:
    """從起始日往後推 months_ahead 個月，day-of-month 固定比對『原始』
    那天（而不是上一次算出來、可能已經被縮到月底的日期），例如 1/31
    每月重複要是 1/31, 2/28, 3/31, 4/30, 5/31——2 月被縮到 28 號之後，
    3 月要跳回 31 號，不能卡在 28 號回不去。"""
    total_month = start_date.month - 1 + months_ahead
    year = start_date.year + total_month // 12
    month = total_month % 12 + 1
    day = min(start_date.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def generate_recurrence_dates(start_date: date, frequency: str, until_date: date) -> list[date]:
    """重複行程每一次發生的日期，含起始那一天，最多產生
    MAX_RECURRENCE_OCCURRENCES 筆——避免使用者忘記填合理的重複結束
    日期時（例如每天重複、結束日期設到很多年後）無限展開。"""
    dates = []
    if frequency == "monthly":
        months_ahead = 0
        while len(dates) < MAX_RECURRENCE_OCCURRENCES:
            current = _nth_month_anchored(start_date, months_ahead)
            if current > until_date:
                break
            dates.append(current)
            months_ahead += 1
        return dates
    current = start_date
    step_days = 7 if frequency == "weekly" else 1
    while current <= until_date and len(dates) < MAX_RECURRENCE_OCCURRENCES:
        dates.append(current)
        current += timedelta(days=step_days)
    return dates


def create_calendar_event_series(
    owner_user_id: str,
    title: str,
    description: Optional[str],
    related_content: str,
    is_all_day: bool,
    starts_at: int,
    ends_at: int,
    visibility: str,
    department: Optional[str],
    tag: str,
    recurrence_frequency: Optional[str] = None,
    recurrence_until: Optional[int] = None,
    status: str = "in_progress",
    due_on: Optional[date] = None,
    reminder_days_before: Optional[int] = None,
    entry_type: str = "event",
) -> list[str]:
    """單次事件只建一筆；有指定重複頻率／結束日期時（表單的「設為重複
    行程」開關開著，見 parse_event_form），依第一次發生的日期跟時長，
    展開成好幾筆各自獨立的事件，共用同一個 recurrence_group_id（方便
    之後整批刪除、或識別是同一系列），用「日曆日期差幾天」換算成秒數
    位移——這樣不管是全天事件、有時間的事件，還是月重複遇到月底天數
    不同，都能正確位移，不用另外處理特例。tag 只是顏色標記，跟要不要
    重複無關。"""
    if not recurrence_frequency or recurrence_until is None:
        return [create_calendar_event(
            owner_user_id, title, description, related_content, is_all_day, starts_at, ends_at,
            visibility, department, tag, None, status, due_on, reminder_days_before, entry_type,
        )]
    duration = ends_at - starts_at
    start_date_value = date.fromtimestamp(starts_at)
    until_date_value = date.fromtimestamp(recurrence_until)
    occurrence_dates = generate_recurrence_dates(start_date_value, recurrence_frequency, until_date_value)
    recurrence_group_id = str(uuid.uuid4())
    created_ids = []
    for occurrence_date in occurrence_dates:
        offset_seconds = (occurrence_date - start_date_value).days * 86400
        created_ids.append(
            create_calendar_event(
                owner_user_id, title, description, related_content, is_all_day,
                starts_at + offset_seconds, starts_at + offset_seconds + duration,
                visibility, department, tag, recurrence_group_id, status,
                due_on + timedelta(days=(occurrence_date - start_date_value).days) if due_on else None,
                reminder_days_before, entry_type,
            )
        )
    return created_ids


def get_calendar_event(event_id: str) -> Optional[dict]:
    with db() as conn:
        row = conn.execute(
            f"""
            SELECT calendar_events.*, users.username AS owner_username,
                   COALESCE(NULLIF(users.legal_name, ''), NULLIF(users.display_name, ''), users.username) AS owner_display_name,
                   {_CALENDAR_EVENT_RELATED_SELECT_SQL}
            FROM calendar_events
            JOIN users ON users.id = calendar_events.owner_user_id
            WHERE calendar_events.id=?
            """,
            (event_id,),
        ).fetchone()
    return dict(row) if row else None


def user_can_modify_event(user: dict, event: dict, is_iam_admin: bool) -> bool:
    # 下游系統（例如管理部 TODO）自動建立的項目，正本在來源系統：連 IAM 管理者都不能在這裡改或刪，
    # 否則下一輪同步會把改動蓋回去、或把刪掉的又長回來。
    if event.get("source_client_id"):
        return False
    is_owner = str(event["owner_user_id"]) == str(user["id"])
    if (event.get("entry_type") or "event") == "memo":
        return is_owner
    return is_iam_admin or is_owner


def update_calendar_event(
    event_id: str,
    title: str,
    description: Optional[str],
    related_content: str,
    is_all_day: bool,
    starts_at: int,
    ends_at: int,
    visibility: str,
    department: Optional[str],
    tag: str,
    status: str,
    due_on: Optional[date],
    reminder_days_before: Optional[int],
) -> None:
    """編輯只改這一筆，就算它是重複系列的其中一次也一樣——不會連動改到
    同系列的其他筆，維持「每一筆事件其實都是獨立列」的簡單心智模型；
    tag 從 recurring 改成別的（或反過來）也只影響這一筆，不會讓
    recurrence_group_id 消失或另外新增事件。"""
    with db() as conn:
        conn.execute(
            """
            UPDATE calendar_events
            SET title=?, description=?, related_content=?, is_all_day=?, starts_at=?, ends_at=?,
                visibility=?, department=?, tag=?, status=?, due_on=?,
                reminder_days_before=?,
                completed_at=CASE WHEN ?='completed' THEN COALESCE(completed_at, ?) ELSE NULL END,
                updated_at=?
            WHERE id=?
            """,
            (
                title, description, related_content, is_all_day, starts_at, ends_at, visibility,
                department, tag, status, due_on, reminder_days_before, status,
                utc_now(), utc_now(), event_id,
            ),
        )


def delete_calendar_event(event_id: str) -> None:
    with db() as conn:
        conn.execute("DELETE FROM calendar_events WHERE id=?", (event_id,))


def delete_calendar_event_series(recurrence_group_id: str) -> None:
    with db() as conn:
        conn.execute("DELETE FROM calendar_events WHERE recurrence_group_id=?", (recurrence_group_id,))


def _form_list(data, name: str) -> list:
    if hasattr(data, "getlist"):
        return list(data.getlist(name))
    value = data.get(name)
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def parse_event_participants(data, owner_user_id: str) -> tuple[list[dict], str]:
    role_ids: dict[str, list[str]] = {}
    for role in EVENT_PARTICIPANT_ROLE_LABELS:
        parsed_ids = []
        for raw_id in _form_list(data, f"{role}_ids"):
            value = str(raw_id or "").strip()
            if not value:
                continue
            try:
                value = str(uuid.UUID(value))
            except ValueError:
                return [], "協助者或關注者資料不正確，請重新選擇。"
            if value != str(owner_user_id) and value not in parsed_ids:
                parsed_ids.append(value)
        role_ids[role] = parsed_ids
    if set(role_ids["collaborator"]) & set(role_ids["watcher"]):
        return [], "同一位使用者不能同時是協助者與關注者。"

    selected_ids = role_ids["collaborator"] + role_ids["watcher"]
    if selected_ids:
        with db() as conn:
            rows = conn.execute(
                "SELECT id FROM users WHERE id = ANY(?::uuid[]) AND active=1 AND deleted_at IS NULL",
                (selected_ids,),
            ).fetchall()
        valid_ids = {str(row["id"]) for row in rows}
        if valid_ids != set(selected_ids):
            return [], "部分協助者或關注者帳號已停用或不存在，請重新選擇。"
    return [
        {"user_id": user_id, "role": role}
        for role, user_ids in role_ids.items()
        for user_id in user_ids
    ], ""


_EVENT_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_EVENT_URL_TRAILING_PUNCTUATION = ".,;:!?)]}，。；：！？、）】》」』"


def parse_event_related_content(data) -> tuple[str, list[str], str]:
    """接受一般說明、備註與網址混合文字，並抽出可安全點擊的 http(s)
    網址。保留舊的 links 欄位作為相容輸入，讓尚未更新的表單不會遺失資料。"""
    raw_value = str(data.get("related_content", data.get("links", "")) or "").strip()
    if len(raw_value) > EVENT_RELATED_CONTENT_MAX_LENGTH:
        return "", [], f"相關資訊不能超過 {EVENT_RELATED_CONTENT_MAX_LENGTH} 字。"
    links = []
    for match in _EVENT_URL_RE.finditer(raw_value):
        value = match.group(0).rstrip(_EVENT_URL_TRAILING_PUNCTUATION)
        if not value or value in links:
            continue
        if len(value) > EVENT_LINK_MAX_LENGTH:
            return "", [], f"單一連結不能超過 {EVENT_LINK_MAX_LENGTH} 個字元。"
        parsed = urlparse(value)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            continue
        links.append(value)
    if len(links) > EVENT_LINK_MAX_COUNT:
        return "", [], f"每個事件最多可加入 {EVENT_LINK_MAX_COUNT} 個連結。"
    return raw_value, links, ""


async def read_calendar_event_uploads(form, existing_count: int = 0) -> tuple[list[dict], str]:
    uploads = [
        item for item in _form_list(form, "attachments")
        if (getattr(item, "filename", "") or "").strip()
    ]
    if existing_count + len(uploads) > EVENT_ATTACHMENT_MAX_COUNT:
        return [], f"每個事件最多可保留 {EVENT_ATTACHMENT_MAX_COUNT} 個附件。"

    result = []
    for upload in uploads:
        raw_name = (getattr(upload, "filename", "") or "").replace("\\", "/")
        original_name = Path(raw_name).name.strip()
        original_name = "".join(ch for ch in original_name if ch >= " " and ch != "\x7f")[:180]
        extension = Path(original_name).suffix.lower()
        if not original_name or extension not in EVENT_ATTACHMENT_ALLOWED_EXTENSIONS:
            allowed = "、".join(sorted(ext.lstrip(".") for ext in EVENT_ATTACHMENT_ALLOWED_EXTENSIONS))
            return [], f"附件「{original_name or '未命名檔案'}」格式不支援；可使用：{allowed}。"
        content = await upload.read(EVENT_ATTACHMENT_MAX_BYTES + 1)
        if not content:
            return [], f"附件「{original_name}」是空檔案。"
        if len(content) > EVENT_ATTACHMENT_MAX_BYTES:
            return [], f"附件「{original_name}」超過 10 MB。"
        result.append({
            "original_name": original_name,
            "extension": extension,
            "content_type": str(getattr(upload, "content_type", "") or "")[:200] or None,
            "content": content,
        })
    return result, ""


def save_calendar_event_resources(
    event_ids: list[str],
    uploader_user_id: str,
    participants: list[dict],
    links: list[str],
    uploads: list[dict],
    replace_existing: bool = False,
) -> None:
    """儲存人員、連結與附件；重複事件的附件只寫一份檔案，多筆事件共用。"""
    if not event_ids:
        return
    now = utc_now()
    stored_uploads = []
    try:
        if uploads:
            CALENDAR_ATTACHMENT_DIR.mkdir(parents=True, exist_ok=True)
            for upload in uploads:
                stored_name = f"{uuid.uuid4()}{upload['extension']}"
                (CALENDAR_ATTACHMENT_DIR / stored_name).write_bytes(upload["content"])
                stored_uploads.append({**upload, "stored_name": stored_name})
        with db() as conn:
            for event_id in event_ids:
                if replace_existing:
                    conn.execute("DELETE FROM calendar_event_participants WHERE event_id=?", (event_id,))
                    conn.execute("DELETE FROM calendar_event_links WHERE event_id=?", (event_id,))
                for participant in participants:
                    conn.execute(
                        """
                        INSERT INTO calendar_event_participants(event_id, user_id, role, created_at)
                        VALUES(?,?,?,?)
                        ON CONFLICT (event_id, user_id) DO UPDATE SET role=excluded.role
                        """,
                        (event_id, participant["user_id"], participant["role"], now),
                    )
                for link in links:
                    conn.execute(
                        "INSERT INTO calendar_event_links(event_id, url, created_at) VALUES(?,?,?) ON CONFLICT DO NOTHING",
                        (event_id, link, now),
                    )
                for upload in stored_uploads:
                    conn.execute(
                        """
                        INSERT INTO calendar_event_attachments(
                            event_id, uploader_user_id, stored_name, original_name,
                            content_type, size_bytes, created_at
                        ) VALUES(?,?,?,?,?,?,?)
                        """,
                        (
                            event_id, uploader_user_id, upload["stored_name"],
                            upload["original_name"], upload["content_type"],
                            len(upload["content"]), now,
                        ),
                    )
    except Exception:
        for upload in stored_uploads:
            path = CALENDAR_ATTACHMENT_DIR / upload["stored_name"]
            if path.is_file():
                path.unlink()
        raise


def cleanup_calendar_attachment_files(stored_names: list[str]) -> None:
    for stored_name in set(stored_names):
        with db() as conn:
            still_used = conn.execute(
                "SELECT 1 FROM calendar_event_attachments WHERE stored_name=? LIMIT 1",
                (stored_name,),
            ).fetchone()
        if not still_used and re.fullmatch(r"[0-9a-f-]+\.[a-z0-9]+", stored_name):
            path = CALENDAR_ATTACHMENT_DIR / stored_name
            if path.is_file():
                path.unlink()


def delete_calendar_event_notifications(event_ids: list[str]) -> None:
    if not event_ids:
        return
    with db() as conn:
        for event_id in event_ids:
            conn.execute(
                "DELETE FROM notifications WHERE source_client_id=? AND external_ref LIKE ?",
                (IAM_CLIENT_ID, f"calendar-%:{event_id}:%"),
            )


def parse_event_form(
    data: dict,
    calendar_role: Optional[str],
    viewer_department: Optional[str],
    owner_user_id: Optional[str] = None,
    require_recurrence_fields: bool = True,
) -> tuple[Optional[dict], str]:
    """回傳 (解析後的欄位 dict, 錯誤訊息)：成功時錯誤訊息是空字串、dict
    有值；失敗時 dict 是 None、錯誤訊息說明原因給使用者看。建立／編輯
    事件的路由共用同一份解析＋驗證＋權限檢查邏輯，不用各寫一次。
    全天事件時，前端會把時間欄位隱藏、不送出有意義的值，這裡直接固定
    成 00:00～23:59，不信任前端可能殘留的舊值。require_recurrence_fields
    在編輯既有事件時要傳 False——EVENT_MODAL_SCRIPT 編輯模式下會把「設為
    重複行程」開關跟頻率／結束日期欄位藏起來（見 updateRecurrenceVisibility
    的註解：編輯只改這一筆、不會重新展開整個系列），所以這裡也不能要求
    填那兩個欄位，不然使用者編輯既有事件時會卡在一個填不到值又過不了
    驗證的死路。"""
    entry_type = str(data.get("entry_type", "event") or "event").strip()
    if entry_type not in CALENDAR_ENTRY_TYPE_LABELS:
        return None, "請選擇有效的項目類型。"
    title = str(data.get("title", "") or "").strip()
    description = str(data.get("description", "") or "").strip() or None
    if description and len(description) > EVENT_DESCRIPTION_MAX_LENGTH:
        return None, f"敘述不能超過 {EVENT_DESCRIPTION_MAX_LENGTH} 字。"
    status = str(data.get("status", "in_progress") or "in_progress").strip()
    tag = str(data.get("tag", "") or "").strip()
    reminder_field = "memo_reminder_days_before" if entry_type == "memo" else "reminder_days_before"
    reminder_days_str = str(data.get(reminder_field, data.get("reminder_days_before", "")) or "").strip()

    if entry_type == "memo":
        # 備忘錄的私人／單日規則由伺服器固定，不相信瀏覽器送來的 visibility、
        # participants、時間或重複行程欄位，避免偽造表單把私人備忘錄分享出去。
        memo_date_str = str(data.get("memo_date", data.get("start_date", "")) or "").strip()
        is_all_day = True
        start_date_str = memo_date_str
        end_date_str = memo_date_str
        start_time_str = "00:00"
        end_time_str = "23:59"
        visibility = "private"
        department = None
        due_on_str = memo_date_str
        is_recurring = False
        recurrence_frequency = None
        recurrence_until_str = ""
    else:
        is_all_day = data.get("is_all_day") == "on"
        start_date_str = str(data.get("start_date", "") or "").strip()
        end_date_str = str(data.get("end_date", "") or "").strip()
        start_time_str = "00:00" if is_all_day else str(data.get("start_time", "") or "").strip()
        end_time_str = "23:59" if is_all_day else str(data.get("end_time", "") or "").strip()
        visibility = str(data.get("visibility", "") or "").strip()
        department = str(data.get("department", "") or "").strip() or None
        if visibility != "department":
            department = None
        due_on_str = str(data.get("due_on", "") or "").strip()
        is_recurring = data.get("is_recurring") == "on"
        recurrence_frequency = str(data.get("recurrence_frequency", "") or "").strip() or None
        recurrence_until_str = str(data.get("recurrence_until", "") or "").strip()
        if not is_recurring:
            recurrence_frequency = None
            recurrence_until_str = ""

    try:
        starts_at = int(datetime.strptime(f"{start_date_str} {start_time_str}", "%Y-%m-%d %H:%M").timestamp())
        ends_at = int(datetime.strptime(f"{end_date_str} {end_time_str}", "%Y-%m-%d %H:%M").timestamp())
        recurrence_until = (
            int(datetime.strptime(f"{recurrence_until_str} 23:59", "%Y-%m-%d %H:%M").timestamp())
            if recurrence_until_str
            else None
        )
        due_on = datetime.strptime(due_on_str, "%Y-%m-%d").date() if due_on_str else None
        reminder_days_before = int(reminder_days_str) if reminder_days_str else None
    except ValueError:
        return None, "日期、時間或提前提醒天數格式不正確。"

    error = event_time_error(
        title, starts_at, ends_at, visibility, department, tag, is_recurring,
        recurrence_frequency, recurrence_until, status=status, due_on=due_on,
        reminder_days_before=reminder_days_before,
        require_recurrence_fields=require_recurrence_fields,
    )
    if error:
        return None, error
    if entry_type == "event":
        permission_error = visibility_permission_error(calendar_role, viewer_department, visibility, department)
        if permission_error:
            return None, permission_error
    participants, participant_error = (
        parse_event_participants(data, owner_user_id)
        if entry_type == "event" and owner_user_id
        else ([], "")
    )
    if participant_error:
        return None, participant_error
    related_content, links, related_content_error = parse_event_related_content(data)
    if related_content_error:
        return None, related_content_error

    return {
        "title": title,
        "entry_type": entry_type,
        "description": description,
        "related_content": related_content,
        "is_all_day": is_all_day,
        "starts_at": starts_at,
        "ends_at": ends_at,
        "visibility": visibility,
        "department": department,
        "tag": tag,
        "status": status,
        "due_on": due_on,
        "reminder_days_before": reminder_days_before,
        "participants": participants,
        "links": links,
        "recurrence_frequency": recurrence_frequency,
        "recurrence_until": recurrence_until,
    }, ""
