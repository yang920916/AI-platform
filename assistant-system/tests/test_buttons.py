"""V1-S6-09／10／14／15：按鈕目錄、綁定、回答下面的按鈕、點擊統計。
規則用純函式測；目錄、路由、回答流程、歷史重載用真的 Postgres 與真的路由（只有 IAM／RAG／Gateway 的網路是假的）。"""

import json
import time

import pytest
from conftest import TEST_SCHEMA, session_cookie
from fastapi.testclient import TestClient

from backend import button_store, buttons
from backend.main import app
from backend.session_auth import SESSION_COOKIE_NAME, sign_data

ADMIN = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
AMY = "11111111-1111-1111-1111-111111111111"


def _client(sub=AMY, roles=("assistant:user",)) -> TestClient:
    client = TestClient(app, follow_redirects=False)
    client.cookies.set(SESSION_COOKIE_NAME, sign_data({
        "subject_id": sub, "username": "x", "displayName": "測試", "roles": list(roles), "exp": int(time.time()) + 600}))
    return client


def _admin() -> TestClient:
    return _client(ADMIN, ("assistant:admin",))


def _put(client, button_id="meeting", name="前往會議系統", url="/meeting", role="", enabled=True):
    return client.put(f"/api/admin/buttons/{button_id}", json={"name": name, "url": url, "required_role": role, "enabled": enabled})


def _bind(client, button_id="meeting", key="出差規定", system="rag-system", ref=""):
    return client.post(f"/api/admin/buttons/{button_id}/bindings", json={"system": system, "collection_key": key, "external_ref": ref})


def _events(response) -> list[dict]:
    return [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]


def _rows(db, sql, *args):
    cur = db.cursor()
    cur.execute(sql.replace("{s}", TEST_SCHEMA), args)
    return cur.fetchall()


# ───────────── 輸入檢查（純函式）─────────────

@pytest.mark.parametrize("url", ["/portal", "/meeting?x=1#top", "http://ai.corp.example:8450/", "https://example.com/a/b", "HTTP://EXAMPLE.COM"])
def test_urls_may_be_site_paths_or_http_links(url):
    assert buttons.clean_url(url) == url


@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,<script>1</script>", "vbscript:x", "ftp://example.com/a", "file:///etc/passwd",
    "//evil.example.com/x", "/\\evil.example.com", "http://", "https://", "meeting", "portal/x", "", "  ", "/a b", "/a\nb", "/" + "x" * 500, None,
])
def test_dangerous_or_malformed_urls_are_refused(url):
    with pytest.raises(buttons.ButtonError):
        buttons.clean_url(url)


def test_ids_names_roles_and_bindings_are_checked():
    assert buttons.clean_id(" Meeting-2 ") == "meeting-2"
    for bad in ("", "a", "-bad", "has space", "底線", "a" * 41, "up_per", None):
        with pytest.raises(buttons.ButtonError):
            buttons.clean_id(bad)
    assert buttons.clean_name("  前往   會議系統 ") == "前往 會議系統"
    for bad in ("", "   ", "名" * 31, None):
        with pytest.raises(buttons.ButtonError):
            buttons.clean_name(bad)
    assert buttons.clean_role("") == "" and buttons.clean_role(" meeting:user ") == "meeting:user"
    for bad in ("two words", "r" * 101):
        with pytest.raises(buttons.ButtonError):
            buttons.clean_role(bad)
    assert buttons.clean_binding(" rag-system ", "  出差   規定 ", " doc-1 ") == ("rag-system", "出差 規定", "doc-1")
    for args in (("", "", ""), ("s", "k" * 201, ""), ("s" * 101, "k", ""), ("s", "k", "r" * 201)):
        with pytest.raises(buttons.ButtonError):
            buttons.clean_binding(*args)


# ───────────── 哪些按鈕出現（純函式）─────────────

def _button(i, **over):
    return {"id": i, "name": f"按鈕 {i}", "url": f"/{i}", "required_role": "", "enabled": True, **over}


def _bind_row(button_id, key="出差規定", system="rag-system", ref="", i=0):
    return {"id": i, "button_id": button_id, "system": system, "collection_key": key, "external_ref": ref}


SOURCES = [
    {"n": 1, "collection_key": "出差規定", "system": "rag-system", "external_ref": "doc-a"},
    {"n": 2, "collection_key": "請假規定", "system": "rag-system", "external_ref": "doc-b"},
]


def test_a_button_bound_to_a_cited_collection_appears():
    shown = buttons.pick(SOURCES, "出差報帳要附發票 [1]。", [_button("a")], [_bind_row("a")], [])
    assert shown == [{"id": "a", "name": "按鈕 a", "url": "/a"}]


def test_only_cited_sources_count_but_when_nothing_is_cited_every_source_counts():
    catalog, bindings = [_button("travel"), _button("leave")], [_bind_row("travel"), _bind_row("leave", key="請假規定")]
    assert [b["id"] for b in buttons.pick(SOURCES, "引用了 [2]", catalog, bindings, [])] == ["leave"]
    assert [b["id"] for b in buttons.pick(SOURCES, "沒有標引用", catalog, bindings, [])] == ["travel", "leave"]
    assert [b["id"] for b in buttons.pick(SOURCES, "引用了不存在的 [9]", catalog, bindings, [])] == ["travel", "leave"], "標的引用都對不上時，就當作沒標"


def test_a_document_binding_beats_a_collection_binding_and_only_matches_that_document():
    catalog = [_button("whole"), _button("doc")]
    bindings = [_bind_row("whole", i=1), _bind_row("doc", ref="doc-a", i=2)]
    assert [b["id"] for b in buttons.pick(SOURCES, "[1]", catalog, bindings, [])] == ["doc", "whole"], "文件上綁的優先"
    other_doc = [{"n": 1, "collection_key": "出差規定", "system": "rag-system", "external_ref": "doc-z"}]
    assert [b["id"] for b in buttons.pick(other_doc, "[1]", catalog, bindings, [])] == ["whole"]


def test_at_most_three_buttons_and_no_duplicates():
    catalog = [_button(f"b{i}") for i in range(5)]
    bindings = [_bind_row(f"b{i}", i=i) for i in range(5)] + [_bind_row("b0", key="請假規定", i=9)]
    shown = buttons.pick(SOURCES, "[1][2]", catalog, bindings, [])
    assert [b["id"] for b in shown] == ["b0", "b1", "b2"]
    assert len(buttons.pick(SOURCES, "[1]", catalog, bindings, [], limit=1)) == 1


def test_people_without_the_required_role_never_see_the_button_and_disabled_buttons_are_hidden():
    catalog = [_button("open"), _button("meeting", required_role="meeting:user"), _button("off", enabled=False)]
    bindings = [_bind_row("open"), _bind_row("meeting"), _bind_row("off")]
    assert [b["id"] for b in buttons.pick(SOURCES, "[1]", catalog, bindings, ["assistant:user"])] == ["open"]
    assert [b["id"] for b in buttons.pick(SOURCES, "[1]", catalog, bindings, ["assistant:user", "meeting:user"])] == ["open", "meeting"]
    assert [b["id"] for b in buttons.pick(SOURCES, "[1]", catalog, bindings, None)] == ["open"]


def test_a_binding_to_a_button_that_does_not_exist_shows_nothing_and_breaks_nothing():
    assert buttons.pick(SOURCES, "[1]", [_button("real")], [_bind_row("ghost"), _bind_row("real")], []) == [{"id": "real", "name": "按鈕 real", "url": "/real"}]
    assert buttons.pick(SOURCES, "[1]", [], [_bind_row("ghost")], []) == []


def test_nothing_matches_when_the_collection_differs_or_the_system_differs():
    assert buttons.pick(SOURCES, "[1]", [_button("a")], [_bind_row("a", key="別的知識庫")], []) == []
    assert buttons.pick(SOURCES, "[1]", [_button("a")], [_bind_row("a", system="meeting")], []) == [], "同名知識庫在不同系統是不同的"
    old = [{"n": 1, "collection_key": "出差規定"}]  # 舊的歷史紀錄沒有記系統與文件編號：只比知識庫名稱
    assert [b["id"] for b in buttons.pick(old, "[1]", [_button("a")], [_bind_row("a")], [])] == ["a"]
    assert buttons.pick(old, "[1]", [_button("a")], [_bind_row("a", ref="doc-a")], []) == []
    assert buttons.pick([], "[1]", [_button("a")], [_bind_row("a")], []) == [] and buttons.pick(SOURCES, "", [_button("a")], [], []) == []


# ───────────── 管理頁的目錄（真的路由）─────────────

def test_only_admins_can_manage_the_catalog(clean_history_tables, fake_network):
    anonymous = TestClient(app, follow_redirects=False)
    for method, path, body in (("get", "/api/admin/buttons", None), ("put", "/api/admin/buttons/x1", {"name": "a", "url": "/a"}),
                               ("delete", "/api/admin/buttons/x1", None), ("post", "/api/admin/buttons/x1/bindings", {"collection_key": "k"}),
                               ("delete", "/api/admin/bindings/1", None)):
        kwargs = {"json": body} if body is not None else {}
        assert getattr(anonymous, method)(path, **kwargs).status_code == 401
        assert getattr(_client(), method)(path, **kwargs).status_code == 403
    assert _admin().get("/api/admin/buttons").status_code == 200


def test_create_edit_disable_and_delete_a_button(clean_history_tables, fake_network):
    admin = _admin()
    assert _put(admin).json() == {"id": "meeting", "created": True}
    assert _put(admin, name="會議系統", url="https://ai.example.com/meeting", role="meeting:user", enabled=False).json()["created"] is False
    view = admin.get("/api/admin/buttons").json()
    assert [(b["id"], b["name"], b["url"], b["required_role"], b["enabled"]) for b in view["buttons"]] == [
        ("meeting", "會議系統", "https://ai.example.com/meeting", "meeting:user", False)]
    assert admin.delete("/api/admin/buttons/meeting").json() == {"deleted": True}
    assert admin.delete("/api/admin/buttons/meeting").status_code == 404
    assert admin.get("/api/admin/buttons").json()["buttons"] == []


@pytest.mark.parametrize("payload", [
    {"name": "x", "url": "javascript:alert(1)"}, {"name": "x", "url": "//evil.com"}, {"name": "x", "url": "meeting"}, {"name": "", "url": "/a"},
    {"name": "x" * 31, "url": "/a"}, {"name": "x", "url": "/a", "required_role": "two words"}, {"name": "x", "url": "/a", "extra": 1}, {"url": "/a"},
])
def test_bad_buttons_are_refused_with_a_reason_and_nothing_is_saved(clean_history_tables, fake_network, payload):
    response = _admin().put("/api/admin/buttons/ok-id", json=payload)
    assert response.status_code == 422
    assert _admin().get("/api/admin/buttons").json()["buttons"] == []


def test_bad_ids_in_the_path_are_refused(clean_history_tables, fake_network):
    for bad in ("Up", "a", "x_y", "-x"):
        assert _put(_admin(), button_id=bad).status_code == 422
    assert _admin().get("/api/admin/buttons").json()["buttons"] == []


def test_the_catalog_and_the_bindings_have_limits(clean_history_tables, fake_network):
    admin = _admin()
    for i in range(buttons.MAX_CATALOG_BUTTONS):
        assert _put(admin, button_id=f"btn-{i:02d}").status_code == 200
    over = _put(admin, button_id="one-too-many")
    assert over.status_code == 422 and str(buttons.MAX_CATALOG_BUTTONS) in over.json()["detail"]
    assert _put(admin, button_id="btn-00", name="改名也可以").status_code == 200, "已經有的可以修改，只是不能再新增"


def test_bindings_can_be_added_once_listed_and_removed(clean_history_tables, fake_network):
    admin = _admin()
    _put(admin)
    assert _bind(admin).json() == {"created": True} and _bind(admin).json() == {"created": False}, "重複綁同一個不會多一筆"
    assert _bind(admin, ref="doc-a").json() == {"created": True}
    view = admin.get("/api/admin/buttons").json()
    bindings = view["buttons"][0]["bindings"]
    assert [(b["system"], b["collection_key"], b["external_ref"]) for b in bindings] == [("rag-system", "出差規定", ""), ("rag-system", "出差規定", "doc-a")]
    assert admin.delete(f"/api/admin/bindings/{bindings[0]['id']}").status_code == 200
    assert admin.delete(f"/api/admin/bindings/{bindings[0]['id']}").status_code == 404
    assert len(admin.get("/api/admin/buttons").json()["buttons"][0]["bindings"]) == 1


def test_binding_a_missing_button_or_bad_input_is_refused(clean_history_tables, fake_network):
    admin = _admin()
    assert _bind(admin, button_id="ghost").status_code == 422
    _put(admin)
    for payload in ({"collection_key": ""}, {"collection_key": "k" * 221}, {"collection_key": "k", "extra": 1}, {}):
        assert admin.post("/api/admin/buttons/meeting/bindings", json=payload).status_code == 422
    assert admin.get("/api/admin/buttons").json()["buttons"][0]["bindings"] == []


def test_the_admin_view_lists_the_collections_to_bind_and_survives_rag_being_down(clean_history_tables, fake_network):
    admin = _admin()
    assert admin.get("/api/admin/buttons").json()["collections"] == [{
        "collection_key": "出差規定", "system": "rag-system", "folder_path": ["管理部", "規章"], "collection_id": "c-1", "origin_ref": "",
        "write_mode": "native", "document_count": 12, "label": "RAG 自建｜出差規定（管理部 / 規章，12 份）",
    }]
    fake_network.collections_status = 500
    assert admin.get("/api/admin/buttons").json()["collections"] == []


def test_deleting_a_button_leaves_its_bindings_flagged_and_recreating_it_restores_them(clean_history_tables, fake_network):
    admin = _admin()
    _put(admin)
    _bind(admin)
    admin.delete("/api/admin/buttons/meeting")
    view = admin.get("/api/admin/buttons").json()
    assert view["buttons"] == [] and [(b["button_id"], b["collection_key"]) for b in view["orphan_bindings"]] == [("meeting", "出差規定")]
    _put(admin)
    view = admin.get("/api/admin/buttons").json()
    assert view["orphan_bindings"] == [] and len(view["buttons"][0]["bindings"]) == 1


# ───────────── 回答下面的按鈕（真的回答流程）─────────────

def _ask(client, question="出差報帳要附什麼？"):
    response = client.post("/api/chat", json={"question": question})
    assert response.status_code == 200, response.text
    return _events(response)


def test_a_cited_bound_button_appears_in_the_answer_and_nothing_else_changes(clean_history_tables, fake_network):
    admin = _admin()
    _put(admin)
    _bind(admin)
    events = _ask(_client())
    actions = [e for e in events if e["type"] == "actions"]
    assert actions == [{"type": "actions", "items": [{"id": "meeting", "name": "前往會議系統", "url": "/meeting"}]}]
    assert events.index(actions[0]) == len(events) - 2 and events[-1]["type"] == "done", "按鈕在回答結束、done 之前送出"
    citation = next(e for e in events if e["type"] == "citations")["items"][0]
    assert citation["system"] == "rag-system" and citation["external_ref"] == "r1", "出處帶著系統與文件編號，之後才對得到綁定"


def test_no_buttons_when_nothing_is_bound_or_the_catalog_is_empty(clean_history_tables, fake_network):
    assert [e for e in _ask(_client()) if e["type"] == "actions"] == []
    _put(_admin())
    assert [e for e in _ask(_client()) if e["type"] == "actions"] == []


def test_a_document_level_binding_matches_only_that_document(clean_history_tables, fake_network):
    admin = _admin()
    _put(admin)
    _bind(admin, ref="r1")
    assert [e for e in _ask(_client()) if e["type"] == "actions"]
    admin.delete(f"/api/admin/bindings/{admin.get('/api/admin/buttons').json()['buttons'][0]['bindings'][0]['id']}")
    _bind(admin, ref="some-other-doc")
    assert [e for e in _ask(_client()) if e["type"] == "actions"] == []


def test_people_without_the_required_role_do_not_get_the_button(clean_history_tables, fake_network):
    admin = _admin()
    _put(admin, role="meeting:user")
    _bind(admin)
    assert [e for e in _ask(_client()) if e["type"] == "actions"] == []
    allowed = _client(roles=("assistant:user", "meeting:user"))
    assert [e for e in _ask(allowed) if e["type"] == "actions"]


def test_a_disabled_or_unknown_button_shows_nothing_and_the_answer_still_completes(clean_history_tables, fake_network):
    admin = _admin()
    _put(admin, enabled=False)
    _bind(admin)
    events = _ask(_client())
    assert [e for e in events if e["type"] == "actions"] == [] and events[-1]["type"] == "done"
    admin.put("/api/admin/buttons/meeting", json={"name": "x", "url": "/x", "enabled": True})
    admin.delete("/api/admin/buttons/meeting")  # 綁定留著、按鈕沒了
    events = _ask(_client())
    assert [e for e in events if e["type"] == "actions"] == [] and events[-1]["type"] == "done"


def test_no_buttons_when_the_answer_is_not_based_on_company_data(clean_history_tables, fake_network):
    admin = _admin()
    _put(admin)
    _bind(admin)
    fake_network.rag_json = {"state": "no_answer", "matches": [], "top_score": 0.1, "collections_searched": 2}
    assert [e for e in _ask(_client()) if e["type"] == "actions"] == []


def test_a_broken_catalog_never_breaks_the_answer(clean_history_tables, fake_network, monkeypatch):
    _put(_admin())
    _bind(_admin())

    def broken():
        raise RuntimeError("db down")

    monkeypatch.setattr(button_store, "catalog", broken)
    events = _ask(_client())
    assert [e for e in events if e["type"] == "actions"] == [] and events[-1]["type"] == "done"
    assert any(e["type"] == "delta" for e in events)


def test_buttons_come_back_when_an_old_conversation_is_opened_and_follow_todays_catalog_and_roles(clean_history_tables, fake_network):
    admin = _admin()
    _put(admin, role="meeting:user")
    _bind(admin)
    allowed = _client(roles=("assistant:user", "meeting:user"))
    conversation_id = _ask(allowed)[0]["id"]
    reloaded = allowed.get(f"/api/conversations/{conversation_id}").json()
    answer = next(m for m in reloaded["messages"] if m["role"] == "assistant")
    assert answer["actions"] == [{"id": "meeting", "name": "前往會議系統", "url": "/meeting"}] and answer["submission"] is None
    # 同一個人之後被收回角色（用同一個 sub 重新登入、角色少了一個）：重新打開同一段對話，舊回答下面就不再出現
    revoked = _client(roles=("assistant:user",))
    answer = next(m for m in revoked.get(f"/api/conversations/{conversation_id}").json()["messages"] if m["role"] == "assistant")
    assert answer["actions"] == [], "權限收回後，舊回答下面也不再出現"
    admin.put("/api/admin/buttons/meeting", json={"name": "x", "url": "/x", "enabled": False})
    answer = next(m for m in allowed.get(f"/api/conversations/{conversation_id}").json()["messages"] if m["role"] == "assistant")
    assert answer["actions"] == [], "按鈕停用後也不再出現"


# ───────────── 點擊統計 ─────────────

def test_clicks_are_counted_per_button_per_day_without_saying_who(clean_history_tables, fake_network):
    admin = _admin()
    _put(admin)
    _put(admin, button_id="portal", name="首頁", url="/portal")
    for _ in range(3):
        assert _client().post("/api/buttons/meeting/click").status_code == 204
    assert _client(sub="22222222-2222-2222-2222-222222222222").post("/api/buttons/meeting/click").status_code == 204
    assert _client().post("/api/buttons/portal/click").status_code == 204
    assert {b["id"]: b["clicks"] for b in admin.get("/api/admin/buttons").json()["buttons"]} == {"meeting": 4, "portal": 1}
    rows = _rows(clean_history_tables, "SELECT button_id, clicks FROM {s}.button_clicks ORDER BY button_id")
    assert rows == [("meeting", 4), ("portal", 1)]
    columns = [r[0] for r in _rows(clean_history_tables, "SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name='button_clicks'", TEST_SCHEMA)]
    assert sorted(columns) == ["button_id", "clicks", "day"], "點擊統計沒有人、沒有文字"


def test_clicking_needs_a_login_and_an_existing_button(clean_history_tables, fake_network):
    assert TestClient(app).post("/api/buttons/meeting/click").status_code == 401
    assert _client().post("/api/buttons/ghost-button/click").status_code == 404
    assert _client().post("/api/buttons/Bad_Id/click").status_code == 422


def test_clicks_outside_the_window_are_not_counted(clean_history_tables, fake_network):
    admin = _admin()
    _put(admin)
    cur = clean_history_tables.cursor()
    cur.execute(f"INSERT INTO {TEST_SCHEMA}.button_clicks (day, button_id, clicks) VALUES (current_date - 40, 'meeting', 9), (current_date - 3, 'meeting', 2)")
    _client().post("/api/buttons/meeting/click")
    assert admin.get("/api/admin/buttons?days=7").json()["buttons"][0]["clicks"] == 3
    assert admin.get("/api/admin/buttons?days=30").json()["buttons"][0]["clicks"] == 3
    assert admin.get("/api/admin/buttons?days=90").json()["buttons"][0]["clicks"] == 12
    assert admin.get("/api/admin/buttons?days=0").status_code == 422


def test_the_session_helper_cookie_works_too(clean_history_tables, fake_network):
    client = TestClient(app, follow_redirects=False)
    client.cookies.update(session_cookie(roles=("assistant:user",)))
    assert client.post("/api/buttons/ghost-button/click").status_code == 404
