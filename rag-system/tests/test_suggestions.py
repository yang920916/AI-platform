"""建議問題（工具間助理 V1-S6-01～08 的 RAG 端）與「查看原文」：
- 背景 worker 替「開放給助理的知識庫」文件產生問題，回頭用 RAG 自己的檢索查一次，查不到原文件的丟掉；
- 文件沒變就不重做、改了就重做、刪了就一併消失（而且是「立刻」，不是等清理）；
- 每次讀取都重新檢查提問者的權限；
- 「查看原文」的權限與查詢同一套。

測的是真的函式與真的資料庫；只有 AI（FakeSuggestClient）與向量（依關鍵字決定方向的假向量，
讓「查得到／查不到」可以預測）是假的。"""

import time

import backend.collections_repo as collections_repo
import backend.database as database
import backend.session_auth as session_auth
import backend.user_assertion_auth as user_assertion_auth

import pytest


@pytest.fixture(autouse=True)
def _assistant_is_a_connected_system(app_client, monkeypatch):
    """工具間助理的金鑰只在這個檔案裡「設好」：全域設定會讓其他測試看到的可接入系統多一個。"""
    monkeypatch.setitem(app_client.suggestions.config.system_api_keys, "assistant", "test-assistant-key")


# 假向量：依內容有沒有某個主題詞決定方向，所以「問報帳 → 查到報帳文件」可以預測
TOPICS = ["報帳", "請假", "資安"]


def _topic_vector(text: str) -> list[float]:
    vector = [0.01, 0.01, 0.01, 0.01]
    for index, topic in enumerate(TOPICS):
        if topic in text:
            vector[index] = 1.0
    return vector


def _admin(app_client):
    app_client.client.cookies.set(
        session_auth.SESSION_COOKIE_NAME,
        session_auth.sign_data({"subject_id": "admin1", "username": "admin1", "roles": ["rag:admin"], "exp": int(time.time()) + 3600}),
    )


def _me_headers(monkeypatch, app_client, subject_id="u1", department="業務部", client_system="assistant"):
    monkeypatch.setattr(user_assertion_auth, "verify_user_assertion", lambda token: {
        "sub": subject_id, "azp": client_system, "department": department, "roles": ["rag:user"],
    })
    return {"Authorization": "Bearer fake", "X-System-Key": app_client.system_key_header(client_system)}


def _collection_id(key="faq"):
    with database.db() as conn:
        return str(collections_repo.get_active_generation_row(conn, "rag-system", key).id)


def _setup(app_client, docs: dict[str, str], *, key="faq", open_to_assistant=True):
    """建一個原生知識庫、寫入文件、（預設）開放給助理。回傳 {標題: external_ref}。"""
    app_client.fake_embedding.embed = _topic_vector
    _admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": key})
    base = f"/v1/admin/collections/rag-system/{key}/documents"
    for title, body in docs.items():
        assert app_client.client.post(base, json={"title": title, "body": body}).status_code == 200
    app_client.client.put(f"/v1/admin/collections/rag-system/{key}/permissions", json={"visibility_scope": "company"})
    if open_to_assistant:
        app_client.client.post(f"/v1/admin/collections/rag-system/{key}/clients", json={"client_system": "assistant"})
    return _refs(app_client, key)


def _refs(app_client, key="faq") -> dict[str, str]:
    _admin(app_client)
    documents = app_client.client.get(f"/v1/admin/collections/rag-system/{key}/documents").json()["documents"]
    return {doc["metadata"]["title"]: doc["external_ref"] for doc in documents}


DOCS = {
    "出差報帳規定": "出差回來七天內要完成報帳，單據包含車票與住宿發票，超過期限不予受理。",
    "請假辦法": "請假要在前一天填寫假單並經主管核准，臨時請假當天上午十點前通知主管。",
}


def _llm_by_title(replies: dict[str, list[str]]):
    """依文件標題回不同的問題清單（JSON）。"""
    import json

    def reply(_system, user):
        for title, questions in replies.items():
            if f"文件標題：{title}" in user:
                return json.dumps({"questions": questions}, ensure_ascii=False)
        return '{"questions": []}'

    return reply


GOOD = {
    "出差報帳規定": ["出差回來要在幾天內報帳？", "報帳要附哪些單據？"],
    "請假辦法": ["請假要提前多久申請？"],
}


def _generate(app_client, replies=None):
    app_client.fake_llm.reply = _llm_by_title(replies or GOOD)
    outcomes = []
    while True:
        outcome = app_client.suggestions.process_batch()
        outcomes.append(outcome)
        if outcome != "worked":
            return outcomes


def _suggestions(app_client, monkeypatch, body=None, **headers):
    return app_client.client.post("/v1/me/suggestions", json=body or {}, headers=_me_headers(monkeypatch, app_client, **headers))


def _questions(response) -> list[str]:
    assert response.status_code == 200, response.text
    return sorted(item["question"] for item in response.json()["suggestions"])


# ---------------------------------------------------------------- 純函式：解析與整理

def test_parse_questions_accepts_json_array_fenced_and_loose_lines(app_client):
    parse = app_client.suggestions.parse_questions
    assert parse('{"questions": ["甲？", "乙？"]}') == ["甲？", "乙？"]
    assert parse('好的：\n```json\n{"questions": ["甲？"]}\n```') == ["甲？"]
    assert parse('["甲？", "乙？"]') == ["甲？", "乙？"]
    assert parse("1. 報帳要附什麼？\n2. 幾天內報帳？\n說明文字") == ["1. 報帳要附什麼？", "2. 幾天內報帳？"]
    assert parse("完全沒有問題") == []
    assert parse('{"questions": "不是清單"}') == []


def test_clean_questions_enforces_standalone_readable_questions(app_client):
    clean = app_client.suggestions.clean_questions
    assert clean(["1. 報帳要附哪些單據？", "- Q: 請假要提前多久申請?"]) == ["報帳要附哪些單據？", "請假要提前多久申請？"]
    # 沒有問號但明顯是問句：補上；既不是問號結尾也沒有疑問詞：丟掉
    assert clean(["報帳要附哪些單據"]) == ["報帳要附哪些單據？"]
    assert clean(["報帳的單據規定"]) == []
    # 不能指向「這份文件」：員工看建議問題時手上沒有文件
    assert clean(["這份文件說報帳期限是幾天？", "本文提到的單據有哪些？", "文中的期限是多久？", "上述規定何時生效？"]) == []
    assert clean(["網址 https://example.com 怎麼用？"]) == []
    assert clean(["短嗎？", "這" * 61 + "？"]) == []
    # 重複（含空白差異）只留一個
    assert clean(["報帳要附哪些單據？", "報帳要附 哪些單據？"]) == ["報帳要附哪些單據？"]
    assert clean([123, None]) == []


# ---------------------------------------------------------------- 產生、回頭檢查、讀取

def test_generated_questions_are_verified_against_the_original_document(app_client, monkeypatch):
    _setup(app_client, DOCS)
    # 請假文件的問題裡混一個其實是在問報帳的：回頭檢索會先找到報帳文件，所以要被丟掉
    replies = {"出差報帳規定": GOOD["出差報帳規定"], "請假辦法": ["請假要提前多久申請？", "報帳單據要附哪些？"]}
    app_client.suggestions.config.suggest_verify_top_k = 1
    outcomes = _generate(app_client, replies)
    assert outcomes[-1] == "idle" and "worked" in outcomes

    assert _questions(_suggestions(app_client, monkeypatch)) == sorted(
        ["出差回來要在幾天內報帳？", "報帳要附哪些單據？", "請假要提前多久申請？"]
    )


def test_unchanged_documents_are_not_regenerated(app_client, monkeypatch):
    _setup(app_client, DOCS)
    _generate(app_client)
    calls = len(app_client.fake_llm.calls)
    assert calls == 2  # 兩份文件各問一次

    assert app_client.suggestions.process_batch() == "idle"
    assert len(app_client.fake_llm.calls) == calls


def test_changed_document_hides_old_questions_at_once_and_regenerates(app_client, monkeypatch):
    refs = _setup(app_client, DOCS)
    _generate(app_client)
    assert "請假要提前多久申請？" in _questions(_suggestions(app_client, monkeypatch))

    _admin(app_client)
    r = app_client.client.patch(
        f"/v1/admin/collections/rag-system/faq/documents/{refs['請假辦法']}",
        json={"title": "請假辦法", "body": "請假一律在前三天填寫假單，特休可以半天為單位請。"},
    )
    assert r.status_code == 200

    # 文件改了的那一刻，舊問題就不該出現（不用等 worker）
    assert "請假要提前多久申請？" not in _questions(_suggestions(app_client, monkeypatch))
    assert _questions(_suggestions(app_client, monkeypatch)) == sorted(GOOD["出差報帳規定"])

    _generate(app_client, {"請假辦法": ["特休可以請半天嗎？"], "出差報帳規定": GOOD["出差報帳規定"]})
    assert "特休可以請半天嗎？" in _questions(_suggestions(app_client, monkeypatch))
    # 沒改的報帳文件沒有被重做（只多一次請假文件的呼叫）
    assert sum("出差報帳規定" in call for call in app_client.fake_llm.calls) == 1


def test_deleted_document_questions_disappear_and_rows_are_purged(app_client, monkeypatch):
    refs = _setup(app_client, DOCS)
    _generate(app_client)

    _admin(app_client)
    assert app_client.client.delete(f"/v1/admin/collections/rag-system/faq/documents/{refs['請假辦法']}").status_code == 200
    assert "請假要提前多久申請？" not in _questions(_suggestions(app_client, monkeypatch))

    app_client.suggestions.process_batch()  # 清理孤兒
    with database.db() as conn, conn.cursor() as cur:
        cur.execute("SELECT external_ref FROM doc_suggestions")
        remaining = {row[0] for row in cur.fetchall()}
        cur.execute("SELECT external_ref FROM doc_suggestion_runs")
        runs = {row[0] for row in cur.fetchall()}
    assert remaining == {refs["出差報帳規定"]} and runs == {refs["出差報帳規定"]}


def test_only_collections_open_to_the_assistant_are_generated(app_client, monkeypatch):
    _setup(app_client, DOCS, open_to_assistant=False)
    assert _generate(app_client) == ["idle"]
    assert app_client.fake_llm.calls == []

    # 開放之後才會產生；收回開放，已產生的問題也立刻看不到
    _admin(app_client)
    app_client.client.post("/v1/admin/collections/rag-system/faq/clients", json={"client_system": "assistant"})
    _generate(app_client)
    assert _questions(_suggestions(app_client, monkeypatch))
    app_client.client.delete("/v1/admin/collections/rag-system/faq/clients/assistant")
    assert _questions(_suggestions(app_client, monkeypatch)) == []


def test_permission_is_checked_on_every_request(app_client, monkeypatch):
    _setup(app_client, DOCS)
    _generate(app_client)
    _admin(app_client)
    app_client.client.put(
        "/v1/admin/collections/rag-system/faq/permissions", json={"visibility_scope": "restricted", "departments": ["業務部"]},
    )
    assert _questions(_suggestions(app_client, monkeypatch, subject_id="u1", department="業務部"))
    assert _questions(_suggestions(app_client, monkeypatch, subject_id="u2", department="行銷課")) == []

    # 權限收回：同一個人下一次請求就看不到
    app_client.client.put(
        "/v1/admin/collections/rag-system/faq/permissions", json={"visibility_scope": "restricted", "departments": ["研發部"]},
    )
    assert _questions(_suggestions(app_client, monkeypatch, subject_id="u1", department="業務部")) == []


def test_docs_filter_returns_only_requested_documents_and_never_widens(app_client, monkeypatch):
    refs = _setup(app_client, DOCS)
    _generate(app_client)
    collection_id = _collection_id()

    only_leave = _suggestions(app_client, monkeypatch, {"docs": [{"collection_id": collection_id, "external_ref": refs["請假辦法"]}]})
    assert _questions(only_leave) == ["請假要提前多久申請？"]

    # 指定的文件都不在範圍內（不存在的知識庫）：回空，不能退回「全部」
    stranger = _suggestions(app_client, monkeypatch, {"docs": [{"collection_id": "00000000-0000-0000-0000-000000000000", "external_ref": "x"}]})
    assert _questions(stranger) == []

    # 看不到的知識庫裡的文件，就算帶了正確的編號也拿不到
    _admin(app_client)
    app_client.client.put(
        "/v1/admin/collections/rag-system/faq/permissions", json={"visibility_scope": "restricted", "departments": ["研發部"]},
    )
    hidden = _suggestions(app_client, monkeypatch, {"docs": [{"collection_id": collection_id, "external_ref": refs["請假辦法"]}]}, department="業務部")
    assert _questions(hidden) == []


def test_typed_text_only_matches_existing_questions(app_client, monkeypatch):
    _setup(app_client, DOCS)
    _generate(app_client)
    assert _questions(_suggestions(app_client, monkeypatch, {"q": "報帳"})) == sorted(GOOD["出差報帳規定"])
    assert _questions(_suggestions(app_client, monkeypatch, {"q": "請假"})) == ["請假要提前多久申請？"]
    assert _questions(_suggestions(app_client, monkeypatch, {"q": "完全無關的字"})) == []
    # 內含 SQL 萬用字元的輸入只是普通字元
    assert _questions(_suggestions(app_client, monkeypatch, {"q": "%%"})) == []
    assert _questions(_suggestions(app_client, monkeypatch, {"q": "_"})) == []
    # 打幾個字就能對到：一個字、兩個字、多個字
    assert _questions(_suggestions(app_client, monkeypatch, {"q": "報"}))
    assert _questions(_suggestions(app_client, monkeypatch, {"q": "單據"})) == ["報帳要附哪些單據？"]


def test_limit_is_respected_and_capped(app_client, monkeypatch):
    _setup(app_client, DOCS)
    _generate(app_client)
    assert len(_suggestions(app_client, monkeypatch, {"limit": 1}).json()["suggestions"]) == 1
    assert len(_suggestions(app_client, monkeypatch, {"limit": "壞值"}).json()["suggestions"]) == 3
    assert len(_suggestions(app_client, monkeypatch, {"limit": 100000}).json()["suggestions"]) == 3


def test_suggestions_need_a_valid_system_and_user(app_client):
    assert app_client.client.post("/v1/me/suggestions", json={}).status_code in (401, 422)
    assert app_client.client.post("/v1/me/suggestions", json={}, headers={"Authorization": "Bearer x"}).status_code in (401, 403, 422)


# ---------------------------------------------------------------- 失敗與設定

def test_ai_down_records_failure_backs_off_and_recovers(app_client, monkeypatch):
    _setup(app_client, {"請假辦法": DOCS["請假辦法"]})
    app_client.fake_llm.fail = True
    assert app_client.suggestions.process_batch() == "unavailable"
    with database.db() as conn, conn.cursor() as cur:
        cur.execute("SELECT status, attempts FROM doc_suggestion_runs")
        assert cur.fetchall() == [("failed", 1)]

    # 還沒到重試時間：不會再打 AI
    app_client.fake_llm.fail = False
    app_client.fake_llm.reply = _llm_by_title(GOOD)
    calls = len(app_client.fake_llm.calls)
    assert app_client.suggestions.process_batch() == "idle"
    assert len(app_client.fake_llm.calls) == calls

    app_client.suggestions.config.suggest_retry_seconds = 0
    assert app_client.suggestions.process_batch() == "worked"
    assert _questions(_suggestions(app_client, monkeypatch)) == ["請假要提前多久申請？"]


def test_retries_stop_after_max_attempts_until_the_document_changes(app_client):
    _setup(app_client, {"請假辦法": DOCS["請假辦法"]})
    app_client.suggestions.config.suggest_retry_seconds = 0
    app_client.suggestions.config.suggest_max_attempts = 2
    app_client.fake_llm.reply = "我不知道要問什麼"  # 沒有任何可用的問題
    assert app_client.suggestions.process_batch() == "worked"
    assert app_client.suggestions.process_batch() == "worked"
    assert app_client.suggestions.process_batch() == "idle"
    assert len(app_client.fake_llm.calls) == 2


def test_one_failing_document_does_not_block_the_next(app_client, monkeypatch):
    _setup(app_client, DOCS)

    def reply(_system, user):
        if "出差報帳規定" in user:
            raise RuntimeError("意外")
        return '{"questions": ["請假要提前多久申請？"]}'

    app_client.fake_llm.reply = reply
    assert app_client.suggestions.process_batch() == "worked"
    assert _questions(_suggestions(app_client, monkeypatch)) == ["請假要提前多久申請？"]
    with database.db() as conn, conn.cursor() as cur:
        cur.execute("SELECT status FROM doc_suggestion_runs ORDER BY status")
        assert [row[0] for row in cur.fetchall()] == ["done", "failed"]


def test_short_documents_are_skipped_without_calling_the_model(app_client, monkeypatch):
    _setup(app_client, {"短": "太短了"})
    assert _generate(app_client) == ["worked", "idle"]
    assert app_client.fake_llm.calls == []
    with database.db() as conn, conn.cursor() as cur:
        cur.execute("SELECT status, kept_count FROM doc_suggestion_runs")
        assert cur.fetchall() == [("done", 0)]


def test_nothing_runs_when_the_ai_connection_is_not_configured(app_client):
    _setup(app_client, DOCS)
    app_client.suggestions.config.suggest_llm_url = ""
    assert app_client.suggestions.config.suggest_ready is False
    assert app_client.suggestions.process_batch() == "idle"
    assert app_client.fake_llm.calls == []


def test_prompt_carries_title_and_truncated_content(app_client):
    app_client.suggestions.config.suggest_max_doc_chars = 20
    system, user = app_client.suggestions.build_messages("標題甲", "字" * 100)
    assert "3 個" in system and "文件標題：標題甲" in user
    assert user.count("字") == 20


# ---------------------------------------------------------------- 查看原文

def test_read_document_returns_full_text_for_a_visible_document(app_client, monkeypatch):
    refs = _setup(app_client, DOCS)
    collection_id = _collection_id()
    r = app_client.client.get(
        f"/v1/me/collections/{collection_id}/documents/{refs['請假辦法']}", headers=_me_headers(monkeypatch, app_client),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["title"] == "請假辦法" and "假單" in body["content"] and body["collection_key"] == "faq"


def test_read_document_follows_the_same_permission_rules_as_query(app_client, monkeypatch):
    refs = _setup(app_client, DOCS)
    collection_id = _collection_id()
    url = f"/v1/me/collections/{collection_id}/documents/{refs['請假辦法']}"

    # 子系統沒被授權：403（跟查詢一樣）
    _admin(app_client)
    app_client.client.delete("/v1/admin/collections/rag-system/faq/clients/assistant")
    assert app_client.client.get(url, headers=_me_headers(monkeypatch, app_client)).status_code == 403
    app_client.client.post("/v1/admin/collections/rag-system/faq/clients", json={"client_system": "assistant"})

    # 沒有觀看權：404，跟「根本沒有這份文件」看不出差異
    app_client.client.put(
        "/v1/admin/collections/rag-system/faq/permissions", json={"visibility_scope": "restricted", "departments": ["研發部"]},
    )
    denied = app_client.client.get(url, headers=_me_headers(monkeypatch, app_client, department="業務部"))
    missing = app_client.client.get(
        f"/v1/me/collections/{collection_id}/documents/不存在", headers=_me_headers(monkeypatch, app_client, department="業務部"),
    )
    assert denied.status_code == missing.status_code == 404
    assert denied.json() == missing.json()

    # 看得到的人讀不存在的文件：同樣 404
    allowed_missing = app_client.client.get(
        f"/v1/me/collections/{collection_id}/documents/不存在", headers=_me_headers(monkeypatch, app_client, department="研發部"),
    )
    assert allowed_missing.status_code == 404


def test_read_document_is_audited_without_content(app_client, monkeypatch):
    refs = _setup(app_client, DOCS)
    collection_id = _collection_id()
    app_client.client.get(f"/v1/me/collections/{collection_id}/documents/{refs['請假辦法']}", headers=_me_headers(monkeypatch, app_client))
    with database.db() as conn, conn.cursor() as cur:
        cur.execute("SELECT client_system, decision, collection_key_snapshot FROM query_audit_log")
        assert cur.fetchall() == [("assistant", "allowed", "faq")]


# ---------------------------------------------------------------- 管理者看進度

def test_admin_status_reports_progress_without_content(app_client):
    _setup(app_client, DOCS)
    _admin(app_client)
    before = app_client.client.get("/v1/admin/suggestions/status").json()
    assert before["configured"] is True and before["documents"] == 2 and before["waiting"] == 2 and before["suggestions"] == 0

    _generate(app_client)
    after = app_client.client.get("/v1/admin/suggestions/status").json()
    assert after["done"] == 2 and after["waiting"] == 0 and after["suggestions"] == 3 and after["failed"] == 0
    assert "出差" not in str(after)

    app_client.client.cookies.set(
        session_auth.SESSION_COOKIE_NAME,
        session_auth.sign_data({"subject_id": "u", "username": "u", "roles": ["rag:user"], "exp": int(time.time()) + 3600}),
    )
    assert app_client.client.get("/v1/admin/suggestions/status").status_code == 401
