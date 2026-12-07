"""知識樹（資料夾）：建立／改名／移動／刪除的規則、可見範圍往下繼承、
rag:user 只看得到含有可見知識庫的資料夾、meeting 鏡像自動歸類、依組織
架構建立部門資料夾（冪等）。全部走真正的路由與 SQL。"""

import time

import backend.iam_directory_client as iam_directory_client
import backend.session_auth as session_auth
from helpers import build_snapshot_payload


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


def _as_user(app_client, department, path=None):
    app_client.client.cookies.set(
        session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"], department=department, department_path=path),
    )


def _folder(app_client, name, parent_id=None, **extra):
    r = app_client.client.post("/v1/admin/folders", json={"name": name, "parent_id": parent_id, **extra})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _collection(app_client, key, folder_id=None):
    body = {"collection_key": key}
    if folder_id:
        body["folder_id"] = folder_id
    r = app_client.client.post("/v1/admin/collections", json=body)
    assert r.status_code == 200, r.text


def _set_folder_scope(app_client, folder_id, scope, departments=()):
    r = app_client.client.put(
        f"/v1/admin/folders/{folder_id}/permissions",
        json={"visibility_scope": scope, "departments": list(departments)},
    )
    assert r.status_code == 200, r.text


def _visible(app_client):
    return {c["collection_key"] for c in app_client.client.get("/v1/admin/collections").json()["collections"]}


def test_folder_management_requires_admin(app_client):
    _as_user(app_client, "業務部")
    assert app_client.client.post("/v1/admin/folders", json={"name": "x"}).status_code == 401
    assert app_client.client.patch("/v1/admin/folders/abc", json={"name": "y"}).status_code == 401
    assert app_client.client.delete("/v1/admin/folders/abc").status_code == 401
    assert app_client.client.put("/v1/admin/folders/abc/permissions", json={"visibility_scope": "company"}).status_code == 401


def test_folder_crud_rules(app_client):
    _as_admin(app_client)
    root = _folder(app_client, "公司")
    child = _folder(app_client, "研發部", root)

    # 同一層不可重名；不同層可以
    dup = app_client.client.post("/v1/admin/folders", json={"name": "研發部", "parent_id": root})
    assert dup.status_code == 400 and "已經有名為" in dup.json()["detail"]
    other_root = _folder(app_client, "分公司")
    _folder(app_client, "研發部", other_root)

    # 不能移到自己的下層
    cyclic = app_client.client.patch(f"/v1/admin/folders/{root}", json={"parent_id": child})
    assert cyclic.status_code == 400 and "自己的下層" in cyclic.json()["detail"]

    # 改名、移動
    assert app_client.client.patch(f"/v1/admin/folders/{child}", json={"name": "研究發展部"}).status_code == 200
    assert app_client.client.patch(f"/v1/admin/folders/{child}", json={"parent_id": other_root}).status_code == 200
    folders = {f["id"]: f for f in app_client.client.get("/v1/admin/folders").json()["folders"]}
    assert folders[child]["path"] == ["分公司", "研究發展部"]

    # 移動的目的地同一層已有同名資料夾 → 拒絕
    clash = _folder(app_client, "研究發展部", root)
    refused = app_client.client.patch(f"/v1/admin/folders/{clash}", json={"parent_id": other_root})
    assert refused.status_code == 400 and "已經有名為" in refused.json()["detail"]


def test_delete_requires_empty_folder(app_client):
    _as_admin(app_client)
    parent = _folder(app_client, "部門")
    child = _folder(app_client, "文件", parent)
    r = app_client.client.delete(f"/v1/admin/folders/{parent}")
    assert r.status_code == 400 and "底下還有" in r.json()["detail"]

    _collection(app_client, "faq", child)
    r = app_client.client.delete(f"/v1/admin/folders/{child}")
    assert r.status_code == 400 and "知識庫" in r.json()["detail"]

    assert app_client.client.put(
        "/v1/admin/collections/rag-system/faq/folder", json={"folder_id": None},
    ).status_code == 200
    assert app_client.client.delete(f"/v1/admin/folders/{child}").status_code == 200
    assert app_client.client.delete(f"/v1/admin/folders/{parent}").status_code == 200


def test_new_collection_in_restricted_folder_inherits_and_hides_from_others(app_client):
    _as_admin(app_client)
    rd = _folder(app_client, "研發部資料夾")
    _set_folder_scope(app_client, rd, "restricted", ["研發部"])
    _collection(app_client, "rd-manual", rd)

    # 預設 inherit，管理頁列出的是「實際生效」的範圍與來源
    listing = {c["collection_key"]: c for c in app_client.client.get("/v1/admin/collections").json()["collections"]}
    row = listing["rd-manual"]
    assert row["configured_scope"] == "inherit"
    assert row["visibility_scope"] == "restricted"
    assert row["inherited_from"] == "研發部資料夾"
    assert row["folder_path"] == ["研發部資料夾"]
    assert row["department_grant_count"] == 1

    _as_user(app_client, "化學課", ["研發部", "化學課"])
    assert "rd-manual" in _visible(app_client)
    assert app_client.client.get("/v1/admin/collections/rag-system/rd-manual/documents").status_code == 200

    _as_user(app_client, "生產課", ["生產課"])
    assert "rd-manual" not in _visible(app_client)
    assert app_client.client.get("/v1/admin/collections/rag-system/rd-manual/documents").status_code == 404


def test_inherit_resolves_to_nearest_non_inherit_ancestor(app_client):
    _as_admin(app_client)
    top = _folder(app_client, "最上層")
    _set_folder_scope(app_client, top, "restricted", ["總經理室"])
    middle = _folder(app_client, "中間層", top)          # 預設 inherit → 沿用「最上層」
    leaf = _folder(app_client, "最底層", middle)
    _collection(app_client, "deep-doc", leaf)

    _as_user(app_client, "總經理室", ["總經理室"])
    assert "deep-doc" in _visible(app_client)
    _as_user(app_client, "業務部", ["業務部"])
    assert "deep-doc" not in _visible(app_client)

    # 中間層改成全公司 → 最底層的知識庫跟著變成全公司可見
    _as_admin(app_client)
    _set_folder_scope(app_client, middle, "company")
    _as_user(app_client, "業務部", ["業務部"])
    assert "deep-doc" in _visible(app_client)


def test_unfiled_inherit_collection_and_root_inherit_resolve_to_company(app_client):
    _as_admin(app_client)
    _collection(app_client, "loose")
    app_client.client.put("/v1/admin/collections/rag-system/loose/permissions", json={"visibility_scope": "inherit"})
    _as_user(app_client, "任何部門", ["任何部門"])
    assert "loose" in _visible(app_client)  # 沒有任何上層可繼承 → 全公司


def test_collection_own_setting_overrides_folder(app_client):
    _as_admin(app_client)
    folder = _folder(app_client, "機密資料夾")
    _set_folder_scope(app_client, folder, "restricted", ["總經理室"])
    _collection(app_client, "open-doc", folder)
    app_client.client.put("/v1/admin/collections/rag-system/open-doc/permissions", json={"visibility_scope": "company"})

    _as_user(app_client, "業務部", ["業務部"])
    assert "open-doc" in _visible(app_client)  # 自己的設定優先於資料夾


def test_individual_deny_still_beats_inherited_department_match(app_client, monkeypatch):
    monkeypatch.setattr(
        iam_directory_client, "find_user",
        lambda subject_id: {"sub": subject_id, "preferred_username": "user1", "department": "化學課", "department_path": ["研發部", "化學課"]},
    )
    _as_admin(app_client)
    folder = _folder(app_client, "研發")
    _set_folder_scope(app_client, folder, "restricted", ["研發部"])
    _collection(app_client, "rd-secret", folder)
    r = app_client.client.post(
        "/v1/admin/collections/rag-system/rd-secret/view-grants",
        json={"subject_id": "user1-sub", "grant_type": "deny"},
    )
    assert r.status_code == 200

    _as_user(app_client, "化學課", ["研發部", "化學課"])
    assert "rd-secret" not in _visible(app_client)


def test_rag_user_only_sees_folders_that_lead_to_visible_collections(app_client):
    _as_admin(app_client)
    company = _folder(app_client, "公司")
    open_folder = _folder(app_client, "公開", company)
    secret_folder = _folder(app_client, "機密", company)
    _set_folder_scope(app_client, secret_folder, "restricted", ["總經理室"])
    _collection(app_client, "handbook", open_folder)
    _collection(app_client, "board-minutes", secret_folder)

    _as_user(app_client, "業務部", ["業務部"])
    names = {f["name"] for f in app_client.client.get("/v1/admin/folders").json()["folders"]}
    assert names == {"公司", "公開"}          # 機密資料夾連名稱都不會出現
    assert "visibility_scope" not in app_client.client.get("/v1/admin/folders").json()["folders"][0]

    _as_admin(app_client)
    admin_names = {f["name"] for f in app_client.client.get("/v1/admin/folders").json()["folders"]}
    assert {"公司", "公開", "機密"} <= admin_names


def test_mirrored_meeting_workspace_is_filed_under_meeting_folder_without_changing_visibility(app_client):
    headers = {"X-System-Key": app_client.system_key_header("meeting-system")}
    payload = build_snapshot_payload({"term-a": "詞條"})
    assert app_client.client.put("/v1/collections/ws-1/snapshots/1", json=payload, headers=headers).status_code == 200

    _as_user(app_client, "任何部門", ["任何部門"])
    listing = {c["collection_key"]: c for c in app_client.client.get("/v1/admin/collections").json()["collections"]}
    row = listing["ws-1"]
    assert row["folder_path"] == ["會議知識"]
    assert row["configured_scope"] == "company" and row["visibility_scope"] == "company"


def test_create_folders_from_departments_is_idempotent_and_mirrors_the_org_tree(app_client, monkeypatch):
    tree = [
        {"name": "研發部", "parent": None, "depth": 0, "path": ["研發部"]},
        {"name": "化學課", "parent": "研發部", "depth": 1, "path": ["研發部", "化學課"]},
        {"name": "生產部", "parent": None, "depth": 0, "path": ["生產部"]},
    ]
    monkeypatch.setattr(iam_directory_client, "list_departments", lambda: tree)
    _as_admin(app_client)

    first = app_client.client.post("/v1/admin/folders/from-departments", json={})
    assert first.status_code == 200, first.text
    assert first.json()["created"] == 3 and first.json()["skipped"] == 0

    folders = {tuple(f["path"]): f for f in app_client.client.get("/v1/admin/folders").json()["folders"]}
    assert ("各部門知識庫", "研發部", "化學課") in folders
    assert folders[("各部門知識庫", "研發部")]["owner_department"] == "研發部"
    assert folders[("各部門知識庫", "研發部")]["visibility_scope"] == "restricted"

    # 授權給「研發部」→ 化學課成員看得到研發部資料夾下的知識庫，生產部看不到
    rd_folder = folders[("各部門知識庫", "研發部")]["id"]
    _collection(app_client, "rd-wiki", rd_folder)
    _as_user(app_client, "化學課", ["研發部", "化學課"])
    assert "rd-wiki" in _visible(app_client)
    _as_user(app_client, "生產部", ["生產部"])
    assert "rd-wiki" not in _visible(app_client)

    # 再執行一次：全部略過，不覆蓋管理者之後改過的設定
    _as_admin(app_client)
    _set_folder_scope(app_client, rd_folder, "company")
    second = app_client.client.post("/v1/admin/folders/from-departments", json={})
    assert second.json()["created"] == 0 and second.json()["skipped"] == 3
    again = {tuple(f["path"]): f for f in app_client.client.get("/v1/admin/folders").json()["folders"]}
    assert again[("各部門知識庫", "研發部")]["visibility_scope"] == "company"


def test_create_folders_from_departments_reports_iam_failure(app_client, monkeypatch):
    def _down():
        raise iam_directory_client.IamDirectoryError("HTTP 404")

    monkeypatch.setattr(iam_directory_client, "list_departments", _down)
    _as_admin(app_client)
    r = app_client.client.post("/v1/admin/folders/from-departments", json={})
    assert r.status_code == 502
