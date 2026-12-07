"""卡片視窗裡待辦文字、清單名稱的編輯（card-checklists.js、card-context.js；Node 裡只有 DOM 與 fetch 是最小的替身）。
重點：點待辦文字或勾選時畫面不會一直跳回最上面——重畫後焦點要給「正在編輯的那一個」輸入框（用它自己的 key），不能是畫面上第一個輸入框（卡片標題）；
編輯框沒改就收起來時只換這一個節點、不重畫整個視窗（否則使用者正要點的別的勾選框會被換掉，第一下點擊沒作用）；改了字才送出儲存。"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SYSTEM_DIR = Path(__file__).resolve().parents[1]
JS_DIR = SYSTEM_DIR / "backend" / "static" / "js"
HARNESS = Path(__file__).resolve().parent / "js"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="沒有 node，略過卡片編輯前端測試")


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("card_edit_ui")
    (tmp_path / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    for source in JS_DIR.glob("*.js"):
        shutil.copy(source, tmp_path / source.name)
    for name in ("report_dom_shim.mjs", "run_card_edit.mjs"):
        shutil.copy(HARNESS / name, tmp_path / name)
    done = subprocess.run(["node", "run_card_edit.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@needs_node
def test_clicking_an_item_text_opens_its_own_editor_and_the_focus_goes_there_not_to_the_card_title(result):
    assert result["afterClick"] == {"editingItem": 11, "draft": "第一項", "renders": 1, "focusKey": "item-edit-11"}, "點待辦文字：進入編輯、重畫一次，重畫後焦點要找的是這個項目自己的編輯框"
    editor = result["editor"]
    assert editor["key"] == "item-edit-11" and editor["value"] == "第一項" and editor["otherRowIsStatic"] is True, "編輯框有跟焦點 key 一樣的標記，其他列還是文字"
    assert result["afterClick"]["focusKey"] != "title", "以前找「第一個有 key 的輸入框」＝卡片標題，焦點被丟到最上面、畫面跳上去，而且之後每次重畫（勾選、輪詢）都再跳一次"


@needs_node
def test_leaving_an_unchanged_editor_only_swaps_that_one_node_so_the_next_click_is_not_lost(result):
    leave = result["unchangedBlur"]
    assert leave == {"rendersAfter": 0, "requests": 0, "editingItem": None, "rowHasEditor": False, "rowText": "第一項"}, "沒改就失焦：不重畫整個視窗、不送請求，只把編輯框換回文字"
    assert result["reopened"] == {"hadText": True, "editingItem": 11, "renders": 1}, "換回來的文字還是點一下就能再編輯"


@needs_node
def test_a_changed_text_is_saved(result):
    assert result["changedBlur"] == {"patch": {"text": "第一項（改過）"}, "editingItem": None}, "改了字才送出儲存"


@needs_node
def test_the_checklist_title_follows_the_same_rules(result):
    title = result["title"]
    assert title["editingChecklist"] is None and title["focusKey"] == "cl-title-1" and title["key"] == "cl-title-1", "點清單名稱：焦點給這份清單自己的名稱輸入框"
    assert title["rendersAfter"] == 0 and title["requests"] == 0 and title["stillInput"] is False and title["text"] == "清單甲", "沒改就失焦：只換回文字"


@needs_node
def test_the_focus_after_a_redraw_goes_to_what_is_being_edited(result):
    assert result["keys"] == [None, "item-edit-3", "cl-title-2", "desc", "reply-7", "comment-edit-9", "item-edit-4"], "沒有在編輯就是沒有；有的話是它自己的 key，永遠不會是 title"
