"""長文件地基（步驟 1）：切塊、非同步建索引、worker、舊 generation 清理。"""

import time

import pytest

import backend.session_auth as session_auth
from helpers import build_snapshot_payload, sha256_hex

LONG_BODY = (
    "# 請假辦法\n" + "總則說明內容。" * 60 + "\n\n"
    "## 特休\n" + "特休假依年資計算天數。" * 60 + "\n\n"
    "## 病假\n" + "病假需附診斷證明文件。" * 60
)


def _as_admin(app_client):
    cookie = session_auth.sign_data({"username": "admin1", "roles": ["rag:admin"], "exp": int(time.time()) + 3600})
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, cookie)


def _db_rows(sql, params=()):
    import backend.database as database

    with database.db() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()


def _new_native_collection(app_client, key="manual"):
    _as_admin(app_client)
    assert app_client.client.post("/v1/admin/collections", json={"collection_key": key}).status_code == 200
    return f"/v1/admin/collections/rag-system/{key}/documents"


def test_native_long_document_is_split_into_multiple_chunks_with_heading_path(app_client):
    base = _new_native_collection(app_client)
    r = app_client.client.post(base, json={"title": "員工手冊", "body": LONG_BODY})
    assert r.status_code == 200, r.text

    rows = _db_rows("SELECT chunk_index, heading_path FROM chunks ORDER BY chunk_index")
    assert len(rows) >= 3
    assert [row[0] for row in rows] == list(range(len(rows)))
    paths = [tuple(row[1]) for row in rows]
    assert ("員工手冊", "請假辦法", "特休") in paths

    listing = app_client.client.get(base).json()["documents"]
    assert len(listing) == 1
    assert listing[0]["chunk_count"] == len(rows)
    assert listing[0]["has_embedding"] is True


def test_editing_one_section_only_reembeds_that_chunk(app_client):
    base = _new_native_collection(app_client)
    created = app_client.client.post(base, json={"title": "員工手冊", "body": LONG_BODY}).json()
    ref = app_client.client.get(base).json()["documents"][0]["external_ref"]
    chunk_total = app_client.client.get(base).json()["documents"][0]["chunk_count"]
    calls_after_create = app_client.fake_embedding.call_count
    assert calls_after_create == chunk_total  # 每個 chunk 內容都不同

    edited = LONG_BODY.replace("病假需附診斷證明文件。", "病假需附醫師診斷證明。", 1)
    r = app_client.client.patch(f"{base}/{ref}", json={"title": "員工手冊", "body": edited})
    assert r.status_code == 200, r.text

    # 只有「病假」那一節的 chunk 內容變了，其餘 chunk 命中 embedding_cache
    assert 1 <= app_client.fake_embedding.call_count - calls_after_create < chunk_total


def test_short_native_document_stays_a_single_chunk_with_unchanged_content(app_client):
    base = _new_native_collection(app_client, "faq")
    app_client.client.post(base, json={"title": "退貨政策", "body": "七天鑑賞期內可全額退款。"})
    rows = _db_rows("SELECT content, heading_path FROM chunks")
    assert len(rows) == 1
    assert rows[0][0] == "退貨政策\n七天鑑賞期內可全額退款。"
    assert list(rows[0][1]) == ["退貨政策"]


def test_meeting_snapshot_documents_are_still_atomic_single_chunks(app_client):
    headers = {"X-System-Key": app_client.system_key_header("meeting-system")}
    payload = build_snapshot_payload({"term-a": "詞條甲" * 400, "term-b": "詞條乙"})
    r = app_client.client.put("/v1/collections/default/snapshots/1", json=payload, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["chunk_count"] == r.json()["document_count"] == 2


def test_allow_async_over_threshold_returns_202_then_worker_activates(app_client, monkeypatch):
    monkeypatch.setattr(app_client.snapshot_service.config, "sync_max_misses", 1)
    headers = {"X-System-Key": app_client.system_key_header("meeting-system")}
    payload = build_snapshot_payload({f"t{i}": f"內容{i}" for i in range(5)})
    payload["allow_async"] = True

    r = app_client.client.put("/v1/collections/default/snapshots/1", json=payload, headers=headers)
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["status"] == "indexing"
    assert body["active_generation"] is None
    assert body["embedding_cache_misses"] == 5
    assert app_client.fake_embedding.call_count == 0  # 這個 request 沒有等 embedding

    status = app_client.client.get("/v1/collections/default/status", headers=headers).json()
    assert status["active_generation"] is None
    assert status["latest_generation"]["status"] == "indexing"

    assert app_client.index_worker.process_one() is True
    assert app_client.fake_embedding.call_count == 5
    status = app_client.client.get("/v1/collections/default/status", headers=headers).json()
    assert status["active_generation"] == 1
    assert status["latest_generation"]["status"] == "ready"

    # 沒有待辦了
    assert app_client.index_worker.process_one() is False
    # 同一 generation 重送 → 冪等的 200
    again = app_client.client.put("/v1/collections/default/snapshots/1", json=payload, headers=headers)
    assert again.status_code == 200
    assert again.json()["status"] == "active"


def test_without_allow_async_the_same_snapshot_is_still_synchronous(app_client, monkeypatch):
    monkeypatch.setattr(app_client.snapshot_service.config, "sync_max_misses", 1)
    headers = {"X-System-Key": app_client.system_key_header("meeting-system")}
    payload = build_snapshot_payload({f"t{i}": f"內容{i}" for i in range(5)})
    r = app_client.client.put("/v1/collections/default/snapshots/1", json=payload, headers=headers)
    assert r.status_code == 200
    assert r.json()["status"] == "active"


def test_worker_skips_generation_already_superseded_by_a_newer_one(app_client, monkeypatch):
    monkeypatch.setattr(app_client.snapshot_service.config, "sync_max_misses", 0)
    headers = {"X-System-Key": app_client.system_key_header("meeting-system")}
    for generation, docs in ((1, {"a": "第一版甲", "b": "第一版乙"}), (2, {"a": "第二版甲", "b": "第二版乙"})):
        payload = build_snapshot_payload(docs)
        payload["allow_async"] = True
        assert app_client.client.put(
            f"/v1/collections/default/snapshots/{generation}", json=payload, headers=headers,
        ).status_code == 202

    # generation 1 先被認領，但 2 已經收到 → 不花任何 embedding 時間
    assert app_client.index_worker.process_one() is True
    assert app_client.fake_embedding.call_count == 0
    assert app_client.index_worker.process_one() is True
    assert app_client.fake_embedding.call_count == 2

    rows = dict(_db_rows("SELECT generation, status FROM collection_generations"))
    assert rows == {1: "superseded", 2: "ready"}


def test_worker_failure_backs_off_then_gives_up_and_sync_resend_recovers(app_client, monkeypatch):
    from backend.embedding_client import EmbeddingUnavailableError

    monkeypatch.setattr(app_client.snapshot_service.config, "sync_max_misses", 0)
    monkeypatch.setattr(app_client.index_worker.config, "index_worker_max_attempts", 2)
    headers = {"X-System-Key": app_client.system_key_header("meeting-system")}
    payload = build_snapshot_payload({"a": "內容甲"})
    payload["allow_async"] = True
    assert app_client.client.put("/v1/collections/default/snapshots/1", json=payload, headers=headers).status_code == 202

    class Down:
        def embed(self, text):
            raise EmbeddingUnavailableError("ollama down")

    good = app_client.fake_embedding
    monkeypatch.setattr(app_client.snapshot_service, "embedding_client", Down())

    assert app_client.index_worker.process_one() is True
    row = _db_rows("SELECT status, attempts, error FROM collection_generations")[0]
    assert row[0] == "indexing" and row[1] == 1 and "ollama down" in row[2]

    # 退避期間不會被立刻重新認領
    assert app_client.index_worker.process_one() is False

    _exec("UPDATE collection_generations SET locked_until = NULL")
    assert app_client.index_worker.process_one() is True
    assert _db_rows("SELECT status, attempts FROM collection_generations")[0] == ("failed", 2)

    # Ollama 恢復後，呼叫端同步重送同一 generation → RESUME 並啟用
    monkeypatch.setattr(app_client.snapshot_service, "embedding_client", good)
    payload_sync = {k: v for k, v in payload.items() if k != "allow_async"}
    r = app_client.client.put("/v1/collections/default/snapshots/1", json=payload_sync, headers=headers)
    assert r.status_code == 200 and r.json()["status"] == "active"


def _exec(sql, params=()):
    import backend.database as database

    with database.db() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)


def test_old_generations_are_pruned_but_active_and_recent_are_kept(app_client):
    base = _new_native_collection(app_client, "notes")
    for index in range(6):
        r = app_client.client.post(base, json={"title": f"筆記{index}", "body": "內容"})
        assert r.status_code == 200

    generations = [row[0] for row in _db_rows("SELECT generation FROM collection_generations ORDER BY generation")]
    # 建立空 collection(1) + 6 次新增 = generation 7 為 active，只保留最近 3 個
    assert generations == [5, 6, 7]
    active = _db_rows("SELECT active_generation FROM collections")[0][0]
    assert active == 7
    # 舊 generation 的 documents／chunks 隨 CASCADE 一併清掉
    assert sorted(_db_rows("SELECT DISTINCT generation FROM documents")) == [(5,), (6,), (7,)]
    # 內容定址的 embedding 快取不受影響
    assert _db_rows("SELECT count(*) FROM embedding_cache")[0][0] >= 6


def test_finalize_is_idempotent_for_an_already_active_generation(app_client):
    headers = {"X-System-Key": app_client.system_key_header("meeting-system")}
    payload = build_snapshot_payload({"a": "內容"})
    assert app_client.client.put("/v1/collections/default/snapshots/1", json=payload, headers=headers).status_code == 200

    import backend.collections_repo as collections_repo
    import backend.database as database

    with database.db() as conn:
        collection_id = _db_rows("SELECT id FROM collections")[0][0]
        assert collections_repo.finalize_generation(conn, collection_id, 1) is True
    assert _db_rows("SELECT status FROM collection_generations")[0][0] == "ready"
