"""給下游系統挑選用的「系統與角色清單」（工具間助理按鈕目錄 V4-S3）。不連資料庫：驗證那一步換成假的。"""

import sys
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

SYSTEM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SYSTEM_DIR))

from iam import system_directory  # noqa: E402
from iam.config import DOWNSTREAM_SYSTEM_LABELS  # noqa: E402
from routes import client_directory  # noqa: E402


def test_every_registered_downstream_system_is_listed_with_its_portal_name():
    systems = system_directory.system_directory()
    assert [item["client_id"] for item in systems] == list(DOWNSTREAM_SYSTEM_LABELS)
    assert {item["client_id"]: item["name"] for item in systems} == DOWNSTREAM_SYSTEM_LABELS, "名稱跟 /portal 同一份來源"


def test_a_new_downstream_system_must_also_get_a_public_entry():
    """新增系統時只改了 DOWNSTREAM_SYSTEM_LABELS、忘了在這裡登記公開入口，按鈕目錄就挑不到它的網址：這個測試會失敗提醒。"""
    assert set(system_directory.ENTRIES) == set(DOWNSTREAM_SYSTEM_LABELS)


def test_entries_use_the_same_login_paths_as_the_portal_open_buttons():
    by_id = {item["client_id"]: item for item in system_directory.system_directory()}
    assert by_id["meeting-system"]["path"] == "/login"
    assert by_id["pii-system"]["path"] == "/api/auth/sso/start"
    assert by_id["crm"]["path"] == "/api/v1/auth/sso/start"
    assert by_id["internal-request-portal"]["path"] == "/login"
    for item in by_id.values():
        assert item["path"].startswith("/") and item["port"].isdigit(), item["client_id"]


def test_roles_come_from_the_permission_cards_and_never_include_the_empty_default_role():
    by_id = {item["client_id"]: item for item in system_directory.system_directory()}
    request_roles = {role["role"]: role["label"] for role in by_id["internal-request-portal"]["roles"]}
    assert request_roles == {"request:user": "使用者", "request:admin": "管理者"}
    assert all(role["role"] and role["label"] and role["description"] for item in by_id.values() for role in item["roles"])
    assert any(item["roles"] for item in by_id.values())


def test_nothing_secret_or_personal_is_in_the_list():
    for item in system_directory.system_directory():
        assert set(item) == {"client_id", "name", "port", "path", "roles"}
        assert all(set(role) == {"role", "label", "description"} for role in item["roles"])
        assert "http" not in str(item) and "secret" not in str(item).lower()


def test_one_broken_role_lookup_does_not_remove_the_whole_list(monkeypatch):
    real = system_directory.permission_role_choices

    def broken(client_id):
        if client_id == "todo":
            raise RuntimeError("boom")
        return real(client_id)

    monkeypatch.setattr(system_directory, "permission_role_choices", broken)
    by_id = {item["client_id"]: item for item in system_directory.system_directory()}
    assert by_id["todo"]["roles"] == [] and by_id["meeting-system"]["roles"], "壞掉的那個系統角色空著，其他照常"


@pytest.fixture
def client(monkeypatch):
    seen = []

    def fake_authenticate(client_id, client_secret):
        seen.append((client_id, client_secret))
        if client_secret != "good-secret":
            raise HTTPException(status_code=401, detail="Invalid client credentials")
        return {"client_id": client_id}

    monkeypatch.setattr(client_directory, "authenticate_api_client", fake_authenticate)
    app = FastAPI()
    app.include_router(client_directory.router)
    holder = TestClient(app)
    holder.seen = seen
    return holder


def test_the_route_needs_valid_client_credentials(client):
    ok = client.post("/api/system-directory", data={"client_id": "assistant", "client_secret": "good-secret"})
    assert ok.status_code == 200 and [s["client_id"] for s in ok.json()["systems"]] == list(DOWNSTREAM_SYSTEM_LABELS)
    assert client.post("/api/system-directory", data={"client_id": "assistant", "client_secret": "wrong"}).status_code == 401
    assert client.post("/api/system-directory", data={}).status_code == 401
    assert client.seen[0] == ("assistant", "good-secret")
