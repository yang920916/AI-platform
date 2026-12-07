"""POST /v1/me/query：一次查詢使用者看得到的多個知識庫、相關度門檻與
no_answer、出處、資料夾範圍，以及存取順序（子系統資格 → 觀看權 → 範圍只能
縮小）。全部走真正的路由與 SQL；embedding 用測試的假向量（相同文字 → 相同
向量 → cosine 1.0）。"""

import time

import backend.session_auth as session_auth
import backend.user_assertion_auth as user_assertion_auth
from helpers import build_snapshot_payload


class _Response:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _Httpx:
    HTTPError = ConnectionError

    def __init__(self, payload):
        self._payload = payload

    def post(self, *args, **kwargs):
        return _Response(self._payload)


def _admin(app_client):
    app_client.client.cookies.set(
        session_auth.SESSION_COOKIE_NAME,
        session_auth.sign_data({"subject_id": "admin-sub", "username": "admin", "roles": ["rag:admin"], "exp": int(time.time()) + 3600}),
    )


def _native(app_client, key, docs, folder_id=None, grant_client=True):
    """建立 native 知識庫、寫入文件，並（預設）授權 meeting-system 查詢。"""
    _admin(app_client)
    body = {"collection_key": key}
    if folder_id:
        body["folder_id"] = folder_id
    assert app_client.client.post("/v1/admin/collections", json=body).status_code == 200
    for title, text in docs:
        r = app_client.client.post(
            f"/v1/admin/collections/rag-system/{key}/documents", json={"title": title, "body": text},
        )
        assert r.status_code == 200, r.text
    if grant_client:
        r = app_client.client.post(
            f"/v1/admin/collections/rag-system/{key}/clients", json={"client_system": "meeting-system"},
        )
        assert r.status_code == 200, r.text


def _folder(app_client, name, parent_id=None):
    _admin(app_client)
    r = app_client.client.post("/v1/admin/folders", json={"name": name, "parent_id": parent_id})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _restrict(app_client, key, departments):
    _admin(app_client)
    r = app_client.client.put(
        f"/v1/admin/collections/rag-system/{key}/permissions",
        json={"visibility_scope": "restricted", "departments": departments},
    )
    assert r.status_code == 200, r.text


def _me(app_client, monkeypatch, department="業務部", path=None):
    claims = {
        "sub": "u1", "azp": "meeting-system", "roles": ["rag:user"], "department": department,
        "department_path": path or [department],
    }
    monkeypatch.setattr(user_assertion_auth, "httpx", _Httpx(claims))
    return {"X-System-Key": app_client.system_key_header("meeting-system"), "Authorization": "Bearer fake"}


def _query(app_client, headers, **body):
    body.setdefault("query_text", "退貨政策\n七天鑑賞期內可全額退款。")
    r = app_client.client.post("/v1/me/query", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _audit_rows():
    import backend.database as database

    with database.db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT decision, match_count, collections_searched, top_score FROM query_audit_log ORDER BY id")
            return cur.fetchall()


def test_searches_all_visible_collections_and_cites_sources(app_client, monkeypatch):
    folder = _folder(app_client, "客服")
    _native(app_client, "returns", [("退貨政策", "七天鑑賞期內可全額退款。")], folder_id=folder)
    _native(app_client, "shipping", [("運費說明", "滿千免運。"), ("配送時間", "三到五個工作天。")])
    headers = _me(app_client, monkeypatch)

    result = _query(app_client, headers)
    assert result["state"] == "ok"
    assert result["collections_searched"] == 2
    top = result["matches"][0]
    assert top["title"] == "退貨政策" and top["collection_key"] == "returns"
    assert top["score"] > 0.99
    assert top["folder_path"] == ["客服"] and top["system"] == "rag-system"
    assert top["indexed_at"] is not None and top["collection_id"]
    assert {m["collection_key"] for m in result["matches"]} == {"returns", "shipping"}
    scores = [m["score"] for m in result["matches"]]
    assert scores == sorted(scores, reverse=True)
    assert _audit_rows()[-1][0] == "allowed"


def test_min_score_gives_no_answer_with_top_score_for_calibration(app_client, monkeypatch):
    _native(app_client, "returns", [("退貨政策", "七天鑑賞期內可全額退款。")])
    headers = _me(app_client, monkeypatch)

    result = _query(app_client, headers, query_text="完全不相關的問題 xyz", min_score=0.9999)
    assert result["state"] == "no_answer"
    assert result["matches"] == []
    assert result["top_score"] is not None and result["top_score"] < 0.9999
    assert result["min_score"] == 0.9999 and result["collections_searched"] == 1

    decision, match_count, searched, top_score = _audit_rows()[-1]
    assert decision == "no_answer" and match_count == 0 and searched == 1 and top_score is not None

    # 同樣的門檻，問到的就是那份文件 → 有答案
    answered = _query(app_client, headers, min_score=0.9999)
    assert answered["state"] == "ok" and answered["matches"][0]["title"] == "退貨政策"


def test_default_min_score_from_configuration(app_client, monkeypatch):
    _native(app_client, "returns", [("退貨政策", "七天鑑賞期內可全額退款。")])
    headers = _me(app_client, monkeypatch)
    monkeypatch.setattr(app_client.query_service.config, "me_default_min_score", 0.9999)

    assert _query(app_client, headers, query_text="不相關的問題")["state"] == "no_answer"
    # 呼叫端明確給的 min_score 優先於部署預設
    assert _query(app_client, headers, query_text="不相關的問題", min_score=-1.0)["state"] == "ok"


def test_collections_the_user_cannot_view_are_never_searched_even_if_named(app_client, monkeypatch):
    _native(app_client, "public-faq", [("公開問答", "大家都看得到。")])
    _native(app_client, "rd-secret", [("研發機密", "只有研發部看得到。")])
    _restrict(app_client, "rd-secret", ["研發部"])
    headers = _me(app_client, monkeypatch, department="業務部")

    everything = _query(app_client, headers, query_text="研發機密\n只有研發部看得到。")
    assert everything["collections_searched"] == 1
    assert all(m["collection_key"] == "public-faq" for m in everything["matches"])

    # 指名範圍也不能繞過：不可見的知識庫靜默忽略，看不出它存在
    me = app_client.client.get("/v1/me/collections", headers=headers).json()["collections"]
    assert {c["collection_key"] for c in me} == {"public-faq"}
    import backend.database as database

    with database.db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM collections WHERE collection_key = 'rd-secret'")
            secret_id = str(cur.fetchone()[0])
    named = _query(app_client, headers, collection_ids=[secret_id])
    assert named["state"] == "no_collections" and named["matches"] == []

    # 研發部成員看得到
    rd_headers = _me(app_client, monkeypatch, department="化學課", path=["研發部", "化學課"])
    rd = _query(app_client, rd_headers, query_text="研發機密\n只有研發部看得到。")
    assert rd["collections_searched"] == 2 and rd["matches"][0]["collection_key"] == "rd-secret"


def test_collections_not_granted_to_the_calling_system_are_not_searched(app_client, monkeypatch):
    _native(app_client, "granted", [("甲", "內容甲")])
    _native(app_client, "not-granted", [("乙", "內容乙")], grant_client=False)
    headers = _me(app_client, monkeypatch)
    result = _query(app_client, headers, query_text="乙\n內容乙")
    assert result["collections_searched"] == 1
    assert all(m["collection_key"] == "granted" for m in result["matches"])


def test_folder_scope_includes_subfolders_and_only_narrows(app_client, monkeypatch):
    top = _folder(app_client, "客服")
    child = _folder(app_client, "保固", top)
    other = _folder(app_client, "財務")
    _native(app_client, "cs-faq", [("客服問答", "客服內容")], folder_id=top)
    _native(app_client, "warranty", [("保固條款", "保固內容")], folder_id=child)
    _native(app_client, "finance", [("財務報表", "財務內容")], folder_id=other)
    headers = _me(app_client, monkeypatch)

    scoped = _query(app_client, headers, folder_id=top)
    assert scoped["collections_searched"] == 2
    assert {m["collection_key"] for m in scoped["matches"]} == {"cs-faq", "warranty"}
    assert {tuple(m["folder_path"]) for m in scoped["matches"]} == {("客服",), ("客服", "保固")}

    only_child = _query(app_client, headers, folder_id=child)
    assert {m["collection_key"] for m in only_child["matches"]} == {"warranty"}

    assert _query(app_client, headers, folder_id="no-such-folder")["state"] == "no_collections"


def test_not_ready_when_the_only_collection_has_no_active_generation(app_client, monkeypatch):
    monkeypatch.setattr(app_client.snapshot_service.config, "sync_max_misses", 0)
    mirror_headers = {"X-System-Key": app_client.system_key_header("meeting-system")}
    payload = build_snapshot_payload({"t1": "詞條一", "t2": "詞條二"})
    payload["allow_async"] = True
    # meeting-system 的鏡像不會帶 allow_async，這裡只是用它造出「索引尚未完成」的知識庫
    assert app_client.client.put("/v1/collections/ws-pending/snapshots/1", json=payload, headers=mirror_headers).status_code == 202

    headers = _me(app_client, monkeypatch)
    result = _query(app_client, headers)
    assert result["state"] == "not_ready" and result["collections_skipped"] == 1
    assert _audit_rows()[-1][0] == "not_ready"


def test_collections_with_incompatible_embedding_revision_are_skipped(app_client, monkeypatch):
    _native(app_client, "current", [("退貨政策", "七天鑑賞期內可全額退款。")])
    _native(app_client, "old-vectors", [("舊版向量", "舊內容")])
    import backend.database as database

    with database.db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE collection_generations g SET embedding_revision = 99
                FROM collections c
                WHERE c.id = g.collection_id AND g.generation = c.active_generation
                  AND c.collection_key = 'old-vectors'
                """
            )
    headers = _me(app_client, monkeypatch)
    result = _query(app_client, headers)
    assert result["collections_searched"] == 1 and result["collections_skipped"] == 1
    assert all(m["collection_key"] == "current" for m in result["matches"])


def test_top_k_and_context_budget(app_client, monkeypatch):
    _native(app_client, "many", [(f"文件{i}", "內容" * 40) for i in range(6)])
    headers = _me(app_client, monkeypatch)

    assert len(_query(app_client, headers, top_k=2)["matches"]) == 2

    budgeted = _query(app_client, headers, top_k=6, max_context_chars=150)
    assert budgeted["truncated"] is True and 1 <= len(budgeted["matches"]) < 6


def test_no_collections_when_nothing_is_visible(app_client, monkeypatch):
    headers = _me(app_client, monkeypatch)
    result = _query(app_client, headers)
    assert result["state"] == "no_collections" and result["collections_searched"] == 0
    assert _audit_rows()[-1][0] == "no_collections"


def test_single_collection_endpoint_supports_min_score(app_client, monkeypatch):
    _native(app_client, "returns", [("退貨政策", "七天鑑賞期內可全額退款。")])
    headers = _me(app_client, monkeypatch)
    collection_id = app_client.client.get("/v1/me/collections", headers=headers).json()["collections"][0]["collection_id"]
    url = f"/v1/me/collections/{collection_id}/query"

    plain = app_client.client.post(url, json={"query_text": "不相關的問題"}, headers=headers).json()
    assert plain["state"] == "ok" and plain["top_score"] is not None  # 沒給門檻 → 行為不變

    gated = app_client.client.post(url, json={"query_text": "不相關的問題", "min_score": 0.9999}, headers=headers).json()
    assert gated["state"] == "no_answer" and gated["matches"] == []
    assert _audit_rows()[-1][0] == "no_answer"
