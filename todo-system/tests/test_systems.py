"""系統板：各系統現在做到哪。

用真的 API、真的資料庫（真的 migration 與最小權限帳號）、真的 git（臨時 repo），中央 IAM 用 conftest 的假 IAM（真的走 HTTP）。
重點：系統清單從中央 IAM 長出來（含中央 IAM 自己、封存而不刪除、取不到時不誤判）；進度現讀自 Git 提交紀錄、TODO 的卡片與留言、
HANDOFF.md、知識庫（每個來源取不到只是那一塊說「取不到」）；狀態規則固定；唯一人填的是別名；整組只有管理部。
"""

import psycopg2.errors
import pytest

from backend import database, system_registry
from tests.conftest import TEST_SCHEMA, make_client, new_card

HANDOFF = """## 3. 目前進度

### meeting-system
| 項目 | 狀態 |
| --- | --- |
| 淺色主題 | 已推送；待重建 |
| 附件辨識 | 已完成 |

### rag-system
| 項目 | 狀態 |
| --- | --- |
| 長文件切塊 | 已完成 |
"""


def open_board(client, archived=False):
    response = client.get(f"/api/systems{'?archived=true' if archived else ''}")
    assert response.status_code == 200, response.text
    return response.json()


def by_id(payload):
    return {item["clientId"]: item for item in payload["systems"]}


def events(admin_db, system="todo"):
    cur = admin_db.cursor()
    cur.execute(
        f"SELECT e.action, e.field_key, e.summary, e.before, e.after, e.actor FROM {TEST_SCHEMA}.system_events e "
        f"JOIN {TEST_SCHEMA}.systems s ON s.id = e.system_id WHERE s.client_id = %s ORDER BY e.id", (system,))
    return cur.fetchall()


def add_status_entry(admin_db, subject, title, body):
    admin_db.cursor().execute(f"INSERT INTO {TEST_SCHEMA}.knowledge_entries (kind, subject, title, body) VALUES ('status', %s, %s, %s)", (subject, title, body))


# ── 系統清單：從中央 IAM 長出來 ───────────────────────────────────────────

def test_board_lists_every_iam_system_once_including_central_iam(boss, fake_iam):
    payload = open_board(boss)
    systems = by_id(payload)
    assert set(systems) == {"central-iam", "todo", "meeting-system"}
    assert systems["central-iam"]["name"].startswith("中央 IAM")
    assert systems["todo"]["tags"] == ["全公司", "管理部"] and systems["todo"]["maintenance"] is False
    assert all(item["iamSeenAt"] and item["progress"]["state"] in ("open", "deploy", "clear") for item in payload["systems"])
    for removed in ("missing", "handover", "suggestions", "sections"):
        assert removed not in systems["todo"], "系統板只看進度，沒有交接資料"
    assert payload["sync"]["source"] == "中央 IAM 系統清單" and payload["sync"]["lastOkAt"] and payload["sync"]["lastError"] == "" and payload["sync"]["systemCount"] == 3


def test_sync_is_idempotent_and_registers_once(boss, fake_iam, admin_db):
    open_board(boss)
    boss.post("/api/systems/sync")
    boss.post("/api/systems/sync")
    assert [row[0] for row in events(admin_db, "todo")] == ["register"]
    cur = admin_db.cursor()
    cur.execute(f"SELECT count(*) FROM {TEST_SCHEMA}.systems")
    assert cur.fetchone()[0] == 3


def test_opening_the_page_does_not_hammer_iam_but_refresh_always_asks(boss, fake_iam):
    open_board(boss)
    open_board(boss)
    open_board(boss)
    assert fake_iam.systems_calls == 1, "冷卻時間內不重複問中央 IAM"
    assert boss.post("/api/systems/sync").status_code == 200
    assert fake_iam.systems_calls == 2


def test_new_system_gets_a_card_and_removed_system_is_archived_not_deleted(boss, fake_iam, admin_db):
    open_board(boss)
    assert boss.put("/api/systems/meeting-system/aliases", json={"aliases": ["開會神器"]}).status_code == 200
    fake_iam.systems.append({"client_id": "new-one", "name": "新系統", "registered_name": "New", "tags": [], "maintenance_mode": True})
    fake_iam.systems = [item for item in fake_iam.systems if item["client_id"] != "meeting-system"]
    systems = by_id(boss.post("/api/systems/sync").json())
    assert "new-one" in systems and systems["new-one"]["maintenance"] is True
    assert "meeting-system" not in systems, "封存的系統預設不在總覽"
    archived = by_id(open_board(boss, archived=True))["meeting-system"]
    assert archived["archived"] is True and archived["archivedAt"]
    detail = boss.get("/api/systems/meeting-system").json()
    assert detail["archived"] is True and detail["progress"]["aliases"]["custom"] == ["開會神器"], "資料與紀錄都還在"
    assert boss.put("/api/systems/meeting-system/aliases", json={"aliases": ["別的別名"]}).status_code == 409, "封存後不能再改"
    assert [row[0] for row in events(admin_db, "meeting-system")] == ["register", "edit", "archive"]
    fake_iam.systems.append({"client_id": "meeting-system", "name": "AI 會議整理系統", "registered_name": "Meeting", "tags": [], "maintenance_mode": False})
    boss.post("/api/systems/sync")
    assert "meeting-system" in by_id(open_board(boss)) and [row[0] for row in events(admin_db, "meeting-system")][-1] == "restore"


def test_iam_failure_keeps_last_list_and_says_so(boss, fake_iam):
    open_board(boss)
    fake_iam.systems_fail_status = 500
    payload = boss.post("/api/systems/sync").json()
    assert set(by_id(payload)) == {"central-iam", "todo", "meeting-system"}, "取不到時保留最後成功的清單，不能當成系統都不見了"
    assert "500" in payload["sync"]["lastError"] and payload["sync"]["lastOkAt"], "失敗原因與最後成功時間都要看得到"
    fake_iam.systems_fail_status = 404
    assert "central-iam" in boss.post("/api/systems/sync").json()["sync"]["lastError"]
    fake_iam.systems_fail_status = None
    assert boss.post("/api/systems/sync").json()["sync"]["lastError"] == ""


@pytest.mark.parametrize("payload", [
    {"systems": []},
    {"systems": [{"client_id": "todo", "name": "管理部 TODO", "tags": [], "maintenance_mode": False}]},  # 少了 central-iam：不完整
    {"systems": "oops"},
    {"nothing": True},
])
def test_incomplete_iam_answer_never_archives_anything(boss, fake_iam, payload):
    open_board(boss)
    fake_iam.systems_payload = payload
    result = boss.post("/api/systems/sync").json()
    assert all(not item["archived"] for item in result["systems"]) and len(result["systems"]) == 3
    assert result["sync"]["lastError"]


def test_iam_unreachable_on_first_open_shows_empty_board_with_reason(boss, fake_iam):
    fake_iam.systems_fail_status = 500
    payload = open_board(boss)
    assert payload["systems"] == [] and payload["sync"]["lastError"] and payload["sync"]["lastOkAt"] is None


# ── 權限 ─────────────────────────────────────────────────────────────────

def test_only_admins_can_see_the_board(viewer, anonymous, boss, fake_iam):
    assert anonymous.get("/api/systems").status_code == 401
    assert viewer.get("/api/systems").status_code == 403
    assert viewer.get("/api/systems/todo").status_code == 403
    assert viewer.get("/api/systems/todo/history").status_code == 403
    assert viewer.put("/api/systems/todo/aliases", json={"aliases": ["好別名"]}).status_code == 403
    assert viewer.post("/api/systems/sync").status_code == 403
    redirect = anonymous.get("/systems", follow_redirects=False)
    assert redirect.status_code == 303 and redirect.headers["location"] == "/login?next=%2Fsystems"
    denied = viewer.get("/systems")
    assert denied.status_code == 403 and "TODO:admin" in denied.text
    assert boss.get("/systems").status_code == 200 and make_client("nobody", []).get("/systems").status_code == 403


def test_unknown_system_is_404(boss, fake_iam):
    open_board(boss)
    assert boss.get("/api/systems/nope").status_code == 404
    assert boss.get("/api/systems/bad%20id").status_code == 404
    assert boss.get("/api/systems/nope/history").status_code == 404
    assert boss.put("/api/systems/nope/aliases", json={"aliases": []}).status_code == 404


# ── 進度：四個來源 ───────────────────────────────────────────────────────

def test_progress_is_gathered_from_git_todo_handoff_and_knowledge(boss, staff, fake_iam, git_repo, admin_db):
    git_repo.commit({"docs/HANDOFF.md": HANDOFF, "meeting-system/a.py": "1", "rag-system/a.py": "1"}, "feat: 一開始", days_ago=50)
    git_repo.commit({"meeting-system/a.py": "2"}, "feat(meeting): 錄音檔辨識", days_ago=3)
    git_repo.commit({"meeting-system/a.py": "3"}, "fix(meeting): 修正逐字稿", days_ago=1)
    card = new_card(boss, "會議系統：錄音檔辨識")
    assert boss.put(f"/api/cards/{card['id']}/members", json={"usernames": ["boss"]}).status_code == 200
    assert boss.post(f"/api/cards/{card['id']}/comments", json={"body": "辨識流程已經跑通，等部署"}).status_code == 201
    finished = new_card(boss, "AI 會議整理系統：附件")
    assert boss.patch(f"/api/cards/{finished['id']}", json={"done": True}).status_code == 200
    new_card(boss, "和系統無關的雜事")
    add_status_entry(admin_db, "AI 會議整理系統", "會議系統目前的狀態", "錄音辨識與逐字稿修正已上線，等待部署。")

    systems = by_id(open_board(boss))
    brief = systems["meeting-system"]["progress"]
    assert brief["state"] == "open", "有進行中的卡片"
    assert [(item["kind"], item["title"]) for item in brief["remaining"]] == [("card", "會議系統：錄音檔辨識"), ("deploy", "淺色主題")], "還剩什麼：卡片在前、HANDOFF 標示待部署的項目在後"
    assert brief["remaining"][0]["dueDate"] is None and isinstance(brief["remaining"][0]["id"], int) and "id" not in brief["remaining"][1]
    assert brief["openCount"] == 1 and brief["doneCount"] == 1 and brief["commits14"] == 2 and brief["pendingDeploy"] == 1 and brief["hasStatus"] is True
    assert brief["members"] == [{"username": "boss", "name": "管理部主管"}]
    assert brief["lastUpdate"]["source"] in ("Git", "TODO") and brief["lastUpdate"]["at"]
    assert systems["todo"]["progress"]["state"] == "clear" and systems["todo"]["progress"]["openCount"] == 0 and systems["todo"]["progress"]["remaining"] == []

    detail = boss.get("/api/systems/meeting-system").json()
    progress = detail["progress"]
    assert [item["subject"] for item in progress["git"]["commits"]] == ["fix(meeting): 修正逐字稿", "feat(meeting): 錄音檔辨識", "feat: 一開始"]
    assert progress["git"]["recent14"] == 2 and progress["git"]["recent30"] == 2 and progress["git"]["directory"] == "meeting-system"
    [open_card] = progress["todo"]["open"]
    assert open_card["title"] == "會議系統：錄音檔辨識" and open_card["listTitle"] == "開發" and open_card["evidence"] == "標題含「會議系統」"
    assert open_card["lastComment"]["body"] == "辨識流程已經跑通，等部署" and open_card["members"] == ["boss"]
    assert [item["title"] for item in progress["todo"]["done"]] == ["AI 會議整理系統：附件"]
    assert [item["title"] for item in progress["handoff"]["items"]] == ["淺色主題", "附件辨識"] and progress["handoff"]["pendingCount"] == 1
    assert [item["pending"] for item in progress["handoff"]["items"]] == [True, False]
    assert progress["status"][0]["body"] == "錄音辨識與逐字稿修正已上線，等待部署。" and progress["status"][0]["evidence"] == "名稱含「AI 會議整理系統」"
    assert detail["people"] == {"boss": "管理部主管"}
    sources = detail["sources"]
    assert sources["git"]["available"] is True and sources["git"]["head"]["subject"] == "fix(meeting): 修正逐字稿" and sources["handoff"]["commit"] == sources["git"]["head"]["short"]


def test_state_is_what_is_left_open_cards_then_pending_deploy_else_clear(boss, fake_iam, git_repo):
    git_repo.commit({"docs/HANDOFF.md": HANDOFF, "central-iam/a.py": "1", "todo-system/a.py": "1"}, "feat: 舊的", days_ago=60)
    git_repo.commit({"todo-system/a.py": "2"}, "fix(todo): 剛改", days_ago=2)
    new_card(boss, "中央 IAM：改密碼規則")
    systems = by_id(open_board(boss))
    assert systems["todo"]["progress"]["state"] == "clear", "最近有提交不算還剩什麼：沒有卡片、沒有待部署就是「目前沒有待辦」"
    assert systems["central-iam"]["progress"]["state"] == "open", "有進行中的對應卡片"
    meeting = systems["meeting-system"]["progress"]
    assert meeting["state"] == "deploy" and meeting["pendingDeploy"] == 1 and meeting["openCount"] == 0, "沒有卡片、但 HANDOFF 標示待重建的項目＝只剩待部署"
    assert [item["kind"] for item in meeting["remaining"]] == ["deploy"]


def test_detail_carries_the_plan_and_setup_but_the_overview_does_not(boss, fake_iam, git_repo, monkeypatch):
    from backend.config import config
    monkeypatch.setattr(config, "vm_root", "/srv/platform")
    git_repo.commit({
        "compose.yaml": "services:\n  meeting-system:\n    ports:\n      - \"127.0.0.1:8001:8001\"\n",
        "meeting-system/requirements.txt": "fastapi\n", "meeting-system/Dockerfile": "FROM python:3.11-slim\n",
        "會議附件輔助辨識企劃書.md": "# 會議筆記輔助分析企劃書\n\n## 九、開發階段\n\n### 第一階段：基本功能（已實作）\n### 第二階段：交叉比對\n",
        "docs/HANDOFF.md": HANDOFF,
    }, "feat: 設置與企劃書", days_ago=1)
    overview = by_id(open_board(boss))["meeting-system"]
    assert "plan" not in overview and "setup" not in overview and "plan" not in overview["progress"], "總覽很輕，企劃書與設置只在點開視窗時讀"
    detail = boss.get("/api/systems/meeting-system").json()
    assert [(item["title"], item["status"]) for item in detail["plan"]["documents"][0]["phases"]] == [("第一階段：基本功能", "done"), ("第二階段：交叉比對", "unmarked")]
    rows = {row["key"]: row["value"] for row in detail["setup"]["locations"]}
    assert rows["port"] == "8001" and rows["vm"] == "/srv/platform/meeting-system" and detail["setup"]["stack"][0]["main"] == "FastAPI"
    saved = boss.put("/api/systems/meeting-system/aliases", json={"aliases": ["開會神器"]}).json()
    assert saved["plan"]["documents"] and saved["setup"]["locations"], "改完稱呼回傳的也是完整的視窗資料"
    nothing = boss.get("/api/systems/todo").json()
    assert nothing["plan"]["documents"] == [] and "error" not in nothing["plan"], "登記的企劃書在這個 repo 裡沒有，就是空的"


def test_detail_plan_comes_from_board_cards_and_repo_and_keeps_the_newest_version(boss, fake_iam, git_repo):
    git_repo.commit({
        "會議附件輔助辨識企劃書.md": "# 會議筆記輔助分析企劃書\n\n## 九、開發階段\n\n### 第一階段：基本功能（未開始）\n### 第二階段：交叉比對\n",
        "知識庫輔助逐字稿校正企劃書.md": "# 知識庫輔助逐字稿校正企劃書\n\n## 八、開發階段\n\n### 第一階段：誤聽詞比對（已完成）\n",
        "docs/HANDOFF.md": HANDOFF,
    }, "docs: 舊企劃書", days_ago=5)
    open_board(boss)
    card = new_card(boss, "AI 會議整理系統：企劃書")
    assert boss.patch(f"/api/cards/{card['id']}", json={"description": "# 會議筆記輔助分析企劃書\n\n## 九、開發階段\n\n### 第一階段：基本功能（已實作）\n### 第二階段：交叉比對（進行中）\n"}).status_code == 200
    assert boss.post(f"/api/cards/{card['id']}/attachments", params={"name": "舊版.doc"}, content=b"\xd0\xcf\x11\xe0" + b"0" * 40).status_code == 201
    plan = boss.get("/api/systems/meeting-system").json()["plan"]
    by_title = {document["title"]: document for document in plan["documents"]}
    assert set(by_title) == {"會議筆記輔助分析企劃書", "知識庫輔助逐字稿校正企劃書"}, "開發版上的與 repo 裡的企劃書合在一起"
    newest = by_title["會議筆記輔助分析企劃書"]
    assert newest["source"]["kind"] == "card" and newest["older"] == 1 and [item["status"] for item in newest["phases"]] == ["done", "doing"], "同標題只留最新的（開發版這張卡片比 repo 的新），舊的算在 older"
    assert by_title["知識庫輔助逐字稿校正企劃書"]["source"]["kind"] == "repo" and by_title["知識庫輔助逐字稿校正企劃書"]["older"] == 0
    assert [(item["name"], item["cardId"]) for item in plan["skipped"]] == [("舊版.doc", card["id"])] and plan["warnings"] == [], "讀不了的附件列出來"


def test_detail_explains_when_git_cannot_be_read(boss, fake_iam):
    open_board(boss)
    detail = boss.get("/api/systems/meeting-system").json()
    assert detail["setup"]["error"] and detail["setup"]["locations"] == [] and detail["plan"]["error"] and detail["plan"]["documents"] == [], "讀不到 Git 要說原因，畫面才不會當成沒有資料"


def test_each_source_can_be_missing_without_breaking_the_board(boss, fake_iam, admin_db):
    new_card(boss, "會議系統：不受 Git 影響")
    payload = open_board(boss)
    assert payload["sources"]["git"]["available"] is False and payload["sources"]["git"]["error"], "Git 讀不到要說原因"
    assert payload["sources"]["handoff"]["available"] is False
    meeting = by_id(payload)["meeting-system"]["progress"]
    assert meeting["openCount"] == 1 and meeting["commits14"] == 0 and meeting["pendingDeploy"] == 0
    detail = boss.get("/api/systems/meeting-system").json()["progress"]
    assert detail["git"]["available"] is False and detail["git"]["commits"] == [] and detail["handoff"]["available"] is False
    assert [item["title"] for item in detail["todo"]["open"]] == ["會議系統：不受 Git 影響"]


def test_systems_outside_the_repo_only_use_cards_and_knowledge(boss, fake_iam, git_repo, admin_db):
    fake_iam.systems.append({"client_id": "crm", "name": "CRM", "registered_name": "CRM", "tags": ["範例"], "maintenance_mode": False})
    git_repo.commit({"docs/HANDOFF.md": HANDOFF}, "docs")
    new_card(boss, "CRM 報價單修正")
    crm = by_id(open_board(boss))["crm"]["progress"]
    assert crm["gitTracked"] is False and crm["openCount"] == 1 and crm["state"] == "open"


def test_every_card_match_shows_why(boss, fake_iam, admin_db):
    open_board(boss)
    created = boss.post("/api/labels", json={"boardId": 1, "name": "會議系統", "color": "blue"})
    assert created.status_code in (200, 201), created.text
    label_id = next(item["id"] for item in created.json()["labels"] if item["name"] == "會議系統")
    card = new_card(boss, "別的標題")
    assert boss.put(f"/api/cards/{card['id']}/labels", json={"labelIds": [label_id]}).status_code == 200
    new_card(boss, "storage 規劃")
    detail = boss.get("/api/systems/meeting-system").json()["progress"]["todo"]
    assert [(item["title"], item["evidence"]) for item in detail["open"]] == [("別的標題", "標籤「會議系統」含「會議系統」")]


# ── 別名（唯一人填的東西） ───────────────────────────────────────────────

def test_aliases_decide_which_cards_belong_to_a_system(boss, staff, fake_iam, admin_db):
    open_board(boss)
    new_card(boss, "開會神器：新增語音指令")
    assert boss.get("/api/systems/meeting-system").json()["progress"]["todo"]["openCount"] == 0
    too_short = staff.put("/api/systems/meeting-system/aliases", json={"aliases": ["開會神器", "x"]})
    assert too_short.status_code == 422, "太短的別名要說清楚，不是悄悄略過"
    ok = staff.put("/api/systems/meeting-system/aliases", json={"aliases": [" 開會神器 ", "開會神器", "會議系統", "", "AI 會議整理系統"]})
    assert ok.status_code == 200
    aliases = ok.json()["progress"]["aliases"]
    assert aliases["custom"] == ["開會神器"], "跟預設別名或自己重複的略過"
    assert "開會神器" in aliases["effective"] and "會議系統" in aliases["defaults"] and "meeting-system" in aliases["effective"]
    assert ok.json()["progress"]["todo"]["openCount"] == 1, "加了別名，卡片就對得上"
    rows = [row for row in events(admin_db, "meeting-system") if row[0] == "edit"]
    assert len(rows) == 1 and rows[0][1] == "aliases" and rows[0][3] == {"value": []} and rows[0][4] == {"value": ["開會神器"]} and rows[0][5] == "staff"
    staff.put("/api/systems/meeting-system/aliases", json={"aliases": ["開會神器"]})
    assert len([row for row in events(admin_db, "meeting-system") if row[0] == "edit"]) == 1, "沒有變動就不留紀錄"
    assert boss.put("/api/systems/meeting-system/aliases", json={"aliases": []}).json()["progress"]["todo"]["openCount"] == 0, "清空回到只有預設別名"


def test_alias_input_is_validated(boss, fake_iam):
    open_board(boss)

    def put(aliases):
        return boss.put("/api/systems/todo/aliases", json={"aliases": aliases})

    assert put(["a" * 31]).status_code == 422
    assert put([f"別名{i:02d}" for i in range(13)]).status_code == 422
    assert put(["有\x01控制字元"]).status_code == 422
    assert put([5]).status_code == 422
    assert boss.put("/api/systems/todo/aliases", json={"aliases": ["好別名"], "extra": 1}).status_code == 422
    assert boss.put("/api/systems/todo/aliases", json={}).status_code == 422
    assert put(["好別名"]).status_code == 200


def test_history_pages_newest_first(boss, fake_iam):
    open_board(boss)
    for index in range(7):
        assert boss.put("/api/systems/todo/aliases", json={"aliases": [f"別名{index}"]}).status_code == 200
    first = boss.get("/api/systems/todo/history?limit=3").json()
    assert [item["summary"] for item in first["events"]] == ["修改別名"] * 3 and first["more"] is True
    assert first["events"][0]["after"]["value"] == ["別名6"] and first["events"][0]["before"]["value"] == ["別名5"]
    second = boss.get(f"/api/systems/todo/history?limit=3&before={first['events'][-1]['id']}").json()
    assert second["events"][0]["after"]["value"] == ["別名3"]
    last = boss.get(f"/api/systems/todo/history?limit=100&before={second['events'][-1]['id']}").json()
    assert last["more"] is False and last["events"][-1]["action"] == "register"
    assert boss.get("/api/systems/todo/history?limit=0").status_code == 422


# ── 資料庫層的保證 ───────────────────────────────────────────────────────

def test_history_cannot_be_changed_or_deleted_and_systems_cannot_be_deleted(boss, fake_iam):
    open_board(boss)
    boss.put("/api/systems/todo/aliases", json={"aliases": ["好別名"]})
    for sql in (
        "UPDATE system_events SET summary = '被改了'",
        "DELETE FROM system_events",
        "TRUNCATE system_events",
        "DELETE FROM systems",
        "TRUNCATE systems CASCADE",
    ):
        with pytest.raises(psycopg2.errors.InsufficientPrivilege):
            with database.transaction() as conn:
                conn.cursor().execute(sql)


def test_handover_tables_are_gone(admin_db):
    cur = admin_db.cursor()
    cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = %s AND table_name LIKE 'system%%'", (TEST_SCHEMA,))
    assert sorted(row[0] for row in cur.fetchall()) == ["system_events", "systems", "systems_sync_state"], "0012 之後系統板只存系統主卡、別名與紀錄，進度都是現讀的"


def test_default_aliases_come_from_the_registry(fake_iam, boss):
    open_board(boss)
    aliases = boss.get("/api/systems/todo").json()["progress"]["aliases"]
    assert aliases["defaults"] == system_registry.default_aliases("todo", "管理部 TODO") and aliases["custom"] == []
