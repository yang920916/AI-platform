"""挑選用的端點（工具間助理按鈕目錄 V4-S3）：知識庫清單多了來源名稱與文件數、文件挑選清單（只有編號與標題，沒有內容）。
權限與查詢、查看原文是同一套；測的是真的函式與真的資料庫，只有向量是假的。"""

import time

import pytest

import backend.collections_repo as collections_repo
import backend.database as database
import backend.session_auth as session_auth
import backend.user_assertion_auth as user_assertion_auth


@pytest.fixture(autouse=True)
def _assistant_is_a_connected_system(app_client, monkeypatch):
    monkeypatch.setitem(app_client.suggestions.config.system_api_keys, "assistant", "test-assistant-key")


def _admin(app_client):
    app_client.client.cookies.set(
        session_auth.SESSION_COOKIE_NAME,
        session_auth.sign_data({"subject_id": "admin1", "username": "admin1", "roles": ["rag:admin"], "exp": int(time.time()) + 3600}),
    )


def _me(monkeypatch, app_client, department="業務部", client_system="assistant"):
    monkeypatch.setattr(user_assertion_auth, "verify_user_assertion", lambda token: {
        "sub": "u1", "azp": client_system, "department": department, "roles": ["rag:user"],
    })
    return {"Authorization": "Bearer fake", "X-System-Key": app_client.system_key_header(client_system)}


def _collection_id(key):
    with database.db() as conn:
        return str(collections_repo.get_active_generation_row(conn, "rag-system", key).id)


def _make(app_client, key, docs: dict[str, str], *, open_to_assistant=True):
    _admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": key})
    for title, body in docs.items():
        assert app_client.client.post(f"/v1/admin/collections/rag-system/{key}/documents", json={"title": title, "body": body}).status_code == 200
    app_client.client.put(f"/v1/admin/collections/rag-system/{key}/permissions", json={"visibility_scope": "company"})
    if open_to_assistant:
        app_client.client.post(f"/v1/admin/collections/rag-system/{key}/clients", json={"client_system": "assistant"})
    documents = app_client.client.get(f"/v1/admin/collections/rag-system/{key}/documents").json()["documents"]
    return {doc["metadata"]["title"]: doc["external_ref"] for doc in documents}


DOCS = {"出差報帳規定": "出差回來七天內要完成報帳，單據包含車票與住宿發票。", "請假辦法": "請假要在前一天填寫假單並經主管核准。", "資安守則": "不可以把公司資料放到私人雲端。"}


def test_the_collection_list_carries_the_origin_name_and_the_document_count(app_client, monkeypatch):
    _make(app_client, "faq", DOCS)
    _make(app_client, "empty", {})
    listing = app_client.client.get("/v1/me/collections", headers=_me(monkeypatch, app_client)).json()["collections"]
    by_key = {item["collection_key"]: item for item in listing}
    assert by_key["faq"]["document_count"] == 3 and by_key["empty"]["document_count"] == 0
    assert by_key["faq"]["write_mode"] == "native" and by_key["faq"]["origin_ref"] == ""
    assert by_key["faq"]["collection_id"] == _collection_id("faq")


def test_the_document_list_has_ids_and_titles_only_sorted_by_title(app_client, monkeypatch):
    refs = _make(app_client, "faq", DOCS)
    r = app_client.client.get(f"/v1/me/collections/{_collection_id('faq')}/documents", headers=_me(monkeypatch, app_client))
    assert r.status_code == 200
    body = r.json()
    assert body["truncated"] is False
    assert [d["title"] for d in body["documents"]] == sorted(DOCS, key=str.lower)
    assert {d["external_ref"]: d["title"] for d in body["documents"]} == {ref: title for title, ref in refs.items()}
    assert all(set(d) == {"external_ref", "title"} for d in body["documents"]), "沒有內容"
    assert "七天內" not in r.text and "私人雲端" not in r.text


def test_the_list_can_be_filtered_by_keyword_and_by_specific_refs(app_client, monkeypatch):
    refs = _make(app_client, "faq", DOCS)
    url = f"/v1/me/collections/{_collection_id('faq')}/documents"
    headers = _me(monkeypatch, app_client)
    assert [d["title"] for d in app_client.client.get(url, params={"q": "報帳"}, headers=headers).json()["documents"]] == ["出差報帳規定"]
    assert app_client.client.get(url, params={"q": "不存在的字"}, headers=headers).json()["documents"] == []
    assert [d["external_ref"] for d in app_client.client.get(url, params={"q": refs["請假辦法"].rsplit("-", 1)[1].upper()}, headers=headers).json()["documents"]] == [refs["請假辦法"]], "編號也能搜，不分大小寫"
    picked = app_client.client.get(url, params=[("ref", refs["資安守則"]), ("ref", refs["請假辦法"]), ("ref", "不存在")], headers=headers).json()["documents"]
    assert [d["title"] for d in picked] == sorted(["資安守則", "請假辦法"]), "只回指定的那兩份（依標題排序），不存在的編號靜默略過"


def test_the_list_is_capped_and_says_when_it_is_cut(app_client, monkeypatch):
    _make(app_client, "faq", DOCS)
    r = app_client.client.get(f"/v1/me/collections/{_collection_id('faq')}/documents", params={"limit": 2}, headers=_me(monkeypatch, app_client)).json()
    assert len(r["documents"]) == 2 and r["truncated"] is True


def test_the_list_follows_the_same_access_rules_as_query_and_view_source(app_client, monkeypatch):
    _make(app_client, "faq", DOCS)
    collection_id = _collection_id("faq")
    url = f"/v1/me/collections/{collection_id}/documents"

    # 不存在的知識庫編號：跟查詢一樣先擋在「子系統沒有被授權」
    unknown = app_client.client.get("/v1/me/collections/00000000-0000-0000-0000-000000000000/documents", headers=_me(monkeypatch, app_client))
    assert unknown.status_code == 403

    # 收回對助理的開放：403
    _admin(app_client)
    app_client.client.delete("/v1/admin/collections/rag-system/faq/clients/assistant")
    assert app_client.client.get(url, headers=_me(monkeypatch, app_client)).status_code == 403
    app_client.client.post("/v1/admin/collections/rag-system/faq/clients", json={"client_system": "assistant"})

    # 沒有觀看權：404
    app_client.client.put("/v1/admin/collections/rag-system/faq/permissions", json={"visibility_scope": "restricted", "departments": ["研發部"]})
    assert app_client.client.get(url, headers=_me(monkeypatch, app_client, department="業務部")).status_code == 404
    assert app_client.client.get(url, headers=_me(monkeypatch, app_client, department="研發部")).status_code == 200
    # 看不到的知識庫，文件數也不會出現在清單裡
    hidden = app_client.client.get("/v1/me/collections", headers=_me(monkeypatch, app_client, department="業務部")).json()["collections"]
    assert hidden == []


def test_the_list_validates_its_parameters_and_needs_a_valid_system_and_user(app_client, monkeypatch):
    _make(app_client, "faq", DOCS)
    url = f"/v1/me/collections/{_collection_id('faq')}/documents"
    headers = _me(monkeypatch, app_client)
    assert app_client.client.get(url, params={"limit": 0}, headers=headers).status_code == 422
    assert app_client.client.get(url, params={"limit": 501}, headers=headers).status_code == 422
    assert app_client.client.get(url, params={"q": "x" * 101}, headers=headers).status_code == 422
    assert app_client.client.get(url, params=[("ref", str(i)) for i in range(51)], headers=headers).status_code == 422
    assert app_client.client.get(url).status_code in (401, 422)
