"""企劃書檔名規範（系統板 V4）：「系統名v版本-主要功能.md」，例如 RAG子系統v3-獨立化優化.md。

使用者的需求：企劃書檔名統一（主要功能寫在後面），版本與簡稱一眼看得出來。重點：
  * 符合規範的附件，檔名不寫「企劃書」也當企劃書讀（卡片自動新增代辦事項、系統板的企劃書文件）；舊檔名照舊；
  * 檔名像規範、內容卻不是企劃書（沒有簡稱也沒有編號階段）：不是企劃書，不留「讀不到」的紀錄，系統板也不列；
  * 檔名寫的版本或簡稱跟文件開頭不一致：只提醒，一律以文件為準；舊檔名不核對；
  * 版本號是這個系統共用的流水號：同一張卡片上，新檔名的版本號已經被別的簡稱用過就提醒（只提醒，不擋；舊檔名不吵）。
測真正的解析函式與真正的 API、真正的資料庫（真的 migration 與最小權限帳號）。
"""

import pytest

from backend import plan_cards, plan_numbering
from tests.conftest import new_card
from tests.test_plan_sync import CARD, get, put_text, source_of, state

DOC = """# {title}

> 版本：V{v} · 簡稱：{short} · 2026-11-25

## 分期

### V{v}-S1 第一階段（未開始）

- [ ] V{v}-S1-01 第一件事
- [ ] V{v}-S1-02 第二件事
"""


def doc(v, short, title="企劃書"):
    return DOC.format(v=v, short=short, title=title)


@pytest.fixture(autouse=True)
def fresh_cache():
    plan_cards.clear_cache()
    yield
    plan_cards.clear_cache()


def notice_texts(detail, label_part, kind=None):
    return [item["text"] for item in source_of(detail, label_part)["notices"] if kind is None or item["kind"] == kind]


# ── 檔名怎麼解讀（真正的函式）────────────────────────────────────────────

@pytest.mark.parametrize("name, expected", [
    ("RAG子系統v1-獨立化.md", {"system": "RAG子系統", "v": 1, "short": "獨立化"}),
    ("RAG子系統v2-部門權限.md", {"system": "RAG子系統", "v": 2, "short": "部門權限"}),
    ("RAG子系統v3-獨立化優化.md", {"system": "RAG子系統", "v": 3, "short": "獨立化優化"}),
    ("RAG-v2-部門權限.docx", {"system": "RAG", "v": 2, "short": "部門權限"}),
    ("管理部TODO系統V12－資料交換.pdf", {"system": "管理部TODO系統", "v": 12, "short": "資料交換"}),
])
def test_a_name_in_the_convention_is_read_as_system_version_and_short_name(name, expected):
    assert plan_numbering.parse_plan_filename(name) == expected


@pytest.mark.parametrize("name", [
    "RAG子系統獨立化企劃書.md",          # 舊檔名
    "RAG知識庫部門權限管理企劃書v2.md",    # 舊檔名：版本後面沒有「-簡稱」
    "RAG子系統v3-獨立化優化企劃書.md",     # 簡稱超過六個字：不是規範的寫法（靠「企劃書」用語照舊讀）
    "RAG子系統v3-獨.md",                # 簡稱不到兩個字
    "v3-獨立化.md",                    # 沒有系統名
    "RAG子系統v3-獨立化優化 (1).md",      # 瀏覽器加的重複編號：不猜
    "RAG子系統v3-獨立化優化.png",         # 讀不了的類型
    "", "報價單",
])
def test_anything_else_is_not_in_the_convention(name):
    assert plan_numbering.parse_plan_filename(name) is None


def test_the_convention_alone_makes_a_filename_look_like_a_proposal():
    assert plan_cards.is_plan_filename("RAG子系統v3-獨立化優化.md") and plan_cards.only_by_naming("RAG子系統v3-獨立化優化.md")
    assert plan_cards.is_plan_filename("RAG子系統獨立化企劃書.md") and not plan_cards.only_by_naming("RAG子系統獨立化企劃書.md"), "有企劃書用語的照舊"
    assert not plan_cards.is_plan_filename("報價單.pdf")
    assert not plan_cards.only_by_naming("RAG子系統v3-獨立化優化企劃書.md"), "名稱有「企劃書」就是舊規則認得的，不是只靠命名"


# ── 傳上去讀得到 ─────────────────────────────────────────────────────────

def test_a_conventionally_named_file_is_read_even_without_the_word_proposal(boss):
    card = new_card(boss, CARD)
    detail = put_text(boss, card["id"], "系統板v4-版本色塊.md", doc(4, "版本色塊"))
    assert [title for title, _ in state(detail)] == ["【版本色塊】V4-S1 第一階段"]
    source = source_of(detail, "系統板v4-版本色塊.md")
    assert source["outcome"] == "added" and source["shortname"] == "版本色塊" and source["notices"] == [], "檔名與文件一致：沒有任何提醒"
    assert detail["planSync"]["eligible"] is True


def test_the_system_board_reads_a_conventionally_named_file_too(boss, fake_iam):
    assert boss.get("/api/systems").status_code == 200
    card = new_card(boss, CARD)
    put_text(boss, card["id"], "系統板v4-版本色塊.md", doc(4, "版本色塊"))
    response = boss.get("/api/systems/todo")
    assert response.status_code == 200, response.text
    plan = response.json()["plan"]
    assert [item["short"] for item in plan["cardPlans"]] == ["版本色塊"]
    source = plan["cardPlans"][0]["document"]["source"]
    assert source["kind"] == "attachment" and source["filename"] == "系統板v4-版本色塊.md"


def test_attachments_with_the_same_document_title_and_different_functions_keep_their_sources(boss, fake_iam):
    assert boss.get("/api/systems").status_code == 200
    card = new_card(boss, CARD)
    put_text(boss, card["id"], "系統板v1-獨立化.md", doc(1, "獨立化"))
    put_text(boss, card["id"], "系統板v2-部門權限.md", doc(2, "部門權限"))

    response = boss.get("/api/systems/todo")
    assert response.status_code == 200, response.text
    assert {item["short"]: item["document"]["source"]["filename"] for item in response.json()["plan"]["cardPlans"]} == {
        "獨立化": "系統板v1-獨立化.md", "部門權限": "系統板v2-部門權限.md",
    }


def test_old_names_are_read_exactly_as_before_and_never_checked(boss):
    card = new_card(boss, CARD)
    detail = put_text(boss, card["id"], "系統控管板企劃書v3.md", doc(4, "版本色塊"))  # 舊檔名寫 v3、文件寫 V4：舊檔名不核對
    source = source_of(detail, "系統控管板企劃書v3.md")
    assert source["outcome"] == "added" and source["notices"] == []


# ── 名字像、內容不是 ─────────────────────────────────────────────────────

@pytest.mark.parametrize("title", [CARD, f"{CARD} 企劃書"])
def test_a_file_that_only_looks_like_the_convention_but_is_not_a_proposal_is_ignored(boss, fake_iam, title):
    assert boss.get("/api/systems").status_code == 200
    card = new_card(boss, title)
    detail = put_text(boss, card["id"], "報價v2-最終版.md", "# 報價\n\n單價 100 元，數量 3。\n")
    assert detail["planSync"]["sources"] == [] and state(detail) == [], "不是企劃書：沒有新增、也沒有留下「讀不到」的紀錄"
    again = boss.post(f"/api/cards/{card['id']}/plan-sync", json={})
    assert again.status_code == 200 and get(boss, card["id"])["planSync"]["sources"] == [], "重新讀取也一樣"
    response = boss.get("/api/systems/todo")
    assert response.status_code == 200, response.text
    plan = response.json()["plan"]
    assert not any("報價" in str(item) for item in plan.get("documents", [])) and not plan.get("skipped"), "系統板也不把它當企劃書、不列成讀不到"


def test_a_conventionally_named_file_that_has_a_header_but_no_stages_is_still_reported(boss):
    card = new_card(boss, CARD)
    detail = put_text(boss, card["id"], "系統板v5-新想法.md", "# 想法\n\n版本：V5 · 簡稱：新想法\n\n還沒有階段。\n")
    source = source_of(detail, "系統板v5-新想法.md")
    assert source["outcome"] == "unnumbered" and "V#-S#" in source["reason"], "看起來是企劃書（有簡稱與版本）但沒有編號階段：照舊說明原因，不默默略過"


# ── 檔名與文件不一致 ─────────────────────────────────────────────────────

def test_a_filename_that_disagrees_with_the_document_is_reported_and_the_document_wins(boss):
    card = new_card(boss, CARD)
    detail = put_text(boss, card["id"], "系統板v3-版本色塊.md", doc(4, "版本色塊"))
    assert [title for title, _ in state(detail)] == ["【版本色塊】V4-S1 第一階段"], "一律以文件裡寫的為準"
    texts = notice_texts(detail, "系統板v3-版本色塊.md", "doc_problem")
    assert len(texts) == 1 and "檔名寫的是 v3" in texts[0] and "版本：V4" in texts[0] and "以文件裡寫的為準" in texts[0]


def test_a_different_short_name_in_the_filename_is_reported(boss):
    card = new_card(boss, CARD)
    detail = put_text(boss, card["id"], "系統板v4-色塊命名.md", doc(4, "版本色塊"))
    texts = notice_texts(detail, "系統板v4-色塊命名.md", "doc_problem")
    assert len(texts) == 1 and "檔名寫的簡稱是「色塊命名」" in texts[0] and "「版本色塊」" in texts[0]


# ── 版本號是共用的流水號 ─────────────────────────────────────────────────

def test_a_version_number_already_used_by_another_function_is_flagged_but_not_blocked(boss):
    card = new_card(boss, CARD)
    put_text(boss, card["id"], "獨立化企劃書.md", doc(2, "獨立化"))          # 舊檔名：V2 已經是「獨立化」
    detail = put_text(boss, card["id"], "系統板v2-部門權限.md", doc(2, "部門權限"))  # 新檔名也用 V2
    assert {title for title, _ in state(detail)} == {"【獨立化】V2-S1 第一階段", "【部門權限】V2-S1 第一階段"}, "只提醒，不擋：清單照常建立"
    texts = notice_texts(detail, "系統板v2-部門權限.md", "difference")
    assert len(texts) == 1 and "V2" in texts[0] and "「獨立化」" in texts[0] and "下一個是 V3" in texts[0]


def test_the_next_free_version_is_named_in_the_reminder(boss):
    card = new_card(boss, CARD)
    put_text(boss, card["id"], "獨立化企劃書.md", doc(1, "獨立化"))
    put_text(boss, card["id"], "部門權限企劃書.md", doc(3, "部門權限"))
    detail = put_text(boss, card["id"], "系統板v1-新功能.md", doc(1, "新功能"))
    texts = notice_texts(detail, "系統板v1-新功能.md", "difference")
    assert len(texts) == 1 and "卡片上目前最大的是 V3，下一個是 V4" in texts[0]


def test_reuploading_the_same_function_and_version_is_not_a_clash(boss):
    card = new_card(boss, CARD)
    put_text(boss, card["id"], "系統板v4-版本色塊.md", doc(4, "版本色塊"))
    detail = put_text(boss, card["id"], "系統板v4-版本色塊.md", doc(4, "版本色塊"))
    assert all(source["notices"] == [] for source in detail["planSync"]["sources"]), "同一份企劃書再傳一次，版本號是自己的，不算撞號"


def test_old_names_do_not_get_clash_reminders(boss):
    card = new_card(boss, CARD)
    put_text(boss, card["id"], "獨立化企劃書.md", doc(1, "獨立化"))
    detail = put_text(boss, card["id"], "部門權限企劃書.md", doc(1, "部門權限"))  # 舊的各功能自己數版本：撞號是歷史，不吵
    assert source_of(detail, "部門權限企劃書.md")["notices"] == []
