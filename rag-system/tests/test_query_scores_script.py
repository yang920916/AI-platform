"""scripts/query_scores.py：輸入一個問題，列出它跟知識庫各段落的 cosine。

腳本跑真的函式（query_service.score_rows、keyword.annotate、collections_repo）對真的資料庫；
測試用「另一個函式」query_service.cosine_similarity 獨立算一次來對帳，不是把腳本的算式重寫一遍。
embedding 用測試的假向量（相同文字 → 相同向量 → cosine 1.0）。"""

import importlib.util
import sys
import time
from pathlib import Path

import pytest

import backend.session_auth as session_auth

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "query_scores.py"


def _admin(app_client):
    app_client.client.cookies.set(
        session_auth.SESSION_COOKIE_NAME,
        session_auth.sign_data({"subject_id": "admin-sub", "username": "admin", "roles": ["rag:admin"], "exp": int(time.time()) + 3600}),
    )


def _native(app_client, key, docs):
    _admin(app_client)
    assert app_client.client.post("/v1/admin/collections", json={"collection_key": key}).status_code == 200
    for title, text in docs:
        r = app_client.client.post(f"/v1/admin/collections/rag-system/{key}/documents", json={"title": title, "body": text})
        assert r.status_code == 200, r.text


def _run(monkeypatch, capsys, *argv):
    """載入腳本（跟在容器裡 `python - < 腳本` 一樣，每次重新執行）並用給定參數跑 main()。"""
    spec = importlib.util.spec_from_file_location("query_scores_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(sys, "argv", ["query_scores.py", *argv])
    code = module.main()
    out = capsys.readouterr()
    return code, out.out, out.err


def _chunks(app_client):
    import backend.collections_repo as collections_repo
    import backend.database as database

    with database.db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM collections")
            ids = [row[0] for row in cur.fetchall()]
        return collections_repo.fetch_ready_chunks_for_collections(conn, ids)


def _counts():
    import backend.database as database

    with database.db() as conn:
        with conn.cursor() as cur:
            result = {}
            for table in ("collections", "documents", "chunks", "embedding_cache"):
                cur.execute(f"SELECT count(*) FROM {table}")
                result[table] = cur.fetchone()[0]
            return result


@pytest.fixture
def two_kbs(app_client):
    _native(app_client, "hr", [("年假規定", "特休假依年資給假，到職滿一年有七天。請假要在系統填單。"), ("加班申請", "加班要事先申請，主管核准後才算加班時數。")])
    _native(app_client, "it", [("申請 VPN", "遠端連線要先向資訊部申請 VPN 帳號，核准後才能使用。")])
    return app_client


def test_query_prints_the_exact_cosine_of_the_best_chunk(two_kbs, monkeypatch, capsys):
    import backend.query_service as query_service

    chunk = next(row for row in _chunks(two_kbs) if row.external_ref and "VPN" in row.content)
    code, out, err = _run(monkeypatch, capsys, chunk.content, "--no-keyword")
    assert code == 0, err
    lines = [line for line in out.splitlines() if line.strip()[:2].strip().isdigit()]
    assert lines, out
    first = lines[0].split()
    # 問題跟這段文字一字不差：假向量相同，cosine 一定是 1.0
    assert first[0] == "1" and first[1] == "1.0000"
    assert "rag-system/it" in lines[0]

    # 每一列印出的 cosine，都跟獨立函式算出來的一樣（不是腳本自己重算）
    query_vector = two_kbs.fake_embedding.embed(chunk.content)
    by_prefix = {" ".join(row.content.split())[:10]: row for row in _chunks(two_kbs)}
    shown = 0
    for line in lines:
        cosine = float(line.split()[1])
        for prefix, row in by_prefix.items():
            if prefix and prefix in line:
                assert cosine == pytest.approx(query_service.cosine_similarity(query_vector, row.embedding), abs=5e-5)
                shown += 1
                break
    assert shown >= 2, out


def test_header_reports_top_score_counts_and_threshold(two_kbs, monkeypatch, capsys):
    code, out, _err = _run(monkeypatch, capsys, "年假怎麼請")
    assert code == 0
    assert "問題：年假怎麼請" in out
    assert "查了 2 個知識庫、" in out and "個段落" in out
    assert "最高 cosine：" in out
    assert "RAG_ME_DEFAULT_MIN_SCORE：沒設（不過濾）" in out
    # 表頭四個欄位都在
    assert all(word in out for word in ("cosine", "keyword", "hybrid", "命中"))


def test_threshold_line_says_whether_the_best_score_reaches_it(two_kbs, monkeypatch, capsys):
    monkeypatch.setenv("RAG_ME_DEFAULT_MIN_SCORE", "0.99")
    import importlib
    import backend.config as config

    importlib.reload(config)
    chunk = _chunks(two_kbs)[0]
    _code, out, _err = _run(monkeypatch, capsys, chunk.content)
    assert "RAG_ME_DEFAULT_MIN_SCORE：0.99" in out and "有達到門檻" in out
    _code, out, _err = _run(monkeypatch, capsys, "完全沒有關係的另一句話")
    assert "沒有達到門檻" in out


def test_collection_filter_and_unknown_collection(two_kbs, monkeypatch, capsys):
    code, out, _err = _run(monkeypatch, capsys, "VPN", "--collection", "rag-system/it")
    assert code == 0 and "查了 1 個知識庫" in out
    assert "rag-system/hr" not in out

    code, out, err = _run(monkeypatch, capsys, "VPN", "--collection", "rag-system/nope")
    assert code == 2 and "找不到知識庫：rag-system/nope" in err and out == ""


def test_top_limits_rows_and_no_keyword_makes_hybrid_equal_cosine(two_kbs, monkeypatch, capsys):
    code, out, _err = _run(monkeypatch, capsys, "加班", "--top", "2", "--no-keyword")
    assert code == 0
    rows = [line.split() for line in out.splitlines() if line.strip()[:2].strip().isdigit()]
    assert len(rows) == 2
    for row in rows:
        assert row[1] == row[3], "不做關鍵字比對時 hybrid 就是 cosine"
        assert row[2] == "0.000"


def test_list_shows_collections_and_chunk_counts(two_kbs, monkeypatch, capsys):
    code, out, _err = _run(monkeypatch, capsys, "--list")
    assert code == 0
    assert "rag-system/hr" in out and "rag-system/it" in out
    assert "可查" in out and "目前 embedding 設定" in out
    assert two_kbs.fake_embedding.call_count >= 0


def test_requires_a_question_unless_listing(two_kbs, monkeypatch, capsys):
    with pytest.raises(SystemExit) as stop:
        _run(monkeypatch, capsys)
    assert stop.value.code == 2


def test_script_only_reads_and_embeds_once(two_kbs, monkeypatch, capsys):
    before = _counts()
    calls = two_kbs.fake_embedding.call_count
    code, _out, _err = _run(monkeypatch, capsys, "年假")
    assert code == 0
    assert two_kbs.fake_embedding.call_count == calls + 1, "整支腳本只算一次問題的向量"
    assert _counts() == before, "唯讀：不新增也不刪任何資料"
