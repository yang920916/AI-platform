"""管理部知識庫（第四階段）：知識條目正本、推送到 RAG（雜湊與 rag-system 自己的 hashing.py 一致）、RAG 暫時連不上時補送、
管理者在 RAG 整理後回送（/internal/knowledge）、代表使用者查詢 RAG。

RAG 與中央 IAM 都是假的（真的走 HTTP，見 conftest.FakeRag／FakeIam）；資料庫是真的（真的 migration 與最小權限帳號）。
"""

import json
from datetime import datetime, timedelta, timezone

import psycopg2
import pytest

from backend import knowledge_admin, knowledge_store as store, learning_scheduler, rag_client
from backend.config import config
from tests.conftest import TEST_PASSWORD, TEST_ROLE, TEST_SCHEMA, admin_connect_kwargs

WRITE_KEY = "todo-knowledge-write-key-0123456789"


def seed(kind="status", subject="系統甲", title="系統甲目前狀態", body="已上線，使用者回饋良好。", managed="auto", state="active", sources=None):
    entry = store.insert_entry(kind, subject, title, body, sources or [{"t": "card", "id": 1, "label": "卡片一"}], run_id=None, managed=managed)
    if state != "active":
        store.update_entry(entry["id"], state=state)
    return store.get_entry(entry["id"])


def internal(client, method, path, key=WRITE_KEY, **body):
    headers = {"X-Internal-Api-Key": key} if key is not None else {}
    return client.request(method, f"/internal/knowledge/{path}", json=body, headers=headers)


# ── 推送 ────────────────────────────────────────────────────────────────

def test_push_sends_the_active_entries_as_a_snapshot_rag_accepts(fake_rag):
    a = seed()
    b = seed("change", "報價功能", "系統甲：報價功能的改變", "新增了含稅金額欄位。", managed="edited")
    seed("term", "CRM", "CRM", "客戶關係管理。", state="disabled")
    seed("term", "OLD", "OLD", "舊名詞。", state="deleted")
    seed("status", "系統乙", "系統乙目前狀態", "已移除。", state="removed")
    result = rag_client.push_now()
    assert result.ok and result.generation == 1 and "2 條" in result.message
    put = fake_rag.puts[0]
    assert put["collection"] == "todo-management" and put["generation"] == 1
    assert put["headers"]["X-System-Key"] == fake_rag.SYSTEM_KEY, "用系統金鑰；金鑰不寫進內容"
    body = put["body"]
    assert body["origin_ref"] == "todo-management" and body["allow_async"] is True
    refs = sorted(doc["external_ref"] for doc in body["documents"])
    assert refs == sorted([a["ref"], b["ref"]]), "只推送使用中的；停用、刪除、已移除的不送"
    docs = {doc["external_ref"]: doc for doc in body["documents"]}
    assert docs[a["ref"]]["metadata"]["category"] == "自動學習・系統狀態", "標題分類標示「自動學習」"
    assert docs[b["ref"]]["metadata"]["category"] == "管理者整理・功能改變", "管理者整理過的另外標示"
    assert docs[a["ref"]]["metadata"]["term"] == "系統甲目前狀態" and docs[a["ref"]]["content"].startswith("系統甲目前狀態\n")
    assert docs[a["ref"]]["chunking_strategy"] == "none" and docs[a["ref"]]["chunking_version"] == "todo-knowledge-v1"
    state = store.rag_state()
    assert state["lastGeneration"] == 1 and state["pending"] is False and state["lastOkAt"] and state["lastError"] == ""
    assert fake_rag.received == 1, "假 RAG 用 rag-system 自己的 hashing.py 驗證過內容雜湊與 manifest，沒被拒絕"


def test_push_is_skipped_when_nothing_changed_and_the_generation_keeps_counting(fake_rag):
    seed()
    assert rag_client.push_now().generation == 1
    again = rag_client.push_now()
    assert again.ok and again.skipped and again.generation == 1 and len(fake_rag.puts) == 1, "內容沒變就不重送"
    store.update_entry(seed("term", "CRM", "CRM", "客戶關係管理。")["id"], body="客戶關係管理系統。")
    assert rag_client.push_now().generation == 2


def test_the_whole_knowledge_base_can_be_pushed_empty_so_the_admin_can_lock_it_first(fake_rag):
    result = rag_client.push_now()
    assert result.ok and result.generation == 1 and fake_rag.puts[0]["body"]["documents"] == [], "先推送一份空的：RAG 先建好知識庫，管理者設好權限才開始學習"


def test_push_without_rag_configuration_does_nothing(monkeypatch):
    monkeypatch.setattr(config, "rag_system_key", "")
    seed()
    result = rag_client.push_now()
    assert not result.ok and "尚未設定 RAG" in result.message and store.rag_state()["lastGeneration"] == 0
    assert rag_client.check_connection()["ok"] is False


def test_a_failed_push_is_remembered_and_retried_later(fake_rag):
    seed()
    fake_rag.fail_always = True
    failed = rag_client.push_now()
    assert not failed.ok and "推送到 RAG 失敗" in failed.message
    state = store.rag_state()
    assert state["pending"] is True and "HTTP 503" in state["lastError"] and state["lastGeneration"] == 1, "失敗的世代編號不再使用"
    fake_rag.fail_always = False
    now = datetime.now(timezone.utc)
    assert learning_scheduler.tick(now) == "idle", "剛失敗不久，先不急著重試（學習沒開時排程只負責補送）"
    outcome = learning_scheduler.tick(now + timedelta(minutes=6))
    assert outcome == "rag", "RAG 恢復後，排程會把沒送出去的補送"
    state = store.rag_state()
    assert state["pending"] is False and state["lastGeneration"] == 2 and fake_rag.received == 2
    assert len(fake_rag.documents) == 1 and state["lastError"] == ""


def test_stale_generation_is_recovered_from_the_rag_status(fake_rag):
    seed()
    fake_rag.received = 7  # RAG 那邊已經收到第 7 版（例如兩邊的編號曾經對不上）
    result = rag_client.push_now()
    assert result.ok and result.generation == 8, "被回 409 就問 RAG 目前收到第幾版，接著它的編號再送一次"
    assert [put["generation"] for put in fake_rag.puts] == [1, 8]


def test_connection_test_reports_what_is_wrong(fake_rag, monkeypatch):
    assert rag_client.check_connection() == {
        "ok": True, "message": "可以連線", "receivedGeneration": 0, "activeGeneration": None, "exists": False, "latestStatus": None, "indexError": None,
    }
    monkeypatch.setattr(config, "rag_system_key", "wrong-key-wrong-key-wrong-key")
    assert "不認得這把金鑰" in rag_client.check_connection()["message"]
    monkeypatch.setattr(config, "rag_url", "http://127.0.0.1:9")
    assert "連不上 RAG" in rag_client.check_connection()["message"]


def test_manifest_algorithm_matches_the_rag_system_implementation(fake_rag):
    seed()
    documents = rag_client.build_documents(store.active_entries())
    docs = [type("Doc", (), doc) for doc in documents]
    assert rag_client.manifest_sha256(documents) == fake_rag.hashing.compute_manifest_sha256(docs)


# ── 管理者在 RAG 整理後回送 ─────────────────────────────────────────────

def test_internal_api_only_accepts_the_write_key(boss, fake_rag, anonymous):
    entry = seed()
    for key in (None, "", "wrong-key"):
        assert internal(anonymous, "PATCH", f"todo-management/{entry['ref']}", key=key, acting_admin="a", term="x", definition="y").status_code == 401
    assert store.get_entry(entry["id"])["title"] == "系統甲目前狀態"
    assert internal(anonymous, "PATCH", f"todo-management/{entry['ref']}", acting_admin="a", term="新標題", definition="新內容").status_code == 200
    config.knowledge_write_key = ""
    try:
        assert internal(anonymous, "POST", "todo-management", key="anything-anything-anything-12345", acting_admin="a", term="t", definition="d").status_code == 401, "沒設定金鑰就一律拒絕"
    finally:
        config.knowledge_write_key = WRITE_KEY


def test_admin_edit_in_rag_updates_the_master_logs_it_and_pushes(fake_rag, anonymous):
    entry = seed()
    rag_client.push_now()
    response = internal(anonymous, "PATCH", f"todo-management/{entry['ref']}", acting_admin="boss", category="自動學習・系統狀態", term="系統甲目前狀態", definition="已上線，正在收集第二批回饋。", status="active", reviewer_note="主管確認過")
    assert response.status_code == 200 and response.json()["generation"] == 2 and response.json()["message"].startswith("✅")
    after = store.get_entry(entry["id"])
    assert (after["body"], after["managed"], after["note"], after["updatedBy"], after["revision"]) == ("已上線，正在收集第二批回饋。", "edited", "主管確認過", "boss", 2)
    doc = next(doc for doc in fake_rag.documents if doc["external_ref"] == entry["ref"])
    assert doc["metadata"]["category"] == "管理者整理・系統狀態" and "第二批" in doc["content"], "推送的是整理後的內容，標示改成管理者整理"
    items = store.list_admin_items()
    assert items[0]["action"] == "admin_edited" and items[0]["actor"] == "boss" and "第二批" in items[0]["after"] and "使用者回饋良好" in items[0]["before"]
    unchanged = internal(anonymous, "PATCH", f"todo-management/{entry['ref']}", acting_admin="boss", term="系統甲目前狀態", definition="已上線，正在收集第二批回饋。", reviewer_note="主管確認過")
    assert unchanged.status_code == 200 and "沒有任何變更" in unchanged.json()["message"] and len(store.list_admin_items()) == 1


def test_disable_and_delete_in_rag_are_remembered(fake_rag, anonymous):
    keep, off, gone = seed(), seed("term", "CRM", "CRM", "客戶關係管理。"), seed("term", "ERP", "ERP", "企業資源規劃。")
    rag_client.push_now()
    disabled = internal(anonymous, "PATCH", f"todo-management/{off['ref']}", acting_admin="boss", term="CRM", definition="客戶關係管理。", status="inactive")
    assert disabled.status_code == 200 and store.get_entry(off["id"])["state"] == "disabled"
    deleted = internal(anonymous, "DELETE", f"todo-management/{gone['ref']}", acting_admin="boss")
    assert deleted.status_code == 200 and store.get_entry(gone["id"])["state"] == "deleted", "刪除只是標記，留著才知道不要學回來"
    assert sorted(doc["external_ref"] for doc in fake_rag.documents) == [keep["ref"]], "停用、刪除的都不再推送"
    assert [item["action"] for item in store.list_admin_items()] == ["admin_deleted", "admin_disabled"]
    assert internal(anonymous, "DELETE", f"todo-management/{gone['ref']}", acting_admin="boss").status_code == 404, "已刪除的不能再刪"
    assert internal(anonymous, "PATCH", f"todo-management/K99999", acting_admin="boss", term="a", definition="b").status_code == 404


def test_admin_can_add_an_entry_in_rag_and_bad_requests_are_refused(fake_rag, anonymous):
    created = internal(anonymous, "POST", "todo-management", acting_admin="boss", category="名詞", term="MIS", definition="公司的資訊系統。", reviewer_note="")
    assert created.status_code == 200 and created.json()["generation"] == 1
    entry = store.list_entries()["entries"][0]
    assert (entry["kind"], entry["managed"], entry["subject"], entry["updatedBy"]) == ("term", "created", "MIS", "boss")
    assert store.list_admin_items()[0]["action"] == "admin_created"
    bad = [
        ("POST", "todo-management", {"acting_admin": "boss", "term": "", "definition": "x"}),
        ("POST", "todo-management", {"acting_admin": "boss", "term": "x", "definition": ""}),
        ("POST", "todo-management", {"acting_admin": "boss", "term": "x" * 201, "definition": "y"}),
        ("POST", "todo-management", {"acting_admin": "", "term": "x", "definition": "y"}),
        ("POST", "other-workspace", {"acting_admin": "boss", "term": "x", "definition": "y"}),
    ]
    for method, path, body in bad:
        assert internal(anonymous, method, path, **body).status_code in (400, 404), (path, body)
    assert len(store.list_entries()["entries"]) == 1
    assert anonymous.post("/internal/knowledge/todo-management", content="not json", headers={"X-Internal-Api-Key": WRITE_KEY}).status_code == 400


def test_a_file_cut_into_segments_is_added_in_one_go_and_pushed_once(fake_rag, anonymous):
    """RAG 把一個檔案切成數段、一次放進來：每段一條附件知識，只推送一次，整批成功。"""
    records = [
        {"category": "附件知識", "term": f"請假辦法 › 第 {n} 章", "definition": f"第 {n} 章的內容。", "reviewer_note": "由檔案「請假辦法.docx」匯入"}
        for n in range(1, 4)
    ]
    response = internal(anonymous, "POST", "todo-management/bulk", acting_admin="boss", records=records)
    assert response.status_code == 200 and response.json()["generation"] == 1 and "已新增 3 條" in response.json()["message"]
    assert len(fake_rag.puts) == 1, "三條只推送一次索引"
    entries = store.list_entries()["entries"]
    assert [(e["kind"], e["managed"], e["title"], e["updatedBy"], e["note"]) for e in sorted(entries, key=lambda e: e["title"])] == [
        ("attachment", "created", f"請假辦法 › 第 {n} 章", "boss", "由檔案「請假辦法.docx」匯入") for n in range(1, 4)
    ]
    assert [item["action"] for item in store.list_admin_items()] == ["admin_created"] * 3, "每條各記一筆管理者新增"
    assert sorted(doc["metadata"]["term"] for doc in fake_rag.documents) == [f"請假辦法 › 第 {n} 章" for n in range(1, 4)]


def test_one_bad_segment_means_nothing_is_added(fake_rag, anonymous):
    good = {"category": "附件知識", "term": "好的段落", "definition": "內容"}
    bad_bodies = [
        [good, {"category": "附件知識", "term": "沒有內容", "definition": ""}],
        [good, {"category": "附件知識", "term": "", "definition": "沒有標題"}],
        [good, {"category": "附件知識", "term": "x" * 201, "definition": "標題太長"}],
        [good, {"category": "附件知識", "term": "內容太長", "definition": "y" * 4001}],
        [good, "不是物件"],
        [],
    ]
    for records in bad_bodies:
        response = internal(anonymous, "POST", "todo-management/bulk", acting_admin="boss", records=records)
        assert response.status_code == 400, records
    assert "第 2 筆" in internal(anonymous, "POST", "todo-management/bulk", acting_admin="boss", records=bad_bodies[0]).json()["detail"]
    assert store.list_entries()["entries"] == [] and store.list_admin_items() == [] and fake_rag.puts == [], "整批不寫、不推送"
    too_many = [{"category": "附件知識", "term": f"段落 {n}", "definition": "內容"} for n in range(knowledge_admin.MAX_BULK + 1)]
    assert internal(anonymous, "POST", "todo-management/bulk", acting_admin="boss", records=too_many).status_code == 400
    assert internal(anonymous, "POST", "todo-management/bulk", acting_admin="boss", records="x").status_code == 400
    assert internal(anonymous, "POST", "todo-management/bulk", key="wrong-key", acting_admin="boss", records=[good]).status_code == 401
    assert internal(anonymous, "POST", "other-workspace/bulk", acting_admin="boss", records=[good]).status_code == 404
    assert internal(anonymous, "POST", "todo-management/bulk", records=[good]).status_code == 400, "沒有 acting_admin"
    assert store.list_entries()["entries"] == []


def test_an_insert_failure_halfway_leaves_no_half_a_file(fake_rag, monkeypatch):
    """資料庫在第二條失敗時，第一條也不能留下：整批在同一個交易裡。"""
    entries = [{"kind": "attachment", "title": "第一段", "body": "內容", "note": ""}, {"kind": "attachment", "title": "第二段", "body": "內容"}]  # 第二條少了 note：寫到一半丟例外
    with pytest.raises(KeyError):
        store.insert_admin_entries(entries, actor="boss")
    assert store.list_entries()["entries"] == [] and store.list_admin_items() == []


def test_rag_being_down_does_not_fail_the_admins_edit(fake_rag, anonymous):
    entry = seed()
    fake_rag.fail_always = True
    response = internal(anonymous, "PATCH", f"todo-management/{entry['ref']}", acting_admin="boss", term="系統甲目前狀態", definition="改過了。")
    assert response.status_code == 200 and response.json()["generation"] is None and "無法確認是否已同步" in response.json()["message"]
    assert store.get_entry(entry["id"])["body"] == "改過了。" and store.rag_state()["pending"] is True, "正本已經改了，之後補送"


def test_learning_page_can_reenable_what_the_admin_disabled_in_rag(boss, fake_rag):
    entry = seed(state="disabled")
    assert boss.post(f"/api/learning/entries/{entry['id']}/state", json={"state": "active"}).json()["state"] == "active"
    assert [doc["external_ref"] for doc in fake_rag.documents] == [entry["ref"]]
    assert store.list_admin_items()[0]["action"] == "admin_enabled"
    assert boss.post(f"/api/learning/entries/{entry['id']}/state", json={"state": "deleted"}).status_code == 422
    assert boss.post("/api/learning/entries/9999/state", json={"state": "active"}).status_code == 404


# ── 代表使用者查詢 ──────────────────────────────────────────────────────

@pytest.fixture
def query_env(fake_rag, fake_iam, monkeypatch):
    monkeypatch.setattr(config, "oauth_client_secret", "todo-iam-secret-0123456789")
    seed("status", "行銷課程式管理系統", "行銷課程式管理系統目前狀態", "已接手程式碼，功能大致完善。")
    seed("style", "月報寫法", "月報寫法", "先寫完成事項，再寫目前狀況。")
    rag_client.push_now()
    return fake_rag


def test_query_goes_through_the_users_own_identity(query_env, fake_iam):
    session = rag_client.KnowledgeSession("sub-boss")
    matches = session.query("行銷課程式管理系統 目前狀態", top_k=3)
    assert [call["path"] for call in fake_iam.assertion_calls] == ["/api/session-marker", "/api/user-assertion"]
    assert fake_iam.assertion_calls[1]["audience"] == "rag-system" and fake_iam.assertion_calls[1]["session_marker"] == "marker-sub-boss"
    assert fake_iam.assertion_calls[0]["client_id"] == "todo", "用本系統在中央 IAM 的 client_id"
    request = query_env.queries[0]
    assert request["headers"]["Authorization"] == "Bearer assertion-for-sub-boss" and request["headers"]["X-System-Key"] == query_env.SYSTEM_KEY
    assert request["body"]["collection_ids"] == ["col-1"] and request["body"]["top_k"] == 3
    assert matches and matches[0].title == "行銷課程式管理系統目前狀態" and "已接手程式碼" in matches[0].content and matches[0].managed == "auto" and matches[0].kind == "status"
    assert session.query("   ") == []


def test_long_queries_are_capped(query_env):
    rag_client.KnowledgeSession("sub-boss").query("字" * 3000)
    assert len(query_env.queries[0]["body"]["query_text"]) == rag_client.QUERY_MAX_CHARS


@pytest.mark.parametrize("what", ["iam_down", "no_secret", "invisible", "not_ready", "no_collections", "rag_down", "not_configured"])
def test_every_query_failure_is_a_plain_unavailable(query_env, fake_iam, monkeypatch, what):
    if what == "iam_down":
        fake_iam.assertion_fail_status = 401
    elif what == "no_secret":
        monkeypatch.setattr(config, "oauth_client_secret", "")
    elif what == "invisible":
        query_env.visible = False
    elif what == "not_configured":
        monkeypatch.setattr(config, "rag_system_key", "")
    elif what == "rag_down":
        monkeypatch.setattr(config, "rag_url", "http://127.0.0.1:9")
    with pytest.raises(rag_client.RagUnavailable):
        session = rag_client.KnowledgeSession("sub-boss")
        if what in ("not_ready", "no_collections"):
            query_env.query_state = what
        session.query("行銷")


def test_knowledge_tables_cannot_be_deleted_by_the_application_account(fake_rag):
    entry = seed()
    kwargs = admin_connect_kwargs()
    conn = psycopg2.connect(host=kwargs["host"], port=kwargs["port"], dbname=kwargs["dbname"], user=TEST_ROLE, password=TEST_PASSWORD)
    conn.autocommit = True
    cur = conn.cursor()
    try:
        for table in ("knowledge_entries", "knowledge_runs", "knowledge_run_items", "knowledge_settings", "knowledge_rag_state"):
            for statement in (f"DELETE FROM {TEST_SCHEMA}.{table}", f"TRUNCATE {TEST_SCHEMA}.{table}"):
                with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                    cur.execute(statement)
        cur.execute(f"UPDATE {TEST_SCHEMA}.knowledge_entries SET state = 'disabled' WHERE id = %s", (entry["id"],))
    finally:
        conn.close()


def test_settings_validate_and_initial_learning_comes_first(boss, viewer, fake_rag):
    got = boss.get("/api/learning/status").json()
    assert got["settings"]["enabled"] is False and got["settings"]["runTime"] == "18:00" and got["counts"]["active"] == 0 and got["rag"]["configured"] is True
    assert [board["title"] for board in got["boards"]] == ["開發紀錄"] and got["kinds"]["status"] == "系統狀態"
    refused = boss.put("/api/learning/settings", json={"enabled": True, "runTime": "18:00", "excludedBoardIds": []})
    assert refused.status_code == 409 and "初次學習" in refused.json()["detail"], "沒做過初次學習不能開每日學習"
    store.mark_initial_done()
    ok = boss.put("/api/learning/settings", json={"enabled": True, "runTime": "07:30", "excludedBoardIds": [1, 999]})
    assert ok.status_code == 200 and ok.json()["enabled"] is True and ok.json()["runTime"] == "07:30" and ok.json()["excludedBoardIds"] == [1], "不存在的看板會被略過"
    for bad in ({"enabled": True, "runTime": "25:00", "excludedBoardIds": []}, {"enabled": True, "runTime": "18-00", "excludedBoardIds": []}, {"enabled": "yes", "runTime": "18:00"}):
        assert boss.put("/api/learning/settings", json=bad).status_code in (422, 409)
    assert viewer.get("/api/learning/status").status_code == 403 and viewer.put("/api/learning/settings", json={"enabled": False, "runTime": "18:00", "excludedBoardIds": []}).status_code == 403


def test_manual_push_and_connection_routes(boss, fake_rag):
    seed()
    pushed = boss.post("/api/learning/rag/push").json()
    assert pushed["ok"] is True and pushed["generation"] == 1 and pushed["state"]["lastGeneration"] == 1
    assert boss.post("/api/learning/rag/push").json()["skipped"] is True
    assert boss.post("/api/learning/rag/test").json()["ok"] is True
    entries = boss.get("/api/learning/entries?kind=status").json()
    assert entries["total"] == 1 and entries["entries"][0]["ref"].startswith("K")
    assert boss.get("/api/learning/entries?kind=bogus").status_code == 422
    assert boss.get("/api/learning/entries?q=系統甲").json()["total"] == 1 and boss.get("/api/learning/entries?q=不存在").json()["total"] == 0


def test_editing_the_content_in_rag_never_changes_what_counts_as_the_same_thing(fake_rag, anonymous):
    status = seed("status", "行銷課程式管理系統", "行銷課程式管理系統目前狀態", "舊內容。")
    term = seed("term", "CRM", "CRM", "客戶關係管理。")
    internal(anonymous, "PATCH", f"todo-management/{status['ref']}", acting_admin="boss", term="行銷課程式管理系統目前狀態", definition="管理者改過的內容。")
    assert store.get_entry(status["id"])["subject"] == "行銷課程式管理系統", "只改內容：名稱不動，下次學到同一個系統才認得出是同一件事"
    internal(anonymous, "PATCH", f"todo-management/{status['ref']}", acting_admin="boss", term="行銷課系統現況", definition="管理者改過的內容。")
    assert store.get_entry(status["id"])["subject"] == "行銷課程式管理系統", "連標題都改了，名稱仍是原來的系統名稱"
    internal(anonymous, "PATCH", f"todo-management/{term['ref']}", acting_admin="boss", term="客戶關係管理（CRM）", definition="客戶關係管理。")
    assert store.get_entry(term["id"])["subject"] == "客戶關係管理（CRM）", "名詞本身改名，名稱跟著改"


def test_the_connection_test_says_what_state_the_rag_index_is_in(fake_rag):
    seed()
    rag_client.push_now()
    ready = rag_client.check_connection()
    assert ready["latestStatus"] == "ready" and "已建好索引" in ready["message"] and "還沒啟用" not in ready["message"]
    fake_rag.latest_status = "indexing"
    indexing = rag_client.check_connection()
    assert "還在建索引" in indexing["message"] and "還沒啟用" in indexing["message"] and "embedding" in indexing["message"]
    fake_rag.latest_status, fake_rag.latest_error = "failed", "EmbeddingUnavailableError: Ollama embedding call failed: 404"
    failed = rag_client.check_connection()
    assert failed["indexError"].startswith("EmbeddingUnavailableError") and "建索引失敗" in failed["message"] and "重新推送" in failed["message"]


def test_a_forced_push_resends_even_when_nothing_changed(boss, fake_rag):
    seed()
    assert boss.post("/api/learning/rag/push", json={}).json()["generation"] == 1
    assert boss.post("/api/learning/rag/push", json={}).json()["skipped"] is True, "不強制：內容沒變就不重送"
    forced = boss.post("/api/learning/rag/push", json={"force": True}).json()
    assert forced["ok"] is True and forced["skipped"] is False and forced["generation"] == 2 and [put["generation"] for put in fake_rag.puts] == [1, 2], "RAG 索引失敗、卡住時，按「重新推送」會重送新的一版"
    assert boss.post("/api/learning/rag/push", json={"force": "yes"}).status_code == 422

