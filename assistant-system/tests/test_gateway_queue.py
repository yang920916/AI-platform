"""運算中心排隊（會議分析占著算力的時候）：助理要等到輪到、畫面顯示「排隊中」、輪到自動開始；員工離開就取消，不白占算力。

以前的問題：運算中心每個請求先排隊、輪到才開始回應，排隊期間連線是通的但完全沒有資料；助理 120 秒沒資料就放棄，連線一關，
運算中心也取消任務，會議結束後不會補跑，員工畫面一片空白。這裡用一個「把請求扣住幾秒才開始回應」的假運算中心重現那個情況。"""

import asyncio
import json
import time

import httpx
import pytest
from conftest import session_cookie
from fastapi.testclient import TestClient

from backend import answering, llm_client
from backend.config import config
from backend.main import app

USER = {"subject_id": "u-1"}
MESSAGES = [{"role": "user", "content": "你好"}]


def run(coro):
    return asyncio.run(coro)


async def drain(agen):
    return [item async for item in agen]


def task_calls(fake, method):
    return [r for r in fake.requests if r["path"].startswith("/v2/tasks/") and r["method"] == method]


# ───────────── 優先權：真的排在會議前面 ─────────────

def test_default_priorities_are_ahead_of_every_meeting_case(monkeypatch):
    """會議系統的優先權是「今天的案件序號」（central-iam 發，每天從 1 往上加），沒註冊成功的請求運算中心當 10。
    助理的預設一定要比 1 小，才排在所有會議前面；深入思考排在一般問答後面，但仍在所有會議前面。"""
    import os
    import subprocess
    import sys
    from pathlib import Path

    def priorities(**env):
        # 設定的預設值在程式載入時就算好，所以要用獨立的行程重新載入才是真的驗證
        clean = {k: v for k, v in os.environ.items() if not k.startswith("ASSISTANT_")}
        out = subprocess.run(
            [sys.executable, "-c", "from backend.config import Settings; s = Settings(); print(s.llm_priority, s.llm_deep_priority)"],
            capture_output=True, text=True, cwd=Path(__file__).resolve().parents[1], env={**clean, **env}, timeout=60,
        )
        assert out.returncode == 0, out.stderr
        return tuple(int(x) for x in out.stdout.split())

    normal, deep = priorities()
    assert normal < 1 and deep < 1, "預設比會議的第一個案件序號（1）還小"
    assert normal < deep, "一般問答比深入思考優先"
    assert priorities(ASSISTANT_PRIORITY="-3") == (-3, -1), "深入思考預設是一般問答再加 2"
    assert priorities(ASSISTANT_PRIORITY="-3", ASSISTANT_DEEP_PRIORITY="5") == (-3, 5), "也可以明確指定"
    assert priorities(ASSISTANT_PRIORITY="2", ASSISTANT_DEEP_PRIORITY="") == (2, 4), "舊的設定（2）仍然照舊運作"


def test_the_priority_is_sent_in_the_body_of_every_gateway_call_including_negative_numbers(fake_network, monkeypatch):
    monkeypatch.setattr(config, "llm_priority", -10)
    monkeypatch.setattr(config, "llm_deep_priority", -8)
    run(drain(llm_client.stream_chat(MESSAGES)))
    run(drain(llm_client.stream_chat(MESSAGES, deep=True)))
    run(llm_client.complete_chat(MESSAGES))
    assert [p["priority"] for p in fake_network.llm_payloads()] == [-10, -8, -10]


# ───────────── 以前會失敗的情況：排隊的時間比「開始處理後的逾時」還長 ─────────────

def test_a_request_that_waits_in_the_queue_longer_than_the_processing_timeout_still_gets_its_answer(fake_network, monkeypatch):
    monkeypatch.setattr(config, "llm_timeout_seconds", 0.2)   # 以前這個數字同時是排隊的上限：0.2 秒沒資料就放棄
    fake_network.llm_hold_seconds = 0.8
    fake_network.queue_states = ["queued"]
    items = run(drain(llm_client.stream_chat(MESSAGES)))
    assert "".join(v for k, v in items if k == "content") == "出差報帳要附機票與住宿發票 [1]。"
    waits = [v for k, v in items if k == "wait"]
    assert waits and all(w["state"] == "queued" for w in waits), "排隊期間一路回報「在排隊」"
    assert [k for k, _ in items].index("wait") < [k for k, _ in items].index("content"), "先排隊、輪到才有回答"


def test_the_non_streaming_calls_wait_for_a_turn_too(fake_network, monkeypatch):
    monkeypatch.setattr(config, "llm_timeout_seconds", 0.2)
    fake_network.llm_hold_seconds = 0.6
    fake_network.queue_states = ["queued"]
    seen = []
    text = run(llm_client.complete_chat(MESSAGES, on_wait=seen.append))
    assert text == fake_network.rewrite_text and seen and seen[0]["state"] == "queued"


def test_every_request_carries_a_task_id_that_is_polled_for_its_state_and_cancelled_when_given_up(fake_network, monkeypatch):
    fake_network.llm_hold_seconds = 0.3
    fake_network.queue_states = ["queued", "queued", "running"]
    run(drain(llm_client.stream_chat(MESSAGES)))
    sent = fake_network.calls("/v2/chat/completions")[0]
    task_id = sent["headers"]["x-client-task-id"]
    assert task_id.startswith("assistant-") and len(task_id) > 20
    polled = {r["path"] for r in task_calls(fake_network, "GET")}
    assert polled == {f"/v2/tasks/{task_id}"} and task_calls(fake_network, "POST") == [], "輪到並完成了，不用取消"
    assert sent["headers"]["authorization"] == "Bearer sk-test"


def test_a_fast_answer_asks_nothing_and_reports_no_waiting(fake_network):
    items = run(drain(llm_client.stream_chat(MESSAGES)))
    assert [k for k, _ in items] == ["content"] and task_calls(fake_network, "GET") == []


# ───────────── 等到輪到、等太久、員工離開 ─────────────

def test_waiting_too_long_gives_up_with_a_clear_message_and_asks_the_gateway_to_cancel(fake_network, monkeypatch):
    monkeypatch.setattr(config, "llm_queue_max_wait_seconds", 0.3)
    fake_network.llm_hold_seconds = 5
    fake_network.queue_states = ["queued"]
    started = time.monotonic()
    with pytest.raises(llm_client.LlmUnavailable, match="等太久"):
        run(drain(llm_client.stream_chat(MESSAGES)))
    assert time.monotonic() - started < 2, "不是真的等滿 5 秒"
    cancelled = task_calls(fake_network, "POST")
    task_id = fake_network.calls("/v2/chat/completions")[0]["headers"]["x-client-task-id"]
    assert [r["path"] for r in cancelled] == [f"/v2/tasks/{task_id}/cancel"], "不等了就請運算中心也取消，不讓它輪到之後白占算力"


def test_a_job_that_started_but_makes_no_progress_still_times_out(fake_network, monkeypatch):
    monkeypatch.setattr(config, "llm_timeout_seconds", 0.3)
    fake_network.llm_hold_seconds = 5
    fake_network.queue_states = ["running"]            # 已經輪到、正在處理，卻一直沒有結果
    with pytest.raises(llm_client.LlmUnavailable, match="逾時"):
        run(drain(llm_client.stream_chat(MESSAGES)))


def test_a_stream_that_stalls_after_it_started_times_out(fake_network, monkeypatch):
    monkeypatch.setattr(config, "llm_timeout_seconds", 0.3)
    fake_network.stall_after_headers = 5
    with pytest.raises(llm_client.LlmUnavailable, match="逾時"):
        run(drain(llm_client.stream_chat(MESSAGES)))


def test_closing_the_stream_while_queued_cancels_the_task_and_leaks_nothing(fake_network):
    fake_network.llm_hold_seconds = 5
    fake_network.queue_states = ["queued"]

    async def scenario():
        stream = llm_client.stream_chat(MESSAGES)
        first = await stream.__anext__()
        assert first[0] == "wait"
        await stream.aclose()                      # 員工關掉視窗
    started = time.monotonic()
    run(scenario())
    assert time.monotonic() - started < 2
    task_id = fake_network.calls("/v2/chat/completions")[0]["headers"]["x-client-task-id"]
    assert [r["path"] for r in task_calls(fake_network, "POST")] == [f"/v2/tasks/{task_id}/cancel"]


def test_when_the_task_state_cannot_be_read_a_long_silence_is_treated_as_queueing(fake_network, monkeypatch):
    monkeypatch.setattr(llm_client, "UNKNOWN_QUEUE_AFTER_SECONDS", 0.2)
    fake_network.llm_hold_seconds = 0.6
    fake_network.queue_states = None                # 這個運算中心沒有查任務的入口（404）
    waits = [v for k, v in run(drain(llm_client.stream_chat(MESSAGES))) if k == "wait"]
    assert waits[0]["state"] == "starting" and waits[-1]["state"] == "queued", "一開始還不知道，等久了就當作在排隊（畫面才不會一片空白）"


def test_gateway_errors_after_waiting_are_still_displayable(fake_network):
    fake_network.llm_hold_seconds = 0.2
    fake_network.llm_status = 503
    with pytest.raises(llm_client.LlmUnavailable, match="使用的人比較多"):
        run(drain(llm_client.stream_chat(MESSAGES)))


# ───────────── 畫面看到的事件 ─────────────

def test_the_answer_flow_says_queued_once_then_done_when_the_turn_comes_and_keeps_the_connection_alive(fake_network):
    fake_network.llm_hold_seconds = 0.5
    fake_network.queue_states = ["queued"]
    events = run(drain(answering.answer_stream(USER, "出差報帳要附什麼？", [], deep=False)))
    queue = [(e["status"], e.get("gateway")) for e in events if e["type"] == "progress" and e["step"] == "queue"]
    assert queue == [("running", True), ("done", True)], "排隊中只說一次、輪到說一次"
    order = [e["type"] if e["type"] != "progress" else f'{e["step"]}:{e["status"]}' for e in events]
    assert order.index("queue:running") < order.index("queue:done") < order.index("delta") and order[-1] == "done"
    assert order.count("ping") >= 3, "排隊期間不斷有心跳，連線才不會被代理切掉"
    done = [e for e in events if e["type"] == "progress" and e["step"] == "queue" and e["status"] == "done"][0]
    assert done["ms"] >= 300
    assert not any("ahead" in e for e in events), "不報還有幾位"


def test_a_follow_up_waits_in_the_queue_during_the_rewrite_step_too(fake_network):
    fake_network.llm_hold_seconds = 0.4
    fake_network.queue_states = ["queued"]
    history = [{"role": "user", "content": "出差報帳要附什麼？"}, {"role": "assistant", "content": "要附發票。"}]
    events = run(drain(answering.answer_stream(USER, "那金額超過一萬呢？", history, deep=False)))
    progress = [(e["step"], e["status"]) for e in events if e["type"] == "progress"]
    # 改寫與回答各排一次隊；排隊事件夾在對應的步驟中間
    assert progress.count(("queue", "running")) == 2 and progress.count(("queue", "done")) == 2
    assert progress.index(("queue", "running")) < progress.index(("understand", "done")) < progress.index(("retrieve", "running"))
    assert events[-1]["type"] == "done"


def test_the_self_check_waits_in_the_queue_too(fake_network):
    fake_network.llm_hold_seconds = 0.4
    fake_network.queue_states = ["queued"]
    fake_network.rewrite_text = '{"unsupported": []}'
    events = run(drain(answering.answer_stream(USER, "出差報帳要附什麼？", [], deep=True)))
    steps = [(e["step"], e["status"]) for e in events if e["type"] == "progress"]
    assert steps.index(("check", "running")) < len(steps) - steps[::-1].index(("queue", "running")) - 1 < steps.index(("check", "done"))
    assert events[-1]["type"] == "done"


def test_when_the_state_flips_to_running_the_turn_is_announced_before_the_first_word(fake_network):
    fake_network.llm_hold_seconds = 0.5
    fake_network.queue_states = ["queued", "queued", "running"]
    events = run(drain(answering.answer_stream(USER, "出差報帳要附什麼？", [], deep=False)))
    kinds = [e["type"] if e["type"] != "progress" else f'{e["step"]}:{e["status"]}' for e in events]
    assert kinds.index("queue:done") < kinds.index("delta")


# ───────────── 整條路：SSE 與保存 ─────────────

def test_the_stream_to_the_browser_shows_the_queue_then_the_answer_and_stores_the_wait(clean_history_tables, fake_network, monkeypatch):
    monkeypatch.setattr("backend.routes_chat.PING_SECONDS", 0.05)
    fake_network.llm_hold_seconds = 0.6
    fake_network.queue_states = ["queued"]
    client = TestClient(app)
    client.cookies.update(session_cookie(sub="11111111-1111-1111-1111-111111111111"))
    response = client.post("/api/chat", json={"question": "出差報帳要附什麼？"})
    assert response.status_code == 200
    comments = [line for line in response.text.splitlines() if line.startswith(":")]
    data = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]
    assert comments and all(c == ": keep-alive" for c in comments), "排隊期間送心跳註解，不是給畫面的資料"
    assert all(d["type"] != "ping" for d in data)
    kinds = [d["type"] if d["type"] != "progress" else f'{d["step"]}:{d["status"]}' for d in data]
    assert kinds.index("queue:running") < kinds.index("queue:done") < kinds.index("delta"), "先排隊、輪到才有第一個字"
    conversation_id = next(d["id"] for d in data if d["type"] == "conversation")
    saved = next(m for m in client.get(f"/api/conversations/{conversation_id}").json()["messages"] if m["role"] == "assistant")
    assert "queue" not in json.dumps(saved["processing"]), "排隊進度只給畫面看，不存進處理步驟"
    cur = clean_history_tables.cursor()
    cur.execute("SELECT queue_ms FROM assistant_test.query_audit")
    assert cur.fetchone()[0] >= 400, "排隊等了多久記進稽核，管理頁統計看得到"


def test_no_heartbeat_comments_are_sent_when_nothing_waits(fake):
    client = TestClient(app)
    client.cookies.update(session_cookie())
    quiet = client.post("/api/chat", json={"question": "出差報帳要附什麼？"})
    assert not [line for line in quiet.text.splitlines() if line.startswith(":")]
