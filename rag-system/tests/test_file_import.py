"""檔案匯入的路由：POST /v1/admin/documents/extract（只轉換、不寫入）與
批次新增 /documents/bulk（整批一個 generation）。權限、大小上限、錯誤訊息、
來源檔名保留。"""

import io
import time
import zipfile

import backend.routes_admin as routes_admin
import backend.session_auth as session_auth

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _docx(*paragraphs: tuple[str, str | None]) -> bytes:
    body = ""
    for text, style in paragraphs:
        ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        body += f"<w:p>{ppr}<w:r><w:t>{text}</w:t></w:r></w:p>"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr(
            "word/document.xml",
            f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{W}"><w:body>{body}</w:body></w:document>',
        )
    return buffer.getvalue()


def _cookie(roles, department=None, department_path=None, subject_id="user1-sub"):
    payload = {
        "subject_id": subject_id, "username": "user1", "department": department,
        "roles": roles, "exp": int(time.time()) + 3600,
    }
    if department_path is not None:
        payload["department_path"] = department_path
    return session_auth.sign_data(payload)


def _as(app_client, roles, **kwargs):
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(roles, **kwargs))


def _extract(app_client, filename, data):
    return app_client.client.post(
        "/v1/admin/documents/extract", params={"filename": filename}, content=data,
        headers={"Content-Type": "application/octet-stream"},
    )


def _generation_count():
    import backend.database as database

    with database.db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT max(received_generation) FROM collections")
            return cur.fetchone()[0]


def _new_collection(app_client, key="manual"):
    _as(app_client, ["rag:admin"])
    assert app_client.client.post("/v1/admin/collections", json={"collection_key": key}).status_code == 200
    return f"/v1/admin/collections/rag-system/{key}/documents"


def test_extract_returns_title_text_and_warnings_without_writing_anything(app_client):
    _new_collection(app_client)
    before = _generation_count()
    r = _extract(app_client, "請假辦法.docx", _docx(("請假辦法", "Heading1"), ("特休假依年資計算。", None)))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["title"] == "請假辦法" and body["kind"] == "docx"
    assert body["text"].splitlines() == ["# 請假辦法", "特休假依年資計算。"]
    assert body["characters"] == len(body["text"]) and body["warnings"] == []
    assert _generation_count() == before  # 只是轉換，沒有任何寫入


def test_extract_reports_unsupported_files_as_400_with_a_readable_message(app_client):
    _new_collection(app_client)
    r = _extract(app_client, "report.xlsx", b"PK\x03\x04 not really")
    assert r.status_code == 400 and "無法讀取" in r.json()["detail"]
    assert _extract(app_client, "old.doc", b"\xd0\xcf\x11\xe0" + b"\x00" * 64).json()["detail"].count(".docx") == 1


def test_extract_rejects_oversized_uploads(app_client, monkeypatch):
    _new_collection(app_client)
    monkeypatch.setattr(routes_admin.config, "max_upload_mb", 0)
    r = _extract(app_client, "a.txt", b"hello")
    assert r.status_code == 413


def test_extract_requires_some_edit_right(app_client):
    _new_collection(app_client)
    _as(app_client, ["rag:user"], department="業務部", department_path=["業務部"])
    assert _extract(app_client, "a.txt", b"hello").status_code == 403

    # 持有資料夾維護權的人可以
    _as(app_client, ["rag:admin"], subject_id="admin-sub")
    folder = app_client.client.post("/v1/admin/folders", json={"name": "業務資料夾"}).json()["id"]
    assert app_client.client.put(
        f"/v1/admin/folders/{folder}/edit-departments", json={"departments": ["業務部"]},
    ).status_code == 200
    _as(app_client, ["rag:user"], department="業務部", department_path=["業務部"])
    assert _extract(app_client, "a.txt", "內容".encode()).status_code == 200


def test_bulk_create_makes_one_generation_and_keeps_the_source_file(app_client):
    base = _new_collection(app_client)
    before = _generation_count()
    r = app_client.client.post(f"{base}/bulk", json={"documents": [
        {"title": "請假辦法", "body": "特休假依年資計算。", "source_file": "請假辦法.docx"},
        {"title": "出差辦法", "body": "出差需事先申請。", "source_file": "出差辦法.pdf"},
        {"title": "備註", "body": "手動輸入的內容"},
    ]})
    assert r.status_code == 200, r.text
    assert r.json()["created"] == 3
    assert _generation_count() == before + 1  # 三份文件、一次寫入

    documents = {d["metadata"]["title"]: d for d in app_client.client.get(base).json()["documents"]}
    assert set(documents) == {"請假辦法", "出差辦法", "備註"}
    assert documents["請假辦法"]["metadata"]["source_file"] == "請假辦法.docx"
    assert "source_file" not in documents["備註"]["metadata"]

    # 之後編輯內容，來源檔名要保留；其他文件重寫時也不能被洗掉
    ref = documents["請假辦法"]["external_ref"]
    assert app_client.client.patch(f"{base}/{ref}", json={"title": "請假辦法", "body": "修訂後"}).status_code == 200
    after = {d["metadata"]["title"]: d for d in app_client.client.get(base).json()["documents"]}
    assert after["請假辦法"]["metadata"]["source_file"] == "請假辦法.docx"
    assert after["出差辦法"]["metadata"]["source_file"] == "出差辦法.pdf"


def test_bulk_create_is_all_or_nothing(app_client):
    base = _new_collection(app_client)
    before = _generation_count()
    r = app_client.client.post(f"{base}/bulk", json={"documents": [
        {"title": "有標題", "body": "內容"}, {"title": "  ", "body": "沒有標題"},
    ]})
    assert r.status_code == 400 and "第 2 筆" in r.json()["detail"]
    assert _generation_count() == before
    assert app_client.client.get(base).json()["documents"] == []


def test_bulk_create_limits_and_native_only(app_client):
    base = _new_collection(app_client)
    assert app_client.client.post(f"{base}/bulk", json={"documents": []}).status_code == 400
    many = [{"title": f"文件{i}", "body": "內容"} for i in range(101)]
    assert app_client.client.post(f"{base}/bulk", json={"documents": many}).status_code == 400

    # meeting 同步來的知識庫是詞條格式，不接受檔案內容
    from helpers import build_snapshot_payload

    headers = {"X-System-Key": app_client.system_key_header("meeting-system")}
    payload = build_snapshot_payload({"t1": "詞條"})
    assert app_client.client.put("/v1/collections/ws/snapshots/1", json=payload, headers=headers).status_code == 200
    r = app_client.client.post(
        "/v1/admin/collections/meeting-system/ws/documents/bulk", json={"documents": [{"title": "x", "body": "y"}]},
    )
    assert r.status_code in (400, 403)


def test_single_create_accepts_source_file(app_client):
    base = _new_collection(app_client)
    r = app_client.client.post(base, json={"title": "規格書", "body": "內容", "source_file": "spec.pdf"})
    assert r.status_code == 200, r.text
    assert app_client.client.get(base).json()["documents"][0]["metadata"]["source_file"] == "spec.pdf"
