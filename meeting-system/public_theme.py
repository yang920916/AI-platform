"""
會議系統少數幾個伺服器端直接輸出 HTML 的公開頁面（未登入首頁、已登出、
被踢出、維護中）共用的視覺樣式。

這裡刻意比照 central-iam/app.py 的 account_page()／home() 用的「示範AI
工具間」品牌視覺（深藍底 + 橘色漸層強調色的玻璃擬態卡片、Inter 字型），
避免使用者從公司首頁點進會議系統後，又在登入/登出這類過場頁面上看到
風格完全不同的畫面。

同時支援 central-iam 的淺色主題：顏色全部走 CSS 變數，深色是預設值，
:root[data-theme="light"] 只覆寫變數（淺色配色對照 central-iam/static/theme.css）。
"""

from contextvars import ContextVar

# 目前這個請求的登入者在 central-iam 選的外觀（"light"／"dark"），不知道（沒登入、
# 帳號還沒選過、central-iam 暫時查不到）時是 None。由 gateway.py 的 middleware 在
# 每個請求開始時設定（見 theme_sync.py），dashboard_page()／public_page() 在輸出
# HTML 時讀取——這樣各個路由不必都多帶一個 theme 參數。
current_theme: ContextVar[str | None] = ContextVar("current_theme", default=None)

# 跟 central-iam/iam/templates_common.py 的 THEME_HEAD 同一個約定：在 <head> 裡、
# 樣式表之前就把 data-theme 設好，避免使用者先看到一瞬間錯的主題。
# - 已經知道偏好：直接套用，同時寫進瀏覽器本機的 platform-theme 當快取。
# - 不知道：讀上次留下的本機快取（登出／被踢出／維護中這些沒有登入者可查的頁面
#   靠這個維持跟使用者上次看到的一致）；讀不到（或被瀏覽器擋掉）就維持深色預設。
_CACHED_THEME_BOOTSTRAP = (
    "<script>(function(){try{var t=localStorage.getItem('platform-theme');"
    "document.documentElement.dataset.theme=t==='light'?'light':'dark'}"
    "catch(e){document.documentElement.dataset.theme='dark'}})()</script>"
)


def theme_bootstrap() -> str:
    theme = current_theme.get()
    if theme in ("light", "dark"):
        return (
            "<script>(function(){try{localStorage.setItem('platform-theme','%s')}catch(e){}"
            "document.documentElement.dataset.theme='%s'})()</script>" % (theme, theme)
        )
    return _CACHED_THEME_BOOTSTRAP


def public_page(title: str, heading: str, body_html: str, icon: str = "", actions_html: str = "") -> str:
    icon_html = f'<div class="icon">{icon}</div>' if icon else ""
    return f"""
    <!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>{title}｜AI 會議整理</title>
    <link rel="icon" href="/favicon.ico?v=20260904" sizes="any">
    <link rel="icon" type="image/png" sizes="64x64" href="/meeting/static/favicon.png?v=20260904">
    {theme_bootstrap()}
    <style>
    :root{{color-scheme:dark;--page-bg:#12163f;--page-glow-a:rgba(235,103,14,.16);--page-glow-b:rgba(255,255,255,.05);--card-bg:rgba(42,53,130,.4);--card-border:rgba(255,255,255,.14);--card-shadow:0 24px 70px rgba(0,0,0,.5);--card-shadow-hover:0 24px 70px rgba(0,0,0,.5),0 0 44px rgba(235,103,14,.22);--ink:#ffffff;--muted:#9fa4d1;--orange:#eb670e;--notice-bg:rgba(159,18,57,.18);--notice-text:#fda4af;--notice-border:rgba(159,18,57,.4);--btn-bg:linear-gradient(135deg,#eb670e,#b8500b);--btn-shadow:0 10px 26px rgba(235,103,14,.35);--btn-secondary-bg:rgba(255,255,255,.04);--btn-secondary-text:#eb670e;--btn-secondary-border:rgba(235,103,14,.4)}}
    :root[data-theme="light"]{{color-scheme:light;--page-bg:#f6f7fb;--page-glow-a:rgba(235,103,14,.13);--page-glow-b:rgba(42,53,130,.12);--card-bg:rgba(255,255,255,.88);--card-border:rgba(35,49,78,.13);--card-shadow:0 1px 2px rgba(33,44,70,.04),0 18px 50px rgba(33,44,70,.12);--card-shadow-hover:0 1px 2px rgba(33,44,70,.04),0 18px 50px rgba(33,44,70,.14),0 0 36px rgba(235,103,14,.12);--ink:#172033;--muted:#505c73;--notice-bg:#fdecef;--notice-text:#a8213a;--notice-border:rgba(196,43,69,.28);--btn-bg:linear-gradient(135deg,#d2560a,#a94207);--btn-shadow:0 8px 20px rgba(194,78,9,.28);--btn-secondary-bg:#fff;--btn-secondary-text:#b94708;--btn-secondary-border:rgba(185,71,8,.4)}}
    *{{box-sizing:border-box}}
    body{{font-family:Inter,system-ui,-apple-system,sans-serif;background:var(--page-bg);background-image:radial-gradient(circle at 15% 12%,var(--page-glow-a) 0%,transparent 45%),radial-gradient(circle at 85% 88%,var(--page-glow-b) 0%,transparent 50%);background-attachment:fixed;color:var(--ink);margin:0;min-height:100vh}}
    :root[data-theme="light"] body{{background-image:radial-gradient(circle at 12% 8%,var(--page-glow-a) 0%,transparent 42%),radial-gradient(circle at 88% 72%,var(--page-glow-b) 0%,transparent 50%),linear-gradient(135deg,#fff8f1 0%,#f5f5fb 48%,#eef1ff 100%)}}
    main{{position:relative;z-index:1;max-width:480px;margin:12vh auto;background:var(--card-bg);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);padding:40px;border:1px solid var(--card-border);border-radius:24px;box-shadow:var(--card-shadow);text-align:center;transition:.3s}}
    main:hover{{border-color:rgba(235,103,14,.55);box-shadow:var(--card-shadow-hover)}}
    .icon{{display:flex;justify-content:center;align-items:center;font-size:40px;margin-bottom:12px;color:var(--orange)}}
    .icon .ui-icon{{width:48px;height:48px;stroke:currentColor;stroke-width:2}}
    h1{{color:var(--ink);margin:10px 0;font-size:26px}}
    p{{color:var(--muted);line-height:1.75;margin:0 0 6px}}
    .notice{{background:var(--notice-bg);color:var(--notice-text);padding:12px 14px;border-radius:10px;border:1px solid var(--notice-border);margin:16px 0;text-align:left}}
    .actions{{display:flex;flex-direction:column;gap:12px;margin-top:26px}}
    .button{{display:inline-flex;align-items:center;justify-content:center;gap:8px;width:100%;padding:14px;border:0;border-radius:12px;background:var(--btn-bg);color:white;font-size:16px;font-weight:750;text-align:center;text-decoration:none;cursor:pointer;box-shadow:var(--btn-shadow)}}
    .button.secondary{{background:var(--btn-secondary-bg);color:var(--btn-secondary-text);border:1px solid var(--btn-secondary-border);box-shadow:none}}
    .button .ui-icon{{width:18px;height:18px;stroke:currentColor;stroke-width:2}}
    </style></head><body><main>{icon_html}<h1>{heading}</h1>{body_html}{actions_html}</main></body></html>
    """
