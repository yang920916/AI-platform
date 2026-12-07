"""工具間首頁（/portal）開著不動時的自動更新。

首頁本來只在載入時畫一次：各子系統把新的日期同步進行事曆之後，使用者要自己按重新整理才看得到。
現在頁面在前景時每 POLL_SECONDS 秒向 /portal/live 問一次，有變才原地換掉下面這幾塊，
其他東西（天氣、時鐘、會議狀態、通知鈴鐺、系統卡片）都不會被動到：

  * 今日事項小工具的事項列（memos_html）
  * 「行程總覽」整區（schedule_html），來源篩選的選擇與清單捲動位置都保留
  * 月曆格子上的事件小點與「本週行程」（calendar_html）；使用者點開某一天的內容也會用新資料重畫
  * 月曆點日期要查的事件資料（calendar_data_html）

頁面第一次載入與之後的更新走同一個 build_portal_live()，所以排版一定一樣；version 是這幾塊內容的雜湊，
頁面載入時就帶著，第一次詢問時內容沒變就什麼都不做。日期跨過午夜（伺服器說的「今天」跟頁面載入時不同）
就整頁重新載入一次，讓天氣、日期、月曆整個換成新的一天。

這裡只讀不寫：只讀使用者本來就看得到的行事曆項目，跟載入首頁時看到的範圍完全一樣。
"""

import hashlib
import json
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import Request

from iam.calendar_html import month_calendar_html, portal_calendar_data_html, portal_week_agenda_html
from iam.calendar_service import event_markers_in_range, list_visible_events
from iam.portal_schedule import build_schedule, schedule_section_html
from iam.weather import weather_memos_html

POLL_SECONDS = 15


def _day_ts(day: date) -> int:
    return int(datetime.combine(day, datetime.min.time()).timestamp())


def build_portal_live(request: Optional[Request], user, today: Optional[date] = None) -> dict:
    """首頁會自動更新的那幾塊 HTML，加上 today（伺服器的今天）與 version（這幾塊內容的雜湊）。"""
    today = today or date.today()
    user_id, department = str(user["id"]), user["department"]
    # 「今日事項」小工具與「行程總覽」區塊：行事曆事件、備忘錄，以及各子系統同步進行事曆的
    # 有日期項目（管理部 TODO、行銷課、CRM…），一次整理好（見 iam/portal_schedule.py）。
    schedule = build_schedule(request, user_id, department, today)

    month_start = date(today.year, today.month, 1)
    next_month_start = date(today.year + 1, 1, 1) if today.month == 12 else date(today.year, today.month + 1, 1)
    range_start, range_end = _day_ts(month_start), _day_ts(next_month_start)
    month_events = list_visible_events(user_id, department, range_start, range_end)
    event_markers = event_markers_in_range(month_events, range_start, range_end)

    # 本週行程摘要（見 portal_week_agenda_html）——「本週」跟月曆格子一樣用週日當一週的開頭，
    # 跟中文行事曆慣例、跟格子表頭的「日一二三四五六」一致。獨立查一次（不是從 month_events 篩），
    # 這樣週末剛好跨到下個月時也不會漏掉。
    week_start = today - timedelta(days=(today.weekday() + 1) % 7)
    week_events = [
        event
        for event in list_visible_events(user_id, department, _day_ts(week_start), _day_ts(week_start + timedelta(days=7)))
        if (event.get("entry_type") or "event") == "event"
    ]

    parts = {
        "memos_html": weather_memos_html(schedule["today"], len(schedule["overdue"])),
        "schedule_html": schedule_section_html(schedule),
        # 行事曆小工具：點日期原地顯示這天有沒有事件（見 PORTAL_CALENDAR_SCRIPT），不離開儀表板，
        # 所以 month_calendar_html 不傳 link_base（日期是按鈕不是連結）。
        "calendar_html": month_calendar_html(event_markers, agenda_html=portal_week_agenda_html(week_events, today)),
        "calendar_data_html": portal_calendar_data_html(month_events),
    }
    version = hashlib.sha1(json.dumps(parts, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {"today": today.isoformat(), "version": version, **parts}


PORTAL_LIVE_SCRIPT = f"""<script>
(function () {{
    var body = document.body;
    var version = body.dataset.portalVersion;
    var today = body.dataset.portalToday;
    if (!version || !today) {{ return; }}
    var busy = false;

    function parse(markup) {{
        var template = document.createElement('template');
        template.innerHTML = markup;
        return template.content;
    }}

    function swap(data) {{
        var memos = document.querySelector('.weather-memos');
        var nextMemos = parse(data.memos_html).querySelector('.weather-memos');
        if (memos && nextMemos) {{ memos.innerHTML = nextMemos.innerHTML; }}

        var section = document.getElementById('schedule-section');
        var nextSection = parse(data.schedule_html).getElementById('schedule-section');
        if (section && nextSection) {{
            var scrolls = Array.prototype.map.call(section.querySelectorAll('.schedule-list'), function (list) {{ return list.scrollTop; }});
            section.innerHTML = nextSection.innerHTML;
            if (window.portalScheduleApply) {{ window.portalScheduleApply(); }}
            section.querySelectorAll('.schedule-list').forEach(function (list, index) {{ if (scrolls[index]) {{ list.scrollTop = scrolls[index]; }} }});
        }}

        var grid = document.getElementById('calendar-grid');
        var calendar = parse(data.calendar_html);
        var nextGrid = calendar.getElementById('calendar-grid');
        if (grid && nextGrid) {{ grid.innerHTML = nextGrid.innerHTML; }}
        var nextAgenda = calendar.getElementById('calendar-widget-agenda');
        var nextData = parse(data.calendar_data_html).getElementById('portal-calendar-data');
        if (nextData) {{
            var dataEl = document.getElementById('portal-calendar-data');
            if (dataEl) {{ dataEl.textContent = nextData.textContent; }}
            if (window.portalCalendarRefresh) {{ window.portalCalendarRefresh(nextData.textContent, nextAgenda ? nextAgenda.innerHTML : null); }}
        }}
    }}

    function check() {{
        if (busy || document.hidden) {{ return; }}
        busy = true;
        fetch('/portal/live', {{credentials: 'same-origin', cache: 'no-store', headers: {{'Accept': 'application/json'}}}})
            .then(function (response) {{
                if (!response.ok) {{ throw new Error('portal live ' + response.status); }}
                return response.json();
            }})
            .then(function (data) {{
                if (data.today !== today) {{ location.reload(); return; }}
                if (data.version === version) {{ return; }}
                version = data.version;
                try {{ swap(data); }} catch (error) {{ location.reload(); }}
            }})
            .catch(function () {{ /* 網路暫時不通或登入已過期：這一輪不動作，下一輪再試；登出由 SESSION_WATCH_SCRIPT 處理 */ }})
            .finally(function () {{ busy = false; }});
    }}

    setInterval(check, {POLL_SECONDS * 1000});
    document.addEventListener('visibilitychange', function () {{ if (!document.hidden) {{ check(); }} }});
    window.addEventListener('online', check);
}})();
</script>"""
