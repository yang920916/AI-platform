"""企劃書進度（V2）的前端：跑的是真正的 systems-plan.js、systems-overview.js、systems-detail.js、card-plan.js、card-checklists.js
（Node 裡只有 DOM 與 fetch 是最小的替身）。重點：系統板依卡片的企劃書進度（每份簡稱一塊、各階段狀態與完成數、整份完成比例、下一件、來源標示「依卡片」「依文件標示」、
所有版本依 V 排列而且完成的舊版本收合、使用者自己展開的維持、不一致只提醒）、總覽卡片上每份企劃書一行（簡稱、比例、下一件）、
卡片視窗的企劃書讀取結果（新增了什麼、沒新增、讀不到的原因都說清楚）與「由系統依企劃書新增」的標示、所有文字都是純文字。"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SYSTEM_DIR = Path(__file__).resolve().parents[1]
JS_DIR = SYSTEM_DIR / "backend" / "static" / "js"
HARNESS = Path(__file__).resolve().parent / "js"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="沒有 node，略過企劃書進度前端測試")


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("plan_ui")
    (tmp_path / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    for source in JS_DIR.glob("*.js"):
        shutil.copy(source, tmp_path / source.name)
    for name in ("report_dom_shim.mjs", "run_plan_ui.mjs"):
        shutil.copy(HARNESS / name, tmp_path / name)
    done = subprocess.run(["node", "run_plan_ui.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@needs_node
def test_a_card_plan_shows_stages_percent_next_item_and_where_it_came_from(result):
    plan = result["cardPlan"]
    assert plan["plan"] == "系統板" and plan["percent"] == "60%" and plan["title"] == "【系統板】依卡片" and plan["chip"] == [["sy-src by-card", "依卡片"]], "每份企劃書一塊，標示來源「依卡片」"
    assert plan["line"] == "已勾 6／10 項，已完成 3／5 階段，進行中 1，1 個階段已取消或被取代（不計入）", "完成比例＝已勾小事項 ÷ 全部小事項；已取消的階段不計入"
    assert plan["source"] == "依卡片 1 份" and plan["noDocs"] == 0, "簡稱相同的文件併進來對照，不再單獨列出"
    assert plan["segs"] == ["seg done", "seg done", "seg done", "seg doing", "seg todo", "seg cancelled"], "一個階段一格（所有版本依序）"
    assert plan["next"].startswith("下一件") and "V2-S2-02 企劃書進度改以卡片為準" in plan["next"] and plan["next"].endswith("V2-S2"), "下一件：編號與名稱，以及它在哪個階段"
    assert plan["rows"] == [
        ["V1-S1", "done", "V1-S1 各系統進度總覽2／2 項", "已完成"], ["V1-S2", "done", "V1-S2 唯讀版本對帳2／2 項", "已完成"], ["V2-S1", "done", "V2-S1 編號規範1／1 項", "已完成"],
        ["V2-S2", "doing", "V2-S2 依卡片代辦事項算進度1／3 項 · 下一件：V2-S2-02 企劃書進度改以卡片為準", "進行中"],
        ["V2-S3", "todo", "V2-S3 上傳自動新增0／2 項", "未開始"], ["V2-S4", "cancelled", "V2-S4 舊的回填不計入", "已取消"]], "每個階段：狀態與已勾／全部；進行中的階段列出它的下一件"
    assert plan["rowLink"] == "/?board=1&card=7" and plan["docSourceLinks"] == ["/?board=1&card=7"], "階段與來源都連到卡片，可以直接去勾選"
    assert plan["docSource"] == "來源：卡片「TODO系統 | 管理部」；文件「系統控管板企劃書」（V2）只用來對照"


@needs_node
def test_versions_are_listed_in_order_and_finished_old_versions_are_collapsed(result):
    plan = result["cardPlan"]
    assert plan["versions"] == [["1", "true", False, "2／2 階段 · 4／4 項", 1], ["2", "false", True, "1／3 階段 · 2／6 項", 0]], "全部完成的舊版本（V1）收合、標示已全部完成；沒做完的（V2）保持展開"
    assert result["collapse"]["rule"] == [True, False, False, False], "只有「全部完成而且不是最新版本」才收合"
    assert result["collapse"]["allDoneLatest"] == [["false", True]], "最新版本就算全部完成也展開"
    assert result["keepsChoice"] == [True, True], "使用者自己展開了收合的舊版本，重畫之後維持"
    assert result["backToDefault"] == [False, True], "自己又收回去，就回到預設"


@needs_node
def test_version_badges_match_the_card_for_both_progress_sources(result):
    chips = result["versionChips"]
    assert [name for name, _ in chips["versions"]] == ["V1-系統板", "V2-系統板"]
    assert chips["versions"][0][1] != chips["versions"][1][1]
    assert chips["versions"][1] == chips["card"] == chips["document"]


@needs_node
def test_differences_with_the_document_are_listed_as_reminders_only(result):
    plan = result["cardPlan"]
    assert len(plan["notices"]) == 1 and "卡片與文件不一致" in plan["notices"][0] and "系統只提醒，不會自動修改任何一邊" in plan["notices"][0]
    assert "V1-S2：文件寫「已完成」，卡片還有 1 項沒勾" in plan["notices"][0] and plan["noticeKinds"] == ["status", "card_only"]


@needs_node
def test_the_tab_number_follows_the_card_plans_and_documents_only_plans_are_labelled(result):
    assert result["summary"]["cards"] == {"total": 5, "done": 3, "doing": 1, "todo": 1, "unmarked": 0, "percent": 60, "fromCards": True}, "分頁旁的小數字：以卡片為準（已取消的階段不計）"
    assert result["summary"]["docsOnly"]["percent"] == 50 and result["summary"]["empty"] is None, "沒有卡片代辦事項就照文件；沒有小事項不顯示 0%"
    assert result["summary"]["has"] == [False, False, False, True, True]
    assert result["detail"]["tab"] == "目前進度60%" and result["detail"]["blocks"] == ["企劃書進度", "還沒完成"] and result["detail"]["cardPlans"] == 1
    assert result["docOnly"]["chip"] == ["依文件標示"] and result["docOnly"]["source"] == "來源：1 份企劃書（開發版 0 份、repo 1 份）"


@needs_node
def test_two_plans_documents_without_card_todos_and_unlabelled_lists_are_all_told(result):
    mixed = result["mixed"]
    assert mixed["groups"] == [["系統板", "60%"], ["個人版", "—"]], "兩份簡稱不同的企劃書各一塊；算不出比例就放破折號，不顯示 0%"
    assert mixed["source"] == "依卡片 2 份；依文件標示 1 份（卡片上還沒有對應的代辦事項）"
    assert mixed["docChips"] == [["sy-src by-doc", "依文件標示"]] and "卡片上還沒有對應的代辦事項" in mixed["hint"], "沒有對應代辦事項的文件標示「依文件標示」，並說明怎麼讓它變成依卡片"
    assert mixed["problems"] == ["V1-S2 底下沒有小事項（V#-S#-##）"]
    assert len(mixed["unlabelled"]) == 1 and "沒有【簡稱】" in mixed["unlabelled"][0] and "V1-S1 沒有簡稱" in mixed["unlabelled"][0]
    assert mixed["skipped"] == ["讀不了這份附件：掃描.pdf（沒有文字層），在卡片「TODO系統 | 管理部」"], "讀不了的附件照舊列出"
    assert mixed["noNext"] == "" and mixed["emptyStageCount"] == "V1-S1 負責人欄位沒有小事項" and mixed["secondPct"] == "—"
    assert result["errorWithCards"] is True, "卡片上的企劃書讀得到：repo 讀不到只是提醒，不會變成「讀不到企劃書」"
    assert "沒有找到這個系統的企劃書" in result["emptyHint"] and "自動新增代辦事項" in result["emptyHint"], "完全沒有時，說明怎麼做才會出現"
    assert result["evil"] == {"raw": False, "escaped": True}, "簡稱、階段名稱、提醒都是純文字"


@needs_node
def test_overview_cards_carry_each_plans_percent_and_next_item(result):
    overview = result["overview"]
    assert overview["one"] == ["企劃書系統板60%6／10下一件 V2-S2-02 企劃書進度改以卡片為準"] and overview["tag"] == "企劃書"
    assert overview["oneNext"] == "下一件 V2-S2-02 企劃書進度改以卡片為準", "總覽卡片：下一個還沒完成的事項（編號與名稱）"
    assert overview["manyRows"] == [["甲", "50%", "下一件 V1-S1-02 乙"], ["乙", "100%", "所有事項都做完了"]] and overview["manyMore"] == ["還有 1 份企劃書"] and overview["preview"] == 2, "最多兩份，其餘「還有 N 份」"
    assert overview["archived"] == 0 and overview["none"] == 0, "封存的、沒有企劃書的系統不多這一塊"
    assert overview["helpers"] == [0, "所有事項都做完了", "還沒有小事項", "臨時補的事"]
    assert overview["search"] == [True, True, False], "搜尋找得到簡稱與下一件的名稱"


@needs_node
def test_the_card_window_tells_what_was_read_and_why_something_was_not(result):
    section = result["cardPlanSection"]
    assert section["sources"] == [
        ["added", "plan-source ok", "✓", "新增了 2 個大代辦事項、4 個項目"],
        ["unchanged", "plan-source ok", "✓", "文件上的 2 個階段、4 個項目，卡片上都已經有了，沒有新增"],
        ["unreadable", "plan-source warn", "!", "讀不了這份附件：舊版 Office 格式（.doc）讀不了。沒有建立代辦事項；換成文字版再上傳。"],
        ["no_system", "plan-source warn", "!", "這張卡片的標題或標籤對不到任何系統的稱呼，所以沒有建立代辦事項。"],
        ["added", "plan-source ok", "✓", "有 2 個新事項補進了卡片上現有的大代辦事項"]], "每個來源最近一次的結果：新增了什麼；讀不到的原因說清楚（不是默默略過）"
    assert section["added"] == ["【系統板】V1-S1 各系統進度總覽【系統板】V1-S2 唯讀版本對帳"] and section["sub"] == ["對到的系統：管理部 TODO"] * 3
    assert section["notes"][0][0] == "difference" and "文件與卡片不同（系統不會自動修改，請人確認）" in section["notes"][0][1] and "卡片沒有改動" in section["notes"][0][1]
    assert section["notes"][1][0] == "problem" and "編號對不上階段" in section["notes"][1][1] and section["who"][0].startswith("管理部主管 · 2026"), "文件與卡片的差異、文件裡讀不準的地方分開列；每個來源標示誰讀的、什麼時候"
    assert section["buttons"] == ["重新讀取企劃書", "建成規劃中的系統"] and section["head"].startswith("企劃書代辦事項") and "不用重新上傳企劃書" in section["hint"][0]
    assert "還沒有讀過" in result["neverRead"]["hint"] and result["neverRead"]["button"] == ["重新讀取企劃書"], "有企劃書但還沒讀過：說明並給按鈕"
    assert result["hidden"] == [True, True, True, True], "不是管理部（沒有讀取結果）、或沒有任何企劃書來源的卡片，不顯示這一區"
    assert result["viewer"]["buttons"] == 0, "唯讀的人看得到結果，但沒有重新讀取的按鈕"
    assert result["outcomeText"][3:] == ["沒有簡稱", "沒有建立代辦事項"] and result["reread"] == [["POST", "/api/cards/5/plan-sync"]], "按「重新讀取企劃書」只呼叫一個 API"


@needs_node
def test_auto_added_lists_and_items_are_marked_and_manual_ones_are_not(result):
    marks = result["marks"]
    assert marks["badges"] == [["由系統依企劃書新增"], [], []], "只有系統新增的清單有標示，人工建立的沒有"
    assert "管理部主管上傳「附件 系統控管板企劃書.md」時新增" in marks["badgeTitle"], "滑上去看得到誰上傳、哪個檔案"
    assert [len(item) for item in marks["dots"]] == [1, 0, 1], "項目只在跟所屬清單不是同一次新增的才加小標示（升版後補進去的新事項），不是每一列都有"
    assert marks["dots"][0][0][0] == "系統新增" and "附件 v2.md" in marks["dots"][0][0][1]


@needs_node
def test_the_plan_block_lives_in_the_comment_panels_details_view(result):
    """「企劃書代辦事項」是詳細情況：右邊「留言與活動」按「顯示詳情」才出現，不在卡片左邊的內容裡。"""
    details = result["feedDetails"]
    assert details["hiddenHasPlan"] == 0 and details["shownHasPlan"] == 1 and details["shownTitle"] == "企劃書代辦事項"
    assert "企劃書代辦事項" in details["hiddenEmpty"], "有企劃書的卡片，空的留言區要提示詳情裡看得到讀取結果"
    assert details["plainEmpty"] == "還沒有留言。按「顯示詳情」可以看到卡片的所有異動紀錄。" and details["plainShownHasPlan"] == 0, "沒有企劃書的卡片不會多出這一塊"


@needs_node
def test_a_card_that_matches_no_system_can_be_turned_into_a_planned_system_by_an_admin(result):
    """先有企劃書、再做系統：對不到系統時，管理部確認名稱後建成規劃中的系統，建好就重新讀取企劃書，代辦事項當場建出來。"""
    no_system = result["noSystem"]
    assert no_system["buttons"] == ["重新讀取企劃書", "建成規劃中的系統"] and no_system["viewerButtons"] == [], "只有管理部看得到這個按鈕"
    assert no_system["readableSourceButtons"] == ["重新讀取企劃書"], "讀得到、對得到系統的來源不會多出這個按鈕"
    assert no_system["dialog"]["opened"] is True and no_system["dialog"]["name"] == "額度監控子系統", "名稱預設取卡片標題「｜」前面的部分，只是預設值"
    assert "額度監控子系統 | 管理部" in no_system["dialog"]["note"]
    assert no_system["after"]["requests"][:2] == [["POST", "/api/systems/planned", "額度監控子系統"], ["POST", "/api/cards/5/plan-sync", None]], "先建立，再重新讀取這張卡片的企劃書"
    assert no_system["after"]["closed"] is True
