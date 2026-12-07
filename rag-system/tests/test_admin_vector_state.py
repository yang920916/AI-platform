"""後台知識庫列表要自己分辨三件事：向量是不是目前設定的模型算好的、是不是正在重新算、還是要等來源重新推送。

2026-11-30 換向量模型（nomic-embed-text → bge-m3）時，後台寫「已完成」，但那一版其實是舊模型算的，
查詢會整個跳過它（execute_multi_query 的規則）。這裡測：
  1. 後端：列表的 vectors_stale 跟查詢跳過是同一個判斷（真的路由、真的 SQL、真的 execute_multi_query）；
     重新計算時帶出「算到幾段」，算完（worker 補完）自動變回非 stale；
  2. 頁面：真的執行 index.html 裡的 statusCell／scheduleCollectionsPoll（用 Node 跑，不是重寫一份邏輯）。"""

import json
import shutil
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import backend.session_auth as session_auth
from backend.embedding_client import EmbeddingUnavailableError
from helpers import build_snapshot_payload

ADMIN_HTML = Path(__file__).parents[1] / "backend" / "static" / "index.html"


# ---------------------------------------------------------------- 後端


class _Flaky:
    """前 budget 次算得出向量，之後就像 Ollama 掛了（用來停在「算到一半」）。"""

    def __init__(self, good, budget):
        self.good, self.budget = good, budget

    def embed(self, text):
        if self.budget <= 0:
            raise EmbeddingUnavailableError("ollama down")
        self.budget -= 1
        return self.good.embed(text)


def _db_exec(sql, params=()):
    import backend.database as database

    with database.db() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)


def _headers(app_client):
    return {"X-System-Key": app_client.system_key_header("meeting-system")}


def _push(app_client, generation, docs):
    return app_client.client.put(
        f"/v1/collections/default/snapshots/{generation}",
        json=build_snapshot_payload(docs), headers=_headers(app_client),
    )


def _admin_list(app_client):
    app_client.client.cookies.set(
        session_auth.SESSION_COOKIE_NAME,
        session_auth.sign_data({
            "subject_id": "admin1", "username": "admin1", "department": None,
            "roles": ["rag:admin"], "exp": int(time.time()) + 3600,
        }),
    )
    body = app_client.client.get("/v1/admin/collections").json()
    return body, next(c for c in body["collections"] if c["collection_key"] == "default")


def _switch_model(monkeypatch, revision):
    """跟「改 .env 並重啟 rag-system」等效：部署設定的向量版本變了，資料庫裡的舊版本沒動。"""
    import backend.config as config_module

    monkeypatch.setattr(config_module.config, "embedding_revision", revision)


def _multi_query(app_client):
    import backend.collections_repo as collections_repo
    import backend.database as database
    from backend.schemas import MultiQueryRequest

    with database.db() as conn:
        collection = collections_repo.get_active_generation_row(conn, "meeting-system", "default")
    return app_client.query_service.execute_multi_query([collection], MultiQueryRequest(query_text="內容甲"), {})


def test_vectors_built_with_the_current_model_are_not_stale(app_client):
    assert _push(app_client, 1, {"a": "內容甲"}).status_code == 200

    body, entry = _admin_list(app_client)

    import backend.config as config_module

    assert body["embedding"] == {"model": config_module.config.embedding_model, "revision": 1}
    assert entry["vectors_stale"] is False
    assert entry["active_embedding_model"] == config_module.config.embedding_model
    assert entry["active_embedding_revision"] == 1
    assert entry["latest_status"] == "ready"
    assert entry["indexing_done"] is None and entry["indexing_total"] is None
    assert _multi_query(app_client).state == "ok"


def test_after_switching_models_the_list_says_stale_and_queries_really_skip_it(app_client, monkeypatch):
    assert _push(app_client, 1, {"a": "內容甲"}).status_code == 200
    _switch_model(monkeypatch, 2)

    body, entry = _admin_list(app_client)

    assert body["embedding"]["revision"] == 2
    # 就是 VM 上看到的情形：兩邊版本號一樣、處理狀態是 ready，但向量是舊版本算的
    assert entry["latest_status"] == "ready"
    assert entry["active_generation"] == entry["received_generation"] == 1
    assert entry["vectors_stale"] is True
    assert entry["active_embedding_revision"] == 1
    # 後台說「需重算」跟查詢真的跳過，是同一件事
    result = _multi_query(app_client)
    assert result.state == "not_ready" and result.collections_skipped == 1


def test_recomputing_shows_progress_and_recovers_by_itself_when_done(app_client, monkeypatch):
    good = app_client.fake_embedding
    assert _push(app_client, 1, {"a": "內容甲"}).status_code == 200
    _switch_model(monkeypatch, 2)

    # 換模型之後來源重新推送：兩段裡只算好一段，Ollama 就掛了
    monkeypatch.setattr(app_client.snapshot_service, "embedding_client", _Flaky(good, 1))
    with pytest.raises(EmbeddingUnavailableError):
        _push(app_client, 2, {"a": "內容甲", "b": "內容乙"})

    _body, entry = _admin_list(app_client)
    assert entry["latest_status"] == "indexing"
    assert entry["received_generation"] == 2 and entry["active_generation"] == 1
    assert entry["vectors_stale"] is True, "新版本還沒算完，生效的仍是舊模型算的那一版"
    assert (entry["indexing_done"], entry["indexing_total"]) == (1, 2)
    assert _multi_query(app_client).collections_skipped == 1

    # 服務恢復、worker 補完：頁面不用任何人動手就變成已完成
    monkeypatch.setattr(app_client.snapshot_service, "embedding_client", good)
    _db_exec("UPDATE collection_generations SET accepted_at = now() - interval '10 minutes'")
    assert app_client.index_worker.process_one() is True

    _body, entry = _admin_list(app_client)
    assert entry["latest_status"] == "ready" and entry["active_generation"] == 2
    assert entry["vectors_stale"] is False
    assert entry["active_embedding_revision"] == 2
    assert entry["indexing_done"] is None and entry["indexing_total"] is None
    result = _multi_query(app_client)
    assert result.state == "ok" and result.collections_skipped == 0


def test_a_first_time_push_that_is_still_indexing_is_not_called_stale(app_client, monkeypatch):
    """還沒有任何生效的版本（第一次推送卡住）：沒有舊向量可言，只是處理中，不是需重算。"""
    monkeypatch.setattr(app_client.snapshot_service, "embedding_client", _Flaky(app_client.fake_embedding, 0))
    with pytest.raises(EmbeddingUnavailableError):
        _push(app_client, 1, {"a": "內容甲"})

    _body, entry = _admin_list(app_client)
    assert entry["active_generation"] is None
    assert entry["vectors_stale"] is False
    assert (entry["indexing_done"], entry["indexing_total"]) == (0, 1)


# ---------------------------------------------------------------- 頁面（真的執行 index.html 裡的函式）

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="需要 node 才能執行頁面裡的函式")


def _function_source(html, head):
    start = html.index(head)
    return html[start:html.index("\n}\n", start) + 3]


def _run_node(tmp_path, body):
    html = ADMIN_HTML.read_text(encoding="utf-8")
    status_labels = html[html.index("const STATUS_BADGE_LABELS"):]
    status_labels = status_labels[:status_labels.index("\n") + 1]
    sources = "\n".join([
        status_labels,
        _function_source(html, "function statusBadge("),
        _function_source(html, "function formatElapsed("),
        _function_source(html, "function vectorModelText("),
        _function_source(html, "function statusCell("),
    ])
    prelude = (
        "const escapeHtml = (v) => String(v).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/\"/g,'&quot;');\n"
    )
    script = tmp_path / "page_test.js"
    script.write_text(prelude + sources + "\n" + body, encoding="utf-8")
    done = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


EMBEDDING = {"model": "bge-m3", "revision": 2}


def _cell(tmp_path, **fields):
    row = {"system": "todo", "write_mode": "proxied", "latest_status": "ready", "vectors_stale": False,
           "active_embedding_model": "nomic-embed-text", "active_embedding_revision": 1,
           "indexing_done": None, "indexing_total": None, "latest_accepted_at": None,
           "latest_error": None, "latest_has_error": False}
    row.update(fields)
    return _run_node(tmp_path, f"console.log(JSON.stringify(statusCell({json.dumps(row)}, {json.dumps(EMBEDDING)})));")


@needs_node
def test_page_shows_completed_with_no_note_when_vectors_are_current(tmp_path):
    html = _cell(tmp_path)
    assert html == '<span class="badge ready">已完成</span>'


@needs_node
def test_page_says_to_recompute_when_stale_and_nothing_is_running(tmp_path):
    html = _cell(tmp_path)  # 對照：同一列、非 stale
    assert "需重算向量" not in html

    html = _cell(tmp_path, vectors_stale=True)
    assert '<span class="badge stale">需重算向量</span>' in html
    assert "已完成" not in html
    assert "nomic-embed-text（第 1 版）" in html and "bge-m3（第 2 版）" in html
    assert "查詢暫時跳過" in html
    assert "要由來源系統（todo）重新推送一次" in html

    html = _cell(tmp_path, vectors_stale=True, write_mode="native", system="rag-system")
    assert "編輯儲存任一筆知識就會重算" in html and "來源系統" not in html


@needs_node
def test_page_shows_recomputing_with_progress_when_stale_and_indexing(tmp_path):
    html = _cell(tmp_path, vectors_stale=True, latest_status="indexing", indexing_done=45, indexing_total=89)
    assert '<span class="badge indexing">重新計算向量中</span>' in html
    assert "向量已算 45/89 段" in html
    assert "算完會自動恢復查詢" in html
    assert "需重算向量" not in html and "重新推送一次" not in html


@needs_node
def test_page_keeps_the_old_indexing_and_failed_behaviour(tmp_path):
    # 普通的處理中（沒換模型）：還是「處理中」，只多一行進度
    html = _cell(tmp_path, latest_status="indexing", indexing_done=3, indexing_total=10)
    assert '<span class="badge indexing">處理中</span>' in html and "向量已算 3/10 段" in html
    assert "查詢暫時跳過" not in html and "背景會自動重試" not in html

    # 剛開始、沒有進度資料：跟以前一樣只有徽章
    assert _cell(tmp_path, latest_status="indexing") == '<span class="badge indexing">處理中</span>'

    # 卡了十分鐘：「已 10 分鐘」＋自動重試的說明（跟以前一樣）
    stuck = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    html = _cell(tmp_path, latest_status="indexing", latest_accepted_at=stuck)
    assert "已 10 分鐘" in html and "背景會自動重試" in html

    # 失敗：標籤還是「失敗」，原因照樣顯示；就算是舊向量也不改成「需重算」（失敗比較要緊）
    html = _cell(tmp_path, latest_status="failed", latest_error="ollama down", vectors_stale=True)
    assert '<span class="badge failed">失敗</span>' in html
    assert "上次失敗：" in html and "ollama down" in html and "背景會每 5 分鐘自動重試" in html
    assert "查詢暫時跳過" in html and "重新推送一次" not in html


@needs_node
def test_page_escapes_model_names_and_system_names(tmp_path):
    html = _cell(tmp_path, vectors_stale=True, active_embedding_model="<img src=x onerror=alert(1)>", system="<b>")
    assert "<img" not in html and "&lt;img" in html
    assert "<b>" not in html and "&lt;b&gt;" in html


@needs_node
def test_page_polls_only_while_something_is_recomputing_or_waiting(tmp_path):
    html = ADMIN_HTML.read_text(encoding="utf-8")
    start = html.index("let collectionsPollTimer = null;")
    poll_source = html[start:html.index("\n}\n", html.index("function scheduleCollectionsPoll(")) + 3]
    script = tmp_path / "poll_test.js"
    script.write_text(
        "const timers = []; let cleared = 0; let loads = 0;\n"
        "function setTimeout(fn, ms) { timers.push({ fn, ms }); return timers.length; }\n"
        "function clearTimeout() { cleared += 1; }\n"
        "const document = { hidden: false };\n"
        "function loadCollections() { loads += 1; }\n"
        + poll_source +
        """
const out = {};
scheduleCollectionsPoll([{ latest_status: 'ready', vectors_stale: false }]);
out.idle = timers.length;
scheduleCollectionsPoll([{ latest_status: 'indexing' }]);
out.working = timers[timers.length - 1].ms;
timers[timers.length - 1].fn();
out.loadedWhenVisible = loads;
scheduleCollectionsPoll([{ latest_status: 'ready', vectors_stale: true }]);
out.waiting = timers[timers.length - 1].ms;
scheduleCollectionsPoll([{ latest_status: 'ready', vectors_stale: true }, { latest_status: 'indexing', vectors_stale: true }]);
out.both = timers[timers.length - 1].ms;
document.hidden = true;
const before = timers.length;
timers[timers.length - 1].fn();
out.loadedWhenHidden = loads;
out.rescheduledWhenHidden = timers.length - before;
out.clearedPrevious = cleared >= 4;
console.log(JSON.stringify(out));
""", encoding="utf-8")
    done = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {
        "idle": 0,                       # 都完成了就不輪詢
        "working": 5000,                 # 正在算：每 5 秒更新，算完自己變成已完成
        "loadedWhenVisible": 1,
        "waiting": 30000,                # 沒在算但需重算：每 30 秒看一次，來源一推送就會自己轉成重新計算中
        "both": 5000,
        "loadedWhenHidden": 1,           # 背景分頁不更新（次數沒有再增加）
        "rescheduledWhenHidden": 1,      # 但會排下一次
        "clearedPrevious": True,         # 每次重排都先清掉上一個計時器，不會疊出一堆
    }


def test_page_is_wired_to_the_new_fields():
    html = ADMIN_HTML.read_text(encoding="utf-8")
    assert "statusCell(c, currentEmbedding)" in html
    assert "currentEmbedding = data.embedding || null;" in html
    assert "scheduleCollectionsPoll(data.collections);" in html
    # 「已完成索引」那張卡片不再把舊模型算的算進去，並說明有幾個查詢會跳過
    assert "c.latest_status === 'ready' && !c.vectors_stale" in html
    assert 'id="stat-ready-note"' in html and "查詢暫時跳過" in html
    assert ".badge.stale" in html and ".summary-note.warn" in html
