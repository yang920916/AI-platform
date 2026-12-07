import html
import re

import markdown as _markdown

from public_theme import theme_bootstrap

_LIST_ITEM_RE = re.compile(r"^[ ]{0,3}(?:[-*+]|\d+[.)])[ \t]+\S")


def _blank_line_before_lists(text: str) -> str:
    """Python-Markdown 要求清單前面必須空一行，不然「**確認事項**\n- 項目一\n- 項目二」
    整串會被當成同一個段落，畫面上變成「確認事項 - 項目一 - 項目二」擠成一行，標籤跟內容
    分不開。「議題與重點」的內容（transcript_cleaning.render_topic_clusters_markdown）就是
    這種寫法，所以在顯示層補上空行——這樣已經產生的舊紀錄也會一起變好，不用重跑分析。
    只在「清單第一項」前補，已經在清單裡、縮排的接續行、表格列、程式碼區塊都不動。"""
    out: list[str] = []
    prev = ""
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        elif (
            not in_fence
            and _LIST_ITEM_RE.match(line)
            and prev.strip()
            and not prev[:1].isspace()
            and not _LIST_ITEM_RE.match(prev)
            and not prev.lstrip().startswith("|")
        ):
            out.append("")
        out.append(line)
        prev = line
    return "\n".join(out)


# 「議題與重點」每個議題底下的三種小標籤（確認事項／決議／待確認事項）：顏色不同，
# 一眼就分得出哪一段是已經確認的、哪一段是決議、哪一段還需要有人回頭確認。
TOPIC_LABEL_CLASSES = {"確認事項": "is-fact", "決議": "is-decision", "待確認事項": "is-open"}


def decorate_topic_labels(body_html: str) -> str:
    for label, label_class in TOPIC_LABEL_CLASSES.items():
        body_html = body_html.replace(
            f"<p><strong>{label}</strong></p>",
            f'<p class="topic-label {label_class}"><strong>{label}</strong></p>',
        )
    return body_html


def render_markdown(text: str) -> str:
    """會議紀錄、議題分析、待辦事項表格等內容原本存的是 Markdown 字串
    （之前靠 Gradio 的 gr.Markdown 元件轉成畫面），這裡統一轉成 HTML，
    避免每個頁面各自處理或直接把 `##`/`|---|` 這種原始語法丟給使用者看。"""
    return _markdown.markdown(_blank_line_before_lists(text or ""), extensions=["tables"])


# Cache-Control: no-store 已經不足以阻止現代瀏覽器（尤其 Chrome 96+）把頁面存進
# bfcache（上一頁/下一頁快取）——bfcache 還原時只會重播記憶體中的舊畫面，完全
# 不會重新跟伺服器要資料。這裡用 pageshow 事件偵測「這次顯示是從 bfcache 還原
# 的」（event.persisted），偵測到就強制整頁重新載入。工作進度、佇列狀態這類
# 時間敏感內容尤其容易踩到這個問題，比 central-iam 更需要這個保護。
BFCACHE_BUSTER_SCRIPT = """<script>
window.addEventListener('pageshow', function (event) {
    if (event.persisted) {
        location.reload();
    }
});
</script>"""

# 定期問一次 gateway.py 的 /session-check：這個裝置在會議系統的本地登入
# 狀態，是不是還跟中央 IAM 那邊「目前唯一有效的登入」對得起來（見
# gateway.py 的 callback()／session_check() 說明）。對不起來代表帳號在
# 別的裝置重新登入過，這裡就主動導去 /kicked 顯示明確原因，不用等使用者
# 自己點下一步操作才發現被登出。
#
# 同一支輪詢也順便帶回使用者在 central-iam 選的淺色／深色（見 gateway.py 的
# session_check()，每次都直接問 central-iam、不吃快取）：已開著的分頁最慢 20 秒內會跟上，
# 切回這個分頁（visibilitychange／focus）或剛載入時則立刻核對一次。
#
# 要「即時」就靠 cookie：central-iam 的 theme.js 在使用者按下切換的當下會寫一個
# platform-theme cookie，cookie 是依主機名稱共用、不分 port 的，所以這裡每 0.5 秒讀一次本機
# cookie（不用打網路），看到它「變了」就立刻換。只在 cookie 的值『改變』時才套用（邊緣觸發），
# 不是每次都拿 cookie 跟畫面比對——否則在別的裝置改了偏好、這個瀏覽器的 cookie 還是舊值時，
# cookie 會一直把伺服器查到的新值蓋回去。
SESSION_WATCH_SCRIPT = """<script>
(function () {
    function applyTheme(theme) {
        if (theme !== 'light' && theme !== 'dark') return;
        if (document.documentElement.dataset.theme === theme) return;
        document.documentElement.dataset.theme = theme;
        try { localStorage.setItem('platform-theme', theme); } catch (e) {}
    }
    function readThemeCookie() {
        var m = document.cookie.match(/(?:^|;\s*)platform-theme=(light|dark)(?:;|$)/);
        return m ? m[1] : null;
    }
    var lastThemeCookie = readThemeCookie();
    function watchThemeCookie() {
        var current = readThemeCookie();
        if (current && current !== lastThemeCookie) applyTheme(current);
        lastThemeCookie = current;
    }
    function checkSession() {
        fetch('/session-check', {credentials: 'same-origin'})
            .then(function (r) { return r.json(); })
            .then(function (data) {
                if (data && data.kicked) {
                    location.href = '/kicked';
                    return;
                }
                if (data) applyTheme(data.theme);
            })
            .catch(function () {});
    }
    function checkNow() { watchThemeCookie(); checkSession(); }
    setInterval(checkSession, 20000);
    setInterval(watchThemeCookie, 500);
    document.addEventListener('visibilitychange', function () {
        if (!document.hidden) checkNow();
    });
    window.addEventListener('focus', checkNow);
    checkSession();
})();
</script>"""

NAV_ITEMS = [
    {"key": "upload", "label": "開始整理", "href": "/meeting/user/", "roles": {"user", "admin"}, "icon": "sparkles", "group": "meeting"},
    {"key": "results", "label": "整理結果", "href": "/meeting/user/results", "roles": {"user", "admin"}, "icon": "file-text", "group": "meeting"},
    {"key": "user-history", "label": "歷史結果", "href": "/meeting/user/history", "roles": {"user", "admin"}, "icon": "clock", "group": "meeting"},
    {"key": "dashboard", "label": "總覽", "href": "/meeting/admin/", "roles": {"admin"}, "icon": "dashboard", "group": "admin"},
    {"key": "jobs", "label": "工作佇列", "href": "/meeting/admin/jobs", "roles": {"admin"}, "icon": "activity", "group": "admin"},
    {"key": "candidates", "label": "知識候選審核", "href": "/meeting/admin/candidates", "roles": {"admin"}, "icon": "check-circle", "group": "admin"},
    {"key": "knowledge-base", "label": "知識庫管理", "href": "/meeting/admin/knowledge-base", "roles": {"admin"}, "icon": "layers", "group": "admin"},
    {"key": "audit", "label": "管理日誌", "href": "/meeting/admin/audit", "roles": {"admin"}, "icon": "shield", "group": "admin"},
    {"key": "history", "label": "歷史上傳紀錄", "href": "/meeting/admin/history", "roles": {"admin"}, "icon": "archive", "group": "admin"},
    {"key": "logs", "label": "錯誤與執行紀錄", "href": "/meeting/admin/logs", "roles": {"admin"}, "icon": "alert", "group": "admin"},
]


ICON_DEFS = {
    "mic": '<path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="22"/><line x1="8" y1="22" x2="16" y2="22"/>',
    "home": '<path d="m3 9 9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><polyline points="9 22 9 12 15 12 15 22"/>',
    "logout": '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/>',
    "sparkles": '<path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3L21 12l-5.8-1.9a2 2 0 0 1-1.3-1.3Z"/><path d="M19 4v4M21 6h-4"/>',
    "clock": '<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>',
    "check": '<polyline points="20 6 9 17 4 12"/>',
    "plus": '<line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/>',
    "check-circle": '<path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/>',
    "ban": '<circle cx="12" cy="12" r="10"/><line x1="4.93" y1="4.93" x2="19.07" y2="19.07"/>',
    "stop": '<circle cx="12" cy="12" r="10"/><rect x="9" y="9" width="6" height="6" rx="1"/>',
    "alert": '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>',
    "tool": '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>',
    "headphones": '<path d="M3 18v-6a9 9 0 0 1 18 0v6"/><path d="M21 19a2 2 0 0 1-2 2h-1a2 2 0 0 1-2-2v-3a2 2 0 0 1 2-2h3zM3 19a2 2 0 0 0 2 2h1a2 2 0 0 0 2-2v-3a2 2 0 0 0-2-2H3z"/>',
    "layers": '<path d="m12 2 10 5-10 5-10-5z"/><path d="m2 17 10 5 10-5"/><path d="m2 12 10 5 10-5"/>',
    "file-text": '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/>',
    "dashboard": '<rect x="3" y="3" width="7" height="7" rx="2"/><rect x="14" y="3" width="7" height="7" rx="2"/><rect x="3" y="14" width="7" height="7" rx="2"/><rect x="14" y="14" width="7" height="7" rx="2"/>',
    "activity": '<path d="M3 12h4l3-8 4 16 3-8h4"/>',
    "shield": '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10Z"/><path d="m9 12 2 2 4-4"/>',
    "archive": '<rect x="3" y="4" width="18" height="5" rx="1"/><path d="M5 9v10a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V9M10 13h4"/>',
    "settings": '<path d="M12 15.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7Z"/><path d="M19.4 15a1.7 1.7 0 0 0 .34 1.88l.06.06-2.86 2.86-.06-.06A1.7 1.7 0 0 0 15 19.4a1.7 1.7 0 0 0-1 .6 1.7 1.7 0 0 0-.4 1.1V21H9.6v-.1A1.7 1.7 0 0 0 8.6 19.4a1.7 1.7 0 0 0-1.88.34l-.06.06-2.86-2.86.06-.06A1.7 1.7 0 0 0 4.2 15a1.7 1.7 0 0 0-.6-1 1.7 1.7 0 0 0-1.1-.4H2.4V9.6h.1A1.7 1.7 0 0 0 4 8.6a1.7 1.7 0 0 0-.34-1.88l-.06-.06L6.46 3.8l.06.06A1.7 1.7 0 0 0 8.4 4.2a1.7 1.7 0 0 0 1-.6 1.7 1.7 0 0 0 .4-1.1V2.4h4v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.88-.34l.06-.06 2.86 2.86-.06.06A1.7 1.7 0 0 0 19.2 8.4a1.7 1.7 0 0 0 .6 1 1.7 1.7 0 0 0 1.1.4h.1v4h-.1a1.7 1.7 0 0 0-1.5 1.2Z"/>',
}


def icon_svg(name: str, size: int = 18, extra_class: str = "", stroke_width: float = 2.0) -> str:
    inner = ICON_DEFS.get(name, "")
    classes = f"ui-icon {extra_class}".strip()
    return (
        f'<svg class="{classes}" width="{size}" height="{size}" viewBox="0 0 24 24" '
        f'fill="none" stroke="currentColor" stroke-width="{stroke_width}" '
        f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" role="img">'
        f'{inner}</svg>'
    )


def nav_sidebar(active_key: str, role: str) -> str:
    groups = {"meeting": [], "admin": []}
    for item in NAV_ITEMS:
        if role not in item["roles"]:
            continue
        active_class = " is-active" if item["key"] == active_key else ""
        groups[item["group"]].append(
            f'<a class="nav-link{active_class}" href="{item["href"]}">'
            f'{icon_svg(item["icon"], 18)}<span>{html.escape(item["label"])}</span></a>'
        )
    meeting_group = (
        f'<div class="nav-group"><div class="nav-group-label">Meeting</div>{"".join(groups["meeting"])}</div>'
        if groups["meeting"] else ""
    )
    admin_group = (
        f'<div class="nav-group"><div class="nav-group-label">Administration</div>{"".join(groups["admin"])}</div>'
        if groups["admin"] else ""
    )
    settings_link = ""
    if role == "admin":
        active_class = " is-active" if active_key == "settings" else ""
        settings_link = (
            f'<a class="nav-link nav-settings{active_class}" href="/meeting/admin/settings">'
            f'{icon_svg("settings", 18)}<span>系統設定</span></a>'
        )
    return f"""
    <nav class="sidebar" aria-label="會議系統導覽">
      <div class="sidebar-brand">
        <span class="sidebar-brand-mark">{icon_svg("mic", 21)}</span>
        <span class="sidebar-brand-copy"><strong>AI 會議整理</strong><small>Meeting intelligence</small></span>
      </div>
      <div class="sidebar-links">{meeting_group}{admin_group}</div>
      <div class="sidebar-footer">
        {settings_link}
        <a class="nav-link" href="/home">{icon_svg("home", 18)} <span>返回主頁</span></a>
        <a class="nav-link" href="/logout">{icon_svg("logout", 18)} <span>登出並切換帳號</span></a>
      </div>
    </nav>
    """


BASE_CSS = """
:root{
  color-scheme:dark;
  --bg:#09101a;
  --surface:rgba(20,28,42,.68);
  --surface-strong:rgba(17,24,38,.88);
  --surface-soft:rgba(255,255,255,.045);
  --surface-hover:rgba(255,255,255,.075);
  --border:rgba(255,255,255,.115);
  --border-strong:rgba(255,255,255,.2);
  --text:#f7f8fc;
  --muted:#a2adbf;
  --muted-deep:#778398;
  --accent:#8b6cff;
  --accent-strong:#6650e8;
  --accent-soft:rgba(139,108,255,.16);
  --accent-2:#25c5d8;
  --accent-text:var(--accent);
  --success:#54d89a;
  --warning:#f5bd63;
  --danger:#ff7e91;
  --shadow:0 28px 70px rgba(0,0,0,.3);
  --input-bg:rgba(8,14,24,.58);
  --input-bg-focus:rgba(8,14,24,.76);
  --input-highlight:rgba(255,255,255,.055);
  /* 以下是為了支援淺色主題新增的 token：深色的值就是原本寫死的字面值，
     淺色只需要在 :root[data-theme="light"] 區塊覆寫這些值。 */
  --ink-rgb:255,255,255;
  --accent-rgb:139,108,255;
  --info-rgb:37,197,216;
  --success-rgb:84,216,154;
  --warning-rgb:245,189,99;
  --danger-rgb:255,126,145;
  --danger-bg-rgb:159,18,57;
  --text-strong:#fff;
  --text-label:#dfe4ed;
  --text-body:#d7deea;
  --ready-text:#63dbe7;
  --danger-text:#fda4af;
  --success-text:#9ce9bf;
  --sidebar-bg:rgba(7,11,19,.68);
  --sidebar-shadow:16px 0 55px rgba(0,0,0,.13);
  --card-bg:linear-gradient(145deg,rgba(24,32,46,.68),rgba(10,16,27,.55));
  --card-shadow:var(--shadow);
  --panel-stat-bg:linear-gradient(145deg,rgba(36,43,67,.74),rgba(18,24,40,.62));
  --panel-summary-bg:linear-gradient(145deg,rgba(29,38,55,.7),rgba(11,18,30,.6));
  --panel-settings-bg:linear-gradient(145deg,var(--surface),rgba(14,20,32,.52));
  --panel-guide-bg:linear-gradient(145deg,var(--surface),rgba(17,25,34,.58));
  --panel-footer-bg:rgba(7,11,19,.46);
  --input-border:rgba(255,255,255,.14);
  --input-border-hover:rgba(255,255,255,.25);
  --input-bg-hover:rgba(8,14,24,.64);
  --input-highlight-hover:rgba(255,255,255,.075);
  --input-highlight-focus:rgba(255,255,255,.07);
  --input-shadow:inset 0 1px 0 rgba(255,255,255,.035),0 10px 28px rgba(0,0,0,.08);
  --input-shadow-focus:0 14px 34px rgba(0,0,0,.18),inset 0 1px 0 rgba(255,255,255,.07);
  --chevron:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='18' height='18' viewBox='0 0 24 24' fill='none' stroke='%23aeb8c9' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m7 10 5 5 5-5'/%3E%3C/svg%3E");
  --chevron-hover:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='18' height='18' viewBox='0 0 24 24' fill='none' stroke='%23f5f7fb' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m7 10 5 5 5-5'/%3E%3C/svg%3E");
  --chevron-focus:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='18' height='18' viewBox='0 0 24 24' fill='none' stroke='%23ffffff' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m7 10 5 5 5-5'/%3E%3C/svg%3E");
  --option-bg:#111927;
  --autofill-bg:#111927;
  --date-icon-filter:brightness(1.35);
  --check-border:rgba(255,255,255,.23);
  --check-bg:rgba(5,10,18,.46);
  --check-shadow:inset 0 1px 2px rgba(0,0,0,.22);
  --code-bg:rgba(3,7,13,.42);
  --chart-label:#8f9ab0;
  --chart-a:#25c5d8;
  --chart-b:#7c5cff;
}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{
  font-family:Inter,-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang TC",sans-serif;
  color:var(--text);margin:0;min-height:100vh;background-color:#09101a;
  background-image:
    linear-gradient(118deg,rgba(5,8,15,.9) 0%,rgba(7,13,25,.78) 43%,rgba(7,14,24,.84) 100%),
    radial-gradient(circle at 84% 12%,rgba(42,198,216,.14),transparent 28%),
    url('/meeting/static/meeting-background.jpg');
  background-size:cover,cover,cover;
  background-position:center,center,center;
  background-repeat:no-repeat;
  background-attachment:fixed,fixed,fixed;
}
/* 顏色只跟著主題走（深色紫色、淺色橘色），管理者與一般使用者相同，所以這裡
   沒有 body.role-user 的顏色覆寫；body 的 role-* class 只用在版面（見 role-admin）。 */
body::before{
  content:"";position:fixed;inset:0;pointer-events:none;opacity:.38;
  background-image:linear-gradient(rgba(255,255,255,.022) 1px,transparent 1px),linear-gradient(90deg,rgba(255,255,255,.018) 1px,transparent 1px),radial-gradient(circle at center,transparent 35%,rgba(0,0,0,.52) 100%);
  background-size:72px 72px,72px 72px,100% 100%;mask-image:linear-gradient(to bottom,black,rgba(0,0,0,.86));
}
body::after{
  content:"";position:fixed;z-index:0;width:390px;height:390px;right:-130px;bottom:-170px;border-radius:50%;pointer-events:none;
  background:radial-gradient(circle at 36% 34%,rgba(255,255,255,.16),rgba(139,108,255,.08) 38%,transparent 69%);filter:blur(8px);
}
.layout{position:relative;z-index:1;display:flex;min-height:100vh}
.sidebar{
  flex:none;width:258px;color:var(--text);display:flex;flex-direction:column;padding:25px 18px 19px;gap:23px;
  position:sticky;top:0;height:100vh;z-index:20;background:var(--sidebar-bg);border-right:1px solid var(--border);
  box-shadow:var(--sidebar-shadow);backdrop-filter:blur(28px) saturate(135%);-webkit-backdrop-filter:blur(28px) saturate(135%);
}
.sidebar-brand{display:flex;align-items:center;gap:12px;padding:1px 8px 5px;color:var(--text-strong)}
.sidebar-brand-mark{width:43px;height:43px;display:grid;place-items:center;border-radius:14px;background:linear-gradient(145deg,var(--accent),var(--accent-strong));color:#fff;box-shadow:0 12px 30px color-mix(in srgb,var(--accent) 30%,transparent),inset 0 1px 0 rgba(255,255,255,.28)}
.sidebar-brand-mark .ui-icon{width:21px;height:21px;stroke:currentColor}
.sidebar-brand-copy{min-width:0}.sidebar-brand-copy strong{display:block;font-size:14px;letter-spacing:.02em}.sidebar-brand-copy small{display:block;margin-top:3px;color:var(--muted);font-size:9px;letter-spacing:.08em;text-transform:uppercase}
.sidebar-links{display:flex;flex-direction:column;gap:19px;flex:1;min-height:0;overflow:auto;padding-right:2px}
.nav-group{display:flex;flex-direction:column;gap:5px}.nav-group-label{padding:0 12px 6px;color:var(--muted-deep);font-size:9px;font-weight:800;letter-spacing:.15em;text-transform:uppercase}
.sidebar-footer{display:flex;flex-direction:column;gap:5px;border-top:1px solid var(--border);padding-top:13px}
.nav-link{display:flex;align-items:center;gap:11px;padding:10px 12px;border:1px solid transparent;border-radius:11px;color:var(--muted);text-decoration:none;font-size:12px;font-weight:650;transition:.18s ease}
.nav-link:hover{background:var(--surface-hover);color:var(--text-strong);transform:translateX(2px)}
.nav-link.is-active{background:linear-gradient(105deg,var(--accent-soft),rgba(var(--ink-rgb),.035));border-color:color-mix(in srgb,var(--accent) 32%,transparent);color:var(--text-strong);box-shadow:inset 3px 0 0 var(--accent)}
.nav-link .ui-icon{width:18px;height:18px;flex:none;stroke:currentColor}.nav-link.is-active .ui-icon{color:var(--accent)}
.nav-settings{margin-bottom:2px}.nav-settings:not(.is-active){background:rgba(var(--ink-rgb),.025)}
.ui-icon{display:inline-block;vertical-align:middle;flex:none}
.content{flex:1;min-width:0;width:calc(100% - 258px);max-width:1500px;padding:36px clamp(26px,4vw,58px) 70px}
.page-header{display:flex;align-items:flex-end;justify-content:space-between;gap:24px;margin:0 0 26px;padding-bottom:20px;border-bottom:1px solid var(--border)}
.page-kicker{display:flex;align-items:center;gap:8px;margin-bottom:8px;color:var(--accent-text);font-size:9px;font-weight:850;letter-spacing:.17em;text-transform:uppercase}
.page-kicker::before{content:"";width:20px;height:2px;border-radius:99px;background:linear-gradient(90deg,var(--accent),var(--accent-2))}
h1{font-size:clamp(24px,2.4vw,34px);letter-spacing:-.03em;margin:0;color:var(--text);font-weight:780}
.page-lede{color:var(--muted);font-size:13px;line-height:1.7;margin:8px 0 0;max-width:820px}
.page-mode-badge{display:flex;align-items:center;gap:8px;padding:8px 12px;border:1px solid var(--border);border-radius:999px;background:var(--surface-soft);color:var(--muted);font-size:10px;font-weight:750;letter-spacing:.08em;text-transform:uppercase;white-space:nowrap}
.page-mode-badge::before{content:"";width:7px;height:7px;border-radius:50%;background:var(--accent-2);box-shadow:0 0 0 5px color-mix(in srgb,var(--accent-2) 13%,transparent)}
.card{
  background:var(--card-bg);border:1px solid var(--border);border-radius:18px;padding:21px 23px;margin-bottom:20px;
  box-shadow:var(--card-shadow);backdrop-filter:blur(24px) saturate(130%);-webkit-backdrop-filter:blur(24px) saturate(130%);
}
.card h2,.card h3{color:var(--text)}
label{display:block;margin:16px 0 7px;color:var(--text-label);font-weight:650;font-size:12px}
input:not([type="checkbox"]):not([type="radio"]),select,textarea{
  width:100%;min-height:44px;padding:12px 14px;border:1px solid var(--input-border);border-radius:12px;
  background:linear-gradient(180deg,var(--input-highlight),transparent 48%),var(--input-bg);color:var(--text);font-size:13px;line-height:1.35;outline:none;font-family:inherit;
  box-shadow:var(--input-shadow);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);transition:border-color .18s ease,box-shadow .18s ease,background .18s ease,transform .18s ease;
}
input::placeholder,textarea::placeholder{color:var(--muted-deep)}
input:not([type="checkbox"]):not([type="radio"]):hover,select:hover,textarea:hover{border-color:var(--input-border-hover);background:linear-gradient(180deg,var(--input-highlight-hover),transparent 50%),var(--input-bg-hover)}
input:not([type="checkbox"]):not([type="radio"]):focus,select:focus,textarea:focus{border-color:color-mix(in srgb,var(--accent) 74%,white 12%);box-shadow:0 0 0 3px color-mix(in srgb,var(--accent) 18%,transparent),var(--input-shadow-focus);background:linear-gradient(180deg,var(--input-highlight-focus),transparent 48%),var(--input-bg-focus)}
select{
  appearance:none;-webkit-appearance:none;padding-right:44px;cursor:pointer;
  background-image:var(--chevron),linear-gradient(180deg,var(--input-highlight),transparent 48%);
  background-repeat:no-repeat,no-repeat;background-position:right 14px center,0 0;background-size:18px,100% 100%;background-color:var(--input-bg);
}
select:hover{background-image:var(--chevron-hover),linear-gradient(180deg,var(--input-highlight-hover),transparent 50%);background-repeat:no-repeat,no-repeat;background-position:right 14px center,0 0;background-size:18px,100% 100%}
select:focus{background-image:var(--chevron-focus),linear-gradient(180deg,var(--input-highlight-focus),transparent 48%);background-repeat:no-repeat,no-repeat;background-position:right 14px center,0 0;background-size:18px,100% 100%}
select option{background:var(--option-bg);color:var(--text)}
input[type="date"]::-webkit-calendar-picker-indicator{opacity:.7;cursor:pointer;filter:var(--date-icon-filter)}
input[type="file"]{padding:7px 8px;color:var(--muted)}input[type="file"]::file-selector-button{margin-right:12px;padding:9px 13px;border:1px solid color-mix(in srgb,var(--accent) 28%,transparent);border-radius:9px;background:linear-gradient(135deg,var(--accent-soft),rgba(var(--ink-rgb),.055));color:var(--text);font-weight:750;cursor:pointer;transition:.18s ease}input[type="file"]::file-selector-button:hover{border-color:color-mix(in srgb,var(--accent) 52%,transparent);background:var(--accent-soft)}
input[type="checkbox"],input[type="radio"]{appearance:none;-webkit-appearance:none;width:18px;height:18px;margin:0;flex:none;border:1px solid var(--check-border);background:var(--check-bg);box-shadow:var(--check-shadow);display:grid;place-content:center;transition:.16s ease}
input[type="checkbox"]{border-radius:5px}input[type="radio"]{border-radius:50%}
input[type="checkbox"]::before{content:"";width:9px;height:5px;border-left:2px solid white;border-bottom:2px solid white;transform:rotate(-45deg) scale(0);margin-top:-2px;transition:transform .14s ease}
input[type="radio"]::before{content:"";width:8px;height:8px;border-radius:50%;background:#fff;transform:scale(0);transition:transform .14s ease}
input[type="checkbox"]:checked,input[type="radio"]:checked{border-color:color-mix(in srgb,var(--accent) 78%,white 12%);background:linear-gradient(135deg,var(--accent),var(--accent-strong));box-shadow:0 0 0 3px color-mix(in srgb,var(--accent) 14%,transparent),0 7px 18px color-mix(in srgb,var(--accent) 24%,transparent)}
input[type="checkbox"]:checked::before,input[type="radio"]:checked::before{transform:rotate(-45deg) scale(1)}input[type="radio"]:checked::before{transform:scale(1)}
input:-webkit-autofill,input:-webkit-autofill:hover,input:-webkit-autofill:focus{-webkit-text-fill-color:var(--text);-webkit-box-shadow:0 0 0 1000px var(--autofill-bg) inset;transition:background-color 9999s ease-out}
label.checkbox-field{display:flex;align-items:center;gap:9px;color:var(--muted);font-weight:450}
button,.button{display:inline-flex;align-items:center;justify-content:center;gap:8px;padding:10px 18px;border:1px solid transparent;border-radius:10px;background:linear-gradient(135deg,var(--accent),var(--accent-strong));color:#fff;font-size:12px;font-weight:750;text-align:center;text-decoration:none;cursor:pointer;box-shadow:0 10px 24px color-mix(in srgb,var(--accent) 22%,transparent);transition:.18s ease}
button:hover,.button:hover{filter:brightness(1.08);transform:translateY(-1px)}button:disabled,.button:disabled{opacity:.55;cursor:not-allowed;transform:none}
.button.is-disabled{pointer-events:none;opacity:.4;transform:none}
button.secondary,.button.secondary{background:rgba(var(--ink-rgb),.045);color:var(--text);border-color:var(--border);box-shadow:none}button.secondary:hover,.button.secondary:hover{border-color:color-mix(in srgb,var(--accent) 50%,transparent);background:var(--accent-soft)}
button .ui-icon,.button .ui-icon{width:16px;height:16px;stroke:currentColor}
small,.muted{color:var(--muted)}
.error{background:rgba(var(--danger-bg-rgb),.18);color:var(--danger-text);padding:13px 14px;border:1px solid rgba(var(--danger-rgb),.25);border-radius:11px}
details{border:1px solid var(--border);border-radius:11px;padding:11px 14px;background:rgba(var(--ink-rgb),.025)}details[open]{padding-bottom:14px}
summary{cursor:pointer;font-weight:650;font-size:12px;color:var(--muted)}details[open] summary{color:var(--text);margin-bottom:5px}
table{width:100%;border-collapse:collapse;font-size:12px}th,td{text-align:left;padding:12px;border-bottom:1px solid rgba(var(--ink-rgb),.07)}th{color:var(--muted);font-weight:700;font-size:9px;text-transform:uppercase;letter-spacing:.08em;white-space:nowrap}tbody tr{transition:.15s ease}tbody tr:hover{background:rgba(var(--ink-rgb),.025)}tbody tr:last-child td{border-bottom:0}
a{color:var(--accent-2)}
pre{max-width:100%;overflow:auto;padding:14px;border:1px solid var(--border);border-radius:11px;background:var(--code-bg);color:var(--text-body);font-size:11px;line-height:1.6}
.markdown-body h1,.markdown-body h2,.markdown-body h3{margin:18px 0 8px}.markdown-body h1:first-child,.markdown-body h2:first-child,.markdown-body h3:first-child{margin-top:0}.markdown-body p{margin:0 0 12px;line-height:1.7}.markdown-body ul,.markdown-body ol{margin:0 0 12px;padding-left:22px;line-height:1.7}.markdown-body table{margin:8px 0 16px}
.pipeline-status-message{font-size:13px;margin-bottom:10px}.pipeline-progress-card.has-notice .pipeline-status-message{padding:10px 14px;background:rgba(var(--warning-rgb),.12);border:1px solid rgba(var(--warning-rgb),.4);border-radius:11px;color:var(--text);font-weight:700}.pipeline-progress-card.has-notice .pipeline-progress-fill{opacity:.45}.pipeline-run-details{font-size:12px;color:var(--muted);line-height:1.8;margin-bottom:14px}.pipeline-progress-heading{display:flex;justify-content:space-between;align-items:baseline;font-size:12px;margin-bottom:7px}.pipeline-progress-track{width:100%;height:9px;background:rgba(var(--ink-rgb),.08);border-radius:999px;overflow:hidden}.pipeline-progress-fill{height:100%;background:linear-gradient(90deg,var(--accent),var(--accent-2));border-radius:999px;transition:width .3s ease}.pipeline-progress-card.is-complete .pipeline-progress-fill{background:var(--success)}.pipeline-cancel-button{margin-top:18px}
.status-pill{display:inline-flex;align-items:center;gap:6px;padding:4px 9px;border:1px solid transparent;border-radius:999px;font-size:10px;font-weight:700;white-space:nowrap}.status-pill::before{content:"";width:6px;height:6px;border-radius:50%;background:currentColor;flex:none}.status-pill.is-pending{background:rgba(var(--warning-rgb),.12);color:var(--warning);border-color:rgba(var(--warning-rgb),.15)}.status-pill.is-ready{background:rgba(var(--info-rgb),.12);color:var(--ready-text);border-color:rgba(var(--info-rgb),.15)}.status-pill.is-learned{background:rgba(var(--success-rgb),.12);color:var(--success);border-color:rgba(var(--success-rgb),.15)}.status-pill.is-rejected{background:rgba(var(--danger-rgb),.12);color:var(--danger);border-color:rgba(var(--danger-rgb),.15)}
.settings-notice{display:flex;align-items:center;gap:10px;border-color:rgba(var(--success-rgb),.25);background:rgba(var(--success-rgb),.09);color:var(--success-text)}.settings-notice.is-error{border-color:rgba(var(--danger-rgb),.25);background:rgba(var(--danger-bg-rgb),.16);color:var(--danger-text)}.settings-shell{display:grid;gap:16px}.settings-section{position:relative;padding:22px 23px;border:1px solid var(--border);border-radius:18px;background:var(--panel-settings-bg);box-shadow:var(--shadow);backdrop-filter:blur(24px);-webkit-backdrop-filter:blur(24px)}.settings-section-head{display:flex;align-items:flex-start;gap:12px;margin-bottom:17px}.settings-section-icon{width:38px;height:38px;display:grid;place-items:center;flex:none;border-radius:12px;background:var(--accent-soft);color:var(--accent)}.settings-section-icon .ui-icon{width:18px;height:18px}.settings-section h2{font-size:14px;margin:1px 0 4px}.settings-section p{font-size:11px;line-height:1.55;color:var(--muted);margin:0}.settings-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 16px}.settings-grid .span-2{grid-column:1/-1}.settings-toggles{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin-top:17px}.setting-toggle{display:flex!important;align-items:center;gap:11px;margin:0!important;padding:12px;border:1px solid var(--border);border-radius:11px;background:rgba(var(--ink-rgb),.025);cursor:pointer}.setting-toggle:has(input:checked){border-color:color-mix(in srgb,var(--accent) 48%,transparent);background:var(--accent-soft)}.setting-toggle span{font-size:11px;color:var(--text)}.settings-actions{display:flex;align-items:center;justify-content:flex-end;padding:16px 18px;border:1px solid var(--border);border-radius:15px;background:var(--panel-footer-bg);backdrop-filter:blur(20px)}
.disk-banner{display:flex;align-items:flex-start;gap:12px}.disk-banner .ui-icon{margin-top:2px}.disk-banner.is-critical{border-color:rgba(var(--danger-rgb),.28);background:rgba(var(--danger-bg-rgb),.16)}.disk-banner.is-critical .ui-icon{color:var(--danger)}.disk-banner.is-warning{border-color:rgba(var(--warning-rgb),.28);background:rgba(var(--warning-rgb),.09)}.disk-banner.is-warning .ui-icon{color:var(--warning)}
@media(max-width:980px){.content{padding:30px 26px 56px}.sidebar{width:226px}.settings-toggles{grid-template-columns:1fr}.settings-grid{grid-template-columns:1fr}.settings-grid .span-2{grid-column:auto}}
@media(max-width:720px){.layout{display:block}.sidebar{position:relative;width:100%;height:auto;padding:16px;gap:15px}.sidebar-links{display:flex;flex-direction:row;overflow-x:auto;padding-bottom:5px}.nav-group{display:flex;flex-direction:row;gap:5px}.nav-group-label{display:none}.nav-link{flex:none;white-space:nowrap}.sidebar-footer{flex-direction:row;overflow-x:auto;border-top:1px solid var(--border)}.nav-settings{margin:0}.content{width:100%;padding:24px 16px 48px}.page-header{align-items:flex-start}.page-mode-badge{display:none}.card,.settings-section{padding:18px}.card>div[style*="grid-template-columns:1fr 1fr"]{grid-template-columns:1fr!important}.settings-actions button{width:100%}.disk-banner{flex-direction:column}}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{scroll-behavior:auto!important;transition:none!important;animation:none!important}}
"""


# 淺色主題：與 central-iam/static/theme.css 的 [data-theme="light"] 同一套視覺語言
# （#f6f7fb 底、#172033 文字、半透明白卡片、柔和陰影），但主色用會議系統自己的
# 橘色（深色主題是紫色），管理者與一般使用者相同。所有顏色
# 都先驗證過 WCAG 對比：內文 16:1、次要文字 ≥4.6:1；按鈕白字在漸層兩端分別是
# 4.4:1（--accent）與 5.8:1（--accent-strong）。
# 只覆寫 BASE_CSS 裡的 token（以及深色專用的背景裝飾），不複製任何元件規則，所以
# 之後新增元件只要用 token 就會自動支援兩種主題。
LIGHT_THEME_CSS = """
:root[data-theme="light"]{
  color-scheme:light;
  --bg:#f6f7fb;
  --surface:rgba(255,255,255,.86);
  --surface-strong:rgba(255,255,255,.96);
  --surface-soft:rgba(35,49,78,.04);
  --surface-hover:rgba(35,49,78,.07);
  --border:rgba(35,49,78,.13);
  --border-strong:rgba(35,49,78,.24);
  --text:#172033;
  --muted:#505c73;
  --muted-deep:#627086;
  --accent:#cc520a;
  --accent-strong:#ad4508;
  --accent-soft:rgba(204,82,10,.1);
  --accent-2:#0a7586;
  --accent-text:#b34508;
  --success:#0f7a4b;
  --warning:#7d4700;
  --danger:#b92a43;
  --shadow:0 1px 2px rgba(33,44,70,.04),0 14px 36px rgba(33,44,70,.09);
  --input-bg:#fff;
  --input-bg-focus:#fff;
  --input-highlight:rgba(35,49,78,.018);
  --ink-rgb:35,49,78;
  --accent-rgb:204,82,10;
  --info-rgb:10,150,170;
  --success-rgb:18,165,102;
  --warning-rgb:224,145,0;
  --danger-rgb:225,29,72;
  --danger-bg-rgb:240,90,115;
  --text-strong:#0e1626;
  --text-label:#34405a;
  --text-body:#2b3650;
  --ready-text:#0a7586;
  --danger-text:#a8213a;
  --success-text:#0b6b43;
  --sidebar-bg:rgba(255,255,255,.78);
  --sidebar-shadow:10px 0 40px rgba(33,44,70,.06);
  --card-bg:linear-gradient(145deg,rgba(255,255,255,.95),rgba(255,255,255,.82));
  --card-shadow:var(--shadow);
  --panel-stat-bg:linear-gradient(145deg,rgba(255,255,255,.96),rgba(248,249,253,.9));
  --panel-summary-bg:linear-gradient(145deg,rgba(255,255,255,.96),rgba(248,249,253,.9));
  --panel-settings-bg:var(--card-bg);
  --panel-guide-bg:var(--card-bg);
  --panel-footer-bg:rgba(255,255,255,.72);
  --input-border:rgba(35,49,78,.2);
  --input-border-hover:rgba(35,49,78,.34);
  --input-bg-hover:#fff;
  --input-highlight-hover:rgba(35,49,78,.03);
  --input-highlight-focus:rgba(35,49,78,.012);
  --input-shadow:inset 0 1px 2px rgba(33,44,70,.05);
  --input-shadow-focus:0 6px 18px rgba(33,44,70,.08);
  --chevron:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='18' height='18' viewBox='0 0 24 24' fill='none' stroke='%235b667c' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m7 10 5 5 5-5'/%3E%3C/svg%3E");
  --chevron-hover:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='18' height='18' viewBox='0 0 24 24' fill='none' stroke='%23172033' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m7 10 5 5 5-5'/%3E%3C/svg%3E");
  --chevron-focus:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='18' height='18' viewBox='0 0 24 24' fill='none' stroke='%23172033' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m7 10 5 5 5-5'/%3E%3C/svg%3E");
  --option-bg:#fff;
  --autofill-bg:#fff;
  --date-icon-filter:none;
  --check-border:rgba(35,49,78,.3);
  --check-bg:#fff;
  --check-shadow:inset 0 1px 2px rgba(33,44,70,.08);
  --code-bg:#f3f5fa;
  --chart-label:#627086;
  --chart-a:#0aa0b5;
  --chart-b:#cc520a;
}
:root[data-theme="light"] body{
  background-color:#f6f7fb;
  background-image:
    radial-gradient(circle at 88% 6%,rgba(10,150,170,.12),transparent 30%),
    radial-gradient(circle at 8% 92%,rgba(235,103,14,.1),transparent 36%),
    linear-gradient(135deg,#f9f9fe 0%,#f3f5fb 50%,#edf1fb 100%);
  background-size:auto;background-position:0 0;background-repeat:no-repeat;background-attachment:fixed;
}
:root[data-theme="light"] body::before{
  opacity:.7;
  background-image:linear-gradient(rgba(35,49,78,.035) 1px,transparent 1px),linear-gradient(90deg,rgba(35,49,78,.03) 1px,transparent 1px);
  background-size:72px 72px,72px 72px;mask-image:linear-gradient(to bottom,black,rgba(0,0,0,.35));
}
:root[data-theme="light"] body::after{
  background:radial-gradient(circle at 36% 34%,rgba(235,103,14,.14),rgba(10,150,170,.07) 40%,transparent 70%);
}
"""


# 「毛玻璃視窗」版型（使用者端的「開始整理」「整理結果」「歷史結果」使用）：背景是會議室
# 照片，整個頁面只有兩片玻璃——一條獨立懸浮的膠囊側欄（只顯示圖示）和一整片主視窗。
# 視窗裡面不再疊卡片：玻璃一層層疊上去，透明感會消失、變成一片霧白，所以所有段落都直接
# 放在視窗上、用細線分隔，輸入欄位用比視窗更深一點的凹陷底。
# 版型主要覆寫 token，元件規則沿用 BASE_CSS，所以深色／淺色主題照樣有效；淺色時窗子是
# 讓照片透出來的霧面白玻璃，而不是不透明的白。
GLASS_THEME_CSS = """
body.glass{
  --border:rgba(255,255,255,.17);
  --border-strong:rgba(255,255,255,.3);
  --surface-soft:rgba(255,255,255,.08);
  --surface-hover:rgba(255,255,255,.12);
  --muted:#cdd3df;
  --muted-deep:#bcc4d3;
  --accent-text:color-mix(in srgb,var(--accent) 68%,white);
  --input-bg:rgba(0,0,0,.24);
  --input-bg-hover:rgba(0,0,0,.3);
  --input-bg-focus:rgba(0,0,0,.36);
  --input-highlight:transparent;
  --input-highlight-hover:transparent;
  --input-highlight-focus:transparent;
  --input-border:rgba(255,255,255,.14);
  --input-border-hover:rgba(255,255,255,.28);
  --input-shadow:inset 0 1px 3px rgba(0,0,0,.28);
  --input-shadow-focus:0 8px 24px rgba(0,0,0,.18);
  --option-bg:#1d2330;
  --check-bg:rgba(0,0,0,.24);
  --check-border:rgba(255,255,255,.34);
  --code-bg:rgba(0,0,0,.25);
  --read-text:#c3cad7;
  --read-heading:#fff;
  --link-on-glass:#63dbe7;
  --glass-divider:rgba(255,255,255,.16);
  --glass-outline:rgba(255,255,255,.24);
  --glass-edge:rgba(255,255,255,.26);
  --glass-shadow:0 44px 110px rgba(0,0,0,.5),inset 0 1px 0 rgba(255,255,255,.34),inset 0 0 0 1px rgba(255,255,255,.04);
  --glass-window:radial-gradient(90% 55% at 0% 0%,rgba(255,255,255,.16),transparent 55%),radial-gradient(70% 45% at 100% 100%,rgba(255,196,140,.08),transparent 60%),linear-gradient(150deg,rgba(255,255,255,.17),rgba(255,255,255,.06) 55%,rgba(255,255,255,.1)),linear-gradient(rgba(12,10,10,.3),rgba(12,10,10,.3));
  --glass-rail:linear-gradient(160deg,rgba(255,255,255,.2),rgba(255,255,255,.07)),linear-gradient(rgba(12,10,10,.34),rgba(12,10,10,.34));
  --glass-blur:blur(46px) saturate(165%) brightness(.95);
  --rail-icon:#d9dee8;
  --rail-hover:rgba(255,255,255,.14);
  --rail-active:rgba(255,255,255,.22);
  --rail-active-edge:rgba(255,255,255,.32);
  --rail-item:clamp(34px,6.2vh,46px);
  --rail-gap:clamp(3px,.8vh,8px);
  --rail-width:166px;
  --rail-icon-size:clamp(15px,calc(var(--rail-item)*.46),22px);
  background-color:#0b0d12;background-image:none;overflow-x:hidden;
}
body.glass::before{
  content:"";position:fixed;inset:-24px;z-index:0;pointer-events:none;opacity:1;mask-image:none;
  background:url('/meeting/static/meeting-background.jpg') center/cover no-repeat;
  filter:blur(3px) saturate(1.15) brightness(1.05);
}
body.glass::after{
  content:"";position:fixed;z-index:0;left:50%;bottom:14px;width:132px;height:5px;margin:0;right:auto;top:auto;border-radius:99px;filter:none;
  background:rgba(255,255,255,.42);transform:translateX(-50%);
}
/* 管理者的側欄項目多很多（Meeting + Administration 兩組，再加設定／主頁／登出，共 13 個），
   圖示大小要依視窗高度縮放，才放得進一條不用捲動的膠囊。 */
body.glass.role-admin{--rail-item:clamp(26px,4.7vh,42px);--rail-gap:clamp(1px,.5vh,5px)}
/* 版面：整個頁面只有兩片玻璃——左邊一條獨立的膠囊側欄、右邊一整片主視窗。
   視窗裡面不再疊卡片（玻璃一層層疊上去透明感就會消失、變成一片霧白），所有段落
   都直接放在視窗上，用細線分隔。 */
body.glass .layout{
  width:min(1320px,calc(100% - 64px));height:calc(100vh - 64px);min-height:640px;margin:26px auto 38px;
  display:flex;align-items:stretch;gap:22px;position:relative;
}
body.glass .content{
  flex:1;min-width:0;width:auto;max-width:none;height:100%;overflow-y:auto;padding:34px 44px 46px;
  border-radius:36px;background:var(--glass-window);border:1px solid var(--glass-edge);box-shadow:var(--glass-shadow);
  -webkit-backdrop-filter:var(--glass-blur);backdrop-filter:var(--glass-blur);
  scrollbar-width:thin;scrollbar-color:rgba(255,255,255,.3) transparent;
}
/* 側欄是一條膠囊：每個項目都是「圖示＋文字」，文字一直顯示（不再只靠滑過才浮出），
   圖示固定放在左邊同一條中心線上，目前所在頁面亮成整條白色的膠囊。 */
body.glass .sidebar{
  position:relative;flex:none;width:var(--rail-width);height:auto;max-height:100%;align-self:center;gap:calc(var(--rail-gap) + 4px);padding:14px 10px;align-items:stretch;
  border-radius:44px;background:var(--glass-rail);border:1px solid var(--glass-edge);border-right:1px solid var(--glass-edge);
  box-shadow:0 28px 70px rgba(0,0,0,.4),inset 0 1px 0 rgba(255,255,255,.3);
  -webkit-backdrop-filter:var(--glass-blur);backdrop-filter:var(--glass-blur);z-index:5;
}
body.glass .sidebar-brand{padding:0;gap:9px}
body.glass .sidebar-brand-copy{display:block;min-width:0}
body.glass .sidebar-brand-copy strong{font-size:clamp(11px,calc(var(--rail-item)*.3),13px);letter-spacing:.01em;white-space:nowrap}
body.glass .sidebar-brand-copy small{display:none}
body.glass .sidebar-brand-mark{flex:none;width:var(--rail-item);height:var(--rail-item);border-radius:50%}
body.glass .sidebar-brand-mark .ui-icon{width:clamp(14px,calc(var(--rail-item)*.46),21px);height:clamp(14px,calc(var(--rail-item)*.46),21px)}
body.glass .sidebar-links{overflow:visible;padding:0;gap:calc(var(--rail-gap) + 2px);align-items:stretch;flex:none}
body.glass .nav-group{gap:var(--rail-gap);align-items:stretch}
body.glass .nav-group+.nav-group{border-top:1px solid var(--glass-divider);padding-top:calc(var(--rail-gap) + 2px)}
body.glass .nav-group-label{display:none}
body.glass .sidebar-footer{align-items:stretch;gap:var(--rail-gap);padding-top:calc(var(--rail-gap) + 4px);border-top-color:var(--glass-divider)}
body.glass .nav-link{position:relative;height:var(--rail-item);padding:0 14px 0 calc((var(--rail-item) - var(--rail-icon-size))/2);gap:10px;justify-content:flex-start;border-radius:99px;color:var(--rail-icon);transform:none}
body.glass .nav-link:hover{background:var(--rail-hover);color:var(--text-strong);transform:none}
body.glass .nav-link:focus-visible{outline:2px solid color-mix(in srgb,var(--accent) 70%,white);outline-offset:2px}
body.glass .nav-link.is-active{background:var(--rail-active);border-color:var(--rail-active-edge);box-shadow:inset 0 1px 0 rgba(255,255,255,.3),0 6px 18px rgba(0,0,0,.14)}
body.glass .nav-link.is-active .ui-icon{color:var(--text-strong)}
body.glass .nav-link .ui-icon{width:var(--rail-icon-size);height:var(--rail-icon-size)}
body.glass .nav-settings:not(.is-active){background:transparent}
body.glass .nav-link span{font-size:clamp(11px,calc(var(--rail-item)*.3),12.5px);font-weight:650;line-height:1.2;white-space:nowrap;letter-spacing:.01em}
body.glass .nav-link.is-active span{font-weight:750}
body.glass .page-header{border-bottom:0;padding-bottom:6px;margin-bottom:10px}
body.glass .page-kicker{display:inline-flex;padding:6px 13px;border-radius:99px;background:rgba(12,10,10,.4);border:1px solid rgba(255,255,255,.18)}
body.glass .page-kicker::before{width:6px;height:6px;border-radius:50%}
body.glass h1{font-size:clamp(26px,2.2vw,32px)}
body.glass .page-mode-badge{background:rgba(255,255,255,.12);border-color:rgba(255,255,255,.22);padding:9px 15px}

/* 視窗裡的區段：沒有底色、邊框、陰影，每一段上緣一條細線。 */
body.glass .card,body.glass .analysis-guide-card{
  background:none;border:0;border-radius:0;box-shadow:none;margin:0;padding:26px 0;backdrop-filter:none;-webkit-backdrop-filter:none;
}
body.glass .card{border-top:1px solid var(--glass-divider)}
body.glass .card.error{margin:18px 0 0;padding:14px 16px;border:1px solid rgba(var(--danger-rgb),.3);border-radius:16px;background:rgba(var(--danger-bg-rgb),.18)}
/* 資訊區塊（進度、分析中的「目前流程」）：不填色，只圍一圈細外框，
   讓它們有明確的範圍，又不會再疊一層玻璃把視窗的透明感蓋掉。表單區不加外框，維持乾淨。 */
body.glass .card#run-progress{margin-top:26px;padding:22px 26px;border:1px solid var(--glass-outline);border-radius:26px}
body.glass .meeting-upload-layout.is-active{gap:22px}
body.glass .analysis-guide-card{
  top:2px;max-height:calc(100vh - 150px);overflow-y:auto;scrollbar-width:none;align-self:start;
  border:1px solid var(--glass-outline);border-radius:28px;padding:22px 22px 20px;
}
body.glass .analysis-guide-card{animation:glass-panel-in .45s cubic-bezier(.2,.8,.2,1) both}
body.glass .analysis-guide-card::-webkit-scrollbar{display:none}
@keyframes glass-panel-in{from{opacity:0;transform:translateX(18px)}to{opacity:1;transform:none}}
body.glass .analysis-guide-eyebrow{display:inline-flex;padding:5px 11px;margin-bottom:12px;border-radius:99px;background:rgba(12,10,10,.4);border:1px solid rgba(255,255,255,.18)}
body.glass .analysis-guide-card h2{font-size:17px;margin-bottom:12px}
body.glass .analysis-stage-visual{margin-bottom:12px;padding:4px 0 8px;background:none;border:0}
body.glass .analysis-stage-svg{width:124px;height:92px}
body.glass .analysis-guide-live-status{margin:-2px 0 16px;border-radius:0 14px 14px 0}
body.glass .analysis-guide-step{padding-bottom:14px}
body.glass .analysis-guide-icon,body.glass .analysis-guide-step.is-current .analysis-guide-icon::after{border-radius:50%}
body.glass .analysis-guide-icon{background:rgba(255,255,255,.1)}
body.glass .analysis-guide-step.is-done .analysis-guide-icon{background:rgba(var(--success-rgb),.16)}
body.glass .analysis-guide-step.is-current .analysis-guide-icon{background:linear-gradient(135deg,var(--accent),var(--accent-strong))}
body.glass .analysis-estimate{background:none;border:0;border-top:1px solid var(--glass-divider);border-radius:0;padding:14px 0 0;margin-top:2px}
/* 歷史結果清單：一列一列用細線分開，滑過那一列微微亮起，右側的連結收成膠囊按鈕。 */
body.glass .history-table{border-collapse:collapse;margin:0}
body.glass .history-table th{padding:0 14px 12px;border-bottom:1px solid var(--glass-divider)}
body.glass .history-table td{padding:18px 14px;border-bottom:1px solid var(--glass-divider);background:none;transition:background .15s ease}
body.glass .history-table tbody tr:last-child td{border-bottom:0}
body.glass .history-table tbody tr:hover{background:transparent}
body.glass .history-table tbody tr:hover td{background:rgba(var(--ink-rgb),.06)}
body.glass .history-table td:last-child{text-align:right;white-space:nowrap}
body.glass .history-table td a{display:inline-flex;align-items:center;padding:8px 15px;border-radius:99px;background:rgba(var(--ink-rgb),.08);border:1px solid rgba(var(--ink-rgb),.2);color:var(--text);font-weight:650;text-decoration:none}
body.glass .history-table td a:hover{background:var(--accent-soft);border-color:color-mix(in srgb,var(--accent) 55%,transparent)}
body.glass .history-table td[colspan]{text-align:center}

/* 右側懸浮面板（整理結果／歷史結果的「本頁內容＋下載」）：跟左邊的側欄一樣是獨立浮在主視窗外面的
   一片玻璃，這樣會議紀錄就能橫跨整個主視窗。比視窗高時面板自己捲動。 */
body.glass .float-panel{
  position:relative;flex:none;width:236px;align-self:center;max-height:100%;overflow-y:auto;scrollbar-width:none;
  padding:22px 18px 20px;border-radius:32px;background:var(--glass-rail);border:1px solid var(--glass-edge);
  box-shadow:0 28px 70px rgba(0,0,0,.4),inset 0 1px 0 rgba(255,255,255,.3);
  -webkit-backdrop-filter:var(--glass-blur);backdrop-filter:var(--glass-blur);z-index:5;
}
body.glass .float-panel::-webkit-scrollbar{display:none}
/* 捲動時目前所在章節的導覽項目亮起（跟左邊側欄「目前頁面」同一種亮法）：浮出的小膠囊＋放大發光的圓點。 */
body.glass .result-nav a{border:1px solid transparent;border-radius:99px;padding:9px 12px;transition:background .2s ease,border-color .2s ease,color .2s ease,transform .2s ease,box-shadow .2s ease}
body.glass .result-nav a::before{transition:transform .2s ease,box-shadow .2s ease}
body.glass .result-nav a.is-current{background:var(--rail-active);border-color:var(--rail-active-edge);color:var(--text-strong);font-weight:700;transform:translateX(3px);box-shadow:inset 0 1px 0 rgba(255,255,255,.3),0 6px 18px rgba(0,0,0,.14)}
body.glass .result-nav a.is-current::before{transform:scale(1.5);box-shadow:0 0 0 4px color-mix(in srgb,var(--accent) 30%,transparent)}
body.glass .float-panel .result-downloads-block{margin-top:14px;padding-top:16px;border-top:1px solid var(--glass-divider)}
body.glass .float-panel .result-downloads{margin-top:0}
body.glass .content{scroll-behavior:smooth}
/* 會議紀錄的閱讀版面：整個視窗寬度都拿來排字，標題與內文靠「大小、粗細、顏色、分隔線與強調線」拉開層次。 */
body.glass :is(.result-body,.markdown-body){color:var(--read-text);font-weight:400}
body.glass :is(.result-body,.markdown-body) h1{font-size:25px;line-height:1.35;font-weight:800;color:var(--read-heading);margin:4px 0 16px}
body.glass :is(.result-body,.markdown-body) h2{position:relative;font-size:20px;line-height:1.4;font-weight:780;color:var(--read-heading);margin:34px 0 14px;padding:26px 0 0 16px;border-top:1px solid var(--glass-divider)}
body.glass :is(.result-body,.markdown-body) h2::before{content:"";position:absolute;left:0;top:calc(26px + .22em);width:4px;height:1.05em;border-radius:99px;background:linear-gradient(var(--accent),var(--accent-2))}
body.glass :is(.result-body,.markdown-body)>h2:first-child,body.glass :is(.result-body,.markdown-body)>h1+h2{margin-top:10px}
body.glass :is(.result-body,.markdown-body)>h2:first-child{margin-top:0;padding-top:0;border-top:0}
body.glass :is(.result-body,.markdown-body)>h2:first-child::before{top:.22em}
body.glass :is(.result-body,.markdown-body) h3{font-size:17px;line-height:1.45;font-weight:720;color:var(--accent-text);margin:26px 0 8px}
body.glass :is(.result-body,.markdown-body) h4{font-size:15px;font-weight:700;color:var(--read-heading);margin:20px 0 6px}
body.glass :is(.result-body,.markdown-body) p{margin:0 0 14px}
body.glass :is(.result-body,.markdown-body) strong{color:var(--read-heading);font-weight:700}
body.glass :is(.result-body,.markdown-body) ul,body.glass :is(.result-body,.markdown-body) ol{margin:0 0 18px;padding-left:26px}
body.glass :is(.result-body,.markdown-body) li{margin:7px 0;padding-left:2px}
body.glass :is(.result-body,.markdown-body) li::marker{color:var(--accent-text)}
body.glass :is(.result-body,.markdown-body) p.topic-label{display:inline-flex;margin:20px 0 8px;padding:3px 12px;border-radius:99px;font-size:12px;letter-spacing:.06em}
body.glass :is(.result-body,.markdown-body) p.topic-label strong{color:inherit;font-weight:750}
body.glass :is(.result-body,.markdown-body) p.topic-label.is-fact{background:rgba(var(--info-rgb),.15);color:var(--ready-text)}
body.glass :is(.result-body,.markdown-body) p.topic-label.is-decision{background:rgba(var(--success-rgb),.15);color:var(--success)}
body.glass :is(.result-body,.markdown-body) p.topic-label.is-open{background:rgba(var(--warning-rgb),.16);color:var(--warning)}
/* 管理端元件：統計卡／摘要卡不填色、只圍外框；並排的區塊（圖表＋月曆、知識分類＋清單、狀態＋錯誤）
   各自有外框；警示橫幅與設定結果提示是重要訊息，保留淡淡的底色；系統設定改成細線分段。 */
body.glass .stats-row,body.glass .admin-summary-grid{gap:14px}
body.glass .stat-card,body.glass .admin-summary-card{background:none;border:1px solid var(--glass-outline);border-radius:24px;box-shadow:none;backdrop-filter:none;-webkit-backdrop-filter:none}
body.glass .stat-card::after,body.glass .admin-summary-card::after{display:none}
body.glass .dashboard-grid>.card,body.glass .admin-split-grid>.card,body.glass .knowledge-layout>.card{border:1px solid var(--glass-outline);border-radius:28px;padding:22px 24px}
body.glass .card.disk-banner,body.glass .card.settings-notice{margin:0 0 18px;padding:16px 20px;border:1px solid transparent;border-radius:20px}
body.glass .card.disk-banner.is-critical{border-color:rgba(var(--danger-rgb),.4);background:rgba(var(--danger-bg-rgb),.16)}
body.glass .card.disk-banner.is-warning{border-color:rgba(var(--warning-rgb),.4);background:rgba(var(--warning-rgb),.1)}
body.glass .card.settings-notice{border-color:rgba(var(--success-rgb),.32);background:rgba(var(--success-rgb),.09)}
body.glass .card.settings-notice.is-error{border-color:rgba(var(--danger-rgb),.32);background:rgba(var(--danger-bg-rgb),.16)}
body.glass .settings-shell{gap:0}
body.glass .settings-section{background:none;border:0;border-top:1px solid var(--glass-divider);border-radius:0;box-shadow:none;padding:26px 0;backdrop-filter:none;-webkit-backdrop-filter:none}
body.glass .settings-section-icon{border-radius:50%}
body.glass .setting-toggle{border-radius:18px}
body.glass .settings-actions{background:none;border:0;border-top:1px solid var(--glass-divider);border-radius:0;padding:22px 0 0;backdrop-filter:none;-webkit-backdrop-filter:none}
body.glass th,body.glass td{border-bottom-color:var(--glass-divider)}
/* 重複候選的警示底色是寫死在 HTML 行內樣式裡的（淺粉紅／淺黃底配深色字，給深底設計用的）；
   在玻璃上改成同色系的半透明色，字色跟著主題，連結的青色也換成看得清楚的版本。 */
body.glass [style*="#f8d7da"]{background-color:rgba(var(--danger-bg-rgb),.28)!important;color:var(--text)!important;border-color:rgba(var(--danger-rgb),.7)!important;--accent-2:var(--link-on-glass)!important}
body.glass [style*="#fff3cd"]{background-color:rgba(var(--warning-rgb),.22)!important;color:var(--text)!important;border-color:rgba(var(--warning-rgb),.7)!important;--accent-2:var(--link-on-glass)!important}
body.glass input:not([type="checkbox"]):not([type="radio"]),body.glass select,body.glass textarea{border-radius:16px;min-height:48px;backdrop-filter:none;-webkit-backdrop-filter:none}
body.glass input::placeholder{color:rgba(255,255,255,.46)}
body.glass input[type="file"]{padding:22px;border:1.5px dashed rgba(255,255,255,.28);border-radius:22px;background:rgba(0,0,0,.14);color:var(--muted)}
body.glass input[type="file"]:hover{border-color:rgba(255,255,255,.5);background:rgba(0,0,0,.22)}
body.glass input[type="file"]::file-selector-button{padding:10px 18px;border-radius:99px;border:1px solid rgba(255,255,255,.3);background:rgba(255,255,255,.16);color:var(--text)}
body.glass button,body.glass .button{border-radius:99px;padding:12px 24px;box-shadow:0 12px 30px color-mix(in srgb,var(--accent) 34%,transparent),inset 0 1px 0 rgba(255,255,255,.3)}
body.glass button.secondary,body.glass .button.secondary{background:rgba(255,255,255,.1);border-color:rgba(255,255,255,.22);box-shadow:none}
body.glass .audio-estimate-preview{border-radius:18px}
body.glass .pipeline-progress-track{height:8px;background:rgba(255,255,255,.14)}
body.glass .status-pill{backdrop-filter:none}
@media(max-height:620px){body.glass .sidebar{overflow-y:auto;scrollbar-width:none}}
/* 側欄加了文字之後比較寬，視窗不到 1040px 就改成頂端一排（項目一樣是「圖示＋文字」，排不下時橫向捲動）。 */
@media(max-width:1040px){
  body.glass .layout{width:auto;height:auto;min-height:0;margin:12px;flex-direction:column;gap:14px}
  body.glass .content{height:auto;overflow:visible;padding:24px 18px 40px;border-radius:26px}
  body.glass .sidebar{width:auto;max-height:none;align-self:stretch;flex-direction:row;align-items:center;overflow-x:auto;scrollbar-width:none;padding:8px 12px;border-radius:999px}
  body.glass .sidebar::-webkit-scrollbar{display:none}
  body.glass .sidebar-brand,body.glass .sidebar-links,body.glass .nav-group,body.glass .sidebar-footer{flex:none}
  body.glass .sidebar-brand-copy{display:none}
  body.glass .sidebar-links,body.glass .nav-group,body.glass .sidebar-footer{flex-direction:row;align-items:center}
  body.glass .nav-group+.nav-group,body.glass .sidebar-footer{border-top:0;padding-top:0}
  body.glass .nav-link{flex:none;height:40px;padding:0 14px 0 12px}
  body.glass .nav-link .ui-icon{width:18px;height:18px}
  body.glass .nav-link span{font-size:12px}
  body.glass .float-panel{width:auto;align-self:stretch;max-height:none;border-radius:26px}
}

/* 淺色：霧面白玻璃，但讓照片透出來——窗子本身不要太白，欄位用比窗子深一點的凹陷底，而不是再疊一層白。 */
:root[data-theme="light"] body.glass{
  --border:rgba(255,255,255,.72);
  --border-strong:rgba(35,49,78,.24);
  --surface-soft:rgba(35,49,78,.05);
  --surface-hover:rgba(255,255,255,.55);
  --muted:#344058;
  --muted-deep:#374359;
  --accent-text:color-mix(in srgb,var(--accent) 82%,black);
  /* 玻璃的背景受照片光斑影響，比純白卡片暗一些，功能色（連結、狀態字）要再深一階才有 4.5:1。 */
  --accent-2:#06475a;
  --ready-text:#06475a;
  --success:#08522f;
  --warning:#6a3b00;
  --danger:#8f1b31;
  --success-text:#0a4f2e;
  --danger-text:#8a1a2f;
  --input-bg:rgba(35,49,78,.07);
  --input-bg-hover:rgba(35,49,78,.1);
  --input-bg-focus:rgba(255,255,255,.55);
  --input-border:rgba(35,49,78,.16);
  --input-border-hover:rgba(35,49,78,.3);
  --input-shadow:inset 0 1px 3px rgba(33,44,70,.1);
  --input-shadow-focus:0 8px 24px rgba(33,44,70,.12);
  --option-bg:#fff;
  --check-bg:rgba(255,255,255,.7);
  --check-border:rgba(35,49,78,.3);
  --code-bg:rgba(35,49,78,.07);
  --read-text:#34405a;
  --read-heading:#0d1424;
  --link-on-glass:#0a7586;
  --glass-divider:rgba(35,49,78,.16);
  --glass-outline:rgba(35,49,78,.22);
  --glass-edge:rgba(255,255,255,.85);
  --glass-shadow:0 40px 100px rgba(33,44,70,.2),inset 0 1px 0 #fff,inset 0 0 0 1px rgba(255,255,255,.35);
  --glass-window:radial-gradient(90% 55% at 0% 0%,rgba(255,255,255,.4),transparent 55%),linear-gradient(180deg,rgba(255,255,255,0) 40%,rgba(255,255,255,.2)),linear-gradient(150deg,rgba(255,255,255,.6),rgba(255,255,255,.5) 55%,rgba(255,255,255,.56));
  --glass-rail:linear-gradient(160deg,rgba(255,255,255,.74),rgba(255,255,255,.56));
  --glass-blur:blur(40px) saturate(150%) brightness(1.12);
  --rail-icon:#3b465c;
  --rail-hover:rgba(255,255,255,.7);
  --rail-active:#fff;
  --rail-active-edge:rgba(255,255,255,.95);
  background-color:#e9ecf4;background-image:none;
}
:root[data-theme="light"] body.glass::before{
  opacity:1;mask-image:none;
  background:url('/meeting/static/meeting-background-light.jpg') center/cover no-repeat;
  filter:blur(3px) saturate(1.05);
}
:root[data-theme="light"] body.glass::after{background:rgba(35,49,78,.3)}
:root[data-theme="light"] body.glass .sidebar,:root[data-theme="light"] body.glass .float-panel{box-shadow:0 24px 60px rgba(33,44,70,.18),inset 0 1px 0 #fff}
:root[data-theme="light"] body.glass .nav-link.is-active,:root[data-theme="light"] body.glass .result-nav a.is-current{box-shadow:0 6px 18px rgba(33,44,70,.14)}
:root[data-theme="light"] body.glass .page-kicker,:root[data-theme="light"] body.glass .analysis-guide-eyebrow{background:rgba(255,255,255,.7);border-color:rgba(255,255,255,.9)}
:root[data-theme="light"] body.glass .analysis-guide-step:not(.is-current):not(.is-done) .analysis-guide-icon{background:rgba(255,255,255,.75)}
:root[data-theme="light"] body.glass .page-mode-badge{background:rgba(255,255,255,.72);border-color:rgba(255,255,255,.95)}
:root[data-theme="light"] body.glass .content{scrollbar-color:rgba(35,49,78,.28) transparent}
:root[data-theme="light"] body.glass input::placeholder{color:#6b768b}
:root[data-theme="light"] body.glass input[type="file"]{border-color:rgba(35,49,78,.28);background:rgba(35,49,78,.04)}
:root[data-theme="light"] body.glass input[type="file"]:hover{border-color:rgba(35,49,78,.45);background:rgba(35,49,78,.08)}
:root[data-theme="light"] body.glass input[type="file"]::file-selector-button{border-color:rgba(35,49,78,.2);background:rgba(255,255,255,.8)}
:root[data-theme="light"] body.glass button.secondary,:root[data-theme="light"] body.glass .button.secondary{background:rgba(255,255,255,.6);border-color:rgba(35,49,78,.18);box-shadow:none}
:root[data-theme="light"] body.glass .pipeline-progress-track{background:rgba(35,49,78,.1)}
:root[data-theme="light"] body.glass .history-table td a{background:rgba(255,255,255,.6);border-color:rgba(35,49,78,.18)}
:root[data-theme="light"] body.glass .result-section-index{background:rgba(255,255,255,.72)}
/* 淺色的三種小標籤：彩色字落在彩色小底上對比不夠，改成偏白的底、深一點的字，再用同色細框保留顏色辨識。 */
:root[data-theme="light"] body.glass :is(.result-body,.markdown-body) p.topic-label{background:rgba(255,255,255,.66)}
:root[data-theme="light"] body.glass :is(.result-body,.markdown-body) p.topic-label.is-fact{color:#075a69;box-shadow:inset 0 0 0 1px rgba(var(--info-rgb),.45)}
:root[data-theme="light"] body.glass :is(.result-body,.markdown-body) p.topic-label.is-decision{color:#0a5c38;box-shadow:inset 0 0 0 1px rgba(var(--success-rgb),.45)}
:root[data-theme="light"] body.glass :is(.result-body,.markdown-body) p.topic-label.is-open{color:#6a3b00;box-shadow:inset 0 0 0 1px rgba(var(--warning-rgb),.55)}
/* 下載清單第一顆是主要按鈕：要放在所有「次要按鈕」玻璃規則之後、而且優先權更高，才不會被蓋成白底白字。 */
body.glass .float-panel .result-downloads a.button.secondary:first-child{
  background:linear-gradient(135deg,var(--accent),var(--accent-strong));border-color:transparent;color:#fff;
  box-shadow:0 12px 30px color-mix(in srgb,var(--accent) 34%,transparent),inset 0 1px 0 rgba(255,255,255,.3);
}
"""


def dashboard_page(
    title: str,
    active_nav: str,
    role: str,
    content: str,
    lede: str = "",
    extra_style: str = "",
    glass: bool = True,
    side_panel: str = "",
) -> str:
    lede_html = f'<p class="page-lede">{html.escape(lede)}</p>' if lede else ""
    mode_label = "Admin console" if role == "admin" else "Meeting workspace"
    mode_badge = "Administrator" if role == "admin" else "AI assisted"
    # 只有毛玻璃版型有「右側懸浮面板」（跟左邊的側欄一樣獨立浮在主視窗外面）；
    # 放在 .layout 裡、<main> 後面，樣式見 GLASS_THEME_CSS 的 .float-panel。
    side_panel_html = (
        f'<aside class="float-panel" aria-label="本頁導覽與下載">{side_panel}</aside>' if glass and side_panel else ""
    )
    return f"""
    <!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>{html.escape(title)}｜AI 會議整理</title>
    <link rel="icon" href="/favicon.ico?v=20260904" sizes="any">
    <link rel="icon" type="image/png" sizes="64x64" href="/meeting/static/favicon.png?v=20260904">
    {theme_bootstrap()}
    <style>{BASE_CSS}{LIGHT_THEME_CSS}{GLASS_THEME_CSS if glass else ""}{extra_style}</style>
    </head><body class="role-{html.escape(role)}{" glass" if glass else ""}">
    <div class="layout">
      {nav_sidebar(active_nav, role)}
      <main class="content">
        <header class="page-header">
          <div>
            <div class="page-kicker">{mode_label}</div>
            <h1>{html.escape(title)}</h1>
            {lede_html}
          </div>
          <div class="page-mode-badge">{mode_badge}</div>
        </header>
        {content}
      </main>
      {side_panel_html}
    </div>
    {BFCACHE_BUSTER_SCRIPT}
    {SESSION_WATCH_SCRIPT}
    </body></html>
    """
