"""每個知識庫都能放入檔案：RAG 內自建的整份存成文件（既有測試）；會議同步與管理部知識庫的正本在來源系統，
檔案先依標題與段落切成數段、每段一筆條目，預覽與寫入用同一個切法，整批一次寫回來源系統。
切段是純函式；預覽、寫入、權限與上限走真正的路由與真正的資料庫，只有「寫回來源系統」的網路呼叫換成假的。"""

import time

import backend.config as config_module
import backend.doc_segments as doc_segments
import backend.session_auth as session_auth
import backend.write_proxy_client as write_proxy_client
from helpers import build_snapshot_payload

LONG_PARAGRAPH = "這是一段說明文字，用來讓每一章都有足夠的內容被切開。" * 12   # 約 300 字


def _document(chapters=3):
    parts = ["# 請假辦法"]
    for number in range(1, chapters + 1):
        parts.append(f"## 第{number}章 規定\n{LONG_PARAGRAPH}\n\n{LONG_PARAGRAPH}")
    return "\n\n".join(parts)


# ── 切段（純函式）──────────────────────────────────────────────────────

def test_a_short_text_is_one_segment_titled_with_the_file_name():
    segments = doc_segments.segment_document("請假辦法", "三天以上需主管核准。")
    assert [(s.term, s.definition) for s in segments] == [("請假辦法", "三天以上需主管核准。")]


def test_a_long_document_is_cut_by_headings_with_the_chapter_in_the_title():
    segments = doc_segments.segment_document("請假辦法", _document())
    assert len(segments) >= 3
    assert all(s.term.startswith("請假辦法") for s in segments)
    assert any("第1章" in s.term for s in segments) and any("第3章" in s.term for s in segments)
    limit = config_module.config.segment_max_chars
    assert all(0 < len(s.definition) <= limit + 80 for s in segments), "每段短到向量模型放得下（加上標題也一樣）"
    assert all(not s.definition.startswith("【") for s in segments), "章節已經在標題裡，內容不重複"
    assert all(len(s.term) <= doc_segments.MAX_TERM_CHARS for s in segments)


def test_a_chapter_cut_into_several_pieces_gets_numbered_titles_so_none_look_alike():
    segments = doc_segments.segment_document("手冊", "# 手冊\n## 唯一的一章\n" + "\n\n".join([LONG_PARAGRAPH] * 6))
    terms = [s.term for s in segments]
    assert len(terms) == len(set(terms)) and len(terms) >= 2
    assert all("段）" in term for term in terms) and terms[0].endswith(f"（第 1／{len(terms)} 段）")


def test_segmenting_is_deterministic_and_empty_text_has_no_segments():
    assert doc_segments.segment_document("a", _document()) == doc_segments.segment_document("a", _document())
    assert doc_segments.segment_document("a", "   \n ") == []
    assert doc_segments.segment_document("", "有內容")[0].term == "未命名文件"


# ── 路由 ───────────────────────────────────────────────────────────────

def _cookie(roles, subject_id, username):
    return session_auth.sign_data({
        "subject_id": subject_id, "username": username, "department": "業務部", "department_path": ["業務部"],
        "roles": roles, "exp": int(time.time()) + 3600,
    })


def _as_admin(app_client):
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:admin"], "admin-sub", "admin1"))


def _push(app_client, system, key, origin_ref=None):
    payload = build_snapshot_payload({"a": "內容甲"})
    if origin_ref:
        payload["origin_ref"] = origin_ref
    response = app_client.client.put(
        f"/v1/collections/{key}/snapshots/1", json=payload, headers={"X-System-Key": app_client.system_key_header(system)},
    )
    assert response.status_code == 200, response.text


def _fake_source(monkeypatch, ok=True, message="✅ 已新增 3 筆知識", generation=7):
    calls = []

    def create_bulk(system, origin_ref, payload):
        calls.append((system, origin_ref, payload))
        return ok, (generation if ok else None), message
    monkeypatch.setattr(write_proxy_client, "create_bulk", create_bulk)
    return calls


def _items(*titles):
    return [{"title": title, "body": _document(), "source_file": f"{title}.docx"} for title in titles]


def test_preview_shows_how_many_entries_each_file_becomes_without_writing(app_client, monkeypatch):
    _as_admin(app_client)
    _push(app_client, "meeting-system", "ws-meeting", origin_ref="示範")
    calls = _fake_source(monkeypatch)
    base = "/v1/admin/collections/meeting-system/ws-meeting/documents"

    response = app_client.client.post(f"{base}/preview", json={"documents": _items("請假辦法", "出差辦法")})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["category"] == "rules" and [d["title"] for d in body["documents"]] == ["請假辦法", "出差辦法"]
    assert body["total"] == sum(len(d["segments"]) for d in body["documents"]) >= 6
    first = body["documents"][0]["segments"][0]
    assert first["term"].startswith("請假辦法") and first["characters"] > 0
    assert calls == [], "預覽只算不寫"


def test_bulk_writes_every_segment_to_the_source_in_one_call(app_client, monkeypatch):
    _as_admin(app_client)
    _push(app_client, "meeting-system", "ws-meeting", origin_ref="示範")
    calls = _fake_source(monkeypatch)
    base = "/v1/admin/collections/meeting-system/ws-meeting/documents"
    items = _items("請假辦法")

    preview = app_client.client.post(f"{base}/preview", json={"documents": items}).json()
    response = app_client.client.post(f"{base}/bulk", json={"documents": items})
    assert response.status_code == 200, response.text
    assert response.json()["generation"] == 7 and response.json()["created"] == preview["total"]

    (system, origin_ref, payload), = calls
    assert (system, origin_ref) == ("meeting-system", "示範"), "寫回來源系統的 workspace，不是 RAG 的知識庫代稱"
    assert payload["acting_admin"] == "admin1"
    records = payload["records"]
    assert [r["term"] for r in records] == [s["term"] for s in preview["documents"][0]["segments"]], "寫進去的就是預覽看到的"
    assert {r["category"] for r in records} == {"rules"} and {r["status"] for r in records} == {"active"}
    assert {r["reviewer_note"] for r in records} == {"由檔案「請假辦法.docx」匯入"}
    assert all(r["definition"].strip() for r in records)


def test_the_management_knowledge_base_uses_the_attachment_type(app_client, monkeypatch):
    _as_admin(app_client)
    _push(app_client, "todo", "todo-management", origin_ref="todo-management")
    calls = _fake_source(monkeypatch)
    response = app_client.client.post(
        "/v1/admin/collections/todo/todo-management/documents/bulk", json={"documents": _items("工作守則")},
    )
    assert response.status_code == 200, response.text
    (system, origin_ref, payload), = calls
    assert (system, origin_ref) == ("todo", "todo-management")
    assert {r["category"] for r in payload["records"]} == {"附件知識"}


def test_a_source_system_failure_is_reported_and_nothing_is_claimed_written(app_client, monkeypatch):
    _as_admin(app_client)
    _push(app_client, "meeting-system", "ws-meeting", origin_ref="示範")
    _fake_source(monkeypatch, ok=False, message="第 2 筆（某段）沒有說明內容。")
    response = app_client.client.post("/v1/admin/collections/meeting-system/ws-meeting/documents/bulk", json={"documents": _items("請假辦法")})
    assert response.status_code == 502 and "沒有說明內容" in response.json()["detail"]


def test_limits_empty_files_and_unsupported_sources_are_refused_before_anything_is_sent(app_client, monkeypatch):
    _as_admin(app_client)
    _push(app_client, "meeting-system", "ws-meeting", origin_ref="示範")
    calls = _fake_source(monkeypatch)
    base = "/v1/admin/collections/meeting-system/ws-meeting/documents/bulk"

    assert app_client.client.post(base, json={"documents": []}).status_code == 400
    assert app_client.client.post(base, json={}).status_code == 400
    empty = app_client.client.post(base, json={"documents": [{"title": "空的", "body": "  "}]})
    assert empty.status_code == 400 and "第 1 份文件沒有內容" in empty.json()["detail"]

    monkeypatch.setattr(config_module.config, "max_segments_per_request", 2)
    over = app_client.client.post(base, json={"documents": _items("請假辦法")})
    assert over.status_code == 400 and "超過一次 2 筆的上限" in over.json()["detail"]
    over_preview = app_client.client.post(base.replace("/bulk", "/preview"), json={"documents": _items("請假辦法")})
    assert over_preview.status_code == 400, "預覽也擋同一個上限，不會預覽得過、寫入卻失敗"
    assert calls == []


def test_a_synced_knowledge_base_without_a_source_ref_does_not_accept_files(app_client, monkeypatch):
    """像寫作風格知識庫這種沒有來源識別碼的：不能從 RAG 寫入，上傳整條路都擋下，畫面也不顯示。"""
    _as_admin(app_client)
    _push(app_client, "meeting-system", "ws-styled-minutes-style")
    calls = _fake_source(monkeypatch)
    base = "/v1/admin/collections/meeting-system/ws-styled-minutes-style/documents"
    assert app_client.client.post(f"{base}/bulk", json={"documents": _items("請假辦法")}).status_code == 400
    assert app_client.client.post(f"{base}/preview", json={"documents": _items("請假辦法")}).status_code == 400
    assert calls == []

    listing = {c["collection_key"]: c["can_write_source"] for c in app_client.client.get("/v1/admin/collections").json()["collections"]}
    assert listing["ws-styled-minutes-style"] is False
    _push(app_client, "meeting-system", "ws-meeting", origin_ref="示範")
    app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})
    listing = {c["collection_key"]: c["can_write_source"] for c in app_client.client.get("/v1/admin/collections").json()["collections"]}
    assert listing["ws-meeting"] is True and listing["faq"] is True


def test_native_knowledge_bases_keep_storing_the_whole_file_and_need_no_preview(app_client, monkeypatch):
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})
    calls = _fake_source(monkeypatch)
    base = "/v1/admin/collections/rag-system/faq/documents"
    assert app_client.client.post(f"{base}/preview", json={"documents": _items("請假辦法")}).status_code == 400
    created = app_client.client.post(f"{base}/bulk", json={"documents": [{"title": "請假辦法", "body": "三天以上需主管核准。", "source_file": "請假辦法.txt"}]})
    assert created.status_code == 200 and created.json()["created"] == 1
    documents = app_client.client.get(base).json()["documents"]
    assert [d["metadata"]["title"] for d in documents] == ["請假辦法"], "整份存成一份文件，沒有切成條目"
    assert calls == []


def test_only_people_who_can_edit_that_knowledge_base_can_upload(app_client, monkeypatch):
    _as_admin(app_client)
    _push(app_client, "meeting-system", "ws-meeting", origin_ref="示範")
    calls = _fake_source(monkeypatch)
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"], "plain-sub", "plain"))
    base = "/v1/admin/collections/meeting-system/ws-meeting/documents"
    assert app_client.client.post(f"{base}/bulk", json={"documents": _items("請假辦法")}).status_code == 403
    assert app_client.client.post(f"{base}/preview", json={"documents": _items("請假辦法")}).status_code == 403
    assert calls == []
