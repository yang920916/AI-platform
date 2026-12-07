import calendar
import html
import json
import time
from datetime import date, datetime, timedelta
from typing import Optional
from iam.oauth_clients import notification_target_url
from iam.calendar_service import CALENDAR_ENTRY_TYPE_LABELS, EVENT_ATTACHMENT_MAX_COUNT, EVENT_DESCRIPTION_MAX_LENGTH, EVENT_LINK_MAX_COUNT, EVENT_PARTICIPANT_ROLE_LABELS, EVENT_RELATED_CONTENT_MAX_LENGTH, EVENT_STATUS_LABELS, EVENT_TAG_COLORS, EVENT_TAG_DEFAULT_LABELS, EVENT_TITLE_MAX_LENGTH, EVENT_VISIBILITY_LABELS


def month_calendar_html(
    event_markers: dict[str, list[str]],
    year: Optional[int] = None,
    month: Optional[int] = None,
    link_base: Optional[str] = None,
    agenda_html: str = "",
) -> str:
    """行事曆格子本體，/portal 歡迎卡片跟 /calendar 專頁共用——標出今天
    （只有瀏覽的月份真的是本月才會標，換到別的月份不會誤標），有事件
    的日期下方會顯示事件標記色；同一天最多顯示三種不同顏色。
    link_base 給 /portal 小工具用：日期跟月份標題都是連結，點了直接跳
    去 "{link_base}?date=YYYY-MM-DD"（/calendar 專頁），不在首頁彈視窗；
    留空給 /calendar 專頁自己用：日期是按鈕，交給 EVENT_MODAL_SCRIPT 的
    事件代理在原地開新增/編輯視窗。year/month 省略時預設當月。agenda_html
    只有 /portal 那張小卡片會傳（本週行程摘要，見 portal_week_agenda_html），
    直接接在格子下面、卡片內部往下長，不會蓋到旁邊的執行狀態小工具；
    /calendar 專頁自己另外有一張完整的「近期行程」卡片，這裡留空避免
    重複顯示。"""
    today = date.today()
    target_year = year if year is not None else today.year
    target_month = month if month is not None else today.month
    first_weekday, days_in_month = calendar.monthrange(target_year, target_month)
    # calendar.monthrange 的 first_weekday 是「週一=0」，這裡表頭用週日
    # 開頭（日一二三四五六，中文行事曆慣例），要換算成「週日=0」的空格數。
    leading_blanks = (first_weekday + 1) % 7
    cells = ['<span class="cal-cell cal-pad"></span>' for _ in range(leading_blanks)]
    is_current_month = target_year == today.year and target_month == today.month
    for day in range(1, days_in_month + 1):
        iso_date = date(target_year, target_month, day).isoformat()
        cell_class = "cal-cell cal-day"
        if is_current_month and day == today.day:
            cell_class += " cal-today"
        marker_tags = event_markers.get(iso_date, [])
        if marker_tags:
            cell_class += " cal-has-event"
        marker_html = ""
        if marker_tags:
            dots = "".join(
                f'<span class="cal-event-dot" style="--event-dot:{EVENT_TAG_COLORS[tag]}"></span>'
                for tag in marker_tags
            )
            marker_html = f'<span class="cal-event-dots" aria-hidden="true">{dots}</span>'
        day_html = f'<span class="cal-day-number">{day}</span>{marker_html}'
        if link_base is not None:
            cells.append(f'<a href="{link_base}?date={iso_date}" class="{cell_class}">{day_html}</a>')
        else:
            cells.append(f'<button type="button" class="{cell_class}" data-date="{iso_date}">{day_html}</button>')
    while len(cells) % 7 != 0:
        cells.append('<span class="cal-cell cal-pad"></span>')
    weekday_header = "".join(f'<span class="cal-weekday">{w}</span>' for w in "日一二三四五六")
    month_label = f"{target_year} 年 {target_month} 月"
    month_label_html = f'<a class="calendar-month" href="{link_base}">{month_label}</a>' if link_base is not None else f'<span class="calendar-month">{month_label}</span>'
    widget_id_attr = "" if link_base is not None else ' id="calendar-widget"'
    return f"""
    <div class="calendar-widget"{widget_id_attr} data-today="{today.isoformat()}">
      <div class="calendar-header">
        {month_label_html}
      </div>
      <div class="calendar-grid" id="calendar-grid">{weekday_header}{''.join(cells)}</div>
      {agenda_html}
    </div>
    """


def portal_week_agenda_html(events: list[dict], today: date) -> str:
    """/portal 歡迎卡片行事曆小工具底下的「本週行程」摘要——跟月曆格子
    同一張卡片、往下接在格子後面自然撐高，不是另外浮動的區塊，所以
    不會蓋到旁邊的執行狀態／天氣小工具。WELCOME_WIDGETS_CSS 讓整列
    卡片等高，最多仍只列 5 筆，避免行事曆把整列撐得太高；超過的用
    連結導去 /calendar 專頁的完整清單。"""
    weekday_labels = ["日", "一", "二", "三", "四", "五", "六"]
    if not events:
        return (
            '<div class="calendar-widget-agenda" id="calendar-widget-agenda">'
            '<div class="calendar-widget-agenda-title">本週行程</div>'
            '<p class="muted calendar-widget-agenda-empty">本週還沒有排定的行程。</p>'
            "</div>"
        )
    items = []
    for event in events[:5]:
        starts_dt = datetime.fromtimestamp(event["starts_at"])
        is_today = starts_dt.date() == today
        day_label = "今天" if is_today else f"週{weekday_labels[(starts_dt.weekday() + 1) % 7]}"
        time_label = "全天" if event["is_all_day"] else starts_dt.strftime("%H:%M")
        tag_color = EVENT_TAG_COLORS.get(event["tag"], "#9fa4d1")
        items.append(f"""
        <div class="calendar-widget-agenda-item{' is-today' if is_today else ''}">
          <span class="event-existing-tag-dot" style="background:{tag_color}"></span>
          <span class="calendar-widget-agenda-when">{html.escape(day_label)} {html.escape(time_label)}</span>
          <span class="calendar-widget-agenda-title-text">{html.escape(event['title'])}</span>
        </div>
        """)
    remaining = len(events) - 5
    more_html = f'<a class="calendar-widget-agenda-more" href="/calendar">還有 {remaining} 筆，查看全部 →</a>' if remaining > 0 else ""
    return f"""
    <div class="calendar-widget-agenda" id="calendar-widget-agenda">
      <div class="calendar-widget-agenda-title">本週行程</div>
      {"".join(items)}
      {more_html}
    </div>
    """


def portal_calendar_data_html(month_events: list[dict]) -> str:
    """/portal 小工具點日期用的唯讀事件資料——跟 event_modal_html 那份
    是分開的，這裡不需要 csrf／viewer_id／is_admin 那些跟建立/編輯有關
    的欄位，純粹給 PORTAL_CALENDAR_SCRIPT 查「這天有哪些事件」而已，
    不會、也不能拿去送新增/刪除的請求。"""
    events_json = events_json_for_embed(month_events)
    return f'<script type="application/json" id="portal-calendar-data" data-tag-colors="{html.escape(json.dumps(EVENT_TAG_COLORS))}">{events_json}</script>'


# /portal 小工具點日期——原地把「本週行程」那個區塊換成「這天的行程」，
# 不像 /calendar 頁面點日期會滑出完整的新增/編輯面板：這裡只是想快速
# 看一眼某天有沒有事件，不需要離開儀表板，也不需要唯讀以外的功能。
PORTAL_CALENDAR_SCRIPT = """<script>
(function () {
    var dataEl = document.getElementById('portal-calendar-data');
    var calendarWidget = document.getElementById('calendar-widget');
    var agendaBox = document.getElementById('calendar-widget-agenda');
    if (!dataEl || !calendarWidget || !agendaBox) { return; }
    var events = JSON.parse(dataEl.textContent);
    var tagColors = JSON.parse(dataEl.dataset.tagColors || '{}');
    var todayIso = calendarWidget.dataset.today;
    var selected = null;  // 使用者點過的日期；首頁自動更新時要保留這一天的內容，不能被「本週行程」蓋回去

    function escapeHtml(text) {
        var div = document.createElement('div');
        div.textContent = text == null ? '' : String(text);
        return div.innerHTML;
    }

    function renderDay(dateStr) {
        selected = dateStr;
        var dayEvents = events.filter(function (ev) { return ev.start_date <= dateStr && ev.end_date >= dateStr; });
        var titleText = dateStr === todayIso ? '今天的事件與備忘錄' : (dateStr + ' 的事件與備忘錄');
        var bodyHtml;
        if (dayEvents.length === 0) {
            bodyHtml = '<p class="muted calendar-widget-agenda-empty">這天還沒有事件或備忘錄。</p>';
        } else {
            bodyHtml = ['memo', 'event'].map(function (entryType) {
                var groupItems = dayEvents.filter(function (ev) { return (ev.entry_type || 'event') === entryType; });
                if (!groupItems.length) { return ''; }
                var groupLabel = entryType === 'memo' ? '私人備忘錄' : '共用事件';
                var rows = groupItems.map(function (ev) {
                    var timeLabel = entryType === 'memo' ? '備忘' : (ev.is_all_day ? '全天' : (ev.start_time + '–' + ev.end_time));
                    var color = tagColors[ev.tag] || '#9fa4d1';
                    return '<div class="calendar-widget-agenda-item">' +
                        '<span class="event-existing-tag-dot" style="background:' + color + '"></span>' +
                        '<span class="calendar-widget-agenda-when">' + escapeHtml(timeLabel) + '</span>' +
                        '<span class="calendar-widget-agenda-title-text">' + escapeHtml(ev.title) + '</span>' +
                        '</div>';
                }).join('');
                return '<div class="calendar-widget-agenda-group-title">' + groupLabel + '</div>' + rows;
            }).join('');
        }
        agendaBox.innerHTML = '<div class="calendar-widget-agenda-title">' + escapeHtml(titleText) + '</div>' + bodyHtml;
    }

    calendarWidget.addEventListener('click', function (e) {
        var dayButton = e.target.closest('.cal-day');
        if (!dayButton) { return; }
        renderDay(dayButton.dataset.date);
    });

    // 首頁自動更新（iam/portal_live.py）換了新資料時呼叫：點過某一天就用新資料重畫那一天，
    // 沒點過就換成新的「本週行程」。
    window.portalCalendarRefresh = function (dataText, agendaInnerHtml) {
        try { events = JSON.parse(dataText); } catch (e) { return; }
        if (selected) { renderDay(selected); } else if (agendaInnerHtml != null) { agendaBox.innerHTML = agendaInnerHtml; }
    };
})();
</script>"""


CALENDAR_WIDGET_CSS = """
.calendar-widget{background:rgba(255,255,255,.08);backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);border:1px solid rgba(255,255,255,.22);border-radius:18px;padding:18px 20px;min-width:0}
.calendar-header{margin-bottom:12px}
.calendar-month{font-size:14px;font-weight:800;color:#ffffff;white-space:nowrap;text-decoration:none}
a.calendar-month{cursor:pointer}
a.calendar-month:hover{color:#f0b86e}
.calendar-grid{display:grid;grid-template-columns:repeat(7,1fr);gap:3px;text-align:center}
.cal-weekday{font-size:10px;font-weight:800;color:rgba(255,255,255,.55);padding-bottom:6px}
.cal-cell{font-size:12px;color:rgba(255,255,255,.88);padding:6px 0;border-radius:8px}
.cal-pad{visibility:hidden}
button.cal-day{border:0;background:transparent;font-family:inherit;position:relative;margin:0;cursor:pointer}
a.cal-day{display:block;text-decoration:none;color:rgba(255,255,255,.88);position:relative;cursor:pointer}
button.cal-day:hover,a.cal-day:hover{background:rgba(255,255,255,.16)}
.cal-cell.cal-today{background:#ffffff;color:#b8500b;font-weight:800;box-shadow:0 4px 14px rgba(0,0,0,.22)}
.cal-cell.cal-today:hover{background:#ffffff}
.cal-event-dots{position:absolute;bottom:2px;left:50%;transform:translateX(-50%);display:flex;align-items:center;justify-content:center;gap:2px;pointer-events:none}
.cal-event-dot{display:block;width:4px;height:4px;border-radius:50%;background:var(--event-dot,#eb670e);box-shadow:0 0 0 1px rgba(15,18,50,.18)}
.event-existing-tag-dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:4px;vertical-align:middle;flex-shrink:0}
.calendar-widget-agenda{margin-top:16px;padding-top:14px;border-top:1px solid rgba(255,255,255,.14)}
.calendar-widget-agenda-title{font-size:11px;font-weight:800;color:rgba(255,255,255,.6);text-transform:uppercase;letter-spacing:.04em;margin-bottom:8px}
.calendar-widget-agenda-group-title{margin:9px 0 2px;color:#ffe0c7;font-size:10px;font-weight:800}
.calendar-widget-agenda-item{display:flex;align-items:center;gap:6px;padding:5px 0;font-size:12px;color:rgba(255,255,255,.88)}
.calendar-widget-agenda-item.is-today .calendar-widget-agenda-when{color:#ffffff}
.calendar-widget-agenda-when{color:rgba(255,255,255,.6);font-weight:700;white-space:nowrap;flex-shrink:0}
.calendar-widget-agenda-title-text{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.calendar-widget-agenda-empty{font-size:12px;margin:0}
.calendar-widget-agenda-more{display:block;margin-top:8px;font-size:11px;color:#f0b86e;text-decoration:none;font-weight:700}
.calendar-widget-agenda-more:hover{color:#ffffff}
"""


def events_json_for_embed(events: list[dict], request=None) -> str:
    """把這個月看得到的事件整批轉成一段 JSON，直接嵌進頁面（<script
    type="application/json">），點日期開新增/編輯視窗時純前端從這份
    資料篩選當天的事件，不用另外開一支 API 讓瀏覽器再打一次。
    replace("</","<\\/") 是防止事件標題／敘述裡剛好包含 "</script>"
    字樣時提前把這個 <script> 標籤截斷，這是嵌 JSON 進 HTML 的標準防護。"""
    payload = []
    for event in events:
        starts_dt = datetime.fromtimestamp(event["starts_at"])
        ends_dt = datetime.fromtimestamp(event["ends_at"])
        payload.append(
            {
                "id": str(event["id"]),
                "start_date": starts_dt.strftime("%Y-%m-%d"),
                "end_date": ends_dt.strftime("%Y-%m-%d"),
                "title": event["title"],
                "entry_type": event.get("entry_type") or "event",
                "entry_type_label": CALENDAR_ENTRY_TYPE_LABELS.get(event.get("entry_type") or "event", "事件"),
                "description": event["description"] or "",
                "related_content": event.get("related_content") or "",
                "is_all_day": bool(event["is_all_day"]),
                "start_time": starts_dt.strftime("%H:%M"),
                "end_time": ends_dt.strftime("%H:%M"),
                "visibility": event["visibility"],
                "visibility_label": EVENT_VISIBILITY_LABELS.get(event["visibility"], event["visibility"]),
                "department": event["department"] or "",
                "tag": event["tag"],
                "tag_label": EVENT_TAG_DEFAULT_LABELS.get(event["tag"], event["tag"]),
                "status": event.get("status") or "in_progress",
                "status_label": EVENT_STATUS_LABELS.get(event.get("status") or "in_progress", event.get("status") or ""),
                "due_on": event["due_on"].isoformat() if event.get("due_on") else "",
                "reminder_days_before": event.get("reminder_days_before"),
                "recurrence_group_id": str(event["recurrence_group_id"]) if event.get("recurrence_group_id") else "",
                "owner_id": str(event["owner_user_id"]),
                "owner_display_name": event["owner_display_name"],
                # 下游系統（例如管理部 TODO）自動建立的項目：只能看，不能在這裡改或刪。
                "source_label": event.get("source_label") or "",
                "source_url": (
                    notification_target_url(request, event["source_client_id"], event.get("source_path"))
                    if request is not None and event.get("source_client_id") else None
                ) or "",
                "participants": [
                    {
                        **participant,
                        "user_id": str(participant["user_id"]),
                        "role_label": EVENT_PARTICIPANT_ROLE_LABELS.get(participant["role"], participant["role"]),
                    }
                    for participant in (event.get("participants") or [])
                ],
                "links": [
                    {"id": str(link["id"]), "url": link["url"]}
                    for link in (event.get("links") or [])
                ],
                "attachments": [
                    {
                        "id": str(attachment["id"]),
                        "original_name": attachment["original_name"],
                        "size_bytes": int(attachment["size_bytes"]),
                        "download_url": f"/calendar/attachments/{attachment['id']}/download",
                    }
                    for attachment in (event.get("attachments") or [])
                ],
            }
        )
    return json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")


def toggle_switch_html(input_id: str, name: str, label: str, container_id: str = "") -> str:
    """開關樣式的核取方塊（滑動小圓點那種），取代原生 checkbox+label——
    原生 checkbox 搭配 flex label 在窄欄位裡會被壓成一格一個字的直排，
    自己刻一個固定尺寸的軌道＋圓點，不會有這個問題。checkbox 本身還是
    真正的 <input type=checkbox>（只是視覺上完全用旁邊的 span 蓋掉），
    所以既有的 JS（.checked／change 事件）完全不用改。"""
    container_attr = f' id="{container_id}"' if container_id else ""
    return f"""
    <div class="event-toggle-row"{container_attr}>
      <span class="event-toggle-label">{html.escape(label)}</span>
      <label class="event-toggle-switch">
        <input type="checkbox" id="{input_id}" name="{name}">
        <span class="event-toggle-track"><span class="event-toggle-thumb"></span></span>
      </label>
    </div>
    """


def tag_picker_html() -> str:
    """標記顏色選擇器——五個可以點的色塊（radio 偽裝成圓點），伺服器只
    存顏色代碼，不帶語意；每個色塊底下的文字放在 .tag-text[data-tag=...]
    裡，讓 EVENT_MODAL_SCRIPT 的 applyCustomTagLabels() 可以直接用使用者
    在圖例卡片自訂的文字覆蓋預設的顏色名稱，跟其他地方（近期行程、既有
    事件卡片）共用同一套機制。"""
    swatches = []
    for index, (color, hex_value) in enumerate(EVENT_TAG_COLORS.items()):
        checked = " checked" if index == 1 else ""  # 預設橘色（品牌色）
        default_label = html.escape(EVENT_TAG_DEFAULT_LABELS[color])
        swatches.append(f"""
        <label class="event-tag-swatch" style="--swatch-color:{hex_value}" title="{default_label}">
          <input type="radio" name="tag" value="{color}"{checked}>
          <span class="event-tag-dot"></span>
          <span class="event-tag-name tag-text" data-tag="{color}">{default_label}</span>
        </label>
        """)
    return f'<div class="event-tag-picker" id="event-tag-picker">{"".join(swatches)}</div>'


def tag_default_labels_data_html() -> str:
    """TAG_LEGEND_SCRIPT 讀顏色預設名稱用的隱藏資料元素——凡是頁面上可能
    出現 .tag-text[data-tag] 的地方（事件面板的標記色塊、/calendar/settings
    的圖例卡片）都要放這個，不綁在任何特定卡片上，因為兩個頁面不一定
    同時都有事件面板或圖例卡片。"""
    return f'<span id="tag-default-labels-data" hidden data-labels="{html.escape(json.dumps(EVENT_TAG_DEFAULT_LABELS))}"></span>'


def event_people_picker_html(users: list[dict], viewer_id: str, role: str) -> str:
    rows = []
    for order, user in enumerate(users):
        if str(user["id"]) == str(viewer_id):
            continue
        display_name = str(user["legal_name"] or user["display_name"] or user["username"])
        department = str(user["department"] or "未設定部門")
        search_text = f"{display_name} {user['username']} {department}".lower()
        rows.append(f"""
        <label class="event-person-option" data-person-search="{html.escape(search_text)}" data-original-order="{order}" data-user-id="{html.escape(str(user['id']))}">
          <input type="checkbox" name="{role}_ids" value="{html.escape(str(user['id']))}">
          <span><strong>{html.escape(display_name)}</strong><small>{html.escape(str(user['username']))}｜{html.escape(department)}</small></span>
        </label>
        """)
    empty_html = '<p class="event-person-empty">目前沒有其他可加入的有效帳號。</p>' if not rows else ""
    return f"""
    <div class="event-people-group" data-people-role="{role}">
      <input type="search" class="event-person-search" placeholder="搜尋姓名、帳號或部門" aria-label="搜尋{EVENT_PARTICIPANT_ROLE_LABELS[role]}">
      <div class="event-person-options">{''.join(rows)}{empty_html}</div>
    </div>
    """


def event_modal_html(
    csrf: str,
    department_options: list[str],
    events_json: str,
    is_admin: bool,
    viewer_id: str,
    calendar_role: Optional[str],
    viewer_department: Optional[str],
    user_choices: list[dict],
) -> str:
    """新增/編輯行程視窗——欄位順序照規劃：標題、敘述、參與與可見範圍（依
    calendar_role 限制選項：admin 可指定任何部門或公司全部人，user 只能
    私人或自己部門，兩者皆非則整個表單不顯示，只留看得到的既有事件）、
    全天事件開關、開始/結束時間（同日事件預設只需選一次日期，跨日才顯示
    結束日期）、標記（純顏色，意義由使用者自訂）、設為重複行程開關（只
    在新增時顯示，選了才出現頻率＋結束日期）。"""
    if calendar_role == "admin":
        department_option_html = "".join(f'<option value="{html.escape(d)}">{html.escape(d)}</option>' for d in department_options)
        visibility_options_html = (
            '<option value="private">不額外開放（僅負責人與參與名單）</option>'
            '<option value="department">另外開放給指定部門</option>'
            '<option value="company">另外開放給公司全部人</option>'
        )
        department_field_html = f"""
        <div id="event-department-field" style="display:none">
          <label for="event-department">部門</label>
          <select id="event-department" name="department">{department_option_html}</select>
        </div>
        """
    elif calendar_role == "user" and viewer_department:
        visibility_options_html = (
            '<option value="private">不額外開放（僅負責人與參與名單）</option>'
            f'<option value="department">另外開放給 {html.escape(viewer_department)}</option>'
        )
        department_field_html = f'<input type="hidden" name="department" value="{html.escape(viewer_department)}">'
    else:
        # calendar:user 但自己沒有部門資料，或完全沒有行事曆權限（後者
        # 整個表單都不顯示，見下面），只能建立私人事件。
        visibility_options_html = '<option value="private">不額外開放（僅負責人與參與名單）</option>'
        department_field_html = ""

    can_create_event = calendar_role is not None
    initial_entry_type = "event" if can_create_event else "memo"
    event_tab_disabled = "" if can_create_event else " disabled"
    event_tab_title = "" if can_create_event else ' title="你目前沒有建立共用事件的權限"'
    form_html = f"""
        <form method="post" action="/calendar/events" id="event-form" enctype="multipart/form-data" data-can-create-event={"1" if can_create_event else "0"}>
          <input type="hidden" name="csrf_token" value="{html.escape(csrf)}">
          <input type="hidden" name="entry_type" id="event-entry-type" value="{initial_entry_type}">
          <div class="entry-type-switch" id="entry-type-switch" role="tablist" aria-label="新增項目類型">
            <button type="button" class="entry-type-tab" data-entry-type="event" role="tab" aria-selected="false"{event_tab_disabled}{event_tab_title}>事件</button>
            <button type="button" class="entry-type-tab" data-entry-type="memo" role="tab" aria-selected="false">備忘錄</button>
          </div>
          <p class="entry-type-help" id="entry-type-help"></p>
          <label for="event-title" id="event-title-label">標題</label>
          <input id="event-title" name="title" maxlength="{EVENT_TITLE_MAX_LENGTH}" required>
          <label for="event-description" id="event-description-label">敘述</label>
          <textarea id="event-description" name="description" rows="3" maxlength="{EVENT_DESCRIPTION_MAX_LENGTH}" placeholder="選填"></textarea>
          <div class="event-owner-note entry-event-only"><span>主要負責人</span><strong id="event-owner-name">你（事件建立者）</strong></div>
          <label for="event-status">狀態</label>
          <select id="event-status" name="status">
            <option value="in_progress">進行中</option>
            <option value="completed">已完成</option>
            <option value="cancelled">取消</option>
          </select>
          <fieldset class="event-access-section entry-event-only">
            <legend>參與與可見範圍</legend>
            <p class="event-access-intro">主要負責人、已勾選的協助者與關注者一定看得到，也會收到到期與提醒通知。</p>
            <details class="event-people-details">
              <summary>加入協助者</summary>
              <p>協助者會列在參與名單，並收到到期與提醒通知。</p>
              {event_people_picker_html(user_choices, viewer_id, "collaborator")}
            </details>
            <details class="event-people-details">
              <summary>加入關注者</summary>
              <p>關注者可以查看進度並收到通知，但不會成為主要負責人。</p>
              {event_people_picker_html(user_choices, viewer_id, "watcher")}
            </details>
            <label for="event-visibility">其他可查看對象</label>
            <select id="event-visibility" name="visibility">{visibility_options_html}</select>
            {department_field_html}
            <p class="event-visibility-hint" id="event-visibility-hint">未加入參與名單的其他人不會收到通知。</p>
          </fieldset>
          <div class="entry-event-only">{toggle_switch_html("event-all-day", "is_all_day", "全天事件")}</div>
          <fieldset class="event-schedule entry-event-only" id="event-schedule">
            <legend>日期與時間</legend>
            <div class="event-time-point is-start">
              <div class="event-time-point-head"><span class="event-time-index">1</span><strong>開始</strong></div>
              <div class="event-time-controls">
                <div><label for="event-start-date">日期</label><input id="event-start-date" name="start_date" type="date" required></div>
                <div id="event-start-time-field"><label for="event-start-time">時間</label><input id="event-start-time" name="start_time" type="time" step="300" required></div>
              </div>
            </div>
            <div class="event-time-connector" aria-hidden="true"><span></span></div>
            <div class="event-time-point is-end" id="event-end-point">
              <div class="event-time-point-head"><span class="event-time-index">2</span><strong>結束</strong></div>
              <div class="event-time-controls">
                <div id="event-end-date-field"><label for="event-end-date">日期</label><input id="event-end-date" name="end_date" type="date" required></div>
                <div id="event-end-time-field"><label for="event-end-time">時間</label><input id="event-end-time" name="end_time" type="time" step="300" required></div>
              </div>
            </div>
            <label class="event-multi-day-toggle" for="event-spans-days">
              <input id="event-spans-days" type="checkbox">
              <span>這是跨日／多日行程</span>
            </label>
            <div class="event-duration-row" id="event-duration-row">
              <span>快速設定</span>
              <div class="event-duration-options">
                <button type="button" data-duration-minutes="30">30 分鐘</button>
                <button type="button" data-duration-minutes="60">1 小時</button>
                <button type="button" data-duration-minutes="120">2 小時</button>
              </div>
            </div>
            <p class="event-time-summary" id="event-time-summary" role="status" aria-live="polite"></p>
          </fieldset>
          <fieldset class="event-memo-schedule entry-memo-only" id="event-memo-schedule" hidden>
            <legend>備忘日期</legend>
            <label for="event-memo-date">要提醒自己的日期</label>
            <input id="event-memo-date" name="memo_date" type="date">
            <label for="event-memo-reminder-days">需要提前提醒嗎？</label>
            <input id="event-memo-reminder-days" name="memo_reminder_days_before" type="number" min="0" max="365" step="1" placeholder="留白代表只在當天提醒">
            <p>備忘錄只有你看得到，當天會出現在系統總覽日期卡片與通知中心。</p>
          </fieldset>
          <fieldset class="event-task-schedule entry-event-only">
            <legend>到期與提醒</legend>
            <label for="event-due-on">到期日</label>
            <input id="event-due-on" name="due_on" type="date">
            <label for="event-reminder-days">提前幾天提醒</label>
            <input id="event-reminder-days" name="reminder_days_before" type="number" min="0" max="365" step="1" placeholder="留白代表不提前提醒">
            <p>到期當天仍會在系統總覽的通知中心顯示。</p>
          </fieldset>
          <label>標記顏色</label>
          {tag_picker_html()}
          <label for="event-related-content">相關資訊</label>
          <textarea id="event-related-content" name="related_content" rows="3" maxlength="{EVENT_RELATED_CONTENT_MAX_LENGTH}" placeholder="可輸入說明、備註或貼上 https:// 連結；網址會自動變成可點擊連結"></textarea>
          <p class="event-field-hint">內容會依輸入自動增高；每筆項目最多辨識 {EVENT_LINK_MAX_COUNT} 個網址。</p>
          <label for="event-attachments">附件</label>
          <input id="event-attachments" name="attachments" type="file" multiple accept=".pdf,.doc,.docx,.xls,.xlsx,.csv,.txt,.md,.ppt,.pptx,.jpg,.jpeg,.png,.webp,.gif,.zip">
          <p class="event-field-hint">每個項目最多 {EVENT_ATTACHMENT_MAX_COUNT} 個附件，單檔不超過 10 MB；編輯時選擇的新檔會加入既有附件。</p>
          <div id="event-recurring-section" class="entry-event-only">
            {toggle_switch_html("event-is-recurring", "is_recurring", "設為重複行程")}
            <div id="event-recurrence-fields" style="display:none">
              <label for="event-recurrence-frequency">重複頻率</label>
              <select id="event-recurrence-frequency" name="recurrence_frequency">
                <option value="daily">每天</option>
                <option value="weekly" selected>每週</option>
                <option value="monthly">每月</option>
              </select>
              <label for="event-recurrence-until">重複到（含當天）</label>
              <input id="event-recurrence-until" name="recurrence_until" type="date">
            </div>
          </div>
          <button type="submit" id="event-form-submit">新增事件</button>
        </form>
        <form method="post" action="" id="event-delete-series-form" style="display:none">
          <input type="hidden" name="csrf_token" value="{html.escape(csrf)}">
          <button type="submit" class="button secondary">刪除整個重複系列</button>
        </form>
        """
    # 所有登入者都能新增自己的備忘錄；只有具備 calendar:user/admin 的人
    # 才能切到事件。表單預設收合，避免既有項目被長表單擠出可視範圍。
    add_button_html = '<button type="button" class="event-add-btn" id="event-add-btn">＋ 新增事件／備忘錄</button>'
    form_section_html = f'<div id="event-form-wrapper" style="display:none">{form_html}</div>'

    return f"""
    <script type="application/json" id="calendar-events-data" data-csrf="{html.escape(csrf)}" data-viewer-id="{html.escape(viewer_id)}" data-is-admin="{"1" if is_admin else "0"}" data-tag-colors="{html.escape(json.dumps(EVENT_TAG_COLORS))}">{events_json}</script>
    {tag_default_labels_data_html()}
    <div class="event-modal" id="event-modal" role="dialog" aria-modal="true" aria-hidden="true">
      <div class="event-modal-card">
        <div class="event-modal-header">
          <h3 id="event-modal-title">行程</h3>
          <button type="button" class="event-modal-close" id="event-modal-close" aria-label="關閉">關閉</button>
        </div>
        <div id="event-modal-existing"></div>
        {add_button_html}
        {form_section_html}
      </div>
    </div>
    """


EVENT_MODAL_CSS = """
.event-modal{display:none;position:fixed;inset:0;z-index:60;pointer-events:none}
.event-modal.open{display:block}
.event-modal-card{pointer-events:auto;position:fixed;top:0;right:0;bottom:0;width:420px;max-width:92vw;overflow-y:auto;background:#171b4a;border-left:1px solid rgba(255,255,255,.14);box-shadow:-24px 0 60px rgba(0,0,0,.5);padding:26px;transform:translateX(100%);transition:transform .25s ease}
.event-modal.open .event-modal-card{transform:translateX(0)}
.event-modal-header{display:flex;justify-content:space-between;align-items:center;margin-bottom:18px}
.event-modal-header h3{margin:0;font-size:17px;color:#ffffff}
.event-modal-close{background:transparent;border:0;color:#9fa4d1;font-size:18px;cursor:pointer;padding:4px;line-height:1}
.event-modal-close:hover{color:#ffffff}
.calendar-save-toast{position:fixed;top:92px;right:24px;z-index:90;max-width:min(360px,calc(100vw - 32px));padding:12px 16px;border:1px solid rgba(85,214,139,.42);border-radius:12px;background:rgba(20,67,49,.96);box-shadow:0 14px 36px rgba(0,0,0,.36);color:#d9ffe7;font-size:13px;font-weight:800;opacity:0;transform:translateY(-8px);transition:opacity .18s ease,transform .18s ease;pointer-events:none}
.calendar-save-toast.is-visible{opacity:1;transform:translateY(0)}
.entry-type-switch{display:grid;grid-template-columns:1fr 1fr;gap:4px;margin:2px 0 8px;padding:4px;border:1px solid rgba(255,255,255,.12);border-radius:12px;background:rgba(8,10,32,.38)}
#event-form .entry-type-tab{width:100%;margin:0;padding:9px 10px;border:0;border-radius:8px;background:transparent;color:#9fa4d1;font-size:12px;font-weight:800;box-shadow:none;cursor:pointer}
#event-form .entry-type-tab.is-active{background:linear-gradient(135deg,rgba(235,103,14,.95),rgba(184,80,11,.95));color:#ffffff}
#event-form .entry-type-tab:disabled{cursor:not-allowed;opacity:.38}
.entry-type-help{min-height:34px;margin:0 2px 12px;color:#aeb3d2;font-size:11px;line-height:1.55}
.entry-event-only[hidden],.entry-memo-only[hidden]{display:none!important}
#event-form[data-can-create-event="0"] .entry-event-only{display:none}
.event-existing-card{background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.1);border-radius:12px;padding:12px 14px;margin-bottom:10px}
.event-existing-card.is-memo{border-color:rgba(240,184,110,.26);background:rgba(240,184,110,.055)}
.event-existing-card.is-highlighted{border-color:rgba(235,103,14,.58);box-shadow:0 0 0 3px rgba(235,103,14,.12)}
.event-existing-head{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:4px}
.event-existing-title{font-weight:750;color:#ffffff;font-size:14px}
.event-existing-visibility{font-size:11px;color:#eb670e;background:rgba(235,103,14,.14);padding:2px 8px;border-radius:999px;white-space:nowrap;flex-shrink:0}
.event-entry-type-badge{font-size:11px;font-weight:800;color:#f0b86e;background:rgba(240,184,110,.13);border:1px solid rgba(240,184,110,.22);padding:2px 8px;border-radius:999px;white-space:nowrap}
.event-existing-badges{display:flex;align-items:center;gap:6px;flex-wrap:wrap;justify-content:flex-end}
.event-status-badge{font-size:11px;font-weight:800;padding:3px 8px;border-radius:999px;white-space:nowrap;background:rgba(79,140,255,.14);color:#9fc1ff;border:1px solid rgba(79,140,255,.24)}
.event-status-badge.is-completed{background:rgba(59,165,92,.15);color:#8fe0a7;border-color:rgba(59,165,92,.3)}
.event-status-badge.is-cancelled{background:rgba(229,72,77,.12);color:#ffaaaa;border-color:rgba(229,72,77,.24)}
.event-existing-time{font-size:12px;color:#9fa4d1}
.event-existing-desc{font-size:12px;color:#c7cae3;margin-top:6px;white-space:pre-wrap}
.event-existing-meta{font-size:12px;color:#b9bdd8;margin-top:7px;line-height:1.6}
.event-existing-resources{display:flex;flex-wrap:wrap;gap:7px;margin-top:9px}
.event-related-content{width:100%;padding:9px 10px;border-radius:9px;background:rgba(255,255,255,.045);border:1px solid rgba(255,255,255,.09);color:#c7cae3;font-size:12px;line-height:1.6;white-space:pre-wrap;overflow-wrap:anywhere}
.event-related-content a{color:#f0b86e;text-decoration:underline;text-underline-offset:2px}
.event-resource-link{display:inline-flex;align-items:center;gap:5px;max-width:100%;padding:5px 8px;border-radius:8px;background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.1);color:#f0b86e;text-decoration:none;font-size:11px}
.event-resource-link span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.event-attachment-row{display:flex;align-items:center;gap:5px;max-width:100%}
.event-attachment-delete{width:auto!important;margin:0!important;padding:5px 7px!important;border-radius:8px!important;background:rgba(229,72,77,.12)!important;border:1px solid rgba(229,72,77,.28)!important;color:#ffaaaa!important;font-size:11px!important}
.event-existing-actions{display:flex;gap:8px;margin-top:8px}
.event-existing-actions button{width:auto;margin:0;padding:6px 12px;font-size:12px;border-radius:8px;box-shadow:none}
.event-edit-btn{background:rgba(255,255,255,.08);color:#ffffff;border:1px solid rgba(255,255,255,.14)}
.event-delete-btn{background:rgba(163,38,61,.85);color:#ffffff;border:0}
.event-existing-empty{padding:10px 2px 18px;font-size:13px}
#event-form label,#event-delete-series-form label{display:block;margin:14px 0 6px;font-size:13px;font-weight:650;color:#dcdff2}
#event-form input,#event-form select,#event-form textarea{width:100%;padding:10px 12px;border:1px solid rgba(255,255,255,.14);border-radius:10px;background:rgba(8,10,32,.45);color:#ffffff;font-size:14px;outline:none;font-family:inherit}
#event-form textarea{resize:vertical}
#event-form #event-related-content{resize:none;overflow-y:hidden;min-height:88px;line-height:1.55}
#event-form input:focus,#event-form select:focus,#event-form textarea:focus{border-color:#eb670e;box-shadow:0 0 0 3px rgba(235,103,14,.22)}
#event-form select{appearance:none;-webkit-appearance:none;-moz-appearance:none;cursor:pointer;padding-right:36px;background-repeat:no-repeat;background-position:right 14px center;background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='10' height='6'%3E%3Cpath d='M1 1l4 4 4-4' stroke='%239fa4d1' stroke-width='1.6' fill='none' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E")}
#event-form input[type="date"],#event-form input[type="time"]{min-height:46px;color-scheme:dark;cursor:pointer;font-variant-numeric:tabular-nums}
#event-form input[type="date"]::-webkit-calendar-picker-indicator,#event-form input[type="time"]::-webkit-calendar-picker-indicator{cursor:pointer;opacity:.82;transform:scale(1.15)}
.event-owner-note{display:flex;align-items:center;justify-content:space-between;gap:12px;margin:15px 0 4px;padding:11px 12px;border-radius:10px;background:rgba(235,103,14,.08);border:1px solid rgba(235,103,14,.2);font-size:12px;color:#9fa4d1}
.event-owner-note strong{color:#fff}
.event-access-section{margin:15px 0 4px;padding:13px;border:1px solid rgba(255,255,255,.12);border-radius:12px;background:rgba(8,10,32,.22)}
#event-form .event-access-section legend{padding:0 7px;color:#f0b86e;font-size:12px;font-weight:800}
.event-access-intro,.event-visibility-hint{margin:2px 1px 10px;color:#b8bdd9;font-size:11px;line-height:1.6}
#event-form .event-access-section>label{margin-top:13px}
.event-visibility-hint{margin-top:7px;color:#9297bf}
.event-people-details{margin-top:12px;border:1px solid rgba(255,255,255,.11);border-radius:11px;background:rgba(255,255,255,.035);overflow:hidden}
.event-people-details summary{padding:11px 12px;cursor:pointer;color:#dcdff2;font-size:13px;font-weight:750}
.event-people-details>p{margin:0;padding:0 12px 9px;color:#9fa4d1;font-size:11px;line-height:1.5}
.event-people-group{padding:0 10px 11px}
#event-form .event-person-search{padding:8px 10px;font-size:12px}
.event-person-options{max-height:170px;overflow-y:auto;margin-top:7px;border-radius:8px}
#event-form .event-person-option{display:flex;align-items:center;gap:9px;margin:0;padding:8px;border-radius:8px;cursor:pointer;color:#fff;font-size:12px}
#event-form .event-person-option:hover{background:rgba(255,255,255,.06)}
#event-form .event-person-option.is-selected{background:rgba(235,103,14,.1)}
#event-form .event-person-option[hidden]{display:none}
#event-form .event-person-option input{width:16px;height:16px;margin:0;padding:0;accent-color:#eb670e;flex:none}
.event-person-option span{display:flex;min-width:0;flex-direction:column;gap:2px}
.event-person-option strong,.event-person-option small{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.event-person-option small{color:#9297bf;font-size:10px}
.event-person-empty{margin:8px;color:#9297bf;font-size:11px}
.event-task-schedule{margin:15px 0 4px;padding:13px;border:1px solid rgba(255,255,255,.12);border-radius:12px;background:rgba(8,10,32,.22)}
.event-memo-schedule{margin:15px 0 4px;padding:13px;border:1px solid rgba(240,184,110,.24);border-radius:12px;background:rgba(240,184,110,.055)}
#event-form .event-task-schedule legend,#event-form .event-memo-schedule legend{padding:0 7px;color:#f0b86e;font-size:12px;font-weight:800}
#event-form .event-task-schedule label,#event-form .event-memo-schedule label{margin-top:8px}
.event-task-schedule p,.event-memo-schedule p,.event-field-hint{margin:7px 2px 0;color:#9297bf;font-size:11px;line-height:1.5}
.event-schedule{margin:18px 0 4px;padding:14px;border:1px solid rgba(255,255,255,.12);border-radius:14px;background:rgba(8,10,32,.26)}
#event-form .event-schedule legend{padding:0 8px;color:#f0b86e;font-size:12px;font-weight:800;letter-spacing:.04em}
.event-time-point{padding:13px;border-radius:12px;background:rgba(255,255,255,.045);border:1px solid rgba(255,255,255,.08)}
.event-time-point[hidden]{display:none}
.event-time-point-head{display:flex;align-items:center;gap:8px;margin-bottom:10px;color:#ffffff;font-size:13px}
.event-time-index{display:grid;place-items:center;width:23px;height:23px;border-radius:50%;background:rgba(235,103,14,.18);border:1px solid rgba(235,103,14,.42);color:#f0b86e;font-size:11px;font-weight:850}
.event-time-controls{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(110px,.75fr);gap:10px}
#event-form .event-time-controls label{margin:0 0 5px;color:#9fa4d1;font-size:11px;font-weight:700}
.event-time-connector{height:16px;margin-left:24px;border-left:1px dashed rgba(235,103,14,.5)}
.event-time-connector span{display:none}
#event-form .event-multi-day-toggle{display:flex;align-items:center;gap:9px;width:max-content;margin:12px 0 0;padding:7px 10px;border-radius:9px;color:#c7cae3;font-size:12px;font-weight:650;cursor:pointer;background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.08)}
#event-form .event-multi-day-toggle:hover{border-color:rgba(235,103,14,.42);color:#ffffff}
#event-form .event-multi-day-toggle input{width:16px;height:16px;margin:0;padding:0;accent-color:#eb670e}
.event-duration-row{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-top:12px}
.event-duration-row[hidden]{display:none}
.event-duration-row>span{color:#9fa4d1;font-size:11px;font-weight:750;white-space:nowrap}
.event-duration-options{display:flex;gap:7px;flex-wrap:wrap;justify-content:flex-end}
#event-form .event-duration-options button{width:auto;margin:0;padding:7px 10px;border-radius:999px;background:rgba(255,255,255,.055);color:#c7cae3;border:1px solid rgba(255,255,255,.11);box-shadow:none;font-size:11px;font-weight:750}
#event-form .event-duration-options button:hover,#event-form .event-duration-options button.is-selected{background:rgba(235,103,14,.18);color:#ffffff;border-color:#eb670e;transform:none}
.event-time-summary{min-height:18px;margin:10px 2px 0;color:#9fa4d1;font-size:11px;line-height:1.5}
.event-time-summary.is-error{color:#ff9cab}
.event-add-btn{display:block;box-sizing:border-box;width:100%;margin-top:6px;padding:12px;border-radius:10px;border:1px dashed rgba(235,103,14,.45);background:rgba(235,103,14,.08);color:#f0b86e;font-weight:700;font-size:14px;text-align:center;text-decoration:none;cursor:pointer}
.event-add-btn:hover{background:rgba(235,103,14,.16)}
.event-toggle-row{display:flex;align-items:center;justify-content:space-between;margin:18px 0 4px}
.event-toggle-label{font-size:13px;font-weight:650;color:#dcdff2}
.event-toggle-switch{position:relative;display:inline-block;width:42px;height:24px;flex-shrink:0;cursor:pointer}
.event-toggle-switch input{position:absolute;opacity:0;width:100%;height:100%;margin:0;cursor:pointer}
.event-toggle-track{position:absolute;inset:0;background:rgba(255,255,255,.14);border:1px solid rgba(255,255,255,.14);border-radius:999px;transition:background .15s,border-color .15s}
.event-toggle-thumb{position:absolute;top:2px;left:2px;width:18px;height:18px;border-radius:50%;background:#ffffff;box-shadow:0 2px 6px rgba(0,0,0,.35);transition:transform .15s}
.event-toggle-switch input:checked + .event-toggle-track{background:linear-gradient(135deg,#eb670e,#b8500b);border-color:transparent}
.event-toggle-switch input:checked + .event-toggle-track .event-toggle-thumb{transform:translateX(18px)}
.event-toggle-switch input:focus-visible + .event-toggle-track{box-shadow:0 0 0 3px rgba(235,103,14,.3)}
.event-tag-picker{display:flex;flex-wrap:wrap;gap:10px;margin-top:4px}
.event-tag-swatch{position:relative;display:flex;flex-direction:column;align-items:center;gap:5px;cursor:pointer;width:52px}
.event-tag-swatch input{position:absolute;opacity:0;width:1px;height:1px}
.event-tag-dot{width:28px;height:28px;border-radius:50%;background:var(--swatch-color);border:2px solid transparent;box-shadow:inset 0 0 0 2px rgba(0,0,0,.15);transition:border-color .15s,transform .15s}
.event-tag-swatch input:checked + .event-tag-dot{border-color:#ffffff;transform:scale(1.08)}
.event-tag-swatch input:focus-visible + .event-tag-dot{box-shadow:0 0 0 3px rgba(255,255,255,.35)}
.event-tag-name{font-size:11px;color:#9fa4d1;text-align:center}
#event-recurring-section{margin-top:6px}
#event-form-submit{width:100%;margin-top:20px;padding:12px;border:0;border-radius:10px;background:linear-gradient(135deg,#eb670e,#b8500b);color:#fff;font-weight:750;cursor:pointer;box-shadow:0 10px 26px rgba(235,103,14,.3)}
#event-delete-series-form{margin-top:12px}
#event-delete-series-form .button.secondary{width:100%;margin:0;padding:11px;border-radius:10px;background:rgba(255,255,255,.06);color:#f0b86e;border:1px solid rgba(235,103,14,.4);font-weight:700;cursor:pointer;text-align:center}
@media(max-width:520px){
  .calendar-save-toast{top:86px;right:16px;left:16px;max-width:none;text-align:center}
  .event-schedule{padding:11px}
  .event-time-controls{grid-template-columns:1fr}
  .event-duration-row{align-items:flex-start;flex-direction:column}
  .event-duration-options{justify-content:flex-start}
}
"""

# 標記顏色的自訂圖例文字——獨立成自己的一支 script，不像 EVENT_MODAL_SCRIPT
# 綁在「有事件面板」的頁面才會執行（那支一開頭沒有 #calendar-events-data／
# #calendar-widget 就直接 return），這樣 /calendar/settings 這種只有圖例
# 卡片、沒有事件面板的頁面也能正常運作。伺服器只存顏色代碼，實際想代表
# 什麼完全是使用者自己在這台瀏覽器上決定的，存在 localStorage，不用另外
# 開一張表、也不會同步到別台裝置或給別人看到。
TAG_LEGEND_SCRIPT = """<script>
(function () {
    var defaultsEl = document.getElementById('tag-default-labels-data');
    var tagDefaultLabels = defaultsEl ? JSON.parse(defaultsEl.dataset.labels || '{}') : {};
    var TAG_LABEL_STORAGE_KEY = 'platformAiCalendarTagLabels';

    function loadCustomTagLabels() {
        try {
            return JSON.parse(window.localStorage.getItem(TAG_LABEL_STORAGE_KEY) || '{}');
        } catch (e) {
            return {};
        }
    }
    function applyCustomTagLabels() {
        var custom = loadCustomTagLabels();
        document.querySelectorAll('.tag-text[data-tag]').forEach(function (el) {
            var tag = el.dataset.tag;
            el.textContent = custom[tag] || tagDefaultLabels[tag] || tag;
        });
    }
    window.platformAiApplyCustomTagLabels = applyCustomTagLabels;

    // 圖例卡片的輸入框——載入時把已經存過的自訂文字填回去（沒存過就
    // 留空，讓 placeholder 顯示預設顏色名稱），打字就即時存回
    // localStorage 並套用到全頁面，不用另外按儲存。
    var legendInputs = document.querySelectorAll('.tag-legend-input[data-tag]');
    if (legendInputs.length) {
        var storedLabels = loadCustomTagLabels();
        legendInputs.forEach(function (input) {
            var tag = input.dataset.tag;
            if (storedLabels[tag]) { input.value = storedLabels[tag]; }
            input.addEventListener('input', function () {
                var current = loadCustomTagLabels();
                var value = input.value.trim();
                if (value) { current[tag] = value; } else { delete current[tag]; }
                window.localStorage.setItem(TAG_LABEL_STORAGE_KEY, JSON.stringify(current));
                applyCustomTagLabels();
            });
        });
    }

    applyCustomTagLabels();
})();
</script>"""

EVENT_MODAL_SCRIPT = """<script>
(function () {
    var dataEl = document.getElementById('calendar-events-data');
    var calendarWidget = document.getElementById('calendar-widget');
    if (!dataEl || !calendarWidget) { return; }
    var events = JSON.parse(dataEl.textContent);
    var tagColors = JSON.parse(dataEl.dataset.tagColors || '{}');
    var csrfToken = dataEl.dataset.csrf;
    var viewerId = dataEl.dataset.viewerId;
    var isAdmin = dataEl.dataset.isAdmin === '1';
    var todayIso = calendarWidget.dataset.today;
    var recentEventCards = Array.prototype.slice.call(document.querySelectorAll('.recent-event-card[data-event-id]'));

    var modal = document.getElementById('event-modal');
    var modalTitle = document.getElementById('event-modal-title');
    var modalExisting = document.getElementById('event-modal-existing');
    var addButton = document.getElementById('event-add-btn');
    var formWrapper = document.getElementById('event-form-wrapper');
    var form = document.getElementById('event-form');
    var deleteSeriesForm = document.getElementById('event-delete-series-form');
    var entryTypeInput = document.getElementById('event-entry-type');
    var entryTypeSwitch = document.getElementById('entry-type-switch');
    var entryTypeTabs = form ? Array.prototype.slice.call(form.querySelectorAll('.entry-type-tab')) : [];
    var entryTypeHelp = document.getElementById('entry-type-help');
    var eventOnlyFields = form ? Array.prototype.slice.call(form.querySelectorAll('.entry-event-only')) : [];
    var memoOnlyFields = form ? Array.prototype.slice.call(form.querySelectorAll('.entry-memo-only')) : [];
    var canCreateEvent = form && form.dataset.canCreateEvent === '1';
    var titleInput = document.getElementById('event-title');
    var titleLabel = document.getElementById('event-title-label');
    var descriptionInput = document.getElementById('event-description');
    var descriptionLabel = document.getElementById('event-description-label');
    var ownerName = document.getElementById('event-owner-name');
    var statusSelect = document.getElementById('event-status');
    var dueOnInput = document.getElementById('event-due-on');
    var reminderDaysInput = document.getElementById('event-reminder-days');
    var memoDateInput = document.getElementById('event-memo-date');
    var memoReminderDaysInput = document.getElementById('event-memo-reminder-days');
    var relatedContentInput = document.getElementById('event-related-content');
    var attachmentInput = document.getElementById('event-attachments');
    var participantInputs = form ? Array.prototype.slice.call(form.querySelectorAll('input[name="collaborator_ids"],input[name="watcher_ids"]')) : [];
    var personSearchInputs = form ? Array.prototype.slice.call(form.querySelectorAll('.event-person-search')) : [];
    var peopleGroups = form ? Array.prototype.slice.call(form.querySelectorAll('.event-people-group')) : [];
    var allDayCheckbox = document.getElementById('event-all-day');
    var startDateInput = document.getElementById('event-start-date');
    var startTimeField = document.getElementById('event-start-time-field');
    var startTimeInput = document.getElementById('event-start-time');
    var endDateInput = document.getElementById('event-end-date');
    var endDateField = document.getElementById('event-end-date-field');
    var endTimeField = document.getElementById('event-end-time-field');
    var endTimeInput = document.getElementById('event-end-time');
    var endPoint = document.getElementById('event-end-point');
    var spansDaysCheckbox = document.getElementById('event-spans-days');
    var durationRow = document.getElementById('event-duration-row');
    var durationButtons = form ? Array.prototype.slice.call(form.querySelectorAll('[data-duration-minutes]')) : [];
    var timeSummary = document.getElementById('event-time-summary');
    var visibilitySelect = document.getElementById('event-visibility');
    var visibilityHint = document.getElementById('event-visibility-hint');
    var departmentField = document.getElementById('event-department-field');
    var departmentSelect = document.getElementById('event-department');
    var tagRadios = form ? Array.prototype.slice.call(form.querySelectorAll('input[name="tag"]')) : [];
    var recurringSection = document.getElementById('event-recurring-section');
    var isRecurringCheckbox = document.getElementById('event-is-recurring');
    var recurrenceFields = document.getElementById('event-recurrence-fields');
    var recurrenceFrequencySelect = document.getElementById('event-recurrence-frequency');
    var recurrenceUntilInput = document.getElementById('event-recurrence-until');
    var submitButton = document.getElementById('event-form-submit');
    var activeDurationMinutes = 60;
    var endWasCustomized = false;

    function escapeHtml(text) {
        var div = document.createElement('div');
        div.textContent = text;
        return div.innerHTML;
    }

    function autoGrowRelatedContent() {
        if (!relatedContentInput) { return; }
        relatedContentInput.style.height = 'auto';
        relatedContentInput.style.height = Math.max(88, relatedContentInput.scrollHeight) + 'px';
    }

    function syncPeopleOrder(group) {
        if (!group) { return; }
        var container = group.querySelector('.event-person-options');
        var options = Array.prototype.slice.call(group.querySelectorAll('.event-person-option'));
        options.sort(function (left, right) {
            var leftChecked = left.querySelector('input').checked ? 0 : 1;
            var rightChecked = right.querySelector('input').checked ? 0 : 1;
            if (leftChecked !== rightChecked) { return leftChecked - rightChecked; }
            return Number(left.dataset.originalOrder || 0) - Number(right.dataset.originalOrder || 0);
        });
        options.forEach(function (option) {
            option.classList.toggle('is-selected', option.querySelector('input').checked);
            container.appendChild(option);
        });
    }

    function syncAllPeopleOrder() {
        peopleGroups.forEach(syncPeopleOrder);
    }

    function relatedContentHtml(text, links) {
        if (!text) { return ''; }
        var matches = [];
        (links || []).forEach(function (link) {
            var index = text.indexOf(link.url);
            while (index >= 0) {
                matches.push({index: index, url: link.url});
                index = text.indexOf(link.url, index + link.url.length);
            }
        });
        matches.sort(function (left, right) { return left.index - right.index; });
        var cursor = 0;
        var parts = [];
        matches.forEach(function (match) {
            if (match.index < cursor) { return; }
            parts.push(escapeHtml(text.slice(cursor, match.index)));
            parts.push('<a href="' + escapeHtml(match.url) + '" target="_blank" rel="noopener noreferrer">' + escapeHtml(match.url) + '</a>');
            cursor = match.index + match.url.length;
        });
        parts.push(escapeHtml(text.slice(cursor)));
        return parts.join('');
    }

    function getSelectedTag() {
        var checked = tagRadios.filter(function (r) { return r.checked; })[0];
        return checked ? checked.value : '';
    }

    function setSelectedTag(value) {
        tagRadios.forEach(function (r) { r.checked = (r.value === value); });
    }

    function padTimePart(value) {
        return String(value).padStart(2, '0');
    }

    function localDateValue(value) {
        return value.getFullYear() + '-' + padTimePart(value.getMonth() + 1) + '-' + padTimePart(value.getDate());
    }

    function localTimeValue(value) {
        return padTimePart(value.getHours()) + ':' + padTimePart(value.getMinutes());
    }

    function parseLocalDateTime(dateValue, timeValue) {
        if (!dateValue || !timeValue) { return null; }
        var parsed = new Date(dateValue + 'T' + timeValue + ':00');
        return isNaN(parsed.getTime()) ? null : parsed;
    }

    function clearTimeValidity() {
        endDateInput.setCustomValidity('');
        endTimeInput.setCustomValidity('');
    }

    function updateTimeSummary() {
        if (!form || !timeSummary) { return true; }
        clearTimeValidity();
        timeSummary.classList.remove('is-error');
        durationButtons.forEach(function (button) { button.classList.remove('is-selected'); });

        if (!startDateInput.value || !endDateInput.value) {
            timeSummary.textContent = '請先選擇開始日期。';
            return false;
        }
        if (allDayCheckbox.checked) {
            if (endDateInput.value < startDateInput.value) {
                var allDayError = '結束日期不能早於開始日期。';
                endDateInput.setCustomValidity(allDayError);
                timeSummary.textContent = allDayError;
                timeSummary.classList.add('is-error');
                return false;
            }
            timeSummary.textContent = spansDaysCheckbox.checked
                ? startDateInput.value.replace(/-/g, '/') + ' 至 ' + endDateInput.value.replace(/-/g, '/') + ' · 全天'
                : startDateInput.value.replace(/-/g, '/') + ' · 全天';
            return true;
        }

        var startValue = parseLocalDateTime(startDateInput.value, startTimeInput.value);
        var endValue = parseLocalDateTime(endDateInput.value, endTimeInput.value);
        if (!startValue || !endValue) {
            timeSummary.textContent = '請設定開始與結束時間。';
            return false;
        }
        if (endValue <= startValue) {
            var timeError = spansDaysCheckbox.checked
                ? '結束日期與時間必須晚於開始時間。'
                : '結束時間必須晚於開始時間；若跨到隔天，請勾選跨日行程。';
            endTimeInput.setCustomValidity(timeError);
            timeSummary.textContent = timeError;
            timeSummary.classList.add('is-error');
            return false;
        }

        var totalMinutes = Math.round((endValue.getTime() - startValue.getTime()) / 60000);
        var hours = Math.floor(totalMinutes / 60);
        var minutes = totalMinutes % 60;
        var durationText = (hours ? hours + ' 小時' : '') + (minutes ? (hours ? ' ' : '') + minutes + ' 分鐘' : '');
        timeSummary.textContent = (spansDaysCheckbox.checked ? '跨日行程' : '同日行程') + ' · 共 ' + durationText;
        durationButtons.forEach(function (button) {
            button.classList.toggle('is-selected', Number(button.dataset.durationMinutes) === totalMinutes);
        });
        return true;
    }

    function updateAllDayVisibility() {
        if (!form) { return; }
        var isAllDay = allDayCheckbox.checked;
        if (!spansDaysCheckbox.checked) { endDateInput.value = startDateInput.value; }
        endDateInput.min = startDateInput.value;
        startTimeField.style.display = isAllDay ? 'none' : 'block';
        endTimeField.style.display = isAllDay ? 'none' : 'block';
        endDateField.style.display = spansDaysCheckbox.checked ? 'block' : 'none';
        endPoint.hidden = isAllDay && !spansDaysCheckbox.checked;
        durationRow.hidden = isAllDay;
        startTimeInput.required = !isAllDay;
        endTimeInput.required = !isAllDay;
        updateTimeSummary();
    }

    function setEndFromDuration(minutes) {
        var startValue = parseLocalDateTime(startDateInput.value, startTimeInput.value);
        if (!startValue) { updateTimeSummary(); return; }
        var endValue = new Date(startValue.getTime() + minutes * 60000);
        endDateInput.value = localDateValue(endValue);
        endTimeInput.value = localTimeValue(endValue);
        spansDaysCheckbox.checked = endDateInput.value !== startDateInput.value;
        activeDurationMinutes = minutes;
        endWasCustomized = false;
        updateAllDayVisibility();
    }

    function setDefaultTimes() {
        var now = new Date();
        now.setSeconds(0, 0);
        now.setMinutes(Math.ceil(now.getMinutes() / 30) * 30);
        startTimeInput.value = localTimeValue(now);
        setEndFromDuration(60);
    }

    function updateDepartmentFieldVisibility() {
        if (!form) { return; }
        if (departmentField) {
            departmentField.style.display = visibilitySelect.value === 'department' ? 'block' : 'none';
        }
        if (!visibilityHint) { return; }
        if (visibilitySelect.value === 'company') {
            visibilityHint.textContent = '全公司可以瀏覽；只有主要負責人、協助者與關注者會收到通知。';
        } else if (visibilitySelect.value === 'department') {
            var departmentName = departmentSelect && departmentSelect.value ? departmentSelect.value : '所選部門';
            visibilityHint.textContent = departmentName + '可以瀏覽；只有主要負責人、協助者與關注者會收到通知。';
        } else {
            visibilityHint.textContent = '不會另外開放；主要負責人、協助者與關注者仍然看得到並會收到通知。';
        }
    }

    // 「設為重複行程」開關本身、還有底下的頻率／結束日期，都只在「新增」
    // 時顯示——編輯既有事件只改這一筆，不會重新展開整個系列，就算這筆
    // 事件本來就是重複行程系列裡的一筆也一樣，所以編輯模式下整個
    // #event-recurring-section 都直接隱藏。
    function updateRecurrenceVisibility(isEditMode) {
        if (!form || !recurringSection) { return; }
        recurringSection.style.display = isEditMode ? 'none' : 'block';
        recurrenceFields.style.display = (!isEditMode && isRecurringCheckbox.checked) ? 'block' : 'none';
    }

    function setEntryType(requestedType, isEditMode) {
        if (!form || !entryTypeInput) { return; }
        var entryType = requestedType === 'memo' ? 'memo' : 'event';
        if (entryType === 'event' && !canCreateEvent && !isEditMode) { entryType = 'memo'; }
        var isMemo = entryType === 'memo';
        entryTypeInput.value = entryType;
        eventOnlyFields.forEach(function (field) { field.hidden = isMemo; });
        memoOnlyFields.forEach(function (field) { field.hidden = !isMemo; });
        if (entryTypeSwitch) { entryTypeSwitch.hidden = Boolean(isEditMode); }
        entryTypeTabs.forEach(function (tab) {
            var selected = tab.dataset.entryType === entryType;
            tab.classList.toggle('is-active', selected);
            tab.setAttribute('aria-selected', selected ? 'true' : 'false');
        });
        titleLabel.textContent = isMemo ? '備忘標題' : '事件標題';
        titleInput.placeholder = isMemo ? '例如：記得帶報價單' : '例如：新品上市專案';
        descriptionLabel.textContent = isMemo ? '補充說明' : '事件敘述';
        entryTypeHelp.textContent = isMemo
            ? '備忘錄只供你自己查看，用來快速記住某天要做的事。'
            : '事件適合與協助者、關注者或部門共同追蹤進度。';

        memoDateInput.required = isMemo;
        if (isMemo) {
            if (!memoDateInput.value) { memoDateInput.value = startDateInput.value || todayIso; }
            allDayCheckbox.checked = true;
            isRecurringCheckbox.checked = false;
            startDateInput.required = false;
            endDateInput.required = false;
            startTimeInput.required = false;
            endTimeInput.required = false;
        } else {
            if (memoDateInput.value && !startDateInput.value) {
                startDateInput.value = memoDateInput.value;
                endDateInput.value = memoDateInput.value;
            }
            startDateInput.required = true;
            endDateInput.required = true;
            updateAllDayVisibility();
        }
        updateRecurrenceVisibility(Boolean(isEditMode) || isMemo);
        submitButton.textContent = isEditMode
            ? '儲存修改'
            : (isMemo ? '新增備忘錄' : '新增事件');
    }

    function showForm() {
        if (!form) { return; }
        formWrapper.style.display = 'block';
        if (addButton) { addButton.style.display = 'none'; }
        autoGrowRelatedContent();
        titleInput.focus();
    }

    function hideForm() {
        if (!form) { return; }
        formWrapper.style.display = 'none';
        if (addButton) { addButton.style.display = 'block'; }
    }

    function resetFormToCreateMode(dateStr) {
        if (!form) { return; }
        form.action = '/calendar/events';
        titleInput.value = '';
        descriptionInput.value = '';
        ownerName.textContent = '你（事件建立者）';
        statusSelect.value = 'in_progress';
        dueOnInput.value = dateStr;
        dueOnInput.dataset.customized = '';
        reminderDaysInput.value = '';
        memoDateInput.value = dateStr;
        memoReminderDaysInput.value = '';
        relatedContentInput.value = '';
        autoGrowRelatedContent();
        attachmentInput.value = '';
        participantInputs.forEach(function (input) { input.checked = false; });
        syncAllPeopleOrder();
        allDayCheckbox.checked = false;
        startDateInput.value = dateStr;
        endDateInput.value = dateStr;
        spansDaysCheckbox.checked = false;
        activeDurationMinutes = 60;
        endWasCustomized = false;
        setDefaultTimes();
        visibilitySelect.value = 'private';
        setSelectedTag('orange');
        isRecurringCheckbox.checked = false;
        if (recurrenceFrequencySelect) { recurrenceFrequencySelect.value = 'weekly'; }
        if (recurrenceUntilInput) { recurrenceUntilInput.value = ''; }
        deleteSeriesForm.style.display = 'none';
        updateDepartmentFieldVisibility();
        setEntryType(canCreateEvent ? 'event' : 'memo', false);
        hideForm();
    }

    function buildExistingCard(ev) {
        var isMemo = (ev.entry_type || 'event') === 'memo';
        var fromSource = !!ev.source_label;
        var canModify = form && !fromSource && (ev.owner_id === viewerId || (!isMemo && isAdmin));
        var card = document.createElement('div');
        card.className = 'event-existing-card' + (isMemo ? ' is-memo' : '');
        card.dataset.eventId = ev.id;
        var dateLabel = ev.start_date === ev.end_date ? ev.start_date : (ev.start_date + ' ～ ' + ev.end_date);
        var timeLabel = isMemo ? '私人備忘' : (ev.is_all_day ? '全天' : (ev.start_time + ' - ' + ev.end_time));
        var actionsHtml = '';
        if (canModify) {
            actionsHtml = '<div class="event-existing-actions">' +
                '<button type="button" class="event-edit-btn">編輯</button>' +
                '<form class="event-delete-event" method="post" action="/calendar/events/' + ev.id + '/delete" style="display:inline">' +
                '<input type="hidden" name="csrf_token" value="' + csrfToken + '">' +
                '<button type="submit" class="event-delete-btn">刪除</button>' +
                '</form></div>';
        }
        var descHtml = ev.description ? '<div class="event-existing-desc">' + escapeHtml(ev.description) + '</div>' : '';
        var tagHtml = '<span class="event-existing-tag-dot" style="background:' + (tagColors[ev.tag] || '#9fa4d1') + '"></span>' +
            '<span class="tag-text" data-tag="' + ev.tag + '">' + escapeHtml(ev.tag_label) + '</span>';
        var statusClass = ev.status === 'completed' ? ' is-completed' : (ev.status === 'cancelled' ? ' is-cancelled' : '');
        var collaboratorNames = (ev.participants || []).filter(function (item) { return item.role === 'collaborator'; }).map(function (item) { return item.display_name || item.username; });
        var watcherNames = (ev.participants || []).filter(function (item) { return item.role === 'watcher'; }).map(function (item) { return item.display_name || item.username; });
        var metaParts = isMemo ? ['只有你本人看得到'] : ['主要負責人：' + ev.owner_display_name];
        if (!isMemo && ev.due_on) { metaParts.push('到期日：' + ev.due_on); }
        if (!isMemo && collaboratorNames.length) { metaParts.push('協助者：' + collaboratorNames.join('、')); }
        if (!isMemo && watcherNames.length) { metaParts.push('關注者：' + watcherNames.join('、')); }
        var metaHtml = '<div class="event-existing-meta">' + escapeHtml(metaParts.join('｜')) + '</div>';
        var resourceParts = [];
        if (ev.related_content) {
            resourceParts.push('<div class="event-related-content">' + relatedContentHtml(ev.related_content, ev.links) + '</div>');
        } else {
            (ev.links || []).forEach(function (link) {
                var linkLabel = link.url;
                try { linkLabel = new URL(link.url).hostname; } catch (_error) {}
                resourceParts.push('<a class="event-resource-link" href="' + escapeHtml(link.url) + '" target="_blank" rel="noopener noreferrer"><span>' + escapeHtml(linkLabel) + '</span></a>');
            });
        }
        (ev.attachments || []).forEach(function (attachment) {
            var deleteAttachment = canModify
                ? '<form class="event-attachment-delete-form" method="post" action="/calendar/attachments/' + attachment.id + '/delete">' +
                    '<input type="hidden" name="csrf_token" value="' + csrfToken + '">' +
                    '<button type="submit" class="event-attachment-delete" aria-label="刪除附件">刪除</button></form>'
                : '';
            resourceParts.push('<span class="event-attachment-row"><a class="event-resource-link" href="' + attachment.download_url + '"><span>' + escapeHtml(attachment.original_name) + '</span></a>' + deleteAttachment + '</span>');
        });
        if (fromSource && ev.source_url) {
            resourceParts.push('<a class="event-resource-link" href="' + escapeHtml(ev.source_url) + '" target="_blank" rel="noopener noreferrer"><span>在「' + escapeHtml(ev.source_label) + '」開啟</span></a>');
        }
        var resourcesHtml = resourceParts.length ? '<div class="event-existing-resources">' + resourceParts.join('') + '</div>' : '';
        var visibilityBadge = isMemo ? '' : '<span class="event-existing-visibility">' + escapeHtml(ev.visibility_label) + '</span>';
        card.innerHTML = '<div class="event-existing-head"><span class="event-existing-title">' + escapeHtml(ev.title) +
            '</span><span class="event-existing-badges"><span class="event-entry-type-badge">' + escapeHtml(ev.entry_type_label || (isMemo ? '備忘錄' : '事件')) + '</span><span class="event-status-badge' + statusClass + '">' + escapeHtml(ev.status_label) + '</span>' + visibilityBadge + '</span></div>' +
            '<div class="event-existing-time">' + dateLabel + '｜' + timeLabel + '｜' + tagHtml + (isMemo ? '' : '｜' + escapeHtml(ev.owner_display_name)) + '</div>' +
            descHtml + metaHtml + resourcesHtml + actionsHtml;
        if (canModify) {
            card.querySelector('.event-edit-btn').addEventListener('click', function () {
                form.action = '/calendar/events/' + ev.id + '/update';
                titleInput.value = ev.title;
                descriptionInput.value = ev.description || '';
                ownerName.textContent = ev.owner_display_name;
                statusSelect.value = ev.status || 'in_progress';
                dueOnInput.value = ev.due_on || '';
                dueOnInput.dataset.customized = '1';
                reminderDaysInput.value = ev.reminder_days_before == null ? '' : String(ev.reminder_days_before);
                memoDateInput.value = ev.start_date;
                memoReminderDaysInput.value = ev.reminder_days_before == null ? '' : String(ev.reminder_days_before);
                relatedContentInput.value = ev.related_content || (ev.links || []).map(function (link) { return link.url; }).join('\\n');
                autoGrowRelatedContent();
                attachmentInput.value = '';
                var participantRoles = {};
                (ev.participants || []).forEach(function (participant) { participantRoles[participant.user_id] = participant.role; });
                participantInputs.forEach(function (input) {
                    var role = input.name === 'collaborator_ids' ? 'collaborator' : 'watcher';
                    input.checked = participantRoles[input.value] === role;
                });
                syncAllPeopleOrder();
                allDayCheckbox.checked = ev.is_all_day;
                startDateInput.value = ev.start_date;
                endDateInput.value = ev.end_date;
                startTimeInput.value = ev.start_time;
                endTimeInput.value = ev.end_time;
                spansDaysCheckbox.checked = ev.start_date !== ev.end_date;
                endWasCustomized = true;
                visibilitySelect.value = ev.visibility;
                setSelectedTag(ev.tag);
                if (departmentSelect && ev.department) { departmentSelect.value = ev.department; }
                updateDepartmentFieldVisibility();
                setEntryType(ev.entry_type || 'event', true);
                if (!isMemo && ev.recurrence_group_id) {
                    deleteSeriesForm.action = '/calendar/events/series/' + ev.recurrence_group_id + '/delete';
                    deleteSeriesForm.style.display = 'block';
                } else {
                    deleteSeriesForm.style.display = 'none';
                }
                showForm();
            });
            var deleteForm = card.querySelector('form.event-delete-event');
            deleteForm.addEventListener('submit', function (submitEvent) {
                if (!confirm('確定要刪除這筆' + (isMemo ? '備忘錄' : '事件') + '「' + ev.title + '」嗎？')) { submitEvent.preventDefault(); }
            });
            card.querySelectorAll('.event-attachment-delete-form').forEach(function (attachmentForm) {
                attachmentForm.addEventListener('submit', function (submitEvent) {
                    if (!confirm('確定要刪除這個附件嗎？')) { submitEvent.preventDefault(); }
                });
            });
        }
        return card;
    }

    function openModalForDate(dateStr) {
        var dayEvents = events.filter(function (ev) { return ev.start_date <= dateStr && ev.end_date >= dateStr; });
        recentEventCards.forEach(function (card) { card.classList.remove('is-active'); });
        modalTitle.textContent = dateStr + ' 的事件與備忘錄';
        modalExisting.innerHTML = '';
        if (dayEvents.length === 0) {
            var emptyMsg = document.createElement('p');
            emptyMsg.className = 'muted event-existing-empty';
            emptyMsg.textContent = '這天還沒有事件或備忘錄。';
            modalExisting.appendChild(emptyMsg);
        } else {
            dayEvents.forEach(function (ev) { modalExisting.appendChild(buildExistingCard(ev)); });
        }
        resetFormToCreateMode(dateStr);
        if (window.platformAiApplyCustomTagLabels) { window.platformAiApplyCustomTagLabels(); }
        modal.classList.add('open');
        modal.setAttribute('aria-hidden', 'false');
        document.body.classList.add('event-panel-open');
    }

    function openModalForEvent(eventId, sourceCard) {
        var selectedEvent = events.find(function (ev) { return ev.id === eventId; });
        if (!selectedEvent) { return; }
        openModalForDate(selectedEvent.start_date);
        if (sourceCard) { sourceCard.classList.add('is-active'); }
        var panelCard = Array.prototype.find.call(
            modalExisting.querySelectorAll('.event-existing-card[data-event-id]'),
            function (card) { return card.dataset.eventId === eventId; }
        );
        if (!panelCard) { return; }
        var editButton = panelCard.querySelector('.event-edit-btn');
        if (editButton) {
            editButton.click();
        } else {
            panelCard.classList.add('is-highlighted');
            panelCard.setAttribute('tabindex', '-1');
            panelCard.focus({preventScroll: true});
            panelCard.scrollIntoView({block: 'center', behavior: 'smooth'});
        }
    }

    function closeModal() {
        modal.classList.remove('open');
        modal.setAttribute('aria-hidden', 'true');
        document.body.classList.remove('event-panel-open');
        recentEventCards.forEach(function (card) { card.classList.remove('is-active'); });
    }

    calendarWidget.addEventListener('click', function (e) {
        var dayButton = e.target.closest('.cal-day');
        openModalForDate(dayButton ? dayButton.dataset.date : todayIso);
    });
    document.getElementById('event-modal-close').addEventListener('click', closeModal);
    recentEventCards.forEach(function (card) {
        card.addEventListener('click', function () { openModalForEvent(card.dataset.eventId, card); });
    });
    if (addButton) { addButton.addEventListener('click', showForm); }
    if (form) {
        entryTypeTabs.forEach(function (tab) {
            tab.addEventListener('click', function () {
                if (!tab.disabled) { setEntryType(tab.dataset.entryType, false); }
            });
        });
        allDayCheckbox.addEventListener('change', updateAllDayVisibility);
        startDateInput.addEventListener('change', function () {
            if (!dueOnInput.dataset.customized) { dueOnInput.value = startDateInput.value; }
            if (!endWasCustomized) {
                setEndFromDuration(activeDurationMinutes);
            } else {
                if (!spansDaysCheckbox.checked) { endDateInput.value = startDateInput.value; }
                updateAllDayVisibility();
            }
        });
        startTimeInput.addEventListener('change', function () {
            if (!endWasCustomized) { setEndFromDuration(activeDurationMinutes); } else { updateTimeSummary(); }
        });
        endDateInput.addEventListener('change', function () {
            endWasCustomized = true;
            updateAllDayVisibility();
        });
        endTimeInput.addEventListener('change', function () {
            endWasCustomized = true;
            updateTimeSummary();
        });
        spansDaysCheckbox.addEventListener('change', function () {
            if (spansDaysCheckbox.checked) {
                if (!endDateInput.value || endDateInput.value <= startDateInput.value) {
                    var nextDay = new Date(startDateInput.value + 'T12:00:00');
                    nextDay.setDate(nextDay.getDate() + 1);
                    endDateInput.value = localDateValue(nextDay);
                }
            } else {
                endDateInput.value = startDateInput.value;
                var sameDayStart = parseLocalDateTime(startDateInput.value, startTimeInput.value);
                var sameDayEnd = parseLocalDateTime(endDateInput.value, endTimeInput.value);
                if (sameDayStart && sameDayEnd && sameDayEnd <= sameDayStart) { endTimeInput.value = '23:59'; }
            }
            endWasCustomized = true;
            updateAllDayVisibility();
        });
        durationButtons.forEach(function (button) {
            button.addEventListener('click', function () {
                setEndFromDuration(Number(button.dataset.durationMinutes));
            });
        });
        isRecurringCheckbox.addEventListener('change', function () { updateRecurrenceVisibility(false); });
        dueOnInput.addEventListener('change', function () { dueOnInput.dataset.customized = '1'; });
        relatedContentInput.addEventListener('input', autoGrowRelatedContent);
        participantInputs.forEach(function (input) {
            input.addEventListener('change', function () {
                if (input.checked) {
                    participantInputs.forEach(function (otherInput) {
                        if (otherInput !== input && otherInput.value === input.value) {
                            otherInput.checked = false;
                        }
                    });
                }
                syncAllPeopleOrder();
            });
        });
        personSearchInputs.forEach(function (searchInput) {
            searchInput.addEventListener('input', function () {
                var query = searchInput.value.trim().toLowerCase();
                var group = searchInput.closest('.event-people-group');
                group.querySelectorAll('.event-person-option').forEach(function (option) {
                    option.hidden = Boolean(query) && !(option.dataset.personSearch || '').includes(query);
                });
            });
        });
        visibilitySelect.addEventListener('change', updateDepartmentFieldVisibility);
        if (departmentSelect) { departmentSelect.addEventListener('change', updateDepartmentFieldVisibility); }
        form.addEventListener('submit', function (submitEvent) {
            if (entryTypeInput.value === 'memo') {
                if (!memoDateInput.value) {
                    submitEvent.preventDefault();
                    memoDateInput.reportValidity();
                }
                return;
            }
            if (!spansDaysCheckbox.checked) { endDateInput.value = startDateInput.value; }
            if (!updateTimeSummary()) {
                submitEvent.preventDefault();
                form.reportValidity();
            }
        });
        deleteSeriesForm.addEventListener('submit', function (submitEvent) {
            if (!confirm('確定要刪除整個重複系列嗎？這會刪掉這個系列所有已經產生的事件。')) { submitEvent.preventDefault(); }
        });
    }

    function showSaveNotice(action, entryType) {
        var toast = document.createElement('div');
        toast.className = 'calendar-save-toast';
        toast.setAttribute('role', 'status');
        toast.setAttribute('aria-live', 'polite');
        var itemLabel = entryType === 'memo' ? '備忘錄' : '事件';
        toast.textContent = action === 'created' ? itemLabel + '已新增' : itemLabel + '變更已儲存';
        document.body.appendChild(toast);
        window.requestAnimationFrame(function () { toast.classList.add('is-visible'); });
        window.setTimeout(function () {
            toast.classList.remove('is-visible');
            window.setTimeout(function () { toast.remove(); }, 220);
        }, 3200);
    }

    // 新增／編輯成功後，伺服器會把事件日期及 saved 狀態帶回來。重新載入
    // 後 events JSON 已經是最新資料，因此直接重開原日期即可看見更新結果；
    // saved 只用來顯示一次成功提示，隨後從網址移除，避免重新整理重複顯示。
    var pageParams = new URLSearchParams(window.location.search);
    var initialDate = pageParams.get('date');
    var initialEventId = pageParams.get('event');
    var savedAction = pageParams.get('saved');
    var savedEntryType = pageParams.get('entry') || 'event';
    if (initialEventId) { openModalForEvent(initialEventId); }
    else if (initialDate) { openModalForDate(initialDate); }
    if (savedAction === 'created' || savedAction === 'updated') {
        showSaveNotice(savedAction, savedEntryType);
        pageParams.delete('saved');
        pageParams.delete('entry');
        var remainingQuery = pageParams.toString();
        window.history.replaceState(null, '', window.location.pathname + (remainingQuery ? '?' + remainingQuery : ''));
    }
})();
</script>"""


RECENT_EVENT_CARDS_CSS = """
.recent-event-section{margin-top:30px;min-width:0}
.recent-event-section-head{display:flex;align-items:flex-end;justify-content:space-between;gap:18px;margin-bottom:14px}
.recent-event-section-head h2{margin:0 0 4px;color:#ffffff;font-size:19px}
.recent-event-section-head p{margin:0;color:#9297bf;font-size:12px;line-height:1.55}
.recent-event-count{flex:none;padding:5px 10px;border:1px solid rgba(255,255,255,.12);border-radius:999px;background:rgba(255,255,255,.045);color:#bfc3df;font-size:11px;font-weight:800}
.recent-event-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;min-width:0;transition:grid-template-columns .25s ease}
.recent-event-card{position:relative;display:flex;min-width:0;min-height:188px;appearance:none;flex-direction:column;overflow:hidden;padding:18px;text-align:left;font:inherit;color:#ffffff;cursor:pointer;border:1px solid rgba(255,255,255,.12);border-radius:16px;background:linear-gradient(145deg,rgba(42,53,130,.52),rgba(20,24,68,.72));box-shadow:0 14px 34px rgba(2,4,22,.18);transition:transform .18s ease,border-color .18s ease,background .18s ease,box-shadow .18s ease}
.recent-event-card::before{content:"";position:absolute;inset:0 auto 0 0;width:4px;background:var(--recent-event-color,#eb670e);box-shadow:0 0 22px color-mix(in srgb,var(--recent-event-color,#eb670e) 62%,transparent)}
.recent-event-card:hover{transform:translateY(-3px);border-color:rgba(235,103,14,.44);background:linear-gradient(145deg,rgba(48,60,145,.62),rgba(24,29,81,.82));box-shadow:0 18px 42px rgba(2,4,22,.3)}
.recent-event-card.is-active{border-color:rgba(235,103,14,.72);background:linear-gradient(145deg,rgba(63,65,141,.68),rgba(35,32,81,.9));box-shadow:0 0 0 2px rgba(235,103,14,.16),0 18px 42px rgba(2,4,22,.32)}
.recent-event-card:focus-visible{outline:3px solid rgba(235,103,14,.48);outline-offset:3px}
.recent-event-card-top{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:13px}
.recent-event-kind{display:inline-flex;align-items:center;gap:7px;color:#c8cbe3;font-size:11px;font-weight:800}
.recent-event-kind-dot{width:8px;height:8px;border-radius:50%;background:var(--recent-event-color,#eb670e);box-shadow:0 0 0 4px color-mix(in srgb,var(--recent-event-color,#eb670e) 17%,transparent)}
.recent-event-status{padding:3px 8px;border:1px solid rgba(79,140,255,.24);border-radius:999px;background:rgba(79,140,255,.14);color:#9fc1ff;font-size:10px;font-weight:850;white-space:nowrap}
.recent-event-status.is-completed{border-color:rgba(59,165,92,.3);background:rgba(59,165,92,.15);color:#8fe0a7}
.recent-event-status.is-ongoing{border-color:rgba(235,103,14,.35);background:rgba(235,103,14,.16);color:#ffd1a6}
.recent-event-title{display:-webkit-box;overflow:hidden;margin:0 0 9px;color:#ffffff;font-size:15px;font-weight:850;line-height:1.45;-webkit-box-orient:vertical;-webkit-line-clamp:2}
.recent-event-when{display:flex;align-items:center;gap:7px;margin-bottom:8px;color:#f0b86e;font-size:12px;font-weight:800;line-height:1.45}
.recent-event-description{display:-webkit-box;overflow:hidden;margin:0 0 12px;color:#aeb3d2;font-size:11px;line-height:1.6;-webkit-box-orient:vertical;-webkit-line-clamp:2}
.recent-event-meta{display:flex;align-items:center;gap:6px;min-width:0;margin-top:auto;padding-top:11px;border-top:1px solid rgba(255,255,255,.09);color:#9096bc;font-size:10px;line-height:1.4}
.recent-event-meta span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.recent-event-open{margin-left:auto;color:#f0b86e;font-size:11px;font-weight:850;white-space:nowrap}
.recent-event-empty{grid-column:1/-1;padding:28px;border:1px dashed rgba(255,255,255,.14);border-radius:16px;background:rgba(42,53,130,.22);color:#9297bf;text-align:center;font-size:12px}
body.event-panel-open .recent-event-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
body.event-panel-open .recent-event-card{min-height:176px;padding:16px}
@media(max-width:1280px){.recent-event-grid{grid-template-columns:repeat(2,minmax(0,1fr))}body.event-panel-open .recent-event-grid{grid-template-columns:1fr}}
@media(max-width:900px){.recent-event-grid{grid-template-columns:1fr}}
@media(max-width:800px){.recent-event-section-head{align-items:flex-start;flex-direction:column;gap:8px}body.event-panel-open .recent-event-grid{grid-template-columns:1fr}}
"""


def recent_event_cards_html(events: list[dict], today_value: date) -> str:
    """把最近六筆共用事件渲染成月曆下方的可點擊卡片。

    卡片本身只提供摘要；點擊後由 EVENT_MODAL_SCRIPT 依 ``data-event-id``
    打開既有的右側面板，確保查看與編輯仍共用同一份權限與表單邏輯。
    """
    if not events:
        cards_html = '<div class="recent-event-empty">目前沒有可顯示的近期共用事件。</div>'
    else:
        weekday_labels = "一二三四五六日"
        now_value = int(time.time())
        cards = []
        for event in events[:6]:
            starts_dt = datetime.fromtimestamp(event["starts_at"])
            ends_dt = datetime.fromtimestamp(event["ends_at"])
            starts_date = starts_dt.date()
            if starts_date == today_value:
                date_label = "今天"
            elif starts_date == today_value + timedelta(days=1):
                date_label = "明天"
            elif starts_date == today_value - timedelta(days=1):
                date_label = "昨天"
            else:
                date_label = f"{starts_dt.month}/{starts_dt.day}（{weekday_labels[starts_dt.weekday()]}）"

            if event["is_all_day"] and starts_dt.date() == ends_dt.date():
                when_label = f"{date_label}・全天"
            elif starts_dt.date() == ends_dt.date():
                when_label = f"{date_label}・{starts_dt.strftime('%H:%M')}–{ends_dt.strftime('%H:%M')}"
            else:
                when_label = (
                    f"{starts_dt.month}/{starts_dt.day} {starts_dt.strftime('%H:%M')} → "
                    f"{ends_dt.month}/{ends_dt.day} {ends_dt.strftime('%H:%M')}"
                )

            status = event.get("status") or "in_progress"
            is_ongoing = status == "in_progress" and event["starts_at"] <= now_value <= event["ends_at"]
            status_label = "進行中" if is_ongoing else EVENT_STATUS_LABELS.get(status, status)
            status_class = " is-ongoing" if is_ongoing else (" is-completed" if status == "completed" else "")
            tag = event.get("tag") if event.get("tag") in EVENT_TAG_COLORS else "orange"
            tag_color = EVENT_TAG_COLORS[tag]
            collaborators = [
                participant for participant in (event.get("participants") or [])
                if participant.get("role") == "collaborator"
            ]
            meta_parts = [f"負責人 {event['owner_display_name']}"]
            if collaborators:
                meta_parts.append(f"{len(collaborators)} 位協助者")
            if event.get("due_on"):
                meta_parts.append(f"到期 {event['due_on'].isoformat()}")
            description = str(event.get("description") or "點擊卡片查看事件內容與參與資訊。")
            event_id = html.escape(str(event["id"]), quote=True)
            title = html.escape(str(event["title"]))
            cards.append(f"""
            <button type="button" class="recent-event-card" data-event-id="{event_id}" style="--recent-event-color:{tag_color}" aria-label="開啟事件「{title}」的側邊面板">
              <span class="recent-event-card-top">
                <span class="recent-event-kind"><span class="recent-event-kind-dot"></span>共用事件</span>
                <span class="recent-event-status{status_class}">{html.escape(status_label)}</span>
              </span>
              <span class="recent-event-title">{title}</span>
              <span class="recent-event-when">{html.escape(when_label)}</span>
              <span class="recent-event-description">{html.escape(description)}</span>
              <span class="recent-event-meta"><span>{html.escape('・'.join(meta_parts))}</span><span class="recent-event-open">查看 →</span></span>
            </button>
            """)
        cards_html = "".join(cards)

    count_label = f"{len(events[:6])} / 6" if events else "0 / 6"
    return f"""
    <section class="recent-event-section" id="recent-events-section" aria-labelledby="recent-events-title">
      <div class="recent-event-section-head">
        <div><h2 id="recent-events-title">近期事件</h2><p>優先顯示進行中與即將開始的共用事件；點擊卡片可從右側查看或編輯。</p></div>
        <span class="recent-event-count">{count_label}</span>
      </div>
      <div class="recent-event-grid">{cards_html}</div>
    </section>
    """


CALENDAR_SIDEBAR_CSS = """
.calendar-shell{display:flex;align-items:stretch}
.calendar-sidebar{width:200px;flex-shrink:0;background:rgba(10,12,36,.55);border-right:1px solid rgba(255,255,255,.1);min-height:calc(100vh - 76px);display:flex;flex-direction:column}
.calendar-sidebar-bottom{margin-top:auto;padding:24px 18px;display:flex;flex-direction:column;gap:6px}
.calendar-sidebar-link{color:#9fa4d1;text-decoration:none;font-size:14px;font-weight:650;padding:11px 14px;border-radius:10px;display:block}
.calendar-sidebar-link:hover{background:rgba(255,255,255,.08);color:#ffffff}
.calendar-sidebar-link.is-active{background:rgba(235,103,14,.16);color:#f0b86e}
.calendar-main{flex:1;min-width:0;padding:40px 44px;transition:margin-right .25s ease}
.calendar-main .calendar-widget{padding:28px 32px;min-width:0}
.calendar-main .calendar-grid{gap:6px}
.calendar-main .cal-cell{font-size:15px;padding:16px 0;border-radius:10px}
.calendar-main .cal-weekday{font-size:12px;padding-bottom:10px}
.calendar-main .calendar-header{margin-bottom:20px}
.calendar-main .calendar-month{font-size:20px}
/* 面板滑出時整個日曆（含側欄旁邊的主內容）要跟著讓出空間，不是疊在
   上面——見 EVENT_MODAL_SCRIPT 開關 <body class="event-panel-open">
   的地方。margin-right 的寬度跟 .event-modal-card 的寬度（420px，
   窄螢幕時 92vw）對齊，兩邊同步做位移動畫，視覺上像「日曆往左讓開，
   面板從右邊滑進來」，而不是面板直接蓋上去。*/
body.event-panel-open .calendar-main{margin-right:min(420px,92vw)}
@media(max-width:800px){.calendar-shell{flex-direction:column}.calendar-sidebar{width:100%;min-height:auto;flex-direction:row;border-right:0;border-bottom:1px solid rgba(255,255,255,.1)}.calendar-sidebar-bottom{margin-top:0;flex-direction:row;padding:12px 16px}.calendar-main{padding:24px 20px}body.event-panel-open .calendar-main{margin-right:0}}
"""

TAG_LEGEND_CSS = """
.tag-legend-card{background:rgba(42,53,130,.4);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);border:1px solid rgba(255,255,255,.14);border-radius:20px;padding:24px;max-width:440px}
.tag-legend-card h2{margin:0 0 8px;font-size:17px;color:#ffffff}
.tag-legend-hint{font-size:12px;margin:0 0 18px}
.tag-legend-list{display:flex;flex-direction:column;gap:12px}
.tag-legend-row{display:flex;align-items:center;gap:10px}
.tag-legend-row .event-existing-tag-dot{width:14px;height:14px;flex-shrink:0;margin:0}
.tag-legend-input{flex:1;padding:10px 12px;border-radius:8px;border:1px solid rgba(255,255,255,.14);background:rgba(8,10,32,.45);color:#ffffff;font-size:13px;outline:none;font-family:inherit}
.tag-legend-input:focus{border-color:#eb670e;box-shadow:0 0 0 3px rgba(235,103,14,.22)}
"""


def calendar_sidebar_html(active: str) -> str:
    """/calendar 跟 /calendar/settings 共用的左側欄，比照使用者參考的
    會議系統側欄樣式——目前只需要放這兩個固定連結，不為了塞滿硬加巡覽
    項目。active 是 "calendar" 或 "settings"，標出目前在哪一頁。"""
    calendar_class = " is-active" if active == "calendar" else ""
    settings_class = " is-active" if active == "settings" else ""
    return f"""
    <aside class="calendar-sidebar">
      <div class="calendar-sidebar-bottom">
        <a class="calendar-sidebar-link{calendar_class}" href="/portal">← 返回系統總覽</a>
        <a class="calendar-sidebar-link{settings_class}" href="/calendar/settings">設置</a>
      </div>
    </aside>
    """


def tag_legend_card_html() -> str:
    """標記顏色的圖例卡片——輸入框的值只是「還沒自訂過就顯示這個顏色的
    預設名稱當提示文字」，實際存的自訂文字完全在瀏覽器 localStorage 裡
    （見 TAG_LEGEND_SCRIPT），這裡純粹是渲染輸入框跟色點，不需要從後端
    讀使用者存過什麼。使用者在 /calendar/settings 設定，不是在主行事曆
    頁面裡，避免主頁面被設定用的東西擠得更擁擠。"""
    legend_rows_html = "".join(
        f"""
        <div class="tag-legend-row">
          <span class="event-existing-tag-dot" style="background:{hex_value}"></span>
          <input type="text" class="tag-legend-input" data-tag="{color}" placeholder="{html.escape(EVENT_TAG_DEFAULT_LABELS[color])}" maxlength="12">
        </div>
        """
        for color, hex_value in EVENT_TAG_COLORS.items()
    )
    return f"""
    <div class="tag-legend-card">
      <h2>標記圖例</h2>
      <p class="muted tag-legend-hint">顏色代表什麼由你自己決定，只存在這台瀏覽器，不會同步給別人。</p>
      <div class="tag-legend-list">{legend_rows_html}</div>
    </div>
    {tag_default_labels_data_html()}
    """
