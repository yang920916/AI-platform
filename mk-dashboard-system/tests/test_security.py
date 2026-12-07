"""資安檢查：把「這個系統該守住的底線」寫成測試，之後不管新增多少功能，只要有人忘了加登入檢查、
放寬標頭、或在畫面裡塞了行內腳本，這裡就會立刻擋下來。"""

import re
from pathlib import Path

import psycopg2
from fastapi.testclient import TestClient

from backend.config import config
from backend.main import app
from backend.session_auth import SESSION_COOKIE_NAME

from .conftest import ADMIN, USER, make_client, op, project_data, task_data, uid

STATIC = Path(__file__).resolve().parents[1] / "backend" / "static"
WRITE = {"POST", "PUT", "PATCH", "DELETE"}


def api_routes() -> list[tuple[str, str]]:
    """從 OpenAPI 描述列出所有 /api/ 路由（include_router 之後 app.routes 不一定攤開，這個方式不受 FastAPI 版本影響）。"""
    methods = {"GET", "POST", "PUT", "PATCH", "DELETE"}
    return sorted(
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items() if path.startswith("/api/")
        for method in operations if method.upper() in methods
    )


def call(client, method, path, **kwargs):
    if method in WRITE and "json" not in kwargs and "content" not in kwargs:
        kwargs["json"] = {}
    return client.request(method, path, **kwargs)


# ---------------------------------------------------------------- 每一支 API 都要有人把關

def test_the_route_list_is_really_enumerated():
    routes = api_routes()
    assert len(routes) >= 10
    assert ("GET", "/api/state") in routes and ("POST", "/api/changes") in routes and ("GET", "/api/admin/audit") in routes


def test_every_api_route_needs_a_login(anonymous):
    for method, path in api_routes():
        response = call(anonymous, method, path)
        assert response.status_code == 401, f"{method} {path} 沒有登入也能呼叫（{response.status_code}）"


def test_every_api_route_needs_an_mk_role():
    outsider = make_client("nobody", ["meeting:user", "iam:super_admin"])  # 別的系統的角色、甚至中央平台管理者都不算
    for method, path in api_routes():
        response = call(outsider, method, path)
        assert response.status_code == 403, f"{method} {path} 沒有 MK_Dashboard 角色也能呼叫（{response.status_code}）"


def test_every_admin_route_rejects_plain_members():
    member = make_client("e0002", [USER])
    admin_routes = [(m, p) for m, p in api_routes() if p.startswith("/api/admin/")]
    assert len(admin_routes) >= 5
    for method, path in admin_routes:
        response = call(member, method, path)
        assert response.status_code == 403, f"{method} {path} 一般成員也能呼叫（{response.status_code}）"


def test_cross_site_writes_are_refused_on_every_write_route():
    admin = make_client("boss", [ADMIN])
    for method, path in api_routes():
        if method in WRITE:
            response = call(admin, method, path, headers={"Origin": "http://evil.example"})
            assert response.status_code == 403, f"{method} {path} 接受了跨網站的寫入（{response.status_code}）"


def test_writes_without_a_declared_size_are_refused(boss):
    chunked = boss.post("/api/changes", content=iter([b'{"ops": []}']))  # 沒有 Content-Length（分塊傳輸）
    assert chunked.status_code == 411
    assert boss.post("/api/changes", json={"ops": []}).status_code == 200


# ---------------------------------------------------------------- 標頭與快取

def test_security_headers_on_every_kind_of_response(boss, anonymous):
    for response in (boss.get("/"), boss.get("/api/state"), boss.get("/static/js/state.js"), anonymous.get("/login", follow_redirects=False)):
        headers = response.headers
        policy = headers["content-security-policy"]
        assert "default-src 'self'" in policy and "frame-ancestors 'none'" in policy and "base-uri 'none'" in policy
        script_src = re.search(r"script-src ([^;]+)", policy).group(1)
        assert script_src == "'self'"  # 腳本不允許行內、不允許外部網址
        assert headers["x-content-type-options"] == "nosniff" and headers["x-frame-options"] == "DENY"
        assert headers["referrer-policy"] == "same-origin" and "camera=()" in headers["permissions-policy"]
        assert headers["cross-origin-opener-policy"] == "same-origin" and headers["cross-origin-resource-policy"] == "same-origin"
        assert "strict-transport-security" not in headers  # 預設純 HTTP 內網：不加 HSTS


def test_hsts_only_when_served_over_https(boss, monkeypatch):
    monkeypatch.setattr(config, "secure_cookie", True)
    assert "max-age=31536000" in boss.get("/api/state").headers["strict-transport-security"]


def test_pages_and_data_are_never_cached_but_static_files_are_revalidated(boss, anonymous):
    for path in ("/", "/api/state", "/api/revision"):
        assert boss.get(path).headers["cache-control"] == "no-store", path
    assert anonymous.get("/login", follow_redirects=False).headers["cache-control"] == "no-store"
    assert boss.get("/static/js/state.js").headers["cache-control"] == "no-cache"


# ---------------------------------------------------------------- 前端不能有行內腳本與外部資源

def test_the_page_has_no_inline_scripts_or_external_resources():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert not re.findall(r"<script(?![^>]*\bsrc=)[^>]*>", html), "頁面裡有行內 <script>"
    for url in re.findall(r'(?:src|href)="([^"]+)"', html):
        assert url.startswith(("/static/", "data:image/", "#")) or url in ("/portal", "/logout", "/help"), f"頁面載入了不是自己的資源：{url}"  # # 開頭是頁內的導覽連結
    assert not re.search(r"javascript:", html, re.I)
    assert not re.findall(r"\son[a-z]+\s*=", html), "頁面標記裡有行內事件處理（CSP 會擋掉，要改用 addEventListener）"


def test_scripts_never_build_inline_event_handlers():
    for path in sorted((STATIC / "js").glob("*.js")):
        source = path.read_text(encoding="utf-8")
        assert not re.search(r"""\son(click|change|input|submit|load|error|mouse\w+|key\w+)\s*=\s*["'`]""", source), f"{path.name} 在 HTML 字串裡寫了行內事件處理"
        assert "eval(" not in source and "new Function(" not in source and "document.write(" not in source, path.name


def test_vendor_libraries_are_local_and_pinned():
    assert (STATIC / "vendor" / "pptxgen.bundle.js").exists() and (STATIC / "vendor" / "pptxgenjs.LICENSE").exists()
    assert "3.12.0" in (STATIC / "vendor" / "README.txt").read_text(encoding="utf-8")


# ---------------------------------------------------------------- 輸入與錯誤不能變成攻擊面

def test_sql_injection_strings_are_stored_as_plain_text(boss, admin_db):
    nasty = ["'; DROP TABLE mk_dashboard_test.tasks; --", "' OR '1'='1", 'Robert"); DELETE FROM mk_dashboard_test.people; --', "\\'; SELECT pg_sleep(5); --"]
    ops = [op("role", "create", name="2D設計")]
    for text in nasty:
        project = f"專案 {text}"[:120]
        ops += [op("project", "upsert", id=uid(), data=project_data(project, description=text)),
                op("task", "upsert", id=uid(), data=task_data(project=project, title=text[:200], focus=text))]
    assert boss.post("/api/changes", json={"ops": ops}).status_code == 200
    state = boss.get("/api/state").json()
    assert {t["title"] for t in state["tasks"]} == {text[:200] for text in nasty}
    cur = admin_db.cursor()
    cur.execute("SELECT count(*) FROM mk_dashboard_test.tasks")
    assert cur.fetchone() == (len(nasty),)  # 資料表還在，筆數正確
    for text in nasty:  # 操作紀錄的搜尋與篩選欄位也一樣
        response = boss.get("/api/admin/audit", params={"q": text, "project": text, "actor": text})
        assert response.status_code == 200


def test_error_responses_do_not_leak_internals(boss, monkeypatch):
    bodies = [
        boss.post("/api/changes", json={"ops": "x"}).text,
        boss.post("/api/changes", json={"ops": [{"entity": "task", "op": "upsert", "id": "nope", "data": {}}]}).text,
        boss.post("/api/admin/import", json={"data": {"format": "marketing-dashboard", "version": 18, "projects": [{"name": None}]}, "dryRun": True}).text,
        boss.get("/api/admin/audit", params={"limit": "abc"}).text,
    ]
    from backend import database

    def broken(*args, **kwargs):
        raise psycopg2.OperationalError('connection to server at "10.0.0.5" failed: password authentication failed for user "mk_dashboard_svc"')

    monkeypatch.setattr(database, "get_pool", broken)
    failed = make_client("boss", [ADMIN])
    failed.close()
    failed = TestClient(app, raise_server_exceptions=False)  # 要看到使用者實際會收到的 500 回應，不是測試框架重新丟出的例外
    failed.cookies.set(SESSION_COOKIE_NAME, make_client("boss", [ADMIN]).cookies.get(SESSION_COOKIE_NAME))
    failed_response = failed.get("/api/state")
    assert failed_response.status_code == 500
    bodies.append(failed_response.text)
    for body in bodies:
        for secret in ("Traceback", "psycopg2", "mk_dashboard", "10.0.0.5", "password", "File \"", "SELECT ", "INSERT "):
            assert secret not in body, f"錯誤回應洩漏了內部資訊：{secret}"


def test_session_cookie_is_httponly_and_samesite(fake_iam):
    from urllib.parse import parse_qs, urlparse

    fake_iam.userinfo = {"sub": "u1", "preferred_username": "e0002", "name": "阿花", "roles": [USER]}
    client = TestClient(app, follow_redirects=False)

    state = parse_qs(urlparse(client.get("/login").headers["location"]).query)["state"][0]
    response = client.get("/auth/callback", params={"code": "abc", "state": state})
    cookie = next(h for h in response.headers.get_list("set-cookie") if h.startswith(SESSION_COOKIE_NAME))
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Path=/" in cookie and "Max-Age=28800" in cookie
    assert "Secure" not in cookie  # 預設純 HTTP 內網；SECURE_COOKIE=true 時才加


def test_secure_flag_is_added_when_configured(fake_iam, monkeypatch):
    from urllib.parse import parse_qs, urlparse

    monkeypatch.setattr(config, "secure_cookie", True)
    fake_iam.userinfo = {"sub": "u1", "preferred_username": "e0002", "name": "阿花", "roles": [USER]}
    client = TestClient(app, base_url="https://testserver", follow_redirects=False)  # Secure cookie 只會在 HTTPS 送回
    state = parse_qs(urlparse(client.get("/login").headers["location"]).query)["state"][0]
    cookie = next(h for h in client.get("/auth/callback", params={"code": "abc", "state": state}).headers.get_list("set-cookie") if h.startswith(SESSION_COOKIE_NAME))
    assert "Secure" in cookie


def test_the_app_account_has_only_the_privileges_it_needs(admin_db):
    cur = admin_db.cursor()
    cur.execute("SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication FROM pg_roles WHERE rolname = 'mk_dashboard_test_svc'")
    assert cur.fetchone() == (False, False, False, False)
    cur.execute("SELECT has_schema_privilege('mk_dashboard_test_svc', 'mk_dashboard_test', 'CREATE'), has_schema_privilege('mk_dashboard_test_svc', 'mk_dashboard_test', 'USAGE')")
    assert cur.fetchone() == (False, True)  # 不能建立／修改結構，只能使用
    cur.execute("SELECT has_table_privilege('mk_dashboard_test_svc', 'mk_dashboard_test.schema_migrations', 'SELECT')")
    assert cur.fetchone() == (False,)
    cur.execute("SELECT has_schema_privilege('mk_dashboard_test_svc', 'public', 'CREATE')")
    assert cur.fetchone() == (False,)
