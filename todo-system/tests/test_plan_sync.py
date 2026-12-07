"""上傳企劃書，卡片自動新增代辦事項（plan_sync.py，企劃書 V2-S3）：真的 API、真的資料庫（真的 migration 與最小權限帳號）、真正的附件文字讀取。
重點：上傳 V1 企劃書→建出對的大代辦事項（名稱「【簡稱】V#-S# 階段名稱」）與項目、全部未勾選（文件上寫 [x] 也不帶）；再上傳含 V2 的新版→只補新的、
不重複、不動已勾的；只新增（不刪不改名不勾）、文件與卡片不同只提醒；沒簡稱、沒編號、附件讀不了、卡片對不到系統都不建並說明原因；
兩份簡稱不同的企劃書放同一張卡片互不混淆；每次新增留紀錄（卡片活動與歷史，標示由系統依企劃書新增）；讀取出錯不會讓上傳失敗；只有管理部。"""

import pytest

from backend import attachment_text, plan_cards, plan_sync
from tests.conftest import TEST_SCHEMA, new_card
from tests.test_attachments import upload

CARD = "TODO系統 | 管理部"

V1 = """# 系統控管板企劃書

> 版本：V1 · 簡稱：系統板 · 2026-11-17

## 十一 分期建議

### V1-S1 各系統進度總覽（已實作）

- [x] V1-S1-01 懸浮分頁欄新增系統板
- [x] V1-S1-02 從中央 IAM 建立系統主卡

### V1-S2 唯讀版本對帳（未開始）

- [ ] V1-S2-01 自動取得 Git 版本
- [ ] V1-S2-02 取得 VM 版本
"""

V2 = """# 系統控管板企劃書

> 版本：V2 · 簡稱：系統板 · 2026-11-18

## 十一 分期建議

### V1-S1 各系統進度總覽（已實作）

- [x] V1-S1-01 懸浮分頁欄新增系統板
- [x] V1-S1-02 從中央 IAM 建立系統主卡

### V1-S2 唯讀版本對帳（未開始）

- [ ] V1-S2-01 自動取得 Git 版本
- [ ] V1-S2-02 取得 VM 版本
- [ ] V1-S2-03 顯示待部署

### V2-S1 編號規範（進行中）

- [ ] V2-S1-01 編號規則寫進開發文件
- [ ] V2-S1-02 完成回報要列出編號
"""

PERSONAL = """# 個人版企劃書

> 版本：V1 · 簡稱：個人版 · 2026-11-17

## 分期

### V1-S1 負責人欄位（未開始）

- [ ] V1-S1-01 卡片多一個負責人欄位
- [ ] V1-S1-02 篩選自己的卡片
"""


@pytest.fixture(autouse=True)
def fresh_cache():
    """附件文字的快取是以附件編號為鍵；測試之間資料庫重設、編號從頭來過，所以每個測試前後都要清掉。"""
    plan_cards.clear_cache()
    yield
    plan_cards.clear_cache()


def state(detail):
    return [(item["title"], [(entry["text"], entry["done"]) for entry in item["items"]]) for item in detail["checklists"]]


def get(client, card_id):
    response = client.get(f"/api/cards/{card_id}")
    assert response.status_code == 200
    return response.json()


def put_text(boss, card_id, name, text):
    response = upload(boss, card_id, name, text if isinstance(text, bytes) else text.encode())
    assert response.status_code == 201, response.text
    return response.json()


def history_rows(admin_db, card_id, action="plan_auto_added"):
    cur = admin_db.cursor()
    cur.execute(f"SELECT actor_username, source, summary, changes, entity_label FROM {TEST_SCHEMA}.history_events WHERE card_id = %s AND action = %s ORDER BY id", (card_id, action))
    return cur.fetchall()


def auto_activities(detail):
    return [item for item in detail["activities"] if item["kind"] == "plan_auto_added"]


def source_of(detail, label_part):
    return next(item for item in detail["planSync"]["sources"] if label_part in item["label"])


# ── 上傳 V1：建出大代辦事項與項目 ────────────────────────────────────────

def test_uploading_a_numbered_plan_builds_the_big_todos_and_items(boss, admin_db):
    card = new_card(boss, CARD)
    detail = put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    assert state(detail) == [
        ("【系統板】V1-S1 各系統進度總覽", [("V1-S1-01 懸浮分頁欄新增系統板", False), ("V1-S1-02 從中央 IAM 建立系統主卡", False)]),
        ("【系統板】V1-S2 唯讀版本對帳", [("V1-S2-01 自動取得 Git 版本", False), ("V1-S2-02 取得 VM 版本", False)]),
    ], "階段數與項目數跟文件一致、名稱依規則、全部未勾選（文件上寫 [x] 也不帶進來）"

    first = detail["checklists"][0]
    assert first["auto"]["by"] == "管理部主管" and first["auto"]["source"] == "附件 系統控管板企劃書.md" and first["auto"]["at"], "畫面標示「由系統依企劃書新增」"
    assert all(entry["auto"]["source"] == "附件 系統控管板企劃書.md" for item in detail["checklists"] for entry in item["items"])

    source = source_of(detail, "系統控管板企劃書.md")
    assert (source["outcome"], source["shortname"], source["stageCount"], source["itemCount"], source["addedItems"], source["runByName"]) == ("added", "系統板", 2, 4, 4, "管理部主管")
    assert source["addedStages"] == ["【系統板】V1-S1 各系統進度總覽", "【系統板】V1-S2 唯讀版本對帳"] and source["reason"] == "" and source["notices"] == []
    assert source["systems"] == [{"clientId": "todo", "name": "todo"}], "卡片是靠系統的別名（TODO系統）對到 todo 系統的"
    assert detail["planSync"]["eligible"] is True

    [activity] = auto_activities(detail)
    assert activity["actorName"] == "管理部主管" and "系統控管板企劃書.md" in activity["message"] and "2 個大代辦事項、4 個項目" in activity["message"]
    assert "【系統板】V1-S1" in activity["message"] and "【系統板】V1-S2" in activity["message"], "卡片活動看得到誰上傳、新增了哪些"
    [row] = history_rows(admin_db, card["id"])
    assert row[0] == "boss" and row[1] == "manual" and "自動新增" in row[2] and row[4] == "附件 系統控管板企劃書.md"
    assert [item["field"] for item in row[3]] == ["新增的大代辦事項"] and "【系統板】V1-S2 唯讀版本對帳" in row[3][0]["after"]


def test_ticking_items_is_just_a_normal_checklist_edit(boss):
    card = new_card(boss, CARD)
    detail = put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    item = detail["checklists"][0]["items"][0]
    done = boss.patch(f"/api/items/{item['id']}", json={"done": True}).json()
    assert state(done)[0][1][0] == ("V1-S1-01 懸浮分頁欄新增系統板", True) and done["checklists"][0]["items"][0]["auto"], "勾選不改變「由系統新增」的標示"


# ── 升版：只補新的 ───────────────────────────────────────────────────────

def test_a_new_version_adds_only_what_is_new_and_keeps_every_tick(boss, admin_db):
    card = new_card(boss, CARD)
    first = put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    ids = [(item["id"], [entry["id"] for entry in item["items"]]) for item in first["checklists"]]
    assert boss.patch(f"/api/items/{ids[0][1][0]}", json={"done": True}).status_code == 200
    assert boss.patch(f"/api/items/{ids[1][1][1]}", json={"done": True}).status_code == 200

    detail = put_text(boss, card["id"], "系統控管板企劃書v2.md", V2)
    assert state(detail) == [
        ("【系統板】V1-S1 各系統進度總覽", [("V1-S1-01 懸浮分頁欄新增系統板", True), ("V1-S1-02 從中央 IAM 建立系統主卡", False)]),
        ("【系統板】V1-S2 唯讀版本對帳", [("V1-S2-01 自動取得 Git 版本", False), ("V1-S2-02 取得 VM 版本", True), ("V1-S2-03 顯示待部署", False)]),
        ("【系統板】V2-S1 編號規範", [("V2-S1-01 編號規則寫進開發文件", False), ("V2-S1-02 完成回報要列出編號", False)]),
    ], "V1 已經在卡片上的不重複建立、勾選不變；V1-S2 多出的事項補進原本那一份；V2 的階段新增"
    assert [(item["id"], [entry["id"] for entry in item["items"][:len(old[1])]]) for item, old in zip(detail["checklists"], ids)] == ids, "原本的清單與項目沒有被重建"
    assert detail["checklists"][1]["items"][2]["auto"]["source"] == "附件 系統控管板企劃書v2.md", "補進舊清單的項目各自標示是哪次上傳新增的"
    assert "auto" in detail["checklists"][1] and detail["checklists"][1]["auto"]["source"] == "附件 系統控管板企劃書.md", "清單本身仍是第一次上傳建立的"

    second = source_of(detail, "系統控管板企劃書v2.md")
    assert second["outcome"] == "added" and second["addedStages"] == ["【系統板】V2-S1 編號規範"] and second["addedItems"] == 3 and second["stageCount"] == 3 and second["itemCount"] == 7
    assert source_of(detail, "系統控管板企劃書.md")["addedItems"] == 4, "第一份的結果還在"
    messages = [item["message"] for item in auto_activities(detail)]
    assert len(messages) == 2 and "1 個大代辦事項、3 個項目" in messages[0] and "【系統板】V2-S1" in messages[0], "每次上傳一筆紀錄，最新的在上面"
    assert len(history_rows(admin_db, card["id"])) == 2


def test_reading_the_same_document_again_changes_nothing(boss, admin_db):
    card = new_card(boss, CARD)
    put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    before = get(boss, card["id"])
    again = boss.post(f"/api/cards/{card['id']}/plan-sync")
    assert again.status_code == 200
    detail = again.json()
    assert state(detail) == state(before) and len(auto_activities(detail)) == 1 and len(history_rows(admin_db, card["id"])) == 1, "沒有新增就不重複建立，也不再寫活動"
    assert source_of(detail, "系統控管板企劃書.md")["outcome"] == "unchanged" and source_of(detail, "系統控管板企劃書.md")["addedItems"] == 0
    twin = put_text(boss, card["id"], "系統控管板企劃書（複本）.md", V1)
    assert state(twin) == state(before), "同一份文件用另一個檔名再上傳，也不會產生重複的代辦事項"


def test_only_new_things_are_added_and_differences_are_only_reported(boss):
    """文件裡刪掉或改名的，卡片不跟著動（不刪、不改名、不勾），只提醒「文件與卡片不同」。"""
    card = new_card(boss, CARD)
    first = put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    assert boss.patch(f"/api/items/{first['checklists'][0]['items'][1]['id']}", json={"done": True}).status_code == 200
    changed = """> 版本：V1 · 簡稱：系統板

## 分期

### V1-S1 各系統進度總覽 改名了

- [ ] V1-S1-01 懸浮分頁欄新增系統板
- [ ] V1-S1-02 這件事改了名字
"""
    detail = put_text(boss, card["id"], "系統控管板企劃書b.md", changed)
    assert state(detail)[0] == ("【系統板】V1-S1 各系統進度總覽", [("V1-S1-01 懸浮分頁欄新增系統板", False), ("V1-S1-02 從中央 IAM 建立系統主卡", True)]), "名稱與勾選都沒有被改"
    assert [item["title"] for item in detail["checklists"]] == ["【系統板】V1-S1 各系統進度總覽", "【系統板】V1-S2 唯讀版本對帳"], "文件裡沒有的 V1-S2 沒有被刪"
    source = source_of(detail, "企劃書b.md")
    assert source["outcome"] == "unchanged"
    text = "\n".join(item["text"] for item in source["notices"])
    assert "階段名稱文件寫「各系統進度總覽 改名了」" in text and "V1-S1-02" in text and "名稱文件與卡片不同" in text
    assert "卡片有 V1-S2 唯讀版本對帳，文件裡沒有" in text and "卡片沒有改動" in text


def test_checklists_made_by_hand_with_the_naming_rule_count_as_existing(boss):
    card = new_card(boss, CARD)
    made = boss.post(f"/api/cards/{card['id']}/checklists", json={"title": "【系統板】V1-S1 手動建的"}).json()["checklists"][0]["id"]
    boss.post(f"/api/checklists/{made}/items", json={"text": "V1-S1-01 手動建的事項"})
    boss.post(f"/api/checklists/{made}/items", json={"text": "另外加的備註"})
    detail = put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    assert state(detail) == [
        ("【系統板】V1-S1 手動建的", [("V1-S1-01 手動建的事項", False), ("另外加的備註", False), ("V1-S1-02 從中央 IAM 建立系統主卡", False)]),
        ("【系統板】V1-S2 唯讀版本對帳", [("V1-S2-01 自動取得 Git 版本", False), ("V1-S2-02 取得 VM 版本", False)]),
    ], "手動建的清單與項目照規則命名就算已經有：只補沒有的，沒有重複"
    assert "auto" not in detail["checklists"][0] and detail["checklists"][0]["items"][0].get("auto") is None, "人工建立的沒有「由系統新增」標示"
    assert "auto" in detail["checklists"][0]["items"][2] and "auto" in detail["checklists"][1]


# ── 兩份簡稱不同的企劃書同一張卡片 ───────────────────────────────────────

def test_two_plans_with_different_shortnames_on_one_card_do_not_mix(boss):
    card = new_card(boss, CARD)
    put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    detail = put_text(boss, card["id"], "個人版企劃書.md", PERSONAL)
    assert [item["title"] for item in detail["checklists"]] == [
        "【系統板】V1-S1 各系統進度總覽", "【系統板】V1-S2 唯讀版本對帳", "【個人版】V1-S1 負責人欄位"], "編號相同（都有 V1-S1）也各自建立"
    assert state(detail)[2][1] == [("V1-S1-01 卡片多一個負責人欄位", False), ("V1-S1-02 篩選自己的卡片", False)]
    assert [len(item["items"]) for item in detail["checklists"]] == [2, 2, 2]
    again = boss.post(f"/api/cards/{card['id']}/plan-sync").json()
    assert state(again) == state(detail), "各自重新讀取都沒有新增"
    assert source_of(again, "個人版")["shortname"] == "個人版" and source_of(again, "系統控管板")["shortname"] == "系統板"


# ── 讀不到要說清楚 ───────────────────────────────────────────────────────

@pytest.mark.parametrize("name, content, parts", [
    ("舊企劃書.md", "# 舊企劃書\n\n## 分期\n\n### 第一階段：基本功能（已實作）\n- [x] 做完了\n", ("沒有「簡稱", "找不到 V#-S# 編號", "舊企劃書不自動建立")),
    ("沒簡稱企劃書.md", "# 企劃書\n\n## 分期\n\n### V1-S1 階段\n- [ ] V1-S1-01 事項\n", ("沒有「簡稱", "系統不猜")),
    ("沒編號企劃書.md", "# 企劃書\n\n> 版本：V1 · 簡稱：測試\n\n## 分期\n\n### 第一階段\n- [ ] 事項\n", ("找不到 V#-S# 編號",)),
    ("簡稱太短企劃書.md", "> 版本：V1 · 簡稱：板\n\n### V1-S1 階段\n- [ ] V1-S1-01 事項\n", ("二到六個字",)),
])
def test_documents_that_cannot_be_turned_into_todos_say_why(boss, name, content, parts):
    card = new_card(boss, CARD)
    detail = put_text(boss, card["id"], name, content)
    assert detail["checklists"] == [], "沒有簡稱或編號的企劃書，系統不猜、不建"
    source = source_of(detail, name)
    assert source["outcome"] == "unnumbered" and all(part in source["reason"] for part in parts), source["reason"]
    assert auto_activities(detail) == [] and detail["planSync"]["eligible"] is True


def test_an_attachment_that_cannot_be_read_says_so(boss):
    card = new_card(boss, CARD)
    detail = put_text(boss, card["id"], "舊版企劃書.doc", b"\xd0\xcf\x11\xe0" + b"0" * 50)
    source = source_of(detail, "舊版企劃書.doc")
    assert detail["checklists"] == [] and source["outcome"] == "unreadable" and "讀不了這份附件" in source["reason"] and "舊版" in source["reason"], source["reason"]


def test_problems_inside_a_readable_document_are_listed_with_what_was_built(boss):
    text = V1 + "\n- [ ] V1-S9-01 放錯地方的事項\n- [ ] 沒有編號的待辦\n"
    detail = put_text(boss, new_card(boss, CARD)["id"], "系統控管板企劃書.md", text)
    source = source_of(detail, "系統控管板企劃書.md")
    assert source["outcome"] == "added" and len(detail["checklists"]) == 2
    problems = "\n".join(item["text"] for item in source["notices"] if item["kind"] == "doc_problem")
    assert "V1-S9-01 放在 V1-S2 底下" in problems and "V1-S2 底下有 1 條待辦沒有寫編號" in problems, "讀得出來但有問題的地方逐條說明"


def test_a_card_that_matches_no_system_says_so_and_builds_after_it_is_fixed(boss):
    card = new_card(boss, "週會紀錄")
    detail = put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    source = source_of(detail, "系統控管板企劃書.md")
    assert detail["checklists"] == [] and source["outcome"] == "no_system" and "稱呼" in source["reason"] and "重新讀取企劃書" in source["reason"] and source["shortname"] == "系統板"
    assert boss.patch(f"/api/cards/{card['id']}", json={"title": "管理部 TODO | 管理部"}).status_code == 200
    fixed = boss.post(f"/api/cards/{card['id']}/plan-sync").json()
    assert len(fixed["checklists"]) == 2 and source_of(fixed, "系統控管板企劃書.md")["outcome"] == "added", "卡片對得到系統之後按「重新讀取企劃書」就建好"


def test_an_alias_added_on_the_system_board_makes_a_card_belong_to_the_system(boss, fake_iam):
    boss.get("/api/systems")
    assert boss.put("/api/systems/todo/aliases", json={"aliases": ["管理部開發版"]}).status_code == 200
    card = new_card(boss, "管理部開發版")
    assert len(put_text(boss, card["id"], "系統控管板企劃書.md", V1)["checklists"]) == 2


def test_archived_systems_do_not_count(boss, fake_iam):
    """中央 IAM 不再登記的系統只封存；它的稱呼不再把卡片對給它。"""
    boss.get("/api/systems")
    fake_iam.systems = [item for item in fake_iam.systems if item["client_id"] != "todo"]
    assert boss.post("/api/systems/sync").json()["systems"] and "todo" not in [item["clientId"] for item in boss.get("/api/systems").json()["systems"]]
    detail = put_text(boss, new_card(boss, CARD)["id"], "系統控管板企劃書.md", V1)
    assert detail["checklists"] == [] and source_of(detail, "系統控管板企劃書.md")["outcome"] == "no_system"


# ── 哪些東西會被讀 ───────────────────────────────────────────────────────

def test_only_plan_attachments_are_read_and_plain_descriptions_are_ignored(boss):
    card = new_card(boss, CARD)
    for name in ("筆記.md", "畫面.png"):
        detail = put_text(boss, card["id"], name, V1)
    assert detail["checklists"] == [] and detail["planSync"] == {"sources": [], "eligible": False}, "檔名沒有「企劃書」「企劃案」的附件不讀、也不留紀錄"
    assert boss.patch(f"/api/cards/{card['id']}", json={"description": "今天要開會，討論 V1 的事。"}).json()["planSync"]["sources"] == [], "不像企劃書的說明什麼都不做"


def test_a_plan_pasted_in_the_card_description_builds_the_todos_too(boss, admin_db):
    card = new_card(boss, CARD)
    detail = boss.patch(f"/api/cards/{card['id']}", json={"description": V1}).json()
    assert len(detail["checklists"]) == 2 and detail["checklists"][0]["auto"]["source"] == "卡片說明"
    source = source_of(detail, "卡片說明")
    assert source["key"] == "description" and source["outcome"] == "added" and source["addedItems"] == 4
    [activity] = auto_activities(detail)
    assert "卡片說明" in activity["message"]
    again = boss.patch(f"/api/cards/{card['id']}", json={"description": V1 + "\n補一段說明。\n"}).json()
    assert state(again) == state(detail) and source_of(again, "卡片說明")["outcome"] == "unchanged" and len(auto_activities(again)) == 1
    grown = boss.patch(f"/api/cards/{card['id']}", json={"description": V2}).json()
    assert len(grown["checklists"]) == 3 and len(grown["checklists"][1]["items"]) == 3, "改了說明（企劃書升版）就只補新的"


def test_a_card_titled_as_a_plan_reads_its_whole_content_even_without_the_word_in_the_filename(boss):
    card = new_card(boss, "TODO系統 企劃書")
    detail = put_text(boss, card["id"], "最新版.md", V1)
    assert len(detail["checklists"]) == 2, "標題有企劃書的卡片，整張卡片都當企劃書（跟系統板讀文件的規則一致）"


def test_a_failure_while_reading_never_fails_the_upload(boss, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("壞掉了")

    monkeypatch.setattr(plan_sync, "_run_source", broken)
    card = new_card(boss, CARD)
    response = upload(boss, card["id"], "系統控管板企劃書.md", V1.encode())
    assert response.status_code == 201, "附件本身已經上傳成功，讀取出錯只記在這個來源的結果上"
    source = source_of(response.json(), "系統控管板企劃書.md")
    assert source["outcome"] == "error" and "未預期的錯誤" in source["reason"] and response.json()["checklists"] == []
    monkeypatch.undo()
    assert len(boss.post(f"/api/cards/{card['id']}/plan-sync").json()["checklists"]) == 2, "修好之後重新讀取就建好"


def test_a_document_that_is_too_long_says_only_the_first_part_was_read(boss, monkeypatch):
    monkeypatch.setattr(attachment_text, "MAX_TEXT", 150)
    detail = put_text(boss, new_card(boss, CARD)["id"], "系統控管板企劃書.md", V1)
    assert any("文件太長" in item["text"] for item in source_of(detail, "系統控管板企劃書.md")["notices"]), "被截掉的文件不默默少建"


def test_long_names_are_clipped_to_what_the_database_allows(boss):
    text = f"> 版本：V1 · 簡稱：長名\n\n### V1-S1 {'階' * 300}\n- [ ] V1-S1-01 {'事' * 900}\n"
    detail = put_text(boss, new_card(boss, CARD)["id"], "長名企劃書.md", text)
    [checklist] = detail["checklists"]
    assert len(checklist["title"]) <= 100 and checklist["title"].startswith("【長名】V1-S1 階") and len(checklist["items"][0]["text"]) <= 500


def test_cancelled_marks_in_the_document_are_carried_into_the_names(boss):
    text = "> 版本：V1 · 簡稱：測試\n\n### V1-S1 第一階段\n- [ ] V1-S1-01 保留的\n- [ ] V1-S1-02 舊做法（取消）\n\n### V1-S2 舊階段（已由 V2-S1 取代）\n- [ ] V1-S2-01 沒意義了\n"
    detail = put_text(boss, new_card(boss, CARD)["id"], "測試企劃書.md", text)
    assert [item["title"] for item in detail["checklists"]] == ["【測試】V1-S1 第一階段", "【測試】V1-S2 舊階段（已由 V2-S1 取代）"], "標題括號裡不是狀態用語的（取代）留在名稱裡，系統板據此不算未完成"
    assert detail["checklists"][0]["items"][1]["text"] == "V1-S1-02 舊做法（取消）"


# ── 附件、卡片被刪 ───────────────────────────────────────────────────────

def test_deleting_the_attachment_removes_its_result_but_keeps_the_todos(boss):
    card = new_card(boss, CARD)
    detail = put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    attachment = detail["attachments"][0]["id"]
    after = boss.delete(f"/api/attachments/{attachment}").json()
    assert after["planSync"]["sources"] == [] and len(after["checklists"]) == 2, "只新增、不刪：附件刪了，已經建好的代辦事項還在"


def test_deleting_the_card_removes_its_results(boss, admin_db):
    card = new_card(boss, CARD)
    put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    assert boss.delete(f"/api/cards/{card['id']}").status_code == 200
    cur = admin_db.cursor()
    cur.execute(f"SELECT count(*) FROM {TEST_SCHEMA}.plan_sync_sources")
    assert cur.fetchone()[0] == 0


# ── 權限 ─────────────────────────────────────────────────────────────────

def test_only_the_admin_team_can_re_read_and_see_the_results(boss, viewer, anonymous):
    card = new_card(boss, CARD)
    put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    assert viewer.post(f"/api/cards/{card['id']}/plan-sync").status_code == 403
    assert anonymous.post(f"/api/cards/{card['id']}/plan-sync").status_code in (401, 403)
    assert boss.post("/api/cards/999999/plan-sync").status_code == 404
    seen = viewer.get(f"/api/cards/{card['id']}")
    assert seen.status_code == 200 and seen.json()["planSync"] is None, "一般同仁看得到卡片，但看不到企劃書讀取結果"
    assert viewer.post(f"/api/cards/{card['id']}/attachments", params={"name": "x企劃書.md"}, content=V1.encode()).status_code == 403


def test_the_cache_is_warm_after_the_upload_reads_the_file(boss, monkeypatch):
    plan_cards.clear_cache()
    calls = []
    original = attachment_text.extract
    monkeypatch.setattr(attachment_text, "extract", lambda *args, **kwargs: calls.append(args[0]) or original(*args, **kwargs))
    card = new_card(boss, CARD)
    put_text(boss, card["id"], "系統控管板企劃書.md", V1)
    boss.post(f"/api/cards/{card['id']}/plan-sync")
    assert calls == ["系統控管板企劃書.md"], "附件內容不會變：上傳時讀一次，之後重新讀取與系統板都用快取"
