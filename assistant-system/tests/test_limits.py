"""算力保護（V1-S4）只留兩道：每人同時只能一則回答；「再想深入一點」全站同時處理上限（超過的顯示「請稍後…」依序等）。
一般問答不排隊、沒有次數上限。被測的 Limiter／Slot／路由都是真的。"""

import asyncio
import json

import httpx
import pytest
from conftest import session_cookie
from fastapi.testclient import TestClient

from backend import conversation_store, routes_chat
from backend.config import config
from backend.limits import LimitExceeded, limiter
from backend.main import app

USER = {"subject_id": "u-1"}


def run(coro):
    return asyncio.run(coro)


async def drain(agen):
    return [item async for item in agen]


# ───────────── 每人同時一則 ─────────────

def test_one_answer_per_person_at_a_time():
    async def scenario():
        first = limiter.slot("u-1", False)
        await drain(first.wait())
        with pytest.raises(LimitExceeded) as caught:
            await drain(limiter.slot("u-1", False).wait())
        assert caught.value.code == "busy" and "停止" in caught.value.message
        other = limiter.slot("u-2", False)
        assert await drain(other.wait()) == [], "別人不受影響"
        first.release()
        again = limiter.slot("u-1", False)
        assert await drain(again.wait()) == [], "放掉之後同一個人可以再問"
        # 被擋下來的那一個不能順手把人家的名額清掉
        limiter.active_users.add("u-3")
        loser = limiter.slot("u-3", False)
        with pytest.raises(LimitExceeded):
            await drain(loser.wait())
        loser.release()
        assert "u-3" in limiter.active_users
    run(scenario())


def test_release_can_be_called_twice_and_frees_the_name():
    async def scenario():
        slot = limiter.slot("u-1", True)
        await drain(slot.wait())
        slot.release()
        slot.release()
        assert limiter.active_users == set() and limiter.deep_gate.active == 0
    run(scenario())


# ───────────── 一般問答不排隊、沒有次數上限 ─────────────

def test_normal_answers_never_queue_however_busy_deep_answers_are(monkeypatch):
    monkeypatch.setattr(config, "deep_max_concurrent", 1)

    async def scenario():
        deep = limiter.slot("deep-user", True)
        await drain(deep.wait())
        slots = [limiter.slot(f"u-{i}", False) for i in range(30)]
        for slot in slots:
            assert await drain(slot.wait()) == [], "一般問答不受任何同時上限影響"
        for slot in slots:
            slot.release()
        deep.release()
        assert limiter.deep_gate.waiting() == 0
    run(scenario())


def test_there_is_no_per_minute_or_daily_limit():
    for _ in range(300):
        limiter.check("u-1", False)
        limiter.check("u-2", True)
    assert not hasattr(config, "rate_per_minute") and not hasattr(config, "daily_limit")


# ───────────── 「再想深入一點」的排隊 ─────────────

def test_deep_answers_wait_their_turn_in_order_and_only_say_please_wait(monkeypatch):
    monkeypatch.setattr(config, "deep_max_concurrent", 1)

    async def scenario():
        a, b, c = (limiter.slot(name, True) for name in ("a", "b", "c"))
        assert await drain(a.wait()) == []
        order = []

        async def go(name, slot):
            events = await drain(slot.wait())
            order.append(name)
            return events

        tasks = [asyncio.create_task(go("b", b)), asyncio.create_task(go("c", c))]
        await asyncio.sleep(0.2)
        assert limiter.deep_gate.waiting() == 2 and order == [] and limiter.deep_gate.active == 1
        a.release()
        await asyncio.sleep(0.2)
        assert order == ["b"] and limiter.deep_gate.active == 1, "一次只放一位進來，而且是排最前面的"
        b.release()
        await asyncio.sleep(0.2)
        assert order == ["b", "c"]
        c.release()
        return [await t for t in tasks]

    events_b, events_c = run(scenario())
    for events in (events_b, events_c):
        assert [(e["step"], e["status"]) for e in events] == [("queue", "running"), ("queue", "done")]
        assert all("ahead" not in e for e in events), "只說請稍後，不報還有幾位"
    assert limiter.deep_gate.active == 0 and limiter.active_users == set()


def test_leaving_the_queue_gives_the_place_up_and_leaks_nothing(monkeypatch):
    monkeypatch.setattr(config, "deep_max_concurrent", 1)

    async def scenario():
        holder = limiter.slot("holder", True)
        await drain(holder.wait())
        waiting = limiter.slot("waiter", True)
        agen = waiting.wait()
        assert (await agen.__anext__())["status"] == "running" and limiter.deep_gate.waiting() == 1
        await agen.aclose()          # 員工關掉視窗
        waiting.release()
        assert limiter.deep_gate.waiting() == 0 and "waiter" not in limiter.active_users
        holder.release()
        assert limiter.deep_gate.active == 0
        later = limiter.slot("later", True)
        assert await drain(later.wait()) == [], "名額沒有被卡住：下一個人立刻進得來"
        later.release()
    run(scenario())


def test_waiting_too_long_gives_up_with_a_friendly_message(monkeypatch):
    monkeypatch.setattr(config, "deep_max_concurrent", 1)
    monkeypatch.setattr(config, "queue_max_wait_seconds", 1)

    async def scenario():
        holder = limiter.slot("holder", True)
        await drain(holder.wait())
        late = limiter.slot("late", True)
        with pytest.raises(LimitExceeded) as caught:
            await drain(late.wait())
        late.release()
        assert caught.value.code == "timeout" and "稍後" in caught.value.message
        assert limiter.deep_gate.waiting() == 0 and "late" not in limiter.active_users
        holder.release()
    run(scenario())


def test_a_full_deep_queue_turns_new_deep_requests_away_but_not_normal_ones(monkeypatch):
    monkeypatch.setattr(config, "deep_max_concurrent", 1)
    monkeypatch.setattr(config, "queue_max_waiting", 2)

    async def scenario():
        holder = limiter.slot("holder", True)
        await drain(holder.wait())
        waiters = [asyncio.create_task(drain(limiter.slot(f"w{i}", True).wait())) for i in range(2)]
        await asyncio.sleep(0.2)
        with pytest.raises(LimitExceeded) as caught:
            limiter.check("newcomer", True)
        assert caught.value.code == "full" and caught.value.status == 503 and "人太多" in caught.value.message
        limiter.check("newcomer", False)     # 一般問答照常
        for task in waiters:
            task.cancel()
        await asyncio.gather(*waiters, return_exceptions=True)
        holder.release()
    run(scenario())


# ───────────── 路由 ─────────────

def _post(client, question="出差報帳要附什麼？", deep=False, sub="u-1"):
    return client.post("/api/chat", json={"question": question, "deep": deep}, cookies=session_cookie(sub=sub))


def _events(response):
    return [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]


def test_someone_already_answering_gets_429_and_nothing_is_saved(fake, monkeypatch):
    created = []
    monkeypatch.setattr(conversation_store, "create_conversation", lambda user, question: created.append(question) or "id-1")
    limiter.active_users.add("u-1")
    response = _post(TestClient(app))
    assert response.status_code == 429 and "停止" in response.json()["detail"]
    assert created == [], "被擋的問題不會留在紀錄裡"
    assert _post(TestClient(app), sub="u-2").status_code == 200


def test_many_quick_questions_from_different_people_are_all_answered(fake):
    client = TestClient(app)
    assert [_post(client, sub=f"u-{i}").status_code for i in range(20)] == [200] * 20


def test_a_deep_answer_waits_with_please_wait_then_answers(fake, monkeypatch):
    monkeypatch.setattr(config, "deep_max_concurrent", 1)

    async def scenario():
        holder = limiter.deep_gate.enter()           # 把唯一的深入思考名額佔住
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://assistant") as client:
            task = asyncio.create_task(client.post(
                "/api/chat", json={"question": "出差報帳要附什麼？", "deep": True}, cookies=session_cookie()))
            await asyncio.sleep(0.5)
            assert limiter.deep_gate.waiting() == 1 and "u-1" in limiter.active_users
            holder.release()
            return await task
    events = _events(run(scenario()))
    kinds = [(e["type"], e.get("step"), e.get("status")) for e in events if e["type"] in ("conversation", "progress")]
    assert kinds[0][0] == "conversation"
    assert ("progress", "queue", "running") in kinds and ("progress", "queue", "done") in kinds
    assert kinds.index(("progress", "queue", "done")) < kinds.index(("progress", "understand", "running"))
    assert all("ahead" not in e for e in events if e.get("step") == "queue")
    assert events[-1]["type"] == "done" and any(e["type"] == "delta" for e in events)
    assert limiter.deep_gate.active == 0 and limiter.active_users == set()


def test_a_normal_answer_is_never_held_up_by_a_busy_deep_gate(fake, monkeypatch):
    monkeypatch.setattr(config, "deep_max_concurrent", 1)

    async def scenario():
        holder = limiter.deep_gate.enter()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://assistant") as client:
            response = await client.post("/api/chat", json={"question": "出差報帳要附什麼？"}, cookies=session_cookie())
        holder.release()
        return response
    events = _events(run(scenario()))
    assert not any(e.get("step") == "queue" for e in events) and events[-1]["type"] == "done"


def test_giving_up_the_queue_is_not_counted_as_an_answer(fake, monkeypatch):
    monkeypatch.setattr(config, "deep_max_concurrent", 1)
    monkeypatch.setattr(config, "queue_max_wait_seconds", 1)
    audits = []
    monkeypatch.setattr(conversation_store, "save_audit", lambda *args, **kwargs: audits.append(args))

    async def scenario():
        holder = limiter.deep_gate.enter()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://assistant") as client:
            response = await client.post(
                "/api/chat", json={"question": "出差報帳要附什麼？", "deep": True}, cookies=session_cookie())
        holder.release()
        return response
    events = _events(run(scenario()))
    assert events[-1]["type"] == "error" and events[-1]["limit"] is True and "稍後" in events[-1]["message"]
    assert audits == [], "等不到名額不是一次回答，不進稽核"
    assert limiter.deep_gate.waiting() == 0 and limiter.active_users == set()


def test_closing_the_stream_mid_answer_frees_the_place(fake):
    async def scenario():
        slot = limiter.slot("u-1", True)
        stream = routes_chat._guarded(slot, USER, "出差報帳要附什麼？", [], True)
        await stream.__anext__()
        assert "u-1" in limiter.active_users and limiter.deep_gate.active == 1
        await stream.aclose()                   # 員工關掉視窗
        assert limiter.deep_gate.active == 0 and limiter.active_users == set()
    run(scenario())
