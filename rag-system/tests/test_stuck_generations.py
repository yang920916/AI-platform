"""同步推送（沒有 allow_async，例如 meeting-system 的鏡像）算向量失敗後，那一版
會停在 indexing、呼叫端不會重試。2026-11 在 VM 上實際發生：Ollama 的 embedding
壞了一陣子，meeting 知識庫連續 5 次推送失敗，畫面一直顯示「處理中」，沒有原因、
也沒有任何東西會補。

這裡測的是補上的三件事（都是真的 worker／repo／路由，不是重寫邏輯）：
  1. 失敗原因會記在那一版上；
  2. worker 會接手「停太久的同步版本」與「仍是最新版的 failed 版本」，恢復後自己補完；
  3. 管理畫面的列表看得到原因（原因只給管理者）。"""

import time

import pytest

import backend.session_auth as session_auth
from backend.embedding_client import EmbeddingUnavailableError
from helpers import build_snapshot_payload


class _Down:
    def embed(self, text):
        raise EmbeddingUnavailableError("ollama down")


def _db_rows(sql, params=()):
    import backend.database as database

    with database.db() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()


def _exec(sql, params=()):
    import backend.database as database

    with database.db() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)


def _age_generations(minutes=10):
    _exec("UPDATE collection_generations SET accepted_at = now() - make_interval(mins => %s)", (minutes,))


def _headers(app_client):
    return {"X-System-Key": app_client.system_key_header("meeting-system")}


def _sync_push_fails(app_client, monkeypatch, generation, docs):
    """用壞掉的 embedding 做一次同步推送：呼叫端會收到例外（正式環境是 5xx）。"""
    good = app_client.fake_embedding
    monkeypatch.setattr(app_client.snapshot_service, "embedding_client", _Down())
    with pytest.raises(EmbeddingUnavailableError):
        app_client.client.put(
            f"/v1/collections/default/snapshots/{generation}",
            json=build_snapshot_payload(docs), headers=_headers(app_client),
        )
    monkeypatch.setattr(app_client.snapshot_service, "embedding_client", good)
    return good


def test_sync_failure_records_the_reason_but_leaves_retry_accounting_alone(app_client, monkeypatch):
    _sync_push_fails(app_client, monkeypatch, 1, {"a": "內容甲", "b": "內容乙"})

    status, deferred, attempts, error = _db_rows(
        "SELECT status, deferred, attempts, error FROM collection_generations"
    )[0]
    assert status == "indexing" and deferred is False
    assert attempts == 0  # 重試次數由 worker 接手後才開始算
    assert "ollama down" in error


def test_worker_leaves_a_fresh_sync_generation_alone(app_client, monkeypatch):
    """剛失敗的同步請求不搶：它可能就是還在進行中的那一個。"""
    _sync_push_fails(app_client, monkeypatch, 1, {"a": "內容甲"})
    assert app_client.index_worker.process_one() is False


def test_worker_adopts_a_stale_sync_generation_and_activates_it(app_client, monkeypatch):
    _sync_push_fails(app_client, monkeypatch, 1, {"a": "內容甲", "b": "內容乙"})
    _age_generations()

    assert app_client.index_worker.process_one() is True

    status = app_client.client.get("/v1/collections/default/status", headers=_headers(app_client)).json()
    assert status["active_generation"] == 1
    assert status["latest_generation"]["status"] == "ready"
    # 補完之後舊的失敗原因不再留著，免得「已完成」旁邊還掛一個錯誤
    assert _db_rows("SELECT error FROM collection_generations")[0][0] is None
    assert app_client.index_worker.process_one() is False


def test_stale_generations_older_than_the_latest_are_superseded_without_embedding(app_client, monkeypatch):
    """VM 上的實際情形：48～52 五版都卡住。只有最新一版需要真的算向量。"""
    _sync_push_fails(app_client, monkeypatch, 1, {"a": "第一版甲"})
    _sync_push_fails(app_client, monkeypatch, 2, {"a": "第一版甲", "b": "第二版乙"})
    _age_generations()
    calls_before = app_client.fake_embedding.call_count

    assert app_client.index_worker.process_one() is True  # generation 1：已被 2 取代
    assert app_client.fake_embedding.call_count == calls_before
    assert app_client.index_worker.process_one() is True  # generation 2：真的補完
    assert app_client.fake_embedding.call_count == calls_before + 2

    assert dict(_db_rows("SELECT generation, status FROM collection_generations")) == {1: "superseded", 2: "ready"}


def test_worker_keeps_failing_generation_failed_until_the_service_recovers(app_client, monkeypatch):
    """Ollama 掛得比重試上限還久：標成 failed（畫面看得到），但只要還是最新一版就
    繼續以退避間隔慢慢重試，恢復後自己補完——不用等下一次編輯碰巧成功。"""
    monkeypatch.setattr(app_client.index_worker.config, "index_worker_max_attempts", 2)
    good = _sync_push_fails(app_client, monkeypatch, 1, {"a": "內容甲"})
    _age_generations()
    monkeypatch.setattr(app_client.snapshot_service, "embedding_client", _Down())

    assert app_client.index_worker.process_one() is True
    assert _db_rows("SELECT status, attempts FROM collection_generations")[0] == ("indexing", 1)
    _exec("UPDATE collection_generations SET locked_until = NULL")
    assert app_client.index_worker.process_one() is True
    assert _db_rows("SELECT status, attempts FROM collection_generations")[0] == ("failed", 2)

    # failed 之後仍在退避期間不會被立刻重新認領
    assert app_client.index_worker.process_one() is False

    # 退避到期、服務還是壞的：繼續失敗，狀態維持 failed，次數照樣累加
    _exec("UPDATE collection_generations SET locked_until = NULL")
    assert app_client.index_worker.process_one() is True
    assert _db_rows("SELECT status, attempts FROM collection_generations")[0] == ("failed", 3)

    # 服務恢復：下一輪重試就補完並啟用
    monkeypatch.setattr(app_client.snapshot_service, "embedding_client", good)
    _exec("UPDATE collection_generations SET locked_until = NULL")
    assert app_client.index_worker.process_one() is True
    assert _db_rows("SELECT status FROM collection_generations")[0][0] == "ready"
    assert _db_rows("SELECT active_generation FROM collections")[0][0] == 1


def test_a_failed_generation_that_is_no_longer_the_latest_is_not_retried(app_client, monkeypatch):
    monkeypatch.setattr(app_client.index_worker.config, "index_worker_max_attempts", 1)
    _sync_push_fails(app_client, monkeypatch, 1, {"a": "內容甲"})
    _age_generations()
    monkeypatch.setattr(app_client.snapshot_service, "embedding_client", _Down())
    assert app_client.index_worker.process_one() is True
    assert _db_rows("SELECT status FROM collection_generations")[0][0] == "failed"

    # 之後有新的一版成功啟用：舊的 failed 永遠不會被啟用，不再重試
    monkeypatch.setattr(app_client.snapshot_service, "embedding_client", app_client.fake_embedding)
    r = app_client.client.put(
        "/v1/collections/default/snapshots/2", json=build_snapshot_payload({"a": "內容甲", "b": "內容乙"}),
        headers=_headers(app_client),
    )
    assert r.status_code == 200
    _exec("UPDATE collection_generations SET locked_until = NULL")
    assert app_client.index_worker.process_one() is False
    assert dict(_db_rows("SELECT generation, status FROM collection_generations")) == {1: "failed", 2: "ready"}


def _cookie(roles, subject_id):
    return session_auth.sign_data({
        "subject_id": subject_id, "username": subject_id, "department": None,
        "roles": roles, "exp": int(time.time()) + 3600,
    })


def test_admin_list_shows_the_failure_reason_only_to_admins(app_client, monkeypatch):
    _sync_push_fails(app_client, monkeypatch, 1, {"a": "內容甲"})

    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:admin"], "admin1"))
    assert app_client.client.put(
        "/v1/admin/collections/meeting-system/default/permissions", json={"visibility_scope": "company"},
    ).status_code == 200
    entry = next(c for c in app_client.client.get("/v1/admin/collections").json()["collections"]
                 if c["collection_key"] == "default")
    assert entry["latest_status"] == "indexing"
    assert entry["latest_has_error"] is True
    assert "ollama down" in entry["latest_error"]
    assert entry["latest_attempts"] == 0
    assert entry["latest_accepted_at"]

    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"], "user1"))
    entry = next(c for c in app_client.client.get("/v1/admin/collections").json()["collections"]
                 if c["collection_key"] == "default")
    assert entry["latest_has_error"] is True
    assert entry["latest_error"] is None  # 例外訊息可能含內部服務位址，不給一般使用者
