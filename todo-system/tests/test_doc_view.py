"""Markdown（.md）附件的排版檢視頁（/attachments/<編號>/view）。

使用者回報：在看板上傳 .md 附件、用瀏覽器打開，看到的是一整面純文字；希望自動排成 Markdown 的樣子。現在 .md 附件的連結開這一頁，
內容排好版（標題、清單、表格、程式碼…），可以切回純文字、可以下載原檔。
後端：頁面本身不含資料，登入且有 TODO 角色才給（沒登入導去登入、沒角色顯示權限不足）；內容仍從 /api/attachments/<編號> 取，所以看不到的
看板（管理部專用）或已刪除的附件一律 404；附件本身的安全標頭（純文字、nosniff、sandbox）不變。
前端：跑的是真正的 doc-view.js、md.js、card-attachments.js（Node 裡只有 DOM 與 fetch 是最小的替身）。
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.conftest import make_board, make_client, new_card
from tests.test_attachments import upload

SYSTEM_DIR = Path(__file__).resolve().parents[1]
JS_DIR = SYSTEM_DIR / "backend" / "static" / "js"
STATIC = SYSTEM_DIR / "backend" / "static"
HARNESS = Path(__file__).resolve().parent / "js"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="沒有 node，略過文件檢視頁前端測試")


# ── 後端：頁面與權限 ─────────────────────────────────────────────────────

def test_the_view_page_needs_a_login_and_a_todo_role(anonymous, viewer, boss):
    redirect = anonymous.get("/attachments/12/view", follow_redirects=False)
    assert redirect.status_code == 303 and redirect.headers["location"] == "/login?next=%2Fattachments%2F12%2Fview", "沒登入：登入後回到這一頁"
    nobody = make_client("nobody", ["request:user"])
    denied = nobody.get("/attachments/12/view")
    assert denied.status_code == 403 and "權限不足" in denied.text
    for client in (viewer, boss):  # 唯讀的同仁也看得到（跟下載附件同一個權限）
        page = client.get("/attachments/12/view")
        assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
        assert "/static/js/doc-view.js" in page.text and "/static/css/docview.css" in page.text


def test_the_view_page_keeps_the_strict_security_headers_and_has_no_inline_script(boss):
    response = boss.get("/attachments/12/view")
    csp = response.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp and "'unsafe-inline'" not in csp.split("style-src")[0]
    assert response.headers["x-content-type-options"] == "nosniff" and response.headers["x-frame-options"] == "DENY"
    html = (STATIC / "doc-view.html").read_text(encoding="utf-8")
    scripts = [line for line in html.splitlines() if "<script" in line]
    assert all("src=" in line for line in scripts), "沒有行內腳本"
    assert 'type="module" src="/static/js/doc-view.js"' in html


def test_a_non_numeric_id_is_not_a_page(boss):
    assert boss.get("/attachments/abc/view").status_code == 422


def test_the_markdown_content_is_still_served_as_plain_text_in_a_sandbox(boss, viewer):
    card = new_card(boss, "文件卡片")
    detail = upload(boss, card["id"], "README.md", "# 標題\n\n內容".encode()).json()
    attachment = detail["attachments"][0]
    assert attachment["inline"] is True
    shown = viewer.get(f"/api/attachments/{attachment['id']}")
    assert shown.status_code == 200 and shown.content.decode() == "# 標題\n\n內容"
    assert shown.headers["content-type"].startswith("text/plain") and shown.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in shown.headers["content-security-policy"], "內容本身仍然不能在本系統網域執行任何腳本"
    assert "filename*=UTF-8''README.md" in shown.headers["content-disposition"], "檢視頁靠這個標頭讀檔名"


def test_an_attachment_on_an_admin_only_board_is_not_found_for_the_viewer(boss, viewer):
    board_id = make_board(boss, "管理部專用", "admin")
    lists = boss.get("/api/board", params={"boardId": board_id}).json()["lists"]
    list_id = lists[0]["id"] if lists else boss.post("/api/lists", json={"boardId": board_id, "title": "列表"}).json()["lists"][0]["id"]
    card = boss.post("/api/cards", json={"listId": list_id, "title": "機密文件"}).json()
    attachment = upload(boss, card["id"], "secret.md", b"# secret").json()["attachments"][0]
    assert boss.get(f"/api/attachments/{attachment['id']}").status_code == 200
    assert viewer.get(f"/api/attachments/{attachment['id']}").status_code == 404, "檢視頁拿不到內容，會顯示「找不到」"


# ── 前端 ─────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def result(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("doc_view_ui")
    (tmp_path / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    for source in JS_DIR.glob("*.js"):
        shutil.copy(source, tmp_path / source.name)
    for name in ("report_dom_shim.mjs", "run_doc_view.mjs"):
        shutil.copy(HARNESS / name, tmp_path / name)
    done = subprocess.run(["node", "run_doc_view.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@needs_node
def test_a_markdown_file_is_shown_formatted_with_a_switch_to_plain_text(result):
    view = result["view"]
    formatted = view["formatted"]
    assert formatted["mode"] == "markdown" and formatted["h1"] == ["管理部 TODO"], "標題排成標題，不是一整面純文字"
    assert formatted["items"] == ["第一項", "第二項"] and formatted["headCells"] == ["名稱", "說明"] and formatted["tableCells"] == ["看板", "列表與卡片"]
    assert "const a = 1;" in "".join(formatted["code"]) and "行內程式碼" in formatted["code"] and formatted["bold"] == ["粗體"] and formatted["pre"] == 1
    assert formatted["rawPre"] == 0 and formatted["links"] == ["https://example.com/doc"]
    assert view["plain"]["mode"] == "raw" and view["plain"]["isExactSource"] is True and view["plain"]["h1"] == 0, "純文字顯示的是原始內容，一個字都沒動"
    assert view["plain"]["pressed"] == ["false", "true"] and view["back"]["mode"] == "markdown" and view["back"]["h1"] == 1 and view["back"]["pressed"] == ["true", "false"]
    assert view["tabLabels"] == ["排版", "純文字"] and "README.md" in view["title"]
    assert view["download"] == [["下載原檔", "/api/attachments/7?download=1"]], "隨時可以下載原始檔案"
    assert view["tabsDisabled"] == [False, False] and view["note"] == 0


@needs_node
def test_a_very_large_file_is_shown_as_plain_text_only(result):
    large = result["large"]
    assert large["mode"] == "raw" and large["rawOnly"] is True and large["headings"] == 0
    assert large["formatDisabled"] is True and "檔案較大" in large["note"], "不排版，並說明原因"
    assert large["exactlyAtLimit"] == "markdown", "剛好在上限內的還是排版"


@needs_node
def test_hostile_content_never_becomes_a_script_an_image_or_a_dangerous_link(result):
    evil = result["evil"]
    assert evil["scripts"] == 0 and evil["images"] == 0 and evil["iframes"] == 0 and evil["noInlineHandlers"] is True
    assert evil["scriptTextShown"] is True, "看起來像標籤的文字原樣顯示成文字"
    assert evil["hrefs"] == ["https://evil.example/a.png", "https://example.com/ok", "mailto:a@example.com"], \
        "只有 http(s) 與 mailto：javascript: 不會變成連結；圖片不載入（沒有 img），只是一個普通連結"


@needs_node
def test_the_file_name_comes_from_the_response_header(result):
    assert result["fileName"] == {"encoded": "測試 README.md", "plain": "README.md", "broken": "", "none": "", "empty": ""}
    assert result["bom"] == {"stripped": "# 標題", "untouched": "# 標題", "empty": ""}
    assert result["message"] == "找不到這個附件"


@needs_node
def test_card_attachment_links_open_markdown_in_the_viewer_and_everything_else_as_before(result):
    links = {item[0]: item[1:] for item in result["cardLinks"]}
    assert links["README.md"][0] == "/attachments/1/view" and links["README.md"][1] == "_blank" and "排版" in links["README.md"][2]
    assert links["NOTES.MD"][0] == "/attachments/2/view", "大寫的 .MD 也一樣"
    assert links["報價.pdf"][0] == "/api/attachments/3" and links["報價.pdf"][2] is None, "PDF 照舊直接開"
    assert links["備註.txt"][0] == "/api/attachments/4", "純文字檔照舊"
    assert links["表格.xlsx"][0] == "/api/attachments/5?download=1" and links["表格.xlsx"][1] is None, "不能直接顯示的類型照舊下載"
    assert links["notes.md.bak"][0] == "/api/attachments/6?download=1", "只有副檔名是 .md 的才用檢視頁"
    assert result["cardDownloads"] == [f"/api/attachments/{n}?download=1" for n in range(1, 7)], "每個附件旁邊的下載鈕都在"


def test_table_cells_keep_a_minimum_width_so_a_short_column_is_not_squeezed_into_one_character_per_line():
    """使用者回報（2026-12-03）：表格第一欄（例如「第一期：全貌、資料表…」）被擠成一字一行，整列拉得很長。
    原因：瀏覽器自動分欄寬時把多出來的寬度幾乎都給長文字那一欄，中文又能在任何字之間換行。每格至少 7em（真瀏覽器量過：
    HANDOFF.md 的表格總高度最低、被名稱欄撐高的列從 53 列降到 28 列、手機寬度不會左右捲）；欄位多到放不下時由外層 .md-table 捲動。"""
    import re

    css = (STATIC / "css" / "markdown.css").read_text(encoding="utf-8")
    cells = re.search(r"^\.markdown th, \.markdown td \{([^}]*)\}", css, re.M)
    assert cells and "min-width: 7em" in cells.group(1), "表格每格要有最小寬度，短的欄才不會被擠成一字一行"
    wrapper = re.search(r"^\.md-table \{([^}]*)\}", css, re.M)
    assert wrapper and "overflow-x: auto" in wrapper.group(1), "欄位多到放不下時要在表格裡左右捲，不是撐開整頁"
