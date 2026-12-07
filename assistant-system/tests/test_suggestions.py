"""V1-S6-01～08、11 的助理端：開窗建議問題、輸入預測、回答後追問、建議問題點擊統計、查看原文。
挑選規則用純函式測；路由、回答流程、歷史重載、統計用真的 Postgres 與真的路由（只有 IAM／RAG／Gateway 的網路是假的）。
建議問題本身的產生與「查得到原文件才留」在 RAG 端，那邊有自己的測試。"""

import asyncio
import json
import logging
import random
import time

import pytest
from conftest import MATCH, TEST_SCHEMA
from fastapi.testclient import TestClient

from backend import conversation_store, rag_client, retention, suggestion_store, suggestions
from backend.config import config
from backend.main import app
from backend.session_auth import SESSION_COOKIE_NAME, sign_data

AMY = "11111111-1111-1111-1111-111111111111"
ADMIN = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
CID = "cccccccc-cccc-cccc-cccc-cccccccccccc"
OTHER_CID = "dddddddd-dddd-dddd-dddd-dddddddddddd"
S1, S2, S3, S4, S5, S6 = (f"0000000{n}-0000-0000-0000-000000000000" for n in range(1, 7))


def _client(sub=AMY, roles=("assistant:user",)) -> TestClient:
    client = TestClient(app, follow_redirects=False)
    client.cookies.set(SESSION_COOKIE_NAME, sign_data({
        "subject_id": sub, "username": "x", "displayName": "測試", "roles": list(roles), "exp": int(time.time()) + 600}))
    return client


def _admin() -> TestClient:
    return _client(ADMIN, ("assistant:admin",))


def _item(sid, question, collection_id=CID, ref="r1", title="出差報帳"):
    return {"id": sid, "question": question, "collection_id": collection_id, "external_ref": ref, "title": title}


def _events(response) -> list[dict]:
    return [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]


def _rows(db, sql, *args):
    cur = db.cursor()
    cur.execute(sql.replace("{s}", TEST_SCHEMA), args)
    return cur.fetchall()


def _suggestion(sid, question):
    return rag_client.Suggestion(id=sid, question=question)


@pytest.fixture
def cited(fake_network):
    """RAG 查到的出處用真的 UUID 當知識庫編號（查看原文的路由會驗證格式）。"""
    fake_network.rag_json = {"state": "ok", "matches": [{**MATCH, "collection_id": CID}], "top_score": 0.82, "collections_searched": 1}
    return fake_network


# ───────────── 挑選規則（純函式）─────────────

def test_weight_rewards_clicks_and_good_feedback_and_never_removes_a_bad_one():
    assert suggestions.weight(None) == 1.0 and suggestions.weight({}) == 1.0
    assert suggestions.weight({"clicks": 10}) > suggestions.weight({"clicks": 1}) > 1.0
    assert suggestions.weight({"clicks": 3, "good": 2}) > suggestions.weight({"clicks": 3})
    assert suggestions.weight({"clicks": 3, "bad": 1}) < suggestions.weight({"clicks": 3})
    # 回饋再差也只是變少，不會完全消失（可能只是剛好遇到不合適的情境）
    assert suggestions.weight({"clicks": 0, "bad": 50}) == 0.2


def test_pick_returns_distinct_questions_up_to_the_count():
    items = [_suggestion(f"s{i}", f"問題 {i} 怎麼辦？") for i in range(10)]
    picked = suggestions.pick(items, {}, 4, rng=random.Random(1))
    assert len(picked) == 4 and len({p.id for p in picked}) == 4
    assert len(suggestions.pick(items[:2], {}, 4, rng=random.Random(1))) == 2
    assert suggestions.pick([], {}, 4) == []
    # 問法只差空白與標點的算同一題，只留一個
    duplicates = [_suggestion("a", "報帳要附什麼？"), _suggestion("b", "報帳 要附什麼?"), _suggestion("c", "請假要提前嗎？")]
    assert len(suggestions.pick(duplicates, {}, 3, rng=random.Random(2))) == 2


def test_pick_favours_well_rated_questions_but_gives_everything_a_chance():
    items = [_suggestion("hot", "熱門的問題？"), _suggestion("plain", "普通的問題？"), _suggestion("bad", "回饋差的問題？")]
    stats = {"hot": {"clicks": 40, "good": 5, "bad": 0}, "bad": {"clicks": 0, "good": 0, "bad": 9}}
    rng = random.Random(7)
    first_place = {"hot": 0, "plain": 0, "bad": 0}
    for _ in range(600):
        first_place[suggestions.pick(items, stats, 1, rng=rng)[0].id] += 1
    assert first_place["hot"] > first_place["plain"] > first_place["bad"] > 0


def test_without_asked_drops_the_question_that_was_just_asked():
    items = [_suggestion("1", "出差報帳要附哪些單據？"), _suggestion("2", "出差報帳期限是幾天？"), _suggestion("3", "請假怎麼申請？")]
    left = suggestions.without_asked(items, "出差報帳 要附哪些單據?")
    assert [item.id for item in left] == ["2", "3"]
    # 剛問的是更長的一句、裡面包含建議問題：也算問過了
    assert [item.id for item in suggestions.without_asked(items, "請問請假怎麼申請？謝謝")] == ["1", "2"]
    assert suggestions.without_asked(items, "") == items


def test_cited_docs_are_unique_ordered_capped_and_skip_incomplete_sources():
    sources = [{"collection_id": "c", "external_ref": f"r{i}"} for i in range(8)]
    docs = suggestions.cited_docs([{"collection_id": "c", "external_ref": "r0"}, *sources, {"collection_id": "", "external_ref": "x"},
                                   {"collection_id": "c"}, {}])
    assert docs == [("c", f"r{i}") for i in range(5)]
    assert suggestions.cited_docs(None) == []


def test_view_exposes_only_id_and_question():
    item = rag_client.Suggestion(id="s", question="問？", collection_id=CID, external_ref="r1", title="秘密標題")
    assert suggestions.view([item]) == [{"id": "s", "question": "問？"}]


# ───────────── 開窗與輸入預測 ─────────────

def test_opening_suggestions_ask_rag_as_the_person_and_hide_where_they_came_from(clean_history_tables, fake_network):
    fake_network.suggestions = [_item(f"0000000{n}-0000-0000-0000-000000000000", f"問題 {n} 要怎麼辦？") for n in range(1, 7)]
    response = _client().get("/api/suggestions")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    items = response.json()["suggestions"]
    assert len(items) == suggestions.OPENING_COUNT == 4
    assert all(set(item) == {"id", "question"} for item in items), "不洩漏來自哪個知識庫、文件或標題"
    request = fake_network.calls("/v1/me/suggestions")[0]
    assert request["headers"]["authorization"] == "Bearer ASSERT-1" and request["headers"]["x-system-key"] == "rag-key"
    assert fake_network.calls("/api/session-marker")[0]["body"].count(AMY) == 1
    assert json.loads(request["body"]) == {"limit": suggestions.OPENING_POOL}


def test_opening_suggestions_vary_between_opens(clean_history_tables, fake_network):
    fake_network.suggestions = [_item(f"0000000{n}-0000-0000-0000-000000000000", f"問題 {n} 要怎麼辦？") for n in range(1, 7)]
    client = _client()
    seen = {tuple(sorted(i["id"] for i in client.get("/api/suggestions").json()["suggestions"])) for _ in range(30)}
    assert len(seen) > 1, "每次打開不完全一樣"


def test_suggestions_never_get_in_the_way_when_something_is_wrong(clean_history_tables, fake_network, monkeypatch):
    client = _client()
    fake_network.suggestions = [_item(S1, "問題？")]
    fake_network.suggestions_status = 500
    assert client.get("/api/suggestions").json() == {"suggestions": []}
    fake_network.suggestions_status = 200
    fake_network.suggestions_error = rag_client.httpx.ConnectError("down")
    assert client.get("/api/suggestions").json() == {"suggestions": []}
    assert client.post("/api/suggestions/search", json={"q": "出差報帳"}).json() == {"suggestions": []}
    fake_network.suggestions_error = None
    monkeypatch.setattr(config, "suggestions_enabled", False)
    assert client.get("/api/suggestions").json() == {"suggestions": []}
    assert len(fake_network.calls("/v1/me/suggestions")) == 3, "關掉之後不再問 RAG（前三次是上面各一次）"


def test_suggestions_need_a_login(clean_history_tables, fake_network):
    anonymous = TestClient(app, follow_redirects=False)
    assert anonymous.get("/api/suggestions").status_code == 401
    assert anonymous.post("/api/suggestions/search", json={"q": "出差"}).status_code == 401
    assert fake_network.calls("/v1/me/suggestions") == []


def test_typed_text_only_matches_the_existing_list_and_is_never_kept(clean_history_tables, fake_network, caplog):
    fake_network.suggestions = [
        _item(S1, "出差報帳要附哪些單據？"), _item(S2, "出差報帳期限是幾天？"), _item(S3, "出差住宿費上限多少？"), _item(S4, "出差補助怎麼領？"),
        _item(S5, "請假怎麼申請？"),
    ]
    client = _client()
    with caplog.at_level(logging.DEBUG):
        response = client.post("/api/suggestions/search", json={"q": "出差"})
    items = response.json()["suggestions"]
    assert len(items) == suggestions.TYPEAHEAD_COUNT == 3 and all("出差" in item["question"] for item in items)
    assert json.loads(fake_network.calls("/v1/me/suggestions")[0]["body"]) == {"limit": suggestions.TYPEAHEAD_POOL, "q": "出差"}
    # 輸入的字只拿去比對：不寫進資料庫、不寫進日誌，沒有任何 AI 呼叫
    assert "出差" not in caplog.text
    assert fake_network.calls("/v2/chat/completions") == []
    for table in ("conversations", "messages", "query_audit", "suggestion_clicks", "answer_feedback"):
        assert _rows(clean_history_tables, f"SELECT count(*) FROM {{s}}.{table}") == [(0,)], table


def test_typing_less_than_two_characters_does_not_ask_rag_and_an_exact_copy_is_not_suggested(clean_history_tables, fake_network):
    fake_network.suggestions = [_item(S1, "出差報帳要附哪些單據？")]
    client = _client()
    assert client.post("/api/suggestions/search", json={"q": "出"}).json() == {"suggestions": []}
    assert client.post("/api/suggestions/search", json={"q": "   "}).json() == {"suggestions": []}
    assert fake_network.calls("/v1/me/suggestions") == []
    assert client.post("/api/suggestions/search", json={"q": "出差報帳要附哪些單據？"}).json() == {"suggestions": []}
    assert client.post("/api/suggestions/search", json={"q": "x" * 201}).status_code == 422
    assert client.post("/api/suggestions/search", json={"q": "出差", "extra": 1}).status_code == 422


# ───────────── 回答後的追問 ─────────────

def test_followups_come_only_from_the_cited_documents_and_skip_the_asked_question(clean_history_tables, cited):
    cited.suggestions = [
        _item(S1, "出差報帳要附哪些單據？"), _item(S2, "出差報帳期限是幾天？"), _item(S3, "一萬元以上誰要簽核？"),
        _item(S4, "請假怎麼申請？", collection_id=OTHER_CID, ref="r9"),  # 沒引用到的文件
    ]
    events = _events(_client().post("/api/chat", json={"question": "出差報帳要附哪些單據？"}))
    kinds = [event["type"] for event in events]
    follow = next(event for event in events if event["type"] == "followups")
    assert {item["id"] for item in follow["items"]} == {S2, S3}, "不含剛問的、也不含沒引用到的文件"
    assert all(set(item) == {"id", "question"} for item in follow["items"])
    assert kinds.index("followups") < kinds.index("done") and kinds.index("citations") < kinds.index("followups")
    body = json.loads(cited.calls("/v1/me/suggestions")[0]["body"])
    assert body["docs"] == [{"collection_id": CID, "external_ref": "r1"}], "只問這次引用的文件"


def test_at_most_three_followups(clean_history_tables, cited):
    cited.suggestions = [_item(f"0000000{n}-0000-0000-0000-000000000000", f"追問 {n} 怎麼辦？") for n in range(1, 7)]
    follow = next(e for e in _events(_client().post("/api/chat", json={"question": "別的問題"})) if e["type"] == "followups")
    assert len(follow["items"]) == suggestions.FOLLOWUP_COUNT == 3


def test_no_followups_when_rag_has_none_or_fails_and_the_answer_still_completes(clean_history_tables, cited):
    client = _client()
    for setup in (lambda: None, lambda: setattr(cited, "suggestions_status", 500), lambda: setattr(cited, "suggestions_error", rag_client.httpx.ReadTimeout("x"))):
        setup()
        events = _events(client.post("/api/chat", json={"question": "出差報帳要附什麼？"}))
        assert not any(e["type"] == "followups" for e in events)
        assert events[-1]["type"] == "done" and events[-1]["message_id"], "建議失敗不影響回答與保存"


def test_not_grounded_answers_get_no_followups_and_make_no_extra_rag_call(clean_history_tables, fake_network):
    fake_network.rag_json = {"state": "no_answer", "matches": [], "top_score": 0.1, "collections_searched": 1}
    fake_network.suggestions = [_item(S1, "出差報帳要附哪些單據？")]
    events = _events(_client().post("/api/chat", json={"question": "公司明年股價？"}))
    assert not any(e["type"] == "followups" for e in events)
    assert fake_network.calls("/v1/me/suggestions") == []


def test_followups_are_not_asked_when_suggestions_are_turned_off(clean_history_tables, cited, monkeypatch):
    monkeypatch.setattr(config, "suggestions_enabled", False)
    cited.suggestions = [_item(S1, "追問？")]
    assert not any(e["type"] == "followups" for e in _events(_client().post("/api/chat", json={"question": "出差報帳？"})))
    assert cited.calls("/v1/me/suggestions") == []


def test_history_gives_followups_only_to_the_last_answer_and_recomputes_with_current_permissions(clean_history_tables, cited):
    cited.suggestions = [_item(S1, "第一個追問怎麼辦？"), _item(S2, "第二個追問怎麼辦？")]
    client = _client()
    first = _events(client.post("/api/chat", json={"question": "出差報帳要附什麼？"}))
    conversation_id = next(e["id"] for e in first if e["type"] == "conversation")
    client.post("/api/chat", json={"question": "超過一萬元呢？", "conversation_id": conversation_id})

    answers = [m for m in client.get(f"/api/conversations/{conversation_id}").json()["messages"] if m["role"] == "assistant"]
    assert "followups" not in answers[0], "舊的回答不再顯示追問"
    assert {item["id"] for item in answers[1]["followups"]} == {S1, S2}

    # 權限收回：RAG 不再回這些問題，重新載入就看不到（沒有存任何快取）
    cited.suggestions = []
    answers = [m for m in client.get(f"/api/conversations/{conversation_id}").json()["messages"] if m["role"] == "assistant"]
    assert answers[1]["followups"] == []


def test_status_tells_the_screen_whether_suggestions_are_available(clean_history_tables, fake_network, monkeypatch):
    assert _client().get("/api/status").json()["suggestions_enabled"] is True
    monkeypatch.setattr(config, "suggestions_enabled", False)
    assert _client().get("/api/status").json()["suggestions_enabled"] is False


# ───────────── 點擊統計與歸因（V1-S6-08）─────────────

def test_clicking_a_suggestion_counts_once_and_links_the_answer_to_it(clean_history_tables, cited):
    client = _client()
    events = _events(client.post("/api/chat", json={"question": "出差報帳要附什麼？", "suggestion_id": S1}))
    done = events[-1]
    assert _rows(clean_history_tables, "SELECT suggestion_id::text, clicks FROM {s}.suggestion_clicks") == [(S1, 1)]
    assert _rows(clean_history_tables, "SELECT suggestion_id::text FROM {s}.messages WHERE id=%s", done["message_id"]) == [(S1,)]

    # 自己打字提問：沒有計次、沒有歸因
    typed = _events(client.post("/api/chat", json={"question": "自己打的問題"}))[-1]
    assert _rows(clean_history_tables, "SELECT count(*) FROM {s}.suggestion_clicks") == [(1,)]
    assert _rows(clean_history_tables, "SELECT suggestion_id FROM {s}.messages WHERE id=%s", typed["message_id"]) == [(None,)]

    # 同一顆再點一次：同一天同一列加一
    client.post("/api/chat", json={"question": "再點一次", "suggestion_id": S1})
    assert _rows(clean_history_tables, "SELECT clicks FROM {s}.suggestion_clicks") == [(2,)]


def test_the_stats_tables_hold_only_ids_and_counts_never_text_or_people(clean_history_tables):
    columns = dict(_rows(
        clean_history_tables,
        "SELECT column_name, data_type FROM information_schema.columns WHERE table_schema=%s AND table_name='suggestion_clicks'",
        TEST_SCHEMA))
    assert columns == {"day": "date", "suggestion_id": "uuid", "clicks": "integer"}


def test_feedback_on_an_answer_that_started_from_a_suggestion_is_credited_to_it(clean_history_tables, cited):
    client = _client()
    done = _events(client.post("/api/chat", json={"question": "出差報帳要附什麼？", "suggestion_id": S1}))[-1]
    typed = _events(client.post("/api/chat", json={"question": "自己打的問題"}))[-1]
    assert client.put(f"/api/messages/{done['message_id']}/feedback", json={"rating": "helpful"}).status_code == 200
    assert client.put(f"/api/messages/{typed['message_id']}/feedback", json={"rating": "not_helpful"}).status_code == 200
    assert _rows(clean_history_tables, "SELECT suggestion_id::text, rating FROM {s}.answer_feedback WHERE suggestion_id IS NOT NULL") == [(S1, "helpful")]
    assert suggestion_store.stats_for([S1, S2]) == {S1: {"clicks": 1, "good": 1, "bad": 0}}
    assert suggestion_store.summary(7) == {"clicks": 1, "distinct": 1, "helpful": 1, "not_helpful": 0}


def test_stats_survive_deleting_the_conversation(clean_history_tables, cited):
    client = _client()
    events = _events(client.post("/api/chat", json={"question": "出差報帳要附什麼？", "suggestion_id": S1}))
    done = events[-1]
    client.put(f"/api/messages/{done['message_id']}/feedback", json={"rating": "helpful"})
    conversation_id = next(e["id"] for e in events if e["type"] == "conversation")
    assert client.delete(f"/api/conversations/{conversation_id}").status_code == 200
    assert suggestion_store.stats_for([S1]) == {S1: {"clicks": 1, "good": 1, "bad": 0}}


def test_chat_rejects_a_malformed_suggestion_id(clean_history_tables, fake_network):
    assert _client().post("/api/chat", json={"question": "問題", "suggestion_id": "not-a-uuid"}).status_code == 422
    assert _rows(clean_history_tables, "SELECT count(*) FROM {s}.conversations") == [(0,)]


def test_a_failing_click_counter_does_not_block_the_question(clean_history_tables, cited, monkeypatch):
    def boom(_id):
        raise RuntimeError("db down")

    monkeypatch.setattr(suggestion_store, "record_click", boom)
    events = _events(_client().post("/api/chat", json={"question": "出差報帳要附什麼？", "suggestion_id": S1}))
    assert events[-1]["type"] == "done"
    assert _rows(clean_history_tables, "SELECT suggestion_id FROM {s}.messages WHERE role='assistant'") == [(None,)], "沒記到點擊就不歸因"


def test_ranking_uses_clicks_and_feedback_from_the_last_30_days_only(clean_history_tables):
    suggestion_store.record_click(S1)
    cur = clean_history_tables.cursor()
    cur.execute(f"INSERT INTO {TEST_SCHEMA}.suggestion_clicks (day, suggestion_id, clicks) VALUES (current_date - 45, %s, 99)", (S2,))
    assert suggestion_store.stats_for([S1, S2]) == {S1: {"clicks": 1, "good": 0, "bad": 0}}, "超過 30 天的不算進排序"
    assert suggestion_store.stats_for([]) == {}


def test_old_click_counts_are_purged_after_90_days(clean_history_tables):
    cur = clean_history_tables.cursor()
    cur.execute(f"INSERT INTO {TEST_SCHEMA}.suggestion_clicks (day, suggestion_id, clicks) VALUES (current_date - 91, %s, 3), (current_date - 10, %s, 3)", (S1, S2))
    retention.run_once()
    assert _rows(clean_history_tables, "SELECT suggestion_id::text FROM {s}.suggestion_clicks") == [(S2,)]


def test_admin_stats_show_suggestion_numbers_without_any_question_text(clean_history_tables, cited):
    client = _client()
    done = _events(client.post("/api/chat", json={"question": "出差報帳要附什麼？", "suggestion_id": S1}))[-1]
    client.put(f"/api/messages/{done['message_id']}/feedback", json={"rating": "not_helpful"})
    response = _admin().get("/api/admin/stats?days=7")
    assert response.status_code == 200
    assert response.json()["suggestions"] == {"clicks": 1, "distinct": 1, "helpful": 0, "not_helpful": 1}
    assert "出差報帳" not in response.text


def test_suggestion_ids_are_not_exposed_in_the_conversation_history(clean_history_tables, cited):
    client = _client()
    events = _events(client.post("/api/chat", json={"question": "出差報帳要附什麼？", "suggestion_id": S1}))
    conversation_id = next(e["id"] for e in events if e["type"] == "conversation")
    messages = client.get(f"/api/conversations/{conversation_id}").json()["messages"]
    assert all("suggestion_id" not in message for message in messages)


# ───────────── 查看原文（V1-S6-11）─────────────

def test_view_source_returns_the_document_for_the_person_and_keeps_nothing(clean_history_tables, fake_network, caplog):
    fake_network.documents[(CID, "r1")] = {"title": "出差報帳規定", "content": "出差回來七天內要報帳，單據包含車票與住宿發票。"}
    with caplog.at_level(logging.DEBUG):
        response = _client().get("/api/sources/document", params={"collection_id": CID, "ref": "r1"})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "title": "出差報帳規定", "collection_key": "出差規定", "content": "出差回來七天內要報帳，單據包含車票與住宿發票。",
        "truncated": False, "total_chars": 23,
    }
    request = fake_network.calls(f"/v1/me/collections/{CID}/documents/r1")[0]
    assert request["headers"]["authorization"] == "Bearer ASSERT-1" and request["headers"]["x-system-key"] == "rag-key"
    assert "七天內要報帳" not in caplog.text
    for table in ("conversations", "messages", "query_audit", "suggestion_clicks"):
        assert _rows(clean_history_tables, f"SELECT count(*) FROM {{s}}.{table}") == [(0,)], table


def test_view_source_handles_references_with_slashes_and_chinese(clean_history_tables, fake_network):
    ref = "規章/出差 報帳#1"
    fake_network.documents[(CID, ref)] = {"title": "T", "content": "內容"}
    response = _client().get("/api/sources/document", params={"collection_id": CID, "ref": ref})
    assert response.status_code == 200 and response.json()["content"] == "內容"


def test_view_source_cuts_very_long_documents_and_says_so(clean_history_tables, fake_network, monkeypatch):
    monkeypatch.setattr(config, "source_max_chars", 1000)
    fake_network.documents[(CID, "long")] = {"title": "長文件", "content": "字" * 2500}
    data = _client().get("/api/sources/document", params={"collection_id": CID, "ref": "long"}).json()
    assert len(data["content"]) == 1000 and data["truncated"] is True and data["total_chars"] == 2500


def test_view_source_says_not_found_for_missing_or_forbidden_without_telling_which(clean_history_tables, fake_network):
    client = _client()
    missing = client.get("/api/sources/document", params={"collection_id": CID, "ref": "nope"})
    fake_network.document_status = 403
    forbidden = client.get("/api/sources/document", params={"collection_id": CID, "ref": "r1"})
    fake_network.document_status = 404
    hidden = client.get("/api/sources/document", params={"collection_id": CID, "ref": "r1"})
    assert missing.status_code == forbidden.status_code == hidden.status_code == 404
    assert missing.json() == forbidden.json() == hidden.json()


def test_view_source_reports_rag_trouble_as_a_plain_503_and_validates_input(clean_history_tables, fake_network):
    client = _client()
    fake_network.documents[(CID, "r1")] = {"title": "T", "content": "C"}
    fake_network.document_status = 500
    response = client.get("/api/sources/document", params={"collection_id": CID, "ref": "r1"})
    assert response.status_code == 503 and "原文" in response.json()["detail"]
    assert client.get("/api/sources/document", params={"collection_id": "not-a-uuid", "ref": "r1"}).status_code == 422
    assert client.get("/api/sources/document", params={"collection_id": CID}).status_code == 422
    assert client.get("/api/sources/document", params={"collection_id": CID, "ref": ""}).status_code == 422
    assert TestClient(app).get("/api/sources/document", params={"collection_id": CID, "ref": "r1"}).status_code == 401


def test_rag_client_maps_document_failures(fake_network):
    fake_network.documents[(CID, "r1")] = {"title": "T", "content": "C"}
    assert asyncio.run(rag_client.document(AMY, CID, "r1"))["content"] == "C"
    fake_network.iam_status = 500
    with pytest.raises(rag_client.RagUnavailable):
        asyncio.run(rag_client.document(AMY, CID, "r1"))
    fake_network.iam_status = 200
    fake_network.document_status = 404
    with pytest.raises(rag_client.RagNotFound):
        asyncio.run(rag_client.document(AMY, CID, "r1"))


def test_citations_carry_what_view_source_needs(clean_history_tables, cited):
    events = _events(_client().post("/api/chat", json={"question": "出差報帳要附什麼？"}))
    citation = next(e for e in events if e["type"] == "citations")["items"][0]
    assert citation["collection_id"] == CID and citation["external_ref"] == "r1"
    conversation_id = next(e["id"] for e in events if e["type"] == "conversation")
    stored = conversation_store.get_conversation(conversation_id, AMY)["messages"][-1]["sources"][0]
    assert stored["collection_id"] == CID and stored["external_ref"] == "r1", "從歷史重新載入也能查看原文"
    assert "content" not in stored and len(stored["snippet"]) <= 200, "存的出處只有片段，不是整份文件"


# ───────────── 上線前檢查 ─────────────

def test_preflight_suggestions_check_explains_each_situation(clean_history_tables, fake_network, monkeypatch):
    def check():
        data = _admin().get("/api/admin/preflight").json()
        return next(item for item in data["checks"] if item["id"] == "suggestions")

    empty = check()
    assert empty["status"] == "warn" and "RAG_SUGGEST_LLM_URL" in empty["detail"] and "不受影響" in empty["detail"]

    fake_network.suggestions = [_item(S1, "出差報帳要附哪些單據？"), _item(S2, "請假怎麼申請？")]
    ok = check()
    assert ok["status"] == "ok" and "2 則" in ok["detail"] and "出差" not in ok["detail"]

    fake_network.suggestions_status = 500
    assert check()["status"] == "warn"

    monkeypatch.setattr(config, "suggestions_enabled", False)
    off = check()
    assert off["status"] == "ok" and "關閉" in off["detail"]
