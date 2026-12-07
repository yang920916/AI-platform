"""系統板的前端：跑的是真正的 systems-format.js、systems-overview.js、systems-detail.js、systems-history.js、systems-bar.js
（Node 裡只有 DOM 與 fetch 是最小的替身）。重點：畫面沿用「開發紀錄」看板的結構（欄、便條卡片、標籤顏色、大視窗、懸浮切換列）、
欄是「還剩什麼」（有未完成的事／只剩待部署／目前沒有待辦）、每張卡片回答「現在」與「還剩什麼」（最多三條、逾期標出來、來源分卡片與待部署）、
不算分數不排名、自動取得的資料標示來源與多新、來源讀不到時每一塊都說清楚、詳細視窗很安靜（三個分頁：目前進度、系統設置、定位）、
企劃書進度只算文件標示「完成」的階段、系統設置唯讀且標示來源、別名只送自訂的、所有文字都是純文字。日期都是相對今天算的，哪天跑結果都一樣。"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SYSTEM_DIR = Path(__file__).resolve().parents[1]
STATIC = SYSTEM_DIR / "backend" / "static"
JS_DIR = STATIC / "js"
HARNESS = Path(__file__).resolve().parent / "js"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="沒有 node，略過系統板前端測試")


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("systems_ui")
    (tmp_path / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    for source in JS_DIR.glob("*.js"):
        shutil.copy(source, tmp_path / source.name)
    for name in ("report_dom_shim.mjs", "run_systems_ui.mjs"):
        shutil.copy(HARNESS / name, tmp_path / name)
    done = subprocess.run(["node", "run_systems_ui.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@needs_node
def test_dates_are_shown_the_way_people_say_them(result):
    assert result["ago"] == ["今天", "昨天", "5 天前", "13 天前", "2 週前", "5 週前", "2 個月前", "13 個月前", "2 年前"]
    assert result["shortDay"] == ["11/5", "", "", "11/5", "12/31"], "到期日這種「YYYY-MM-DD」是日曆上的一天，不會被時區推到前一天"


@needs_node
def test_columns_are_what_is_left_with_overdue_first_then_newest(result):
    assert result["columnTitles"] == ["規劃中", "有未完成的事", "只剩待部署", "目前沒有待辦", "已封存"]
    assert result["columnOf"] == {"new": "open", "older": "open", "same": "open", "dep": "deploy", "quiet": "clear", "never": "clear", "old": "archived"}
    assert result["grouped"] == {"open": ["older", "new", "same"], "deploy": ["dep"], "clear": ["quiet", "never"]}, \
        "有逾期卡片的排最前面（older），其餘最近更新的在上面（new 比 same 新）；沒勾顯示已封存就沒有那一欄"
    assert result["groupedWithArchived"]["archived"] == ["old"]
    assert result["noScore"] is True, "沒有分數或百分比"


@needs_node
def test_filters(result):
    filters = result["filters"]
    assert filters["maint"] == {"open": [], "deploy": [], "clear": ["quiet"]}
    assert filters["cards"] == {"open": ["older", "new", "same"], "deploy": [], "clear": []}
    assert filters["search"]["open"] == ["new"], "搜尋也找得到最近更新的那句話，前後空白不影響"
    assert filters["searchTag"]["clear"] == ["never"] and filters["searchCode"]["open"] == ["older"], "標籤、代號（不分大小寫）都找得到"
    assert filters["searchRemaining"]["open"] == ["new"] and filters["searchDeploy"]["open"] == ["new"] and filters["searchDeploy"]["deploy"] == [], "還剩的事（卡片標題、待部署項目名稱）也搜得到"


@needs_node
def test_what_is_left_is_sorted_overdue_first_then_due_date_then_undated_then_deploy(result):
    remaining = result["remaining"]
    assert remaining["new"] == ["後天到期", "一週後到期", "沒有到期日的卡片", "淺色主題"], "有到期日的近的先，沒有日期的卡片在後面，待部署最後"
    assert remaining["overdueFirst"] == ["早逾期", "晚逾期", "下週", "沒日期", "部署"], "逾期的先（越早到期越前面）"
    assert remaining["overdue"] == [0, 1] and remaining["none"] == []
    assert result["today"] == [result["today"][0], True, False, False, False], "昨天到期算逾期、今天到期不算、沒有到期日與待部署項目沒有逾期"


@needs_node
def test_cards_say_now_and_what_is_left(result):
    assert result["badges"]["new"] == [] and result["badges"]["quiet"] == [["badge source warn", "維護中"]] and result["badges"]["old"] == [["badge", "已封存"]], "卡片上只剩已封存與維護中兩種徽章"
    assert result["lastLine"][0] == "今天 · 剛修好", "提交說明去掉 feat／fix 這種類型，給人看"
    assert result["lastLine"][1] == {"text": "還沒有更新紀錄", "empty": True} and result["lastLine"][2] == "TODO" and result["lastLine"][3] is True
    assert result["subject"] == [{"type": "feat", "scope": "todo", "text": "新增 X"}, {"type": "fix", "scope": "", "text": "修 Y"}, {"type": "", "scope": "", "text": "Merge branch main"},
                                 {"type": "feat", "scope": "a-b", "text": "大改"}, {"type": "", "scope": "", "text": ""}]
    assert result["tagColors"] == ["blue", "purple", "teal", "gray", "orange"], "標籤顏色：全公司藍、範例紫、示範青、設定灰、其餘（部門）橘"
    board, days = result["board"], result["expectedDays"]
    assert board["lists"] == [["list", "有未完成的事", "3"], ["list", "只剩待部署", "1"], ["list", "目前沒有待辦", "2"]], "沿用看板的 .list／.list-title／.list-count；沒勾顯示已封存就沒有已封存那一欄"
    assert board["hints"] == [True, True, True] and board["cards"] == 6 and board["empty"] == "沒有符合的系統"
    assert board["ordering"] == [["older", "new", "same"], ["dep"], ["quiet", "never"]]
    assert board["chips"] == ["chip blue", "chip orange"], "標籤跟看板卡片一樣是帶顏色的細框小標籤（左邊色帶由它們決定）"
    assert board["last"] == "現在 今天 · 剛修好" and board["noUpdate"] == "還沒有更新紀錄"
    assert board["members"] == 1 and board["noMembers"] == 0, "頭像是進行中卡片的成員，沒有就不畫"
    assert board["badgeClasses"] == [] and board["maintBadge"] == ["維護中"]
    new = board["remain"]["new"]
    assert new["head"] == "還剩 4 項" and new["late"] == [] and new["more"] == "還有 1 項", "總數＝卡片加待部署；只列三條，其餘「還有 N 項」"
    assert new["items"] == [["sy-remain-item k-card", "卡片", "後天到期", [["badge due", days["d2"]]]], ["sy-remain-item k-card", "卡片", "一週後到期", [["badge due", days["d7"]]]],
                            ["sy-remain-item k-card", "卡片", "沒有到期日的卡片", []]], "每一條標出來源（卡片），有到期日就顯示"
    older = board["remain"]["older"]
    assert older["late"] == ["1 項逾期"] and older["items"] == [["sy-remain-item k-card late", "卡片", "已經逾期的卡片", [["badge due late", f"逾期 {days['late6']}"]]]], "逾期標紅（badge due late）"
    dep = board["remain"]["dep"]
    assert dep["head"] == "還剩 2 項" and [item[1] for item in dep["items"]] == ["待部署", "待部署"] and dep["more"] is None
    assert board["remain"]["never"]["cls"] == "sy-remain none" and board["remain"]["never"]["text"] == "沒有未完成的事", "沒有就明說沒有"
    assert board["archivedHasNoRemaining"] == 0, "已封存的系統不列還剩什麼"


@needs_node
def test_cards_open_with_click_and_keyboard_but_not_while_choosing_input_method_characters(result):
    assert result["opened"] == ["new", "new", "new"], "點擊、Enter、空白鍵各一次；輸入法選字中的 Enter 不算（ime.js 的 isSubmitEnter）"


@needs_node
def test_toolbar_shows_sources_and_says_when_one_cannot_be_read(result):
    toolbar = result["toolbar"]
    assert toolbar["noSourcesLine"] is True, "工具列下面不放常駐的資料來源列"
    assert toolbar["head"] == [] and toolbar["everyButton"] == [], "「重新讀取」搬到頂端列標題下面了，工具列裡不再放按鈕或標題"
    assert toolbar["otherControls"] == 0 and toolbar["chips"] == 0 and toolbar["warnings"] == 0, "沒有搜尋、篩選與顯示已封存；來源都讀得到時工具列是空的（畫面上整條收起來）"
    bad = result["toolbarBad"]
    assert bad == {"iam": True, "git": True}, "取不到時說明顯示的是舊資料、Git 與 HANDOFF 讀不到時「只剩待部署」「目前沒有待辦」不一定是真的"
    assert result["evil"] == {"html": False, "escaped": True}, "系統名稱、標籤、最近更新與還剩的事都是純文字"


@needs_node
def test_reload_is_a_pill_under_the_title_like_the_board_page_sync_pill(result):
    pill = result["pill"]
    ok = pill["ok"]
    assert (ok["tag"], ok["cls"], ok["id"], ok["text"], ok["dot"], ok["icon"], ok["disabled"]) == ("button", "sync-pill ok", "sync-pill", "重新讀取", 1, 1, False), "跟看板頁「需求同步」同一種膠囊：顏色點＋重新整理圖示＋文字，綠點＝上次成功"
    assert ok["title"] is True and pill["clicks"] == 1, "上次成功的時間放在提示文字，不佔版面；按一下重新讀取一次"
    assert pill["bad"]["cls"] == "sync-pill bad" and "按一下重試" in pill["bad"]["title"] and "HTTP 500" in pill["bad"]["title"], "上次失敗：紅點，原因在提示文字"
    assert pill["never"]["cls"] == "sync-pill off" and "還沒讀取過" in pill["never"]["title"], "還沒讀過：灰點"
    busy = pill["busy"]
    assert busy["cls"] == "sync-pill ok busy" and busy["text"] == "讀取中…" and busy["disabled"] is True, "讀取中：圖示轉動、不能重複按，顏色點維持原狀態"
    assert pill["noData"] == "sync-pill off", "資料還沒載入時也畫得出來（灰點）"


@needs_node
def test_floating_bar_has_boards_on_the_left_and_the_systems_tab_lit(result):
    bar = result["bar"]
    assert bar["links"] == [["/?board=1", False], ["/?board=2", False], ["/systems", True]]
    assert bar["titles"][1] == "開會與議程（僅管理部）" and bar["solo"] == 1, "看板清單取不到時只剩系統板"


@needs_node
def test_detail_is_a_quiet_card_modal_with_three_tabs(result):
    detail, tabs = result["detail"], result["tabs"]
    assert detail["isModal"] is True and detail["pill"] == "有未完成的事"
    assert detail["ribbonChips"] == ["chip blue", "chip orange"], "視窗頂端的色帶跟卡片同一組顏色"
    assert detail["lead"].startswith("現在　昨天 · 修正逐字稿") and "Git" in detail["lead"], "「現在」那一句也把提交類型去掉"
    assert tabs["labels"] == ["目前進度50%", "系統設置", "定位3"] and tabs["selected"] == ["true", "false", "false"], "三個分頁，預設在目前進度；分頁旁的小數字是企劃書進度與定位到的卡片數"
    assert tabs["roles"] == ["tab", "tab", "tab"] and tabs["list"] == "tablist" and tabs["panelRole"] == "tabpanel" and tabs["panel"] == "progress"
    assert tabs["twoColumns"] is True, "只有目前進度有右邊的最近完成"
    assert detail["blocks"] == ["企劃書進度", "還沒完成　3 項", "目前狀態"], "目前進度：企劃書進度、還沒完成（兩張卡片加一個待部署）、目前狀態（知識庫有才出現）"
    assert detail["sideTitle"] == "最近完成" and detail["noFolds"] is True
    assert detail["noHandoffText"] is True, "HANDOFF 的全文不放在視窗裡"
    assert detail["noDeployButton"] is True and detail["noHandoverFields"] is True, "沒有部署按鈕，也沒有交接與確認那一套"
    assert detail["source"] is True and "HANDOFF〈meeting-system〉" in detail["blockSource"], "每一塊都標示資料來源"
    assert result["closed"] == 2, "叉叉與點視窗外面會關閉，點視窗裡面不會"


@needs_node
def test_plan_progress_counts_only_phases_the_document_marks_as_done(result):
    plan = result["plan"]
    assert plan["percent"] == "50%" and plan["line"] == "已完成 2／5 階段，進行中 1，1 個階段沒標示狀態", "2 個完成 ÷ 5 個階段；沒標示狀態的不算完成，而且說出來"
    assert plan["weighted"] == 25, "有待辦清單的階段算勾選的比例（1／2 項＝0.5，兩個階段平均＝25%）"
    assert plan["segs"] == ["seg done", "seg done", "seg doing", "seg unmarked", "seg todo"], "一個階段一格：完成、進行中、未標示（斜線）、未開始（空心）"
    assert plan["docs"][0][0] == "attachment:5" and plan["docs"][0][1].endswith("V0.2 · 更新 2026年11月10日依文件標示2／3") and plan["docs"][1][1].endswith("依文件標示0／2"), "每份企劃書各有自己的進度，並標示來源「依文件標示」（沒有對應的卡片代辦事項）"
    assert plan["sources"] == ["來源：開發版卡片「A 企劃卡」的附件 a.docx（文件太長，只讀了前面的部分）；另有 2 份較舊的同名版本沒有計入", "來源：repo：b.md"], "每份都標示來源；太長、有較舊版本都說出來"
    assert plan["sourceLinks"] == [["/?board=1&card=7"], []], "開發版的來源連到那張卡片"
    assert plan["skipped"] == ["讀不了這份附件：舊版.doc（舊版 Office 格式（.doc）讀不了），在卡片「A 企劃卡」"] and plan["notes"] == ["repo 裡的企劃書讀不到：讀不到 Git 紀錄"], "讀不了的附件與其他提醒列出來"
    assert plan["phases"] == [["done", "第一階段已完成", "已完成"], ["done", "第二階段", "已完成"], ["doing", "第三階段進行中 · 清單 1／2 項", "進行中"], ["unmarked", "第一期", "未標示"], ["todo", "第二期視需要", "未開始"]]
    assert plan["source"] == "來源：2 份企劃書（開發版 1 份、repo 1 份）", "標示來源；畫面上不放計算方式的備注"
    assert plan["summary"] == {"total": 5, "done": 2, "doing": 1, "todo": 1, "unmarked": 1, "percent": 50}
    assert plan["summaryEmpty"]["percent"] is None and plan["summaryNone"]["percent"] is None, "沒有階段就沒有百分比，不顯示 0%"
    assert plan["summaryUnmarked"]["percent"] is None and plan["summaryUnmarked"]["unmarked"] == 2 and plan["summaryOneMark"] == 0, "整份都沒標示狀態就算不出進度（不是 0%）；只要有一個階段標了，就算得出來"
    assert plan["summaryOptionalOnly"] is None, "程式替「視需要」補上的未開始不算作者標的，不會讓整份變成有標示"
    assert "企劃書沒有標示階段的狀態，算不出進度" in plan["allUnmarked"] and "—" in plan["allUnmarked"], "算不出來就明說，百分比的位置放破折號"
    assert "讀不到企劃書：讀不到 Git 紀錄" in plan["unreadable"], "讀不到 Git 要說原因，不能當成沒有企劃書"
    assert "還沒有企劃書進度的資料" in plan["missing"] and "沒有找到這個系統的企劃書" in plan["noDocs"] and "找不到「分期」或「階段」那一節" in plan["noPhases"], "沒資料、沒企劃書、企劃書裡沒有分期，三種情況各說各的"


@needs_node
def test_setup_tab_is_read_only_shows_sources_and_can_copy(result):
    setup = result["setup"]
    assert setup["tab"] == "setup" and setup["single"] is True and setup["noAside"] is True and setup["panel"] == "setup"
    assert setup["blocks"] == ["位置與序號", "前後端內容"] and setup["origin"].startswith("讀自 Git HEAD abc1234"), "標示讀自哪個版本、多新"
    assert setup["rows"] == [["port", "Port", "8001", "來源：compose.yaml（ports）"], ["vm", "VM 路徑", "/srv/enterprise-ai-platform/meeting-system", "來源：設定的 VM 根目錄＋系統目錄"]], "每一項都標示來源"
    assert setup["stack"] == [["backend", "FastAPI", ["Uvicorn", "psycopg2"], "來源：requirements.txt"], ["frontend", "原生 JavaScript", ["ES modules"], "來源：目錄內容"]]
    assert setup["noButtonsExceptCopy"] is True and "不放密碼、金鑰與內網位址" in setup["footnote"] and setup["copied"] == ["8001"], "只有複製按鈕，沒有部署或修改"
    keys = result["keys"]
    assert keys == {"afterRight": "locate", "afterWrap": "progress", "afterLeft": "locate", "ignoresOthers": True}, "方向鍵左右切換分頁（頭尾接起來），其他鍵不動作"


@needs_node
def test_locate_tab_shows_which_cards_were_matched_and_why(result):
    locate = result["locate"]
    assert locate["tab"] == "locate" and locate["single"] is True and locate["blocks"] == ["稱呼", "定位到的卡片", "變更紀錄"] and locate["hint"] is True
    assert locate["cardsSource"] == "進行中 2 張　·　最近 30 天完成 1 張"
    assert [(row[0], row[2]) for row in locate["cards"]] == [("open", "標題含「會議系統」"), ("open", "標題含「會議系統」"), ("done", "標題含「會議系統」")], "每張對到的卡片都說得出為什麼"
    assert locate["hrefs"] == ["/?board=1&card=7", "/?board=1&card=9", "/?board=1&card=8"] and locate["events"] == 1


@needs_node
def test_whats_left_lists_cards_then_deploy_items_with_their_source(result):
    assert result["status"]["body"] == "錄音辨識已上線\n<script>alert(1)</script>" and result["status"]["meta"].startswith("自動學習 · 更新於 ")
    work, days = result["work"], result["expectedDays"]
    assert work["count"] == 3 and work["kinds"] == ["card", "card", "deploy"] and work["tags"] == ["卡片", "卡片", "待部署"]
    assert work["order"] == ["會議系統：已經逾期", "會議系統：錄音檔辨識", "淺色主題"], "逾期的卡片最前面、待部署項目最後"
    assert work["classes"] == ["sy-work-item k-card late", "sy-work-item k-card", "sy-work-item k-deploy"]
    assert work["lateBadge"] == [["badge due late", f"逾期 {days['late6']}"]] and work["dueBadge"] == [["badge due", days["d4"]]]
    assert work["href"] == "/?board=1&card=7" and work.get("target") is None
    assert work["why"] == "為什麼對到這個系統：標題含「會議系統」", "每張對到的卡片都說得出為什麼"
    assert "開發" in work["meta"] and work["note"] == "管理部主管 · 昨天：流程已經跑通，等部署" and work["noNote"] == 0
    assert work["deployNote"] == "已推送；待重建" and work["deployLink"] == 0, "待部署項目只放一句摘要，不放全文也沒有連結"


@needs_node
def test_recent_work_is_merged_by_day_and_only_shows_features_and_fixes(result):
    timeline = result["timeline"]
    assert timeline["days"] == 5 and timeline["button"] == ["看更早（還有 9 天）"], "預設只列最近幾天"
    assert timeline["first"] == ["新增第 1 筆"] and timeline["types"] == ["新增", "修正", "新增"], "提交說明去掉類型，換成「新增」「修正」小標籤"
    assert timeline["fifth"] == ["會議系統：附件", "新增第 5 筆"], "做完的卡片跟同一天的提交合在同一天"
    assert timeline["minorDay"] == ["另有 1 筆文件與整理"], "文件與整理只算幾筆，不逐條列"
    assert timeline["hasHash"] is False and "abc0001" in timeline["tooltip"] and "feat(meeting): 第 1 筆" in timeline["tooltip"], "雜湊值與原始說明只放在滑過去的提示裡"
    assert timeline["afterExpand"] == 14 and timeline["collapseLabel"] == ["只看最近幾天"]
    assert timeline["pure"] == [[0, 1, 0], [0, 1, 0], [0, 1, 0], [0, 0, 1], [1, 1, 0], [0, 1, 0]]


@needs_node
def test_aliases_send_only_custom_names_and_stay_on_the_locate_tab(result):
    assert result["aliases"]["defaults"] == ["meeting-system", "會議系統"] and result["aliases"]["custom"] == ["開會神器"] and result["aliases"]["events"] == 1
    add = result["aliasAdd"]
    assert add["url"] == "/api/systems/meeting-system/aliases" and add["body"] == {"aliases": ["開會神器", "新稱呼"]}, "只送自訂的別名，預設的不送"
    assert add["changed"] == ["meeting-system"] and add["custom"] == ["開會神器", "新稱呼"]
    assert add["tabAfter"] == "locate", "改完稱呼重畫後還在定位分頁"
    assert result["aliasDuplicate"] == 0, "跟預設別名重複就不送出"
    assert result["enterWhileComposing"] == 0 and result["enterAdds"] == [{"aliases": ["開會神器", "新稱呼", "輸入法選字中"]}], "Enter 也能加入，輸入法選字中的 Enter 不算"
    assert result["aliasRemove"] == {"aliases": ["輸入法選字中"]}
    assert "之後開會神器、會議" in result["event"] or "開會神器、會議" in result["event"]


@needs_node
def test_every_missing_source_is_explained_instead_of_hidden(result):
    assert result["noGit"] == {"side": True, "handoff": True, "todoStillThere": True, "doneCardStillThere": True}, "Git 與 HANDOFF 讀不到時各說各的，TODO 的卡片照常顯示"
    assert result["external"] == {"git": True, "noHandoffSource": True, "cards": 2}
    empty = result["empty"]
    assert empty["statusBlock"] == 0 and empty["blocks"] == ["企劃書進度", "還沒完成"], "知識庫沒有就不畫「目前狀態」那一塊，不放一段空話"
    assert empty["work"] and empty["done"] and empty["lead"] == "還沒有任何更新紀錄" and empty["pill"] == "目前沒有待辦"
    assert result["deployOnly"] == {"pill": "只剩待部署", "items": ["deploy"]}
    assert result["archived"] == {"pill": "已封存", "explains": True, "noAliasEdit": True}
    no_data = result["noData"]
    assert no_data["setupError"] is True, "系統設置讀不到時說原因"
    assert no_data["plan"] and no_data["setup"] and no_data["noRepo"] and no_data["tabLabels"] == ["目前進度", "系統設置", "定位3"], "沒有企劃書進度、系統設置資料時說清楚，不留空白；不在 repo 的系統也說明原因"
    assert "交接資料待補" not in result["staleEvent"] and "建立主卡" in result["staleEvent"], "最早那版寫進去的「（交接資料待補）」顯示時去掉"
    assert result["staleIam"] is True


def test_page_wiring_and_conventions():
    page = (STATIC / "systems.html").read_text(encoding="utf-8")
    assert 'type="module" src="/static/js/systems.js"' in page and "<script>" not in page.replace('<script src="/static/js/theme-boot.js"></script>', "")
    for sheet in ("board.css", "card.css", "boardbar.css", "background.css"):
        assert f"/static/css/{sheet}" in page, f"系統板沿用看板的 {sheet}"
    assert 'id="boardbar"' in page and 'id="modal-root"' in page and 'id="bg-layer"' in page
    planned_dialog = JS_DIR / "planned-dialog.js"
    sources = {path.name: path.read_text(encoding="utf-8") for path in JS_DIR.glob("systems*.js")}
    for code in (planned_dialog.read_text(encoding="utf-8"),):
        assert ".innerHTML" not in code and "insertAdjacentHTML" not in code and "outerHTML =" not in code, "planned-dialog.js：文字一律用文字節點"
        assert "isSubmitEnter" in code and "isComposing" not in code, "planned-dialog.js：輸入法判斷走 ime.js"
        assert "window.confirm" not in code and not re.search(r"(?<![A-Za-z.])confirm\(", code)
    assert set(sources) == {"systems.js", "systems-overview.js", "systems-detail.js", "systems-format.js", "systems-history.js", "systems-bar.js", "systems-ui.js", "systems-plan.js", "systems-setup.js", "systems-locate.js", "systems-loading.js"}
    for name, source in sources.items():
        code = "\n".join(line for line in source.splitlines() if not line.strip().startswith("//"))
        assert ".innerHTML" not in code and "insertAdjacentHTML" not in code and "outerHTML =" not in code, f"{name}：文字一律用文字節點"
        assert "window.confirm" not in code and not re.search(r"(?<![A-Za-z.])confirm\(", code), f"{name}：確認要用頁面內的視窗"
        assert "isComposing" not in code, f"{name}：輸入法判斷一律走 ime.js"
        assert not re.search(r"localStorage|sessionStorage", code), f"{name}：系統板不在瀏覽器存任何東西"
        if "key === 'Enter'" in code:
            assert "isSubmitEnter" in code
    # 入口：只有管理部看得到（頂端列與懸浮頁籤都在 canEdit 條件裡）
    assert "navLink('/systems'" in (JS_DIR / "admin-page.js").read_text(encoding="utf-8"), "沒有懸浮分頁列的頁面（歷史、月報、知識庫）頂端列還是要有系統板入口"
    assert "href: '/systems'" not in (JS_DIR / "main.js").read_text(encoding="utf-8"), "看板頁的頂端列不重複放系統板：下方的懸浮分頁列有"
    assert re.search(r"canEdit\(\) \? h\('a', \{ class: 'boardtab boardtab-fixed', href: '/systems'", (JS_DIR / "boardbar.js").read_text(encoding="utf-8"))


# ── 規劃中的系統（系統板 V3）──

@needs_node
def test_planned_systems_get_their_own_column_only_when_there_are_some(result):
    planned = result["planned"]
    assert planned["firstColumn"] == ["planned", "規劃中", ["planned-ab12cd34"]], "規劃中的系統放在最左邊自己的一欄"
    assert planned["columnKeysWith"] == ["planned", "open", "deploy", "clear"] and planned["columnKeysWithout"] == ["open", "deploy", "clear"], "沒有規劃中的系統時，畫面跟以前一樣"
    assert planned["columnOf"] == ["planned", "archived", "clear"], "移除（封存）的規劃中系統不在規劃中那一欄"


@needs_node
def test_a_planned_card_says_it_is_planned_and_hides_the_internal_code(result):
    planned = result["planned"]
    assert planned["badges"] == [[{"cls": "badge source planned", "text": "規劃中"}], []]
    assert planned["codes"] == ["尚未登記中央 IAM", "quota-tracker", "x"], "系統自己產生的暫用代號不顯示；有指定預定代號就顯示它"
    assert planned["card"]["badge"] == ["規劃中"] and "尚未登記中央 IAM" in planned["card"]["text"] and planned["card"]["aria"] == "額度監控（尚未登記中央 IAM）"


@needs_node
def test_the_create_window_defaults_the_name_from_the_card_title_and_explains_refusals(result):
    assert result["plannedName"][:4] == ["TODO系統", "RAG 系統", "額度監控", ""], "名稱預設取卡片標題「｜」前面的部分"
    assert len(result["plannedName"][4]) == 30, "名稱最多 30 個字"
    dialog = result["plannedDialog"]
    assert dialog["opened"] is True and dialog["fieldCount"] == 2 and dialog["defaultName"] == "額度監控"
    assert dialog["emptyError"] == "請輸入系統名稱。" and dialog["emptyErrorShown"] is True and dialog["noPostForEmpty"] is True, "沒填名稱：說明，不送出"
    assert dialog["refused"] == {"error": "已經有名稱相同的系統", "stillOpen": True, "buttonEnabled": True}, "後端拒絕（重複）：原因直接顯示，視窗不關，可以改了再試"
    assert dialog["created"]["result"] == ["quota-tracker", "額度監控", True] and dialog["created"]["closed"] is True
    assert dialog["created"]["bodies"][-1] == {"name": "額度監控", "clientId": "quota-tracker", "aliases": []}, "沒填的預定代號送 null，不送空字串"
    assert dialog["cancelled"] == {"result": None, "closed": True}


@needs_node
def test_a_planned_systems_window_explains_itself_and_offers_link_and_delete(result):
    detail = result["plannedDetail"]
    assert detail["badge"] is True and detail["note"] is True and detail["noteText"] is True and detail["meta"] is True
    assert detail["plainBadge"] is False and detail["plainNote"] == 0, "正式系統沒有規劃中的標示"
    locate = detail["locate"]
    assert locate["heads"][0] == "規劃中的系統" and "規劃中的系統" not in locate["plainHeads"], "只有規劃中的系統的「定位」分頁有這個區塊"
    assert locate["options"] == ["選擇正式系統…", "AI 會議整理系統（meeting-system）", "管理部 TODO（todo）"] and locate["codeNote"] is True
    assert detail["linkWithoutChoice"] == {"requests": 0, "changed": 0}, "沒選正式系統就按對應：不送請求"
    assert detail["linked"] == {"request": [["POST", "/api/systems/quota-tracker/link", {"target": "meeting-system"}]], "changed": ["meeting-system"]}
    assert detail["confirm"] == {"shown": True, "title": "要刪除規劃中的系統「額度監控」嗎？", "buttons": ["先不要", "刪除"]}, "刪除前先問"
    assert detail["deleted"]["requests"] == ["/api/systems/quota-tracker"] and detail["deleted"]["keptWhenDeclined"] is True and detail["deleted"]["changed"] == ["meeting-system", None]


@needs_node
def test_planned_edge_cases_and_history_labels(result):
    edge = result["plannedDetail"]["edgeCases"]
    assert edge["noCodeText"] is True and edge["metaCode"] is True, "沒指定預定代號：說還沒指定"
    assert edge["removedHeads"] == ["稱呼", "定位到的卡片", "變更紀錄"] and edge["removedWarn"] is True, "已移除的規劃中系統只能查看，沒有對應與刪除"
    assert result["plannedEvents"][0].startswith("建立規劃中") and result["plannedEvents"][1].startswith("轉為正式") and result["plannedEvents"][3].startswith("刪除規劃中")


# ── 打開得夠快 ──

@needs_node
def test_clicking_a_system_opens_a_window_shell_right_away(result):
    shell = result["loadingShell"]
    assert shell["backdropClass"] == "modal-backdrop" and "sy-modal-loading" in shell["modalClass"] and "sy-modal" in shell["modalClass"].split()
    assert shell["role"] == "dialog" and shell["busy"] == "true" and shell["label"] == "AI 會議整理系統"
    assert shell["name"] == "AI 會議整理系統" and "正在讀取" in shell["note"] and shell["bars"] >= 5, "外殼有系統名稱、說明與灰色骨架"
    assert shell["hasTwoColumns"], "版型跟真正的視窗一樣（左主右側），換上真內容時不會跳動"
    assert shell["closes"] == {"inside": 0, "outside": 1, "button": 2}, "點視窗裡面不關；點外面的底色與關閉鈕都關得掉（讀的時候想反悔）"
    assert shell["unnamedLabel"] == "系統" and shell["unnamedTitle"] == "載入中…", "網址直接帶系統代號、總覽還沒有它時，沒有名稱也不空白"


@needs_node
def test_the_old_sync_failure_does_not_flash_while_the_page_refreshes_behind_the_scenes(result):
    toolbar = result["refreshingToolbar"]
    assert toolbar == {"whileRefreshing": 0, "afterwards": 1, "noFlag": 1}, "背景補齊期間先不顯示上一次的失敗；補齊完或不在補齊時照常顯示"


@needs_node
def test_the_page_paints_a_skeleton_first_and_loads_in_stages():
    page = (STATIC / "systems.html").read_text(encoding="utf-8")
    board = page[page.index('<main class="board sy-board"'):page.index("</main>")]
    assert 'aria-busy="true"' in board and board.count('class="list sy-sk"') == 3 and "sy-sk-bar" in board, "還沒等到任何資料就先畫出欄與卡片的輪廓（靜態標記，不用等腳本）"
    assert 'role="status"' in board and "載入中" in board, "給閱讀器的說明還在"
    assert "<script>" not in board.replace("</script>", "")
    code = (JS_DIR / "systems.js").read_text(encoding="utf-8")
    assert "/api/systems?quick=true" in code, "第一次顯示只讀本機資料，不等中央 IAM"
    assert code.index("/api/systems?quick=true") < code.index("await meRequest"), "使用者資料與總覽同時開始讀，不是讀完一個再讀下一個"
    assert "refreshInBackground()" in code and "api.get('/api/systems')" in code, "畫面出來之後，才在背景用預設的讀法補齊（向中央 IAM 更新清單、姓名、大頭照）"
    assert "loadingDetail(" in code and "page.ticket" in code, "點開系統先開外殼；讀的時候關掉視窗，遲到的結果不再打開"
    css = (STATIC / "css" / "systems.css").read_text(encoding="utf-8")
    for selector in (".sy-sk-bar", ".sy-sk .card", ".sy-modal-loading", "@keyframes sy-pulse"):
        assert selector in css


# ── 頂端列不重複放系統板（下方的懸浮分頁列有）──

@needs_node
def test_the_systems_page_top_bar_does_not_repeat_the_tab_the_floating_bar_already_has(result):
    systems = result["topbar"]["systems"]
    assert [link["text"] for link in systems] == ["歷史", "月報", "知識庫", "回到看板", "返回工具間", "登出"], "系統板頁：下方懸浮分頁列有「系統板」（而且亮著），頂端列拿掉；其他入口都還在"
    assert not any(link["href"] == "/systems" for link in systems)


@needs_node
def test_pages_without_a_floating_bar_keep_the_system_board_link_in_the_top_bar(result):
    for page in ("history", "reports", "learning"):
        links = result["topbar"][page]
        assert [link["text"] for link in links][:4] == ["歷史", "月報", "知識庫", "系統板"], f"{page}：沒有懸浮分頁列，頂端列還是要有系統板入口"
        assert [link["text"] for link in links if link["current"]] == [{"history": "歷史", "reports": "月報", "learning": "知識庫"}[page]], "目前這一頁標成 current"
