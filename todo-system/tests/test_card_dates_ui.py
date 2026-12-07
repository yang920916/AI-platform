"""卡片的多個日期（V6「卡片日期」）的前端：跑的是真正的 card-dates.js（Node 裡只有 DOM 與 fetch 是最小的替身）。
重點：日期怎麼排序與判斷狀態（逾期只算截止類：到期日與還沒達成的階段截止；開會、訪談過了只是「已過」）、看板小卡片上最多顯示兩個其他日期加「+N」、
卡片視窗的「其他日期」、「日期」小視窗新增／修改／刪除／勾選已達成時真的送出什麼請求。「今天」固定在 2026-12-10。
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SYSTEM_DIR = Path(__file__).resolve().parents[1]
STATIC = SYSTEM_DIR / "backend" / "static"
JS_DIR = STATIC / "js"
HARNESS = Path(__file__).resolve().parent / "js"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="沒有 node，略過卡片日期前端測試")


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("card_dates_ui")
    (tmp_path / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    for source in JS_DIR.glob("*.js"):
        shutil.copy(source, tmp_path / source.name)
    for name in ("report_dom_shim.mjs", "run_card_dates.mjs"):
        shutil.copy(HARNESS / name, tmp_path / name)
    done = subprocess.run(["node", "run_card_dates.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@needs_node
def test_dates_are_sorted_with_the_due_date_first_on_the_same_day(result):
    assert result["sorted"] == [["d1", "milestone", "2026-12-05"], ["d2", "interview", "2026-12-12"], ["due", "due", "2026-12-20"], ["d3", "meeting", "2026-12-20"]]


@needs_node
def test_only_deadlines_can_be_late_and_meetings_and_interviews_are_just_past(result):
    states = result["states"]
    assert (states["dueLate"], states["dueSoon"], states["dueFar"]) == ("late", "soon", ""), "到期日的判斷跟以前一樣"
    assert states["dueDoneStillLate"] == "late", "到期日不管卡片完成與否，判斷跟以前完全一樣"
    assert (states["milestoneLate"], states["milestoneSoon"], states["milestoneFar"]) == ("late", "soon", "")
    assert states["milestoneAchieved"] == "achieved" and states["milestoneCardDone"] == "past", "勾了已達成、或卡片已完成：階段截止不再標紅"
    assert (states["meetingPast"], states["interviewPast"], states["otherPast"]) == ("past", "past", "past"), "開會、訪談、其他過了只是已過，不是逾期"
    assert states["meetingTomorrow"] == "soon-event" and states["meetingFar"] == "", "快到的開會不標橘（橘色是截止類的警告）"


@needs_node
def test_the_board_card_shows_at_most_two_other_dates_and_folds_the_rest_into_a_count(result):
    board = result["board"]
    assert board["texts"] == ["階段截止 12/5", "開會 12/12", "+3"], "逾期的階段截止排最前面，再依日期；最多兩個，其餘（含已過的）收成 +3"
    assert "late" in board["classes"][0] and "kind-milestone" in board["classes"][0] and "kind-meeting" in board["classes"][1], "每種有自己的種類樣式；逾期的標紅"
    assert board["titles"][0] == "階段截止 2026-12-05（已逾期）" and board["titles"][1] == "開會 2026-12-12：上午"
    assert board["titles"][2] == "開會 2026-12-08（已過）\n訪談 2026-12-15\n驗收 2026-12-20", "「+N」滑過可以看到沒顯示的那幾個"
    assert board["none"] == 0, "只有到期日的卡片：沒有任何其他日期的標籤（到期日由看板自己畫，跟以前一樣）"
    assert board["allPast"] == ["+2"], "都已經過了：不佔位置，只留 +N"
    assert board["single"] == ["開會 12/12"] and board["longName"] == ["教育訓練… 12/12"], "「其他」的名稱太長就縮短"
    assert board["doneCard"] == ["+1"], "卡片已完成：沒達成的階段截止不再當作要注意的"


@needs_node
def test_the_card_window_lists_the_other_dates_and_readers_cannot_open_the_editor(result):
    section = result["section"]
    assert section["label"] == "其他日期" and section["opened"] == 1
    assert section["texts"] == ["階段截止 2026年12月5日（已逾期）", "訪談 2026年12月12日", "開會 2026年12月20日・與客戶 A"], "種類、完整日期、備註、狀態；依日期排序"
    assert section["readonlyButtons"] == 0 and section["readonlyBadges"] == 3, "唯讀的同仁看得到日期，但沒有可以按的按鈕"
    assert section["empty"] is None, "沒有其他日期：整塊不出現"


@needs_node
def test_the_date_editor_lists_every_date_with_its_kind_and_only_milestones_have_a_check(result):
    editor = result["editor"]
    assert [row[0] for row in editor["rows"]] == ["d7", "d8", "due"] and [row[2] for row in editor["rows"]] == [1, 0, 0], "只有階段截止有「已達成」勾選"
    assert "階段截止" in editor["rows"][0][1] and "初稿" in editor["rows"][0][1] and "到期日" in editor["rows"][2][1]
    assert editor["addButton"] is True and editor["kindOptions"] == ["階段截止", "開會", "訪談", "其他"], "已經有到期日：選項裡沒有「到期日」（到期日最多一個）"


@needs_node
def test_adding_a_date_sends_the_right_request_and_the_other_kind_needs_a_name(result):
    assert result["add"]["requests"] == [["POST", "/api/cards/5/dates", {"kind": "meeting", "label": "", "date": "2026-12-18", "note": "與客戶 A"}]], "備註前後的空白整理掉"
    assert result["add"]["formClosed"] is None and result["add"]["rerendered"] is True
    assert result["other"]["withoutNameRequests"] == 0, "「其他」沒有名稱：不送出"
    assert result["other"]["withNameRequests"] == [["POST", "/api/cards/5/dates", {"kind": "other", "label": "驗收", "date": "2026-12-19", "note": ""}]]


@needs_node
def test_a_card_without_a_due_date_can_add_one_from_the_same_window(result):
    assert result["noDates"] == "還沒有日期"
    assert result["dueForm"] == {"kinds": ["到期日", "階段截止", "開會", "訪談", "其他"], "selected": "due", "noteField": False}, "還沒有到期日：預設就是「到期日」，沒有備註欄"
    assert result["dueAdd"] == [["PATCH", "/api/cards/5", {"dueDate": "2026-12-31"}]], "到期日仍然走卡片自己的欄位"


@needs_node
def test_changing_achieving_and_deleting_send_the_right_requests(result):
    change = result["change"]
    assert change["edit"] == [["PATCH", "/api/dates/7", {"kind": "milestone", "label": "", "date": "2026-12-06", "note": "初稿"}]]
    assert change["achieve"] == [["PATCH", "/api/dates/7", {"achieved": True}]]
    assert change["remove"] == [["DELETE", "/api/dates/8", None]]
    assert change["removeDue"] == [["PATCH", "/api/cards/5", {"dueDate": None}]], "刪除到期日＝清掉卡片的 dueDate"
    assert change["dueEdit"] == {"kindDisabled": True, "noteField": False} and change["dueRequests"] == [["PATCH", "/api/cards/5", {"dueDate": "2027-01-05"}]]


@needs_node
def test_a_full_card_cannot_add_more_and_says_why(result):
    full = result["full"]
    assert full["max"] == 20 and full["addButton"] is False and "20" in full["message"]


def test_the_pieces_are_wired_into_the_board_the_card_window_and_the_popover():
    board, modal, popovers = [(JS_DIR / name).read_text(encoding="utf-8") for name in ("board.js", "card-modal.js", "card-popovers.js")]
    assert "boardDateBadges(card)" in board and "dates: [...(summary.dates || [])]" in board, "看板小卡片與右鍵快速編輯都帶著日期"
    assert "datesSection(card, { editable: canEdit(), onOpen: openDate })" in modal
    assert "renderDatesEditor(el, ctx, target, form)" in popovers
    css = (STATIC / "css" / "base.css").read_text(encoding="utf-8")
    for kind in ("milestone", "meeting", "interview", "other"):
        assert f".badge.date.kind-{kind}" in css
    assert ".badge.date.late" in css and ".badge.date.past" in css
