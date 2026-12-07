"""知識庫頁的前端：條目預設只顯示標題、可收合；上線檢查與每日學習設定收進頂端的圖示視窗；頁面上不再放說明文字。
跑的是真正的 learning-lists.js 與 learning-setup.js；視窗（modal.js）的鍵盤與焦點行為在瀏覽器裡驗過，這裡掃原始碼確認約定。"""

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

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="沒有 node，略過知識庫頁前端測試")


@needs_node
def test_real_learning_lists_fold_and_setup_steps(tmp_path):
    (tmp_path / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    for name in ("dom.js", "icons.js", "api.js", "store.js", "toast.js", "dialog.js", "modal.js", "learning-lists.js", "learning-setup.js"):
        shutil.copy(JS_DIR / name, tmp_path / name)
    for name in ("report_dom_shim.mjs", "run_learning_ui.mjs"):
        shutil.copy(HARNESS / name, tmp_path / name)

    done = subprocess.run(["node", "run_learning_ui.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout)

    # 知識條目：預設只有標題列（<summary>），內容收在後面
    entry = result["entry"]
    assert entry["tag"] == "details" and entry["open"] is False and entry["summaryTag"] == "summary"
    assert "系統 A 目前的狀態" in entry["summaryText"] and "系統狀態" in entry["summaryText"] and "自動學習" in entry["summaryText"] and "K1" in entry["summaryText"]
    assert "內容第一行" not in entry["summaryText"], "內容不在標題列上"
    assert entry["bodyInside"] == "ln-fold-body" and entry["bodyText"] == ["內容第一行\n內容第二行"]
    assert entry["footButtons"] == ["停用"]

    # 開著的狀態由呼叫的人帶進來、改變時回報
    assert result["openedAttr"] is True and result["toggles"] == [False, True]
    assert "已停用" in result["disabled"]["summary"] and result["disabled"]["button"] == ["重新啟用"] and "off" in result["disabled"]["cls"].split()

    # 學習紀錄的明細：同樣預設收合；沒有內容可收的就只是一列
    item = result["item"]
    assert item["fat"]["tag"] == "details" and item["fat"]["open"] is False and item["fat"]["inside"] == 3
    assert "更新" in item["fat"]["head"] and "更新的條目" in item["fat"]["head"]
    assert item["bare"] == {"tag": "div", "hasBody": 0, "flat": True}

    # 全部展開／全部收合
    tools = result["tools"]
    assert tools["labels"] == ["全部展開", "全部收合"] and tools["underThree"] is None, "三條以上才放"
    assert result["afterExpand"] == [True, True, True] and result["afterCollapse"] == [False, False, False]
    assert result["bareUntouched"] is True

    # 純文字
    html = result["html"]
    assert "&lt;img src=x onerror=alert(1)&gt;" in html and "&lt;/div&gt;&lt;script&gt;alert(2)&lt;/script&gt;" in html
    assert "<script>" not in html and "<img" not in html
    assert result["adminEmpty"] == "管理者還沒有在 RAG 整理過任何條目。" and result["adminFolded"] == 1, "管理者的整理也是可收合的條目"

    # 上線檢查各項
    fresh = result["fresh"]
    assert fresh["keys"] == ["llm", "rag", "write", "kb", "initial", "daily"] and fresh["ok"] == [False] * 6 and fresh["unmet"] == 6
    assert "TODO_LLM_URL" in result["freshDetail"]
    assert result["ready"] == {"ok": [True] * 6, "unmet": 0}
    assert result["noPush"] is False, "推送過但沒有成功的一次，不算「知識庫已在 RAG 建立」"


def test_learning_page_uses_icon_dialogs_and_has_no_intro_text():
    page = (STATIC / "learning.html").read_text(encoding="utf-8")
    assert 'type="module" src="/static/js/learning.js"' in page
    sources = {name: (JS_DIR / name).read_text(encoding="utf-8") for name in ("learning.js", "learning-lists.js", "learning-setup.js", "modal.js")}
    for name, source in sources.items():
        code = "\n".join(line for line in source.splitlines() if not line.strip().startswith("//"))
        assert ".innerHTML" not in code, f"{name}：文字一律用文字節點，不經過 innerHTML"
        assert "window.confirm" not in code and not re.search(r"(?<![A-Za-z.])confirm\(", code), f"{name}：確認要用頁面內的視窗"

    learning = sources["learning.js"]
    assert "系統每天自動把管理部" not in learning and "rp-notes" not in learning, "頁面頂端不再放說明文字"
    assert "ln-open-check" in learning and "ln-open-settings" in learning, "頂端有上線檢查與每日學習設定兩顆圖示"
    assert "openChecklistDialog" in learning and "openSettingsDialog" in learning
    assert "ln-checklist" not in learning and "settingsPanel" not in learning and "checklist()" not in learning, "上線檢查與設定不再直接放在頁面上"

    setup = sources["learning-setup.js"]
    assert "openModal" in setup and "confirmDialog" in setup, "設定視窗有沒存的修改要關閉時，用頁面內的確認視窗問"
    modal = sources["modal.js"]
    assert "Escape" in modal and "aria-modal" in modal and "rp-dialog-overlay" in modal
    assert not (JS_DIR / "learning-checklist.js").exists()

    css = (STATIC / "css" / "learning.css").read_text(encoding="utf-8")
    assert ".ln-fold" in css and ".ln-badge" in css and ".ln-checklist" not in css and ".learning .rp-notes" not in css
