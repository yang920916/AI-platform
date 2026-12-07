"""留言與活動的編輯器「取消」（card-feed.js、card-modal.js、markdown-editor.js；Node 裡只有 DOM 與 fetch 是最小的替身）。
以前點進新留言的文字框後按「取消」沒有用：收起來的單行輸入框跟展開後的編輯器用同一個焦點 key，取消後焦點被還給它，它一拿到焦點又展開，
要先點別的地方才收得起來。現在 key 不一樣；而且寫了字的時候取消會先問「尚未儲存，確定要放棄嗎？」。"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SYSTEM_DIR = Path(__file__).resolve().parents[1]
JS_DIR = SYSTEM_DIR / "backend" / "static" / "js"
HARNESS = Path(__file__).resolve().parent / "js"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="沒有 node，略過留言取消的前端測試")


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("comment_cancel_ui")
    (tmp_path / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    for source in JS_DIR.glob("*.js"):
        shutil.copy(source, tmp_path / source.name)
    for name in ("report_dom_shim.mjs", "run_comment_cancel.mjs"):
        shutil.copy(HARNESS / name, tmp_path / name)
    done = subprocess.run(["node", "run_comment_cancel.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@needs_node
def test_the_collapsed_box_and_the_open_editor_have_different_focus_keys(result):
    assert result["closed"] == {"key": "comment-new-closed", "editingKey": None}, "收起來的單行輸入框不是「正在編輯的那一個」"
    assert result["opened"]["commentOpen"] is True and result["opened"]["editingKey"] == "comment-new", "展開後焦點交給編輯器"


@needs_node
def test_cancel_with_nothing_written_closes_straight_away(result):
    assert result["emptyCancel"] == {"asked": 0, "commentOpen": False, "rendered": 1, "editingKey": None}, "沒寫東西：直接收起來，不問，也沒有要還給誰的焦點"
    assert result["blankOnly"] == {"asked": 0, "commentOpen": False}, "只有空白也算沒寫"


@needs_node
def test_cancel_with_unsaved_text_asks_first_and_keeps_the_draft_if_you_keep_editing(result):
    assert result["asked"] == {"dialogs": 1, "title": "尚未儲存，確定要放棄嗎？", "buttons": ["繼續編輯", "放棄"]}
    assert result["keepEditing"] == {"dialogs": 0, "commentOpen": True, "draft": "還沒寫完的留言", "rendered": 0}, "選「繼續編輯」：草稿與編輯器都不動"
    assert result["discard"] == {"dialogs": 0, "commentOpen": False, "draft": "", "editingKey": None}, "選「放棄」才丟掉草稿、收起來"


@needs_node
def test_saving_closes_the_editor_and_does_not_reopen_it(result):
    save = result["save"]
    assert save["commentOpen"] is False and save["draft"] == "" and save["editingKey"] is None
    assert save["posted"] == [["/api/cards/5/comments", {"body": "新留言"}]]


@needs_node
def test_replies_and_comment_edits_ask_the_same_way(result):
    assert result["replyAsked"] == {"dialogs": 1, "replyingTo": 7, "draft": "回覆到一半"} and result["replyDiscard"] == {"replyingTo": None, "draft": ""}
    assert result["replyEmpty"] == {"asked": 0, "replyingTo": None}
    assert result["editUnchanged"] == {"asked": 0, "editing": None}, "編輯自己的留言：沒改就直接取消"
    assert result["editChanged"] == {"asked": 1, "editing": 7} and result["editDiscard"] == {"editing": None}


@needs_node
def test_escape_asks_when_there_is_text_and_only_closes_the_card_when_there_is_none(result):
    assert result["escWithText"] == {"asked": 1, "cardClosed": False, "commentOpen": True}, "寫了字按 Esc：先問，不能直接把卡片連草稿關掉"
    assert result["escEmpty"] == {"asked": 0, "cardClosed": True}, "什麼都沒寫按 Esc：照舊關掉卡片"
