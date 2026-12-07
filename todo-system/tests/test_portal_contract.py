"""用「真正的」需求提報系統程式（internal-request-portal/app.py，真的 SQLite、真的 HTTP）跑一次同步，
確認兩邊的資料格式對得上：假伺服器（conftest）如果跟真實格式脫節，這裡會直接失敗。"""

import sys
import threading
from datetime import datetime
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import pytest

from backend.config import config
from backend.request_sync import runner
from tests.conftest import ROOT, SYNC_KEY

PORTAL_DIR = ROOT / "internal-request-portal"

USER = {"username": "E0001", "name": "王小明", "department": "業務部", "roles": ["request:user"]}
ADMIN = {"username": "A0001", "name": "管理員", "department": "管理部", "roles": ["request:admin"]}


@pytest.fixture
def portal(tmp_path, monkeypatch):
    if not PORTAL_DIR.exists():
        pytest.skip("找不到 internal-request-portal")
    sys.path.insert(0, str(PORTAL_DIR))
    try:
        import app as portal_app
        import notification_client
        import requester_names
    finally:
        sys.path.remove(str(PORTAL_DIR))
    monkeypatch.setattr(portal_app, "DB_PATH", tmp_path / "requests.db")
    monkeypatch.setattr(portal_app, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(portal_app, "TODO_SYNC_KEY", SYNC_KEY)
    monkeypatch.setattr(notification_client, "ENABLED", False)
    monkeypatch.setattr(requester_names, "legal_names", lambda: {"E0001": "王小明（本名）"})
    portal_app.init_db()
    server = ThreadingHTTPServer(("127.0.0.1", 0), portal_app.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(config, "request_sync_url", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.setattr(config, "request_sync_key", SYNC_KEY)
    monkeypatch.setattr(config, "request_sync_enabled", True)
    yield portal_app
    server.shutdown()
    server.server_close()


def idea(title="出貨提醒"):
    return {
        "title": title, "requester": "王小明", "department": "業務部", "branch": "idea", "users": "業務、生管",
        "current_process": "每天匯出 ERP 訂單", "problem_categories": "容易忘記", "problem_detail": "容易忘記追蹤",
        "frequency": "每天", "expected_output": "到期前自動提醒", "actual_case": "A123 訂單曾延誤", "input_sources": "ERP、Excel", "priority": "高",
    }


def test_real_portal_request_becomes_a_card_with_everything_the_admin_asked_for(portal, boss, viewer):
    item = portal.create_submission(idea(), [{"filename": "流程圖.pdf", "content_type": "application/pdf", "content": b"%PDF-1.4 contract"}], USER)
    portal.update_submission(item["id"], {"status": "評估中"}, ADMIN)
    assert runner.run_once()["created"] == 0, "還在評估中，不會長出卡片"

    portal.update_submission(item["id"], {"status": "待排程"}, ADMIN)
    assert runner.run_once() == {"ok": True, "created": 1, "updated": 0, "cleared": 0}, "標成待排程就自動長出卡片"
    pending = next(c for l in boss.get("/api/board").json()["lists"] if l["systemKey"] == "request-portal" for c in l["cards"])
    assert pending["source"]["status"] == "待排程"

    portal.update_submission(item["id"], {"status": "已列入排程", "supplement_note": "請再提供訂單範例"}, ADMIN)
    portal.add_reply(item["id"], {"body": "範例如附"}, [{"filename": "orders.xlsx", "content_type": "application/octet-stream", "content": b"xlsx-contract"}], USER)
    assert runner.run_once() == {"ok": True, "created": 0, "updated": 1, "cleared": 0}, "待排程→已列入排程只更新同一張卡片"

    board = boss.get("/api/board").json()
    summary = next(c for l in board["lists"] if l["systemKey"] == "request-portal" for c in l["cards"])
    card = boss.get(f"/api/cards/{summary['id']}").json()
    data = card["source"]["data"]
    assert card["id"] == pending["id"]
    assert card["title"] == "出貨提醒" and card["source"]["ref"] == f"REQ-{datetime.now().year}-0001"
    assert (data["requester"], data["department"], data["priority"], data["status"], data["ownerUnit"]) == ("王小明（本名）", "業務部", "高", "已列入排程", "")
    assert data["scheduledAt"], "要有被列入排程的時間"
    by_label = {f["label"]: f["value"] for f in data["fields"]}
    assert by_label["遇到的問題"] == "容易忘記" and by_label["預期成果與交付內容"] == "到期前自動提醒" and by_label["實際案例"] == "A123 訂單曾延誤"
    assert [(m["role"], m["author"], m["body"]) for m in data["messages"]] == [("admin", "管理部", "請再提供訂單範例"), ("user", "王小明", "範例如附")]
    assert all(m["createdAt"] for m in data["messages"])
    assert [a["name"] for a in data["attachments"]] == ["流程圖.pdf"]
    assert [a["name"] for a in data["messages"][1]["attachments"]] == ["orders.xlsx"]

    # 附件經由看板下載，內容跟提報人上傳的一模一樣
    assert boss.get(f"/api/cards/{card['id']}/source-attachments/{data['attachments'][0]['id']}").content == b"%PDF-1.4 contract"
    reply_attachment = data["messages"][1]["attachments"][0]["id"]
    assert boss.get(f"/api/cards/{card['id']}/source-attachments/{reply_attachment}").content == b"xlsx-contract"

    # 一般使用者只看得到狀態
    assert "data" not in viewer.get(f"/api/cards/{card['id']}").json()["source"]

    # 之後的往來回覆會自動補進同一張卡片，並留下紀錄
    portal.update_submission(item["id"], {"status": "已列入排程", "supplement_note": "已排在十一月第二週"}, ADMIN)
    assert runner.run_once()["updated"] == 1
    after = boss.get(f"/api/cards/{card['id']}").json()
    assert len(after["source"]["data"]["messages"]) == 3
    assert after["activities"][0]["message"] == "系統自動更新需求資訊：新增 1 則往來回覆"

    # 改成暫緩：卡片留著，只更新狀態
    portal.update_submission(item["id"], {"status": "暫緩 / 不執行"}, ADMIN)
    assert runner.run_once()["updated"] == 1
    assert boss.get(f"/api/cards/{card['id']}").json()["source"]["status"] == "暫緩 / 不執行"


def test_real_portal_without_key_refuses_and_board_reports_it(portal, boss, monkeypatch):
    monkeypatch.setattr(portal, "TODO_SYNC_KEY", "")
    result = runner.run_once()
    assert result["ok"] is False and "沒有開放內部 API" in result["error"]
    monkeypatch.setattr(portal, "TODO_SYNC_KEY", "another-key")
    assert "不一致" in runner.run_once()["error"]
