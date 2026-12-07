"""系統板的企劃書進度，V2（plan_progress.py）：以開發版卡片上「【簡稱】V#-S#」代辦事項的勾選為準。
重點：依簡稱分成各份企劃書（同一張卡片的多份企劃書編號相同也不混淆）、階段完成＝小事項全勾、整份完成比例＝已勾÷全部、下一件、
所有版本依 V 排列（V10 在 V2 後面）而且全部完成的舊版本標示可以收合、取消／已由…取代的不算未完成、沒有【簡稱】的清單不計入並提醒、
別張不相干的卡片不算、勾選後進度隨之改變（不用重新上傳）、文件（簡稱相同）只拿來對照——只提醒不修改、沒有對應代辦事項的文件仍「依文件標示」、
總覽卡片帶每份的完成比例與下一件。測的是真的 API、真的資料庫、真的附件文字讀取。"""

import json

import pytest

from backend import plan_cards, plan_progress, system_plan
from tests.conftest import new_card
from tests.test_attachments import upload
from tests.test_plan_sync import CARD, PERSONAL, V1, V2, put_text

SYSTEM = "/api/systems/todo"


@pytest.fixture(autouse=True)
def fresh_cache():
    plan_cards.clear_cache()
    yield
    plan_cards.clear_cache()


def system(boss):
    """單一系統（todo）的視窗內容。先打開總覽，系統清單才會從（假的）中央 IAM 長出來。"""
    boss.get("/api/systems")
    return boss.get(SYSTEM)


def make_list(boss, card_id, title, items=(), done=()):
    """手動建一份待辦清單（項目文字照給的順序，done 是要勾的項目文字）；回傳清單編號。"""
    detail = boss.post(f"/api/cards/{card_id}/checklists", json={"title": title}).json()
    list_id = detail["checklists"][-1]["id"]
    for text in items:
        item_id = boss.post(f"/api/checklists/{list_id}/items", json={"text": text}).json()["itemId"]
        if text in done:
            assert boss.patch(f"/api/items/{item_id}", json={"done": True}).status_code == 200
    return list_id


def tick(boss, card_id, *labels):
    """勾選卡片上這幾個編號開頭的項目。"""
    detail = boss.get(f"/api/cards/{card_id}").json()
    wanted = set(labels)
    for checklist in detail["checklists"]:
        for item in checklist["items"]:
            if item["text"].split(" ")[0] in wanted:
                assert boss.patch(f"/api/items/{item['id']}", json={"done": True}).status_code == 200
                wanted.discard(item["text"].split(" ")[0])
    assert not wanted, f"卡片上找不到：{wanted}"


def plan_of(boss, short="系統板"):
    plan = system(boss).json()["plan"]
    found = [item for item in plan["cardPlans"] if item["short"] == short]
    assert len(found) == 1, plan["cardPlans"]
    return found[0]


def stages_of(plan):
    return {stage["key"]: stage for version in plan["versions"] for stage in version["stages"]}


# ── 讀卡片上的勾選 ───────────────────────────────────────────────────────

def test_progress_is_read_from_the_ticks_on_the_card(boss, fake_iam):
    card = new_card(boss, CARD)
    put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    plan = plan_of(boss)
    assert plan["source"] == "card" and plan["cards"] == [{"id": card["id"], "boardId": card["boardId"], "title": CARD}]
    assert (plan["done"], plan["total"], plan["percent"]) == (0, 4, 0) and plan["next"] == {"label": "V1-S1-01", "text": "懸浮分頁欄新增系統板", "stage": "V1-S1"}
    assert [stage["status"] for stage in stages_of(plan).values()] == ["todo", "todo"], "都沒勾是未開始"

    tick(boss, card["id"], "V1-S1-01", "V1-S1-02", "V1-S2-01")
    plan = plan_of(boss)
    stages = stages_of(plan)
    assert [(key, stage["status"], stage["done"], stage["total"]) for key, stage in stages.items()] == [("V1-S1", "done", 2, 2), ("V1-S2", "doing", 1, 2)], "全勾＝已完成、勾一部分＝進行中"
    assert (plan["done"], plan["total"], plan["percent"]) == (3, 4, 75) and plan["stages"] == {"done": 1, "doing": 1, "todo": 0, "cancelled": 0}
    assert plan["next"] == {"label": "V1-S2-02", "text": "取得 VM 版本", "stage": "V1-S2"} and stages["V1-S2"]["next"] == {"label": "V1-S2-02", "text": "取得 VM 版本"}
    assert stages["V1-S1"]["name"] == "各系統進度總覽" and stages["V1-S1"]["cardId"] == card["id"] and stages["V1-S1"]["checklistId"]

    tick(boss, card["id"], "V1-S2-02")
    plan = plan_of(boss)
    assert (plan["done"], plan["total"], plan["percent"], plan["next"]) == (4, 4, 100, None), "勾選後完成度隨之改變，不用重新上傳企劃書"
    assert plan["versions"][0]["complete"] is True


def test_the_next_item_prefers_the_stage_in_progress(boss, fake_iam):
    card = new_card(boss, CARD)
    make_list(boss, card["id"], "【測試】V1-S1 第一", ["V1-S1-01 甲", "V1-S1-02 乙"])
    make_list(boss, card["id"], "【測試】V1-S2 第二", ["V1-S2-01 丙", "V1-S2-02 丁"], done=["V1-S2-01 丙"])
    plan = plan_of(boss, "測試")
    assert plan["next"] == {"label": "V1-S2-02", "text": "丁", "stage": "V1-S2"}, "有進行中的階段，下一件是它的第一個未勾事項（不是編號最前面的 V1-S1-01）"
    tick(boss, card["id"], "V1-S2-02")
    assert plan_of(boss, "測試")["next"]["label"] == "V1-S1-01", "沒有進行中的階段，才是依編號最前面的未勾事項"


def test_every_version_is_listed_in_order_and_finished_old_versions_are_flagged(boss, fake_iam):
    card = new_card(boss, CARD)
    make_list(boss, card["id"], "【測試】V10-S1 十版", ["V10-S1-01 十"])
    make_list(boss, card["id"], "【測試】V2-S1 二版", ["V2-S1-01 二"], done=["V2-S1-01 二"])
    make_list(boss, card["id"], "【測試】V1-S2 一版二", ["V1-S2-01 一二"], done=["V1-S2-01 一二"])
    make_list(boss, card["id"], "【測試】V1-S1 一版一", ["V1-S1-01 一一"], done=["V1-S1-01 一一"])
    plan = plan_of(boss, "測試")
    assert [(version["v"], [stage["key"] for stage in version["stages"]], version["complete"]) for version in plan["versions"]] == [
        (1, ["V1-S1", "V1-S2"], True), (2, ["V2-S1"], True), (10, ["V10-S1"], False)], "依 V 的數字排（V10 在 V2 後面）；全部完成的版本標示完成（畫面把舊的收合）"
    assert [(version["done"], version["total"]) for version in plan["versions"]] == [(2, 2), (1, 1), (0, 1)]


def test_cancelled_and_replaced_stages_and_items_do_not_count_as_unfinished(boss, fake_iam):
    card = new_card(boss, CARD)
    make_list(boss, card["id"], "【測試】V1-S1 做完的", ["V1-S1-01 做完", "V1-S1-02 不做了（取消）"], done=["V1-S1-01 做完"])
    make_list(boss, card["id"], "【測試】V1-S2 舊做法（已由 V2-S1 取代）", ["V1-S2-01 舊做法的事項"])
    make_list(boss, card["id"], "【測試】V2-S1 新做法", ["V2-S1-01 新做法的事項"])
    plan = plan_of(boss, "測試")
    stages = stages_of(plan)
    assert (stages["V1-S1"]["status"], stages["V1-S1"]["done"], stages["V1-S1"]["total"], stages["V1-S1"]["cancelledItems"]) == ("done", 1, 1, 1), "取消的事項不算在分母"
    assert stages["V1-S2"]["status"] == "cancelled" and stages["V1-S2"]["total"] == 0 and stages["V1-S2"]["next"] is None
    assert (plan["done"], plan["total"], plan["stages"]["cancelled"]) == (1, 2, 1) and plan["next"]["label"] == "V2-S1-01", "被標示取代的舊階段不算未完成、也不是下一件"
    make_list(boss, card["id"], "【測試】V3-S1 沒標示就仍算未完成", ["V3-S1-01 忘了標示的舊事項"])
    assert plan_of(boss, "測試")["total"] == 3, "沒有標示的仍算未完成，事項不會無聲消失"


def test_items_without_a_number_in_a_stage_list_still_count(boss, fake_iam):
    card = new_card(boss, CARD)
    make_list(boss, card["id"], "【測試】V1-S1 第一", ["V1-S1-01 甲", "臨時補的一件事"], done=["V1-S1-01 甲"])
    plan = plan_of(boss, "測試")
    assert stages_of(plan)["V1-S1"]["status"] == "doing" and plan["next"] == {"label": "", "text": "臨時補的一件事", "stage": "V1-S1"}, "清單裡看得到沒勾的格子，階段就還沒完成"


def test_a_stage_without_items_is_not_counted_but_is_listed(boss, fake_iam):
    card = new_card(boss, CARD)
    make_list(boss, card["id"], "【測試】V1-S1 空的")
    plan = plan_of(boss, "測試")
    assert stages_of(plan)["V1-S1"]["empty"] is True and (plan["done"], plan["total"], plan["percent"]) == (0, 0, None)


# ── 一個系統多份企劃書、多張卡片 ─────────────────────────────────────────

def test_two_plans_on_one_card_are_separated_by_the_shortname(boss, fake_iam):
    card = new_card(boss, CARD)
    put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    put_text(boss, card["id"], "個人版企劃書.md", PERSONAL)
    tick(boss, card["id"], "V1-S1-01")  # 兩份都有 V1-S1-01：只勾排在前面的（系統板）
    plans = system(boss).json()["plan"]["cardPlans"]
    assert [item["short"] for item in plans] == ["個人版", "系統板"]
    by = {item["short"]: item for item in plans}
    assert (by["系統板"]["done"], by["系統板"]["total"]) == (1, 4) and (by["個人版"]["done"], by["個人版"]["total"]) == (0, 2), "編號相同（都有 V1-S1）也不混淆"
    assert [stage["name"] for stage in stages_of(by["個人版"]).values()] == ["負責人欄位"]


def test_the_same_stage_on_two_cards_counts_once_and_needs_every_copy_ticked(boss, fake_iam):
    first, second = new_card(boss, CARD), new_card(boss, "TODO系統 備份卡")
    make_list(boss, first["id"], "【測試】V1-S1 第一", ["V1-S1-01 甲"], done=["V1-S1-01 甲"])
    make_list(boss, second["id"], "【測試】V1-S1 第一", ["V1-S1-01 甲"])
    plan = plan_of(boss, "測試")
    assert (plan["done"], plan["total"]) == (0, 1) and [item["id"] for item in plan["cards"]] == [first["id"], second["id"]], "重複的清單不會讓事項被算兩次；有一份沒勾就還沒完成"


def test_cards_of_other_systems_and_lists_without_a_shortname_do_not_count(boss, fake_iam):
    other = new_card(boss, "週會紀錄")
    make_list(boss, other["id"], "【別的】V1-S1 不相干的卡片", ["V1-S1-01 事項"])
    card = new_card(boss, CARD)
    make_list(boss, card["id"], "V1-S1 沒有簡稱", ["V1-S1-01 事項"])
    make_list(boss, card["id"], "一般的待辦清單", ["買牛奶"])
    plan = system(boss).json()["plan"]
    assert plan["cardPlans"] == [], "對不到這個系統的卡片、沒有【簡稱】的清單、一般的待辦清單都不計入"
    assert [(item["title"], item["cardId"]) for item in plan["unlabelled"]] == [("V1-S1 沒有簡稱", card["id"])], "認得出是階段卻不知道是哪一份企劃書的，列出來提醒"


# ── 跟文件對照：只提醒，不修改 ───────────────────────────────────────────

def notices_of(boss, short="系統板"):
    return "\n".join(item["text"] for item in plan_of(boss, short)["notices"])


def test_a_document_with_the_same_shortname_is_only_compared_never_listed_or_changed(boss, fake_iam):
    card = new_card(boss, CARD)
    put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    response = system(boss)
    plan = response.json()["plan"]
    assert plan["documents"] == [], "簡稱相同的文件併進卡片上的企劃書，不再單獨列出"
    assert "numbered" not in response.text, "文件的編號細節只在伺服器內部用，不送給畫面"
    [card_plan] = plan["cardPlans"]
    assert card_plan["document"]["title"] == "系統控管板企劃書" and card_plan["document"]["version"] == "V1" and card_plan["document"]["source"]["kind"] == "attachment"
    text = notices_of(boss)
    assert "V1-S1：文件寫「已完成」，卡片還有 2 項沒勾" in text, "文件寫已實作、卡片還沒勾"
    assert "未開始" not in text, "文件寫未開始、卡片也都沒勾：一致，不提醒"

    tick(boss, card["id"], "V1-S1-01", "V1-S1-02", "V1-S2-01")
    text = notices_of(boss)
    assert "V1-S1：文件寫「已完成」" not in text, "卡片勾完了就不再提醒"
    assert "V1-S2：文件寫「未開始」，卡片已勾 1／2 項" in text
    detail = boss.get(f"/api/cards/{card['id']}").json()
    assert [(item["text"], item["done"]) for item in detail["checklists"][0]["items"]] == [("V1-S1-01 懸浮分頁欄新增系統板", True), ("V1-S1-02 從中央 IAM 建立系統主卡", True)], "只提醒，卡片沒有被改"


def test_differences_between_the_document_and_the_card_are_listed(boss, fake_iam):
    card = new_card(boss, CARD)
    detail = put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    assert boss.delete(f"/api/checklists/{detail['checklists'][1]['id']}").status_code == 200
    make_list(boss, card["id"], "【系統板】V9-S1 卡片多出來的", ["V9-S1-01 事"])
    item = boss.get(f"/api/cards/{card['id']}").json()["checklists"][0]["items"][1]
    assert boss.patch(f"/api/items/{item['id']}", json={"text": "V1-S1-02 卡片上改過的名字"}).status_code == 200
    text = notices_of(boss)
    assert "文件有 V1-S2 唯讀版本對帳，卡片上還沒有" in text
    assert "卡片有 V9-S1 卡片多出來的，文件裡沒有" in text
    assert "V1-S1：1 個事項的名稱文件與卡片不同（V1-S1-02）" in text
    boss.post(f"/api/cards/{card['id']}/plan-sync")  # 重新讀取：缺的階段補回來，卡片上改過的名字不動
    again = notices_of(boss)
    assert "文件有 V1-S2" not in again and "名稱文件與卡片不同" in again


def test_a_numbered_document_without_card_todos_is_shown_from_the_document_with_a_hint(boss, fake_iam):
    card = new_card(boss, CARD)
    detail = put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    for checklist in detail["checklists"]:
        assert boss.delete(f"/api/checklists/{checklist['id']}").status_code == 200
    plan = system(boss).json()["plan"]
    assert plan["cardPlans"] == []
    [document] = plan["documents"]
    assert [(item["title"], item["status"]) for item in document["phases"]] == [("V1-S1 各系統進度總覽", "done"), ("V1-S2 唯讀版本對帳", "todo")], "沒有對應的代辦事項就照舊讀文件階段標題的括號（依文件標示）"
    assert document["shortname"] == "系統板" and "卡片上還沒有對應的代辦事項" in document["cardHint"] and "numbered" not in document


def test_a_document_without_numbers_is_still_shown_from_the_document(boss, fake_iam):
    card = new_card(boss, "TODO系統 企劃書")
    old = "# 舊企劃書\n\n## 分期\n\n### 第一階段：基本功能（已實作）\n### 第二階段：交叉比對\n"
    upload(boss, card["id"], "舊.md", old.encode())
    plan = system(boss).json()["plan"]
    assert plan["cardPlans"] == [] and [item["status"] for item in plan["documents"][0]["phases"]] == ["done", "unmarked"] and "cardHint" not in plan["documents"][0]


def test_card_plans_are_shown_even_when_the_repo_cannot_be_read(boss, fake_iam):
    """repo 裡登記的企劃書讀不到（測試預設指到不存在的 Git 目錄）：卡片上的企劃書照常顯示，讀不到只是一則提醒。"""
    card = new_card(boss, CARD)
    put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    plan = system(boss).json()["plan"]
    assert "error" not in plan and plan["cardPlans"] and any("repo 裡的企劃書讀不到" in text for text in plan["warnings"])


# ── 總覽卡片 ─────────────────────────────────────────────────────────────

def test_the_overview_card_carries_the_percent_and_the_next_item(boss, fake_iam):
    card = new_card(boss, CARD)
    put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    put_text(boss, card["id"], "個人版企劃書.md", PERSONAL)
    tick(boss, card["id"], "V1-S1-01", "V1-S1-02")
    systems = {item["clientId"]: item for item in boss.get("/api/systems").json()["systems"]}
    assert systems["todo"]["progress"]["plans"] == [
        {"short": "個人版", "done": 0, "total": 2, "percent": 0, "next": {"label": "V1-S1-01", "text": "卡片多一個負責人欄位", "stage": "V1-S1"}},
        {"short": "系統板", "done": 2, "total": 4, "percent": 50, "next": {"label": "V1-S2-01", "text": "自動取得 Git 版本", "stage": "V1-S2"}},
    ], "總覽只帶每份企劃書的完成比例與下一件（編號與名稱）"
    assert systems["meeting-system"]["progress"]["plans"] == [] and systems["central-iam"]["progress"]["plans"] == []
    assert "planCards" not in json.dumps(systems["todo"]) and "planCards" not in json.dumps(system(boss).json()), "內部欄位不送給畫面"


def test_a_new_version_shows_up_in_the_board_with_the_old_ticks_unchanged(boss, fake_iam):
    card = new_card(boss, CARD)
    put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    tick(boss, card["id"], "V1-S1-01", "V1-S1-02", "V1-S2-01", "V1-S2-02")
    assert plan_of(boss)["versions"][0]["complete"] is True
    put_text(boss, card["id"], "系統控管板企劃書v2.md", V2)
    plan = plan_of(boss)
    assert [(version["v"], version["done"], version["total"], version["complete"]) for version in plan["versions"]] == [(1, 4, 5, False), (2, 0, 2, False)], "V1-S2 多了一件事（V1-S2-03），所以 V1 又回到沒做完；V2 的階段新增"
    assert plan["next"]["label"] == "V1-S2-03" and plan["percent"] == round(4 / 7 * 100)


def test_the_newest_document_is_the_one_compared_even_across_time_zones():
    """卡片附件的時間是 UTC、Git 檔案日期帶 +08:00：拿字串比會把比較舊的當成最新。要換算成同一個時區再比。"""
    template = "> 版本：V1 · 簡稱：測試\n\n## 分期\n\n### V1-S1 第一階段（{status}）\n- [ ] V1-S1-01 事項\n"
    older = system_plan.parse(template.format(status="已實作"), "repo.md", "2026-11-17T16:34:05+08:00")  # ＝ 08:34 UTC
    newer = system_plan.parse(template.format(status="未開始"), "attachment:1", "2026-11-17T09:01:16+00:00")
    assert system_plan.stamp_of(older) < system_plan.stamp_of(newer) and older["source"]["at"] > newer["source"]["at"], "（字串比的話前者比較大，是錯的）"
    lists = [{"id": 1, "card_id": 1, "title": "【測試】V1-S1 第一階段", "position": 0, "auto_added_at": None, "auto_added_by": "", "auto_source": "",
              "items": [{"id": 1, "checklist_id": 1, "text": "V1-S1-01 事項", "done": True, "position": 0}]}]
    found = plan_progress.plans_for(lists, {1: {"id": 1, "board_id": 1, "title": "卡"}})
    plan = plan_progress.reconcile({"documents": [older, newer], "skipped": [], "warnings": [], "readAt": ""}, found)
    [card_plan] = plan["cardPlans"]
    assert card_plan["document"]["path"] == "attachment:1" and plan["documents"] == [], "簡稱相同的兩份文件：拿最新的來對照，另一份也不單獨列出"
    assert card_plan["document"]["others"] == 1
    assert [item["text"] for item in card_plan["notices"]] == ["V1-S1：文件寫「未開始」，卡片已勾 1／1 項"]
    same_title = system_plan.combine([older, {**newer, "title": older["title"]}])
    assert [item["path"] for item in same_title] == ["attachment:1"] and same_title[0]["older"] == 1, "同標題的文件只留最新的（跨時區也一樣）"
