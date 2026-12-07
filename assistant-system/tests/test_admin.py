"""V1-S4-05／06／10：管理頁（只有 assistant:admin）的統計與設定。真的 Postgres、真的路由；只有 IAM／RAG／Gateway 的網路是假的。
統計只有數字，絕不能出現任何員工的問題、回答、出處或標題。"""

import asyncio
import inspect
import json
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import httpx
import pytest
from conftest import TEST_SCHEMA
from fastapi.testclient import TestClient

from backend import admin_store, conversation_store, settings_runtime
from backend.config import config
from backend.limits import limiter
from backend.main import app
from backend.session_auth import SESSION_COOKIE_NAME, sign_data

ADMIN = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
USER = "11111111-1111-1111-1111-111111111111"
STATIC = Path(__file__).resolve().parents[1] / "backend" / "static"
SECRET_QUESTION = "公司明年的裁員名單是什麼"


@pytest.fixture(autouse=True)
def restore_settings(monkeypatch):
    """管理頁會直接改 config；測完要改回去，不影響別的測試。"""
    for key in settings_runtime.KEYS:
        monkeypatch.setattr(config, key, getattr(config, key))


def _client(sub=USER, roles=("assistant:user",)) -> TestClient:
    client = TestClient(app, follow_redirects=False)
    client.cookies.set(SESSION_COOKIE_NAME, sign_data({
        "subject_id": sub, "username": "x", "displayName": "測試", "roles": list(roles), "exp": int(time.time()) + 600,
    }))
    return client


def _admin() -> TestClient:
    return _client(ADMIN, ("assistant:admin",))


def _rows(db, sql, *args):
    cur = db.cursor()
    cur.execute(sql, args)
    return cur.fetchall()


# ───────────── 誰能進來 ─────────────

def test_only_admins_reach_the_admin_api_and_page(clean_history_tables, fake_network):
    anonymous = TestClient(app, follow_redirects=False)
    for method, path in (("get", "/api/admin/stats"), ("get", "/api/admin/settings"), ("put", "/api/admin/settings")):
        assert getattr(anonymous, method)(path).status_code == 401
        user_response = getattr(_client(), method)(path)
        assert user_response.status_code == 403 and "管理者" in user_response.json()["detail"]
    assert _admin().get("/api/admin/stats").status_code == 200
    assert _admin().get("/api/admin/settings").status_code == 200

    assert anonymous.get("/admin").headers["location"] == "/login?next=/admin"
    assert _client().get("/admin").status_code == 403
    page = _admin().get("/admin")
    assert page.status_code == 200 and "charset=utf-8" in page.headers["content-type"].lower() and "工具間助理・管理" in page.text
    assert anonymous.get("/login?next=/admin").status_code == 303


def test_admin_page_has_no_inline_script_or_style_and_every_file_it_loads_exists(clean_history_tables, fake_network):
    html = _admin().get("/admin").text
    assert not re.search(r"<script(?![^>]*\bsrc=)", html) and "<style" not in html and not re.search(r"\sstyle=|\son\w+=", html)
    files = re.findall(r'(?:src|href)="(/static/[^"]+)"', html)
    assert "/static/admin/admin.js" in files and "/static/admin/admin.css" in files
    for path in files:
        assert TestClient(app).get(path).status_code == 200, path
    # 管理頁程式也不自己組 HTML、不把任何東西存在瀏覽器裡
    code = (STATIC / "admin" / "admin.js").read_text(encoding="utf-8") + (STATIC / "admin" / "format.js").read_text(encoding="utf-8")
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|localStorage|sessionStorage|eval\(", code)


# ───────────── 設定 ─────────────

def test_settings_are_saved_applied_and_remember_who_changed_them(clean_history_tables, fake_network):
    admin = _admin()
    before = admin.get("/api/admin/settings").json()["settings"]
    assert set(before) == set(settings_runtime.KEYS)

    response = admin.put("/api/admin/settings", json={"paused": True, "deep_max_concurrent": 3, "llm_model": "qwen3:14b"})
    assert response.status_code == 200
    assert response.json()["settings"] == {**before, "paused": True, "deep_max_concurrent": 3, "llm_model": "qwen3:14b"}
    assert (config.paused, config.deep_max_concurrent, config.llm_model) == (True, 3, "qwen3:14b")
    saved = {row[0]: (row[1], str(row[2])) for row in _rows(
        clean_history_tables, f"SELECT key, value, updated_by FROM {TEST_SCHEMA}.settings")}
    assert saved == {"paused": (True, ADMIN), "deep_max_concurrent": (3, ADMIN), "llm_model": ("qwen3:14b", ADMIN)}
    assert admin.put("/api/admin/settings", json={"general_knowledge_enabled": False}).json()["settings"]["paused"] is True, "只改有送來的"


@pytest.mark.parametrize("body", [
    {"deep_max_concurrent": 0}, {"deep_max_concurrent": 21}, {"deep_max_concurrent": "abc"},
    {"llm_model": ""}, {"llm_model": "a b"}, {"llm_model": "x;rm -rf"}, {"llm_model": "x" * 101},
    {"paused": "maybe"}, {"api_key": "x"}, {"llm_api_key": "sk-1"}, {"rag_url": "http://evil"},
])
def test_bad_settings_are_refused_and_nothing_changes(clean_history_tables, fake_network, body):
    before = settings_runtime.effective()
    assert _admin().put("/api/admin/settings", json=body).status_code == 422
    assert settings_runtime.effective() == before
    assert _rows(clean_history_tables, f"SELECT * FROM {TEST_SCHEMA}.settings") == []


def test_an_empty_update_is_refused(clean_history_tables, fake_network):
    assert _admin().put("/api/admin/settings", json={}).status_code == 400
    assert _admin().put("/api/admin/settings", json={"paused": None}).status_code == 400


def test_a_failed_save_is_never_shown_as_applied(clean_history_tables, fake_network, monkeypatch):
    def broken(values, user_id):
        raise RuntimeError("資料庫暫時連不上")
    monkeypatch.setattr(admin_store, "write_settings", broken)
    before = settings_runtime.effective()
    response = _admin().put("/api/admin/settings", json={"paused": True})
    assert response.status_code == 503 and "沒有存成功" in response.json()["detail"]
    assert settings_runtime.effective() == before


def test_saved_settings_come_back_after_a_restart_and_bad_ones_are_ignored(clean_history_tables, fake_network, monkeypatch):
    admin_store.write_settings({"paused": True, "llm_model": "qwen3:14b", "deep_enabled": False}, ADMIN)
    admin = clean_history_tables.cursor()
    admin.execute(f"INSERT INTO {TEST_SCHEMA}.settings(key,value) VALUES ('deep_max_concurrent', '999'::jsonb)")  # 有人手動改壞
    for key, value in {"paused": False, "llm_model": "other", "deep_enabled": True, "deep_max_concurrent": 1}.items():
        monkeypatch.setattr(config, key, value)
    applied = settings_runtime.load_from_db()
    assert applied == {"paused": True, "llm_model": "qwen3:14b", "deep_enabled": False}
    assert (config.paused, config.llm_model, config.deep_enabled, config.deep_max_concurrent) == (True, "qwen3:14b", False, 1)


def test_startup_survives_an_unavailable_database_and_a_missing_database_config(fake_network, monkeypatch):
    def broken():
        raise RuntimeError("down")
    monkeypatch.setattr(admin_store, "read_settings", broken)
    monkeypatch.setattr(config, "paused", False)
    assert settings_runtime.load_from_db() == {} and config.paused is False
    monkeypatch.setattr(config, "db_password", "")
    monkeypatch.setattr(admin_store, "read_settings", lambda: (_ for _ in ()).throw(AssertionError("不該連資料庫")))
    assert settings_runtime.load_from_db() == {}


# ───────────── 總開關 ─────────────

def test_pausing_stops_new_questions_without_saving_anything_and_resuming_restores_them(clean_history_tables, fake_network):
    admin, alice = _admin(), _client()
    assert alice.get("/api/status").json()["paused"] is False and alice.get("/api/status").json()["ready"] is True
    admin.put("/api/admin/settings", json={"paused": True})
    status = alice.get("/api/status").json()
    assert status["paused"] is True and status["ready"] is False and status["is_admin"] is False
    refused = alice.post("/api/chat", json={"question": SECRET_QUESTION})
    assert refused.status_code == 503 and "暫時停止服務" in refused.json()["detail"]
    assert _rows(clean_history_tables, f"SELECT * FROM {TEST_SCHEMA}.conversations") == [], "暫停時不建對話、不存問題"
    assert alice.get("/api/conversations").status_code == 200, "歷史對話仍然可以看"
    assert admin.get("/api/status").json()["is_admin"] is True

    admin.put("/api/admin/settings", json={"paused": False})
    assert alice.post("/api/chat", json={"question": "出差報帳要附什麼？"}).status_code == 200


def test_raising_the_deep_limit_lets_waiting_people_in_at_once(clean_history_tables, fake_network, monkeypatch):
    monkeypatch.setattr(config, "deep_max_concurrent", 1)

    async def scenario():
        holder, waiter = limiter.deep_gate.enter(), limiter.deep_gate.enter()
        assert holder.granted and not waiter.granted
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://assistant") as client:
            response = await client.put("/api/admin/settings", json={"deep_max_concurrent": 2}, cookies={
                SESSION_COOKIE_NAME: sign_data({"subject_id": ADMIN, "roles": ["assistant:admin"], "exp": int(time.time()) + 600})})
        assert response.status_code == 200
        return waiter.granted
    assert asyncio.run(scenario()) is True


# ───────────── 統計 ─────────────

def _seed(db):
    """(使用者, 幾天前, 狀態, 深入, 完整耗時, 首字, 排隊, 失敗)"""
    cur = db.cursor()
    users = {name: str(uuid.uuid4()) for name in ("u1", "u2", "u3", "u4", "u5")}
    rows = [
        ("u1", 0, "grounded", False, 3000, 800, None, False), ("u1", 0, "partial", False, 5000, 1200, None, False),
        ("u2", 0, "general", False, 2000, None, None, False), ("u2", 0, "not_found", False, 100, None, None, False),
        ("u3", 0, "unavailable", False, 4000, 900, None, False), ("u3", 0, "unavailable", True, 1500, None, 4000, True),
        ("u1", 0, "grounded", True, 9000, 2000, 3000, False), ("u4", 1, "grounded", False, 1000, 700, None, False),
        ("u5", 40, "grounded", False, 1000, 100, None, False),
    ]
    for user, days_ago, state, deep, duration, first, queue, failed in rows:
        cur.execute(
            f"INSERT INTO {TEST_SCHEMA}.query_audit(user_id,occurred_at,state,deep,duration_ms,first_token_ms,queue_ms,failed) "
            "VALUES (%s, now() - make_interval(days => %s), %s, %s, %s, %s, %s, %s)",
            (users[user], days_ago, state, deep, duration, first, queue, failed),
        )
    for rating, days_ago in (("helpful", 0), ("helpful", 0), ("not_helpful", 0), ("helpful", 40)):
        cur.execute(
            f"INSERT INTO {TEST_SCHEMA}.answer_feedback(message_id,user_id,rating,updated_at) "
            "VALUES (%s, %s, %s, now() - make_interval(days => %s))",
            (str(uuid.uuid4()), users["u1"], rating, days_ago),
        )


def test_stats_are_computed_from_the_audit_and_feedback_tables(clean_history_tables, fake_network):
    _seed(clean_history_tables)
    stats = _admin().get("/api/admin/stats?days=7").json()
    assert (stats["days"], stats["total"], stats["users"], stats["deep"], stats["failed"]) == (7, 8, 4, 2, 1)
    assert stats["failure_rate"] == 0.125
    assert stats["answers"] == {"grounded": 4, "not_found": 2, "kb_unavailable": 1, "grounded_rate": 0.5714, "not_found_rate": 0.2857}
    assert stats["feedback"] == {"helpful": 2, "not_helpful": 1, "rated": 3, "helpful_rate": 0.6667, "rated_rate": 0.4286}
    assert stats["timings_ms"] == {
        "first_token_p50": 900, "first_token_p90": 1680, "total_p50": 3000, "total_p90": 6600, "queued": 2, "queue_avg": 3500}
    assert [(day["total"], day["deep"], day["failed"]) for day in stats["daily"]] == [(1, 0, 0), (7, 2, 1)]
    assert stats["daily"][0]["day"] < stats["daily"][1]["day"]


def test_stats_period_filters_by_taipei_day(clean_history_tables, fake_network):
    _seed(clean_history_tables)
    admin = _admin()
    assert admin.get("/api/admin/stats?days=1").json()["total"] == 7, "今天只算今天的"
    assert admin.get("/api/admin/stats?days=30").json()["total"] == 8
    assert admin.get("/api/admin/stats?days=90").json()["total"] == 9
    assert admin.get("/api/admin/stats").json()["days"] == 7
    for bad in ("0", "91", "abc", "-1"):
        assert admin.get(f"/api/admin/stats?days={bad}").status_code == 422


def test_stats_with_no_data_have_no_division_by_zero(clean_history_tables, fake_network):
    stats = _admin().get("/api/admin/stats").json()
    assert stats["total"] == 0 and stats["failure_rate"] is None and stats["daily"] == []
    assert stats["answers"]["grounded_rate"] is None and stats["feedback"]["helpful_rate"] is None
    assert stats["timings_ms"]["first_token_p50"] is None and stats["timings_ms"]["queued"] == 0


def test_nothing_an_employee_wrote_can_reach_the_admin_pages(clean_history_tables, fake_network):
    alice = _client()
    events = [json.loads(line[5:]) for line in alice.post("/api/chat", json={"question": SECRET_QUESTION}).text.splitlines()
              if line.startswith("data:")]
    message_id = next(e["message_id"] for e in events if e["type"] == "done")
    alice.put(f"/api/messages/{message_id}/feedback", json={"rating": "helpful"})
    admin = _admin()
    everything = json.dumps([admin.get("/api/admin/stats?days=30").json(), admin.get("/api/admin/settings").json()], ensure_ascii=False)
    for secret in (SECRET_QUESTION, "出差報帳", "機票", "測試"):
        assert secret not in everything
    source = inspect.getsource(admin_store)
    assert not re.search(r"(FROM|JOIN)\s+(messages|conversations)\b", source, re.I), "統計不能碰對話與訊息的資料表"


def test_every_answer_leaves_timings_and_failures_in_the_audit(clean_history_tables, fake_network):
    alice = _client()
    alice.post("/api/chat", json={"question": "出差報帳要附什麼？"})
    fake_network.llm_status = 503
    alice.post("/api/chat", json={"question": "再問一題"})
    rows = _rows(clean_history_tables, f"SELECT failed, first_token_ms, queue_ms, duration_ms FROM {TEST_SCHEMA}.query_audit ORDER BY id")
    assert [row[0] for row in rows] == [False, True]
    assert rows[0][1] is not None and rows[0][1] >= 0 and rows[0][2] is None, "有首字時間、沒排隊"
    assert rows[1][1] is None, "出錯沒有首字"
    stats = _admin().get("/api/admin/stats").json()
    assert (stats["total"], stats["failed"], stats["failure_rate"]) == (2, 1, 0.5)


def test_a_queued_deep_answer_records_how_long_it_waited(clean_history_tables, fake_network, monkeypatch):
    monkeypatch.setattr(config, "deep_max_concurrent", 1)

    async def scenario():
        holder = limiter.deep_gate.enter()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://assistant") as client:
            task = asyncio.create_task(client.post(
                "/api/chat", json={"question": "出差報帳要附什麼？", "deep": True}, cookies={
                    SESSION_COOKIE_NAME: sign_data({"subject_id": USER, "roles": ["assistant:user"], "exp": int(time.time()) + 600})}))
            await asyncio.sleep(0.6)
            holder.release()
            return await task
    assert asyncio.run(scenario()).status_code == 200
    queue_ms = _rows(clean_history_tables, f"SELECT queue_ms, deep FROM {TEST_SCHEMA}.query_audit")[0]
    assert queue_ms[0] >= 400 and queue_ms[1] is True


# ───────────── 前端純函式（Node）─────────────

@pytest.mark.skipif(shutil.which("node") is None, reason="需要 Node.js 才能執行前端純函式的檢查")
def test_admin_page_number_formatting_works_when_actually_executed():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "package.json").write_text('{"type":"module"}', encoding="utf-8")
        for name in ("widget", "admin"):
            (root / name).mkdir()
            shutil.copy(STATIC / name / "format.js", root / name / "format.js")
        (root / "checks.js").write_text(
            """
            import assert from "node:assert/strict";
            import { cardsFrom, changedSettings, itemRow, millis, parseQuestions, percent, replaySummary, scoreText, sweepRow } from "./admin/format.js";

            assert.equal(percent(0.5714), "57%");
            assert.equal(percent(0), "0%");
            assert.equal(percent(null), "—", "還沒有資料不是 0%");
            assert.equal(millis(null), "—");
            assert.equal(millis(900), "900 毫秒");
            assert.equal(millis(1680), "1.7 秒");

            const empty = cardsFrom({ total: 0, users: 0, answers: {}, feedback: {}, timings_ms: {}, failure_rate: null });
            assert.equal(empty.length, 10);
            assert.equal(empty.find((c) => c.label === "建議問題被點").value, "0");
            assert.equal(empty.find((c) => c.label === "建議問題被點").hint, "還沒有人點過建議問題");
            assert.ok(empty.every((card) => !card.value.includes("NaN") && !card.value.includes("undefined") && !card.hint.includes("undefined")));
            assert.equal(empty.find((c) => c.label === "有依據的回答").value, "—");
            assert.equal(empty.find((c) => c.label === "排隊").hint, "沒有人排隊");

            const full = cardsFrom({
              total: 8, users: 4, deep: 2, failed: 1, failure_rate: 0.125,
              answers: { grounded: 4, not_found: 2, kb_unavailable: 1, grounded_rate: 0.5714, not_found_rate: 0.2857 },
              feedback: { helpful: 2, not_helpful: 1, rated: 3, helpful_rate: 0.6667, rated_rate: 0.4286 },
              timings_ms: { first_token_p50: 900, first_token_p90: 1680, total_p50: 3000, total_p90: 6600, queued: 2, queue_avg: 3500 },
              suggestions: { clicks: 12, distinct: 5, helpful: 3, not_helpful: 1 },
            });
            const byLabel = Object.fromEntries(full.map((c) => [c.label, c]));
            assert.equal(byLabel["提問次數"].value, "8");
            assert.equal(byLabel["失敗率"].value, "13%");
            assert.equal(byLabel["首字時間（中位／90%）"].value, "900 毫秒 ／ 1.7 秒");
            assert.equal(byLabel["排隊"].hint, "平均等 3.5 秒");
            assert.equal(byLabel["有幫助"].value, "67%");
            assert.equal(byLabel["建議問題被點"].value, "12");
            assert.match(byLabel["建議問題被點"].hint, /5 則不同的問題.*有幫助 3.*沒幫助 1/);

            // 只送有改的項目
            assert.deepEqual(changedSettings({ paused: false, deep_max_concurrent: 1, llm_model: "a" },
                                             { paused: true, deep_max_concurrent: 1, llm_model: "a" }), { paused: true });
            assert.deepEqual(changedSettings({ paused: false }, { paused: false }), {});

            // 校準回放：一行一題，行首 + 是應該查得到、- 是不應該查得到；空行與只有符號的行略過
            const parsed = parseQuestions(`+ 出差報帳要附什麼？

            - 公司明年股價會漲嗎？
            一行沒有標示的問題
            +
            -   `);
            assert.deepEqual(parsed.items, [
              { text: "出差報帳要附什麼？", expect: "answer" },
              { text: "公司明年股價會漲嗎？", expect: "no_answer" },
              { text: "一行沒有標示的問題", expect: null },
            ]);
            assert.equal(parsed.skipped, 0);
            const many = parseQuestions(Array.from({ length: 105 }, (_, i) => `問題${i}`).join("\\n"));
            assert.equal(many.items.length, 100);
            assert.equal(many.skipped, 5, "超過上限的不送，並回報略過幾題");
            assert.equal(parseQuestions("x".repeat(900)).items[0].text.length, 800, "太長的截到伺服器接受的長度");
            assert.deepEqual(parseQuestions(null), { items: [], skipped: 0 });

            assert.equal(scoreText(0.5), "0.500");
            assert.equal(scoreText(null), "—");
            assert.deepEqual(itemRow({ index: 0, expect: "answer", top_score: 0.8123, top_keyword_score: 0.4,
                                       best: { title: "出差報帳", collection_key: "規章" }, error: null }),
                             ["1", "應查得到", "0.812", "0.400", "出差報帳（規章）"]);
            assert.deepEqual(itemRow({ index: 4, expect: null, top_score: null, top_keyword_score: null, best: null, error: null }),
                             ["5", "—", "—", "—", "沒有查到任何資料"]);
            assert.equal(itemRow({ index: 1, expect: "no_answer", error: "知識庫暫時連不上" })[4], "知識庫暫時連不上", "失敗要說原因，不顯示成 0 分");

            const row = { threshold: 0.65, found: 3, missed: 1, wrongly_answered: 0, correctly_declined: 4, recall: 0.75, false_answer_rate: 0 };
            assert.deepEqual(sweepRow(row, { threshold: 0.65 }), { best: true, cells: ["0.65", "3 / 4", "0 / 4", "75%", "0%"] });
            assert.equal(sweepRow(row, { threshold: 0.5 }).best, false);
            assert.equal(sweepRow(row, null).best, false);
            assert.equal(sweepRow({ ...row, found: 0, missed: 0, recall: null }, null).cells[1], "—");

            const counts = { total: 8, errors: 1, should_answer: 4, should_not_answer: 3, unlabelled: 0 };
            assert.match(replaySummary({ counts, suggested: { threshold: 0.65, recall: 0.75, false_answer_rate: 0 } }, 2),
                         /共 8 題.*1 題查詢失敗.*略過 2 題.*建議門檻 0\.65.*75%.*0%/);
            assert.match(replaySummary({ counts, suggested: null }), /不給建議門檻/);
            console.log("node checks passed");
            """,
            encoding="utf-8",
        )
        result = subprocess.run(["node", str(root / "checks.js")], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "node checks passed" in result.stdout
