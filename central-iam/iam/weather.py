import urllib.error
import urllib.request
import html
import json
import os
import time
from datetime import date
from typing import Optional
from iam.calendar_service import EVENT_TAG_COLORS


# 即時天氣：Open-Meteo 是公開 API，不需要申請金鑰，經緯度預設是高雄市中心
# 座標，可用 WEATHER_LATITUDE／WEATHER_LONGITUDE／WEATHER_LOCATION_LABEL
# 這三個環境變數改成其他城市，不用改程式碼。
WEATHER_LATITUDE = float(os.getenv("WEATHER_LATITUDE", "22.6273"))
WEATHER_LONGITUDE = float(os.getenv("WEATHER_LONGITUDE", "120.3014"))
WEATHER_LOCATION_LABEL = os.getenv("WEATHER_LOCATION_LABEL", "高雄")
WEATHER_CACHE_TTL_SECONDS = 1800

_weather_cache: dict = {"data": None, "fetched_at": 0.0}

# WMO 天氣代碼對照表，出處：Open-Meteo API 文件（open-meteo.com/en/docs）
# 的 "WMO Weather interpretation codes"，只挑會實際出現在台灣氣候的代碼。
WEATHER_CODE_LABELS: dict[int, str] = {
    0: "晴朗", 1: "晴時多雲", 2: "多雲", 3: "陰天",
    45: "有霧", 48: "霧淞",
    51: "毛毛雨", 53: "毛毛雨", 55: "毛毛雨",
    56: "凍雨", 57: "凍雨",
    61: "小雨", 63: "中雨", 65: "大雨",
    66: "凍雨", 67: "凍雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "陣雪",
    80: "陣雨", 81: "陣雨", 82: "強陣雨",
    85: "陣雪", 86: "強陣雪",
    95: "雷雨", 96: "雷雨挾冰雹", 99: "強雷雨挾冰雹",
}


def fetch_weather() -> Optional[dict]:
    """結果快取 30 分鐘——氣溫不會秒級變化，/portal 每次載入都重打一次
    外部 API 沒有必要。查詢失敗時寧可回傳上一次的快取結果（就算過期），
    也不要讓卡片內容忽有忽無；只有「從來沒查到過」才回 None，讓歡迎
    卡片乾脆不顯示天氣，不留一個空白區塊。"""
    now = time.time()
    cached = _weather_cache["data"]
    if cached and now - _weather_cache["fetched_at"] < WEATHER_CACHE_TTL_SECONDS:
        return cached
    url = (
        "https://api.open-meteo.com/v1/forecast?"
        f"latitude={WEATHER_LATITUDE}&longitude={WEATHER_LONGITUDE}"
        "&current=temperature_2m,weather_code&timezone=Asia%2FTaipei"
    )
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            payload = json.loads(response.read())
        current = payload.get("current") or {}
        code = int(current.get("weather_code", 0))
        label = WEATHER_CODE_LABELS.get(code, "—")
        data = {"temperature": round(current.get("temperature_2m", 0)), "label": label}
        _weather_cache["data"] = data
        _weather_cache["fetched_at"] = now
        return data
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, json.JSONDecodeError):
        return cached


def weather_memos_html(today_items: Optional[list[dict]] = None, overdue_count: int = 0) -> str:
    """小工具裡的「今日事項」區塊（標題列＋事項列）。獨立成一個函式，是因為首頁開著不動時
    會自動更新這一塊（見 iam/portal_live.py），畫面第一次載入與之後的更新要用同一份排版，
    才不會更新之後長得不一樣；天氣與時鐘不在這裡，更新時不會被動到。

    today_items 是今天的事項（行事曆事件、備忘錄，以及各子系統同步進來的到期項目），可以是
    portal_schedule.build_schedule 的項目（有 url、color），也可以是只有 title／tag 的備忘錄列
    （沒有 url 就連去行事曆當天）。overdue_count 是已逾期的筆數，有逾期才多一行提示。"""
    today = date.today()
    items = today_items or []
    calendar_day_url = f"/calendar?date={today.isoformat()}"
    memo_rows = []
    for item in items[:4]:
        color = item.get("color") or EVENT_TAG_COLORS.get(item.get("tag"), "#eb670e")
        url = item.get("url") or calendar_day_url
        # 連到來源系統的項目在同一個分頁切換過去（跟行程總覽、系統卡片一致，見 portal_schedule._row_html）。
        memo_rows.append(
            f'<a class="weather-memo-item" href="{html.escape(url, quote=True)}">'
            f'<span class="weather-memo-dot" style="background:{html.escape(str(color))}"></span>'
            f'<span>{html.escape(str(item["title"]))}</span></a>'
        )
    remaining = max(0, len(items) - 4)
    if memo_rows:
        memo_body = "".join(memo_rows)
        if remaining:
            memo_body += f'<a class="weather-memo-more" href="#schedule-section">另有 {remaining} 筆，查看全部</a>'
    else:
        memo_body = '<p class="weather-memo-empty">今天沒有排定的事項</p>'
    if overdue_count:
        memo_body += f'<a class="weather-memo-overdue" href="#schedule-section">另有 {overdue_count} 項已逾期</a>'
    return f"""<div class="weather-memos">
        <div class="weather-memos-head"><span>今日事項</span><a href="{calendar_day_url}">行事曆</a></div>
        <div class="weather-memo-list">{memo_body}</div>
      </div>"""


def weather_widget_html(today_items: Optional[list[dict]] = None, overdue_count: int = 0, memos_html: Optional[str] = None) -> str:
    """/portal 的天氣、日期、時鐘與「今日事項」小工具。今日事項是核心個人
    提醒，因此即使外部天氣服務暫時無法連線，卡片仍會用預設天氣狀態顯示，
    不會連帶把使用者自己的事項藏起來。事項的排版在 weather_memos_html；
    首頁已經先排好（iam/portal_live.py）就用 memos_html 直接帶進來。"""
    weather = fetch_weather() or {"temperature": "--", "label": "天氣暫時無法取得"}
    today = date.today()
    weekday_label = "一二三四五六日"[today.weekday()]
    return f"""
    <div class="weather-widget">
      <div class="weather-top">
        <div class="weather-readout">
          <span class="weather-temp">{weather['temperature']}°</span>
          <span class="weather-label">{html.escape(weather['label'])}・{html.escape(WEATHER_LOCATION_LABEL)}</span>
        </div>
      </div>
      <div class="weather-divider"></div>
      <div class="weather-date">{today.month} 月 {today.day} 日 星期{weekday_label}</div>
      <div class="weather-clock" id="live-clock">--:--</div>
      {memos_html if memos_html is not None else weather_memos_html(today_items, overdue_count)}
    </div>
    """


WEATHER_WIDGET_CSS = """
.weather-widget{background:rgba(255,255,255,.08);backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);border:1px solid rgba(255,255,255,.22);border-radius:18px;padding:18px 22px;min-width:0}
.weather-top{display:flex;align-items:center;margin-bottom:14px}
.weather-readout{display:flex;flex-direction:column;gap:2px}
.weather-temp{font-size:26px;font-weight:800;color:#ffffff;line-height:1}
.weather-label{font-size:11px;color:rgba(255,255,255,.75);white-space:nowrap}
.weather-divider{height:1px;background:rgba(255,255,255,.18);margin-bottom:12px}
.weather-date{font-size:11px;color:rgba(255,255,255,.7);margin-bottom:4px}
.weather-clock{font-size:22px;font-weight:800;color:#ffffff;letter-spacing:.03em;font-variant-numeric:tabular-nums}
.weather-memos{margin-top:14px;padding-top:12px;border-top:1px solid rgba(255,255,255,.18)}
.weather-memos-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:7px;color:#ffffff;font-size:11px;font-weight:800}
.weather-memos-head a,.weather-memo-more{color:#ffe0c7;text-decoration:none;font-weight:750}
.weather-memo-list{display:flex;flex-direction:column;gap:3px}
.weather-memo-item{display:flex;align-items:center;gap:7px;min-width:0;padding:5px 6px;border-radius:7px;color:#ffffff;text-decoration:none;font-size:11px;background:rgba(255,255,255,.055)}
.weather-memo-item:hover{background:rgba(255,255,255,.12)}
.weather-memo-item span:last-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.weather-memo-dot{width:7px;height:7px;border-radius:50%;flex:none;box-shadow:0 0 0 1px rgba(15,18,50,.2)}
.weather-memo-empty{margin:0;color:rgba(255,255,255,.62);font-size:11px;line-height:1.5}
.weather-memo-more{display:block;margin-top:5px;font-size:10px}
.weather-memo-overdue{display:block;margin-top:5px;font-size:10px;font-weight:800;color:#ff9a9d;text-decoration:none}
:root[data-theme="light"] .weather-memo-overdue{color:#c4262b}
"""
