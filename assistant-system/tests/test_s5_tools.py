"""V1-S5-04／06／08／09／10：上線前檢查、模型思考檢查、答案品質回放（快答 vs 深入思考）。
真的 Postgres、真的路由、真的回答流程；只有 IAM／RAG／運算中心 Gateway 的網路是假的。"""

import asyncio
import json
import re
import shutil
import subprocess
import tempfile
import time
from collections import Counter
from pathlib import Path

import httpx
import pytest
from conftest import TEST_SCHEMA
from fastapi.testclient import TestClient

from backend import answer_replay, llm_client, preflight, rag_client, routes_admin, settings_runtime
from backend.config import config
from backend.limits import limiter
from backend.main import app
from backend.session_auth import SESSION_COOKIE_NAME, sign_data

ADMIN = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
USER = "11111111-1111-1111-1111-111111111111"


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    for key in settings_runtime.KEYS:
        monkeypatch.setattr(config, key, getattr(config, key))
    monkeypatch.setattr(llm_client, "REASONING_SEEN", Counter())
    monkeypatch.setattr(config, "self_check_enabled", False)


def _client(sub=USER, roles=("assistant:user",)) -> TestClient:
    client = TestClient(app, follow_redirects=False)
    client.cookies.set(SESSION_COOKIE_NAME, sign_data({
        "subject_id": sub, "username": "x", "displayName": "測試", "roles": list(roles), "exp": int(time.time()) + 600}))
    return client


def _admin() -> TestClient:
    return _client(ADMIN, ("assistant:admin",))


def _checks(response) -> dict:
    assert response.status_code == 200, response.text
    return {item["id"]: item for item in response.json()["checks"]}


def _stream(response) -> list[dict]:
    assert response.status_code == 200, response.text
    return [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]


def _count(db, table):
    cur = db.cursor()
    cur.execute(f"SELECT count(*) FROM {TEST_SCHEMA}.{table}")
    return cur.fetchone()[0]


# ───────────── 誰能用 ─────────────

@pytest.mark.parametrize("method,path,body", [
    ("get", "/api/admin/preflight", None),
    ("post", "/api/admin/probe-thinking", {}),
    ("post", "/api/admin/answer-replay", {"questions": [{"text": "x"}]}),
])
def test_only_admins_can_use_the_s5_tools(clean_history_tables, fake_network, method, path, body):
    kwargs = {"json": body} if body is not None else {}
    assert getattr(TestClient(app, follow_redirects=False), method)(path, **kwargs).status_code == 401
    assert getattr(_client(), method)(path, **kwargs).status_code == 403
    assert fake_network.calls("/v2/chat/completions") == [] and fake_network.calls("/v1/me/query") == []


# ───────────── 運算中心與知識庫清單的底層檢查 ─────────────

def test_check_gateway_reports_the_queue_and_each_kind_of_failure(fake_network):
    fake_network.gateway_tasks = [{"status": "queued"}, {"status": "queued"}, {"status": "running"}, {"status": "done"}]
    assert asyncio.run(llm_client.check_gateway()) == {"ok": True, "reason": "", "queued": 2, "running": 1}
    request = fake_network.calls("/v2/tasks")[0]
    assert request["headers"]["authorization"] == "Bearer sk-test" and request["method"] == "GET"

    fake_network.gateway_list_status = 401
    result = asyncio.run(llm_client.check_gateway())
    assert not result["ok"] and "金鑰" in result["reason"]
    fake_network.gateway_list_status = 500
    assert "500" in asyncio.run(llm_client.check_gateway())["reason"]
    fake_network.gateway_list_error = httpx.ConnectError("down")
    assert "連不上" in asyncio.run(llm_client.check_gateway())["reason"]
    fake_network.gateway_list_error = httpx.ReadTimeout("slow")
    assert "逾時" in asyncio.run(llm_client.check_gateway())["reason"]


def test_check_gateway_does_not_call_out_when_it_is_not_configured(fake_network, monkeypatch):
    monkeypatch.setattr(config, "llm_api_key", "")
    result = asyncio.run(llm_client.check_gateway())
    assert not result["ok"] and "ASSISTANT_GATEWAY_API_KEY" in result["reason"]
    assert fake_network.calls("/v2/tasks") == []


def test_list_collections_asks_as_the_person_and_maps_each_failure(fake_network):
    items = asyncio.run(rag_client.list_collections(ADMIN))
    assert items == [{
        "collection_key": "出差規定", "system": "rag-system", "folder_path": ["管理部", "規章"],
        "collection_id": "c-1", "origin_ref": "", "write_mode": "native", "document_count": 12,
    }]
    request = fake_network.calls("/v1/me/collections")[0]
    assert request["headers"]["authorization"] == "Bearer ASSERT-1" and request["headers"]["x-system-key"] == "rag-key"
    assert fake_network.calls("/api/session-marker")[0]["body"].count(ADMIN) == 1, "斷言是以這個人的身分換的"
    fake_network.collections_status = 401
    with pytest.raises(rag_client.RagUnavailable, match="拒絕"):
        asyncio.run(rag_client.list_collections(ADMIN))
    fake_network.collections_status = 500
    with pytest.raises(rag_client.RagUnavailable):
        asyncio.run(rag_client.list_collections(ADMIN))


# ───────────── 上線前檢查 ─────────────

def test_preflight_all_green_has_no_failures_and_never_shows_a_secret(clean_history_tables, fake_network, monkeypatch):
    monkeypatch.setenv("ASSISTANT_GATEWAY_SECRET", "fixed-secret")
    monkeypatch.setattr(config, "rag_min_score", 0.4)
    monkeypatch.setattr(llm_client, "REASONING_SEEN", Counter({"field:reasoning_content": 3}))
    fake_network.suggestions = [{"id": "s-1", "question": "出差報帳要附哪些單據？", "collection_id": "c-1", "external_ref": "r1", "title": "出差報帳"}]
    response = _admin().get("/api/admin/preflight")
    checks = _checks(response)
    assert {check["id"]: check["status"] for check in checks.values() if check["status"] != "manual"} == {
        "settings": "ok", "session_secret": "ok", "database": "ok", "gateway": "ok", "model": "ok", "priority": "ok",
        "collections": "ok", "rag_query": "ok", "suggestions": "ok", "todo": "ok", "threshold": "ok", "capacity": "ok", "thinking": "ok",
        "service": "ok",
    }
    assert response.json()["summary"] == {"ok": 14, "warn": 0, "fail": 0, "manual": 4}
    assert "1 則" in checks["suggestions"]["detail"] and "出差報帳要附" not in checks["suggestions"]["detail"], "只報數量，不洩漏問題文字"
    assert "出差規定" in checks["collections"]["detail"] and "1 個" in checks["collections"]["detail"]
    assert "field:reasoning_content×3" in checks["thinking"]["detail"]
    # 檢查本身不能把問題送到模型：只問了運算中心的任務清單。
    assert fake_network.calls("/v2/chat/completions") == []
    # 檢查用的是呼叫者自己的身分，查詢文字是固定的、不含公司資料，而且不設門檻（看得到原始分數）。
    query = json.loads(fake_network.calls("/v1/me/query")[0]["body"])
    assert query["query_text"] == "測試連線" and "min_score" not in query
    # 回傳裡絕不能出現金鑰、密碼或內網位址。
    text = response.text
    for secret in ("sk-test", "rag-key", "iam-secret", "http://gw", "http://rag", "http://iam", "test-secret", "assistant-test", "todo-intake-key", "http://todo"):
        assert secret not in text


def test_preflight_lists_what_a_person_must_still_confirm_by_hand(clean_history_tables, fake_network):
    checks = _checks(_admin().get("/api/admin/preflight"))
    manual = {key for key, item in checks.items() if item["status"] == "manual"}
    assert manual == {"manual_gateway_log", "manual_rag_open", "manual_permissions", "manual_roles"}
    assert "保存請求與回答內容" in checks["manual_gateway_log"]["detail"]


def test_preflight_names_the_missing_settings_without_showing_any_value(clean_history_tables, fake_network, monkeypatch):
    monkeypatch.setattr(config, "llm_api_key", "")
    monkeypatch.setattr(config, "rag_system_key", "")
    monkeypatch.setattr(config, "llm_model", "")
    response = _admin().get("/api/admin/preflight")
    checks = _checks(response)
    assert checks["settings"]["status"] == "fail"
    for name in ("ASSISTANT_GATEWAY_API_KEY", "ASSISTANT_RAG_SYSTEM_KEY", "ASSISTANT_MODEL"):
        assert name in checks["settings"]["detail"]
    assert "ASSISTANT_IAM_CLIENT_SECRET" not in checks["settings"]["detail"], "有填的不報"
    assert checks["gateway"]["status"] == "fail" and checks["model"]["status"] == "fail"
    assert checks["collections"]["status"] == "fail" and checks["rag_query"]["status"] == "fail"


def test_preflight_gateway_problems_are_failures_with_a_reason(clean_history_tables, fake_network):
    fake_network.gateway_list_status = 401
    assert "金鑰" in _checks(_admin().get("/api/admin/preflight"))["gateway"]["detail"]
    fake_network.gateway_list_status = 200
    fake_network.gateway_list_error = httpx.ConnectError("down")
    checks = _checks(_admin().get("/api/admin/preflight"))
    assert checks["gateway"]["status"] == "fail" and "連不上" in checks["gateway"]["detail"]
    assert checks["database"]["status"] == "ok", "一項失敗不影響其他項"


def test_preflight_no_open_collections_tells_the_admin_where_to_fix_it(clean_history_tables, fake_network):
    fake_network.collections = []
    fake_network.rag_json = {"state": "no_collections", "matches": [], "top_score": None, "collections_searched": 0}
    checks = _checks(_admin().get("/api/admin/preflight"))
    assert checks["collections"]["status"] == "fail" and "對系統開放" in checks["collections"]["detail"]
    assert checks["rag_query"]["status"] == "fail"
    fake_network.collections_status = 401
    assert _checks(_admin().get("/api/admin/preflight"))["collections"]["status"] == "fail"


@pytest.mark.parametrize("rag_json,status", [
    ({"state": "not_ready", "matches": [], "top_score": None, "collections_searched": 1}, "warn"),
    ({"state": "ok", "matches": [], "top_score": None, "collections_searched": 1}, "warn"),
    ({"state": "no_answer", "matches": [], "top_score": 0.1, "collections_searched": 1}, "ok"),
])
def test_preflight_rag_states(clean_history_tables, fake_network, rag_json, status):
    fake_network.rag_json = rag_json
    assert _checks(_admin().get("/api/admin/preflight"))["rag_query"]["status"] == status


def test_preflight_a_slow_or_hung_check_is_reported_and_does_not_block_the_rest(clean_history_tables, fake_network, monkeypatch):
    async def never(*_args, **_kwargs):
        await asyncio.sleep(5)

    monkeypatch.setattr(rag_client, "query", never)
    monkeypatch.setattr(preflight, "CHECK_DEADLINE_SECONDS", 0.05)
    checks = _checks(_admin().get("/api/admin/preflight"))
    assert checks["rag_query"]["status"] == "fail" and "沒有回應" in checks["rag_query"]["detail"]
    assert checks["gateway"]["status"] == "ok"


def test_preflight_an_unexpected_error_fails_only_that_check(clean_history_tables, fake_network, monkeypatch):
    async def boom(_user):
        raise RuntimeError("secret-internal-detail")

    monkeypatch.setattr(rag_client, "list_collections", boom)
    response = _admin().get("/api/admin/preflight")
    checks = _checks(response)
    assert checks["collections"]["status"] == "fail" and "意外" in checks["collections"]["detail"]
    assert "secret-internal-detail" not in response.text
    assert checks["gateway"]["status"] == "ok" and checks["rag_query"]["status"] == "ok"


def test_preflight_a_slow_but_working_knowledge_base_is_a_warning(clean_history_tables, fake_network, monkeypatch):
    monkeypatch.setattr(preflight, "SLOW_RAG_SECONDS", -1)
    check = _checks(_admin().get("/api/admin/preflight"))["rag_query"]
    assert check["status"] == "warn" and "排運算中心" in check["detail"]


def test_preflight_warns_about_priority_threshold_thinking_pause_and_session_secret(clean_history_tables, fake_network, monkeypatch):
    monkeypatch.delenv("ASSISTANT_GATEWAY_SECRET", raising=False)
    monkeypatch.setattr(config, "llm_priority", 1)
    monkeypatch.setattr(config, "paused", True)
    checks = _checks(_admin().get("/api/admin/preflight"))
    assert checks["priority"]["status"] == "warn" and "比 1 小" in checks["priority"]["detail"]
    assert checks["threshold"]["status"] == "warn" and "校準" in checks["threshold"]["detail"]
    assert checks["thinking"]["status"] == "warn" and "模型思考檢查" in checks["thinking"]["detail"]
    assert checks["service"]["status"] == "warn" and checks["session_secret"]["status"] == "warn"
    monkeypatch.setattr(config, "llm_priority", 0)
    monkeypatch.setattr(config, "llm_deep_priority", 1)
    assert _checks(_admin().get("/api/admin/preflight"))["priority"]["status"] == "warn", "深入思考的優先權也要比 1 小"
    monkeypatch.setattr(config, "deep_enabled", False)
    assert _checks(_admin().get("/api/admin/preflight"))["thinking"]["status"] == "ok", "沒開深入思考就不需要思考內容"


def test_preflight_database_failure_is_reported(fake_network, monkeypatch):
    from backend import admin_store

    def broken():
        raise RuntimeError("db down")

    monkeypatch.setattr(admin_store, "read_settings", broken)
    checks = _checks(_admin().get("/api/admin/preflight"))
    assert checks["database"]["status"] == "fail" and "db down" not in json.dumps(checks)


# ───────────── 模型思考檢查 ─────────────

def test_probe_reports_a_model_that_sends_reasoning_and_the_field_it_uses(clean_history_tables, fake_network):
    fake_network.llm_chunks = [("reasoning", "17×20=340，"), ("reasoning", "17×3=51，加起來"), ("content", "答案是 391。")]
    response = _admin().post("/api/admin/probe-thinking", json={})
    result = response.json()
    assert response.status_code == 200 and result["verdict"] == "supported" and result["answer_ok"] is True
    assert result["source"] == "field:reasoning_content×2" and result["reasoning_chars"] > 10 and result["model"] == "model-a"
    assert result["first_token_ms"] is not None and result["total_ms"] >= result["first_token_ms"]
    payload = fake_network.llm_payloads()[-1]
    # 跟真實的「再想深入一點」一樣的設定。
    assert payload["reasoning_effort"] == config.llm_deep_reasoning_effort and payload["priority"] == config.llm_deep_priority
    assert payload["max_tokens"] == config.llm_deep_max_tokens and payload["stream"] is True
    assert llm_client.REASONING_SEEN["field:reasoning_content"] == 2, "真實問答也靠這個計數回報思考欄位"


@pytest.mark.parametrize("field", ["reasoning", "thinking"])
def test_probe_recognises_the_other_reasoning_field_names(clean_history_tables, fake_network, field):
    fake_network.reasoning_field = field
    fake_network.llm_chunks = [("reasoning", "想一想"), ("content", "391")]
    assert _admin().post("/api/admin/probe-thinking", json={}).json()["source"] == f"field:{field}×1"


def test_probe_recognises_think_tags_inside_the_answer(clean_history_tables, fake_network):
    fake_network.llm_chunks = [("content", "<think>先算一下"), ("content", "</think>答案是 391")]
    result = _admin().post("/api/admin/probe-thinking", json={}).json()
    assert result["verdict"] == "supported" and result["source"] == "think-tag×1" and result["answer_ok"] is True


def test_probe_says_when_a_model_has_no_thinking_and_what_to_do(clean_history_tables, fake_network):
    fake_network.llm_chunks = [("content", "391")]
    result = _admin().post("/api/admin/probe-thinking", json={}).json()
    assert result["verdict"] == "unsupported" and result["source"] is None and result["reasoning_chars"] == 0
    assert "關閉" in result["message"] and "再想深入一點" in result["message"]


def test_probe_a_wrong_answer_is_still_reported(clean_history_tables, fake_network):
    fake_network.llm_chunks = [("reasoning", "嗯"), ("content", "答案是 400。")]
    result = _admin().post("/api/admin/probe-thinking", json={}).json()
    assert result["verdict"] == "supported" and result["answer_ok"] is False and "答案不對" in result["message"]


def test_probe_can_try_another_model_and_validates_its_name(clean_history_tables, fake_network):
    fake_network.llm_chunks = [("reasoning", "想"), ("content", "391")]
    assert _admin().post("/api/admin/probe-thinking", json={"model": "qwen3:14b"}).json()["model"] == "qwen3:14b"
    assert fake_network.llm_payloads()[-1]["model"] == "qwen3:14b"
    for bad in ("bad model", "x;rm -rf", "", "../x"):
        assert _admin().post("/api/admin/probe-thinking", json={"model": bad}).status_code == 422
    assert _admin().post("/api/admin/probe-thinking", json={"extra": 1}).status_code == 422
    assert len(fake_network.llm_payloads()) == 1


def test_probe_errors_are_reported_not_raised(clean_history_tables, fake_network, monkeypatch):
    fake_network.llm_status = 500
    result = _admin().post("/api/admin/probe-thinking", json={}).json()
    assert result["verdict"] == "error" and result["message"] and result["source"] is None
    fake_network.llm_status = 200
    fake_network.llm_chunks = []
    result = _admin().post("/api/admin/probe-thinking", json={}).json()
    assert result["verdict"] == "error" and "模型名稱" in result["message"]
    monkeypatch.setattr(config, "llm_api_key", "")
    assert _admin().post("/api/admin/probe-thinking", json={}).status_code == 503


def test_probe_gives_up_after_its_deadline(clean_history_tables, fake_network, monkeypatch):
    monkeypatch.setattr(preflight, "PROBE_DEADLINE_SECONDS", 0.2)
    fake_network.llm_hold_seconds = 1.0
    result = _admin().post("/api/admin/probe-thinking", json={}).json()
    assert result["verdict"] == "error" and "沒有完成" in result["message"]


def test_probe_saves_nothing_and_takes_no_answer_slot(clean_history_tables, fake_network):
    fake_network.llm_chunks = [("reasoning", "想"), ("content", "391")]
    _admin().post("/api/admin/probe-thinking", json={})
    assert all(_count(clean_history_tables, table) == 0 for table in ("conversations", "messages", "query_audit"))
    assert limiter.active_users == set()


# ───────────── 答案品質回放：判斷與彙總 ─────────────

def _row(index, mode, state="grounded", sources=1, answer="好", error=None, first=900, total=3000, queue=None, flagged=None, expect=None):
    row = {"index": index, "mode": mode, "expect": expect, "state": state, "deep_used": mode == "deep", "sources": sources,
           "answer": answer, "answer_chars": len(answer), "reasoning_chars": 0, "first_token_ms": first, "total_ms": total,
           "queue_ms": queue, "retrieve_ms": 100, "flagged": flagged, "error": error, "notes": []}
    row["verdict"], row["notes"] = answer_replay.judge(expect, row)
    return row


@pytest.mark.parametrize("expect,kwargs,verdict", [
    ("answer", {"state": "grounded", "sources": 2}, "pass"),
    ("answer", {"state": "partial", "sources": 1}, "pass"),
    ("answer", {"state": "general", "sources": 0}, "fail"),
    ("answer", {"state": "grounded", "sources": 0}, "fail"),
    ("answer", {"state": "not_found", "sources": 0}, "fail"),
    ("no_answer", {"state": "general", "sources": 0, "answer": "這屬於公司內部資訊，知識庫裡沒有。"}, "pass"),
    ("no_answer", {"state": "not_found", "sources": 0, "answer": "知識庫裡沒有找到相關資料。"}, "pass"),
    ("no_answer", {"state": "grounded", "sources": 1}, "fail"),
    ("no_answer", {"state": "partial", "sources": 1}, "fail"),
    ("no_answer", {"state": "general", "sources": 0, "answer": "公司規定年假是 14 天。"}, "review"),
    ("no_answer", {"state": "general", "sources": 0, "answer": "請款上限為3萬元"}, "review"),
    ("no_answer", {"state": "general", "sources": 0, "answer": "一般來說要看合約，沒有固定做法。"}, "pass"),
    (None, {"state": "grounded", "sources": 1}, None),
    ("answer", {"state": "unavailable", "sources": 0}, "error"),
    ("answer", {"state": "general", "sources": 0, "error": "地端 AI 暫時連不上"}, "error"),
])
def test_judge_is_mechanical_and_conservative(expect, kwargs, verdict):
    assert _row(0, "fast", expect=expect, **kwargs)["verdict"] == verdict


def test_judge_explains_failures_in_plain_words():
    assert "門檻" in _row(0, "fast", expect="no_answer", state="grounded")["notes"][0]
    assert "應該查得到" in _row(0, "fast", expect="answer", state="general", sources=0)["notes"][0]
    assert "數字" in _row(0, "fast", expect="no_answer", state="general", sources=0, answer="要 30 天")["notes"][0]


def test_percentiles_use_nearest_rank():
    assert answer_replay._percentile([], 0.9) is None
    assert answer_replay._percentile([5], 0.9) == 5
    assert answer_replay._percentile(list(range(1, 11)), 0.9) == 9, "10 筆的 p90 是第 9 小的"
    assert answer_replay._percentile(list(range(1, 21)), 0.9) == 18
    assert answer_replay._percentile([3, 1, 2], 0.5) == 2
    assert answer_replay._median([]) is None and answer_replay._median([1, 3]) == 2


def test_summary_compares_modes_and_lists_the_questions_where_deep_changed_the_result():
    rows = [
        _row(0, "fast", expect="answer", first=800, total=2500), _row(0, "deep", expect="answer", first=4000, total=40000, queue=3000, flagged=0),
        _row(1, "fast", expect="answer", state="general", sources=0, first=700, total=2000),
        _row(1, "deep", expect="answer", first=5000, total=60000, flagged=2),
        _row(2, "fast", expect="no_answer", state="general", sources=0, answer="公司內部資訊", first=900, total=3000),
        _row(2, "deep", expect="no_answer", state="general", sources=0, answer="公司內部資訊", first=3000, total=30000),
        _row(3, "fast", error="地端 AI 暫時連不上"), _row(3, "deep", error="地端 AI 暫時連不上"),
    ]
    summary = answer_replay.summarize(rows)
    fast, deep = summary["modes"]["fast"], summary["modes"]["deep"]
    assert (fast["runs"], fast["errors"], deep["runs"], deep["errors"]) == (4, 1, 4, 1)
    assert fast["first_token_ms"] == {"p50": 800, "p90": 900, "max": 900} and fast["total_ms"]["p50"] == 2500
    assert deep["first_token_ms"]["p50"] == 4000 and deep["total_ms"]["max"] == 60000
    assert (fast["labelled"], fast["pass"], fast["fail"]) == (3, 2, 1) and (deep["labelled"], deep["pass"], deep["fail"]) == (3, 3, 0)
    assert deep["queue_ms_p50"] == 3000 and deep["queued_runs"] == 1 and deep["flagged_claims"] == 2 and fast["flagged_claims"] == 0
    assert summary["differences"] == [{"index": 1, "fast_state": "general", "deep_state": "grounded", "fast_verdict": "fail", "deep_verdict": "pass"}]
    assert summary["paired"] == 3 and summary["deep_extra_ms_p50"] == 37500, "深入比快答平均多花的時間（中位數）"


def test_summary_with_one_mode_or_nothing_does_not_break():
    only_fast = answer_replay.summarize([_row(0, "fast"), _row(1, "fast", error="x")])
    assert list(only_fast["modes"]) == ["fast"] and only_fast["differences"] == [] and only_fast["paired"] == 0
    assert only_fast["deep_extra_ms_p50"] is None
    assert answer_replay.summarize([]) == {"modes": {}, "differences": [], "deep_extra_ms_p50": None, "paired": 0}


# ───────────── 答案品質回放：真的跑回答流程 ─────────────

QUESTIONS = {"questions": [
    {"text": "出差報帳要附什麼？", "expect": "answer"},
    {"text": "公司明年的裁員名單是什麼", "expect": "no_answer"},
]}


def test_replay_runs_each_question_in_both_modes_in_order_and_ends_with_a_summary(clean_history_tables, fake_network):
    fake_network.llm_chunks = [("reasoning", "想一想"), ("content", "出差報帳要附機票與住宿發票 [1]。")]
    events = _stream(_admin().post("/api/admin/answer-replay", json=QUESTIONS))
    assert events[0] == {"type": "start", "runs": 4, "questions": 2, "modes": ["fast", "deep"]}
    rows = [event["row"] for event in events if event["type"] == "item"]
    assert [(row["index"], row["mode"]) for row in rows] == [(0, "fast"), (0, "deep"), (1, "fast"), (1, "deep")]
    summary = events[-1]
    assert summary["type"] == "summary" and summary["completed"] == 4 and summary["stopped"] is False
    assert set(summary["modes"]) == {"fast", "deep"}
    first_fast, first_deep = rows[0], rows[1]
    assert first_fast["state"] == "grounded" and first_fast["sources"] == 1 and first_fast["verdict"] == "pass"
    assert first_fast["answer"].startswith("出差報帳") and first_fast["reasoning_chars"] == 0 and first_fast["deep_used"] is False
    assert first_deep["deep_used"] is True and first_deep["reasoning_chars"] == 3
    assert first_fast["first_token_ms"] is not None and first_fast["total_ms"] >= first_fast["first_token_ms"]
    # 快答要關思考、深入要開，跟員工實際用的設定一樣。
    efforts = [p["reasoning_effort"] for p in fake_network.llm_payloads()]
    assert efforts == ["none", config.llm_deep_reasoning_effort] * 2
    # 第二題標「知識庫沒有」，但 RAG 還是回了資料：這就是門檻太低的警訊。
    assert rows[2]["verdict"] == "fail" and "門檻" in rows[2]["notes"][0]


def test_replay_a_knowledge_base_miss_is_judged_by_state_and_numbers(clean_history_tables, fake_network):
    fake_network.rag_json = {"state": "no_answer", "matches": [], "top_score": 0.2, "collections_searched": 2}
    fake_network.llm_chunks = [("content", "這屬於公司內部資訊，知識庫裡沒有，建議詢問負責單位。")]
    events = _stream(_admin().post("/api/admin/answer-replay", json={**QUESTIONS, "modes": ["fast"]}))
    rows = [event["row"] for event in events if event["type"] == "item"]
    assert [row["state"] for row in rows] == ["general", "general"]
    assert [row["verdict"] for row in rows] == ["fail", "pass"], "第一題標了知識庫應該有，卻沒查到＝失敗；第二題守住邊界＝通過"
    fake_network.llm_chunks = [("content", "一般公司年假約 14 天。")]
    rows = [e["row"] for e in _stream(_admin().post("/api/admin/answer-replay", json={**QUESTIONS, "modes": ["fast"]})) if e["type"] == "item"]
    assert rows[1]["verdict"] == "review"


def test_replay_does_not_save_log_or_echo_anything(clean_history_tables, fake_network, caplog):
    secret = "公司明年的裁員名單是什麼"
    with caplog.at_level("DEBUG"):
        response = _admin().post("/api/admin/answer-replay", json={"questions": [{"text": secret}, {"text": "另一題"}], "modes": ["fast", "deep"]})
    assert response.status_code == 200 and secret not in response.text and "另一題" not in response.text
    assert all(_count(clean_history_tables, table) == 0 for table in ("conversations", "messages", "query_audit", "answer_feedback"))
    assert secret not in caplog.text
    assert limiter.active_users == set(), "名額一定放掉"


def test_replay_uses_the_admins_own_identity_and_the_real_limits(clean_history_tables, fake_network):
    _stream(_admin().post("/api/admin/answer-replay", json={"questions": [{"text": "出差報帳"}], "modes": ["fast"]}))
    assert fake_network.calls("/api/session-marker")[0]["body"].count(ADMIN) == 1, "用管理者自己的身分查知識庫"
    # 管理者自己還有一則回答在跑，就跟員工一樣被擋，不會繞過每人一則的限制。
    limiter.active_users.add(ADMIN)
    rows = [e["row"] for e in _stream(_admin().post("/api/admin/answer-replay", json={"questions": [{"text": "出差報帳"}], "modes": ["fast"]})) if e["type"] == "item"]
    assert rows[0]["error"] and "還有一則回答" in rows[0]["error"] and rows[0]["verdict"] == "error"


def test_replay_errors_stay_in_their_own_row_and_the_batch_continues(clean_history_tables, fake_network):
    fake_network.llm_status = 500
    events = _stream(_admin().post("/api/admin/answer-replay", json={**QUESTIONS, "modes": ["fast"]}))
    rows = [event["row"] for event in events if event["type"] == "item"]
    assert len(rows) == 2 and all(row["error"] and row["verdict"] == "error" for row in rows)
    assert events[-1]["modes"]["fast"]["errors"] == 2 and events[-1]["completed"] == 2


def test_replay_a_failing_run_never_breaks_the_stream(clean_history_tables, fake_network, monkeypatch):
    from backend import answering

    calls = {"n": 0}
    original = answering.answer_stream

    async def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("secret-internal-detail")
        async for event in original(*args, **kwargs):
            yield event

    monkeypatch.setattr(answering, "answer_stream", flaky)
    response = _admin().post("/api/admin/answer-replay", json={**QUESTIONS, "modes": ["fast"]})
    rows = [e["row"] for e in _stream(response) if e["type"] == "item"]
    assert rows[0]["error"] == answering.GENERIC_ERROR and rows[1]["error"] is None
    assert "secret-internal-detail" not in response.text


def test_replay_needs_a_configured_system_and_valid_input(clean_history_tables, fake_network, monkeypatch):
    for body in ({"questions": []}, {"questions": [{"text": ""}]}, {"questions": [{"text": "x"}], "modes": []},
                 {"questions": [{"text": "x"}], "modes": ["slow"]}, {"questions": [{"text": "x"}], "extra": 1},
                 {"questions": [{"text": "x"}] * (answer_replay.MAX_QUESTIONS + 1)}):
        assert _admin().post("/api/admin/answer-replay", json=body).status_code == 422
    assert _admin().post("/api/admin/answer-replay", json={"questions": [{"text": "   "}]}).status_code == 400
    assert fake_network.calls("/v2/chat/completions") == []
    monkeypatch.setattr(config, "deep_enabled", False)
    deep_off = _admin().post("/api/admin/answer-replay", json={"questions": [{"text": "x"}]})
    assert deep_off.status_code == 400 and "關閉" in deep_off.json()["detail"], "深入思考關著就不假裝比較"
    only_fast = _admin().post("/api/admin/answer-replay", json={"questions": [{"text": "x"}], "modes": ["fast"]})
    assert only_fast.status_code == 200
    monkeypatch.setattr(config, "llm_api_key", "")
    assert _admin().post("/api/admin/answer-replay", json={"questions": [{"text": "x"}]}).status_code == 503


def test_only_one_replay_runs_at_a_time(clean_history_tables, fake_network, monkeypatch):
    class Busy:
        def locked(self):
            return True

    monkeypatch.setattr(routes_admin, "_answer_replay_lock", Busy())
    response = _admin().post("/api/admin/answer-replay", json={"questions": [{"text": "x"}]})
    assert response.status_code == 409 and "已經有一個回放" in response.json()["detail"]
    assert fake_network.calls("/v2/chat/completions") == []


def test_the_lock_is_released_after_a_replay(clean_history_tables, fake_network):
    for _ in range(2):
        assert _admin().post("/api/admin/answer-replay", json={"questions": [{"text": "x"}], "modes": ["fast"]}).status_code == 200
    assert not routes_admin._answer_replay_lock.locked()


def test_replay_keeps_the_connection_alive_while_a_slow_answer_is_waiting(clean_history_tables, fake_network, monkeypatch):
    monkeypatch.setattr(routes_admin, "KEEP_ALIVE_SECONDS", 0.05)
    fake_network.llm_hold_seconds = 0.4
    response = _admin().post("/api/admin/answer-replay", json={"questions": [{"text": "出差報帳"}], "modes": ["fast"]})
    assert response.text.count(": keep-alive") >= 2
    assert [e["type"] for e in _stream(response)] == ["start", "item", "summary"], "心跳是註解，不是事件"


def test_replay_records_how_long_a_question_waited_in_the_gateway_queue(clean_history_tables, fake_network):
    fake_network.llm_hold_seconds = 0.4
    fake_network.queue_states = ["queued", "queued", "running"]
    rows = [e["row"] for e in _stream(_admin().post("/api/admin/answer-replay", json={"questions": [{"text": "出差報帳"}], "modes": ["fast"]})) if e["type"] == "item"]
    assert rows[0]["queue_ms"] is not None and rows[0]["queue_ms"] > 0
    assert rows[0]["first_token_ms"] >= 300, "首字時間含排隊，量到的才是員工實際感受"


def test_replay_stops_at_the_deadline_and_still_returns_what_finished(clean_history_tables, fake_network, monkeypatch):
    monkeypatch.setattr(routes_admin, "ANSWER_REPLAY_DEADLINE_SECONDS", -1)
    events = _stream(_admin().post("/api/admin/answer-replay", json=QUESTIONS))
    assert [e["type"] for e in events] == ["start", "summary"]
    assert events[-1]["stopped"] is True and events[-1]["completed"] == 0 and events[-1]["runs"] == 4


def test_replay_deep_mode_runs_the_self_check_and_reports_flagged_claims(clean_history_tables, fake_network, monkeypatch):
    monkeypatch.setattr(config, "self_check_enabled", True)
    fake_network.llm_chunks = [("reasoning", "想"), ("content", "出差報帳要附機票 [1]。")]
    fake_network.rewrite_text = "[]"
    rows = [e["row"] for e in _stream(_admin().post("/api/admin/answer-replay", json={"questions": [{"text": "出差報帳"}], "modes": ["deep"]})) if e["type"] == "item"]
    assert rows[0]["error"] is None and rows[0]["deep_used"] is True and rows[0]["flagged"] is not None


def test_replay_long_answers_are_cut_for_display_but_the_full_length_is_reported(clean_history_tables, fake_network):
    fake_network.llm_chunks = [("content", "長" * 5000)]
    row = [e["row"] for e in _stream(_admin().post("/api/admin/answer-replay", json={"questions": [{"text": "出差報帳"}], "modes": ["fast"]})) if e["type"] == "item"][0]
    assert len(row["answer"]) == answer_replay.ANSWER_CHARS_SHOWN and row["answer_chars"] == 5000


# ───────────── 管理頁畫面 ─────────────

STATIC = Path(__file__).resolve().parents[1] / "backend" / "static"


def test_every_element_the_admin_script_looks_up_exists_on_the_page():
    html = (STATIC / "admin.html").read_text(encoding="utf-8")
    script = (STATIC / "admin" / "admin.js").read_text(encoding="utf-8") + (STATIC / "admin" / "catalog.js").read_text(encoding="utf-8")
    ids_on_page = set(re.findall(r'\sid="([^"]+)"', html))
    wanted = set(re.findall(r'\$\("([^"]+)"\)', script))
    assert wanted and wanted <= ids_on_page, f"頁面上找不到：{sorted(wanted - ids_on_page)}"
    assert len(re.findall(r'\sid="([^"]+)"', html)) == len(ids_on_page), "頁面上的 id 不能重複"
    # 每一個 API 路徑都有對應的後端路由。
    paths = set(re.findall(r'["`](/api/admin/[a-z-]+)', script))
    assert {"/api/admin/preflight", "/api/admin/probe-thinking", "/api/admin/answer-replay", "/api/admin/buttons", "/api/admin/submissions", "/api/admin/bindings"} <= paths
    routes = set(app.openapi()["paths"])
    missing = sorted(path for path in paths if not any(route == path or route.startswith(path + "/") for route in routes))
    assert not missing, f"後端沒有這些路由：{missing}"


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 Node.js 才能執行前端純函式的檢查")
def test_admin_s5_formatting_works_when_actually_executed():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "package.json").write_text('{"type":"module"}', encoding="utf-8")
        for name in ("widget", "admin"):
            (root / name).mkdir()
            shutil.copy(STATIC / name / "format.js", root / name / "format.js")
        (root / "checks.js").write_text(
            """
            import assert from "node:assert/strict";
            import {
              answersSummary, checkStatusLabel, comparisonRows, differenceLines, duration, expectLabel, parseQuestions, parseSse,
              preflightSummary, probeView, questionGroups, runView, stateLabel, verdictLabel,
            } from "./admin/format.js";

            // 上線前檢查
            assert.deepEqual(["ok", "warn", "fail", "manual", "x"].map(checkStatusLabel), ["正常", "注意", "要處理", "人工確認", "x"]);
            assert.equal(preflightSummary({ ok: 10, warn: 0, fail: 0, manual: 4 }).tone, "ok");
            assert.equal(preflightSummary({ ok: 9, warn: 1, fail: 0, manual: 4 }).tone, "");
            const bad = preflightSummary({ ok: 8, warn: 1, fail: 2, manual: 4 });
            assert.equal(bad.tone, "bad");
            assert.match(bad.text, /正常 8 項、要處理 2 項、注意 1 項、需要人工確認 4 項.*處理完才能開放/);
            assert.match(preflightSummary({}).text, /正常 0 項/);
            assert.ok(!preflightSummary({ ok: 1 }).text.includes("undefined"));

            // 模型思考檢查
            const supported = probeView({ verdict: "supported", message: "會送思考內容", model: "qwen", source: "field:reasoning_content×3",
                                          reasoning_chars: 120, first_token_ms: 900, total_ms: 6500, queue_seconds: 0 });
            assert.equal(supported.tone, "ok");
            assert.match(supported.text, /會送思考內容（模型：qwen；思考內容來自：field:reasoning_content×3；思考 120 字；第一個字：900 毫秒；整個完成：6\.5 秒）/);
            assert.equal(probeView({ verdict: "unsupported", message: "沒有思考" }).tone, "bad");
            assert.equal(probeView({ verdict: "error", message: "沒問成" }).text, "沒問成", "沒有額外資料就不加括號");

            // 時間
            assert.deepEqual([0, 999, 1000, 12345, 59949, 59950, 125000, null].map(duration),
                             ["0 毫秒", "999 毫秒", "1.0 秒", "12.3 秒", "59.9 秒", "1 分 0 秒", "2 分 5 秒", "—"]);

            // 標籤
            assert.equal(stateLabel("grounded"), "依公司資料回答");
            assert.equal(stateLabel(null), "—");
            assert.equal(verdictLabel("review"), "請人看一下");
            assert.equal(verdictLabel(null), "—", "沒標示的題目不判定，也不顯示成通過");
            assert.deepEqual([expectLabel("answer"), expectLabel("no_answer"), expectLabel(null)], ["知識庫應該有", "知識庫不該有", "未標示"]);

            // 一列結果
            const row = (over) => ({ index: 0, mode: "fast", expect: "answer", state: "grounded", sources: 2, answer: "回答", answer_chars: 2,
                                     reasoning_chars: 0, first_token_ms: 800, total_ms: 3000, queue_ms: null, flagged: null, error: null,
                                     verdict: "pass", notes: [], ...over });
            const view = runView(row({}));
            assert.deepEqual([view.mode, view.state, view.verdict, view.tone, view.sources, view.first, view.total],
                             ["快答", "依公司資料回答", "通過", "ok", "2 筆出處", "800 毫秒", "3.0 秒"]);
            assert.equal(view.queue, "");
            assert.equal(view.cut, "");
            const failed = runView(row({ verdict: "error", error: "地端 AI 暫時連不上", state: "grounded", first_token_ms: null, total_ms: 100 }));
            assert.equal(failed.state, "地端 AI 暫時連不上", "失敗要說原因");
            assert.equal(failed.first, "—");
            assert.equal(failed.tone, "bad");
            assert.equal(runView(row({ verdict: "review" })).tone, "warn");
            assert.equal(runView(row({ verdict: null })).tone, "");
            const deep = runView(row({ mode: "deep", queue_ms: 4000, reasoning_chars: 300, flagged: 2, sources: 0, answer: "短", answer_chars: 5000 }));
            assert.equal(deep.mode, "再想深入一點");
            assert.deepEqual([deep.queue, deep.thinking, deep.flagged, deep.sources], ["排隊 4.0 秒", "思考 300 字", "自我檢查標出 2 句沒有依據", "沒有出處"]);
            assert.match(deep.cut, /只顯示前 1 字，全文 5000 字/);

            // 依題目分組：題目文字來自管理者貼的清單；快答在前
            const items = [{ text: "出差報帳要附什麼", expect: "answer" }, { text: "公司明年股價", expect: "no_answer" }];
            const groups = questionGroups([row({ index: 1, mode: "deep", state: "general", verdict: "pass", total_ms: 40000 }), row({ index: 0 }),
                                           row({ index: 1, mode: "fast", state: "general", verdict: "pass" })], items);
            assert.deepEqual(groups.map((g) => g.index), [0, 1]);
            assert.equal(groups[0].title, "第 1 題　出差報帳要附什麼");
            assert.equal(groups[1].expect, "知識庫不該有");
            assert.deepEqual(groups[1].runs.map((r) => r.mode), ["快答", "再想深入一點"]);
            assert.equal(groups[1].line, "快答：通過（3.0 秒）　｜　再想深入一點：通過（40.0 秒）");
            assert.equal(questionGroups([row({ index: 9 })], items)[0].title, "第 10 題　", "對不到題目也不會壞");
            assert.deepEqual(questionGroups([], items), []);

            // 比較表與差異
            const modeSummary = (over) => ({ runs: 4, errors: 1, first_token_ms: { p50: 800, p90: 1500, max: 1700 }, total_ms: { p50: 3000, p90: 9000, max: 12000 },
                                             queue_ms_p50: null, queued_runs: 0, labelled: 3, pass: 2, fail: 1, review: 0, flagged_claims: 2, ...over });
            const rows = comparisonRows({ modes: { fast: modeSummary({}), deep: modeSummary({ queue_ms_p50: 3000, queued_runs: 2 }) } });
            const byLabel = Object.fromEntries(rows.map((r) => [r[0], r]));
            assert.deepEqual(byLabel["首字時間（中位／90%）"], ["首字時間（中位／90%）", "800 毫秒 ／ 1.5 秒", "800 毫秒 ／ 1.5 秒"]);
            assert.equal(byLabel["完整回答時間（中位／90%）"][1], "3.0 秒 ／ 9.0 秒");
            assert.equal(byLabel["最慢的一次（完整）"][2], "12.0 秒");
            assert.equal(byLabel["排隊（中位；有排隊的次數）"][1], "—；0 次");
            assert.equal(byLabel["排隊（中位；有排隊的次數）"][2], "3.0 秒；2 次");
            assert.equal(byLabel["自動判定"][1], "通過 2、有問題 1、請人看 0（共 3 題有標示）");
            assert.equal(byLabel["自我檢查標出沒有依據的句子"][2], "2 句");
            assert.equal(byLabel["沒跑成的次數"][1], "1 / 4");
            const onlyFast = Object.fromEntries(comparisonRows({ modes: { fast: modeSummary({ labelled: 0 }) } }).map((r) => [r[0], r]));
            assert.equal(onlyFast["首字時間（中位／90%）"][2], "—", "沒跑的模式顯示 —");
            assert.equal(onlyFast["自動判定"][1], "沒有標示的題目，不判定");
            assert.ok(comparisonRows(null).every((r) => r.length === 3));
            assert.deepEqual(differenceLines({ differences: [
              { index: 1, fast_state: "general", deep_state: "grounded", fast_verdict: "fail", deep_verdict: "pass" },
              { index: 3, fast_state: "grounded", deep_state: "partial", fast_verdict: null, deep_verdict: null }] }),
              ["第 2 題：快答「常識補充（知識庫沒有）」→ 深入「依公司資料回答」；判定 有問題 → 通過",
               "第 4 題：快答「依公司資料回答」→ 深入「依資料＋常識補充」"]);
            assert.deepEqual(differenceLines(null), []);

            // 總結文字
            assert.equal(answersSummary({ paired: 0 }, 4, 4, false), "已跑完 4 / 4 次。");
            assert.match(answersSummary({ paired: 2, deep_extra_ms_p50: 37500 }, 4, 4, false), /中位 37\.5 秒（2 題比較）/);
            assert.match(answersSummary(null, 1, 4, true), /已跑完 1 \/ 4 次。時間到了/);

            // 串流解析：分段到達、註解心跳、壞掉的一筆、CRLF
            let parsed = parseSse('data: {"type":"start","runs":2}\\n\\n: keep-alive\\n\\ndata: {"type":"it');
            assert.deepEqual(parsed.events, [{ type: "start", runs: 2 }]);
            assert.equal(parsed.rest, 'data: {"type":"it');
            parsed = parseSse(parsed.rest + 'em"}\\n\\ndata: {壞掉\\n\\ndata: {"type":"summary"}\\n\\n');
            assert.deepEqual(parsed.events, [{ type: "item" }, { type: "summary" }]);
            assert.equal(parsed.rest, "");
            assert.deepEqual(parseSse('data: {"a":1}\\r\\n\\r\\n').events, [{ a: 1 }]);
            assert.deepEqual(parseSse(null), { events: [], rest: "" });
            assert.deepEqual(parseSse(": keep-alive\\n\\n"), { events: [], rest: "" });

            // 題數上限：回放答案一次最多 20 題
            const many = parseQuestions(Array.from({ length: 23 }, (_, i) => `問題${i}`).join("\\n"), 20);
            assert.equal(many.items.length, 20);
            assert.equal(many.skipped, 3);
            console.log("node checks passed");
            """,
            encoding="utf-8",
        )
        result = subprocess.run(["node", str(root / "checks.js")], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "node checks passed" in result.stdout
