"""權限：TODO:user 只能看、不能動；TODO:admin（管理部）才能新增與修改。

每支寫入 API 都由 OpenAPI 之外的「真實路由清單」自動驗證，之後新增的寫入路由如果忘了擋權限，
這裡會直接失敗。
"""

import re

import pytest

from backend.main import app
from tests.conftest import make_client, new_card

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# 個人偏好（自己的畫面背景）：只影響本人，TODO:user 也可以設定，所以不在「只有管理部能寫」的規則內。
# 這份清單是刻意的白名單：新增的寫入 API 預設仍然要 TODO:admin。
PERSONAL_ROUTES = {
    ("PUT", "/api/preferences/background"),
    ("POST", "/api/preferences/background/image"),
    ("DELETE", "/api/preferences/background/image"),
    # 把「自己的」通知標成已讀：只動本人的通知，不改看板資料。
    ("POST", "/api/notifications/read"),
}
# 這幾條是登入／登出流程本身，沒有也不需要角色。
PUBLIC_PATHS = {"/login", "/auth/callback", "/portal", "/logout", "/logged-out", "/livez", "/health", "/"}


def api_routes():
    """從 OpenAPI 描述列出所有 /api/ 路由（include_router 之後 app.routes 不一定攤開，這個方式不受 FastAPI 版本影響）。"""
    return [
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        if path.startswith("/api/")
        for method in operations
    ]


def concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "1", path)


def test_there_are_write_routes_to_check():
    writes = [(m, p) for m, p in api_routes() if m in WRITE_METHODS]
    assert len(writes) >= 20  # 防止清單意外變空而「全部通過」
    assert ("PATCH", "/api/cards/{card_id}") in writes and ("POST", "/api/sync/run") in writes


@pytest.mark.parametrize("who", ["anonymous", "nobody", "other_system"])
def test_nobody_without_a_todo_role_can_call_any_api(who, anonymous):
    client = {
        "anonymous": anonymous,
        "nobody": make_client("nobody", []),
        "other_system": make_client("mk", ["MK_Dashboard:admin", "request:admin"]),
    }[who]
    expected = 401 if who == "anonymous" else 403
    for method, path in api_routes():
        response = client.request(method, concrete(path), json={} if method != "GET" else None)
        assert response.status_code == expected, f"{method} {path} → {response.status_code}"


def test_user_role_can_read_but_every_write_is_refused(viewer, boss):
    card = new_card(boss, "唯讀測試")
    for method, route_path in api_routes():
        path = concrete(route_path)
        if method == "GET" and "{" in route_path:
            continue
        response = viewer.request(method, path, json={} if method != "GET" else None)
        if (method, route_path) in PERSONAL_ROUTES:
            assert response.status_code not in (401, 403), f"{method} {route_path} 是個人偏好，TODO:user 應該可以用"
        elif method == "GET" and route_path == "/api/preferences/background/image":
            assert response.status_code == 404, "還沒上傳圖片時是 404"
        elif method in WRITE_METHODS:
            assert response.status_code == 403, f"{method} {route_path} 讓 TODO:user 通過了（{response.status_code}）"
        elif route_path in ("/api/directory", "/api/sync/status", "/api/sync/calendar/status") or route_path.startswith(("/api/history", "/api/reports", "/api/learning", "/api/systems")):
            assert response.status_code == 403, f"GET {route_path} 是管理部專用"
        else:
            assert response.status_code == 200, f"GET {route_path} → {response.status_code}"
    assert viewer.get(f"/api/cards/{card['id']}").status_code == 200


def test_user_writes_do_not_change_anything(viewer, boss, admin_db):
    card = new_card(boss, "原本的標題")
    before = boss.get("/api/board").json()
    assert viewer.patch(f"/api/cards/{card['id']}", json={"title": "被改了"}).status_code == 403
    assert viewer.post("/api/cards", json={"listId": before["lists"][0]["id"], "title": "偷加"}).status_code == 403
    assert viewer.delete(f"/api/cards/{card['id']}").status_code == 403
    assert boss.get("/api/board").json() == before


def test_me_reports_role_and_edit_ability(boss, viewer):
    assert boss.get("/api/me").json()["role"] == "admin" and boss.get("/api/me").json()["canEdit"] is True
    me = viewer.get("/api/me").json()
    assert me["role"] == "user" and me["canEdit"] is False and me["username"] == "viewer"


def test_admin_role_also_counts_as_access(boss):
    assert boss.get("/api/board").status_code == 200


def test_page_requires_login_and_role(anonymous, viewer):
    redirect = anonymous.get("/", follow_redirects=False)
    assert redirect.status_code == 303 and redirect.headers["location"] == "/login"
    nobody = make_client("nobody", ["request:user"])
    denied = nobody.get("/")
    assert denied.status_code == 403 and "權限不足" in denied.text
    assert viewer.get("/").status_code == 200


def test_deep_link_survives_login_redirect(anonymous):
    redirect = anonymous.get("/?card=12", follow_redirects=False)
    assert redirect.headers["location"] == "/login?next=%2F%3Fcard%3D12"


def test_login_next_only_accepts_local_paths(anonymous):
    for bad in ("https://evil.example/", "//evil.example", "/\\evil", "/admin"):
        response = anonymous.get("/login", params={"next": bad}, follow_redirects=False)
        cookie = response.headers["set-cookie"]
        from backend.session_auth import verify_data

        payload = verify_data(cookie.split("todo_oauth_state=")[1].split(";")[0].strip('"'))
        assert payload["next"] == "/", bad


def test_forged_or_expired_session_is_rejected(anonymous):
    anonymous.cookies.set("todo_session", "not-a-valid.cookie")
    assert anonymous.get("/api/board").status_code == 401
    import time
    from backend.session_auth import sign_data

    anonymous.cookies.set("todo_session", sign_data({"username": "x", "roles": ["TODO:admin"], "exp": int(time.time()) - 5}))
    assert anonymous.get("/api/board").status_code == 401


# ── 主題：跟著使用者在中央平台選的深色／淺色 ──────────────────────────────

def test_me_carries_the_users_theme_from_central_iam(viewer, fake_iam):
    fake_iam.themes = {"sub-viewer": "light"}
    assert viewer.get("/api/me").json()["theme"] == "light"
    viewer.get("/api/me")
    assert fake_iam.theme_calls == 1, "一分鐘內不重複打中央 IAM"


def test_theme_is_null_when_the_user_never_chose_or_iam_is_down(viewer, boss, fake_iam):
    fake_iam.themes = {"sub-viewer": None}
    assert viewer.get("/api/me").json()["theme"] is None
    fake_iam.fail = True
    response = boss.get("/api/me")
    assert response.status_code == 200 and response.json()["theme"] is None, "中央 IAM 出問題不能影響看板，只是用瀏覽器本機設定"


def test_unknown_theme_values_are_ignored(viewer, fake_iam):
    fake_iam.themes = {"sub-viewer": "<script>alert(1)</script>"}
    assert viewer.get("/api/me").json()["theme"] is None
