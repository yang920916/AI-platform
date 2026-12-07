from backend.config import config
from backend.session_auth import SESSION_COOKIE_NAME, sign_data

from .conftest import ADMIN, USER, make_client


def test_health_needs_no_login(anonymous):
    assert anonymous.get("/livez").json() == {"status": "ok"}
    assert anonymous.get("/health").json() == {"status": "ok"}


def test_page_redirects_to_login_without_session(anonymous):
    response = anonymous.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_page_is_forbidden_without_mk_role():
    client = make_client("nobody", ["something:else"])
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 403
    assert "權限不足" in response.text


def test_page_loads_for_user_and_has_strict_script_policy():
    client = make_client("e0002", [USER])
    response = client.get("/")
    assert response.status_code == 200
    policy = response.headers["content-security-policy"]
    assert "script-src 'self'" in policy and "'unsafe-inline'" not in policy.split("style-src")[0]
    assert response.headers["x-frame-options"] == "DENY"


def test_help_page_needs_a_login_and_an_mk_role(anonymous):
    assert anonymous.get("/help", follow_redirects=False).headers["location"] == "/login"
    assert make_client("nobody", ["x:y"]).get("/help").status_code == 403
    for roles in ([USER], [ADMIN]):
        page = make_client("e0002", roles).get("/help")
        assert page.status_code == 200 and "使用說明" in page.text
        assert "script-src 'self'" in page.headers["content-security-policy"] and page.headers["cache-control"] == "no-store"


def _frontend_text() -> str:
    """index.html 與全部前端 JS 的文字（畫面上的按鈕文字散在各個 JS 裡）。"""
    from pathlib import Path

    static = Path(__file__).resolve().parents[1] / "backend" / "static"
    return (static / "index.html").read_text(encoding="utf-8") + "\n".join(p.read_text(encoding="utf-8") for p in sorted((static / "js").glob("*.js")))


def test_help_describes_the_real_behaviour():
    """說明書裡的承諾要跟程式一致（星星、提醒時間、角色、衝突選項…），改了行為就要一起改說明。"""
    from pathlib import Path

    text = (Path(__file__).resolve().parents[1] / "backend" / "static" / "help.html").read_text(encoding="utf-8")
    assert "5 顆星" in text and "截止日之前" in text  # changes/tasks.py EARLY_FINISH_STARS、ctx.today < due
    assert "8:30" in text and "週一到週五" in text  # config.reminder_time／reminder_days 的預設值
    assert "放棄我的修改，載入最新內容" in text and "用我的版本覆蓋" in text  # static/index.html 衝突視窗的按鈕文字
    assert "20 秒" in text and "8 小時" in text  # sync.js SYNC_INTERVAL_MS、config.session_hours
    ui = _frontend_text()
    for label in ("放棄我的修改，載入最新內容", "用我的版本覆蓋", "匯出 PPTX", "匯出目前列表為 PPTX", "＋ 新增任務", "＋ 新增行程", "＋ 新增專案", "只看需處理",
                  "儲存並繼續新增", "編輯專案", "新增人員配置", "資料備份與匯入", "寄測試通知給我", "預覽今天的提醒", "偏好設定", "每日提醒", "復原"):
        assert label in ui, f"說明書提到的按鈕「{label}」在畫面上找不到"
    for label in ("編輯專案", "資料備份與匯入", "寄測試通知給我", "預覽今天的提醒", "新增人員配置", "儲存並繼續新增"):
        assert label in text
    for page in ("工作台", "任務", "專案", "時間軸", "團隊", "成員與技能", "操作紀錄", "資料與提醒"):
        assert page in ui and page in text, page  # 導覽項目與說明書對得上


def test_api_requires_login_and_role(anonymous):
    assert anonymous.get("/api/state").status_code == 401
    assert make_client("nobody", ["x:y"]).get("/api/state").status_code == 403
    assert make_client("e0002", [USER]).get("/api/state").status_code == 200


def test_expired_or_tampered_cookie_is_rejected():
    client = make_client("e0002", [USER])
    cookie = client.cookies.get(SESSION_COOKIE_NAME)
    client.cookies.set(SESSION_COOKIE_NAME, cookie[:-3] + "AAA")
    assert client.get("/api/state").status_code == 401
    client.cookies.set(SESSION_COOKIE_NAME, sign_data({"username": "x", "roles": [ADMIN], "exp": 1}))
    assert client.get("/api/state").status_code == 401


def test_cookie_signed_with_another_secret_is_rejected():
    client = make_client("boss", [ADMIN])
    original = config.gateway_secret
    try:
        config.gateway_secret = "someone-elses-secret-" + "y" * 32
        forged = sign_data({"username": "boss", "roles": [ADMIN], "exp": 4102444800})
    finally:
        config.gateway_secret = original
    client.cookies.set(SESSION_COOKIE_NAME, forged)
    assert client.get("/api/state").status_code == 401


def test_cross_site_write_is_blocked(boss):
    response = boss.post("/api/changes", json={"ops": []}, headers={"Origin": "http://evil.example"})
    assert response.status_code == 403
    same_site = boss.post("/api/changes", json={"ops": []}, headers={"Origin": "http://testserver"})
    assert same_site.status_code == 200


def test_oversized_body_is_refused(boss):
    original = config.max_body_bytes
    config.max_body_bytes = 50
    try:
        response = boss.post("/api/changes", json={"ops": [], "padding": "x" * 200})
    finally:
        config.max_body_bytes = original
    assert response.status_code == 413


def test_login_redirects_to_iam_with_pkce(anonymous):
    response = anonymous.get("/login", follow_redirects=False)
    assert response.status_code == 303
    location = response.headers["location"]
    assert "/authorize?" in location and "client_id=mk-dashboard" in location
    assert "code_challenge_method=S256" in location


def test_iam_directory_is_admin_only(monkeypatch):
    from backend import routes_admin

    monkeypatch.setattr(routes_admin, "list_iam_users", lambda: [{"username": "e0001", "name": "王小明"}])
    assert make_client("e0002", [USER]).get("/api/admin/iam-users").status_code == 403
    response = make_client("boss", [ADMIN]).get("/api/admin/iam-users")
    assert response.status_code == 200 and response.json()["users"][0]["username"] == "e0001"


def test_account_menu_has_no_help_link_and_lists_the_two_account_links_in_order():
    from pathlib import Path

    static = Path(__file__).resolve().parents[1] / "backend" / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    shell = (static / "js" / "shell.js").read_text(encoding="utf-8")
    assert "/help" not in html and "/help" not in shell and "使用說明" not in shell  # 介面裡不放使用說明的入口
    menu = shell[shell.index("function openUserMenu"):shell.index("function openMoreMenu")]
    assert menu.index("返回工具間") < menu.index("登出")  # 「返回工具間」在上、「登出」在下，上下各一行
    assert "/portal" in menu and "/logout" in menu


def test_user_card_is_readable_in_every_theme():
    """登入者卡片的字色在兩個主題（奶油玫瑰粉／淡藍奶油黃）都要有自己的深淺配色，不能沿用同一個顏色。"""
    from pathlib import Path

    css_dir = Path(__file__).resolve().parents[1] / "backend" / "static" / "css"
    tokens = (css_dir / "tokens.css").read_text(encoding="utf-8")
    shell = (css_dir / "shell.css").read_text(encoding="utf-8")
    assert "color: var(--side-ink)" in shell.split(".user-card {", 1)[1].split("}", 1)[0]
    for theme in ("aurora", "tropical"):
        block = tokens.split(f'[data-theme="{theme}"] {{', 1)[1].split("}", 1)[0]
        for token in ("--side-bg", "--side-ink", "--side-muted", "--side-card", "--side-card-line"):
            assert token in block, f"{theme} 主題沒有設定 {token}（側欄與登入者卡片的底色與文字色）"


def test_acceptance_criteria_button_is_gone():
    from pathlib import Path

    static = Path(__file__).resolve().parents[1] / "backend" / "static"
    assert "驗收標準" not in (static / "index.html").read_text(encoding="utf-8")
    for script in (static / "js").glob("*.js"):
        assert "criteria" not in script.read_text(encoding="utf-8"), f"{script.name} 還在使用已移除的驗收標準按鈕"


def test_cancel_buttons_never_run_form_validation():
    """新增專案等視窗的「取消」「×」是表單裡的提交按鈕；沒有 formnovalidate，必填欄位空白時瀏覽器會擋住、視窗關不掉。"""
    import re
    from pathlib import Path

    html = (Path(__file__).resolve().parents[1] / "backend" / "static" / "index.html").read_text(encoding="utf-8")
    buttons = re.findall(r'<button\b[^>]*value="cancel"[^>]*>', html)
    assert len(buttons) >= 4
    for button in buttons:
        assert "formnovalidate" in button, f"取消按鈕會被必填檢查擋住：{button}"


def test_admin_pages_live_in_the_admin_group_and_are_admin_only():
    from pathlib import Path

    static = Path(__file__).resolve().parents[1] / "backend" / "static"
    shell = (static / "js" / "shell.js").read_text(encoding="utf-8")
    group = shell[shell.index("const NAV_ADMIN"):shell.index("];", shell.index("const NAV_ADMIN"))]
    assert group.index("成員與技能") < group.index("操作紀錄") < group.index("資料與提醒")
    assert "navAdminGroup" in shell and "isAdmin()" in shell  # 只有主管看得到「管理」群組
    for script, route in (("members.js", "admin/members"), ("audit.js", "admin/audit"), ("view-admin.js", "admin/data")):
        source = (static / "js" / script).read_text(encoding="utf-8")
        view = source[source.index(f"registerView('{route}'"):]
        assert "admin: true" in view[:200] or "admin:true" in view[:200], f"{route} 沒有標示為主管專用頁面"
    assert "view.admin && !isAdmin()" in (static / "js" / "router.js").read_text(encoding="utf-8")  # 一般成員直接輸入網址也進不去


def test_member_master_describes_the_real_behaviour():
    from pathlib import Path

    static = Path(__file__).resolve().parents[1] / "backend" / "static"
    help_text = (static / "help.html").read_text(encoding="utf-8")
    for phrase in ("成員主檔", "姓名、綽號、公司帳號（工號）與技能", "任務只能指派給有該技能的成員", "行政規劃、2D設計、3D設計、網頁設計、SEO企劃、行銷企劃、範例設計、示範設計、網站"):
        assert phrase in help_text, phrase
    members_js = (static / "js" / "members.js").read_text(encoding="utf-8")
    assert "有綽號用綽號，沒有就用姓名" in members_js



def test_every_script_and_stylesheet_in_the_page_exists_and_none_is_orphaned():
    """index.html 載入的檔案都存在；js／css 資料夾裡沒有沒人用的舊檔（改版後最容易留下的東西）。"""
    import re
    from pathlib import Path

    static = Path(__file__).resolve().parents[1] / "backend" / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    loaded = set(re.findall(r'(?:src|href)="/static/((?:js|css)/[^"]+)"', html))
    for name in loaded:
        assert (static / name).is_file(), f"index.html 載入了不存在的檔案 {name}"
    on_disk = {f"js/{p.name}" for p in (static / "js").glob("*.js")} | {f"css/{p.name}" for p in (static / "css").glob("*.css")}
    standalone = {"css/help.css", "css/page.css"}  # 說明頁與權限不足頁自己用
    assert on_disk - loaded - standalone == set(), f"沒有被載入的前端檔案：{sorted(on_disk - loaded - standalone)}"


def test_pages_are_registered_for_every_navigation_item():
    from pathlib import Path

    static = Path(__file__).resolve().parents[1] / "backend" / "static"
    text = "\n".join(p.read_text(encoding="utf-8") for p in (static / "js").glob("*.js"))
    for route in ("home", "tasks", "projects", "timeline", "team", "stars", "settings", "admin/members", "admin/audit", "admin/data"):
        assert f"registerView('{route}'" in text, f"導覽項目 {route} 沒有對應的頁面"
    for drawer in ("task", "new-task", "project", "new-project", "new-agenda", "agenda"):
        assert f"registerDrawer('{drawer}'" in text, f"抽屜 {drawer} 沒有登記"


def test_shortcuts_are_listed_for_both_mac_and_windows():
    """快捷鍵清單要同時有 Mac 與 Windows 兩種按鍵：快捷鍵說明視窗、偏好設定頁、說明頁都一樣。"""
    from pathlib import Path

    static = Path(__file__).resolve().parents[1] / "backend" / "static"
    shortcuts = (static / "js" / "shortcuts.js").read_text(encoding="utf-8")
    for token in ("mac:", "win:", "'⌘'", "'Ctrl'", "'⇧'", "'Shift'", "'return'", "'Enter'"):
        assert token in shortcuts, f"shortcuts.js 缺少 {token}（Mac 與 Windows 兩種寫法）"
    assert "shortcutTableHtml()" in (static / "js" / "view-settings.js").read_text(encoding="utf-8")  # 偏好設定頁也有兩版
    help_text = (static / "help.html").read_text(encoding="utf-8")
    for token in ("<th>Mac</th>", "<th>Windows</th>", "⌘", "Ctrl", "return", "Enter"):
        assert token in help_text, f"說明頁的快捷鍵表缺少 {token}"
    # 平台偵測只在 util.js 定義一次；按鈕上的小提示不能寫死 Ctrl（Mac 使用者看到會困惑）
    assert "const IS_MAC" in (static / "js" / "util.js").read_text(encoding="utf-8") and "const IS_MAC" not in shortcuts
    for script in ("task-drawer.js", "project-drawer.js"):
        source = (static / "js" / script).read_text(encoding="utf-8")
        assert "Ctrl ↵" not in source and "MOD_KEY" in source, f"{script} 的儲存提示要依平台顯示 ⌘ 或 Ctrl"


def test_reward_system_is_visible_in_the_ui():
    """星星獎勵不能只剩規則：統計、排行入口、任務上的 ★ 都要看得到（改版時曾被誤拿掉）。"""
    import re
    from pathlib import Path

    static = Path(__file__).resolve().parents[1] / "backend" / "static"
    js = {p.name: p.read_text(encoding="utf-8") for p in (static / "js").glob("*.js")}
    assert "id: 'stars'" in js["shell.js"] and "星星排行" in js["shell.js"]  # 側欄有獨立的「星星排行」入口
    assert "registerView('stars'" in js["view-stars.js"]
    assert "starChip(t)" in js["task-parts.js"] and "starChip(t)" in js["view-home.js"] and "starChip(t)" in js["task-drawer.js"]  # 任務列／看板／工作台／任務面板都有 ★
    assert "我的星星" in js["view-home.js"] and "全課星星" in js["view-home.js"]  # 工作台上的星星卡（對應舊版的「提前完成星星」統計卡）
    assert "提前完成星星" in js["task-drawer.js"] or "自動獲得" in js["task-drawer.js"]  # 面板上的規則說明
    # 前端顯示的點數要跟伺服器的規則一致
    from backend.changes.tasks import EARLY_FINISH_STARS

    assert int(re.search(r"const STAR_POINTS = (\d+)", js["model.js"]).group(1)) == EARLY_FINISH_STARS
    help_text = (static / "help.html").read_text(encoding="utf-8")
    assert "星星排行" in help_text and "★" in help_text


def test_reminder_page_does_not_expose_server_settings():
    """每日提醒的畫面不能把伺服器設定名稱（環境變數）丟給使用者看；失敗時才提示是誰沒收到。"""
    from pathlib import Path

    js = (Path(__file__).resolve().parents[1] / "backend" / "static" / "js")
    for path in js.glob("*.js"):
        text = path.read_text(encoding="utf-8")
        assert "MK_DASHBOARD_" not in text, f"{path.name} 把伺服器設定名稱顯示在畫面上"
    reminders = (js / "reminders.js").read_text(encoding="utf-8")
    assert "已關閉" not in reminders and "還沒有執行過" not in reminders  # 已暫停或還沒執行過，不需要特地告訴使用者
    assert "沒有送出" in reminders and "f.error" in reminders  # 失敗仍會顯示是誰、為什麼
