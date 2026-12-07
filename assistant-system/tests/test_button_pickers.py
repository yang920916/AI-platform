"""V4-S3／S4：按鈕目錄的「挑選」與「試試看」。
挑選用的清單（知識庫名稱、文件標題、系統網址、角色）來自 RAG 與中央 IAM，任何一份拿不到都只是退回自己輸入；
「試試看」跟回答時用的 buttons.pick 是同一套規則（有一個測試用真的回答流程對照）。"""

import asyncio
import json
import random
import time

import pytest
from conftest import MATCH, TEST_SCHEMA
from fastapi.testclient import TestClient

from backend import buttons, iam_directory, rag_client
from backend.config import config
from backend.main import app
from backend.session_auth import SESSION_COOKIE_NAME, sign_data
from test_buttons import _admin, _bind, _client, _put

AMY = "11111111-1111-1111-1111-111111111111"
CID = "cccccccc-cccc-cccc-cccc-cccccccccccc"


def _preview(client, collection_key="出差規定", system="rag-system", external_ref="", roles=()):
    return client.post("/api/admin/buttons/preview", json={
        "system": system, "collection_key": collection_key, "external_ref": external_ref, "roles": list(roles)})


def _rows(response) -> dict:
    assert response.status_code == 200, response.text
    return {item["id"]: item for item in response.json()["results"]}


def _rows_sql(db, sql, *args):
    cur = db.cursor()
    cur.execute(sql.replace("{s}", TEST_SCHEMA), args)
    return cur.fetchall()


# ───────────── 知識庫的白話名稱 ─────────────

@pytest.mark.parametrize("item, label", [
    ({"system": "meeting-system", "collection_key": "ws-723c06285ed7", "origin_ref": "示範", "folder_path": [], "document_count": 128},
     "會議知識｜示範（128 份）"),
    ({"system": "todo", "collection_key": "todo-management", "origin_ref": "", "folder_path": ["管理部"], "document_count": 3},
     "管理部知識庫｜todo-management（管理部，3 份）"),
    ({"system": "rag-system", "collection_key": "出差規定", "folder_path": ["管理部", "規章"], "document_count": 0},
     "RAG 自建｜出差規定（管理部 / 規章，0 份）"),
    ({"system": "some-new-system", "collection_key": "kb", "folder_path": [], "document_count": None}, "some-new-system｜kb"),
    ({"system": "", "collection_key": "孤兒知識庫"}, "孤兒知識庫"),
    ({"system": "same-name", "collection_key": "same-name", "origin_ref": ""}, "same-name"),
])
def test_collection_labels_say_where_it_comes_from_what_it_is_and_how_big(item, label):
    assert buttons.collection_label(item) == label


# ───────────── 管理頁拿到的挑選清單 ─────────────

def test_the_admin_view_carries_friendly_collections_systems_and_roles(clean_history_tables, fake_network):
    fake_network.collections = [
        {"collection_id": CID, "system": "meeting-system", "collection_key": "ws-723c06285ed7", "folder_path": [], "origin_ref": "示範",
         "write_mode": "proxied", "document_count": 128},
    ]
    admin = _admin()
    _put(admin, "custom", "自訂", "/x", role="legacy:role")
    view = admin.get("/api/admin/buttons").json()
    assert view["collections"][0]["label"] == "會議知識｜示範（128 份）" and view["collections"][0]["collection_id"] == CID
    assert view["directory_ok"] is True
    systems = {item["id"]: item for item in view["systems"]}
    assert systems["portal"] == {"id": "portal", "name": "工具間首頁", "url": f"http://{{host}}:{config.iam_public_port}/portal"}
    assert systems["internal-request-portal"] == {"id": "internal-request-portal", "name": "需求提報系統", "url": "http://{host}:8004/login"}
    assert "assistant" not in systems, "助理自己不用當按鈕的去處"
    roles = {item["role"]: item for item in view["roles"]}
    assert roles["request:user"] == {"role": "request:user", "label": "使用者", "system": "需求提報系統"}
    assert roles["legacy:role"] == {"role": "legacy:role", "label": "", "system": "自訂"}, "已經有按鈕在用、清單裡沒有的角色也要列出來"


def test_the_admin_view_falls_back_to_typing_when_iam_or_rag_is_down(clean_history_tables, fake_network):
    admin = _admin()
    _put(admin, "custom", "自訂", "/x", role="request:user")
    fake_network.system_directory_status = 500
    fake_network.collections_status = 500
    response = admin.get("/api/admin/buttons")
    assert response.status_code == 200, "挑選清單拿不到，頁面不能壞"
    view = response.json()
    assert view["directory_ok"] is False and view["collections"] == []
    assert [item["id"] for item in view["systems"]] == ["portal"], "只剩助理自己知道的工具間首頁"
    assert [item["role"] for item in view["roles"]] == ["request:user"]
    assert view["buttons"][0]["id"] == "custom"


def test_the_system_directory_is_cached_for_five_minutes_and_a_failure_is_not_cached(clean_history_tables, fake_network):
    admin = _admin()
    admin.get("/api/admin/buttons")
    admin.get("/api/admin/buttons")
    assert len(fake_network.calls("/api/system-directory")) == 1, "5 分鐘內只問一次"
    request = fake_network.calls("/api/system-directory")[0]
    assert "client_id=" in request["body"] and "client_secret=iam-secret" in request["body"], "用助理自己的 client 憑證問"

    iam_directory.reset_cache()
    fake_network.system_directory_status = 500
    assert admin.get("/api/admin/buttons").json()["directory_ok"] is False
    fake_network.system_directory_status = 200
    assert admin.get("/api/admin/buttons").json()["directory_ok"] is True, "失敗不會被記住，IAM 好了下一次就有"


def test_the_directory_client_ignores_malformed_rows_and_builds_urls_only_from_a_real_port(fake_network):
    fake_network.system_directory = [
        {"client_id": "ok", "name": "好系統", "port": "8080", "path": "/login", "roles": [{"role": "ok:user", "label": "使用者"}, {"role": "", "label": "x"}, "壞的"]},
        {"client_id": "no-port", "name": "沒有入口", "port": "", "path": "/", "roles": []},
        {"client_id": "bad-port", "name": "怪 port", "port": "80;rm", "path": "/login", "roles": []},
        {"client_id": "bad-path", "name": "怪路徑", "port": "81", "path": "login", "roles": []},
        {"name": "沒有代號"}, "不是字典", None, {"client_id": 5, "name": "代號不是字串"},
    ]
    systems = asyncio.run(iam_directory.systems())
    by_id = {item["id"]: item for item in systems}
    assert set(by_id) == {"ok", "no-port", "bad-port", "bad-path"}
    assert by_id["ok"]["url"] == "http://{host}:8080/login" and by_id["ok"]["roles"] == [{"role": "ok:user", "label": "使用者"}]
    assert by_id["no-port"]["url"] == by_id["bad-port"]["url"] == by_id["bad-path"]["url"] == "", "不是正常 port 與路徑就不提供帶入網址"


def test_the_directory_client_is_quiet_when_not_configured_or_unreachable(fake_network, monkeypatch):
    monkeypatch.setattr(config, "oauth_client_secret", "")
    assert asyncio.run(iam_directory.systems()) is None
    assert fake_network.calls("/api/system-directory") == []
    monkeypatch.setattr(config, "oauth_client_secret", "iam-secret")
    fake_network.system_directory_status = 404  # 舊版中央 IAM 沒有這一支
    assert asyncio.run(iam_directory.systems()) is None


# ───────────── 文件挑選與標題 ─────────────

def test_the_document_picker_lists_titles_and_passes_the_filter_through(clean_history_tables, fake_network):
    fake_network.doc_lists[CID] = [
        {"external_ref": "r-1", "title": "出差報帳規定"}, {"external_ref": "r-2", "title": "請假辦法"}, {"external_ref": "r-3", "title": "資安守則"},
    ]
    admin = _admin()
    everything = admin.get("/api/admin/buttons/documents", params={"collection_id": CID})
    assert everything.status_code == 200 and everything.json()["truncated"] is False
    assert [d["title"] for d in everything.json()["documents"]] == ["出差報帳規定", "請假辦法", "資安守則"]
    filtered = admin.get("/api/admin/buttons/documents", params={"collection_id": CID, "q": " 請假 "})
    assert [d["external_ref"] for d in filtered.json()["documents"]] == ["r-2"]
    request = fake_network.calls(f"/v1/me/collections/{CID}/documents")[-1]
    assert request["headers"]["authorization"] == "Bearer ASSERT-1" and request["headers"]["x-system-key"] == "rag-key", "以管理者本人的身分問"


def test_the_document_picker_is_admin_only_validated_and_says_not_found_without_details(clean_history_tables, fake_network):
    assert _client().get("/api/admin/buttons/documents", params={"collection_id": CID}).status_code == 403
    assert TestClient(app).get("/api/admin/buttons/documents", params={"collection_id": CID}).status_code == 401
    admin = _admin()
    assert admin.get("/api/admin/buttons/documents", params={"collection_id": "not-a-uuid"}).status_code == 422
    assert admin.get("/api/admin/buttons/documents", params={"collection_id": CID, "q": "x" * 101}).status_code == 422
    fake_network.doc_list_status = 404
    forbidden = admin.get("/api/admin/buttons/documents", params={"collection_id": CID})
    fake_network.doc_list_status = 403
    hidden = admin.get("/api/admin/buttons/documents", params={"collection_id": CID})
    assert forbidden.status_code == hidden.status_code == 404 and forbidden.json() == hidden.json()
    fake_network.doc_list_status = 500
    assert admin.get("/api/admin/buttons/documents", params={"collection_id": CID}).status_code == 503


def test_a_binding_to_one_document_shows_the_title_not_just_the_id(clean_history_tables, fake_network):
    fake_network.collections = [{"collection_id": CID, "system": "rag-system", "collection_key": "出差規定", "folder_path": [], "origin_ref": "",
                                 "write_mode": "native", "document_count": 3}]
    fake_network.doc_lists[CID] = [{"external_ref": "r-1", "title": "出差報帳規定"}, {"external_ref": "r-2", "title": "請假辦法"}]
    admin = _admin()
    _put(admin)
    _bind(admin, ref="r-1")
    _bind(admin, ref="gone")      # 文件已經不在了
    _bind(admin)                  # 整個知識庫：沒有文件標題這回事
    bindings = {b["external_ref"]: b for b in admin.get("/api/admin/buttons").json()["buttons"][0]["bindings"]}
    assert bindings["r-1"]["document_title"] == "出差報帳規定"
    assert bindings["gone"]["document_title"] == "", "找不到的文件留空，畫面退回顯示編號"
    assert "document_title" not in bindings[""]
    refs_sent = [r for r in fake_network.calls(f"/v1/me/collections/{CID}/documents")]
    assert len(refs_sent) == 1, "同一個知識庫的幾份文件一次問完"

    admin.delete("/api/admin/buttons/meeting")
    orphan = {b["external_ref"]: b for b in admin.get("/api/admin/buttons").json()["orphan_bindings"]}
    assert orphan["r-1"]["document_title"] == "出差報帳規定", "失效綁定的卡片也要顯示文件標題，不能退回難懂的文件編號"
    _put(admin)
    fake_network.doc_list_status = 500
    again = {b["external_ref"]: b for b in admin.get("/api/admin/buttons").json()["buttons"][0]["bindings"]}
    assert "document_title" not in again["r-1"], "RAG 連不上就不加標題，頁面照常"


def test_rag_client_maps_document_list_failures(fake_network):
    fake_network.doc_lists[CID] = [{"external_ref": "r-1", "title": "標題"}, {"external_ref": "", "title": "沒有編號的丟掉"}]
    result = asyncio.run(rag_client.list_documents(AMY, CID, q="標", refs=["r-1"]))
    assert result == {"documents": [{"external_ref": "r-1", "title": "標題"}], "truncated": False}
    fake_network.doc_list_status = 404
    with pytest.raises(rag_client.RagNotFound):
        asyncio.run(rag_client.list_documents(AMY, CID))
    fake_network.doc_list_status = 500
    with pytest.raises(rag_client.RagUnavailable):
        asyncio.run(rag_client.list_documents(AMY, CID))


# ───────────── 試試看 ─────────────

def test_preview_lists_what_an_employee_would_see_and_why_the_rest_are_hidden(clean_history_tables, fake_network):
    admin = _admin()
    _put(admin, "open", "所有人的按鈕", "/a")
    _put(admin, "needs-role", "需要角色的按鈕", "/b", role="request:user")
    _put(admin, "stopped", "停用的按鈕", "/c", enabled=False)
    for button_id in ("open", "needs-role", "stopped"):
        _bind(admin, button_id)
    admin.post("/api/admin/buttons/meeting/bindings", json={"system": "rag-system", "collection_key": "出差規定"})  # 按鈕還不存在：綁不上
    admin.post("/api/admin/buttons/open/bindings", json={"system": "", "collection_key": "別的知識庫"})
    clean_history_tables.cursor().execute(f"INSERT INTO {TEST_SCHEMA}.button_bindings (button_id, system, collection_key) VALUES ('ghost', 'rag-system', '出差規定')")

    without_role = _rows(_preview(admin))
    assert without_role["open"]["status"] == "shown" and without_role["open"]["position"] == 1
    assert without_role["needs-role"]["status"] == "need_role" and "request:user" in without_role["needs-role"]["reason"]
    assert without_role["stopped"]["status"] == "disabled"
    assert without_role["ghost"]["status"] == "missing" and "不存在" in without_role["ghost"]["reason"]
    assert set(without_role) == {"open", "needs-role", "stopped", "ghost"}, "沒綁到這個知識庫的按鈕不列"

    with_role = _rows(_preview(admin, roles=["request:user"]))
    assert with_role["needs-role"]["status"] == "shown" and with_role["needs-role"]["position"] == 2
    assert with_role["stopped"]["status"] == "disabled", "有角色也還是停用"
    shown_first = [item["id"] for item in _preview(admin, roles=["request:user"]).json()["results"]]
    assert shown_first[:2] == ["open", "needs-role"], "會出現的排在前面"


def test_preview_explains_the_three_button_limit_and_document_level_priority(clean_history_tables, fake_network):
    admin = _admin()
    for number in range(1, 5):
        _put(admin, f"b{number}", f"按鈕{number}", f"/{number}")
        _bind(admin, f"b{number}")
    rows = _rows(_preview(admin))
    assert [rows[f"b{n}"]["status"] for n in range(1, 5)] == ["shown", "shown", "shown", "over_limit"]
    assert "3" in rows["b4"]["reason"]

    _bind(admin, "b4", ref="r-1")  # b4 另外綁了單一文件
    first = _rows(_preview(admin, external_ref="r-1"))
    assert first["b4"]["status"] == "shown" and first["b4"]["position"] == 1 and first["b4"]["level"] == "document", "綁在文件上的優先"
    assert first["b3"]["status"] == "over_limit"
    other_doc = _rows(_preview(admin, external_ref="r-2"))
    assert other_doc["b4"]["level"] == "collection", "指定別份文件時，文件上的綁定不算"


def test_preview_uses_the_same_rule_as_the_real_answer(clean_history_tables, fake_network):
    """同一份設定、同一組角色：「試試看」列出會出現的按鈕，跟員工真的問一次，答案下面出現的按鈕一模一樣（含順序）。"""
    fake_network.rag_json = {"state": "ok", "matches": [{**MATCH, "collection_id": CID}], "top_score": 0.8, "collections_searched": 1}
    admin = _admin()
    _put(admin, "alpha", "甲", "/a")
    _put(admin, "beta", "乙", "/b", role="meeting:user")
    _put(admin, "gamma", "丙", "/c", role="request:user")
    _put(admin, "delta", "丁", "/d")
    _put(admin, "off", "戊", "/e", enabled=False)
    for button_id in ("alpha", "beta", "gamma", "off"):
        _bind(admin, button_id)
    _bind(admin, "delta", ref="r1")  # MATCH 的文件編號
    for roles in ([], ["meeting:user"], ["request:user"], ["meeting:user", "request:user"]):
        employee = _client(AMY, ("assistant:user", *roles))
        events = [json.loads(line[5:]) for line in employee.post("/api/chat", json={"question": "出差報帳要附什麼？"}).text.splitlines() if line.startswith("data:")]
        actual = [item["id"] for e in events if e["type"] == "actions" for item in e["items"]]
        previewed = [r["id"] for r in _preview(admin, external_ref="r1", roles=roles).json()["results"] if r["status"] == "shown"]
        assert previewed == actual, roles


def test_explain_and_pick_never_disagree_on_random_configurations():
    rng = random.Random(20261130)
    for _ in range(300):
        catalog = [{"id": f"b{i}", "name": f"按鈕{i}", "url": "/x", "required_role": rng.choice(["", "r:a", "r:b"]), "enabled": rng.random() > 0.2} for i in range(6)]
        bindings = [
            {"button_id": f"b{rng.randrange(8)}", "system": rng.choice(["", "s1"]), "collection_key": rng.choice(["k1", "k2"]), "external_ref": rng.choice(["", "", "d1", "d2"])}
            for _ in range(rng.randrange(0, 9))
        ]
        roles = rng.sample(["r:a", "r:b", "r:c"], rng.randrange(0, 3))
        source = {"system": rng.choice(["", "s1"]), "collection_key": rng.choice(["k1", "k2"]), "external_ref": rng.choice(["", "d1"])}
        shown = [r["id"] for r in buttons.explain(source, catalog, bindings, roles) if r["status"] == "shown"]
        assert shown == [b["id"] for b in buttons.pick([{**source, "n": 1}], "[1]", catalog, bindings, roles)]


def test_preview_is_admin_only_validated_and_writes_nothing(clean_history_tables, fake_network):
    admin = _admin()
    _put(admin)
    _bind(admin)
    before = {t: _rows_sql(clean_history_tables, f"SELECT count(*) FROM {{s}}.{t}") for t in ("buttons", "button_bindings", "button_clicks", "conversations", "messages")}
    assert _preview(admin).status_code == 200
    assert {t: _rows_sql(clean_history_tables, f"SELECT count(*) FROM {{s}}.{t}") for t in before} == before
    assert _preview(_client()).status_code == 403
    anonymous = TestClient(app).post("/api/admin/buttons/preview", json={"collection_key": "x"})
    assert anonymous.status_code == 401
    assert admin.post("/api/admin/buttons/preview", json={"collection_key": ""}).status_code == 422
    assert admin.post("/api/admin/buttons/preview", json={"collection_key": "k", "roles": ["a"] * 61}).status_code == 422
    assert admin.post("/api/admin/buttons/preview", json={"collection_key": "k", "roles": [""]}).status_code == 422
    assert admin.post("/api/admin/buttons/preview", json={"collection_key": "k", "extra": 1}).status_code == 422
    assert admin.post("/api/admin/buttons/preview", json={"collection_key": "k", "roles": [" request:user "]}).status_code == 200, "前後空白會去掉"
