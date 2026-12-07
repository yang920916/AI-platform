import html
import re
import uuid
from datetime import date, datetime
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi import APIRouter, HTTPException, Request
from iam.templates_common import BFCACHE_BUSTER_SCRIPT, SESSION_WATCH_SCRIPT, THEME_HEAD, THEME_SCRIPT, account_page
from iam.config import CALENDAR_ATTACHMENT_DIR, IAM_ADMIN_ROLE, IAM_SUPER_ADMIN_ROLE
from iam.calendar_html import CALENDAR_SIDEBAR_CSS, CALENDAR_WIDGET_CSS, EVENT_MODAL_CSS, EVENT_MODAL_SCRIPT, RECENT_EVENT_CARDS_CSS, TAG_LEGEND_CSS, TAG_LEGEND_SCRIPT, calendar_sidebar_html, event_modal_html, events_json_for_embed, month_calendar_html, recent_event_cards_html, tag_legend_card_html
from iam.audit import audit
from iam.calendar_service import calendar_department_choices, calendar_role_for, calendar_user_choices, cleanup_calendar_attachment_files, create_calendar_event_series, delete_calendar_event, delete_calendar_event_notifications, delete_calendar_event_series, event_markers_in_range, get_calendar_event, list_recent_visible_events, list_visible_events, parse_event_form, read_calendar_event_uploads, save_calendar_event_resources, update_calendar_event, user_can_modify_event
from iam.db import db
from iam.session import force_password_change_redirect, iam_roles_for, user_from_session
from iam.security import form_data, form_token, verify_form_token


router = APIRouter()


@router.get("/calendar", response_class=HTMLResponse)
def calendar_page(request: Request):
    """獨立的完整行事曆頁面——比照使用者提供的 TimeTree 參考畫面：左側
    固定欄位（見 calendar_sidebar_html）、主要版面整個是大張月曆格子，
    點某一天時右側會滑出新增/編輯行程的面板（event_modal_html 的
    HTML／JS 完全沒變，只有 EVENT_MODAL_CSS 把它從置中彈窗改成靠右
    滑出、不擋住月曆格子）。從 /portal 點某個日期過來時會帶
    ?date=YYYY-MM-DD，這裡除了讓月曆預設顯示那個日期所在的月份，也讓
    EVENT_MODAL_SCRIPT 讀網址參數、載入時直接開該日期的面板。標記圖例
    移到 /calendar/settings，不占這個頁面的版面。"""
    user = user_from_session(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    blocked = force_password_change_redirect(user)
    if blocked:
        return blocked

    today = date.today()
    date_param = request.query_params.get("date", "").strip()
    initial_focus_date = None
    if date_param:
        try:
            initial_focus_date = datetime.strptime(date_param, "%Y-%m-%d").date()
        except ValueError:
            initial_focus_date = None

    year_param = request.query_params.get("year", "").strip()
    month_param = request.query_params.get("month", "").strip()
    try:
        target_year = int(year_param) if year_param else (initial_focus_date.year if initial_focus_date else today.year)
    except ValueError:
        target_year = today.year
    try:
        target_month = int(month_param) if month_param else (initial_focus_date.month if initial_focus_date else today.month)
    except ValueError:
        target_month = today.month
    # 防呆：避免有人手動改網址帶進荒謬的年份／月份（例如月份 999）讓
    # calendar.monthrange 直接炸掉。
    target_month = max(1, min(12, target_month))
    target_year = max(2000, min(2100, target_year))

    month_start = date(target_year, target_month, 1)
    next_month_start = date(target_year + 1, 1, 1) if target_month == 12 else date(target_year, target_month + 1, 1)
    range_start = int(datetime.combine(month_start, datetime.min.time()).timestamp())
    range_end = int(datetime.combine(next_month_start, datetime.min.time()).timestamp())
    month_events = list_visible_events(user["id"], user["department"], range_start, range_end)
    recent_events = list_recent_visible_events(user["id"], user["department"], limit=6)
    event_markers = event_markers_in_range(month_events, range_start, range_end)
    # 近期卡片可能包含前／後月份的事件；一併放進側邊面板的前端資料，
    # 點卡片時不必再打一支 API。與本月資料重複的事件依 id 去重。
    event_payload_by_id = {
        str(event["id"]): event
        for event in [*month_events, *recent_events]
    }
    events_json = events_json_for_embed(list(event_payload_by_id.values()), request)
    recent_events_html = recent_event_cards_html(recent_events, today)

    calendar_role = calendar_role_for(user["id"])
    is_iam_admin = bool(iam_roles_for(user["id"]) & {IAM_SUPER_ADMIN_ROLE, IAM_ADMIN_ROLE})
    calendar_csrf = form_token(f"calendar-{user['id']}")
    department_options = calendar_department_choices() if calendar_role else []
    user_choices = calendar_user_choices() if calendar_role else []

    prev_month = target_month - 1 or 12
    prev_year = target_year - 1 if target_month == 1 else target_year
    next_month_num = target_month % 12 + 1
    next_year = target_year + 1 if target_month == 12 else target_year

    display_name = html.escape(user["legal_name"] or user["display_name"] or user["username"])
    username = html.escape(user["username"])
    initial = html.escape((user["legal_name"] or user["display_name"] or user["username"])[0].upper())
    avatar_filename = user["avatar_filename"] if "avatar_filename" in user.keys() else None
    avatar_content = (
        f'<img src="/avatar/{html.escape(avatar_filename)}" alt="{display_name} 的大頭照">'
        if avatar_filename
        else initial
    )

    shared_event_count = sum(1 for item in month_events if (item.get("entry_type") or "event") == "event")
    memo_count = sum(1 for item in month_events if item.get("entry_type") == "memo")
    count_parts = []
    if shared_event_count:
        count_parts.append(f"{shared_event_count} 筆事件")
    if memo_count:
        count_parts.append(f"{memo_count} 筆備忘錄")
    event_count_badge = f'<span class="calendar-stat-badge">本月 {"・".join(count_parts)}</span>' if count_parts else ""

    return f"""
    <!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>行事曆｜AI 工具間</title><link rel="icon" type="image/png" href="/static/favicon.png"><style>
    *{{box-sizing:border-box}} body{{font-family:Inter,system-ui,sans-serif;margin:0;background:#12163f;background-image:radial-gradient(circle at 10% 0%,rgba(235,103,14,.14) 0%,transparent 40%),radial-gradient(circle at 90% 60%,rgba(255,255,255,.05) 0%,transparent 50%);background-attachment:fixed;color:#ffffff;min-height:100vh}} header{{height:76px;background:rgba(15,18,50,.85);backdrop-filter:blur(12px);-webkit-backdrop-filter:blur(12px);border-bottom:1px solid rgba(255,255,255,.12);display:flex;align-items:center;justify-content:space-between;padding:0 max(28px,calc((100% - 1120px)/2));position:sticky;top:0;z-index:5}}
    .brand{{display:flex;align-items:center;gap:10px;font-size:19px;font-weight:850;color:#eb670e}} .brand img{{height:34px;display:block}} .account{{display:flex;align-items:center;gap:12px}} .avatar{{width:44px;height:44px;border-radius:50%;background:linear-gradient(135deg,#eb670e,#b8500b);color:#fff;display:grid;place-items:center;font-weight:850;overflow:hidden;border:2px solid rgba(235,103,14,.4)}} .avatar img{{width:100%;height:100%;object-fit:cover}} .account small{{display:block;color:#9fa4d1}} .logout{{color:#9fa4d1;text-decoration:none;margin-left:12px}} .logout:hover{{color:#eb670e}}
    .calendar-page-header{{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:16px;margin-bottom:28px}}
    .calendar-page-header h1{{margin:0;font-size:26px;display:flex;align-items:center;flex-wrap:wrap;gap:10px}}
    .calendar-stat-badge{{font-size:12px;font-weight:700;color:#f0b86e;background:rgba(235,103,14,.14);padding:5px 12px;border-radius:999px}}
    .month-nav{{display:flex;align-items:center;gap:10px}}
    .month-nav a{{color:#eb670e;font-weight:800;text-decoration:none;padding:9px 16px;border-radius:8px;border:1px solid rgba(235,103,14,.4);white-space:nowrap;font-size:13px}}
    .month-nav a:hover{{background:rgba(235,103,14,.1)}}
    .muted{{color:#9fa4d1}}
    {CALENDAR_SIDEBAR_CSS}
    {RECENT_EVENT_CARDS_CSS}
    {CALENDAR_WIDGET_CSS}
    {EVENT_MODAL_CSS}
    </style>{THEME_HEAD}</head><body class="calendar-page">
    <header><div class="brand"><img src="/static/logo.png" alt="示範科技｜AI 工具間"></div><div class="account"><div class="avatar">{avatar_content}</div><div><strong>{display_name}</strong><small>{username}</small></div><a class="logout" href="/logout">登出</a></div></header>
    <div class="calendar-shell">
      {calendar_sidebar_html("calendar")}
      <main class="calendar-main">
        <div class="calendar-page-header">
          <h1>行事曆{event_count_badge}</h1>
          <div class="month-nav">
            <a href="/calendar?year={prev_year}&month={prev_month}">‹ 上個月</a>
            <a href="/calendar">本月</a>
            <a href="/calendar?year={next_year}&month={next_month_num}">下個月 ›</a>
          </div>
        </div>
        {month_calendar_html(event_markers, target_year, target_month)}
        {recent_events_html}
      </main>
    </div>
    {event_modal_html(
        calendar_csrf, department_options, events_json, is_iam_admin,
        str(user["id"]), calendar_role, user["department"], user_choices,
    )}
    {BFCACHE_BUSTER_SCRIPT}{SESSION_WATCH_SCRIPT}{TAG_LEGEND_SCRIPT}{EVENT_MODAL_SCRIPT}{THEME_SCRIPT}<script src="/static/databg.js" defer></script></body></html>
    """


@router.get("/calendar/settings", response_class=HTMLResponse)
def calendar_settings_page(request: Request):
    """行事曆的設定頁——目前只有標記圖例（見 tag_legend_card_html），從
    /calendar 主頁面搬過來，不占主頁面版面；之後如果行事曆需要更多
    使用者可自訂的設定，也放在這裡，不用另外開頁面。"""
    user = user_from_session(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    blocked = force_password_change_redirect(user)
    if blocked:
        return blocked

    display_name = html.escape(user["legal_name"] or user["display_name"] or user["username"])
    username = html.escape(user["username"])
    initial = html.escape((user["legal_name"] or user["display_name"] or user["username"])[0].upper())
    avatar_filename = user["avatar_filename"] if "avatar_filename" in user.keys() else None
    avatar_content = (
        f'<img src="/avatar/{html.escape(avatar_filename)}" alt="{display_name} 的大頭照">'
        if avatar_filename
        else initial
    )

    return f"""
    <!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>行事曆設置｜AI 工具間</title><link rel="icon" type="image/png" href="/static/favicon.png"><style>
    *{{box-sizing:border-box}} body{{font-family:Inter,system-ui,sans-serif;margin:0;background:#12163f;background-image:radial-gradient(circle at 10% 0%,rgba(235,103,14,.14) 0%,transparent 40%),radial-gradient(circle at 90% 60%,rgba(255,255,255,.05) 0%,transparent 50%);background-attachment:fixed;color:#ffffff;min-height:100vh}} header{{height:76px;background:rgba(15,18,50,.85);backdrop-filter:blur(12px);-webkit-backdrop-filter:blur(12px);border-bottom:1px solid rgba(255,255,255,.12);display:flex;align-items:center;justify-content:space-between;padding:0 max(28px,calc((100% - 1120px)/2));position:sticky;top:0;z-index:5}}
    .brand{{display:flex;align-items:center;gap:10px;font-size:19px;font-weight:850;color:#eb670e}} .brand img{{height:34px;display:block}} .account{{display:flex;align-items:center;gap:12px}} .avatar{{width:44px;height:44px;border-radius:50%;background:linear-gradient(135deg,#eb670e,#b8500b);color:#fff;display:grid;place-items:center;font-weight:850;overflow:hidden;border:2px solid rgba(235,103,14,.4)}} .avatar img{{width:100%;height:100%;object-fit:cover}} .account small{{display:block;color:#9fa4d1}} .logout{{color:#9fa4d1;text-decoration:none;margin-left:12px}} .logout:hover{{color:#eb670e}}
    .settings-header{{display:flex;align-items:center;gap:16px;margin-bottom:28px}}
    .settings-header h1{{margin:0;font-size:26px}}
    .settings-back{{color:#eb670e;font-weight:800;text-decoration:none;padding:9px 16px;border-radius:8px;border:1px solid rgba(235,103,14,.4);white-space:nowrap;font-size:13px}}
    .settings-back:hover{{background:rgba(235,103,14,.1)}}
    .muted{{color:#9fa4d1}}
    {CALENDAR_SIDEBAR_CSS}
    {TAG_LEGEND_CSS}
    </style>{THEME_HEAD}</head><body class="calendar-page">
    <header><div class="brand"><img src="/static/logo.png" alt="示範科技｜AI 工具間"></div><div class="account"><div class="avatar">{avatar_content}</div><div><strong>{display_name}</strong><small>{username}</small></div><a class="logout" href="/logout">登出</a></div></header>
    <div class="calendar-shell">
      {calendar_sidebar_html("settings")}
      <main class="calendar-main">
        <div class="settings-header">
          <a class="settings-back" href="/calendar">← 返回行事曆</a>
          <h1>行事曆設置</h1>
        </div>
        {tag_legend_card_html()}
      </main>
    </div>
    {BFCACHE_BUSTER_SCRIPT}{SESSION_WATCH_SCRIPT}{TAG_LEGEND_SCRIPT}{THEME_SCRIPT}<script src="/static/databg.js" defer></script></body></html>
    """


def event_form_error_page(message: str):
    return HTMLResponse(
        account_page("無法儲存行程", f"<h1>無法儲存行程</h1><p class='error'>{html.escape(message)}</p><a class='button' href='/calendar'>返回</a>"),
        status_code=400,
    )


@router.post("/calendar/events")
async def create_calendar_event_route(request: Request):
    user = user_from_session(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    data = await request.form()
    if not verify_form_token(str(data.get("csrf_token", "")), f"calendar-{user['id']}"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    calendar_role = calendar_role_for(user["id"])
    fields, error = parse_event_form(data, calendar_role, user["department"], str(user["id"]))
    if error:
        return event_form_error_page(error)
    uploads, upload_error = await read_calendar_event_uploads(data)
    if upload_error:
        return event_form_error_page(upload_error)
    created_ids = create_calendar_event_series(
        user["id"], fields["title"], fields["description"], fields["related_content"], fields["is_all_day"],
        fields["starts_at"], fields["ends_at"], fields["visibility"], fields["department"], fields["tag"],
        fields["recurrence_frequency"], fields["recurrence_until"], fields["status"],
        fields["due_on"], fields["reminder_days_before"], fields["entry_type"],
    )
    try:
        save_calendar_event_resources(
            created_ids, str(user["id"]), fields["participants"], fields["links"], uploads,
        )
    except Exception:
        with db() as conn:
            conn.execute("DELETE FROM calendar_events WHERE id = ANY(?::uuid[])", (created_ids,))
        raise
    audit(
        "calendar_event_create", True, request, user["username"],
        detail=f"type={fields['entry_type']}, title={fields['title']}, tag={fields['tag']}, occurrences={len(created_ids)}",
    )
    event_date = datetime.fromtimestamp(fields["starts_at"]).date().isoformat()
    entry_query = "&entry=memo" if fields["entry_type"] == "memo" else ""
    return RedirectResponse(f"/calendar?date={event_date}&saved=created{entry_query}", status_code=303)


@router.post("/calendar/events/{event_id}/update")
async def update_calendar_event_route(request: Request, event_id: str):
    user = user_from_session(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    event = get_calendar_event(event_id)
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")
    is_iam_admin = bool(iam_roles_for(user["id"]) & {IAM_SUPER_ADMIN_ROLE, IAM_ADMIN_ROLE})
    if not user_can_modify_event(user, event, is_iam_admin):
        raise HTTPException(status_code=403, detail="Forbidden")
    data = await request.form()
    if not verify_form_token(str(data.get("csrf_token", "")), f"calendar-{user['id']}"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    # IAM 管理者本來就能改任何人的事件（上面 user_can_modify_event 已經放
    # 行），這裡的可見範圍權限檢查不應該再因為他剛好沒有另外指派
    # calendar:admin 就把他擋下來——視同 admin 權限，跟「能不能改」這件
    # 事本身一致，不是兩套互相矛盾的門檻。一般使用者（含 calendar:user）
    # 走原本的權限判斷。
    calendar_role = "admin" if is_iam_admin else calendar_role_for(user["id"])
    fields, error = parse_event_form(
        data, calendar_role, user["department"], str(event["owner_user_id"]),
        require_recurrence_fields=False,
    )
    if error:
        return event_form_error_page(error)
    existing_entry_type = event.get("entry_type") or "event"
    if fields["entry_type"] != existing_entry_type:
        return event_form_error_page("事件與備忘錄不能直接互相轉換，請建立新的項目。")
    existing_attachment_count = len(event.get("attachments") or [])
    uploads, upload_error = await read_calendar_event_uploads(data, existing_attachment_count)
    if upload_error:
        return event_form_error_page(upload_error)
    update_calendar_event(
        event_id, fields["title"], fields["description"], fields["related_content"], fields["is_all_day"],
        fields["starts_at"], fields["ends_at"], fields["visibility"], fields["department"], fields["tag"],
        fields["status"], fields["due_on"], fields["reminder_days_before"],
    )
    save_calendar_event_resources(
        [event_id], str(user["id"]), fields["participants"], fields["links"], uploads,
        replace_existing=True,
    )
    old_participants = {
        (str(participant["user_id"]), participant["role"])
        for participant in (event.get("participants") or [])
    }
    new_participants = {
        (str(participant["user_id"]), participant["role"])
        for participant in fields["participants"]
    }
    notification_rules_changed = (
        event.get("status") != fields["status"]
        or event.get("due_on") != fields["due_on"]
        or event.get("reminder_days_before") != fields["reminder_days_before"]
        or old_participants != new_participants
    )
    if notification_rules_changed:
        delete_calendar_event_notifications([event_id])
    audit("calendar_event_update", True, request, user["username"], detail=f"event_id={event_id}, title={fields['title']}")
    event_date = datetime.fromtimestamp(fields["starts_at"]).date().isoformat()
    entry_query = "&entry=memo" if fields["entry_type"] == "memo" else ""
    return RedirectResponse(f"/calendar?date={event_date}&saved=updated{entry_query}", status_code=303)


@router.post("/calendar/events/{event_id}/delete")
async def delete_calendar_event_route(request: Request, event_id: str):
    user = user_from_session(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    event = get_calendar_event(event_id)
    if not event:
        return RedirectResponse("/calendar", status_code=303)
    is_iam_admin = bool(iam_roles_for(user["id"]) & {IAM_SUPER_ADMIN_ROLE, IAM_ADMIN_ROLE})
    if not user_can_modify_event(user, event, is_iam_admin):
        raise HTTPException(status_code=403, detail="Forbidden")
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), f"calendar-{user['id']}"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    with db() as conn:
        attachment_rows = conn.execute(
            "SELECT stored_name FROM calendar_event_attachments WHERE event_id=?", (event_id,)
        ).fetchall()
    stored_names = [row["stored_name"] for row in attachment_rows]
    delete_calendar_event(event_id)
    cleanup_calendar_attachment_files(stored_names)
    delete_calendar_event_notifications([event_id])
    audit("calendar_event_delete", True, request, user["username"], detail=f"event_id={event_id}, title={event['title']}")
    return RedirectResponse("/calendar", status_code=303)


@router.post("/calendar/events/series/{recurrence_group_id}/delete")
async def delete_calendar_event_series_route(request: Request, recurrence_group_id: str):
    """整批刪除同一次「重複行程」設定產生的所有事件——權限比照單筆刪除：
    自己是其中任一筆的建立者，或是 IAM 管理者。"""
    user = user_from_session(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    with db() as conn:
        series_events = conn.execute(
            "SELECT id, owner_user_id FROM calendar_events WHERE recurrence_group_id=?", (recurrence_group_id,)
        ).fetchall()
    if not series_events:
        return RedirectResponse("/calendar", status_code=303)
    is_iam_admin = bool(iam_roles_for(user["id"]) & {IAM_SUPER_ADMIN_ROLE, IAM_ADMIN_ROLE})
    is_owner = any(str(row["owner_user_id"]) == str(user["id"]) for row in series_events)
    if not (is_iam_admin or is_owner):
        raise HTTPException(status_code=403, detail="Forbidden")
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), f"calendar-{user['id']}"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    series_ids = [str(row["id"]) for row in series_events]
    with db() as conn:
        attachment_rows = conn.execute(
            "SELECT stored_name FROM calendar_event_attachments WHERE event_id = ANY(?::uuid[])",
            (series_ids,),
        ).fetchall()
    delete_calendar_event_series(recurrence_group_id)
    cleanup_calendar_attachment_files([row["stored_name"] for row in attachment_rows])
    delete_calendar_event_notifications(series_ids)
    audit(
        "calendar_event_delete_series", True, request, user["username"],
        detail=f"recurrence_group_id={recurrence_group_id}, count={len(series_events)}",
    )
    return RedirectResponse("/calendar", status_code=303)


@router.get("/calendar/attachments/{attachment_id}/download")
def download_calendar_attachment(attachment_id: str, request: Request):
    user = user_from_session(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    try:
        attachment_id = str(uuid.UUID(attachment_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Attachment not found") from exc
    with db() as conn:
        row = conn.execute(
            """
            SELECT attachment.*, event.owner_user_id, event.visibility, event.department,
                   event.entry_type
            FROM calendar_event_attachments attachment
            JOIN calendar_events event ON event.id=attachment.event_id
            WHERE attachment.id=?
            """,
            (attachment_id,),
        ).fetchone()
        participant = conn.execute(
            "SELECT 1 FROM calendar_event_participants WHERE event_id=? AND user_id=?",
            (row["event_id"], user["id"]),
        ).fetchone() if row else None
    if not row:
        raise HTTPException(status_code=404, detail="Attachment not found")
    is_admin = bool(iam_roles_for(user["id"]) & {IAM_SUPER_ADMIN_ROLE, IAM_ADMIN_ROLE})
    is_owner = str(row["owner_user_id"]) == str(user["id"])
    can_view = is_owner or (
        row["entry_type"] != "memo"
        and (
            is_admin
            or bool(participant)
            or row["visibility"] == "company"
            or (row["visibility"] == "department" and row["department"] == user["department"])
        )
    )
    if not can_view:
        raise HTTPException(status_code=404, detail="Attachment not found")
    stored_name = row["stored_name"]
    if not re.fullmatch(r"[0-9a-f-]+\.[a-z0-9]+", stored_name):
        raise HTTPException(status_code=404, detail="Attachment not found")
    path = CALENDAR_ATTACHMENT_DIR / stored_name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Attachment not found")
    return FileResponse(
        path, media_type="application/octet-stream", filename=row["original_name"],
        content_disposition_type="attachment",
    )


@router.post("/calendar/attachments/{attachment_id}/delete")
async def delete_calendar_attachment(attachment_id: str, request: Request):
    user = user_from_session(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    try:
        attachment_id = str(uuid.UUID(attachment_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Attachment not found") from exc
    with db() as conn:
        attachment = conn.execute(
            "SELECT * FROM calendar_event_attachments WHERE id=?", (attachment_id,)
        ).fetchone()
    if not attachment:
        return RedirectResponse("/calendar", status_code=303)
    event = get_calendar_event(str(attachment["event_id"]))
    is_admin = bool(iam_roles_for(user["id"]) & {IAM_SUPER_ADMIN_ROLE, IAM_ADMIN_ROLE})
    if not event or not user_can_modify_event(user, event, is_admin):
        raise HTTPException(status_code=403, detail="Forbidden")
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), f"calendar-{user['id']}"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    with db() as conn:
        conn.execute("DELETE FROM calendar_event_attachments WHERE id=?", (attachment_id,))
    cleanup_calendar_attachment_files([attachment["stored_name"]])
    audit(
        "calendar_event_attachment_delete", True, request, user["username"],
        detail=f"event_id={attachment['event_id']}, attachment={attachment['original_name']}",
    )
    event_date = datetime.fromtimestamp(event["starts_at"]).strftime("%Y-%m-%d")
    return RedirectResponse(f"/calendar?date={event_date}", status_code=303)
