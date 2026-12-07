"""輸入法（注音、拼音）選字時的 Enter 不能當成「送出」（static/js/ime.js）。

在 Node 裡跑「真正的」ime.js：Chrome／Firefox 的選字中按鍵帶 isComposing／keyCode 229；Safari 則是先
compositionend、緊接著才是 Enter 的 keydown（isComposing 已經是 false），要靠「剛選完字」的時間判斷。
另外檢查所有前端檔案都用這個共用函式，沒有人自己只判斷 event.isComposing（Safari 會漏接）。
沒有 node 時略過。
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS_DIR = Path(__file__).resolve().parents[1] / "backend" / "static" / "js"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="沒有 node，略過輸入法測試")

RUNNER = """
import { isImeEvent, isSubmitEnter, noteCompositionEnd } from './ime.js';
const enter = (init = {}, at = 1000) => ({ key: 'Enter', shiftKey: false, ctrlKey: false, metaKey: false, altKey: false, isComposing: false, keyCode: 13, timeStamp: at, ...init });
const out = {};
out.plain = isSubmitEnter(enter());
out.shift = isSubmitEnter(enter({ shiftKey: true }));
out.ctrl = isSubmitEnter(enter({ ctrlKey: true }));
out.meta = isSubmitEnter(enter({ metaKey: true }));
out.composing = isSubmitEnter(enter({ isComposing: true }));
out.keyCode229 = isSubmitEnter(enter({ keyCode: 229 }));
out.processKey = isSubmitEnter(enter({ key: 'Process', keyCode: 229 }));
out.otherKey = isSubmitEnter({ ...enter(), key: 'a' });
noteCompositionEnd(5000);
out.safariRightAfterCompositionEnd = isSubmitEnter(enter({}, 5003));
out.safariRightAfterIsIme = isImeEvent(enter({}, 5003));
out.longAfterCompositionEnd = isSubmitEnter(enter({}, 5200));
console.log(JSON.stringify(out));
"""


@needs_node
def test_enter_is_only_a_submit_when_it_is_not_the_input_method_choosing_characters(tmp_path):
    (tmp_path / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    shutil.copy(JS_DIR / "ime.js", tmp_path / "ime.js")
    (tmp_path / "run.mjs").write_text(RUNNER, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {
        "plain": True, "shift": False, "ctrl": False, "meta": False,
        "composing": False, "keyCode229": False, "processKey": False, "otherKey": False,
        "safariRightAfterCompositionEnd": False, "safariRightAfterIsIme": True, "longAfterCompositionEnd": True,
    }


def test_no_frontend_file_decides_on_its_own_whether_enter_is_ime_input():
    """所有「Enter 送出」都走 ime.js：自己寫 event.isComposing 判斷在 Safari 會把選字確定當成送出。"""
    offenders = [path.name for path in sorted(JS_DIR.glob("*.js")) if path.name != "ime.js" and "isComposing" in path.read_text(encoding="utf-8")]
    assert offenders == []
    # background-panel.js 的 Enter／空白鍵只是「開啟選檔視窗」（上傳圖片的按鈕），不是文字輸入，沒有選字的問題。
    for path in sorted(JS_DIR.glob("*.js")):
        text = path.read_text(encoding="utf-8")
        if "key === 'Enter'" in text and path.name not in ("ime.js", "background-panel.js"):
            assert "isSubmitEnter" in text or "isImeEvent" in text, f"{path.name} 處理 Enter 卻沒有用 ime.js"
