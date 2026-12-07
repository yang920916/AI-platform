"""V1-S5-02／03：校準回放（用真實問題試算「查不到」的門檻）與可在管理頁調整的門檻設定。
被測的回放、試算、路由、設定都是真的；只有 IAM／RAG 的網路是假的（每題的分數由測試決定）。"""

import asyncio
import json
import logging
import time

import pytest
from conftest import TEST_SCHEMA
from fastapi.testclient import TestClient

from backend import admin_store, rag_client, replay, routes_admin, settings_runtime
from backend.config import config
from backend.main import app
from backend.session_auth import SESSION_COOKIE_NAME, sign_data

ADMIN = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
SECRET = "公司明年的裁員名單"


@pytest.fixture(autouse=True)
def restore_settings(monkeypatch):
    for key in settings_runtime.KEYS:
        monkeypatch.setattr(config, key, getattr(config, key))


def _client(sub=ADMIN, roles=("assistant:admin",)) -> TestClient:
    client = TestClient(app, follow_redirects=False)
    client.cookies.set(SESSION_COOKIE_NAME, sign_data({
        "subject_id": sub, "username": "x", "displayName": "測試", "roles": list(roles), "exp": int(time.time()) + 600}))
    return client


def _row(index, expect, score, error=None):
    return {"index": index, "expect": expect, "error": error, "top_score": score, "top_keyword_score": None}


# ───────────── 試算 ─────────────

POSITIVE = [0.82, 0.74, 0.66, 0.48]
NEGATIVE = [0.52, 0.31, None, 0.22]


def _dataset():
    rows = [_row(i, "answer", s) for i, s in enumerate(POSITIVE)]
    rows += [_row(10 + i, "no_answer", s) for i, s in enumerate(NEGATIVE)]
    return rows


def test_sweep_counts_each_threshold_and_a_score_equal_to_it_counts_as_answered():
    summary = replay.summarize(_dataset())
    by_threshold = {row["threshold"]: row for row in summary["sweep"]}
    assert len(summary["sweep"]) == 20 and by_threshold[0.0]["threshold"] == 0.0 and by_threshold[0.95]["threshold"] == 0.95
    low = by_threshold[0.45]
    assert (low["found"], low["missed"], low["wrongly_answered"], low["correctly_declined"]) == (4, 0, 1, 3)
    assert (low["recall"], low["false_answer_rate"]) == (1.0, 0.25)
    mid = by_threshold[0.55]
    assert (mid["found"], mid["wrongly_answered"], mid["recall"], mid["false_answer_rate"]) == (3, 0, 0.75, 0.0)
    assert by_threshold[0.5]["wrongly_answered"] == 1 and by_threshold[0.5]["found"] == 3
    assert by_threshold[0.7]["found"] == 2 and by_threshold[0.95]["found"] == 0
    exact = replay.summarize([_row(0, "answer", 0.5)] * 1)["sweep"]
    assert [row["found"] for row in exact if row["threshold"] in (0.5, 0.55)] == [1, 0], "分數剛好等於門檻算查得到"
    assert by_threshold[0.0]["wrongly_answered"] == 3, "完全沒有查到任何資料（沒有分數）的題目，任何門檻都算沒答"


def test_the_suggestion_balances_recall_against_wrong_answers_and_prefers_the_safer_tie():
    summary = replay.summarize(_dataset())
    suggested = summary["suggested"]
    # 0.45、0.55、0.60、0.65 的「召回率減誤答率」同樣是 0.75，取最高的 0.65：公司規定答錯比查不到更糟。
    assert suggested["threshold"] == 0.65 and (suggested["recall"], suggested["false_answer_rate"]) == (0.75, 0.0)
    assert summary["counts"] == {"total": 8, "errors": 0, "should_answer": 4, "should_not_answer": 4, "unlabelled": 0}
    assert summary["score_range"]["should_answer"] == {"min": 0.48, "median": 0.7, "max": 0.82}
    assert summary["score_range"]["should_not_answer"] == {"min": 0.22, "median": 0.31, "max": 0.52}


def test_no_suggestion_without_enough_labelled_questions_and_errors_are_left_out():
    few = [_row(0, "answer", 0.8), _row(1, "answer", 0.7), _row(2, "no_answer", 0.3), _row(3, "no_answer", 0.2)]
    assert replay.summarize(few)["suggested"] is None
    enough = _dataset() + [_row(20, None, 0.9), _row(21, "answer", None, error="知識庫暫時連不上")]
    summary = replay.summarize(enough)
    assert summary["suggested"] is not None
    assert summary["counts"] == {"total": 10, "errors": 1, "should_answer": 4, "should_not_answer": 4, "unlabelled": 1}
    assert replay.summarize([])["suggested"] is None and replay.summarize([_row(0, None, 0.5)])["sweep"][0]["recall"] is None


# ───────────── 回放 ─────────────

def _fake_query(scores, calls, delay=0.0, fail_on=()):
    state = {"now": 0, "peak": 0}

    async def query(user_id, text, *, min_score=rag_client.USE_CONFIGURED):
        calls.append((user_id, text, min_score))
        state["now"] += 1
        state["peak"] = max(state["peak"], state["now"])
        try:
            await asyncio.sleep(delay)
            if text in fail_on:
                raise rag_client.RagUnavailable("知識庫暫時連不上")
            score = scores.get(text)
            if score is None:
                return rag_client.RagResult(state="no_answer")
            source = rag_client.Source(1, "c", "規章", "rag-system", "出差報帳", [], [], "內容", score, None, 0.4, "both")
            return rag_client.RagResult(state="ok", sources=[source], top_score=score, top_keyword_score=0.4, query_ms=12.0)
        finally:
            state["now"] -= 1
    return query, state


def test_replay_asks_without_a_threshold_cleans_the_query_and_keeps_the_order(monkeypatch):
    calls = []
    query, _ = _fake_query({"管理部": 0.8, "特休": 0.6}, calls)
    monkeypatch.setattr(rag_client, "query", query)
    monkeypatch.setattr(config, "rag_min_score", 0.9)  # 設定的門檻不能影響回放
    result = asyncio.run(replay.run(ADMIN, [replay.Item("請問什麼是管理部？", "answer"), replay.Item("特休", None), replay.Item("不存在的東西", "no_answer")]))
    assert [(c[1], c[2]) for c in calls] == [("管理部", None), ("特休", None), ("不存在的東西", None)], "用跟回答時一樣的清理、而且不設門檻"
    assert {c[0] for c in calls} == {ADMIN}
    assert [(r["index"], r["expect"], r["top_score"]) for r in result["items"]] == [(0, "answer", 0.8), (1, None, 0.6), (2, "no_answer", None)]
    assert result["items"][0]["best"] == {"title": "出差報帳", "collection_key": "規章", "match_type": "both"}
    assert result["items"][2]["state"] == "no_answer" and result["items"][2]["best"] is None


def test_replay_runs_a_few_at_a_time_and_one_failure_does_not_stop_the_rest(monkeypatch):
    calls = []
    query, state = _fake_query({f"問題{i}": 0.5 for i in range(12)}, calls, delay=0.02, fail_on={"問題3"})
    monkeypatch.setattr(rag_client, "query", query)
    result = asyncio.run(replay.run(ADMIN, [replay.Item(f"問題{i}", "answer") for i in range(12)]))
    assert state["peak"] <= replay.CONCURRENCY == 3
    errors = [r for r in result["items"] if r["error"]]
    assert [r["index"] for r in errors] == [3] and "連不上" in errors[0]["error"]
    assert result["counts"]["errors"] == 1 and sum(1 for r in result["items"] if r["top_score"] == 0.5) == 11


# ───────────── 路由 ─────────────

def _post(client, questions):
    return client.post("/api/admin/replay", json={"questions": questions})


def test_only_admins_can_replay(fake_network):
    assert _post(TestClient(app), [{"text": "x"}]).status_code == 401
    assert _post(_client("u", ("assistant:user",)), [{"text": "x"}]).status_code == 403


@pytest.mark.parametrize("body", [
    {"questions": []}, {"questions": [{"text": ""}]}, {"questions": [{"text": "x" * 801}]},
    {"questions": [{"text": "好", "expect": "maybe"}]}, {"questions": [{"text": "好", "note": "多的欄位"}]},
    {"questions": [{"text": "好"}] * 101}, {"questions": "不是清單"}, {"extra": 1, "questions": [{"text": "好"}]}, {},
])
def test_bad_replay_requests_are_refused(fake_network, body):
    assert _client().post("/api/admin/replay", json=body).status_code == 422


def test_a_list_of_only_blank_questions_is_refused_and_a_missing_rag_connection_is_explained(fake_network, monkeypatch):
    assert _post(_client(), [{"text": "   "}]).status_code == 400
    monkeypatch.setattr(config, "rag_system_key", "")
    refused = _post(_client(), [{"text": "好"}])
    assert refused.status_code == 503 and "知識庫連線" in refused.json()["detail"]


def test_a_replay_that_takes_too_long_is_cut_off_with_a_clear_message(fake_network, monkeypatch):
    async def slow(user_id, items):
        await asyncio.sleep(5)
    monkeypatch.setattr(routes_admin.replay, "run", slow)
    monkeypatch.setattr(routes_admin, "REPLAY_DEADLINE_SECONDS", 0.05)
    response = _post(_client(), [{"text": "好"}])
    assert response.status_code == 504 and "減少題數" in response.json()["detail"]


def test_the_real_http_path_never_sends_the_configured_threshold(fake_network, monkeypatch):
    monkeypatch.setattr(config, "rag_min_score", 0.5)
    response = _post(_client(), [{"text": "出差報帳要附什麼", "expect": "answer"}])
    assert response.status_code == 200 and response.json()["items"][0]["top_score"] == 0.82
    assert response.json()["items"][0]["top_keyword_score"] is None or isinstance(response.json()["items"][0]["top_keyword_score"], float)
    body = json.loads(fake_network.calls("/v1/me/query")[0]["body"])
    assert "min_score" not in body and body["keyword"] is True


def test_a_replay_leaves_nothing_behind_and_never_echoes_or_logs_the_questions(clean_history_tables, fake_network, caplog):
    with caplog.at_level(logging.DEBUG):
        response = _post(_client(), [{"text": SECRET, "expect": "no_answer"}, {"text": "出差報帳要附什麼", "expect": "answer"}])
    assert response.status_code == 200
    assert SECRET not in response.text and "出差報帳要附什麼" not in response.text, "回傳只用順序對應，不回傳問題文字"
    assert SECRET not in caplog.text and "出差報帳" not in caplog.text
    cur = clean_history_tables.cursor()
    for table in ("conversations", "messages", "query_audit", "answer_feedback", "settings"):
        cur.execute(f"SELECT count(*) FROM {TEST_SCHEMA}.{table}")
        assert cur.fetchone()[0] == 0, table


# ───────────── 門檻設定 ─────────────

def test_the_threshold_can_be_set_applied_to_real_questions_and_switched_off(fake_network, monkeypatch):
    monkeypatch.setattr(config, "rag_min_score", None)
    admin = _client()
    assert admin.get("/api/admin/settings").json()["settings"]["rag_min_score"] == 0.0, "沒設門檻顯示 0"
    # 設定裡的門檻真的會被用在員工的提問上
    monkeypatch.setattr("backend.conversation_store.create_conversation", lambda user, question: "00000000-0000-0000-0000-000000000001")
    monkeypatch.setattr("backend.conversation_store.history_for_answer", lambda c, u: [])
    monkeypatch.setattr("backend.conversation_store.save_assistant_result", lambda *a, **k: True)
    monkeypatch.setattr("backend.conversation_store.save_audit", lambda *a, **k: None)
    monkeypatch.setattr("backend.admin_store.write_settings", lambda values, user: None)
    employee = _client("11111111-1111-1111-1111-111111111111", ("assistant:user",))
    assert admin.put("/api/admin/settings", json={"rag_min_score": 0.45}).json()["settings"]["rag_min_score"] == 0.45
    assert config.rag_min_score == 0.45
    employee.post("/api/chat", json={"question": "出差報帳要附什麼？"})
    assert json.loads(fake_network.calls("/v1/me/query")[-1]["body"])["min_score"] == 0.45
    assert admin.put("/api/admin/settings", json={"rag_min_score": 0}).json()["settings"]["rag_min_score"] == 0.0
    assert config.rag_min_score is None
    employee.post("/api/chat", json={"question": "再問一次出差報帳"})
    assert "min_score" not in json.loads(fake_network.calls("/v1/me/query")[-1]["body"])


@pytest.mark.parametrize("value", [1.5, -0.1, "high", 2])
def test_a_threshold_outside_0_to_1_is_refused(fake_network, value):
    assert _client().put("/api/admin/settings", json={"rag_min_score": value}).status_code == 422


def test_the_threshold_survives_a_restart_and_a_bad_stored_value_is_ignored(clean_history_tables, fake_network, monkeypatch):
    assert _client().put("/api/admin/settings", json={"rag_min_score": 0.42}).status_code == 200
    stored = admin_store.read_settings()
    assert stored["rag_min_score"] == 0.42
    monkeypatch.setattr(config, "rag_min_score", None)
    assert settings_runtime.load_from_db().get("rag_min_score") == 0.42 and config.rag_min_score == 0.42
    admin_store.write_settings({"rag_min_score": 0}, ADMIN)
    settings_runtime.load_from_db()
    assert config.rag_min_score is None, "存成 0 就是不設門檻"
    clean_history_tables.cursor().execute(f"UPDATE {TEST_SCHEMA}.settings SET value='7'::jsonb WHERE key='rag_min_score'")
    monkeypatch.setattr(config, "rag_min_score", 0.3)
    assert "rag_min_score" not in settings_runtime.load_from_db() and config.rag_min_score == 0.3, "壞掉的值被略過，不蓋掉現有設定"
