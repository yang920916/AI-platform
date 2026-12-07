"""V1-S2-04：員工對回答按「有幫助／沒幫助」。真的 Postgres、真的路由；只有 IAM／RAG／Gateway 的網路是假的。"""

import json
import time
import uuid

from conftest import TEST_SCHEMA
from fastapi.testclient import TestClient

from backend import conversation_store
from backend.main import app
from backend.session_auth import SESSION_COOKIE_NAME, sign_data

ALICE = "11111111-1111-1111-1111-111111111111"
BOB = "22222222-2222-2222-2222-222222222222"


def _client(subject_id: str) -> TestClient:
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE_NAME, sign_data({
        "subject_id": subject_id, "username": subject_id[:4], "displayName": "測試", "roles": ["assistant:user"],
        "exp": int(time.time()) + 600,
    }))
    return client


def _ask(client, question="出差報帳要附什麼？", deep=False):
    events = [json.loads(line[5:]) for line in client.post("/api/chat", json={"question": question, "deep": deep}).text.splitlines()
              if line.startswith("data:")]
    done = next(e for e in events if e["type"] == "done")
    conversation_id = next(e["id"] for e in events if e["type"] == "conversation")
    return conversation_id, done


def _assistant_message(client, conversation_id):
    return next(m for m in client.get(f"/api/conversations/{conversation_id}").json()["messages"] if m["role"] == "assistant")


def _rows(db, sql, *args):
    cur = db.cursor()
    cur.execute(sql, args)
    return cur.fetchall()


def test_done_event_carries_the_id_of_the_saved_answer(clean_history_tables, fake_network):
    alice = _client(ALICE)
    conversation_id, done = _ask(alice)
    assert done["message_id"] == _assistant_message(alice, conversation_id)["id"]
    uuid.UUID(done["message_id"])


def test_rating_an_answer_can_be_changed_and_taken_back(clean_history_tables, fake_network):
    alice = _client(ALICE)
    conversation_id, done = _ask(alice)
    url = f"/api/messages/{done['message_id']}/feedback"
    assert _assistant_message(alice, conversation_id)["feedback"] is None

    assert alice.put(url, json={"rating": "helpful"}).json() == {"feedback": "helpful"}
    assert _assistant_message(alice, conversation_id)["feedback"] == "helpful"
    assert alice.put(url, json={"rating": "not_helpful"}).status_code == 200
    assert _assistant_message(alice, conversation_id)["feedback"] == "not_helpful"
    assert len(_rows(clean_history_tables, f"SELECT * FROM {TEST_SCHEMA}.answer_feedback")) == 1, "每則回答只有一筆，不會越按越多"
    assert alice.put(url, json={"rating": None}).json() == {"feedback": None}
    assert _assistant_message(alice, conversation_id)["feedback"] is None
    assert _rows(clean_history_tables, f"SELECT * FROM {TEST_SCHEMA}.answer_feedback") == []


def test_the_rating_remembers_the_answers_state_and_whether_it_was_deep(clean_history_tables, fake_network):
    alice = _client(ALICE)
    _, done = _ask(alice, deep=True)
    alice.put(f"/api/messages/{done['message_id']}/feedback", json={"rating": "helpful"})
    row = _rows(clean_history_tables, f"SELECT rating,state::text AS state,deep FROM {TEST_SCHEMA}.answer_feedback")[0]
    assert (row[0], row[1], row[2]) == ("helpful", "grounded", True)


def test_only_the_owner_can_rate_and_only_assistant_answers(clean_history_tables, fake_network):
    alice, bob = _client(ALICE), _client(BOB)
    conversation_id, done = _ask(alice)
    own_question = next(m for m in alice.get(f"/api/conversations/{conversation_id}").json()["messages"] if m["role"] == "user")
    assert bob.put(f"/api/messages/{done['message_id']}/feedback", json={"rating": "helpful"}).status_code == 404, "別人的回答一律 404"
    assert alice.put(f"/api/messages/{own_question['id']}/feedback", json={"rating": "helpful"}).status_code == 404, "自己的問題不能評價"
    assert alice.put(f"/api/messages/{uuid.uuid4()}/feedback", json={"rating": "helpful"}).status_code == 404
    assert _rows(clean_history_tables, f"SELECT * FROM {TEST_SCHEMA}.answer_feedback") == []
    # Bob 自己的回答互不影響：Alice 的評價不會出現在 Bob 的畫面上
    bob_conversation, bob_done = _ask(bob)
    alice.put(f"/api/messages/{done['message_id']}/feedback", json={"rating": "not_helpful"})
    assert _assistant_message(bob, bob_conversation)["feedback"] is None


def test_bad_requests_are_refused(clean_history_tables, fake_network):
    alice = _client(ALICE)
    _, done = _ask(alice)
    url = f"/api/messages/{done['message_id']}/feedback"
    assert alice.put(url, json={"rating": "great"}).status_code == 422
    assert alice.put(url, json={"rating": "helpful", "comment": "寫了一堆字"}).status_code == 422, "只收評價，不收文字"
    assert alice.put(url, json={}).status_code == 422
    assert alice.put("/api/messages/not-a-uuid/feedback", json={"rating": "helpful"}).status_code == 422
    assert TestClient(app).put(url, json={"rating": "helpful"}).status_code == 401


def test_feedback_table_has_no_text_columns(clean_history_tables):
    columns = {name: kind for name, kind in _rows(
        clean_history_tables,
        "SELECT column_name, data_type FROM information_schema.columns WHERE table_schema=%s AND table_name='answer_feedback'",
        TEST_SCHEMA)}
    assert set(columns) == {"message_id", "user_id", "rating", "state", "deep", "created_at", "updated_at", "suggestion_id"}
    assert [name for name, kind in columns.items() if kind == "text"] == ["rating"], "唯一的文字欄位是兩個固定值之一的評價"


def test_deleting_a_conversation_keeps_the_count_but_old_feedback_expires(clean_history_tables, fake_network):
    alice = _client(ALICE)
    conversation_id, done = _ask(alice)
    alice.put(f"/api/messages/{done['message_id']}/feedback", json={"rating": "helpful"})
    assert alice.delete(f"/api/conversations/{conversation_id}").status_code == 200
    assert len(_rows(clean_history_tables, f"SELECT * FROM {TEST_SCHEMA}.answer_feedback")) == 1, "計數不含內容，不跟著對話消失"
    assert alice.put(f"/api/messages/{done['message_id']}/feedback", json={"rating": "not_helpful"}).status_code == 404, "對話沒了就不能再評價"

    cur = clean_history_tables.cursor()
    cur.execute(f"UPDATE {TEST_SCHEMA}.answer_feedback SET updated_at = now() - interval '91 days'")
    assert conversation_store.purge_expired_conversations(90) == 0
    assert _rows(clean_history_tables, f"SELECT * FROM {TEST_SCHEMA}.answer_feedback") == [], "超過保留天數的回饋一併清除"


def test_recent_feedback_survives_the_retention_sweep(clean_history_tables, fake_network):
    alice = _client(ALICE)
    _, done = _ask(alice)
    alice.put(f"/api/messages/{done['message_id']}/feedback", json={"rating": "helpful"})
    conversation_store.purge_expired_conversations(90)
    assert len(_rows(clean_history_tables, f"SELECT * FROM {TEST_SCHEMA}.answer_feedback")) == 1
