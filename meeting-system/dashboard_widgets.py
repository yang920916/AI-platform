import calendar
import html
from datetime import date, datetime, timedelta

TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S%z"


def _parse_record_date(record: dict):
    raw = str(record.get("started_at") or record.get("updated_at") or "")
    try:
        return datetime.strptime(raw, TIMESTAMP_FORMAT).date()
    except Exception:
        return None


def compute_run_stats(records: list[dict], days: int = 14) -> dict:
    """把 load_run_history_records() 的紀錄依日期分桶，給長條圖／月曆／
    今日/本週統計卡片用。全部在這裡一次算好，widgets 本身只負責畫圖。"""
    today = datetime.now().date()
    daily_counts: dict = {(today - timedelta(days=i)): 0 for i in range(days)}
    active_dates = set()
    runs_today = 0
    runs_this_week = 0
    week_start = today - timedelta(days=today.weekday())
    for record in records:
        record_date = _parse_record_date(record)
        if not record_date:
            continue
        active_dates.add(record_date)
        if record_date in daily_counts:
            daily_counts[record_date] += 1
        if record_date == today:
            runs_today += 1
        if record_date >= week_start:
            runs_this_week += 1
    return {
        "daily_counts": daily_counts,
        "active_dates": active_dates,
        "runs_today": runs_today,
        "runs_this_week": runs_this_week,
        "total_runs": len(records),
    }


def stat_card(label: str, value, sublabel: str = "") -> str:
    sub_html = f'<div class="stat-sub">{html.escape(sublabel)}</div>' if sublabel else ""
    return f"""
    <div class="stat-card">
      <div class="stat-label">{html.escape(label)}</div>
      <div class="stat-value">{html.escape(str(value))}</div>
      {sub_html}
    </div>
    """


def bar_chart_svg(daily_counts: dict, width: int = 560, height: int = 140) -> str:
    """近 N 天每日執行次數長條圖，純 Python 算好每根長條高度後直接輸出
    inline SVG，不需要任何 JS 圖表函式庫。"""
    days = sorted(daily_counts.keys())
    if not days:
        return '<div class="muted">尚無資料。</div>'
    max_count = max(daily_counts.values()) or 1
    bar_gap = 6
    bar_width = max(4, (width - bar_gap * (len(days) - 1)) / len(days))
    bars = []
    labels = []
    for idx, day in enumerate(days):
        count = daily_counts[day]
        bar_height = max(2, (count / max_count) * (height - 24))
        x = idx * (bar_width + bar_gap)
        y = height - 20 - bar_height
        bars.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_width:.1f}" height="{bar_height:.1f}" '
            f'rx="3" fill="url(#meeting-bar-gradient)"><title>{day.isoformat()}：{count} 次</title></rect>'
        )
        if idx % 2 == 0:
            labels.append(
                f'<text x="{x + bar_width / 2:.1f}" y="{height - 4}" font-size="9" '
                f'style="fill:var(--chart-label)" text-anchor="middle">{day.strftime("%m/%d")}</text>'
            )
    return f"""
    <svg viewBox="0 0 {width} {height}" width="100%" height="{height}" role="img" aria-label="近 {len(days)} 天執行次數長條圖">
      <defs><linearGradient id="meeting-bar-gradient" x1="0" y1="0" x2="0" y2="1"><stop offset="0" style="stop-color:var(--chart-a)"/><stop offset="1" style="stop-color:var(--chart-b)"/></linearGradient></defs>
      {"".join(bars)}
      {"".join(labels)}
    </svg>
    """


def month_calendar_html(active_dates: set, year: int | None = None, month: int | None = None) -> str:
    """標記有執行紀錄日期的小月曆，用標準庫 calendar.monthcalendar() 排版，
    純 HTML/CSS 呈現，不需要 JS。每一天都是連到「歷史上傳紀錄」頁面、帶
    上該日期查詢字串的連結，點下去就能直接看當天的執行情況。"""
    today = datetime.now().date()
    year = year or today.year
    month = month or today.month
    weeks = calendar.monthcalendar(year, month)
    weekday_labels = ["一", "二", "三", "四", "五", "六", "日"]
    header = "".join(f'<div class="cal-weekday">{d}</div>' for d in weekday_labels)
    rows = []
    for week in weeks:
        for day in week:
            if day == 0:
                rows.append('<div class="cal-day cal-day-empty"></div>')
                continue
            day_date = date(year, month, day)
            classes = "cal-day"
            if day_date == today:
                classes += " cal-day-today"
            if day_date in active_dates:
                classes += " cal-day-active"
            rows.append(
                f'<a class="{classes}" href="/meeting/admin/history?date={day_date.isoformat()}">{day}</a>'
            )
    return f"""
    <div class="calendar">
      <div class="calendar-title">{year} 年 {month} 月</div>
      <div class="calendar-grid">{header}{"".join(rows)}</div>
    </div>
    """


DASHBOARD_WIDGETS_CSS = """
.stats-row{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:16px;margin-bottom:20px}
.stat-card{position:relative;overflow:hidden;background:var(--panel-stat-bg);border:1px solid var(--border);border-radius:17px;padding:18px 19px;box-shadow:var(--shadow);backdrop-filter:blur(22px)}
.stat-card::after{content:"";position:absolute;width:74px;height:74px;border:13px solid rgba(var(--accent-rgb),.07);border-radius:50%;right:-28px;bottom:-35px}
.stat-card:nth-child(2n)::after{border-color:rgba(var(--info-rgb),.075)}
.stat-label{font-size:10px;color:var(--muted);text-transform:uppercase;letter-spacing:.08em;font-weight:700}
.stat-value{font-size:28px;font-weight:780;letter-spacing:-.03em;margin-top:7px;color:var(--text-strong)}
.stat-sub{font-size:10px;color:var(--muted-deep);margin-top:5px}
.dashboard-grid{display:grid;grid-template-columns:2fr 1fr;gap:20px}
.calendar{font-size:12px}
.calendar-title{font-weight:700;margin-bottom:10px;color:var(--text-strong)}
.calendar-grid{display:grid;grid-template-columns:repeat(7,1fr);gap:4px;text-align:center}
.cal-weekday{color:var(--muted-deep);font-size:10px;padding:2px 0}
.cal-day{padding:6px 0;border-radius:6px;display:block;text-decoration:none;color:inherit}
.cal-day:hover{background:var(--surface-hover)}
.cal-day-empty{visibility:hidden}
.cal-day-today{border:1px solid var(--accent)}
.cal-day-active{background:linear-gradient(135deg,var(--accent),var(--accent-strong));color:#fff;box-shadow:0 6px 15px rgba(var(--accent-rgb),.2)}
.cal-day-active:hover{filter:brightness(1.1)}
@media (max-width: 760px){.dashboard-grid{grid-template-columns:1fr}}
"""
