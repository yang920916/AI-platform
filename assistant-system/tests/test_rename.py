"""V4-S2：員工改自己對話的名稱。真的 Postgres、真的路由；只有 IAM／RAG／Gateway 的網路是假的。"""

import json
import time

import pytest
from conftest import TEST_SCHEMA
from fastapi.testclient import TestClient

from backend import conversation_store
from backend.main import app
from backend.session_auth import SESSION_COOKIE_NAME, sign_data

ALICE = "11111111-1111-1111-1111-111111111111"
BOB = "22222222-2222-2222-2222-222222222222"
UNKNOWN = "99999999-9999-9999-9999-999999999999"


def _client(subject_id: str = ALICE) -> TestClient:
    client = TestClient(app, follow_redirects=False)
    client.cookies.set(SESSION_COOKIE_NAME, sign_data({
        "subject_id": subject_id, "username": subject_id[:4], "displayName": "測試", "roles": ["assistant:user"],
        "exp": int(time.time()) + 600,
    }))
    return client


def _ask(client, question="出公差報帳要怎麼報？", conversation_id=None) -> str:
    payload = {"question": question}
    if conversation_id:
        payload["conversation_id"] = conversation_id
    events = [json.loads(line[5:]) for line in client.post("/api/chat", json=payload).text.splitlines() if line.startswith("data:")]
    return next(e["id"] for e in events if e["type"] == "conversation")


def _rename(client, conversation_id, title):
    return client.patch(f"/api/conversations/{conversation_id}", json={"title": title})


def _rows(db, sql, *args):
    cur = db.cursor()
    cur.execute(sql.replace("{s}", TEST_SCHEMA), args)
    return cur.fetchall()


def _titles(client) -> list[str]:
    return [item["title"] for item in client.get("/api/conversations").json()["conversations"]]


def test_rename_changes_only_the_title_and_the_list_shows_it(clean_history_tables, fake_network):
    alice = _client()
    conversation_id = _ask(alice)
    response = _rename(alice, conversation_id, "出差報帳流程")
    assert response.status_code == 200 and response.json() == {"id": conversation_id, "title": "出差報帳流程"}
    assert _titles(alice) == ["出差報帳流程"]
    assert alice.get(f"/api/conversations/{conversation_id}").json()["title"] == "出差報帳流程"


def test_rename_does_not_change_order_time_or_the_deletion_date(clean_history_tables, fake_network):
    alice = _client()
    older, newer = _ask(alice, "舊的問題"), _ask(alice, "新的問題")
    before = {item["id"]: item["updated_at"] for item in alice.get("/api/conversations").json()["conversations"]}
    assert [item["id"] for item in alice.get("/api/conversations").json()["conversations"]] == [newer, older]

    assert _rename(alice, older, "改過名的舊對話").status_code == 200
    after = alice.get("/api/conversations").json()["conversations"]
    assert [item["id"] for item in after] == [newer, older], "改名不會把對話搬到最上面"
    assert {item["id"]: item["updated_at"] for item in after} == before, "時間不變"

    # 自動刪除的日子也不變：90 天前的對話改了名，照樣到期被刪
    clean_history_tables.cursor().execute(f"UPDATE {TEST_SCHEMA}.conversations SET updated_at = now() - interval '91 days' WHERE id = %s", (older,))
    assert _rename(alice, older, "再改一次").status_code == 200
    assert conversation_store.purge_expired_conversations(90) == 1
    assert _rows(clean_history_tables, "SELECT id::text FROM {s}.conversations") == [(newer,)]


def test_the_name_is_cleaned_the_same_way_everywhere(clean_history_tables, fake_network):
    alice = _client()
    conversation_id = _ask(alice)
    assert _rename(alice, conversation_id, "   出差　報帳\n\t流程   ").json()["title"] == "出差 報帳 流程"
    assert _rename(alice, conversation_id, "控制\x00字元\x07拿掉").json()["title"] == "控制 字元 拿掉"
    assert _rename(alice, conversation_id, "🧾" * 60).status_code == 200, "長度以「字」算，不是以位元組算"
    assert conversation_store.clean_title(None) == "" and conversation_store.clean_title("  \n ") == ""


@pytest.mark.parametrize("title", ["", "   ", "\n\t", "\x00\x01"])
def test_blank_names_are_refused_and_the_old_name_stays(clean_history_tables, fake_network, title):
    alice = _client()
    conversation_id = _ask(alice, "原本的問題")
    response = _rename(alice, conversation_id, title)
    assert response.status_code == 422 and "1～60" in response.json()["detail"]
    assert _titles(alice) == ["原本的問題"]


def test_the_length_limit_is_60_characters(clean_history_tables, fake_network):
    alice = _client()
    conversation_id = _ask(alice)
    assert _rename(alice, conversation_id, "字" * 60).status_code == 200
    too_long = _rename(alice, conversation_id, "字" * 61)
    assert too_long.status_code == 422 and "1～60" in too_long.json()["detail"]
    assert _rename(alice, conversation_id, "字" * 201).status_code == 422, "請求本身太長也一樣被擋"
    assert _titles(alice) == ["字" * 60]
    assert conversation_store.rename_conversation(conversation_id, ALICE, "字" * 61) is None, "資料層是最後一道"


def test_only_the_owner_can_rename_and_everyone_else_just_gets_not_found(clean_history_tables, fake_network):
    alice, bob = _client(ALICE), _client(BOB)
    conversation_id = _ask(alice, "艾莉絲的問題")
    stolen = _rename(bob, conversation_id, "被改掉了")
    unknown = _rename(bob, UNKNOWN, "不存在")
    assert stolen.status_code == unknown.status_code == 404 and stolen.json() == unknown.json()
    assert _titles(alice) == ["艾莉絲的問題"]
    assert _rename(alice, "not-a-uuid", "x").status_code == 422
    assert TestClient(app).patch(f"/api/conversations/{conversation_id}", json={"title": "x"}).status_code == 401
    assert _client().patch(f"/api/conversations/{conversation_id}", json={"title": "x", "extra": 1}).status_code == 422
    assert _client().patch(f"/api/conversations/{conversation_id}", json={}).status_code == 422


def test_a_later_question_never_overwrites_the_name(clean_history_tables, fake_network):
    alice = _client()
    conversation_id = _ask(alice, "第一個問題")
    _rename(alice, conversation_id, "我取的名字")
    _ask(alice, "第二個問題", conversation_id)
    assert _titles(alice) == ["我取的名字"]


def test_renaming_leaves_messages_feedback_and_audit_alone(clean_history_tables, fake_network):
    alice = _client()
    conversation_id = _ask(alice)
    tables = ("messages", "query_audit", "answer_feedback")
    before = {name: _rows(clean_history_tables, f"SELECT count(*) FROM {{s}}.{name}") for name in tables}
    messages_before = _rows(clean_history_tables, "SELECT id::text, content FROM {s}.messages ORDER BY created_at, id")
    _rename(alice, conversation_id, "改名")
    assert {name: _rows(clean_history_tables, f"SELECT count(*) FROM {{s}}.{name}") for name in tables} == before
    assert _rows(clean_history_tables, "SELECT id::text, content FROM {s}.messages ORDER BY created_at, id") == messages_before


def test_the_name_stays_private_the_admin_stats_never_include_it(clean_history_tables, fake_network):
    alice = _client()
    conversation_id = _ask(alice)
    _rename(alice, conversation_id, "給人資的祕密名稱")
    admin = _client("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
    admin.cookies.set(SESSION_COOKIE_NAME, sign_data({
        "subject_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "username": "admin", "displayName": "管理者", "roles": ["assistant:admin"],
        "exp": int(time.time()) + 600,
    }))
    stats = admin.get("/api/admin/stats?days=7")
    assert stats.status_code == 200 and "祕密名稱" not in stats.text
    assert "祕密名稱" not in admin.get("/api/admin/submissions?days=0").text
