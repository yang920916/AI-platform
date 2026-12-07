"""卡片視窗裡待辦清單（大代辦事項）換順序的按鈕（card-checklists.js；Node 裡只有 DOM 與 fetch 是最小的替身）。
拖移把手靠真瀏覽器操作驗證；這裡驗證按鈕：什麼時候出現、兩端停用、按下去送的位置、伺服器失敗時退回原順序。"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SYSTEM_DIR = Path(__file__).resolve().parents[1]
JS_DIR = SYSTEM_DIR / "backend" / "static" / "js"
HARNESS = Path(__file__).resolve().parent / "js"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="沒有 node，略過待辦清單順序的前端測試")


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("checklist_order_ui")
    (tmp_path / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    for source in JS_DIR.glob("*.js"):
        shutil.copy(source, tmp_path / source.name)
    for name in ("report_dom_shim.mjs", "run_checklist_order.mjs"):
        shutil.copy(HARNESS / name, tmp_path / name)
    done = subprocess.run(["node", "run_checklist_order.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@needs_node
def test_every_checklist_has_a_grip_and_two_buttons_and_the_ends_are_disabled(result):
    assert result["buttons"] == [
        {"grips": 1, "disabled": [True, False]},
        {"grips": 1, "disabled": [False, False]},
        {"grips": 1, "disabled": [False, True]},
    ], "第一份不能再上移、最後一份不能再下移"


@needs_node
def test_nothing_to_reorder_or_no_permission_means_no_controls(result):
    assert result["single"] == {"grips": 0, "buttons": 0}, "只有一份清單：沒有東西可以換"
    assert result["readOnly"] == {"grips": 0, "buttons": 0}, "唯讀的人看不到把手與按鈕"


@needs_node
def test_the_buttons_reorder_the_screen_first_and_send_the_position_after_removing_itself(result):
    assert result["down"] == {"order": ["乙", "甲", "丙"], "request": [["/api/checklists/1/move", {"index": 1}]]}
    assert result["up"] == {"order": ["乙", "丙", "甲"], "request": [["/api/checklists/3/move", {"index": 1}]]}


@needs_node
def test_a_failed_move_goes_back_to_the_old_order_and_asks_for_the_latest_card(result):
    assert result["failed"] == {"order": ["甲", "乙", "丙"], "refetched": True}


# ── 依企劃書版本與簡稱分組與色塊（名稱「【簡稱】V#-S# 階段名稱」，色塊寫 V#-簡稱）──

@needs_node
def test_checklists_are_grouped_by_version_and_short_name_with_manual_ones_last(result):
    groups = result["groups"]
    assert [item["group"] for item in groups] == ["V1-系統板", "V1-月報", "V2-系統板", ""], "依「版本＋簡稱」分組：同一個簡稱的 V1 與 V2 是兩個色塊；同版本依卡片上的順序；沒有簡稱的手動清單排最後"
    assert [item["chip"] for item in groups] == ["V1-系統板", "V1-月報", "V2-系統板", "其他"]
    assert groups[0]["titles"] == ["V1-S1 進度總覽"] and groups[2]["titles"] == ["V2-S1 編號規範"], "組標題已經有版本與簡稱，清單標題只顯示後面的階段名稱"
    assert groups[3]["titles"] == ["手動建立的清單"], "沒有簡稱的清單名稱不動"
    assert [(item["count"], item["progress"]) for item in groups] == [("1 份清單", "已勾 1／2・50%"), ("1 份清單", "已勾 1／1・100%"), ("1 份清單", "已勾 0／3・0%"), ("1 份清單", "已勾 0／1・0%")]


@needs_node
def test_version_chips_are_ordered_by_version_and_each_version_is_its_own_chip(result):
    groups = result["versionGroups"]
    assert [item["group"] for item in groups] == ["V1-獨立化", "V2-部門權限", "V3-獨立化優化", "V3-獨立化", "手寫", ""], \
        "版本由小到大；同版本（V3）依卡片上先出現的在前；有【簡稱】但名稱沒有版本的（手寫）排在有版本的後面；沒有簡稱的最後"
    assert [item["chip"] for item in groups] == ["V1-獨立化", "V2-部門權限", "V3-獨立化優化", "V3-獨立化", "手寫", "其他"]
    assert [item["count"] for item in groups][:3] == ["2 份清單", "1 份清單", "1 份清單"], "同一個版本與簡稱的兩份清單在同一個色塊"
    assert groups[0]["titles"] == ["V1-S1 基礎", "V1-S2 其他"]


@needs_node
def test_each_version_chip_has_its_own_stable_color_and_a_title_that_says_what_it_is(result):
    colors = result["versionColors"]
    assert colors["sameLabel"] is True, "同一個色塊文字永遠同一種顏色"
    assert colors["versionsApart"] is True, "同一個簡稱的不同版本是不同顏色，才分得出來"
    assert colors["consecutiveGap"]["next"] >= 90 and colors["consecutiveGap"]["any"] >= 45, "V1-部門權限 與 V2-部門權限 不能是兩個差不多的粉紅色：相鄰版本色相至少差 90 度，前五個版本任兩個至少差 45 度"
    assert colors["plainStillByText"] == "266", "沒有版本的簡稱仍然用文字本身算色相（跟以前一樣）"
    assert colors["chipText"] == "V3-獨立化優化"
    assert colors["versionedTitle"] == "企劃書版本與簡稱：V3-獨立化優化" and colors["plainTitle"] == "企劃書簡稱：手寫"


@needs_node
def test_the_chip_rule_reads_the_checklist_title_the_same_way_the_server_does(result):
    found = result["groupOf"]
    assert found["versioned"] == {"short": "RAG獨立化", "v": 3, "label": "V3-RAG獨立化"}
    assert found["plain"] == {"short": "自訂", "v": None, "label": "自訂"}, "【簡稱】後面沒有 V#-S#：只有簡稱"
    assert found["manual"] is None, "沒有【簡稱】的手動清單"
    assert found["lowercase"]["v"] is None, "小寫的 v2-s1 伺服器也不認，這裡一致"
    assert found["stageLike"]["v"] == 2 and found["notStage"]["v"] is None
    assert found["label"] == "V2-部門權限" and found["noLabel"] == ""


@needs_node
def test_reordering_still_only_moves_within_one_chip(result):
    assert result["versionButtons"] == [
        {"id": "2", "controls": 2}, {"id": "4", "controls": 2},
        {"id": "3", "controls": 0}, {"id": "1", "controls": 0}, {"id": "7", "controls": 0}, {"id": "5", "controls": 0}, {"id": "6", "controls": 0},
    ], "只有同一個色塊裡有兩份以上才有把手與按鈕（V1-獨立化 的兩份）；其他色塊只有一份，沒有東西可以換"


@needs_node
def test_adding_to_a_version_chip_opens_that_chip(result):
    assert result["addedVersioned"] == [["V1-獨立化", "checklist-group collapsed"], ["V2-部門權限", "checklist-group"]], "新增【部門權限】V2 的清單：V2-部門權限 那一組開著（排在 V1 後面），別的還是收合"


@needs_node
def test_the_same_short_name_always_gets_the_same_color(result):
    hue = result["hue"]
    assert hue["same"] is True and hue["inRange"] is True and hue["chipHue"] == "266", "顏色由簡稱算出來，不是看出現的順序"
    assert hue["apart"] == 3, "常見的幾個簡稱不會撞成同一個顏色"
    assert hue["chipNone"] == "plan-chip none", "沒有簡稱的用中性的色塊"


@needs_node
def test_a_card_without_any_short_name_keeps_the_flat_list(result):
    assert result["flat"] == [{"cls": "section checklist collapsed", "head": 0}, {"cls": "section checklist collapsed", "head": 0}], "都是手動建立的：一份接一份，沒有組標題（有項目的清單預設收合）"


@needs_node
def test_up_and_down_move_within_the_group_only(result):
    assert result["groupButtons"] == [
        {"id": "1", "buttons": [True, False], "grips": 1},
        {"id": "3", "buttons": [False, True], "grips": 1},
        {"id": "2", "buttons": [], "grips": 0},
    ], "同一組有兩份才有把手與按鈕；一組只有一份就沒有東西可以換"
    assert result["groupDown"] == {"order": [2, 3, 1], "request": [["/api/checklists/1/move", {"index": 2}]]}, "V1-系統板那一組的第一份下移＝換到同組最後一份後面"
    assert result["groupUp"] == {"order": [3, 1, 2], "request": [["/api/checklists/3/move", {"index": 0}]]}


@needs_node
def test_groups_are_collapsed_by_default_and_a_group_stays_open_after_a_redraw(result):
    collapse = result["collapse"]
    assert collapse["defaults"] == ["checklist-group collapsed", "checklist-group collapsed"] and collapse["ariaDefault"] == "false", "每一組預設收合"
    assert collapse["openedNow"] == "checklist-group" and collapse["ariaOpened"] == "true", "點組標題展開"
    assert collapse["afterRedraw"] == ["checklist-group", "checklist-group collapsed"], "展開過的重畫之後還是展開，沒點的還是收合"


@needs_node
def test_a_newly_added_checklist_opens_its_own_group_so_it_is_not_hidden(result):
    assert result["addedGroup"] == [["V1-系統板", "checklist-group collapsed"], ["V1-月報", "checklist-group"]], "新增【月報】V1 的清單：V1-月報 那一組開著，別的組還是收合"
    assert result["addedManual"] == [["V1-系統板", "checklist-group collapsed"], ["V1-月報", "checklist-group"], ["", "checklist-group"]], "新增沒有簡稱的清單：「其他」那一組開著"


# ── 待辦清單預設收合 ──

@needs_node
def test_checklists_with_items_are_collapsed_by_default_and_empty_ones_stay_open(result):
    first, empty = result["fold"]["defaults"]
    assert first == {"cls": "section checklist collapsed", "toggle": 1, "count": "1／3", "expanded": "false"}, "有項目的清單預設收合，標題列看得到已勾／全部"
    assert empty == {"cls": "section checklist", "toggle": 0, "count": None, "expanded": None}, "沒有項目的清單沒東西可收，展開著才看得到新增項目的輸入框"


@needs_node
def test_opening_a_checklist_only_changes_its_style_and_stays_open_after_a_redraw(result):
    fold = result["fold"]
    assert fold["opened"]["cls"] == "section checklist" and fold["opened"]["expanded"] == "true"
    assert fold["afterRedrawOpen"]["cls"] == "section checklist", "展開過的，重畫（輪詢、勾選）之後還是展開"
    assert fold["closedAgain"]["cls"] == "section checklist collapsed" and fold["afterRedrawClosed"]["cls"] == "section checklist collapsed"


@needs_node
def test_adding_an_item_keeps_the_checklist_open_and_grouped_checklists_are_collapsed_too(result):
    fold = result["fold"]
    assert fold["afterAdd"] == {"cls": "section checklist", "toggle": 1, "count": "0／3", "expanded": "true"}, "新增第一個項目後清單不能收起來"
    assert [item["cls"] for item in fold["inGroup"]] == ["section checklist collapsed", "section checklist collapsed"], "分組裡的清單一樣預設收合"
