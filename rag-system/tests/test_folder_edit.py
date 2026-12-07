"""資料夾層級的維護權：授權給部門（含下屬部門）或個人，往下涵蓋整棵子樹；
仍要求看得到該知識庫；不包含任何權限管理；可在自己的子樹建立知識庫與子
資料夾。全部走真正的路由與 SQL。"""

import time

import backend.iam_directory_client as iam_directory_client
import backend.session_auth as session_auth


def _cookie(roles, department=None, department_path=None, subject_id="user1-sub", username="user1"):
    payload = {
        "subject_id": subject_id, "username": username, "department": department,
        "roles": roles, "exp": int(time.time()) + 3600,
    }
    if department_path is not None:
        payload["department_path"] = department_path
    return session_auth.sign_data(payload)


def _as_admin(app_client):
    app_client.client.cookies.set(
        session_auth.SESSION_COOKIE_NAME, _cookie(["rag:admin"], subject_id="admin-sub", username="admin"),
    )


def _as_user(app_client, department, path=None, subject_id="user1-sub"):
    app_client.client.cookies.set(
        session_auth.SESSION_COOKIE_NAME,
        _cookie(["rag:user"], department=department, department_path=path, subject_id=subject_id),
    )


def _folder(app_client, name, parent_id=None):
    r = app_client.client.post("/v1/admin/folders", json={"name": name, "parent_id": parent_id})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _scope(app_client, folder_id, scope, departments=()):
    r = app_client.client.put(
        f"/v1/admin/folders/{folder_id}/permissions",
        json={"visibility_scope": scope, "departments": list(departments)},
    )
    assert r.status_code == 200, r.text


def _edit_departments(app_client, folder_id, departments):
    r = app_client.client.put(f"/v1/admin/folders/{folder_id}/edit-departments", json={"departments": departments})
    assert r.status_code == 200, r.text


def _collection(app_client, key, folder_id=None):
    body = {"collection_key": key}
    if folder_id:
        body["folder_id"] = folder_id
    r = app_client.client.post("/v1/admin/collections", json=body)
    assert r.status_code == 200, r.text


def _add_doc(app_client, key, title="標題", body="內容"):
    return app_client.client.post(
        f"/v1/admin/collections/rag-system/{key}/documents", json={"title": title, "body": body},
    )


RD_PATH = ["研發部", "化學課"]


def _setup_rd_folder(app_client, key="rd-wiki"):
    """研發部資料夾：限定研發部可見、研發部成員（含化學課）可維護。"""
    _as_admin(app_client)
    folder = _folder(app_client, "研發部")
    _scope(app_client, folder, "restricted", ["研發部"])
    _edit_departments(app_client, folder, ["研發部"])
    _collection(app_client, key, folder)
    return folder


def test_department_member_can_edit_collection_in_folder_subtree(app_client):
    _setup_rd_folder(app_client)
    _as_user(app_client, "化學課", RD_PATH)

    created = _add_doc(app_client, "rd-wiki", "製程規範", "步驟一")
    assert created.status_code == 200, created.text
    ref = app_client.client.get("/v1/admin/collections/rag-system/rd-wiki/documents").json()["documents"][0]["external_ref"]
    base = f"/v1/admin/collections/rag-system/rd-wiki/documents/{ref}"
    assert app_client.client.patch(base, json={"title": "製程規範", "body": "步驟一（修訂）"}).status_code == 200
    assert app_client.client.delete(base).status_code == 200


def test_edit_grant_covers_nested_subfolders(app_client):
    folder = _setup_rd_folder(app_client, "top-level-wiki")
    _as_admin(app_client)
    child = _folder(app_client, "化學課文件", folder)
    grand = _folder(app_client, "製程", child)
    _collection(app_client, "deep-wiki", grand)

    _as_user(app_client, "化學課", RD_PATH)
    assert _add_doc(app_client, "deep-wiki").status_code == 200


def test_non_member_cannot_edit_and_cannot_even_see_a_restricted_folder(app_client):
    _setup_rd_folder(app_client)
    _as_user(app_client, "生產課", ["生產課"])
    assert _add_doc(app_client, "rd-wiki").status_code == 404  # 看不到＝跟不存在一樣


def test_edit_grant_does_not_grant_view(app_client):
    """維護權不單獨產生觀看權：授權給生產部維護，但資料夾限定研發部可見 →
    生產部成員仍然看不到、也就不能編輯。"""
    _as_admin(app_client)
    folder = _folder(app_client, "研發部")
    _scope(app_client, folder, "restricted", ["研發部"])
    _edit_departments(app_client, folder, ["生產部"])
    _collection(app_client, "rd-wiki", folder)

    _as_user(app_client, "生產部", ["生產部"])
    assert _add_doc(app_client, "rd-wiki").status_code == 404
    listing = app_client.client.get("/v1/admin/collections").json()["collections"]
    assert not any(c["collection_key"] == "rd-wiki" for c in listing)


def test_individual_view_deny_still_blocks_folder_editor(app_client, monkeypatch):
    monkeypatch.setattr(
        iam_directory_client, "find_user",
        lambda subject_id: {"sub": subject_id, "preferred_username": "user1", "department": "化學課", "department_path": RD_PATH},
    )
    _setup_rd_folder(app_client)
    _as_admin(app_client)
    r = app_client.client.post(
        "/v1/admin/collections/rag-system/rd-wiki/view-grants",
        json={"subject_id": "user1-sub", "grant_type": "deny"},
    )
    assert r.status_code == 200

    _as_user(app_client, "化學課", RD_PATH)
    assert _add_doc(app_client, "rd-wiki").status_code == 404


def test_individual_user_edit_grant_on_folder(app_client, monkeypatch):
    monkeypatch.setattr(
        iam_directory_client, "find_user",
        lambda subject_id: {"sub": subject_id, "preferred_username": "wang", "department": "業務部"},
    )
    _as_admin(app_client)
    folder = _folder(app_client, "公開資料夾")
    _collection(app_client, "public-wiki", folder)
    r = app_client.client.post(f"/v1/admin/folders/{folder}/edit-grants", json={"subject_id": "wang-sub"})
    assert r.status_code == 200 and r.json()["username"] == "wang"

    _as_user(app_client, "業務部", ["業務部"], subject_id="wang-sub")
    assert _add_doc(app_client, "public-wiki").status_code == 200

    _as_user(app_client, "業務部", ["業務部"], subject_id="other-sub")
    assert _add_doc(app_client, "public-wiki").status_code == 403  # 看得到、但沒有維護權

    _as_admin(app_client)
    assert app_client.client.delete(f"/v1/admin/folders/{folder}/edit-grants/wang-sub").status_code == 200
    _as_user(app_client, "業務部", ["業務部"], subject_id="wang-sub")
    assert _add_doc(app_client, "public-wiki").status_code == 403


def test_folder_editor_cannot_manage_permissions_or_structure(app_client):
    folder = _setup_rd_folder(app_client)
    _as_user(app_client, "化學課", RD_PATH)

    assert app_client.client.put(
        f"/v1/admin/folders/{folder}/permissions", json={"visibility_scope": "company"},
    ).status_code == 401
    assert app_client.client.put(f"/v1/admin/folders/{folder}/edit-departments", json={"departments": ["x"]}).status_code == 401
    assert app_client.client.post(f"/v1/admin/folders/{folder}/edit-grants", json={"subject_id": "x"}).status_code == 401
    assert app_client.client.patch(f"/v1/admin/folders/{folder}", json={"name": "改名"}).status_code == 401
    assert app_client.client.delete(f"/v1/admin/folders/{folder}").status_code == 401
    assert app_client.client.put(
        "/v1/admin/collections/rag-system/rd-wiki/permissions", json={"visibility_scope": "company"},
    ).status_code == 401
    assert app_client.client.put(
        "/v1/admin/collections/rag-system/rd-wiki/folder", json={"folder_id": None},
    ).status_code == 401
    assert app_client.client.get(f"/v1/admin/folders/{folder}/permissions").status_code == 401


def test_folder_editor_can_create_collection_inheriting_the_folders_visibility(app_client):
    folder = _setup_rd_folder(app_client)
    _as_user(app_client, "化學課", RD_PATH)

    r = app_client.client.post("/v1/admin/collections", json={"collection_key": "new-by-editor", "folder_id": folder})
    assert r.status_code == 200, r.text
    assert _add_doc(app_client, "new-by-editor").status_code == 200

    # 沿用資料夾的可見範圍：別的部門看不到
    _as_user(app_client, "生產課", ["生產課"])
    keys = {c["collection_key"] for c in app_client.client.get("/v1/admin/collections").json()["collections"]}
    assert "new-by-editor" not in keys

    # 頂層／別的資料夾不行
    _as_user(app_client, "化學課", RD_PATH)
    assert app_client.client.post("/v1/admin/collections", json={"collection_key": "loose"}).status_code == 401
    _as_admin(app_client)
    other = _folder(app_client, "別人的資料夾")
    _as_user(app_client, "化學課", RD_PATH)
    denied = app_client.client.post("/v1/admin/collections", json={"collection_key": "x", "folder_id": other})
    assert denied.status_code == 403


def test_folder_editor_can_create_subfolders_only_inside_own_subtree(app_client):
    folder = _setup_rd_folder(app_client)
    _as_admin(app_client)
    other = _folder(app_client, "別人的資料夾")

    _as_user(app_client, "化學課", RD_PATH)
    ok = app_client.client.post(
        "/v1/admin/folders", json={"name": "新子資料夾", "parent_id": folder, "owner_department": "偽造部門"},
    )
    assert ok.status_code == 200, ok.text
    assert app_client.client.post("/v1/admin/folders", json={"name": "頂層"}).status_code == 401
    assert app_client.client.post("/v1/admin/folders", json={"name": "x", "parent_id": other}).status_code == 403

    _as_admin(app_client)
    folders = {f["id"]: f for f in app_client.client.get("/v1/admin/folders").json()["folders"]}
    assert folders[ok.json()["id"]]["owner_department"] is None  # 非管理者不能掛負責部門


def test_collection_and_folder_listings_expose_can_edit(app_client):
    folder = _setup_rd_folder(app_client)
    _as_admin(app_client)
    empty = _folder(app_client, "空的維護資料夾", folder)

    _as_user(app_client, "化學課", RD_PATH)
    collections = {c["collection_key"]: c for c in app_client.client.get("/v1/admin/collections").json()["collections"]}
    assert collections["rd-wiki"]["can_edit"] is True and collections["rd-wiki"]["edit_via_folder"] is True

    folders = {f["id"]: f for f in app_client.client.get("/v1/admin/folders").json()["folders"]}
    assert folders[folder]["can_edit"] is True
    assert folders[empty]["can_edit"] is True  # 空的資料夾也要看得到，才能在裡面建立知識庫

    _as_user(app_client, "業務部", ["業務部"])
    assert empty not in {f["id"] for f in app_client.client.get("/v1/admin/folders").json()["folders"]}


def test_folder_permissions_report_edit_grants_and_replace_keeps_user_grants(app_client, monkeypatch):
    monkeypatch.setattr(
        iam_directory_client, "find_user",
        lambda subject_id: {"sub": subject_id, "preferred_username": "wang", "department": "業務部"},
    )
    _as_admin(app_client)
    folder = _folder(app_client, "資料夾")
    _edit_departments(app_client, folder, ["研發部", "生產部"])
    app_client.client.post(f"/v1/admin/folders/{folder}/edit-grants", json={"subject_id": "wang-sub"})

    data = app_client.client.get(f"/v1/admin/folders/{folder}/permissions").json()
    assert data["edit_departments"] == ["生產部", "研發部"]
    assert data["edit_grants"] == [{"subject_id": "wang-sub", "username": "wang"}]

    _edit_departments(app_client, folder, ["業務部"])  # 整批覆蓋部門，個人授權不動
    data = app_client.client.get(f"/v1/admin/folders/{folder}/permissions").json()
    assert data["edit_departments"] == ["業務部"]
    assert [g["subject_id"] for g in data["edit_grants"]] == ["wang-sub"]


def test_from_departments_can_grant_edit_to_each_department(app_client, monkeypatch):
    monkeypatch.setattr(iam_directory_client, "list_departments", lambda: [
        {"name": "研發部", "parent": None, "depth": 0, "path": ["研發部"]},
        {"name": "化學課", "parent": "研發部", "depth": 1, "path": ["研發部", "化學課"]},
    ])
    _as_admin(app_client)
    r = app_client.client.post("/v1/admin/folders/from-departments", json={"grant_edit": True})
    assert r.status_code == 200, r.text

    folders = {tuple(f["path"]): f for f in app_client.client.get("/v1/admin/folders").json()["folders"]}
    rd = folders[("各部門知識庫", "研發部")]["id"]

    _as_user(app_client, "化學課", RD_PATH)
    created = app_client.client.post("/v1/admin/collections", json={"collection_key": "chem-notes", "folder_id": rd})
    assert created.status_code == 200, created.text
    assert _add_doc(app_client, "chem-notes").status_code == 200

    # 預設（不帶 grant_edit）不授予任何維護權
    _as_admin(app_client)
    monkeypatch.setattr(iam_directory_client, "list_departments", lambda: [
        {"name": "生產部", "parent": None, "depth": 0, "path": ["生產部"]},
    ])
    app_client.client.post("/v1/admin/folders/from-departments", json={})
    folders = {tuple(f["path"]): f for f in app_client.client.get("/v1/admin/folders").json()["folders"]}
    prod = folders[("各部門知識庫", "生產部")]["id"]
    _as_user(app_client, "生產部", ["生產部"])
    denied = app_client.client.post("/v1/admin/collections", json={"collection_key": "prod-notes", "folder_id": prod})
    assert denied.status_code == 403
