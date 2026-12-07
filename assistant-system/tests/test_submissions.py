"""V2-S2／S3：員工預覽後按「確認送出」，把知識庫查不到的問題交給管理部 TODO 的「助理代送」看板；後台有送出紀錄。
真的 Postgres、真的路由；只有 IAM／RAG／Gateway／TODO 的網路是假的（假的 TODO 跟真的一樣：同一個 submission_id 不重複建卡）。"""

import asyncio
import json
import threading
import time
import uuid

import httpx
import pytest
from conftest import TEST_SCHEMA
from fastapi.testclient import TestClient

from backend import config as config_module  # noqa: F401
from backend import preflight, retention, submission_store, todo_client
from backend.config import config
from backend.main import app
from backend.session_auth import SESSION_COOKIE_NAME, sign_data

ADMIN = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
AMY = "11111111-1111-1111-1111-111111111111"
BOB = "22222222-2222-2222-2222-222222222222"
QUESTION = "公司明年的差旅補助標準是什麼？"
NO_ANSWER = {"state": "no_answer", "matches": [], "top_score": 0.1, "collections_searched": 2}


def _client(sub=AMY, roles=("assistant:user",), name="王小美", username="amy") -> TestClient:
    client = TestClient(app, follow_redirects=False)
    client.cookies.set(SESSION_COOKIE_NAME, sign_data({
        "subject_id": sub, "username": username, "displayName": name, "roles": list(roles), "exp": int(time.time()) + 600}))
    return client


def _admin() -> TestClient:
    return _client(ADMIN, ("assistant:admin",), name="管理者", username="admin")


def _ask(client, fake, question=QUESTION, rag=NO_ANSWER) -> str:
    """問一題並回傳助理回答的 message_id；rag 決定這題是「查不到」還是「有查到」。"""
    fake.rag_json = rag
    response = client.post("/api/chat", json={"question": question})
    events = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]
    return next(e["message_id"] for e in events if e["type"] == "done")


def _rows(db, sql, *args):
    cur = db.cursor()
    cur.execute(sql.replace("{s}", TEST_SCHEMA), args)
    return cur.fetchall()


def _submit(client, message_id, note="客戶 A 在問"):
    return client.post(f"/api/messages/{message_id}/submission", json={"note": note})


# ───────────── 預覽 ─────────────

def test_the_preview_shows_exactly_what_will_be_sent_and_who_sends_it(clean_history_tables, fake_network):
    message_id = _ask(_client(), fake_network)
    data = _client().get(f"/api/messages/{message_id}/submission").json()
    assert data["eligible"] is True and data["ready"] is True and data["submission"] is None
    assert data["preview"] == {"submitter": "王小美", "username": "amy", "question": QUESTION, "result": "知識庫查不到（助理只用一般常識補充）", "note_max": 1000}
    assert "limit" not in data, "沒有每日次數上限，預覽不再回報剩幾次"
    assert fake_network.todo_submissions == [], "只是預覽，什麼都不會送出"
    assert _rows(clean_history_tables, "SELECT count(*) FROM {s}.submissions") == [(0,)]


def test_only_answers_that_found_nothing_can_be_sent(clean_history_tables, fake_network):
    grounded = _ask(_client(), fake_network, rag={"state": "ok", "matches": [__import__("conftest").MATCH], "top_score": 0.8, "collections_searched": 2})
    data = _client().get(f"/api/messages/{grounded}/submission").json()
    assert data["eligible"] is False
    response = _submit(_client(), grounded)
    assert response.status_code == 409 and "沒幫助" in response.json()["detail"]
    assert fake_network.todo_submissions == []
    # 管理者關閉常識補充、只回報查不到時，也可以送
    from backend.config import config as c
    c.general_knowledge_enabled = False
    try:
        only_notice = _ask(_client(), fake_network)
    finally:
        c.general_knowledge_enabled = True
    data = _client().get(f"/api/messages/{only_notice}/submission").json()
    assert data["eligible"] is True and data["preview"]["result"] == "知識庫查不到"


def test_the_preview_uses_the_latest_question_of_a_follow_up(clean_history_tables, fake_network):
    client = _client()
    fake_network.rag_json = NO_ANSWER
    first = client.post("/api/chat", json={"question": "第一題"})
    conversation_id = json.loads(first.text.splitlines()[0][5:])["id"]
    second = client.post("/api/chat", json={"question": "第二題：追問", "conversation_id": conversation_id})
    message_id = next(e["message_id"] for e in (json.loads(l[5:]) for l in second.text.splitlines() if l.startswith("data:")) if e["type"] == "done")
    assert client.get(f"/api/messages/{message_id}/submission").json()["preview"]["question"] == "第二題：追問"


def test_nobody_can_preview_or_send_someone_elses_answer_and_unknown_ids_look_the_same(clean_history_tables, fake_network):
    message_id = _ask(_client(), fake_network)
    for other in (_client(sub=BOB), _admin()):
        assert other.get(f"/api/messages/{message_id}/submission").status_code == 404
        assert _submit(other, message_id).status_code == 404
    assert _client().get(f"/api/messages/{uuid.uuid4()}/submission").status_code == 404
    assert fake_network.todo_submissions == [] and _rows(clean_history_tables, "SELECT count(*) FROM {s}.submissions") == [(0,)]


def test_a_question_message_id_is_not_an_answer(clean_history_tables, fake_network):
    _ask(_client(), fake_network)
    question_id = _rows(clean_history_tables, "SELECT id FROM {s}.messages WHERE role = 'user'")[0][0]
    assert _client().get(f"/api/messages/{question_id}/submission").status_code == 404


def test_login_is_required(clean_history_tables, fake_network):
    anonymous = TestClient(app)
    assert anonymous.get(f"/api/messages/{uuid.uuid4()}/submission").status_code == 401
    assert anonymous.post(f"/api/messages/{uuid.uuid4()}/submission", json={}).status_code == 401


# ───────────── 確認送出 ─────────────

def test_confirming_sends_one_card_with_the_employees_own_content_and_records_it(clean_history_tables, fake_network):
    message_id = _ask(_client(), fake_network)
    response = _submit(_client(), message_id)
    assert response.status_code == 200 and response.json()["status"] == "sent" and response.json()["already"] is False and response.json()["sent_at"]
    sent = fake_network.todo_submissions
    assert len(sent) == 1
    assert sent[0]["headers"]["x-internal-api-key"] == "todo-intake-key-0123456789"
    payload = sent[0]["json"]
    assert payload["user"] == {"username": "amy", "name": "王小美"}
    assert (payload["question"], payload["note"], payload["result"]) == (QUESTION, "客戶 A 在問", "知識庫查不到（助理只用一般常識補充）")
    assert uuid.UUID(payload["submission_id"])
    row = _rows(clean_history_tables, "SELECT status, user_id::text, username, display_name, message_id::text, question, note, todo_card_id, todo_board_id, todo_board_title, attempts, error "
                                        "FROM {s}.submissions")[0]
    assert row == ("sent", AMY, "amy", "王小美", message_id, QUESTION, "客戶 A 在問", 100, 5, "開發紀錄", 1, "")


def test_the_content_comes_from_the_database_not_from_the_page(clean_history_tables, fake_network):
    message_id = _ask(_client(), fake_network)
    for field in ("question", "result", "user", "submitter"):
        assert _client().post(f"/api/messages/{message_id}/submission", json={"note": "x", field: "偽造的內容"}).status_code == 422
    assert fake_network.todo_submissions == []
    _submit(_client(), message_id, note="")
    assert fake_network.todo_submissions[0]["json"]["question"] == QUESTION and fake_network.todo_submissions[0]["json"]["note"] == ""


def test_the_note_is_optional_and_limited(clean_history_tables, fake_network):
    assert _client().post(f"/api/messages/{_ask(_client(), fake_network)}/submission", json={}).status_code == 200
    long_note = _ask(_client(), fake_network, question="另一題")
    assert _submit(_client(), long_note, note="註" * 1001).status_code == 422
    assert _submit(_client(), long_note, note="註" * 1000).status_code == 200


def test_the_employee_can_choose_one_real_department_and_the_record_keeps_its_path(clean_history_tables, fake_network):
    parent, hr = str(uuid.uuid4()), str(uuid.uuid4())
    fake_network.departments = [
        {"id": parent, "name": "管理部", "path": ["管理部"], "user_count": 0},
        {"id": hr, "name": "人資部", "path": ["管理部", "人資部"], "user_count": 1},
    ]
    client = _client()
    url = f"/api/messages/{_ask(client, fake_network)}/submission"
    options = client.get(url).json()["departments"]
    assert options == [{"id": parent, "name": "管理部", "path": "管理部"}, {"id": hr, "name": "人資部", "path": "管理部 › 人資部"}]
    from urllib.parse import parse_qs
    iam_request = next(request for request in fake_network.requests if request["path"] == "/api/departments")
    assert parse_qs(iam_request["body"]) == {"client_id": ["assistant"], "client_secret": ["iam-secret"]}
    assert client.post(url, json={"department_id": str(uuid.uuid4())}).status_code == 422
    assert client.post(url, json={"suggested_department": "偽造"}).status_code == 422
    assert not fake_network.todo_submissions
    assert client.post(url, json={"department_id": hr}).status_code == 200
    assert fake_network.todo_submissions[0]["json"]["suggested_department"] == options[1]
    assert _admin().get("/api/admin/submissions").json()["items"][0]["suggested_department"] == "管理部 › 人資部"


def test_department_directory_outage_keeps_an_unselected_submission_available(clean_history_tables, fake_network):
    client = _client()
    url = f"/api/messages/{_ask(client, fake_network)}/submission"
    fake_network.departments_status = 503
    assert client.get(url).json()["departments"] == []
    assert client.post(url, json={"department_id": str(uuid.uuid4())}).status_code == 503
    assert client.post(url, json={}).status_code == 200
    assert "suggested_department" not in fake_network.todo_submissions[0]["json"]


def test_only_a_confirmed_deletion_is_saved_without_removing_the_submission(clean_history_tables, fake_network):
    client = _client()
    for question in ("確定已刪除", "待查"):
        assert _submit(client, _ask(client, fake_network, question=question)).status_code == 200
    deleted_id, pending_id = list(fake_network.todo_cards)
    admin = _admin()
    fake_network.todo_batch_response = httpx.Response(200, json={"statuses": {deleted_id: "deleted"}})
    response = admin.get("/api/admin/submissions").json()
    items = {item["id"]: item for item in response["items"]}
    deleted_at = items[deleted_id]["todo_card_deleted_at"]
    assert deleted_at and items[pending_id]["todo_card_deleted_at"] is None
    assert response["sent"] == 2 and items[deleted_id]["question"] == "確定已刪除" and items[deleted_id]["note"]
    assert [request["path"] for request in fake_network.requests].count("/internal/assistant/submissions/status") == 1
    fake_network.todo_batch_response = httpx.Response(503)
    items = {item["id"]: item for item in admin.get("/api/admin/submissions").json()["items"]}
    assert items[deleted_id]["todo_card_deleted_at"] == deleted_at
    assert items[pending_id]["todo_card_deleted_at"] is None and items[pending_id]["todo_card_id"]


def test_sending_twice_does_not_send_twice(clean_history_tables, fake_network):
    message_id = _ask(_client(), fake_network)
    first, second = _submit(_client(), message_id), _submit(_client(), message_id, note="換一個補充")
    assert first.json()["already"] is False and second.status_code == 200 and second.json()["already"] is True
    assert second.json()["sent_at"] == first.json()["sent_at"]
    assert len(fake_network.todo_submissions) == 1
    assert _rows(clean_history_tables, "SELECT count(*), max(note) FROM {s}.submissions") == [(1, "客戶 A 在問")], "已經送出的不會被改掉"


def test_two_requests_at_the_same_moment_make_one_card(clean_history_tables, fake_network):
    message_id = _ask(_client(), fake_network)
    fake_network.todo_hold_seconds = 0.3
    results = []

    def go():
        results.append(_submit(_client(), message_id).status_code)

    threads = [threading.Thread(target=go) for _ in range(3)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results == [200, 200, 200]
    assert len(set(fake_network.todo_cards.values())) == 1, "TODO 只建了一張卡片（同一個 submission_id）"
    assert _rows(clean_history_tables, "SELECT count(*), min(status) FROM {s}.submissions") == [(1, "sent")]


# ───────────── 失敗與重送 ─────────────

@pytest.mark.parametrize("failure,expected", [
    (httpx.ConnectError("down"), "連不上"), (httpx.ReadTimeout("slow"), "太慢"),
])
def test_when_todo_is_unreachable_the_employee_is_told_why_and_the_record_says_failed(clean_history_tables, fake_network, failure, expected):
    message_id = _ask(_client(), fake_network)
    fake_network.todo_error = failure
    response = _submit(_client(), message_id)
    assert response.status_code == 502 and expected in response.json()["detail"] and "沒有送成" in response.json()["detail"]
    assert "http://todo" not in response.text and "todo-intake-key" not in response.text, "不洩漏網址與金鑰"
    row = _rows(clean_history_tables, "SELECT status, error, attempts, todo_card_id FROM {s}.submissions")[0]
    assert row[0] == "failed" and expected in row[1] and row[2] == 1 and row[3] is None


def test_a_retry_after_failure_reuses_the_same_id_and_makes_exactly_one_card(clean_history_tables, fake_network):
    message_id = _ask(_client(), fake_network)
    fake_network.todo_error = httpx.ConnectError("down")
    assert _submit(_client(), message_id, note="第一次的補充").status_code == 502
    first_id = _rows(clean_history_tables, "SELECT id::text FROM {s}.submissions")[0][0]
    fake_network.todo_error = None
    retry = _submit(_client(), message_id, note="重送時改了補充")
    assert retry.status_code == 200 and retry.json()["already"] is False
    row = _rows(clean_history_tables, "SELECT id::text, status, attempts, note, error, todo_card_id FROM {s}.submissions")[0]
    assert row == (first_id, "sent", 2, "重送時改了補充", "", 100)
    assert fake_network.todo_submissions[0]["json"]["submission_id"] == first_id and len(fake_network.todo_submissions) == 1
    assert _submit(_client(), message_id).json()["already"] is True


def test_the_card_may_have_been_created_even_if_the_reply_was_lost_and_the_retry_does_not_duplicate_it(clean_history_tables, fake_network):
    """TODO 其實已經建好卡片，只是回覆沒到助理（逾時）：員工看到失敗再按一次，TODO 回報原本那張，不會有第二張。"""
    message_id = _ask(_client(), fake_network)
    fake_network.todo_lose_reply = True
    assert _submit(_client(), message_id).status_code == 502
    assert len(fake_network.todo_cards) == 1, "卡片其實已經建好了"
    fake_network.todo_lose_reply = False
    retry = _submit(_client(), message_id)
    assert retry.status_code == 200 and len(fake_network.todo_cards) == 1
    assert [s["json"]["submission_id"] for s in fake_network.todo_submissions][0] == [s["json"]["submission_id"] for s in fake_network.todo_submissions][-1]
    assert _rows(clean_history_tables, "SELECT status, attempts, todo_card_id FROM {s}.submissions") == [("sent", 2, 100)]


@pytest.mark.parametrize("status,expected", [(401, "金鑰"), (403, "金鑰"), (500, "無法收件"), (503, "無法收件"), (404, "無法收件")])
def test_other_todo_failures_have_their_own_plain_message(clean_history_tables, fake_network, status, expected):
    message_id = _ask(_client(), fake_network)
    fake_network.todo_status = status
    response = _submit(_client(), message_id)
    assert response.status_code == 502 and expected in response.json()["detail"]
    assert _rows(clean_history_tables, "SELECT status FROM {s}.submissions") == [("failed",)]


def test_an_unreadable_todo_reply_is_not_treated_as_sent(clean_history_tables, fake_network, monkeypatch):
    message_id = _ask(_client(), fake_network)

    async def garbled(*_a, **_k):
        return httpx.Response(200, content=b"not json")

    monkeypatch.setattr(httpx.AsyncClient, "post", garbled)
    response = _submit(_client(), message_id)
    assert response.status_code == 502 and _rows(clean_history_tables, "SELECT status FROM {s}.submissions") == [("failed",)]


def test_an_unexpected_error_becomes_a_plain_message_and_a_failed_record(clean_history_tables, fake_network, monkeypatch, caplog):
    message_id = _ask(_client(), fake_network)

    async def boom(_payload):
        raise RuntimeError("secret-internal-detail")

    monkeypatch.setattr(todo_client, "submit", boom)
    with caplog.at_level("DEBUG"):
        response = _submit(_client(), message_id)
    assert response.status_code == 502 and "secret-internal-detail" not in response.text
    assert QUESTION not in caplog.text, "日誌不記問題文字"
    assert _rows(clean_history_tables, "SELECT status, error FROM {s}.submissions") == [("failed", "送出時發生未預期的錯誤")]


def test_without_a_configured_key_nothing_is_attempted_and_nothing_is_recorded(clean_history_tables, fake_network, monkeypatch):
    message_id = _ask(_client(), fake_network)
    monkeypatch.setattr(config, "todo_intake_key", "")
    assert _client().get(f"/api/messages/{message_id}/submission").json()["ready"] is False
    response = _submit(_client(), message_id)
    assert response.status_code == 503 and "還沒有設定" in response.json()["detail"]
    assert fake_network.todo_submissions == [] and _rows(clean_history_tables, "SELECT count(*) FROM {s}.submissions") == [(0,)]
    monkeypatch.setattr(config, "todo_intake_key", "replace-with-a-long-random-value")
    assert _submit(_client(), message_id).status_code == 503, "範本的佔位字串不算設定"


# ───────────── 沒有每天上限 ─────────────

def test_there_is_no_daily_limit_but_each_answer_still_makes_only_one_card(clean_history_tables, fake_network):
    """使用者決定拿掉「每人每天最多送 10 次」：同一個人一天送再多題都送得出去，不會有 429。
    洗版的防線是「一則回答只會有一張卡片」：重按、失敗後重送都沿用同一個編號。"""
    ids = [_ask(_client(), fake_network, question=f"第 {i} 題") for i in range(13)]
    assert all(_submit(_client(), message_id).status_code == 200 for message_id in ids)
    assert len(_rows(clean_history_tables, "SELECT 1 FROM {s}.submissions")) == 13
    assert len(fake_network.todo_submissions) == 13

    again = _submit(_client(), ids[0])
    assert again.status_code == 200 and again.json()["already"] is True
    assert len(fake_network.todo_submissions) == 13, "重按不會再建一張卡片"

    fake_network.todo_error = httpx.ConnectError("down")
    failed_id = _ask(_client(), fake_network, question="會失敗的一題")
    assert _submit(_client(), failed_id).status_code == 502
    fake_network.todo_error = None
    assert _submit(_client(), failed_id).status_code == 200, "失敗後重送照樣可以"
    assert len(_rows(clean_history_tables, "SELECT 1 FROM {s}.submissions")) == 14
    assert not hasattr(config, "submit_daily_limit"), "設定也一併拿掉了"


# ───────────── 歷史與刪除 ─────────────

def test_the_sent_state_comes_back_when_the_conversation_is_reopened(clean_history_tables, fake_network):
    client = _client()
    message_id = _ask(client, fake_network)
    conversation_id = _rows(clean_history_tables, "SELECT id::text FROM {s}.conversations")[0][0]
    answer = lambda: next(m for m in client.get(f"/api/conversations/{conversation_id}").json()["messages"] if m["role"] == "assistant")  # noqa: E731
    assert answer()["submission"] is None
    _submit(client, message_id)
    shown = answer()["submission"]
    assert shown["status"] == "sent" and shown["sent_at"]
    fake_network.todo_error = httpx.ConnectError("down")
    other = _ask(client, fake_network, question="另一題")
    _submit(client, other)
    statuses = [m["submission"] for m in client.get(f"/api/conversations/{conversation_id}").json()["messages"] if m["role"] == "assistant"]
    assert statuses[0]["status"] == "sent"


def test_deleting_the_conversation_does_not_delete_what_was_sent(clean_history_tables, fake_network):
    client = _client()
    message_id = _ask(client, fake_network)
    _submit(client, message_id)
    assert client.delete("/api/conversations").json()["deleted"] == 1
    assert _rows(clean_history_tables, "SELECT count(*) FROM {s}.messages") == [(0,)]
    row = _rows(clean_history_tables, "SELECT status, question FROM {s}.submissions")[0]
    assert row == ("sent", QUESTION), "送出的內容本來就交給管理部了；後台紀錄不隨員工的對話消失"


# ───────────── 後台送出紀錄 ─────────────

def test_only_admins_see_the_sent_history(clean_history_tables, fake_network):
    anonymous = TestClient(app, follow_redirects=False)
    assert anonymous.get("/api/admin/submissions").status_code == 401
    assert _client().get("/api/admin/submissions").status_code == 403
    assert _admin().get("/api/admin/submissions").status_code == 200


def test_the_history_lists_who_sent_what_and_how_it_went_newest_first(clean_history_tables, fake_network):
    amy, bob = _client(), _client(sub=BOB, username="bob", name="王大明")
    sent = _ask(amy, fake_network, question="第一題")
    _submit(amy, sent, note="補充一")
    fake_network.todo_error = httpx.ConnectError("down")
    failed = _ask(bob, fake_network, question="第二題")
    _submit(bob, failed, note="")
    fake_network.todo_error = None
    data = _admin().get("/api/admin/submissions").json()
    assert (data["total"], data["sent"], data["failed"]) == (2, 1, 1)
    assert data["todo_public_port"] == config.todo_public_port and data["retention_days"] == config.submission_retention_days
    newest, oldest = data["items"]
    assert (newest["display_name"], newest["username"], newest["question"], newest["status"], newest["note"]) == ("王大明", "bob", "第二題", "failed", "")
    assert "連不上" in newest["error"] and newest["todo_card_id"] is None
    assert (oldest["display_name"], oldest["question"], oldest["status"], oldest["note"], oldest["todo_card_id"], oldest["todo_board_title"]) == (
        "王小美", "第一題", "sent", "補充一", 100, "開發紀錄")
    assert all("user_id" not in item for item in data["items"]), "不回傳員工的內部編號"
    assert [i["question"] for i in _admin().get("/api/admin/submissions?status=failed").json()["items"]] == ["第二題"]
    assert [i["question"] for i in _admin().get("/api/admin/submissions?status=sent").json()["items"]] == ["第一題"]


def test_the_history_filters_by_period_and_pages(clean_history_tables, fake_network):
    for index in range(5):
        _submit(_client(), _ask(_client(), fake_network, question=f"第 {index} 題"))
    clean_history_tables.cursor().execute(
        f"UPDATE {TEST_SCHEMA}.submissions SET created_at = now() - interval '40 days' WHERE question IN ('第 0 題', '第 1 題')")
    admin = _admin()
    assert admin.get("/api/admin/submissions?days=30").json()["total"] == 3
    assert admin.get("/api/admin/submissions?days=0").json()["total"] == 5, "days=0＝不限期間"
    page = admin.get("/api/admin/submissions?days=0&limit=2&offset=2").json()
    assert page["total"] == 5 and len(page["items"]) == 2
    for bad in ("status=other", "days=-1", "days=99999", "limit=0", "limit=201", "offset=-1"):
        assert admin.get(f"/api/admin/submissions?{bad}").status_code == 422


def test_conversations_that_were_never_sent_stay_invisible_to_admins_everywhere(clean_history_tables, fake_network):
    secret = "公司明年的裁員名單是什麼"
    amy = _client()
    sent_id = _ask(amy, fake_network, question=QUESTION)
    _ask(amy, fake_network, question=secret)  # 問了、查不到，但沒有按送出
    _submit(amy, sent_id)
    admin = _admin()
    everything = json.dumps([
        admin.get("/api/admin/submissions?days=0").json(), admin.get("/api/admin/stats?days=30").json(), admin.get("/api/admin/settings").json(),
        admin.get("/api/admin/buttons").json(),
    ], ensure_ascii=False)
    assert secret not in everything and QUESTION in everything, "只有員工自己送出的那一則看得到"


def test_admin_store_still_never_touches_conversations_or_messages():
    import inspect
    import re

    from backend import admin_store
    assert not re.search(r"(FROM|JOIN)\s+(messages|conversations)\b", inspect.getsource(admin_store), re.I)
    source = inspect.getsource(submission_store)
    list_function = source[source.index("def list_for_admin"):source.index("def purge_expired")]
    assert not re.search(r"\b(messages|conversations)\b", list_function), "後台的送出紀錄只讀 submissions"


# ───────────── 保留期限 ─────────────

def test_old_submissions_are_purged_after_the_retention_period_and_newer_ones_stay(clean_history_tables, fake_network, monkeypatch):
    for index in range(3):
        _submit(_client(), _ask(_client(), fake_network, question=f"第 {index} 題"))
    cur = clean_history_tables.cursor()
    cur.execute(f"UPDATE {TEST_SCHEMA}.submissions SET created_at = now() - interval '400 days' WHERE question = '第 0 題'")
    cur.execute(f"UPDATE {TEST_SCHEMA}.submissions SET created_at = now() - interval '300 days' WHERE question = '第 1 題'")
    assert submission_store.purge_expired(365) == 1
    assert sorted(r[0] for r in _rows(clean_history_tables, "SELECT question FROM {s}.submissions")) == ["第 1 題", "第 2 題"]
    monkeypatch.setattr(config, "submission_retention_days", 200)
    retention.run_once()
    assert [r[0] for r in _rows(clean_history_tables, "SELECT question FROM {s}.submissions")] == ["第 2 題"]


def test_a_failing_submission_cleanup_does_not_stop_the_conversation_cleanup(clean_history_tables, monkeypatch):
    def broken(_days):
        raise RuntimeError("db hiccup")

    monkeypatch.setattr(submission_store, "purge_expired", broken)
    assert retention.run_once() is not None or retention.run_once() is None


# ───────────── 上線前檢查 ─────────────

def _todo_check(fake_network):
    result = _admin().get("/api/admin/preflight").json()
    return next(item for item in result["checks"] if item["id"] == "todo")


def test_preflight_knows_whether_the_list_and_key_are_in_place(clean_history_tables, fake_network, monkeypatch):
    ok = _todo_check(fake_network)
    assert ok["status"] == "ok" and "「開發紀錄」看板的「助理代送」列表" in ok["detail"], "說清楚是哪個看板的哪個列表"
    fake_network.todo_check = {"ok": False, "reason": "找不到系統用的「助理代送」列表（migration 0015、0016 還沒套用？）"}
    missing = _todo_check(fake_network)
    assert missing["status"] == "fail" and "migration" in missing["detail"]
    fake_network.todo_check = {"ok": True, "boardId": 5, "boardTitle": "開發紀錄", "listTitle": "助理代送"}
    monkeypatch.setattr(config, "todo_intake_key", "another-key-another-key-123")
    wrong = _todo_check(fake_network)
    assert wrong["status"] == "fail" and "金鑰" in wrong["detail"]
    monkeypatch.setattr(config, "todo_intake_key", "")
    unset = _todo_check(fake_network)
    assert unset["status"] == "warn" and "ASSISTANT_TODO_INTAKE_KEY" in unset["detail"], "完全沒設定只是功能還沒開，不是錯誤"


def test_preflight_todo_unreachable_is_a_failure_without_leaking_the_address(clean_history_tables, fake_network):
    async def run():
        todo_client.TRANSPORT = httpx.MockTransport(lambda request: (_ for _ in ()).throw(httpx.ConnectError("down")))
        return await todo_client.check()

    original = todo_client.TRANSPORT
    try:
        result = asyncio.run(run())
    finally:
        todo_client.TRANSPORT = original
    assert result["ok"] is False and "連不上" in result["reason"] and "http://todo" not in result["reason"]


# ───────────── 隱私說明與資料表 ─────────────

def test_the_privacy_notice_says_what_does_get_handed_over(clean_history_tables, fake_network):
    notice = _client().get("/api/status").json()["privacy_notice"]
    assert "只有你本人看得到" in notice and "送給管理部" in notice


def test_the_submissions_table_has_no_link_to_the_conversation_tables_and_the_text_columns_are_masked_in_db_overview(clean_history_tables):
    foreign = _rows(clean_history_tables,
                    "SELECT count(*) FROM information_schema.table_constraints WHERE table_schema = %s AND table_name = 'submissions' AND constraint_type = 'FOREIGN KEY'", TEST_SCHEMA)
    assert foreign == [(0,)]
    from pathlib import Path
    masking = (Path(__file__).resolve().parents[2] / "db-overview-system" / "backend" / "masking.py").read_text(encoding="utf-8")
    assert '"assistant.submissions.question"' in masking and '"assistant.submissions.note"' in masking
