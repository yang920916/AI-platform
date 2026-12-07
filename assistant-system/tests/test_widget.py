"""工具間助理對話頁（S2 最小可用）。

後端：路由與權限、CSP 相容性。前端：頁面不能有內嵌程式或樣式、程式不能用會解析 HTML 的寫法、不能把對話放進瀏覽器儲存；
純函式（串流解析、回答切塊、出處標記、處理進度、時間）用 Node 真的執行，不是只比對文字。
畫面實際長相與互動另外在瀏覽器裡驗（見 docs/ASSISTANT_HANDOFF.md）。"""

import re
import shutil
import subprocess
import tempfile
import textwrap
from pathlib import Path

import pytest
from conftest import session_cookie
from fastapi.testclient import TestClient

from backend.config import SUPPLEMENT_MARKER
from backend.main import app

STATIC = Path(__file__).resolve().parents[1] / "backend" / "static"
WIDGET_JS = sorted((STATIC / "widget").glob("*.js"))
PAGE = (STATIC / "widget.html").read_text(encoding="utf-8")


def _client() -> TestClient:
    return TestClient(app, follow_redirects=False)


# ---------- 路由與權限 ----------

def test_widget_page_needs_login_and_the_assistant_role(fake):
    client = _client()
    redirect = client.get("/widget")
    assert redirect.status_code == 303 and redirect.headers["location"] == "/login?next=/widget"
    assert client.get("/widget", cookies=session_cookie(roles=("rag:user",))).status_code == 403

    page = client.get("/widget", cookies=session_cookie())
    assert page.status_code == 200
    assert page.headers["content-type"].lower() == "text/html; charset=utf-8"
    assert page.headers["cache-control"] == "no-store"  # 內容跟登入狀態有關，不給瀏覽器或代理快取
    assert "工具間助理" in page.text and "/static/widget/app.js" in page.text


def test_root_sends_people_to_the_chat_page(fake):
    client = _client()
    assert client.get("/").headers["location"] == "/login"
    assert client.get("/", cookies=session_cookie(roles=("rag:user",))).status_code == 403
    response = client.get("/", cookies=session_cookie())
    assert response.status_code == 303 and response.headers["location"] == "/widget"


def test_widget_page_can_be_framed_by_the_portal_only(fake):
    response = _client().get("/widget", cookies=session_cookie(), headers={"host": "platform:8011"})
    csp = response.headers["content-security-policy"]
    assert "frame-ancestors 'self' http://platform:8000" in csp and "x-frame-options" not in response.headers
    assert "default-src 'self'" in csp and "unsafe-inline" not in csp and "unsafe-eval" not in csp


# ---------- CSP 相容：沒有內嵌程式或樣式 ----------

def test_page_has_no_inline_script_style_or_event_handlers():
    scripts = re.findall(r"<script\b[^>]*>", PAGE)
    assert scripts and all("src=" in tag for tag in scripts)
    assert "<style" not in PAGE.lower()
    assert not re.search(r"\sstyle\s*=", PAGE)
    assert not re.search(r"\son[a-z]+\s*=", PAGE, re.IGNORECASE)


def test_every_file_the_page_loads_is_actually_served(fake):
    wanted = set(re.findall(r'(?:src|href)="(/static/[^"]+)"', PAGE))
    for module in WIDGET_JS:
        for imported in re.findall(r'from "\./([a-z-]+\.js)"', module.read_text(encoding="utf-8")):
            wanted.add(f"/static/widget/{imported}")
    assert "/static/widget/app.js" in wanted and "/static/widget/widget.css" in wanted
    client = _client()
    for path in sorted(wanted):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers["cache-control"] == "no-cache"  # 檔案一改，瀏覽器下次就會重新驗證
    assert "javascript" in client.get("/static/widget/app.js").headers["content-type"]


# ---------- 前端不碰危險寫法 ----------

FORBIDDEN = {
    "innerHTML": r"\binnerHTML\b", "outerHTML": r"\bouterHTML\b", "insertAdjacentHTML": r"\binsertAdjacentHTML\b",
    "document.write": r"document\s*\.\s*write", "eval": r"\beval\s*\(", "new Function": r"new\s+Function\b",
    "inline style attribute": r"setAttribute\(\s*[\"']style[\"']", "localStorage": r"\blocalStorage\b",
    "sessionStorage": r"\bsessionStorage\b", "indexedDB": r"\bindexedDB\b",
}


@pytest.mark.parametrize("module", WIDGET_JS, ids=lambda path: path.name)
def test_widget_code_never_builds_html_or_stores_conversations_in_the_browser(module):
    text = module.read_text(encoding="utf-8")
    for name, pattern in FORBIDDEN.items():
        assert not re.search(pattern, text), f"{module.name} 使用了 {name}"


def test_supplement_marker_is_the_same_in_the_page_and_the_backend():
    declared = re.search(r'SUPPLEMENT_MARKER = "([^"]+)"', (STATIC / "widget" / "format.js").read_text(encoding="utf-8"))
    assert declared and declared.group(1) == SUPPLEMENT_MARKER


def test_embedded_widget_minimizes_through_the_parent_and_accepts_theme_only():
    text = (STATIC / "widget" / "app.js").read_text(encoding="utf-8")
    assert 'const embedded = window.parent !== window' in text  # OAuth 回來即使沒有 query string 仍能辨識 iframe
    assert 'els.app.classList.add("embedded")' in text, "放在首頁視窗裡時，版面靠 .app.embedded 切換"
    # 浮動視窗的外框已經有縮小與關閉鈕，助理頁不再自己送「關閉」，也不再接管「返回工具間」連結
    assert 'type: "platform-assistant-close"' not in text and "portalLink" not in text
    assert 'type: "platform-assistant-minimize"' in text  # Esc 仍然縮小視窗
    assert 'event.source !== window.parent' in text
    assert 'event.data.type !== "platform-theme"' in text
    assert 'event.data.theme === "light" || event.data.theme === "dark"' in text
    assert "question" not in text[text.index('window.addEventListener("message"'):text.index("// ---------- 捲動")]


# ---------- 純函式：用 Node 真的執行 ----------

NODE_CHECKS = textwrap.dedent(
    """
    import assert from "node:assert/strict";
    import { createSseParser, readEvents } from "./stream.mjs";
    import { SUPPLEMENT_MARKER, foldProgress, formatMs, groupByDay, groupSources, nextFeedback, parseTime, shortTime, splitAnswer } from "./format.mjs";

    // --- SSE：一次只餵一個字元、\\r\\n 換行、註解行、壞掉的事件、結尾沒有空白行 ---
    const events = [];
    const parser = createSseParser((event) => events.push(event));
    const raw = ': keep-alive\\r\\n\\r\\ndata: {"type":"delta","text":"出差"}\\r\\n\\r\\ndata: not json\\n\\ndata: {"type":"done"}';
    for (const char of raw) parser.feed(char);
    assert.deepEqual(events, [{ type: "delta", text: "出差" }], "還沒收到結尾空白行的事件先不處理");
    parser.flush();
    assert.deepEqual(events.map((e) => e.type), ["delta", "done"]);

    // --- 整個串流：中文被切在網路片段中間也不能變亂碼 ---
    const body = new TextEncoder().encode(
      'data: {"type":"conversation","id":"c-1"}\\n\\ndata: {"type":"delta","text":"報帳需附發票【】"}\\n\\ndata: {"type":"done"}\\n\\n');
    for (const size of [1, 2, 3, 4, 5, 7, 11]) {
      const chunks = [];
      for (let i = 0; i < body.length; i += size) chunks.push(body.slice(i, i + size));
      const got = [];
      const response = new Response(new ReadableStream({ start(c) { chunks.forEach((x) => c.enqueue(x)); c.close(); } }));
      await readEvents(response, (event) => got.push(event));
      assert.deepEqual(got.map((e) => e.text ?? e.id ?? e.type), ["c-1", "報帳需附發票【】", "done"], `片段大小 ${size}`);
    }

    // --- 回答切成兩塊 ---
    assert.deepEqual(splitAnswer("只有公司資料 [1]。"), { main: "只有公司資料 [1]。", supplement: "" });
    const both = splitAnswer(`依規定要簽核 [1]。\\n${SUPPLEMENT_MARKER}\\n一般來說要留存收據。`);
    assert.equal(both.main, "依規定要簽核 [1]。");
    assert.equal(both.supplement, "一般來說要留存收據。");
    assert.deepEqual(splitAnswer("整則都是常識", "general"), { main: "", supplement: "整則都是常識" });
    assert.deepEqual(splitAnswer("知識庫連不上時的常識", "unavailable"), { main: "", supplement: "知識庫連不上時的常識" });
    // 串流中標記只到一半：不顯示那半截字；整段結束後（不是串流）才照原樣顯示
    const half = `回答。\\n${SUPPLEMENT_MARKER.slice(0, 5)}`;
    assert.equal(splitAnswer(half, "grounded", { streaming: true }).main, "回答。\\n");
    assert.equal(splitAnswer(half, "grounded").main, half);
    assert.equal(splitAnswer("結尾是正常的字", "grounded", { streaming: true }).main, "結尾是正常的字");

    // --- 出處分組：回答引用到的放上面，其餘收起來；沒標引用或全部引用就全部列出 ---
    const five = [1, 2, 3, 4, 5].map((n) => ({ n, title: `文件${n}` }));
    const grouped = groupSources(five, "管理部負責開發 [4]，另有專案管理系統 [5]。又提到 [4]，還有 [99] 和 [123]。");
    assert.deepEqual([grouped.shown.map((s) => s.n), grouped.others.map((s) => s.n)], [[4, 5], [1, 2, 3]]);
    assert.deepEqual(groupSources(five, "沒有任何引用標記").others, [], "模型忘了標引用：不能把出處藏起來");
    assert.deepEqual(groupSources(five, "").shown.length, 5, "串流中還沒有回答：全部列出");
    assert.deepEqual(groupSources(five, "[1][2][3][4][5]").others, [], "全部都引用：沒有要收起來的");
    assert.deepEqual(groupSources([], "[1]"), { shown: [], others: [] });

    // --- 歷史對話依日期分組（今天／昨天／過去 7 天／更早；沒有項目的組不出現；組內維持原本的順序） ---
    const now = new Date(2026, 10, 24, 15, 0);
    const at = (daysAgo, hour = 10) => new Date(2026, 10, 24 - daysAgo, hour, 0).toISOString();
    const days = groupByDay([
      { id: "a", updated_at: at(0, 14) }, { id: "b", updated_at: at(0, 1) }, { id: "c", updated_at: at(1) },
      { id: "d", updated_at: at(3) }, { id: "e", updated_at: at(7) }, { id: "f", updated_at: at(8) },
      { id: "g", updated_at: at(40) }, { id: "h", updated_at: "不是時間" }], now);
    assert.deepEqual(days.map((g) => [g.label, g.items.map((i) => i.id).join("")]),
      [["今天", "ab"], ["昨天", "c"], ["過去 7 天", "de"], ["更早", "fgh"]]);
    assert.deepEqual(groupByDay([{ id: "x", updated_at: at(30) }], now).map((g) => g.label), ["更早"], "沒有項目的組不出現");
    assert.deepEqual([groupByDay([], now), groupByDay(null, now)], [[], []]);
    assert.equal(groupByDay([{ id: "late", updated_at: at(0, 23) }], new Date(2026, 10, 24, 0, 30))[0].label, "今天", "同一天（本地日期）就是今天");

    // --- 處理進度：每個步驟留最新一筆，依固定順序 ---
    const steps = foldProgress([
      { type: "progress", step: "understand", status: "running" },
      { type: "progress", step: "understand", status: "done", ms: 12, rewritten: true },
      { type: "progress", step: "retrieve", status: "running" },
      { type: "progress", step: "retrieve", status: "done", ms: 340, found: 3, collections: 2, failed: false },
      { type: "progress", step: "generate", status: "running", deep: true }]);
    assert.deepEqual(steps.map((s) => s.label), ["理解問題（已結合前文）", "查詢知識庫：找到 3 筆依據", "深入思考並產生回答"]);
    assert.deepEqual(steps.map((s) => s.done), [true, true, false]);
    assert.deepEqual(steps.map((s) => s.ms), [12, 340, null]);
    assert.match(foldProgress([{ step: "retrieve", status: "done", ms: 5, found: 0, failed: true }])[0].label, /連線失敗/);
    // 改寫後的問法查不到、改用原本的問法才查到：處理過程要看得出來
    assert.equal(foldProgress([{ step: "retrieve", status: "done", ms: 9, found: 2, fallback: true }])[0].label, "查詢知識庫：找到 2 筆依據（改用原本的問法查到）");
    assert.equal(foldProgress([{ step: "retrieve", status: "done", ms: 9, found: 2 }])[0].label, "查詢知識庫：找到 2 筆依據");
    assert.deepEqual(foldProgress(null), []);

    // --- 排隊：說明在排隊、輪到會自動開始，不報還有幾位（就算事件帶了 ahead 也不顯示）；排在所有步驟之前 ---
    const queued = foldProgress([
      { type: "progress", step: "queue", status: "running", ahead: 3, gateway: true },
      { type: "progress", step: "understand", status: "running" }]);
    assert.deepEqual(queued.map((s) => s.label), ["排隊中，輪到時會自動開始處理…", "理解問題"]);
    assert.ok(!queued[0].label.includes("位") && !queued[0].label.includes("3"), "不顯示還有幾位");
    assert.equal(foldProgress([{ step: "queue", status: "running" }])[0].done, false);
    const waited = foldProgress([{ step: "queue", status: "done", ms: 4000 }])[0];
    assert.deepEqual([waited.label, waited.done, waited.ms], ["輪到了，開始處理", true, 4000]);

    // --- 自我檢查：排在最後一步；只是提醒，不寫「錯誤」 ---
    const checking = foldProgress([
      { type: "progress", step: "generate", status: "done", ms: 5 },
      { type: "progress", step: "check", status: "running" }]);
    assert.deepEqual(checking.map((s) => [s.label, s.done]), [["產生回答", true], ["自我檢查", false]]);
    const checkLabel = (event) => foldProgress([{ type: "progress", step: "check", status: "done", ...event }])[0].label;
    assert.equal(checkLabel({ flagged: 2, skipped: false }), "自我檢查：2 句找不到依據");
    assert.equal(checkLabel({ flagged: 0, skipped: false }), "自我檢查：每句都有依據");
    assert.equal(checkLabel({ flagged: 0, skipped: true }), "自我檢查：略過");

    // --- 回饋：再按同一顆是收回，按另一顆是改成另一個評價 ---
    assert.equal(nextFeedback(null, "helpful"), "helpful");
    assert.equal(nextFeedback("helpful", "helpful"), null, "再按一次同一顆就收回");
    assert.equal(nextFeedback("helpful", "not_helpful"), "not_helpful");
    assert.equal(nextFeedback("not_helpful", "not_helpful"), null);

    // --- 時間 ---
    assert.equal(formatMs(340), "340 毫秒");
    assert.equal(formatMs(2450), "2.5 秒");
    const stamp = parseTime("2026-11-24 13:04:11.123456+00:00");
    assert.equal(stamp.getTime(), Date.UTC(2026, 10, 24, 13, 4, 11, 123), "Postgres 格式（含空白與微秒）要能解析");
    assert.equal(parseTime("不是時間"), null);
    assert.match(shortTime("2026-11-24 13:04:11.123456+00:00", stamp), /^\\d\\d:\\d\\d$/);
    assert.match(shortTime("2026-11-24 13:04:11.123456+00:00", new Date(stamp.getTime() + 3 * 86400000)), /^\\d+\\/\\d+$/);
    console.log("node checks passed");
    """
)


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 Node.js 才能執行前端純函式的檢查")
def test_pure_front_end_functions_work_when_actually_executed():
    with tempfile.TemporaryDirectory() as folder:
        for name in ("stream", "format"):
            shutil.copy(STATIC / "widget" / f"{name}.js", Path(folder) / f"{name}.mjs")
        script = Path(folder) / "checks.mjs"
        script.write_text(NODE_CHECKS, encoding="utf-8")
        result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr or result.stdout
    assert "node checks passed" in result.stdout


# ---------- 側欄底部：隱私說明＋兩個功能列 ----------

def test_sidebar_footer_is_a_collapsible_privacy_line_and_two_matching_rows():
    foot = re.search(r'<div class="side-foot">(.*?)\n      </div>', PAGE, re.S).group(1)
    # 隱私說明：預設收合的 details，摘要永遠看得到「只有你本人看得到」，完整三句在清單裡（由程式依 /api/status 填入）
    assert re.search(r'<details class="privacy">\s*<summary data-icon="lock"[^>]*>對話只有你本人看得到</summary>\s*<ul class="privacy-list" id="privacy"></ul>', foot)
    assert "<details class=\"privacy\" open" not in foot, "預設收合，不占側欄的空間"
    # 兩個功能列用同一個樣式；管理入口預設藏起來（只有管理者由程式顯示），刪除放最後
    rows = re.findall(r'<(a|button) class="foot-item( danger)?" id="([a-z-]+)"([^>]*)>', foot)
    assert [(tag, danger.strip(), ident) for tag, danger, ident, _ in rows] == [("a", "", "admin-link"), ("button", "danger", "delete-all")]
    assert " hidden" in rows[0][3] and 'target="_top"' in rows[0][3]
    assert 'href="/widget" target="_top">回到助理' in (STATIC / "admin.html").read_text(encoding="utf-8")
    assert 'type="button"' in rows[1][3], "刪除按鈕不能是會送出表單的按鈕"
    # 舊的樣式不再用：整段隱私文字框、底線連結
    assert 'class="btn link' not in foot and "<p class=\"privacy\"" not in foot


def test_every_icon_in_the_widget_page_is_defined_and_footer_styles_exist():
    icons = (STATIC / "widget" / "icons.js").read_text(encoding="utf-8")
    defined = set(re.findall(r"^  (\w+): \[", icons, flags=re.M))
    wanted = set(re.findall(r'data-icon="(\w+)"', PAGE))
    assert {"lock", "sliders", "trash"} <= wanted and wanted <= defined, sorted(wanted - defined)
    css = (STATIC / "widget" / "widget.css").read_text(encoding="utf-8")
    for selector in (".foot-item", ".foot-item.danger:hover", ".privacy-list", ".privacy > summary", ".privacy[open] > summary::after"):
        assert selector in css, selector
    # hidden 屬性要能藏起有 display 的功能列（管理入口對一般員工必須看不到）
    assert "[hidden] { display: none !important; }" in css
    # 沒有人再用的舊樣式要一起拿掉
    assert ".btn.link" not in css and ".btn.danger" not in css


def test_the_admin_entry_is_only_shown_to_admins_by_the_script():
    app = (STATIC / "widget" / "app.js").read_text(encoding="utf-8")
    assert '$("admin-link").hidden = !status.is_admin' in app
    assert "privacyLines(status)" in app and "textContent = `${status.privacy_notice}" not in app


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 Node.js 才能執行前端純函式的檢查")
def test_privacy_lines_split_the_notice_into_scannable_sentences():
    checks = textwrap.dedent(
        """
        import assert from "node:assert/strict";
        import { privacyLines } from "./format.mjs";

        const status = { privacy_notice: "對話只有你本人看得到；管理者只看不含內容的統計。", retention_days: 90, backup_notice: "刪除後，舊備份仍可能保留到既有備份輪替完成。" };
        assert.deepEqual(privacyLines(status), [
          "對話只有你本人看得到；管理者只看不含內容的統計。", "對話保留 90 天後自動刪除。", "刪除後，舊備份仍可能保留到既有備份輪替完成。"]);
        // 缺的句子就不列，不顯示 undefined 或空行
        assert.deepEqual(privacyLines({ privacy_notice: "只有你看得到。", retention_days: 0 }), ["只有你看得到。"]);
        assert.deepEqual(privacyLines({ retention_days: 30 }), ["對話保留 30 天後自動刪除。"]);
        assert.deepEqual(privacyLines({ privacy_notice: "  ", backup_notice: null, retention_days: "abc" }), []);
        assert.deepEqual(privacyLines(null), []);
        assert.ok(privacyLines(status).every((line) => !line.includes("undefined") && line === line.trim()));
        console.log("node checks passed");
        """
    )
    with tempfile.TemporaryDirectory() as folder:
        shutil.copy(STATIC / "widget" / "format.js", Path(folder) / "format.mjs")
        script = Path(folder) / "checks.mjs"
        script.write_text(checks, encoding="utf-8")
        result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr or result.stdout
    assert "node checks passed" in result.stdout


# ---------- 頂端工具列與歡迎畫面（首頁浮動視窗裡也要好看）----------

def test_top_bar_has_two_tool_buttons_and_the_portal_link_only_for_the_full_page():
    top = re.search(r'<header class="top">(.*?)</header>', PAGE, re.S).group(1)
    assert re.search(r'<button class="tool-btn only-narrow" id="toggle-side" type="button" aria-label="歷史對話"[^>]*data-icon="menu"[^>]*><span class="label">歷史對話</span></button>', top)
    assert re.search(r'<button class="tool-btn accent only-narrow" id="new-chat-top" type="button" aria-label="新對話"[^>]*data-icon="plus"[^>]*><span class="label">新對話</span></button>', top)
    assert 'id="portal-link"' in top and 'href="/portal"' in top, "整頁（不在浮動視窗裡）仍然有返回工具間"
    # 只有圖示的按鈕也要有名稱給螢幕閱讀器
    assert top.count("aria-label=") == 2
    app = (STATIC / "widget" / "app.js").read_text(encoding="utf-8")
    assert '$("new-chat-top").addEventListener("click", newChat)' in app and 'els.newChat.addEventListener("click", newChat)' in app


def test_embedded_window_has_no_duplicate_title_return_link_or_privacy_line():
    css = (STATIC / "widget" / "widget.css").read_text(encoding="utf-8")
    block = css[css.index("@media (max-width: 720px)"):]
    for rule in (".app.embedded .top-title, .app.embedded .top-link { display: none; }", ".app.embedded .hint { display: none; }",
                 ".app.embedded .side-brand { display: none; }", ".app.embedded .top .tool-btn .label { display: inline; }"):
        assert rule in block, rule
    # 平常（不在浮動視窗裡）只有圖示；文字標籤只在 .embedded 顯示
    assert ".tool-btn .label { display: none; }" in css
    assert ".tool-btn.only-narrow { display: inline-flex; }" in block


def test_welcome_is_a_compact_list_that_fits_a_small_window():
    app = (STATIC / "widget" / "app.js").read_text(encoding="utf-8")
    rows = re.findall(r'\["(book|shield|lock)", "([^"]+)", [`"]([^`"]+)[`"]\]', app)
    assert [name for name, _, _ in rows] == ["book", "shield", "lock"]
    for _, title, text in rows:
        # 小視窗每列只有一行說明：標題與說明都要短（${days} 之類的變數算 2 個字）
        assert len(title) <= 10 and len(re.sub(r"\$\{[^}]+\}", "00", text)) <= 24, (title, text)
    assert 'h("p", { class: "hero-sub" }, "直接輸入你的問題，我會先查公司知識庫。")' in app
    css = (STATIC / "widget" / "widget.css").read_text(encoding="utf-8")
    narrow = css[css.index("@media (max-width: 780px)"):css.index("@media (max-width: 720px)")]
    assert ".hero-card + .hero-card { border-top: 1px solid var(--line); }" in narrow, "窄螢幕三個重點用細線分隔、收成一張卡"
    assert ".hero-cards { display: block;" in narrow


# ---------- 回答下面的按鈕，與「把這題送給管理部」的確認視窗 ----------

@pytest.mark.skipif(shutil.which("node") is None, reason="需要 Node.js 才能執行前端純函式的檢查")
def test_action_links_and_the_send_row_rules_work_when_actually_executed():
    checks = textwrap.dedent(
        """
        import assert from "node:assert/strict";
        import { SUBMIT_STATES, actionHref, canSubmit, submitView } from "./format.mjs";

        // 按鈕的去處：站內路徑、http(s) 網址、{host} 換成目前的主機名稱；其他一律不給
        assert.equal(actionHref("/portal"), "/portal");
        assert.equal(actionHref("https://example.com/a?b=1"), "https://example.com/a?b=1");
        assert.equal(actionHref("http://{host}:8004/", "ai.corp.example"), "http://ai.corp.example:8004/");
        assert.equal(actionHref("http://{HOST}:8004/{host}", "10.0.0.5"), "http://10.0.0.5:8004/10.0.0.5");
        assert.equal(actionHref("http://{host}:8004/", ""), null, "不知道主機名稱就不能用一個沒填好的網址");
        for (const bad of ["javascript:alert(1)", "JAVASCRIPT:alert(1)", "data:text/html,x", "//evil.com", "/\\\\evil.com", "ftp://x.com", "meeting", "", null, undefined,
                           "http://", "https:///path", "/a b", "/a\\nb"]) {
          assert.equal(actionHref(bad, "h"), null, String(bad));
        }

        // 只有「知識庫查不到」而且已經存下來的回答才出現送出
        assert.deepEqual(SUBMIT_STATES, ["general", "not_found"]);
        assert.equal(canSubmit("general", "m-1"), true);
        assert.equal(canSubmit("not_found", "m-1"), true);
        for (const state of ["grounded", "partial", "unavailable", "", undefined]) assert.equal(canSubmit(state, "m-1"), false, String(state));
        assert.equal(canSubmit("general", ""), false, "沒存成功（沒有 id）不能送");
        assert.equal(canSubmit("general", null), false);
        assert.equal(canSubmit("general", "m-1", ""), false, "沒有任何內容的回答不能送");

        // 那一列顯示什麼
        const ask = submitView(null);
        assert.equal(ask.kind, "ask");
        assert.equal(ask.button, "把這題送給管理部");
        const now = new Date("2026-11-26T15:00:00");
        const sent = submitView({ status: "sent", sent_at: "2026-11-26T14:03:00" }, now);
        assert.deepEqual([sent.kind, sent.button, sent.text], ["sent", "", "已送給管理部（14:03）"]);
        assert.equal(submitView({ status: "sent", sent_at: "2026-11-20T09:05:00" }, now).text, "已送給管理部（11/20）");
        assert.equal(submitView({ status: "sent" }, now).text, "已送給管理部");
        const retry = submitView({ status: "failed" });
        assert.deepEqual([retry.kind, retry.button], ["retry", "再送一次"]);
        assert.equal(submitView(undefined).kind, "ask");
        console.log("node checks passed");
        """
    )
    with tempfile.TemporaryDirectory() as folder:
        shutil.copy(STATIC / "widget" / "format.js", Path(folder) / "format.mjs")
        script = Path(folder) / "checks.mjs"
        script.write_text(checks, encoding="utf-8")
        result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr or result.stdout
    assert "node checks passed" in result.stdout


def test_the_answer_view_renders_buttons_and_the_send_row_only_from_what_the_server_gave():
    render = (STATIC / "widget" / "render.js").read_text(encoding="utf-8")
    app = (STATIC / "widget" / "app.js").read_text(encoding="utf-8")
    assert 'case "actions":' in render and "model.actions = Array.isArray(event.items) ? event.items : [];" in render
    # 按鈕的網址一律先過 actionHref；不安全的不畫；最多 3 顆；點了通知一次再開新分頁
    assert "actionHref(action.url, location.hostname)" in render and ".slice(0, 3)" in render
    assert 'target: "_blank", rel: "noopener"' in render and "onAction(action.id)" in render
    # 送出一列只有「查不到、已存下來」才畫，而且要有 onSubmit
    assert "Boolean(onSubmit) && model.done && canSubmit(model.state, model.messageId, model.answer || model.notice)" in render
    # 從歷史載入也帶回按鈕與已送出的狀態
    assert "model.actions = Array.isArray(message.actions) ? message.actions : [];" in render
    assert "model.submission = message.submission && typeof message.submission === \"object\" ? message.submission : null;" in render
    # 兩個地方建立回答畫面（新問題、載入歷史）都接上
    assert app.count("onSubmit: openSubmitDialog") == 2 and app.count("onAction: trackAction") == 2
    assert 'ping("POST", `/api/buttons/${encodeURIComponent(buttonId)}/click`)' in app


def test_the_confirmation_dialog_sends_only_the_note_and_optional_department_id_after_confirmation():
    code = (STATIC / "widget" / "submit.js").read_text(encoding="utf-8")
    # 開啟時只讀預覽。確認後可帶補充說明與部門 ID，問題仍從服務端取得。
    assert code.count('api("GET"') == 1 and code.count('api("POST"') == 1
    assert 'const payload = { note: note.value };' in code
    assert 'if (department?.value) payload.department_id = department.value;' in code
    assert 'await api("POST", `/api/messages/${encodeURIComponent(messageId)}/submission`, payload)' in code
    assert code.index('api("POST"') > code.index('confirm.addEventListener("click"'), "送出只在按下「確認送出」的處理函式裡"
    # 取消、關閉鈕、按空白處、Esc 都只是關掉（回 null）
    for closer in ('onclick: () => close(null)', 'if (event.target === overlay) close(null)', 'event.key === "Escape"'):
        assert closer in code, closer
    # 送出中不能被關掉、不能連點；失敗可以再按一次
    assert "if (finished || busy) return;" in code and "if (busy) return;" in code and '"再送一次"' in code
    # 說明與無障礙：對話框語意、Esc 不連動外面的浮動視窗
    assert 'role: "dialog", "aria-modal": "true", "aria-labelledby": TITLE_ID' in code and "event.stopPropagation()" in code
    assert "你按「確認送出」之前，什麼都不會送出" in code


def test_widget_styles_cover_the_new_pieces():
    css = (STATIC / "widget" / "widget.css").read_text(encoding="utf-8")
    for selector in (".cta-row", ".cta:hover", ".send-box", '.send-box[data-kind="sent"]', ".dlg-scrim", ".dlg", ".dlg-field.quote .dlg-value", ".dlg-foot"):
        assert selector in css, selector
    html = PAGE
    assert "chat" in (STATIC / "widget" / "icons.js").read_text(encoding="utf-8") and "checkCircle" in (STATIC / "widget" / "icons.js").read_text(encoding="utf-8")
    assert "submit.js" not in html, "確認視窗由 app.js 匯入，頁面不需要另外載入"


def test_the_send_row_and_buttons_render_correctly_when_the_real_answer_view_runs():
    """真的執行 render.js（用最小的 DOM 替身）：送出那一列在三種狀態下的文字、按鈕數量，而且絕不能出現「null」「undefined」這種字
    （Element.append(null) 會寫出文字 null，這個錯誤只有真的執行才抓得到）。"""
    if shutil.which("node") is None:
        pytest.skip("需要 Node.js")
    from test_admin_ui import DOM_STUB

    checks = DOM_STUB.replace("const host = ", "const host0 = ") + textwrap.dedent(
        """
        import assert from "node:assert/strict";
        import { createAssistantView } from "./widget/render.js";

        globalThis.location = { hostname: "ai.example.com" };
        globalThis.requestAnimationFrame = (fn) => fn();
        const opened = [];
        const clicked = [];
        const makeView = (extra = {}) => createAssistantView({
          onSubmit: async (id) => { opened.push(id); return { sent_at: "2026-11-26T14:03:00" }; },
          onAction: (id) => clicked.push(id), ...extra });
        const finish = (view, state, id = "m-1", extra = []) => {
          view.apply({ type: "state", value: state });
          view.apply({ type: "notice", text: "知識庫裡沒有找到和這個問題相關的資料。" });
          view.apply({ type: "delta", text: "一般來說要看公司規定。" });
          for (const event of extra) view.apply(event);
          view.apply({ type: "done", timings: { total_ms: 900 }, deep: false, message_id: id });
        };
        const find = (el, test) => all(el, test);
        const sendBox = (view) => find(view.el, (e) => hasClass(e, "send-box"))[0];
        const row = (view) => find(view.el, (e) => hasClass(e, "cta-row"))[0];

        // 1. 查不到（常識補充）：出現「把這題送給管理部」，一顆按鈕，文字乾淨
        const general = makeView();
        finish(general, "general");
        let box = sendBox(general);
        assert.equal(box.hidden, false);
        assert.equal(box.getAttribute("data-kind") ?? box.dataset?.kind, "ask");
        assert.match(textOf(box), /這題知識庫裡沒有。可以把它交給管理部，補進知識庫。把這題送給管理部$/);
        assert.equal(find(box, (e) => e.tag === "button").length, 1);
        assert.ok(!/null|undefined/.test(textOf(box)), textOf(box));

        // 2. 按下去：用這則回答的 id 開預覽；送成功後變成「已送給管理部」，沒有按鈕、沒有 null
        await find(box, (e) => e.tag === "button")[0].fire("click");
        await new Promise((resolve) => setTimeout(resolve, 20));
        assert.deepEqual(opened, ["m-1"]);
        box = sendBox(general);
        assert.match(textOf(box), /^已送給管理部（\\d\\d:\\d\\d|^已送給管理部（\\d+\\/\\d+）$/);
        assert.equal(find(box, (e) => e.tag === "button").length, 0, "送過就不能再送");
        assert.ok(!/null|undefined/.test(textOf(box)), textOf(box));

        // 3. 取消（對話框回 null）：還是原本的樣子，可以再按
        const cancelled = makeView({ onSubmit: async () => null });
        finish(cancelled, "not_found");
        await find(sendBox(cancelled), (e) => e.tag === "button")[0].fire("click");
        await new Promise((resolve) => setTimeout(resolve, 20));
        assert.equal(sendBox(cancelled).getAttribute("data-kind") ?? sendBox(cancelled).dataset?.kind, "ask");
        assert.equal(find(sendBox(cancelled), (e) => e.tag === "button").length, 1);

        // 4. 歷史載入：已送出、送出失敗各自的畫面
        const sent = makeView();
        sent.load({ id: "m-2", role: "assistant", content: "一般來說…", state: "general", sources: [], processing: {}, deep: false,
                    submission: { status: "sent", sent_at: "2026-11-20T09:05:00" } });
        assert.match(textOf(sendBox(sent)), /^已送給管理部（11\\/20）$/);
        const failed = makeView();
        failed.load({ id: "m-3", role: "assistant", content: "一般來說…", state: "not_found", sources: [], processing: {}, deep: false, submission: { status: "failed" } });
        assert.match(textOf(sendBox(failed)), /上次沒有送成。再送一次$/);

        // 5. 不該出現的情況：有查到資料、沒有 id（停止、沒存成功）、沒有 onSubmit
        const grounded = makeView();
        finish(grounded, "grounded");
        assert.equal(sendBox(grounded).hidden, true);
        const unsaved = makeView();
        finish(unsaved, "general", "");
        assert.equal(sendBox(unsaved).hidden, true);
        const readonly = makeView({ onSubmit: null });
        finish(readonly, "general");
        assert.equal(sendBox(readonly).hidden, true);

        // 6. 按鈕：伺服器給的才畫、網址換上目前的主機、不安全的丟掉、最多 3 顆、點了通知一次
        const withButtons = makeView();
        finish(withButtons, "grounded", "m-4", [{ type: "actions", items: [
          { id: "meeting", name: "前往會議系統", url: "http://{host}:8450/" }, { id: "bad", name: "壞的", url: "javascript:alert(1)" },
          { id: "portal", name: "首頁", url: "/portal" }, { id: "a", name: "甲", url: "https://a.example.com" }, { id: "b", name: "乙", url: "https://b.example.com" }] }]);
        const links = find(row(withButtons), (e) => e.tag === "a");
        assert.deepEqual(links.map((a) => a.getAttribute("href")), ["http://ai.example.com:8450/", "/portal", "https://a.example.com"]);
        assert.ok(links.every((a) => a.getAttribute("target") === "_blank" && a.getAttribute("rel") === "noopener"));
        links[0].fire("click");
        assert.deepEqual(clicked, ["meeting"]);
        assert.ok(!/null|undefined/.test(textOf(row(withButtons))), textOf(row(withButtons)));
        const none = makeView();
        finish(none, "grounded", "m-5", [{ type: "actions", items: [] }]);
        assert.equal(row(none).hidden, true);
        console.log("node checks passed");
        """
    )
    with tempfile.TemporaryDirectory() as folder:
        widget = Path(folder) / "widget"
        widget.mkdir()
        (Path(folder) / "package.json").write_text('{"type":"module"}', encoding="utf-8")
        for module in WIDGET_JS:
            (widget / module.name).write_text(module.read_text(encoding="utf-8"), encoding="utf-8")
        script = Path(folder) / "checks.js"
        script.write_text(checks, encoding="utf-8")
        result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "node checks passed" in result.stdout


# ---------- 建議問題、輸入預測、追問、查看原文（V1-S6）----------

def _run_widget_node(checks: str) -> None:
    """把整個 widget 資料夾放進暫存目錄，用 Node 跑 checks（ES 模組）。"""
    with tempfile.TemporaryDirectory() as folder:
        widget = Path(folder) / "widget"
        widget.mkdir()
        (Path(folder) / "package.json").write_text('{"type":"module"}', encoding="utf-8")
        for module in WIDGET_JS:
            (widget / module.name).write_text(module.read_text(encoding="utf-8"), encoding="utf-8")
        script = Path(folder) / "checks.js"
        script.write_text(checks, encoding="utf-8")
        result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "node checks passed" in result.stdout


def test_suggestion_helpers_work_when_actually_executed():
    if shutil.which("node") is None:
        pytest.skip("需要 Node.js")
    _run_widget_node(textwrap.dedent(
        """
        import assert from "node:assert/strict";
        import {
          FOLLOWUP_MAX, OPENING_MAX, TYPEAHEAD_DELAY_MS, TYPEAHEAD_MAX, TYPEAHEAD_MIN_CHARS, canOpenSource, cleanSuggestions, shouldPredict,
          sourceDocumentPath, sourceNote,
        } from "./widget/format.js";

        assert.deepEqual([OPENING_MAX, TYPEAHEAD_MAX, FOLLOWUP_MAX, TYPEAHEAD_MIN_CHARS], [4, 3, 3, 2], "和企劃書預設的顯示數量一致");
        assert.ok(TYPEAHEAD_DELAY_MS >= 250, "停下打字片刻才查，不能每個字都查");

        // 伺服器給的清單：只收有編號與文字的、同樣的問題只留一個、不超過上限、壞資料不丟例外
        const raw = [
          { id: "a", question: " 出差報帳要附什麼？ " }, { id: "b", question: "出差報帳要附什麼？" }, { id: "", question: "沒有編號？" },
          { id: "c", question: "" }, { id: 5, question: "編號不是字串？" }, null, "字串", { id: "d", question: "請假怎麼申請？" },
          { id: "e", question: "第三題？" }, { id: "f", question: "第四題？" }, { id: "g", question: "第五題？" },
        ];
        assert.deepEqual(cleanSuggestions(raw), [
          { id: "a", question: "出差報帳要附什麼？" }, { id: "d", question: "請假怎麼申請？" }, { id: "e", question: "第三題？" }, { id: "f", question: "第四題？" },
        ]);
        assert.equal(cleanSuggestions(raw, 2).length, 2);
        assert.deepEqual(cleanSuggestions(null), []);
        assert.deepEqual(cleanSuggestions({ a: 1 }), []);

        assert.equal(shouldPredict(""), false);
        assert.equal(shouldPredict(" 出 "), false);
        assert.equal(shouldPredict("出差"), true);
        assert.equal(shouldPredict(undefined), false);

        // 查看原文：要有知識庫編號與文件編號；網址一律編碼（文件編號可能有斜線、中文、#）
        assert.equal(canOpenSource({ collection_id: "c", external_ref: "r" }), true);
        for (const bad of [null, {}, { collection_id: "c" }, { external_ref: "r" }, { collection_id: "", external_ref: "r" }, { collection_id: 1, external_ref: "r" }]) {
          assert.equal(canOpenSource(bad), false, JSON.stringify(bad));
        }
        assert.equal(sourceDocumentPath({ collection_id: "c-1", external_ref: "規章/出差 報帳#1" }),
          "/api/sources/document?collection_id=c-1&ref=%E8%A6%8F%E7%AB%A0%2F%E5%87%BA%E5%B7%AE%20%E5%A0%B1%E5%B8%B3%231");
        assert.equal(sourceNote({ truncated: false, content: "x" }), "");
        assert.equal(sourceNote(null), "");
        assert.equal(sourceNote({ truncated: true, content: "字".repeat(1000), total_chars: 12345 }), "文件很長，這裡只顯示前 1,000 字（全文共 12,345 字）。");
        assert.match(sourceNote({ truncated: true, content: "字" }), /^文件很長，這裡只顯示前 1 字。$/);
        console.log("node checks passed");
        """
    ))


def test_followups_and_view_source_render_correctly_when_the_real_answer_view_runs():
    """真的執行 render.js：回答之後的建議追問（只有完成後才出現、點了回報、新問題後拿掉、舊紀錄載入）與每張出處卡片的「查看原文」。
    畫面上絕不能出現「null」「undefined」。"""
    if shutil.which("node") is None:
        pytest.skip("需要 Node.js")
    from test_admin_ui import DOM_STUB

    _run_widget_node(DOM_STUB.replace("const host = ", "const host0 = ") + textwrap.dedent(
        """
        import assert from "node:assert/strict";
        import { createAssistantView } from "./widget/render.js";

        globalThis.location = { hostname: "ai.example.com" };
        globalThis.requestAnimationFrame = (fn) => fn();
        const opened = [];
        const asked = [];
        const make = (extra = {}) => createAssistantView({ onOpenSource: (s) => opened.push(s.external_ref), onFollowup: (i) => asked.push(i.id), ...extra });
        const SOURCES = [
          { n: 1, title: "出差報帳", collection_id: "c1", external_ref: "r1", snippet: "片段一" },
          { n: 2, title: "舊紀錄的出處", snippet: "沒有文件編號" },
          { n: 3, title: "另一份", collection_id: "c1", external_ref: "r3", snippet: "片段三" },
        ];
        const find = (el, test) => all(el, test);
        const followRow = (view) => find(view.el, (e) => hasClass(e, "follow-row"))[0];
        const chips = (view) => find(followRow(view), (e) => e.tag === "button");
        const openButtons = (view) => find(view.el, (e) => hasClass(e, "cite-open"));
        const clean = (view) => assert.ok(!/null|undefined/.test(textOf(view.el)), textOf(view.el));

        const view = make();
        view.apply({ type: "state", value: "grounded" });
        view.apply({ type: "citations", items: SOURCES });
        view.apply({ type: "delta", text: "要附機票 [1]。" });
        view.apply({ type: "followups", items: [{ id: "s1", question: "報帳期限是幾天？" }, { id: "s1", question: "報帳期限是幾天？" }, { id: "", question: "壞的" }, { id: "s2", question: "誰要簽核？" }] });
        assert.equal(followRow(view).hidden, true, "回答完成之前不顯示追問");
        view.apply({ type: "done", timings: { total_ms: 800 }, deep: false, message_id: "m1" });

        // 追問：完成後出現、重複與壞資料被丟掉、點了回報這一顆
        assert.equal(followRow(view).hidden, false);
        assert.match(textOf(followRow(view)), /^你可能還想問報帳期限是幾天？誰要簽核？$/);
        assert.deepEqual(chips(view).map((b) => textOf(b)), ["報帳期限是幾天？", "誰要簽核？"]);
        assert.ok(chips(view).every((b) => hasClass(b, "suggest") && b.getAttribute("type") === "button"));
        chips(view)[1].fire("click");
        assert.deepEqual(asked, ["s2"]);
        clean(view);

        // 查看原文：只有帶文件編號的出處卡片有，點了把那張出處交出去
        const buttons = openButtons(view);
        assert.equal(buttons.length, 2, "沒有文件編號的舊紀錄不顯示");
        assert.ok(buttons.every((b) => textOf(b) === "查看原文" && b.getAttribute("type") === "button"));
        buttons[0].fire("click");
        buttons[1].fire("click");
        assert.deepEqual(opened, ["r1", "r3"]);

        // 問了新問題：舊回答的追問拿掉（出處的查看原文還在）
        view.disableFollowups();
        assert.equal(followRow(view).hidden, true);
        assert.equal(openButtons(view).length, 2);

        // 沒有追問、或沒有接上處理函式：不顯示
        const none = make();
        none.apply({ type: "state", value: "grounded" });
        none.apply({ type: "done", timings: {}, deep: false, message_id: "m2" });
        assert.equal(followRow(none).hidden, true);
        const unwired = createAssistantView({});
        unwired.apply({ type: "followups", items: [{ id: "s1", question: "問？" }] });
        unwired.apply({ type: "citations", items: SOURCES });
        unwired.apply({ type: "done", timings: {}, deep: false, message_id: "m3" });
        assert.equal(followRow(unwired).hidden, true);
        assert.equal(openButtons(unwired).length, 0, "沒有接上處理函式就不畫按鈕");

        // 歷史載入：最後一則回答帶 followups 就顯示；壞資料不出錯
        const loaded = make();
        loaded.load({ id: "m4", role: "assistant", content: "答案 [1]", state: "grounded", sources: SOURCES, processing: {}, deep: false,
                      followups: [{ id: "h1", question: "歷史追問？" }, 7] });
        assert.deepEqual(chips(loaded).map((b) => textOf(b)), ["歷史追問？"]);
        const bad = make();
        bad.load({ id: "m5", role: "assistant", content: "答案", state: "grounded", sources: "壞的", processing: {}, deep: false, followups: "壞的" });
        assert.equal(followRow(bad).hidden, true);
        clean(loaded);
        console.log("node checks passed");
        """
    ))


def test_the_page_wires_suggestions_typeahead_and_view_source_without_leaking_what_is_typed():
    app = (STATIC / "widget" / "app.js").read_text(encoding="utf-8")
    page = PAGE
    # 輸入預測的容器在輸入框後面（Tab 走得到）、一開始是隱藏的
    assert re.search(r'id="typeahead"[^>]*hidden', page)
    assert page.index('class="composer-box"') < page.index('id="typeahead"') < page.index('class="hint"')
    # 打字停一下才查、只帶輸入的字；查回來時輸入框的字已經改了就丟掉；送出、新對話、Esc 都收起來
    assert "TYPEAHEAD_DELAY_MS" in app and 'api("POST", "/api/suggestions/search", { q: text })' in app
    assert "els.input.value !== text" in app and "seq !== predictSeq" in app
    assert app.count("hideTypeahead()") >= 4
    # 帶入輸入框不會自動送出；送出時內容沒被改過才算點了那顆建議（只送編號）
    assert "pendingSuggestion" in app and "payload.suggestion_id = suggestionId" in app
    assert "suggestionId && !deep" in app, "「再想深入一點」是重答同一題，不再算一次點擊"
    # 開窗建議、追問、原文都接上了
    assert 'api("GET", "/api/suggestions")' in app and "onOpenSource: openSourceDialog" in app and "onFollowup: askSuggestion" in app
    assert "disableFollowups()" in app
    # 建議問題沒有就整塊不出現；輸入的字不進任何儲存
    assert "suggestions_enabled" in app and "localStorage" not in app


def test_the_source_dialog_reads_through_the_server_and_closes_every_way():
    source = (STATIC / "widget" / "source.js").read_text(encoding="utf-8")
    assert "sourceDocumentPath(source)" in source and "renderMarkdown(content, data.content" in source
    assert 'event.key === "Escape"' in source and "event.stopPropagation()" in source, "Esc 只關這個視窗，不縮小外面的浮動視窗"
    assert "mousedown" in source and 'aria-modal' in source and "找不到這份文件，或你沒有權限查看" in source
    assert "innerHTML" not in source and "sourceNote(data)" in source
    css = (STATIC / "widget" / "widget.css").read_text(encoding="utf-8")
    for selector in (".suggest:hover", ".follow-row", ".typeahead", ".predict", ".cite-open", ".doc-dlg", ".doc-body", ".doc-text", ".hero-suggest"):
        assert selector in css, selector


def test_the_source_dialog_renders_and_closes_correctly_when_actually_executed():
    """真的執行 source.js（DOM 替身＋假的 fetch）：內容、被截短的提示、找不到的說明，而且畫面上絕不能出現「null」「undefined」
    （replaceChildren／append 收到 null 會寫出文字 null）；Esc 只關這個視窗。"""
    if shutil.which("node") is None:
        pytest.skip("需要 Node.js")
    from test_admin_ui import DOM_STUB

    _run_widget_node(DOM_STUB.replace("const host = ", "const host0 = ") + textwrap.dedent(
        """
        import assert from "node:assert/strict";
        import { openSourceDialog } from "./widget/source.js";

        const listeners = [];
        document.body = new FakeEl("body");
        document.activeElement = null;
        document.addEventListener = (type, fn, capture) => listeners.push({ type, fn, capture });
        document.removeEventListener = (type, fn) => { const i = listeners.findIndex((l) => l.fn === fn); if (i >= 0) listeners.splice(i, 1); };
        let response = null;
        const requested = [];
        globalThis.fetch = async (path) => { requested.push(path); return response; };
        const tick = () => new Promise((resolve) => setTimeout(resolve, 10));
        const source = { title: "出差報帳", collection_key: "出差規定", folder_path: ["管理部"], collection_id: "c-1", external_ref: "規章/r1" };
        const dialogText = () => textOf(document.body);
        const clean = () => assert.ok(!/null|undefined/.test(dialogText()), dialogText());

        // 1. 讀取中 → 內容；用伺服器的路徑（編碼過）；沒有被截短時沒有提示
        response = { ok: true, status: 200, json: async () => ({ title: "出差報帳規定", content: "出差回來**七天內**要報帳。", truncated: false, total_chars: 13 }) };
        openSourceDialog(source);
        assert.match(dialogText(), /讀取中/);
        await tick();
        assert.deepEqual(requested, ["/api/sources/document?collection_id=c-1&ref=%E8%A6%8F%E7%AB%A0%2Fr1"]);
        assert.equal(all(document.body, (e) => e.tag === "h2")[0].textContent, "出差報帳規定", "標題換成文件自己的標題");
        assert.match(dialogText(), /七天內/);
        assert.ok(!/文件很長/.test(dialogText()));
        assert.match(dialogText(), /出差規定 \\/ 管理部/);
        clean();

        // 2. Esc 關掉這個視窗，而且不讓事件繼續往外傳（外面的浮動視窗才不會跟著縮小）
        const escape = listeners.find((l) => l.type === "keydown" && l.capture === true);
        let stopped = false;
        escape.fn({ key: "Escape", stopPropagation: () => { stopped = true; } });
        assert.equal(stopped, true);
        assert.equal(document.body.kids.length, 0);
        assert.equal(listeners.filter((l) => l.type === "keydown").length, 0, "關掉之後不再聽鍵盤");

        // 3. 太長被截短：明講只顯示前面一段、全文多長
        response = { ok: true, status: 200, json: async () => ({ title: "長文件", content: "字".repeat(1000), truncated: true, total_chars: 5000 }) };
        openSourceDialog(source);
        await tick();
        assert.match(dialogText(), /文件很長，這裡只顯示前 1,000 字（全文共 5,000 字）。/);
        clean();
        listeners.find((l) => l.type === "keydown").fn({ key: "Escape", stopPropagation() {} });

        // 4. 找不到或沒有權限：同一句話，不說是哪一種
        response = { ok: false, status: 404, json: async () => ({ detail: "找不到這份文件，或你沒有權限查看" }) };
        openSourceDialog(source);
        await tick();
        assert.match(dialogText(), /找不到這份文件，或你沒有權限查看。/);
        clean();
        // 按關閉鈕也能關
        const closeButtons = all(document.body, (e) => e.tag === "button");
        closeButtons[0].fire("click");
        assert.equal(document.body.kids.length, 0);
        console.log("node checks passed");
        """
    ))


# ---------- 對話改名（V4-S2）----------

def test_title_helpers_work_when_actually_executed():
    if shutil.which("node") is None:
        pytest.skip("需要 Node.js")
    _run_widget_node(textwrap.dedent(
        """
        import assert from "node:assert/strict";
        import { TITLE_MAX, cleanTitle, titleToSave } from "./widget/format.js";

        assert.equal(TITLE_MAX, 60);
        assert.equal(cleanTitle("   出差　報帳\\n\\t流程   "), "出差 報帳 流程");
        assert.equal(cleanTitle("控制\\u0000字元\\u0007拿掉"), "控制 字元 拿掉");
        assert.equal(cleanTitle(null), "");
        assert.equal(cleanTitle(undefined), "");
        assert.equal(cleanTitle("   "), "");

        // 存不存：空白或沒改就不存（回 null）；改了回清理後的名稱
        assert.equal(titleToSave("   ", "舊名稱"), null);
        assert.equal(titleToSave("舊名稱", "舊名稱"), null);
        assert.equal(titleToSave("  舊名稱  ", "舊名稱"), null, "只差前後空白也算沒改");
        assert.equal(titleToSave("新 名稱", "舊名稱"), "新 名稱");
        assert.equal(titleToSave("新名稱", undefined), "新名稱");
        // 太長的截到上限，用「字」算（表情符號一個算一個）
        assert.equal(Array.from(titleToSave("字".repeat(100), "x")).length, 60);
        assert.equal(Array.from(titleToSave("🧾".repeat(80), "x")).length, 60);
        console.log("node checks passed");
        """
    ))


def test_the_rename_row_behaves_correctly_when_actually_executed():
    """真的執行 rename.js（DOM 替身）：Enter／點別處儲存、Esc 取消、輸入法選字的 Enter 不算、只會儲存或取消一次。"""
    if shutil.which("node") is None:
        pytest.skip("需要 Node.js")
    from test_admin_ui import DOM_STUB

    _run_widget_node(DOM_STUB.replace("const host = ", "const host0 = ") + textwrap.dedent(
        """
        import assert from "node:assert/strict";
        import { renameRow } from "./widget/rename.js";

        const make = (title = "舊名稱") => {
          const calls = [];
          const { el, input } = renameRow(title, { onSave: (text) => calls.push(["save", text]), onCancel: () => calls.push(["cancel"]) });
          return { el, input, calls };
        };
        const key = (input, key, extra = {}) => {
          const seen = { prevented: false, stopped: false };
          input.fire("keydown", { key, preventDefault: () => { seen.prevented = true; }, stopPropagation: () => { seen.stopped = true; }, ...extra });
          return seen;
        };

        // 長相：整列是一個輸入框，名稱帶進去、限制 60 字、有給讀屏軟體的名字
        const { el, input } = make();
        assert.ok(hasClass(el, "convo") && hasClass(el, "editing"));
        assert.equal(input.getAttribute("value"), "舊名稱");
        assert.equal(input.getAttribute("maxlength"), "60");
        assert.equal(input.getAttribute("aria-label"), "對話名稱");
        assert.equal(input.getAttribute("type"), "text");

        // Enter 儲存，帶輸入框現在的文字；之後再失焦（畫面重畫時會發生）不會再儲存第二次
        const a = make();
        a.input.value = "新名稱";
        const enter = key(a.input, "Enter");
        assert.equal(enter.prevented, true);
        a.input.fire("blur");
        key(a.input, "Escape");
        assert.deepEqual(a.calls, [["save", "新名稱"]]);

        // 中文輸入法選字時的 Enter：什麼都不做（isComposing，或 Safari 的 keyCode 229）
        const b = make();
        b.input.value = "出差";
        assert.equal(key(b.input, "Enter", { isComposing: true }).prevented, false);
        assert.equal(key(b.input, "Enter", { keyCode: 229 }).prevented, false);
        assert.deepEqual(b.calls, [], "選字還沒完成，不能儲存");
        key(b.input, "Enter");
        assert.deepEqual(b.calls, [["save", "出差"]], "選完字再按 Enter 才儲存");

        // Esc 取消，而且不讓事件往外傳（外面的浮動視窗才不會跟著縮小）；取消後失焦不會變成儲存
        const c = make();
        c.input.value = "打了一半";
        const esc = key(c.input, "Escape");
        assert.equal(esc.stopped, true);
        c.input.fire("blur");
        assert.deepEqual(c.calls, [["cancel"]]);

        // 點別處（失焦）儲存
        const d = make();
        d.input.value = "點別處儲存";
        d.input.fire("blur");
        assert.deepEqual(d.calls, [["save", "點別處儲存"]]);

        // 其他按鍵不影響；沒有名稱時輸入框是空的，不是「undefined」
        const e = make("");
        assert.equal(e.input.getAttribute("value"), "");
        assert.deepEqual(key(e.input, "a"), { prevented: false, stopped: false });
        assert.deepEqual(e.calls, []);
        assert.equal(renameRow(undefined, { onSave() {}, onCancel() {} }).input.getAttribute("value"), "", "沒有名稱時輸入框是空的");
        console.log("node checks passed");
        """
    ))


def test_the_page_wires_rename_and_never_repaints_the_list_while_editing():
    app = (STATIC / "widget" / "app.js").read_text(encoding="utf-8")
    css = (STATIC / "widget" / "widget.css").read_text(encoding="utf-8")
    icons = (STATIC / "widget" / "icons.js").read_text(encoding="utf-8")
    assert 'api("PATCH", `/api/conversations/${encodeURIComponent(item.id)}`, { title: next })' in app
    assert 'class: "convo-rename"' in app and 'icon("pencil", 15)' in app and "pencil:" in icons
    assert "titleToSave(text, item.title)" in app, "沒改或全是空白就不送"
    # 改名時不重畫清單（refreshList 在每次回答完都會呼叫），免得打到一半的字不見
    assert "if (state.renamingId === null) paintList();" in app
    # 剛進入改名：游標放進輸入框並選取全部
    assert "editor.focus();" in app and "editor.select();" in app
    # 失敗時說原因並回到原名稱；對話已經不在就重新載入清單
    assert "這個對話已經不存在了。" in app and "await refreshList();" in app
    for selector in (".convo-rename", ".convo-rename:hover", ".convo.editing", ".convo-input"):
        assert selector in css, selector
    assert "@media (hover: none) { .convo-del, .convo-rename { opacity: 0.8; } }" in css, "手機上沒有 hover，兩顆鈕要一直看得到"
