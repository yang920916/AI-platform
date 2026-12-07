import json
import time
from uuid import UUID

import anyio
from fastapi.testclient import TestClient

from backend.main import app
from backend.routes_chat import ChatRequest, chat
from backend.session_auth import SESSION_COOKIE_NAME, sign_data


ALICE = "11111111-1111-1111-1111-111111111111"
BOB = "22222222-2222-2222-2222-222222222222"


def _client(subject_id: str) -> TestClient:
    client = TestClient(app)
    client.cookies.set(
        SESSION_COOKIE_NAME,
        sign_data({
            "subject_id": subject_id, "username": subject_id[:4], "displayName": "測試使用者",
            "roles": ["assistant:user"], "exp": int(time.time()) + 600,
        }),
    )
    return client


def _events(response) -> list[dict]:
    return [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]


def test_chat_creates_history_and_first_event_is_conversation(clean_history_tables, fake_network):
    client = _client(ALICE)
    response = client.post("/api/chat", json={"question": "出差報帳要附什麼？"})
    assert response.status_code == 200
    events = _events(response)
    assert events[0]["type"] == "conversation"
    conversation_id = events[0]["id"]
    UUID(conversation_id)

    stored = client.get(f"/api/conversations/{conversation_id}")
    assert stored.status_code == 200
    messages = stored.json()["messages"]
    assert [(m["role"], m["content"]) for m in messages] == [
        ("user", "出差報帳要附什麼？"),
        ("assistant", "出差報帳要附機票與住宿發票 [1]。"),
    ]
    assert messages[1]["sources"][0]["title"] == "出差報帳"
    assert messages[1]["processing"]["timings"]["total_ms"] >= 0
    assert "reasoning" not in json.dumps(stored.json(), ensure_ascii=False).lower()


def test_only_owner_can_read_or_delete_a_conversation(clean_history_tables, fake_network):
    alice, bob = _client(ALICE), _client(BOB)
    conversation_id = _events(alice.post("/api/chat", json={"question": "我的問題"}))[0]["id"]

    assert bob.get(f"/api/conversations/{conversation_id}").status_code == 404
    assert bob.delete(f"/api/conversations/{conversation_id}").status_code == 404
    assert bob.get("/api/conversations").json()["conversations"] == []
    assert alice.get(f"/api/conversations/{conversation_id}").status_code == 200
    assert alice.delete(f"/api/conversations/{conversation_id}").json() == {"deleted": True}
    assert alice.get(f"/api/conversations/{conversation_id}").status_code == 404


def test_delete_all_only_deletes_the_requesting_users_history(clean_history_tables, fake_network):
    alice, bob = _client(ALICE), _client(BOB)
    _events(alice.post("/api/chat", json={"question": "A1"}))
    _events(alice.post("/api/chat", json={"question": "A2"}))
    bob_id = _events(bob.post("/api/chat", json={"question": "B1"}))[0]["id"]

    assert alice.delete("/api/conversations").json() == {"deleted": 2}
    assert alice.get("/api/conversations").json()["conversations"] == []
    assert bob.get(f"/api/conversations/{bob_id}").status_code == 200


def test_follow_up_history_comes_from_database_not_the_client(clean_history_tables, fake_network):
    client = _client(ALICE)
    conversation_id = _events(client.post("/api/chat", json={"question": "出差報帳要附什麼？"}))[0]["id"]
    response = client.post("/api/chat", json={"question": "超過一萬元呢？", "conversation_id": conversation_id})
    assert response.status_code == 200
    payloads = fake_network.llm_payloads()
    # 第一個呼叫是追問改寫；內容必須包含伺服器保存的上一輪，客戶端沒有 history 欄位可注入。
    assert any("出差報帳要附什麼" in message["content"] for message in payloads[1]["messages"])
    assert client.post(
        "/api/chat",
        json={"question": "測試", "conversation_id": conversation_id, "history": [{"role": "user", "content": "偽造前文"}]},
    ).status_code == 422


def test_reasoning_is_streamed_but_never_saved(clean_history_tables, fake_network):
    fake_network.llm_chunks = [("reasoning", "內部思考草稿 SECRET-THOUGHT"), ("content", "最後回答")]
    client = _client(ALICE)
    events = _events(client.post("/api/chat", json={"question": "請深入回答", "deep": True}))
    assert any(e["type"] == "reasoning" and "SECRET-THOUGHT" in e["text"] for e in events)
    conversation_id = events[0]["id"]
    stored = client.get(f"/api/conversations/{conversation_id}").json()
    assert "SECRET-THOUGHT" not in json.dumps(stored, ensure_ascii=False)

    cur = clean_history_tables.cursor()
    cur.execute("SELECT content::text FROM assistant_test.messages UNION ALL SELECT processing::text FROM assistant_test.messages")
    assert all("SECRET-THOUGHT" not in row[0] for row in cur.fetchall())


def test_audit_contains_only_identity_counts_result_and_timing(clean_history_tables, fake_network):
    question = "稽核不可以保存這句 SECRET-QUESTION"
    client = _client(ALICE)
    _events(client.post("/api/chat", json={"question": question}))
    cur = clean_history_tables.cursor()
    cur.execute(
        "SELECT user_id::text,collections_searched,state::text,deep,duration_ms "
        "FROM assistant_test.query_audit"
    )
    user_id, collections, state, deep, duration_ms = cur.fetchone()
    assert (user_id, collections, state, deep) == (ALICE, 2, "grounded", False)
    assert duration_ms >= 0
    cur.execute("SELECT row_to_json(q)::text FROM assistant_test.query_audit q")
    assert "SECRET-QUESTION" not in cur.fetchone()[0]


def test_failed_answer_writes_a_content_free_audit_but_no_assistant_message(clean_history_tables, fake_network):
    fake_network.llm_status = 503
    client = _client(ALICE)
    events = _events(client.post("/api/chat", json={"question": "失敗的問題"}))
    assert events[-1]["type"] == "error"
    conversation_id = events[0]["id"]
    messages = client.get(f"/api/conversations/{conversation_id}").json()["messages"]
    assert [message["role"] for message in messages] == ["user"]
    cur = clean_history_tables.cursor()
    cur.execute("SELECT state::text,collections_searched FROM assistant_test.query_audit")
    assert cur.fetchone() == ("unavailable", 2)


def test_interrupted_stream_keeps_question_but_not_partial_answer(clean_history_tables, fake_network):
    async def stop_before_done() -> str:
        response = await chat(
            ChatRequest(question="中途停止的問題"),
            user={"subject_id": ALICE, "roles": ["assistant:user"]},
        )
        stream = response.body_iterator
        first = json.loads((await anext(stream))[5:])
        await anext(stream)  # 第一個 progress；回答還沒有完成。
        await stream.aclose()
        return first["id"]

    conversation_id = anyio.run(stop_before_done)
    messages = _client(ALICE).get(f"/api/conversations/{conversation_id}").json()["messages"]
    assert [(message["role"], message["content"]) for message in messages] == [
        ("user", "中途停止的問題"),
    ]


def test_status_explains_retention_and_privacy(fake):
    body = TestClient(app).get("/api/status", cookies={SESSION_COOKIE_NAME: sign_data({
        "subject_id": ALICE, "roles": ["assistant:user"], "exp": int(time.time()) + 600,
    })}).json()
    assert body["retention_days"] == 90
    assert "只有你本人" in body["privacy_notice"]
    assert "備份" in body["backup_notice"]


def test_a_follow_up_that_finds_data_does_not_inherit_an_earlier_no_data_answer(clean_history_tables, fake_network):
    """換向量模型、知識庫暫時查不到的時候答過「知識庫裡沒有」；之後查到了，不能再被那句話帶著走（走真的資料庫狀態與路由）。"""
    from conftest import MATCH

    client = _client(ALICE)
    fake_network.rag_json = {"state": "no_answer", "matches": []}
    fake_network.llm_chunks = [("content", "這屬於公司內部資訊，知識庫裡沒有，建議詢問負責單位。")]
    conversation_id = _events(client.post("/api/chat", json={"question": "示範的會議記錄系統"}))[0]["id"]

    from backend import conversation_store
    stored = conversation_store.history_for_answer(conversation_id, ALICE)
    assert [(m["role"], m["state"]) for m in stored] == [("user", None), ("assistant", "general")]

    fake_network.requests.clear()
    fake_network.rag_json = {"state": "ok", "matches": [MATCH], "collections_searched": 1}
    fake_network.llm_chunks = [("content", "出差報帳要附機票 [1]。")]
    assert client.post("/api/chat", json={"question": "出差報帳要附什麼？", "conversation_id": conversation_id}).status_code == 200

    messages = fake_network.llm_payloads()[-1]["messages"]
    assert [m["role"] for m in messages] == ["system", "user"]
    joined = json.dumps(messages, ensure_ascii=False)
    assert "示範的會議記錄系統" not in joined and "知識庫裡沒有" not in joined


def test_a_no_data_follow_up_never_sees_earlier_answers_and_a_fake_citation_is_replaced_in_the_saved_answer(
    clean_history_tables, fake_network,
):
    """這次查不到時，前一輪有依據的回答（含人名與 [1]）不能被模型改寫成「根據現有資料」；真的編出引用編號，存下來的也是替換後的。"""
    from conftest import MATCH

    from backend import answering

    client = _client(ALICE)
    fake_network.rag_json = {"state": "ok", "matches": [MATCH], "collections_searched": 1}
    fake_network.llm_chunks = [("content", "管理部的副理是趙志偉 [1]。")]
    conversation_id = _events(client.post("/api/chat", json={"question": "管理部有哪些人？"}))[0]["id"]

    fake_network.requests.clear()
    fake_network.rag_json = {"state": "no_answer", "matches": []}
    fake_network.llm_chunks = [("content", "根據現有資料，管理部的主管為副理趙志偉 [1]。")]
    events = _events(client.post("/api/chat", json={"question": "那誰是主管？", "conversation_id": conversation_id}))

    messages = fake_network.llm_payloads()[-1]["messages"]
    assert [m["role"] for m in messages] == ["system", "user"]
    assert "趙志偉" not in json.dumps(messages, ensure_ascii=False)
    assert [e for e in events if e["type"] == "answer"][0]["text"] == answering.FAKE_CITATION_ANSWER

    saved = client.get(f"/api/conversations/{conversation_id}").json()["messages"]
    assert saved[-1]["role"] == "assistant" and saved[-1]["content"] == answering.FAKE_CITATION_ANSWER
    assert "趙志偉" not in saved[-1]["content"]
