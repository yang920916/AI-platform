"""系統板 V3：規劃中的系統（先有企劃書、再做系統）。

用真的 API、真的資料庫（真的 migration 與最小權限帳號），中央 IAM 用 conftest 的假 IAM（真的走 HTTP）。
重點：管理部先建立「規劃中」的系統，卡片就對得到、企劃書上傳後代辦事項就建得出來、系統板就看得到進度；中央 IAM 的清單裡沒有它不會被封存；
中央 IAM 登記了同一個代號就自動轉成正式系統（稱呼與卡片保留，名稱不同時舊名稱併入稱呼）；代號不同時手動對應到正式系統；建錯了可以刪；
正式系統不能在這裡刪；名稱或代號重複回 409；整組只有管理部；每個動作都有紀錄。
"""

import pytest

from backend import plan_cards
from tests.conftest import TEST_SCHEMA, new_card
from tests.test_attachments import upload
from tests.test_systems import by_id, events, open_board

PLAN = """# 額度監控子系統企劃書

版本：V1 · 簡稱：額度監控 · 2026-11-23

## 開發階段

### V1-S1 抓取額度（未開始）

- [ ] V1-S1-01 每天抓一次各服務的剩餘額度
- [ ] V1-S1-02 剩餘不到一成時提醒
"""


@pytest.fixture(autouse=True)
def fresh_cache():
    plan_cards.clear_cache()
    yield
    plan_cards.clear_cache()


def create(client, name="額度監控", **extra):
    return client.post("/api/systems/planned", json={"name": name, **extra})


def listing(boss, archived=False):
    return by_id(open_board(boss, archived))


# ── 建立 ────────────────────────────────────────────────────────────────

def test_a_planned_system_appears_on_the_board_like_any_other_but_marked_planned(boss, fake_iam, admin_db):
    open_board(boss)
    response = create(boss, "額度監控", clientId="quota-tracker", aliases=["Token 額度"])
    assert response.status_code == 201, response.text
    created = response.json()
    assert (created["clientId"], created["name"], created["planned"], created["archived"]) == ("quota-tracker", "額度監控", True, False)
    assert created["plannedBy"] == "boss" and created["plannedAt"] and created["codePlaceholder"] is False
    assert created["progress"]["aliases"]["custom"] == ["Token 額度"] and "額度監控" in created["progress"]["aliases"]["defaults"]
    systems = listing(boss)
    assert systems["quota-tracker"]["planned"] is True and systems["todo"]["planned"] is False and systems["central-iam"]["planned"] is False
    assert [row[0] for row in events(admin_db, "quota-tracker")] == ["planned_create"]


def test_without_a_planned_code_the_system_gets_a_private_one_that_is_not_an_alias(boss, fake_iam):
    open_board(boss)
    created = create(boss, "財務儀表").json()
    assert created["clientId"].startswith("planned-") and created["codePlaceholder"] is True
    assert created["progress"]["aliases"]["defaults"] == ["財務儀表"], "系統自己產生的代號不拿來當稱呼"


@pytest.mark.parametrize("body,status", [
    ({"name": ""}, 422), ({"name": "一"}, 422), ({"name": "字" * 31}, 422),
    ({"name": "額度監控", "clientId": "Bad Code"}, 422), ({"name": "額度監控", "clientId": "planned-abc"}, 422), ({"name": "額度監控", "clientId": "x" * 101}, 422),
    ({"name": "額度監控", "aliases": ["一"]}, 422), ({"name": "額度監控", "aliases": ["字" * 31]}, 422), ({"name": "額度監控", "extra": 1}, 422),
])
def test_planned_system_input_is_validated(boss, fake_iam, body, status):
    open_board(boss)
    assert boss.post("/api/systems/planned", json=body).status_code == status


def test_duplicate_names_and_codes_are_refused_with_a_reason(boss, fake_iam):
    open_board(boss)
    assert create(boss, "額度監控", clientId="quota-tracker").status_code == 201
    assert create(boss, "額度監控").status_code == 409, "名稱相同（不分大小寫）不能建兩個"
    assert create(boss, "額度 監控", clientId="quota-tracker").status_code == 409, "代號已經被另一個規劃中的系統用了"
    refused = create(boss, "別的名字", clientId="todo")
    assert refused.status_code == 409 and "已登記中央 IAM" in refused.json()["detail"], "代號是正式系統的"
    assert create(boss, "管理部 TODO").status_code == 409, "跟正式系統同名也不行"


# ── 卡片對得到、企劃書建得出代辦事項 ────────────────────────────────────

def test_cards_match_a_planned_system_and_its_proposal_builds_the_todos(boss, fake_iam):
    open_board(boss)
    card = new_card(boss, "額度監控子系統 | 管理部")
    first = upload(boss, card["id"], "額度監控子系統企劃書.md", PLAN.encode()).json()
    source = first["planSync"]["sources"][0]
    assert source["outcome"] == "no_system" and first["checklists"] == [], "系統還沒建立：對不到系統，沒有建立代辦事項"
    assert "建成規劃中的系統" in source["reason"]
    create(boss, "額度監控子系統", clientId="quota-tracker")
    rebuilt = boss.post(f"/api/cards/{card['id']}/plan-sync").json()
    assert [item["title"] for item in rebuilt["checklists"]] == ["【額度監控】V1-S1 抓取額度"]
    assert rebuilt["planSync"]["sources"][0]["systems"] == [{"clientId": "quota-tracker", "name": "額度監控子系統"}]
    detail = boss.get("/api/systems/quota-tracker").json()
    assert detail["progress"]["todo"]["openCount"] == 1 and [item["id"] for item in detail["progress"]["todo"]["open"]] == [card["id"]]
    plans = detail["progress"]["plans"] if "plans" in detail["progress"] else by_id(open_board(boss))["quota-tracker"]["progress"]["plans"]
    assert [(plan["short"], plan["total"], plan["done"]) for plan in plans] == [("額度監控", 2, 0)], "系統板顯示企劃書進度（依卡片勾選）"


def test_a_planned_system_has_no_git_handoff_or_deploy_data_and_nothing_is_invented(boss, fake_iam):
    open_board(boss)
    create(boss, "額度監控", clientId="quota-tracker")
    detail = boss.get("/api/systems/quota-tracker").json()
    assert detail["progress"]["git"]["tracked"] is False and detail["progress"]["handoff"]["items"] == []
    assert detail["progress"]["state"] == "clear" and detail["planned"] is True


# ── 中央 IAM 的清單 ─────────────────────────────────────────────────────

def test_a_planned_system_is_not_archived_just_because_iam_does_not_list_it(boss, fake_iam):
    open_board(boss)
    create(boss, "額度監控", clientId="quota-tracker")
    for _ in range(2):
        systems = by_id(boss.post("/api/systems/sync").json())
    assert systems["quota-tracker"]["archived"] is False and systems["quota-tracker"]["planned"] is True


def test_registering_the_same_code_in_iam_turns_it_into_a_real_system_keeping_aliases_and_cards(boss, fake_iam, admin_db):
    open_board(boss)
    create(boss, "額度監控子系統", clientId="quota-tracker", aliases=["Token 額度"])
    card = new_card(boss, "額度監控子系統 | 管理部")
    fake_iam.systems.append({"client_id": "quota-tracker", "name": "Token 額度追蹤", "registered_name": "Quota", "tags": ["管理部"], "maintenance_mode": False})
    systems = by_id(boss.post("/api/systems/sync").json())
    converted = systems["quota-tracker"]
    assert converted["planned"] is False and converted["name"] == "Token 額度追蹤" and converted["tags"] == ["管理部"]
    detail = boss.get("/api/systems/quota-tracker").json()
    assert detail["progress"]["aliases"]["custom"] == ["Token 額度", "額度監控子系統"], "稱呼保留，原本的名稱併入稱呼（舊卡片標題裡的叫法才還對得到）"
    assert [item["id"] for item in detail["progress"]["todo"]["open"]] == [card["id"]], "舊卡片仍然對得到"
    assert [row[0] for row in events(admin_db, "quota-tracker")] == ["planned_create", "planned_convert"]


def test_registering_with_the_same_name_does_not_duplicate_the_alias(boss, fake_iam):
    open_board(boss)
    create(boss, "額度追蹤", clientId="quota-tracker")
    fake_iam.systems.append({"client_id": "quota-tracker", "name": "額度追蹤", "registered_name": "Quota", "tags": [], "maintenance_mode": False})
    boss.post("/api/systems/sync")
    assert boss.get("/api/systems/quota-tracker").json()["progress"]["aliases"]["custom"] == []


# ── 對應到正式系統、刪除 ────────────────────────────────────────────────

def test_linking_a_planned_system_merges_its_names_into_the_real_one_and_removes_it(boss, fake_iam, admin_db):
    open_board(boss)
    create(boss, "額度監控", clientId="quota-plan", aliases=["Token 額度"])
    target = boss.post("/api/systems/quota-plan/link", json={"target": "meeting-system"})
    assert target.status_code == 200 and target.json()["clientId"] == "meeting-system"
    assert target.json()["progress"]["aliases"]["custom"] == ["額度監控", "Token 額度"]
    systems = listing(boss)
    assert "quota-plan" not in systems, "規劃中的那一筆移除（封存）"
    assert listing(boss, archived=True)["quota-plan"]["mergedInto"] == "meeting-system"
    assert [row[0] for row in events(admin_db, "meeting-system")][-1] == "planned_link" and [row[0] for row in events(admin_db, "quota-plan")] == ["planned_create", "planned_link"]


def test_linking_is_refused_when_it_is_not_allowed_or_would_lose_aliases(boss, fake_iam):
    open_board(boss)
    create(boss, "額度監控", clientId="quota-plan")
    create(boss, "財務儀表", clientId="finance-plan")
    assert boss.post("/api/systems/quota-plan/link", json={"target": "quota-plan"}).status_code == 422
    assert boss.post("/api/systems/quota-plan/link", json={"target": "finance-plan"}).status_code == 409, "不能對應到另一個規劃中的系統"
    assert boss.post("/api/systems/quota-plan/link", json={"target": "nope"}).status_code == 404
    assert boss.post("/api/systems/todo/link", json={"target": "meeting-system"}).status_code == 409, "正式系統不能當成規劃中的處理"
    boss.put("/api/systems/meeting-system/aliases", json={"aliases": [f"稱呼{n:02d}" for n in range(12)]})
    full = boss.post("/api/systems/quota-plan/link", json={"target": "meeting-system"})
    assert full.status_code == 409 and "12" in full.json()["detail"], "併入後稱呼會超過上限：說明原因，不默默丟掉"
    assert "quota-plan" in listing(boss), "失敗時什麼都沒動"


def test_a_wrongly_created_planned_system_can_be_deleted_and_recreated(boss, fake_iam, admin_db):
    open_board(boss)
    card = new_card(boss, "額度監控子系統 | 管理部")
    create(boss, "額度監控子系統", clientId="quota-tracker")
    assert boss.delete("/api/systems/quota-tracker").status_code == 200
    assert "quota-tracker" not in listing(boss) and boss.get(f"/api/cards/{card['id']}").status_code == 200, "只是系統板不再有它，卡片不受影響"
    assert boss.delete("/api/systems/quota-tracker").status_code == 409, "已經移除了"
    again = create(boss, "額度監控子系統", clientId="quota-tracker")
    assert again.status_code == 201 and again.json()["planned"] is True and again.json()["archived"] is False, "同一個代號可以重新建立"
    assert [row[0] for row in events(admin_db, "quota-tracker")] == ["planned_create", "planned_delete", "planned_create"]


def test_real_systems_cannot_be_deleted_here_and_unknown_ones_are_404(boss, fake_iam):
    open_board(boss)
    refused = boss.delete("/api/systems/todo")
    assert refused.status_code == 409 and "中央 IAM" in refused.json()["detail"]
    assert boss.delete("/api/systems/nope").status_code == 404
    assert "todo" in listing(boss)


# ── 權限 ────────────────────────────────────────────────────────────────

def test_only_admins_can_create_link_or_delete(viewer, anonymous, boss, fake_iam):
    open_board(boss)
    create(boss, "額度監控", clientId="quota-plan")
    for client, allowed in ((viewer, (403,)), (anonymous, (401, 403))):
        assert client.post("/api/systems/planned", json={"name": "額度監控二號"}).status_code in allowed
        assert client.post("/api/systems/quota-plan/link", json={"target": "todo"}).status_code in allowed
        assert client.delete("/api/systems/quota-plan").status_code in allowed
    assert "quota-plan" in listing(boss)


def test_planned_columns_exist_and_old_rows_default_to_official(admin_db):
    cur = admin_db.cursor()
    cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = 'systems' AND column_name IN ('planned_at', 'planned_by', 'merged_into') ORDER BY 1", (TEST_SCHEMA,))
    assert [row[0] for row in cur.fetchall()] == ["merged_into", "planned_at", "planned_by"]
