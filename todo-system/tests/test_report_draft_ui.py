"""月報底稿頁的真正前端模組：文件式檢視／修改、審查區（依據、待確認、沒列入的卡片）、純文字安全輸出，
以及頁面內的確認視窗（不依賴瀏覽器內建的 confirm）。"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SYSTEM_DIR = Path(__file__).resolve().parents[1]
JS_DIR = SYSTEM_DIR / "backend" / "static" / "js"
HARNESS = Path(__file__).resolve().parent / "js"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="沒有 node，略過月報底稿前端測試")


@needs_node
def test_real_report_document_behaviour_and_text_safety(tmp_path):
    (tmp_path / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    for name in ("dom.js", "icons.js", "ime.js", "report-doc.js"):
        shutil.copy(JS_DIR / name, tmp_path / name)
    for name in ("report_dom_shim.mjs", "run_report_editor.mjs"):
        shutil.copy(HARNESS / name, tmp_path / name)

    done = subprocess.run(["node", "run_report_editor.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout)

    assert result["initialInputs"] == 0, "平常只是讀，沒有輸入框"
    assert result["axisRows"] == 1, "舊版草稿留下的空主軸列不顯示"
    assert result["bulletLines"][0] == "完成第一版完成驗證", "一項完成事項一行"
    assert result["unusedChips"] == ["資訊安全", "AI 使用效益量化"], "沒有完成事項的主軸列在下面，要補再點"
    assert result["pendingTotal"] == 1 and result["used"] == ["C1"] and result["todoList"] == ["一、本月執行摘要"]
    assert result["unlisted"] == ["只有計畫的卡片|2 則留言|closed"], "有紀錄卻沒列入的卡片列出來（預設收成一行）；只有逾期（沒有紀錄）的不列"
    assert result["sideHint"] is True

    assert result["selectedBlocks"] == 1 and any("img src=x" in title for title in result["evidenceTitles"]) is True, "選到一段，右邊就展開它的依據"
    assert result["summary"] == "人修改後的摘要" and result["changesAfterTyping"] == 1 and result["stillSameTextarea"] is True, "打字只通知上層、不重畫（輸入法才不會被打斷）"
    assert result["pendingAfterClear"] == 0 and result["confirm"] is False
    assert result["systems"] == 2 and result["newSystemSelected"] is True
    assert result["axesAfterChip"] == 3 and result["axesAfterRemove"] == 2
    assert result["pendingNote"] is True

    html = result["html"]
    assert "&lt;img src=x onerror=alert(1)&gt;" in html and "&lt;/div&gt;&lt;script&gt;alert(2)&lt;/script&gt;" in html
    assert "<script>" not in html and "<img" not in html, "卡片與留言的字一律是純文字"


@needs_node
def test_report_layout_flags_collapsible_side_and_settings_checks(tmp_path):
    """表格列的標籤與狀態疊在同一欄、每列結構一樣；右側審查區可以整個收合（只剩帶筆數的把手）並記住；設定視窗送出前的檢查。"""
    (tmp_path / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    for name in ("dom.js", "icons.js", "ime.js", "report-doc.js", "api.js", "store.js", "dialog.js", "toast.js", "report-settings.js"):
        shutil.copy(JS_DIR / name, tmp_path / name)
    for name in ("report_dom_shim.mjs", "run_report_side.mjs"):
        shutil.copy(HARNESS / name, tmp_path / name)

    done = subprocess.run(["node", "run_report_side.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout)

    # 標籤：「待確認」有才出現，「依據」永遠在，旁邊是狀態；每一列都是 [旗標, 狀態] 兩個孩子，沒有另外一條在列上方的標籤列
    assert [row["flags"] for row in result["axisMeta"]] == [["依據 1"], ["待確認", "依據 1"], ["待確認", "沒有依據"]]
    assert all(row["kids"] == ["rd-flags", "rd-status"] and row["headAbove"] == 0 for row in result["axisMeta"]), "每一列標籤與狀態在同一欄、結構一樣"
    assert [row["status"] for row in result["axisMeta"]] == ["執行中", "執行中", "接續執行"]
    assert result["systemMeta"] == {"kids": ["rd-flags", "rd-state"], "flags": ["待確認", "依據 1"], "state": "可以開始訪談"}
    assert result["summaryHead"] == [["待確認", "依據 1"]], "不是表格列的段落，標籤還是在段落右上角"

    # 收合：預設展開；收起來只剩把手；收起來文件照常可以改；選擇被記住；存不了就當作預設展開
    assert result["defaultLayout"] == "rd-layout" and result["defaultSide"] == 1 and result["collapseButton"] == ["true"]
    collapsed = result["collapsed"]
    assert collapsed["layout"] == "rd-layout side-collapsed" and collapsed["side"] == 0 and collapsed["stored"] == "1"
    assert len(collapsed["handle"]) == 1 and collapsed["handle"][0]["expanded"] == "false"
    assert collapsed["handle"][0]["text"].startswith("4") and "4 處待確認" in collapsed["handle"][0]["label"], "把手上帶著待確認筆數（摘要、兩列主軸、系統，共 4 處）"
    assert result["editWhileCollapsed"] == {"textareas": 1, "handle": 1}
    assert result["restored"] == "rd-layout side-collapsed"
    assert result["expandedAgain"] == {"layout": "rd-layout", "side": 1, "stored": "0"}
    assert result["brokenStart"] == "rd-layout" and result["brokenToggle"] == "rd-layout side-collapsed"

    # 依據：留言多的在前、預設全部收合且一次只能展開一張、每張只列最近 5 則；搜尋只列符合的行；卡片少就沒有工具列
    evidence = result["evidence"]
    assert evidence["toolbar"] is True and evidence["summary"] == "共 4 張卡片、23 則留言・留言多的在前・點一張看內容，一次只展開一張"
    assert evidence["order"] == ["卡片二", "卡片三", "卡片四", "卡片一"] and evidence["open"] == [False, False, False, False], "一開始全部收合"
    assert evidence["buttons"] == ["全部收合"], "一次只展開一張，所以沒有「全部展開」"
    assert result["accordion"] == {"afterFirst": [False, True, False, False], "afterSecond": [True, False, False, False], "afterCollapseAll": [False, False, False, False]}, "展開一張，其他的自動收起"
    assert evidence["counts"] == ["12 則留言", "8 則留言", "2 則留言", "1 則留言"]
    assert evidence["c2"]["more"] == ["較早的 8 則", "其他紀錄 2 筆（移動、改日期、改標題…）"], "13 則留言／完成事項只列最近 5 則，操作紀錄（含省略提示）收在其他紀錄，什麼都不丟"
    assert evidence["c2"]["shown"] == 5 and evidence["c2"]["desc"] == "卡片說明：說明文字"
    assert evidence["missing"] == ["C9（找不到這張卡片的紀錄）"]
    hit = result["searchHit"]
    assert hit["summary"] == "符合 13 行（2 張卡片）" and hit["cards"] == ["卡片二", "卡片四"] and hit["open"] == [False, False] and hit["marks"] == 13
    assert hit["counts"] == ["符合 12 行", "符合 1 行"], "搜尋時維持收合，右邊標籤顯示符合幾行"
    assert hit["html"] is False and hit["escaped"] is True, "搜尋標色與留言內容都是純文字，不會變成標籤"
    assert result["searchMiss"] == {"cards": 0, "note": ["沒有符合「zzz」的紀錄。"]}
    assert result["searchCleared"] == [False, False, False, False], "清掉關鍵字就回到預設（全部收合）"
    assert result["few"] == {"toolbar": 0, "search": 0, "cards": 1, "open": [False]}, "卡片少也是一開始收合"
    unlisted = result["unlisted"]
    assert unlisted["cards"] == ["卡片二", "卡片三", "卡片四"] and unlisted["open"] == [False, False, False] and unlisted["toolbar"] == 1
    assert unlisted["buttons"] == ["全部展開", "全部收合"], "沒列入的卡片仍可以多張同時展開"
    assert unlisted["summary"] == "共 3 張卡片、22 則留言・留言多的在前", "沒列入月報的卡片預設全部收成一行（卡片一已列入）"
    assert all(result["keyLines"]["yes"]) and not any(result["keyLines"]["no"]), "留言／完成事項與操作紀錄的判斷"

    assert result["reviewOrder"] == [
        "一、本月執行摘要", "亮點：3 項跨部門協作事項完成", "二、權責治理與跨部門協作", "二、資訊安全", "三、TODO", "四、新系統與流程改善", "六、階段性說明",
    ], "待確認清單照文件上的順序，不是一開始就六、亮點跳來跳去"

    # 設定視窗送出前的檢查（後端另外還會檢查一次）
    check = result["check"]
    assert result["check"]["limits"] == [12, 30]
    assert check["ok"] == "" and check["blankLines"] == "" and check["maxAxes"] == "" and check["maxSystems"] == ""
    assert "團隊名稱" in check["emptyTeam"] and "計畫主軸" in check["noAxes"] and "13 項" in check["tooManyAxes"]
    assert "重複" in check["duplicateAxis"] and "系統最多 30 項" in check["tooManySystems"] and "重複" in check["duplicateSystem"]


def test_report_pages_use_in_page_dialogs_and_no_inline_scripts():
    page = (SYSTEM_DIR / "backend" / "static" / "reports.html").read_text(encoding="utf-8")
    assert 'type="module" src="/static/js/report.js"' in page and "<script>" not in page.replace('<script src="/static/js/theme-boot.js"></script>', "")
    sources = {name: (JS_DIR / name).read_text(encoding="utf-8") for name in ("report.js", "report-draft.js", "report-final.js", "report-doc.js", "report-settings.js", "dialog.js")}
    for name, source in sources.items():
        code = "\n".join(line for line in source.splitlines() if not line.strip().startswith("//"))
        assert ".innerHTML" not in code, f"{name}：文字一律用文字節點，不經過 innerHTML"
        assert "window.confirm" not in code and not re.search(r"(?<![A-Za-z.])confirm\(", code), f"{name}：確認要用頁面內的視窗（dialog.js），瀏覽器內建的 confirm 在有些環境會被擋掉、按鈕就像沒反應"
    assert "最終版繳交" in sources["report.js"] and "showFinal" in sources["report.js"] and "showDraft" in sources["report.js"]
    assert "confirmDialog" in sources["report-draft.js"] and "confirmDialog" in sources["report-final.js"]
    assert "confirmDialog" in sources["report-settings.js"], "設定視窗有沒存的修改要關閉時，用頁面內的確認視窗問"
    assert not (JS_DIR / "report-draft-editor.js").exists(), "舊的欄位堆疊式編輯器已被文件式畫面取代"


def test_report_page_toolbar_gear_and_single_row_version_bar():
    """設定改成頁面頂端的齒輪＋小視窗（底部那一塊拿掉）；版本列永遠一列（不折行、刪除收進「⋯」選單、窄了縮成圖示或橫向捲動）。"""
    css = (SYSTEM_DIR / "backend" / "static" / "css" / "report.css").read_text(encoding="utf-8")
    report, draft = (JS_DIR / "report.js").read_text(encoding="utf-8"), (JS_DIR / "report-draft.js").read_text(encoding="utf-8")

    assert "openSettings" in report and "'rp-settings'" in report and "aria-label': 'LLM 與寫法設定'" in report and "tab !== 'draft'" in report, "齒輪只在月報草稿分頁，有 aria 標籤"
    assert "rp-settings" not in draft and "details" not in draft and "renderSettings" not in draft, "月報草稿頁底部的設定區塊拿掉了"
    assert "applySettings" in draft and "applySettings" in report, "儲存之後文件的主軸清單要跟著更新"
    assert "removeVersion" in draft and "rp-more" in draft and "confirmDialog" in draft, "刪除這一版收進「⋯」選單，刪除前仍有確認視窗"
    assert "rp-delete" not in draft

    bar = re.search(r"\.rp-versionbar \{([^}]*)\}", css).group(1)
    assert "flex-wrap: nowrap" in bar and "overflow-x: auto" in bar and "container:" in bar, "版本列永遠一列，窄了橫向捲動"
    assert "@container vbar" in css and ".rp-btn-label" in css, "列變窄時按鈕先縮成圖示"
    assert "flex-wrap: wrap" not in bar
    media = css.split("@media (max-width: 640px)")[-1]
    assert ".rp-versionbar" not in media, "手機寬度不再把版本列折成多列"
    assert ".rp-settings" not in css and ".rp-modal" in css and "aria-modal" in (JS_DIR / "report-settings.js").read_text(encoding="utf-8")
