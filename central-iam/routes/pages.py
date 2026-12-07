import html
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi import APIRouter, Request
from iam.templates_common import BFCACHE_BUSTER_SCRIPT, LIVE_CLOCK_SCRIPT, MAINTENANCE_CARD_CSS, MEETING_STATUS_WIDGET_CSS, MEETING_STATUS_WIDGET_SCRIPT, NOTIFICATION_CENTER_CSS, NOTIFICATION_CENTER_SCRIPT, SESSION_WATCH_SCRIPT, SUPPORT_CONTACT_CSS, THEME_HEAD, THEME_SCRIPT, WELCOME_WIDGETS_CSS, account_page, menu_tile_html, notification_center_html, support_contact_section_html
from iam.calendar_html import CALENDAR_WIDGET_CSS, PORTAL_CALENDAR_SCRIPT
from iam.config import ASSISTANT_PUBLIC_PORT, COMPUTE_CENTER_PUBLIC_PORT, CRM_PUBLIC_PORT, DB_OVERVIEW_PUBLIC_PORT, DOWNSTREAM_SYSTEM_LABELS, EDUTRACK_PUBLIC_PORT, EXTENSION_DIRECTORY, IAM_ADMIN_ROLE, IAM_SUPER_ADMIN_ROLE, MEETING_PUBLIC_PORT, MK_DASHBOARD_PUBLIC_PORT, OTHER_COMPANY_SYSTEMS, PII_PUBLIC_PORT, RAG_SYSTEM_PUBLIC_PORT, REQUEST_PORTAL_PUBLIC_PORT, SYSTEM_TAGS, TODO_PUBLIC_PORT, TOKEN_TRACKER_PUBLIC_PORT
from iam.assistant_widget import ASSISTANT_WIDGET_HEAD, ASSISTANT_WIDGET_SCRIPT, assistant_widget_html
from iam.weather import WEATHER_WIDGET_CSS, weather_widget_html
from iam.gateway_client import cross_system_url
from iam.icons import card_icon_html
from iam.system_tags import APP_FILTER_SCRIPT, SYSTEM_TAG_CSS, card_tag_attr, filter_menu_html, tag_chips_html
from iam.db import db
from iam.portal_live import PORTAL_LIVE_SCRIPT, build_portal_live
from iam.portal_schedule import SCHEDULE_CSS, SCHEDULE_SCRIPT
from iam.session import force_password_change_redirect, iam_roles_for, user_from_session, user_has_client_access
from iam.maintenance import get_external_link_maintenance, get_maintenance_mode


router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def home(request: Request):
    user = user_from_session(request)
    if user:
        return RedirectResponse("/portal", status_code=303)

    # 「公司系統」選單：每個 tile 直接連到該系統自己的登入入口（跟
    # /portal 的「開啟系統」用同一個 cross_system_url() 做法），不是連
    # 到中央平台的 /login——這樣點下去、輸入帳密登入後，會直接照 OAuth
    # 流程導去使用者點的那個系統，不會先繞去 /portal 再讓使用者自己選
    # 一次（兩邊選單長得一樣，直接跳過中間這一步，使用者也不會覺得多了
    # 一個功能重複的畫面）。OTHER_COMPANY_SYSTEMS 是其他公司內部系統的
    # 捷徑（見常數定義處），不用改這裡的版面。
    #
    # 這份清單跟 /portal 的下游系統卡片是同一批、同一個順序：新增下游系統時
    # 兩邊都要加（NEW_SUBSYSTEM_GUIDE.md）。首頁沒有登入、不看角色，所以
    # 管理者專用的系統（資料庫總覽、運算中心）也會列出來；沒有權限的人點下
    # 去，會在該系統的 /authorize 被擋下，跟 CRM 等有角色限制的系統一樣。
    meeting_login_url = cross_system_url(request, MEETING_PUBLIC_PORT, "/login")
    pii_login_url = cross_system_url(request, PII_PUBLIC_PORT, "/api/auth/sso/start")
    crm_login_url = cross_system_url(request, CRM_PUBLIC_PORT, "/api/v1/auth/sso/start")
    edutrack_login_url = cross_system_url(request, EDUTRACK_PUBLIC_PORT, "/login")
    request_portal_login_url = cross_system_url(request, REQUEST_PORTAL_PUBLIC_PORT, "/login")
    rag_system_login_url = cross_system_url(request, RAG_SYSTEM_PUBLIC_PORT, "/login")
    assistant_login_url = cross_system_url(request, ASSISTANT_PUBLIC_PORT, "/login")
    mk_dashboard_login_url = cross_system_url(request, MK_DASHBOARD_PUBLIC_PORT, "/login")
    todo_login_url = cross_system_url(request, TODO_PUBLIC_PORT, "/login")
    token_tracker_login_url = cross_system_url(request, TOKEN_TRACKER_PUBLIC_PORT, "/login")
    db_overview_login_url = cross_system_url(request, DB_OVERVIEW_PUBLIC_PORT, "/login")
    compute_center_login_url = cross_system_url(request, COMPUTE_CENTER_PUBLIC_PORT, "/login")
    system_tiles = "".join(
        menu_tile_html(icon, label, url, identifier, get_maintenance_mode(identifier))
        for icon, label, url, identifier in (
            ("microphone", DOWNSTREAM_SYSTEM_LABELS["meeting-system"], meeting_login_url, "meeting-system"),
            ("privacy", DOWNSTREAM_SYSTEM_LABELS["pii-system"], pii_login_url, "pii-system"),
            ("chart", DOWNSTREAM_SYSTEM_LABELS["crm"], crm_login_url, "crm"),
            ("book", DOWNSTREAM_SYSTEM_LABELS["edutrack"], edutrack_login_url, "edutrack"),
            ("clipboard", DOWNSTREAM_SYSTEM_LABELS["internal-request-portal"], request_portal_login_url, "internal-request-portal"),
            ("search", DOWNSTREAM_SYSTEM_LABELS["rag-system"], rag_system_login_url, "rag-system"),
            ("assistant", DOWNSTREAM_SYSTEM_LABELS["assistant"], assistant_login_url, "assistant"),
            ("calendar", DOWNSTREAM_SYSTEM_LABELS["mk-dashboard"], mk_dashboard_login_url, "mk-dashboard"),
            ("check", DOWNSTREAM_SYSTEM_LABELS["todo"], todo_login_url, "todo"),
            ("gauge", DOWNSTREAM_SYSTEM_LABELS["token-tracker"], token_tracker_login_url, "token-tracker"),
            ("database", DOWNSTREAM_SYSTEM_LABELS["db-overview"], db_overview_login_url, "db-overview"),
            ("server", DOWNSTREAM_SYSTEM_LABELS["compute-center"], compute_center_login_url, "compute-center"),
        )
    )
    system_tiles += "".join(
        menu_tile_html(
            item.get("icon_key", "link"), item["label"], item["url"], item["key"],
            get_external_link_maintenance(item["key"]),
        )
        for item in OTHER_COMPANY_SYSTEMS
    )

    extension_section = ""
    if EXTENSION_DIRECTORY:
        ext_rows = "".join(
            f"<tr><td>{html.escape(item['department'])}</td><td>{html.escape(item['extension'])}</td></tr>"
            for item in EXTENSION_DIRECTORY
        )
        extension_section = f"""
        <section class="menu-section"><h2>常用分機</h2>
        <div class="table-wrap"><table class="ext-table"><thead><tr><th>單位</th><th>分機</th></tr></thead><tbody>{ext_rows}</tbody></table></div>
        </section>
        """

    return f"""
    <!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>AI 工具間</title>
    <link rel="icon" type="image/png" href="/static/favicon.png">
    <style>
    *{{box-sizing:border-box}} body{{font-family:Inter,system-ui,sans-serif;margin:0;min-height:100vh;color:#ffffff;background:#12163f;background-image:radial-gradient(circle at 12% 8%,rgba(235,103,14,.16) 0%,transparent 45%),radial-gradient(circle at 88% 85%,rgba(255,255,255,.05) 0%,transparent 50%);background-attachment:fixed}}
    .shell{{position:relative;z-index:1;max-width:1120px;margin:auto;padding:8vh 28px 10vh}}
    .eyebrow{{color:#eb670e;font-weight:800;letter-spacing:.14em;font-size:13px}} h1{{font-size:44px;line-height:1.15;margin:16px 0;color:#ffffff}} .lead{{font-size:17px;line-height:1.8;color:#9fa4d1;max-width:650px}}
    .actions{{display:flex;gap:12px;margin-top:26px}} .btn{{padding:14px 22px;border-radius:12px;text-decoration:none;font-weight:750}} .primary{{background:linear-gradient(135deg,#eb670e,#b8500b);color:white;box-shadow:0 10px 30px rgba(235,103,14,.35)}} .secondary{{background:rgba(255,255,255,.04);color:#eb670e;border:1px solid rgba(235,103,14,.4)}}
    .menu-section{{margin-top:52px}} .menu-section h2{{font-size:20px;margin:0 0 16px;color:#ffffff}}
    {SUPPORT_CONTACT_CSS}
    {MAINTENANCE_CARD_CSS}
    .menu-grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:14px}}
    .menu-tile{{display:flex;align-items:center;gap:14px;padding:18px 20px;background:rgba(42,53,130,.4);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);border:1px solid rgba(255,255,255,.14);border-radius:16px;text-decoration:none;color:#ffffff;font-weight:700;transition:.25s}}
    .menu-tile:hover{{border-color:rgba(235,103,14,.55);box-shadow:0 12px 30px rgba(0,0,0,.35),0 0 24px rgba(235,103,14,.18);transform:translateY(-2px)}}
    .menu-icon{{width:40px;height:40px;border-radius:12px;background:rgba(235,103,14,.16);color:#eb670e;display:grid;place-items:center;font-size:20px;flex-shrink:0}}
    .table-wrap{{overflow-x:auto;border-radius:16px;border:1px solid rgba(255,255,255,.14)}}
    .ext-table{{width:100%;border-collapse:collapse;background:rgba(42,53,130,.25)}} .ext-table th,.ext-table td{{padding:12px 16px;text-align:left;border-bottom:1px solid rgba(255,255,255,.08);color:#ffffff}} .ext-table th{{color:#9fa4d1;font-weight:700;font-size:13px}} .ext-table tr:last-child td{{border-bottom:0}}
    @media(max-width:760px){{h1{{font-size:32px}}.shell{{padding-top:5vh}}}}
    </style>{THEME_HEAD}</head><body class="landing-page"><main class="shell">
    <div class="eyebrow">COMPANY IDENTITY HUB</div><h1>示範AI工具間</h1><p class="lead">TAIWAN SHAN YIN INTERNATIONAL CO., LTD.</p>
    <div class="actions"><a class="btn primary" href="/login">登入平台</a></div>
    <section class="menu-section"><h2>公司系統</h2><div class="menu-grid">{system_tiles}</div></section>
    {extension_section}
    {support_contact_section_html()}
    </main>{BFCACHE_BUSTER_SCRIPT}{THEME_SCRIPT}<script src="/static/databg.js" defer></script></body></html>
    """


@router.get("/portal/live")
def portal_live(request: Request):
    """首頁開著不動時的自動更新資料（見 iam/portal_live.py）。沒登入或要先改密碼回 JSON 錯誤碼，
    不做導向：這是頁面裡的腳本在呼叫，導去登入頁的 HTML 對它沒有用。"""
    headers = {"Cache-Control": "no-store"}
    user = user_from_session(request)
    if not user:
        return JSONResponse({"detail": "Not authenticated"}, status_code=401, headers=headers)
    if force_password_change_redirect(user):
        return JSONResponse({"detail": "Password change required"}, status_code=403, headers=headers)
    return JSONResponse(build_portal_live(request, user), headers=headers)


@router.get("/portal", response_class=HTMLResponse)
def portal(request: Request):
    user = user_from_session(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    blocked = force_password_change_redirect(user)
    if blocked:
        return blocked
    with db() as conn:
        roles = {row["role"] for row in conn.execute("SELECT role FROM user_roles WHERE user_id=?", (user["id"],))}
    display_name = html.escape(user["display_name"] or user["username"])
    username = html.escape(user["username"])
    initial = html.escape((user["display_name"] or user["username"])[0].upper())
    avatar_filename = user["avatar_filename"] if "avatar_filename" in user.keys() else None
    avatar_content = (
        f'<img src="/avatar/{html.escape(avatar_filename)}" alt="{display_name} 的大頭照">'
        if avatar_filename
        else initial
    )

    is_iam_admin = bool(iam_roles_for(user["id"]) & {IAM_SUPER_ADMIN_ROLE, IAM_ADMIN_ROLE})
    has_meeting_access = "meeting:user" in roles or "meeting:admin" in roles
    has_assistant_access = "assistant:user" in roles or "assistant:admin" in roles

    # 每張「畫面上看得到的」卡片的標籤，最後交給 filter_menu_html 組篩選
    # 選單——沒權限的系統不會進來，所以選單只會列出使用者真的有卡片的分類。
    shown_card_tags: list[tuple[str, ...]] = []

    def system_card(icon, title, description, url, allowed, identifier="", in_maintenance=False, tags=None):
        # 未獲授權的系統不出現在使用者的應用清單。這裡只處理顯示；
        # OAuth /authorize 還會再做一次伺服器端權限檢查，避免直接輸入
        # 子系統網址繞過入口。管理者不受維護模式影響，所以
        # in_maintenance 只會由呼叫端在非管理者時傳入 True。
        # tags 沒傳就用 identifier 去 SYSTEM_TAGS 查（下游系統）；外部
        # 捷徑的標籤放在 OTHER_COMPANY_SYSTEMS 項目裡，由呼叫端傳入。
        if not allowed:
            return ""
        tags = SYSTEM_TAGS.get(identifier, ()) if tags is None else tuple(tags)
        shown_card_tags.append(tags)
        tag_attr = card_tag_attr(tags)
        chips = tag_chips_html(tags)
        if in_maintenance:
            return (
                f'<a class="system-card is-maintenance"{tag_attr} href="/maintenance/{html.escape(identifier)}"><span class="maintenance-badge">維護中</span>'
                f'<div class="system-icon">{card_icon_html(icon)}</div><h2>{title}</h2><p>{description}</p>{chips}'
                f'<span class="open maintenance-link">查看說明 <span aria-hidden="true">→</span></span></a>'
            )
        action = '<span class="open">開啟系統 <span aria-hidden="true">→</span></span>'
        return f'<a class="system-card"{tag_attr} href="{html.escape(url)}"><div class="system-icon">{card_icon_html(icon)}</div><h2>{title}</h2><p>{description}</p>{chips}{action}</a>'

    def builtin_card(key, href, icon, title, description, open_label):
        # 平台內建功能（行事曆、個人設定、系統管理）：不看下游 roles，也
        # 沒有維護模式，標籤用固定 key 到 SYSTEM_TAGS 查。
        tags = SYSTEM_TAGS.get(key, ())
        shown_card_tags.append(tags)
        return (
            f'<a class="system-card"{card_tag_attr(tags)} href="{href}"><div class="system-icon">{card_icon_html(icon)}</div>'
            f'<h2>{title}</h2><p>{description}</p>{tag_chips_html(tags)}'
            f'<span class="open">{open_label} <span aria-hidden="true">→</span></span></a>'
        )

    meeting_app_url = cross_system_url(request, MEETING_PUBLIC_PORT, "/login")
    deidentification_app_url = cross_system_url(request, PII_PUBLIC_PORT, "/api/auth/sso/start")
    crm_app_url = cross_system_url(request, CRM_PUBLIC_PORT, "/api/v1/auth/sso/start")
    edutrack_app_url = cross_system_url(request, EDUTRACK_PUBLIC_PORT, "/login")
    request_portal_app_url = cross_system_url(request, REQUEST_PORTAL_PUBLIC_PORT, "/login")
    rag_system_app_url = cross_system_url(request, RAG_SYSTEM_PUBLIC_PORT, "/login")
    systems = system_card(
        "microphone", DOWNSTREAM_SYSTEM_LABELS["meeting-system"], "上傳會議音檔，產生會議記錄、重點與待辦事項。",
        meeting_app_url, has_meeting_access,
        "meeting-system", get_maintenance_mode("meeting-system") and not is_iam_admin,
    )
    systems += system_card(
        "privacy", DOWNSTREAM_SYSTEM_LABELS["pii-system"], "辨識並遮蔽內容中的敏感個資，確保資料安全使用。",
        deidentification_app_url, "pii:user" in roles or "pii:admin" in roles,
        "pii-system", get_maintenance_mode("pii-system") and not is_iam_admin,
    )
    systems += system_card(
        "chart", DOWNSTREAM_SYSTEM_LABELS["crm"], "管理客戶、報價、訂單、庫存與業務流程。",
        crm_app_url, "crm:user" in roles or "crm:admin" in roles,
        "crm", get_maintenance_mode("crm") and not is_iam_admin,
    )
    systems += system_card(
        "book", DOWNSTREAM_SYSTEM_LABELS["edutrack"], "填報教育訓練時數、上傳佐證，HR 審核與統計報表。",
        edutrack_app_url, "edutrack:user" in roles or "edutrack:admin" in roles,
        "edutrack", get_maintenance_mode("edutrack") and not is_iam_admin,
    )
    systems += system_card(
        "clipboard", DOWNSTREAM_SYSTEM_LABELS["internal-request-portal"], "提出內部系統需求、補充資料並追蹤評估與排程狀態。",
        request_portal_app_url, "request:user" in roles or "request:admin" in roles,
        "internal-request-portal", get_maintenance_mode("internal-request-portal") and not is_iam_admin,
    )
    systems += system_card(
        "search", DOWNSTREAM_SYSTEM_LABELS["rag-system"], "瀏覽會議系統已審核知識的鏡像索引狀態。",
        rag_system_app_url, "rag:user" in roles or "rag:admin" in roles,
        "rag-system", get_maintenance_mode("rag-system") and not is_iam_admin,
    )
    assistant_in_maintenance = get_maintenance_mode("assistant") and not is_iam_admin
    systems += system_card(
        "assistant", DOWNSTREAM_SYSTEM_LABELS["assistant"], "以你的權限查詢公司知識庫，透過地端 AI 回答並附上出處。",
        cross_system_url(request, ASSISTANT_PUBLIC_PORT, "/login"), has_assistant_access,
        "assistant", assistant_in_maintenance,
    )
    # MK_Dashboard（行銷課專案進度）：有 MK_Dashboard:user／:admin 的人才看得到卡片。
    systems += system_card(
        "calendar", DOWNSTREAM_SYSTEM_LABELS["mk-dashboard"], "追蹤參展與課程專案的時間軸、任務進度與人力配置。",
        cross_system_url(request, MK_DASHBOARD_PUBLIC_PORT, "/login"), "MK_Dashboard:user" in roles or "MK_Dashboard:admin" in roles,
        "mk-dashboard", get_maintenance_mode("mk-dashboard") and not is_iam_admin,
    )
    # 額度監控：有 quota:user／:admin 的人才看得到卡片（個人使用資訊，批次匯入帳號不會自動核發）。
    systems += system_card(
        "gauge", DOWNSTREAM_SYSTEM_LABELS["token-tracker"], "連結自己的 Codex／Claude 帳號，查看「5 小時」與「每週」額度還剩多少、什麼時候重設。",
        cross_system_url(request, TOKEN_TRACKER_PUBLIC_PORT, "/login"), "quota:user" in roles or "quota:admin" in roles,
        "token-tracker", get_maintenance_mode("token-tracker") and not is_iam_admin,
    )
    # 管理部 TODO 不在這裡放大卡片：入口只留「SOS 求救站」裡的「施工進度」小卡片
    # （iam.progress_html，連到 /progress 再導去 TODO 登入），以及首頁／選單的公司系統連結。
    # 資料庫總覽只開放給中央平台管理者：沒有自己的角色，能不能看到卡片跟
    # /authorize 用同一個 user_has_client_access() 判斷。
    systems += system_card(
        "database", DOWNSTREAM_SYSTEM_LABELS["db-overview"], "查看各子系統的資料庫結構與資料內容；敏感欄位遮罩，每次查看都留紀錄。",
        cross_system_url(request, DB_OVERVIEW_PUBLIC_PORT, "/login"), user_has_client_access(user["id"], "db-overview"),
        "db-overview", get_maintenance_mode("db-overview") and not is_iam_admin,
    )
    # 運算中心（Gateway 管理介面）只有一個角色 compute:admin，要由管理者逐一授權；
    # 卡片跟 /authorize 一樣只看這個角色，沒有授權的人畫面上完全看不到入口。
    systems += system_card(
        "server", DOWNSTREAM_SYSTEM_LABELS["compute-center"], "管理 AI 算力叢集節點、API 金鑰與任務佇列，查看用量與請求紀錄。",
        cross_system_url(request, COMPUTE_CENTER_PUBLIC_PORT, "/login"), "compute:admin" in roles,
        "compute-center", get_maintenance_mode("compute-center") and not is_iam_admin,
    )
    # 下游系統卡片完成後再放平台內建功能。行事曆本身不用權限判斷（每個登入者都看得到連結，能不能
    # 「建立」事件是進 /calendar 頁面之後才依 calendar_role_for() 判斷的
    # 事），不像下游系統卡片需要先檢查 roles 才決定連結是否可點。
    systems += builtin_card("calendar", "/calendar", "calendar", "行事曆", "快速記錄私人備忘錄，或建立需要共同追蹤的事件。", "前往行事曆")
    # 跟首頁「公司系統」選單共用同一份 OTHER_COMPANY_SYSTEMS，不用權限
    # 判斷（這些是外部捷徑連結，不是中央平台管的下游系統，沒有 roles
    # 可以檢查），一律當作可以直接開啟，只看維護狀態。
    systems += "".join(
        system_card(
            item.get("icon_key", "link"),
            html.escape(item["label"]),
            html.escape(item.get("description") or "外部系統捷徑。"),
            item["url"],
            True,
            item["key"],
            get_external_link_maintenance(item["key"]) and not is_iam_admin,
            tags=item.get("tags", ()),
        )
        for item in OTHER_COMPANY_SYSTEMS
    )
    # 個人設定卡片順序在系統管理之前，所以先算好再跟 admin_card 一起放進頁面。
    profile_card = builtin_card("profile", "/profile", "user", "個人設定", "調整姓名、顯示名稱、個人大頭照與介面外觀。", "管理設定")
    admin_card = ""
    if is_iam_admin:
        admin_card = builtin_card("admin", "/admin", "admin", "系統管理", "管理帳號、指派權限與查看管理日誌。", "前往管理")
    # 沒有會議系統權限的人，畫面上連小工具的容器都不放，前端腳本靠
    # getElementById 找不到就直接跳過輪詢（見 MEETING_STATUS_WIDGET_SCRIPT
    # 開頭的判斷），不會白白對一個用不到的功能發請求。
    meeting_status_widget_html = (
        """
        <div class="status-widget" id="meeting-status-widget">
          <div class="status-title" id="meeting-status-title"></div>
          <div class="status-track"><div class="status-fill" id="meeting-status-fill"></div></div>
          <div class="status-text" id="meeting-status-text"></div>
          <div class="status-queue" id="meeting-status-queue"></div>
        </div>
        """
        if has_meeting_access
        else ""
    )
    meeting_status_widget_script = MEETING_STATUS_WIDGET_SCRIPT if has_meeting_access else ""

    # 「今日事項」、「行程總覽」與月曆小工具：首頁載入時與開著不動時的自動更新（/portal/live）
    # 走同一個 build_portal_live，排版與內容一定一樣（見 iam/portal_live.py）。
    live = build_portal_live(request, user)
    assistant_widget = (
        assistant_widget_html(
            cross_system_url(request, ASSISTANT_PUBLIC_PORT, "/widget"),
            in_maintenance=assistant_in_maintenance,
        )
        if has_assistant_access
        else ""
    )
    assistant_widget_head = ASSISTANT_WIDGET_HEAD if has_assistant_access else ""
    assistant_widget_script = ASSISTANT_WIDGET_SCRIPT if has_assistant_access and not assistant_in_maintenance else ""

    return f"""
    <!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>系統總覽｜AI 工具間</title><link rel="icon" type="image/png" href="/static/favicon.png"><style>
    *{{box-sizing:border-box}} body{{font-family:Inter,system-ui,sans-serif;margin:0;background:#12163f;background-image:radial-gradient(circle at 10% 0%,rgba(235,103,14,.14) 0%,transparent 40%),radial-gradient(circle at 90% 60%,rgba(255,255,255,.05) 0%,transparent 50%);background-attachment:fixed;color:#ffffff;min-height:100vh}} header{{height:76px;background:rgba(15,18,50,.85);backdrop-filter:blur(12px);-webkit-backdrop-filter:blur(12px);border-bottom:1px solid rgba(255,255,255,.12);display:flex;align-items:center;justify-content:space-between;padding:0 max(28px,calc((100% - 1120px)/2));position:sticky;top:0;z-index:5}}
    .brand{{display:flex;align-items:center;gap:10px;font-size:19px;font-weight:850;color:#eb670e}} .brand img{{height:34px;display:block}} .account{{display:flex;align-items:center;gap:12px}} .avatar{{width:44px;height:44px;border-radius:50%;background:linear-gradient(135deg,#eb670e,#b8500b);color:#fff;display:grid;place-items:center;font-weight:850;overflow:hidden;border:2px solid rgba(235,103,14,.4)}} .avatar img{{width:100%;height:100%;object-fit:cover}} .account small{{display:block;color:#9fa4d1}} .logout{{color:#9fa4d1;text-decoration:none;margin-left:12px}} .logout:hover{{color:#eb670e}}
    main{{position:relative;z-index:1;max-width:1120px;margin:0 auto;padding:52px 28px}} .welcome{{padding:34px;background:linear-gradient(120deg,#eb670e,#2a3582);border-radius:24px;color:white;box-shadow:0 18px 48px rgba(235,103,14,.3);display:flex;flex-direction:row;align-items:center;justify-content:space-between;gap:32px;overflow:hidden}} .welcome-text{{flex:1;min-width:0;max-width:640px}} .welcome h1{{margin:0 0 8px;font-size:30px}} .welcome p{{margin:0;color:#e3e5f7}}
    .section-head{{display:flex;align-items:end;justify-content:space-between;margin:42px 0 18px}} .section-head h2{{margin:0}} .section-head span{{color:#9fa4d1;font-size:14px}} .grid{{display:grid;grid-template-columns:repeat(3,1fr);gap:18px}} .system-card{{background:rgba(42,53,130,.4);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);border:1px solid rgba(255,255,255,.14);border-radius:20px;padding:26px;min-height:245px;box-shadow:0 10px 30px rgba(0,0,0,.35);display:flex;flex-direction:column;transition:.3s;color:inherit;text-decoration:none}} .system-card[href]{{cursor:pointer}} .system-card[href]:hover{{transform:translateY(-2px);border-color:rgba(235,103,14,.55);box-shadow:0 16px 38px rgba(0,0,0,.4),0 0 34px rgba(235,103,14,.22)}} .system-card[href]:focus-visible{{outline:3px solid #f0b86e;outline-offset:3px}} .system-icon{{width:52px;height:52px;border-radius:15px;background:rgba(235,103,14,.16);color:#eb670e;display:grid;place-items:center;font-size:26px}} .system-card h2{{font-size:20px;margin:20px 0 8px;color:#ffffff}} .system-card p{{color:#9fa4d1;line-height:1.65;margin:0 0 20px}} .open{{color:#eb670e;font-weight:800;text-decoration:none;margin-top:auto}} .open span{{float:right}} .locked{{color:#6b70a0;margin-top:auto;font-weight:650}}
    .menu-section{{margin-top:52px}} .menu-section h2{{font-size:20px;margin:0 0 16px;color:#ffffff}}
    {SUPPORT_CONTACT_CSS}
    {MAINTENANCE_CARD_CSS}
    {SYSTEM_TAG_CSS}
    {CALENDAR_WIDGET_CSS}
    {WEATHER_WIDGET_CSS}
    {MEETING_STATUS_WIDGET_CSS}
    {WELCOME_WIDGETS_CSS}
    {NOTIFICATION_CENTER_CSS}
    {SCHEDULE_CSS}
    @media(max-width:800px){{.grid{{grid-template-columns:1fr}}main{{padding-top:30px}}.welcome{{flex-direction:column;align-items:stretch;gap:24px}}.welcome:not(.has-active-status)>.welcome-widgets{{width:100%;flex:none}}}}
    </style>{THEME_HEAD}{assistant_widget_head}</head><body class="portal-page" data-portal-today="{live["today"]}" data-portal-version="{live["version"]}"><header><div class="brand"><img src="/static/logo.png" alt="示範科技｜AI 工具間"></div><div class="account">{notification_center_html(str(user["id"]))}<div class="avatar">{avatar_content}</div><div class="account-identity"><strong>{display_name}</strong><small>{username}</small></div><a class="logout" href="/logout">登出</a></div></header><main><section class="welcome"><div class="welcome-text"><h1>您好，{display_name}</h1><p>選擇要前往的工作系統，或管理您的個人帳號設定。</p></div><div class="welcome-widgets">{meeting_status_widget_html}{weather_widget_html(memos_html=live["memos_html"])}{live["calendar_html"]}</div></section>{live["schedule_html"]}{live["calendar_data_html"]}<div class="section-head"><h2>我的應用系統</h2>{filter_menu_html(shown_card_tags)}</div><section class="grid" id="app-grid">{systems}{profile_card}{admin_card}</section><p class="app-filter-empty" id="app-filter-empty" hidden>這個分類目前沒有可用的系統。</p>{support_contact_section_html()}</main>{assistant_widget}{BFCACHE_BUSTER_SCRIPT}{SESSION_WATCH_SCRIPT}{NOTIFICATION_CENTER_SCRIPT}{meeting_status_widget_script}{APP_FILTER_SCRIPT}{PORTAL_CALENDAR_SCRIPT}{SCHEDULE_SCRIPT}{PORTAL_LIVE_SCRIPT}{LIVE_CLOCK_SCRIPT}{THEME_SCRIPT}{assistant_widget_script}<script src="/static/databg.js" defer></script></body></html>
    """


@router.get("/maintenance/{identifier}", response_class=HTMLResponse)
def maintenance_notice_page(request: Request, identifier: str):
    """使用者在首頁或 /portal 點到維護中的卡片會落到這裡——identifier
    可能是下游系統的 client_id，也可能是 OTHER_COMPANY_SYSTEMS 項目的
    "key"，兩種來源共用同一個說明頁，不需要使用者自己分得清楚差別。
    找不到對應名稱（例如網址被亂改）就直接導回首頁，不特別顯示 404，
    因為這不是一個需要被索引或分享的頁面。"""
    name = DOWNSTREAM_SYSTEM_LABELS.get(identifier)
    if name is None:
        item = next((i for i in OTHER_COMPANY_SYSTEMS if i["key"] == identifier), None)
        name = item["label"] if item else None
    if name is None:
        return RedirectResponse("/", status_code=303)
    back_url = "/portal" if user_from_session(request) else "/"
    return HTMLResponse(account_page("系統維護中", f"""
    <style>
    .maintenance-icon{{width:64px;height:64px;border-radius:18px;background:rgba(235,167,14,.14);color:#f0b86e;display:grid;place-items:center;font-size:30px;margin:0 auto 22px}}
    main{{text-align:center}}
    </style>
    <div class="maintenance-icon">{card_icon_html("maintenance")}</div>
    <h1>{html.escape(name)} 維護中</h1>
    <p class="muted">這個系統目前正在進行維護，暫時無法使用，請稍後再回來查看。造成不便，敬請見諒。</p>
    <a class="button" href="{back_url}">← 返回</a>
    """))
