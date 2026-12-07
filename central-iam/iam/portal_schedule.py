"""工具間首頁（/portal）的「行程總覽」：把使用者行事曆裡「有日期的事項」整理成今天、接下來 7 天、已逾期三組。

資料來源只有一個：使用者看得到的行事曆項目。除了使用者自己建立的事件與備忘錄，各子系統（管理部 TODO、
行銷課、需求提報、EduTrack…）只要透過 /api/client-calendar-sync 把「有日期的內容」同步進行事曆
（見 iam/calendar_external.py），就會自動出現在這裡，並標示來源系統、點下去回到來源系統的那一筆。
首頁因此不必知道每個子系統怎麼存日期，新增子系統也不用改首頁。

這裡只做「讀」與「排版」：不改任何行事曆資料。逾期的判斷跟通知中心的「待辦已逾期／備忘錄尚未完成」
同一條規則（主要負責人或協助者、進行中、到期日已過），兩邊看到的會一致。
"""

import html
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import Request

from iam.calendar_service import EVENT_TAG_COLORS, list_visible_events
from iam.db import db
from iam.oauth_clients import notification_target_url

UPCOMING_DAYS = 7
OVERDUE_LOOKBACK_DAYS = 30
# 每組最多送出幾筆（再多的請到行事曆看）；畫面本身是捲動區，不另外截斷，所以來源篩選後的數量才會正確。
MAX_ITEMS_PER_GROUP = 60
LOCAL_SOURCE_KEY = "calendar"
LOCAL_SOURCE_LABEL = "行事曆"

# 同步進來的來源系統各給一個固定的顏色，讓使用者一眼分得出「這是哪個系統的日期」。
# 沒列在這裡的系統（之後新增的）依名稱挑一個固定顏色，不會每次載入換色。
SOURCE_COLORS = {
    "todo": "#2bb8a6",
    "mk-dashboard": "#9b7bff",
    "internal-request-portal": "#e8a23d",
    "edutrack": "#4fb36d",
    "meeting-system": "#4f8cff",
    "crm": "#e0607e",
}
_FALLBACK_COLORS = ("#d96aa7", "#5bb5e0", "#b3b84a", "#e07a5f", "#7ecf9b")
WEEKDAY_LABELS = "一二三四五六日"


def _source_color(source_client_id: Optional[str], fallback_tag: str = "orange") -> str:
    if not source_client_id:
        return EVENT_TAG_COLORS.get(fallback_tag, EVENT_TAG_COLORS["orange"])
    if source_client_id in SOURCE_COLORS:
        return SOURCE_COLORS[source_client_id]
    return _FALLBACK_COLORS[sum(map(ord, source_client_id)) % len(_FALLBACK_COLORS)]


def _day_ts(day: date) -> int:
    return int(datetime.combine(day, datetime.min.time()).timestamp())


def _item_url(request: Optional[Request], event: dict, day: date) -> str:
    if event.get("source_client_id") and request is not None:
        target = notification_target_url(request, event["source_client_id"], event.get("source_path"))
        if target:
            return target
    return f"/calendar?date={day.isoformat()}&event={event['id']}"


def _item_from_event(request: Optional[Request], event: dict, day: date, when: str, overdue: bool = False) -> dict:
    is_memo = (event.get("entry_type") or "event") == "memo"
    source_client_id = event.get("source_client_id")
    return {
        "id": str(event["id"]),
        "title": str(event["title"]),
        "day": day,
        "when": when,
        "kind": "memo" if is_memo else "event",
        "source_key": source_client_id or LOCAL_SOURCE_KEY,
        "source_label": (event.get("source_label") or LOCAL_SOURCE_LABEL) if source_client_id else LOCAL_SOURCE_LABEL,
        "color": _source_color(source_client_id, event.get("tag") or "orange"),
        "done": (event.get("status") or "in_progress") == "completed",
        "overdue": overdue,
        "url": _item_url(request, event, day),
        "external": bool(source_client_id),
        "timed": False,
        "sort_time": "",
    }


def _when_label(event: dict, shown_day: date, first_day: date, last_day: date, today: date) -> tuple[str, bool, str]:
    """（顯示用的時間文字、是不是有明確時間、排序用的時間）。"""
    is_memo = (event.get("entry_type") or "event") == "memo"
    if event.get("source_client_id"):
        return "到期", False, ""
    if is_memo:
        return "備忘", False, ""
    starts = datetime.fromtimestamp(event["starts_at"])
    suffix = ""
    if last_day > shown_day:
        suffix = f" 至 {last_day.month}/{last_day.day}"
    if first_day < shown_day:  # 從之前就開始、還沒結束
        return f"進行中{suffix}", False, ""
    if event["is_all_day"]:
        return f"全天{suffix}", False, ""
    return f"{starts.strftime('%H:%M')}{suffix}", True, starts.strftime("%H:%M")


def list_overdue_events(user_id: str, today: date) -> list[dict]:
    """主要負責人或協助者、進行中、到期日已過的項目（跟通知中心的逾期提醒同一條規則），最久的在前。"""
    with db() as conn:
        rows = conn.execute(
            """
            SELECT calendar_events.id, calendar_events.title, calendar_events.tag, calendar_events.due_on,
                   calendar_events.entry_type, calendar_events.status, calendar_events.starts_at, calendar_events.ends_at,
                   calendar_events.is_all_day, calendar_events.source_client_id, calendar_events.source_label,
                   calendar_events.source_path
            FROM calendar_events
            LEFT JOIN calendar_event_participants participant
              ON participant.event_id = calendar_events.id AND participant.user_id = ?
            WHERE calendar_events.status = 'in_progress'
              AND calendar_events.due_on IS NOT NULL
              AND calendar_events.due_on < ? AND calendar_events.due_on >= ?
              AND (calendar_events.owner_user_id = ? OR participant.user_id IS NOT NULL)
            ORDER BY calendar_events.due_on, calendar_events.starts_at, calendar_events.id
            """,
            (user_id, today, today - timedelta(days=OVERDUE_LOOKBACK_DAYS), user_id),
        ).fetchall()
    return [dict(row) for row in rows]


def build_schedule(request: Optional[Request], user_id: str, department: Optional[str], today: Optional[date] = None) -> dict:
    """{"today": [...], "upcoming": [...], "overdue": [...], "sources": [{key,label,color,count}], "truncated": bool}。"""
    today = today or date.today()
    window_end = today + timedelta(days=UPCOMING_DAYS + 1)  # 不含：今天加上接下來 7 天
    events = list_visible_events(str(user_id), department, _day_ts(today), _day_ts(window_end))

    today_items: list[dict] = []
    upcoming_items: list[dict] = []
    for event in events:
        if (event.get("status") or "in_progress") == "cancelled":
            continue
        first_day = date.fromtimestamp(event["starts_at"])
        last_day = date.fromtimestamp(max(event["ends_at"] - 1, event["starts_at"]))
        shown_day = max(first_day, today)
        if shown_day >= window_end:
            continue
        when, timed, sort_time = _when_label(event, shown_day, first_day, last_day, today)
        item = _item_from_event(request, event, shown_day, when)
        item["timed"], item["sort_time"] = timed, sort_time
        (today_items if shown_day == today else upcoming_items).append(item)

    def order(item: dict) -> tuple:
        # 同一天：有明確時間的排前面（依時間），再來全天／備忘／到期，最後依標題。
        return (item["day"], 0 if item["timed"] else 1, item["sort_time"], item["source_label"], item["title"])

    today_items.sort(key=order)
    upcoming_items.sort(key=order)
    overdue_items = []
    for event in list_overdue_events(str(user_id), today):
        due = event["due_on"]
        days = (today - due).days
        overdue_items.append(_item_from_event(request, event, due, f"逾期 {days} 天", overdue=True))

    truncated = any(len(group) > MAX_ITEMS_PER_GROUP for group in (today_items, upcoming_items, overdue_items))
    groups = {
        "today": today_items[:MAX_ITEMS_PER_GROUP],
        "upcoming": upcoming_items[:MAX_ITEMS_PER_GROUP],
        "overdue": overdue_items[:MAX_ITEMS_PER_GROUP],
    }
    sources: dict[str, dict] = {}
    for group in groups.values():
        for item in group:
            source = sources.setdefault(
                item["source_key"], {"key": item["source_key"], "label": item["source_label"], "color": item["color"], "count": 0}
            )
            source["count"] += 1
    # 行事曆排第一，其他系統依代號排（系統改顯示名稱不會讓按鈕順序跟著跳）。
    ordered_sources = sorted(sources.values(), key=lambda s: (s["key"] != LOCAL_SOURCE_KEY, s["key"]))
    for source in ordered_sources:
        if source["key"] == LOCAL_SOURCE_KEY:
            source["color"] = EVENT_TAG_COLORS["orange"]
    return {**groups, "sources": ordered_sources, "truncated": truncated, "today_date": today}


# ── 排版 ────────────────────────────────────────────────────────────────

def _row_html(item: dict) -> str:
    classes = "schedule-item" + (" is-done" if item["done"] else "") + (" is-overdue" if item["overdue"] else "")
    # 連到來源系統的項目跟「我的應用系統」卡片一樣在同一個分頁切換過去，不另開新分頁：
    # 有些瀏覽器（Safari 的新分頁設定、內嵌的瀏覽面板）會把 target="_blank" 的連結開在背景或直接擋掉，
    # 使用者就會覺得「點了沒反應」。
    badge = (
        "" if item["source_key"] == LOCAL_SOURCE_KEY
        else f'<span class="schedule-source" style="--source-color:{html.escape(item["color"])}">{html.escape(item["source_label"])}</span>'
    )
    return (
        f'<a class="{classes}" data-source="{html.escape(item["source_key"], quote=True)}" href="{html.escape(item["url"], quote=True)}">'
        f'<span class="schedule-dot" style="background:{html.escape(item["color"])}"></span>'
        f'<span class="schedule-when">{html.escape(item["when"])}</span>'
        f'<span class="schedule-text"><span class="schedule-title">{html.escape(item["title"])}</span>{badge}</span></a>'
    )


def _day_heading(day: date, today: date) -> str:
    if day == today + timedelta(days=1):
        return f"明天 {day.month}/{day.day}（{WEEKDAY_LABELS[day.weekday()]}）"
    return f"{day.month}/{day.day}（週{WEEKDAY_LABELS[day.weekday()]}）"


def _card_html(title: str, modifier: str, items: list[dict], empty_text: str, today: date, group_by_day: bool) -> str:
    if group_by_day:
        body, current = [], None
        for item in items:
            if item["day"] != current:
                current = item["day"]
                body.append(f'<div class="schedule-day">{html.escape(_day_heading(current, today))}</div>')
            body.append(_row_html(item))
        rows = "".join(body)
    else:
        rows = "".join(_row_html(item) for item in items)
    return (
        f'<div class="schedule-card {modifier}"><div class="schedule-card-head"><h3>{html.escape(title)}</h3>'
        f'<span class="schedule-count">{len(items)}</span></div>'
        f'<div class="schedule-list">{rows}</div>'
        f'<p class="schedule-empty"{" hidden" if items else ""}>{html.escape(empty_text)}</p></div>'
    )


def schedule_section_html(schedule: dict) -> str:
    today = schedule["today_date"]
    sources = schedule["sources"]
    chips = "".join(
        f'<button type="button" class="schedule-chip" data-source="{html.escape(s["key"], quote=True)}" aria-pressed="true" '
        f'style="--source-color:{html.escape(s["color"])}"><span class="schedule-chip-dot"></span>{html.escape(s["label"])}'
        f'<span class="schedule-chip-count">{s["count"]}</span></button>'
        for s in sources
    )
    filters = f'<div class="schedule-filters" role="group" aria-label="依來源篩選">{chips}</div>' if len(sources) > 1 else ""
    cards = [
        _card_html("今天", "is-today", schedule["today"], "今天沒有排定的事項。", today, False),
        _card_html(f"接下來 {UPCOMING_DAYS} 天", "is-upcoming", schedule["upcoming"], "接下來幾天沒有排定的事項。", today, True),
    ]
    if schedule["overdue"]:
        cards.append(_card_html("已逾期", "is-overdue-card", schedule["overdue"], "沒有逾期的事項。", today, False))
    more = (
        '<p class="schedule-more">事項很多，這裡只列出最近的一部分，完整內容請到 <a href="/calendar">行事曆</a> 查看。</p>'
        if schedule["truncated"] else ""
    )
    return f"""
    <section class="schedule-section" id="schedule-section" aria-labelledby="schedule-title">
      <div class="section-head"><div><h2 id="schedule-title">行程總覽</h2><span class="schedule-sub">行事曆與各系統裡有日期的事項</span></div>{filters}</div>
      <div class="schedule-grid">{''.join(cards)}</div>
      {more}
    </section>
    """


SCHEDULE_CSS = """
.schedule-section{margin-top:34px}
.schedule-section .section-head{margin:0 0 14px;gap:16px;flex-wrap:wrap}
.schedule-sub{display:block;margin-top:3px;color:#9fa4d1;font-size:13px}
.schedule-filters{display:flex;flex-wrap:wrap;gap:8px}
.schedule-chip{display:inline-flex;align-items:center;gap:7px;padding:6px 12px;border-radius:999px;border:1px solid rgba(255,255,255,.18);background:rgba(255,255,255,.06);color:#fff;font:inherit;font-size:12px;font-weight:700;cursor:pointer;transition:.2s}
.schedule-chip:hover{border-color:var(--source-color,#eb670e)}
.schedule-chip-dot{width:8px;height:8px;border-radius:50%;background:var(--source-color,#eb670e)}
.schedule-chip-count{color:#9fa4d1;font-weight:600}
.schedule-chip.is-off{opacity:.45;background:transparent}
.schedule-chip.is-off .schedule-chip-dot{background:transparent;box-shadow:inset 0 0 0 1.5px var(--source-color,#9fa4d1)}
.schedule-chip:focus-visible,.schedule-item:focus-visible{outline:3px solid #f0b86e;outline-offset:2px}
.schedule-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(290px,1fr));gap:16px;align-items:start}
.schedule-card{background:rgba(42,53,130,.4);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);border:1px solid rgba(255,255,255,.14);border-radius:18px;padding:18px 20px;min-width:0;box-shadow:0 10px 30px rgba(0,0,0,.3)}
.schedule-card.is-today{border-color:rgba(235,103,14,.45)}
.schedule-card.is-overdue-card{border-color:rgba(229,72,77,.5)}
.schedule-card-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:10px}
.schedule-card-head h3{margin:0;font-size:15px;color:#fff}
.schedule-count{min-width:24px;padding:2px 8px;border-radius:999px;background:rgba(255,255,255,.12);color:#fff;font-size:12px;font-weight:800;text-align:center}
.is-overdue-card .schedule-count{background:#e5484d}
.schedule-list{display:flex;flex-direction:column;gap:3px;max-height:340px;overflow-y:auto;padding-right:2px;scrollbar-width:thin}
.schedule-day{margin:10px 0 2px;color:#ffe0c7;font-size:11px;font-weight:800}
.schedule-day:first-child{margin-top:0}
.schedule-item{display:flex;align-items:flex-start;gap:8px;min-width:0;padding:8px 10px;border-radius:10px;background:rgba(255,255,255,.055);color:#fff;text-decoration:none;font-size:13px}
.schedule-item[hidden],.schedule-day[hidden],.schedule-empty[hidden]{display:none}
.schedule-item:hover{background:rgba(255,255,255,.12)}
.schedule-dot{width:8px;height:8px;margin-top:5px;border-radius:50%;flex:none;box-shadow:0 0 0 1px rgba(15,18,50,.2)}
.schedule-when{flex:none;min-width:44px;padding-top:1px;color:rgba(255,255,255,.65);font-size:11px;font-weight:750;white-space:nowrap}
.schedule-text{flex:1;min-width:0;line-height:1.5;overflow-wrap:anywhere}
.schedule-title{font-weight:650}
.schedule-source{display:inline-block;margin-left:6px;vertical-align:1px;padding:1px 8px;border-radius:999px;border:1px solid var(--source-color,#9fa4d1);color:#fff;font-size:10px;font-weight:800;white-space:nowrap}
.schedule-item.is-done .schedule-title{text-decoration:line-through;opacity:.6}
.schedule-item.is-overdue .schedule-when{color:#ff8f93}
.schedule-empty{margin:0;color:#9fa4d1;font-size:13px;line-height:1.6}
.schedule-more{margin:12px 0 0;color:#9fa4d1;font-size:12px}
.schedule-more a{color:#f0b86e}
:root[data-theme="light"] .schedule-sub,:root[data-theme="light"] .schedule-empty,:root[data-theme="light"] .schedule-more,:root[data-theme="light"] .schedule-chip-count{color:#687389}
:root[data-theme="light"] .schedule-card{background:rgba(255,255,255,.86);border-color:rgba(35,49,78,.13);box-shadow:0 8px 24px rgba(33,44,70,.1)}
:root[data-theme="light"] .schedule-card.is-today{border-color:rgba(235,103,14,.5)}
:root[data-theme="light"] .schedule-card.is-overdue-card{border-color:rgba(229,72,77,.5)}
:root[data-theme="light"] .schedule-card-head h3,:root[data-theme="light"] .schedule-item,:root[data-theme="light"] .schedule-source,:root[data-theme="light"] .schedule-chip{color:#172033}
:root[data-theme="light"] .schedule-count{background:rgba(35,49,78,.09);color:#172033}
:root[data-theme="light"] .is-overdue-card .schedule-count{background:#e5484d;color:#fff}
:root[data-theme="light"] .schedule-item{background:rgba(35,49,78,.045)}
:root[data-theme="light"] .schedule-item:hover{background:rgba(35,49,78,.09)}
:root[data-theme="light"] .schedule-when{color:#687389}
:root[data-theme="light"] .schedule-item.is-overdue .schedule-when{color:#c4262b}
:root[data-theme="light"] .schedule-day{color:#8e4b1c}
:root[data-theme="light"] .schedule-chip{background:#fff;border-color:rgba(35,49,78,.18)}
:root[data-theme="light"] .schedule-more a{color:#b94708}
@media(max-width:800px){.schedule-grid{grid-template-columns:1fr}.schedule-list{max-height:300px}}
"""


# 來源篩選：只在瀏覽器端隱藏／顯示列，不重新向伺服器要資料。選擇記在這個瀏覽器（localStorage，讀寫失敗就只是不記住）。
SCHEDULE_SCRIPT = """<script>
(function () {
    var section = document.getElementById('schedule-section');
    if (!section) { return; }
    var KEY = 'portal-schedule-hidden-sources';
    var hidden = [];
    try { hidden = JSON.parse(localStorage.getItem(KEY) || '[]'); if (!Array.isArray(hidden)) { hidden = []; } } catch (e) { hidden = []; }

    // 篩選按鈕與清單會在首頁自動更新時被換掉（iam/portal_live.py），所以每次都重新找，不留舊元素的參照。
    function apply() {
        section.querySelectorAll('.schedule-chip').forEach(function (chip) {
            var off = hidden.indexOf(chip.dataset.source) !== -1;
            chip.classList.toggle('is-off', off);
            chip.setAttribute('aria-pressed', off ? 'false' : 'true');
        });
        section.querySelectorAll('.schedule-card').forEach(function (card) {
            var visible = 0;
            var heading = null;
            var headingHasRows = false;
            card.querySelectorAll('.schedule-list > *').forEach(function (node) {
                if (node.classList.contains('schedule-day')) {
                    if (heading) { heading.hidden = !headingHasRows; }
                    heading = node;
                    headingHasRows = false;
                    return;
                }
                node.hidden = hidden.indexOf(node.dataset.source) !== -1;
                if (!node.hidden) { visible += 1; headingHasRows = true; }
            });
            if (heading) { heading.hidden = !headingHasRows; }
            card.querySelector('.schedule-count').textContent = visible;
            card.querySelector('.schedule-empty').hidden = visible > 0;
        });
    }

    section.addEventListener('click', function (event) {
        var chip = event.target.closest('.schedule-chip');
        if (!chip) { return; }
        var key = chip.dataset.source;
        var index = hidden.indexOf(key);
        if (index === -1) { hidden.push(key); } else { hidden.splice(index, 1); }
        try { localStorage.setItem(KEY, JSON.stringify(hidden)); } catch (e) { /* 記不住就算了 */ }
        apply();
    });
    window.portalScheduleApply = apply;
    apply();
})();
</script>"""
