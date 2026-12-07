"""安全相關：憑證不外洩、跨站寫入、請求大小、標頭、資料庫總覽的欄位遮罩。"""

import importlib.util
import json
import sys

from fastapi.testclient import TestClient

from backend.main import app

from .conftest import ROOT, SYSTEM_DIR, TEST_SCHEMA, db_one, link, ok_report, send_report


def test_link_token_never_appears_in_any_response_after_creation(alice, boss):
    account_id, token = link(alice)
    send_report(token, ok_report(five=85))
    for client, path in (
        (alice, "/api/accounts"), (alice, "/api/me"), (alice, "/api/preferences"),
        (boss, "/api/admin/accounts"), (boss, "/api/admin/audit"),
    ):
        assert token not in client.get(path).text, path
    rotated = alice.post(f"/api/accounts/{account_id}/rotate").json()
    assert token not in json.dumps(rotated)


def test_link_token_is_not_in_the_database_in_any_table(alice, admin_db):
    _, token = link(alice)
    send_report(token, ok_report(five=85))
    cur = admin_db.cursor()
    cur.execute(f"SET search_path = {TEST_SCHEMA}")
    for table in ("accounts", "snapshots", "alert_state", "preferences", "audit_log"):
        cur.execute(f"SELECT row_to_json(t)::text FROM {table} t")
        assert all(token not in row[0] for row in cur.fetchall()), table


def test_cross_site_writes_are_blocked(alice):
    response = alice.post("/api/accounts", json={"provider": "codex", "display_name": "x"}, headers={"Origin": "http://evil.example"})
    assert response.status_code == 403
    same_origin = alice.post("/api/accounts", json={"provider": "codex", "display_name": "x"}, headers={"Origin": "http://testserver"})
    assert same_origin.status_code == 201
    assert alice.delete("/api/accounts/00000000-0000-0000-0000-000000000000", headers={"Origin": "http://evil.example"}).status_code == 403


def test_oversized_body_is_rejected(alice):
    big = {"provider": "codex", "display_name": "x" * 20000}
    assert alice.post("/api/accounts", json=big).status_code == 413


def test_agent_endpoint_rejects_oversized_body():
    agent = TestClient(app)
    response = agent.post("/api/agent/report", content=b"{" + b" " * 20000 + b"}", headers={"Authorization": "Bearer tt_x", "Content-Type": "application/json"})
    assert response.status_code == 413


def test_security_headers_and_no_store(alice):
    response = alice.get("/api/accounts")
    csp = response.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "style-src 'self'" in csp and "unsafe-inline" not in csp and "frame-ancestors 'none'" in csp
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff" and response.headers["x-frame-options"] == "DENY"
    assert alice.get("/static/css/page.css").headers["cache-control"] == "no-cache"


def test_validation_errors_do_not_echo_the_request_body(alice):
    secret = "tt_SUPERSECRETVALUE"
    response = alice.post("/api/accounts", json={"provider": secret, "display_name": "x"})
    assert response.status_code == 422 and secret not in response.text


def test_the_page_only_loads_own_assets_and_has_no_inline_script(alice):
    html = alice.get("/").text
    assert "http://" not in html.replace("http://www.w3.org", "") and "https://" not in html
    assert "<script>" not in html and "onclick=" not in html


def test_db_overview_masks_exactly_the_link_token_hash_column(admin_db):
    """資料庫總覽依欄位名稱遮罩（db-overview-system/backend/masking.py）。用它真正的 classify() 檢查我們
    資料庫裡的每一個欄位：連結碼雜湊必須被遮罩，其他欄位（都是額度數字與帳號基本資料）不能被誤遮罩。"""
    spec = importlib.util.spec_from_file_location("db_overview_masking", ROOT / "db-overview-system" / "backend" / "masking.py")
    masking = importlib.util.module_from_spec(spec)
    sys.modules["db_overview_masking"] = masking  # dataclass 需要模組已登記
    spec.loader.exec_module(masking)

    cur = admin_db.cursor()
    cur.execute(
        "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = %s AND table_name <> 'schema_migrations'",
        (TEST_SCHEMA,),
    )
    masked = sorted(f"{table}.{column}" for table, column in cur.fetchall() if masking.classify("token_tracker", table, column).masked)
    assert masked == ["accounts.link_token_hash"]


def test_front_end_sources_never_use_unsafe_dom_or_inline_styles():
    """前端一律用 createElement／textContent；不能出現 innerHTML、eval、行內事件、setAttribute("style")，
    也不能載入外部資源（CSP 本來就會擋，這裡讓問題在寫程式時就被發現）。"""
    import re

    static = SYSTEM_DIR / "backend" / "static"
    for path in list(static.rglob("*.js")) + list(static.rglob("*.html")) + list(static.rglob("*.css")):
        text = path.read_text(encoding="utf-8")
        for pattern in (r"innerHTML", r"outerHTML", r"insertAdjacentHTML", r"\beval\(", r"document\.write", r"new Function", r"setAttribute\(\s*['\"]style", r"\son[a-z]+\s*=\s*['\"]"):
            assert not re.search(pattern, text), f"{path.name} 含不安全的寫法：{pattern}"
        assert not re.search(r"(?:src|href)=['\"]https?://|url\(\s*['\"]?https?://|@import", text), f"{path.name} 載入了外部資源"


def test_every_js_module_imported_by_the_page_exists():
    import re

    static = SYSTEM_DIR / "backend" / "static"
    for path in static.joinpath("js").glob("*.js"):
        for target in re.findall(r"from\s+['\"]\./([A-Za-z0-9_.-]+)['\"]", path.read_text(encoding="utf-8")):
            assert (static / "js" / target).exists(), f"{path.name} 匯入了不存在的 {target}"
    assert (static / "js" / "app.js").exists()


def test_copy_button_has_a_fallback_for_http_pages():
    """內網的系統常是 http://：瀏覽器只在 HTTPS／localhost 提供 navigator.clipboard，直接呼叫會失敗
    （使用者實際遇過「無法自動複製」）。複製按鈕必須走 clipboard.js 的三層做法，而且文字框要放在對話框裡面。"""
    js = SYSTEM_DIR / "backend" / "static" / "js"
    dialog = (js / "link-dialog.js").read_text(encoding="utf-8")
    clip = (js / "clipboard.js").read_text(encoding="utf-8")
    assert "navigator.clipboard" not in dialog and "copyText" in dialog, "連結對話框不能直接呼叫 navigator.clipboard"
    assert "isSecureContext" in clip and "execCommand(\"copy\")" in clip and "selectNodeContents" in clip
    assert 'closest("dialog")' in clip, "文字框要放在對話框裡面，否則對話框開著時選不到"


def test_link_dialog_forces_the_folder_choice_when_the_same_provider_is_already_linked():
    """使用者連續踩到「第二個帳號忘了帶 --dir」：已經連結過同一種帳號時，沒填資料夾（或明確勾選預設資料夾）之前不產生指令。"""
    js = SYSTEM_DIR / "backend" / "static" / "js"
    dialog = (js / "link-dialog.js").read_text(encoding="utf-8")
    accounts = (js / "views-accounts.js").read_text(encoding="utf-8")
    assert "ctx.lastAccounts = accounts.accounts" in accounts
    assert "needsFolder" in dialog and "const ready = () =>" in dialog and "--list" in dialog
    assert 'account.status === "pending" && others.length > 0' in dialog, "換連結碼（已綁定帳號）不能被擋住"
    assert "use-default-dir" in dialog


def test_every_dialog_has_a_close_button_in_the_top_right_corner():
    """對話框內容很長時，底部的按鈕要捲動才看得到（使用者反映）：右上角固定一個 ×，所有對話框共用，按它等於按 Esc。"""
    js = SYSTEM_DIR / "backend" / "static" / "js"
    dialogs = (js / "dialogs.js").read_text(encoding="utf-8")
    css = (SYSTEM_DIR / "backend" / "static" / "css" / "app.css").read_text(encoding="utf-8")
    assert "dialog-close" in dialogs and 'new Event("cancel"' in dialogs and "closeButton()" in dialogs
    assert ".dialog-close { position: absolute; top: 10px; right: 10px;" in css
    assert "關閉" not in (js / "history-view.js").read_text(encoding="utf-8").split("openHistory")[1].split("let data")[0]  # 歷史畫面不再有底部的關閉鈕
