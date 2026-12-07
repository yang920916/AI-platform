"""管理頁畫面（左側導覽＋總覽／設定／上線準備）：頁面結構、圖示、純函式，以及用最小的 DOM 替身「真的執行」圖表程式。
伺服器端的行為在 test_admin.py／test_s5_tools.py；這裡只管畫面程式本身。"""

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "backend" / "static"
NEEDS_NODE = pytest.mark.skipif(shutil.which("node") is None, reason="需要 Node.js 才能執行前端程式的檢查")


def _read(*parts) -> str:
    return STATIC.joinpath(*parts).read_text(encoding="utf-8")


# ───────────── 頁面結構 ─────────────

def test_the_views_and_the_navigation_match_each_other():
    html, script = _read("admin.html"), _read("admin", "admin.js")
    views = re.findall(r'<section class="view" id="view-([a-z]+)" data-view="([a-z]+)"', html)
    assert [name for name, _ in views] == ["overview", "buttons", "sent", "settings", "launch"] and all(a == b for a, b in views)
    nav = re.findall(r'<a href="#([a-z]+)" data-view="([a-z]+)" data-icon="([a-zA-Z]+)"', html)
    assert [item[0] for item in nav] == ["overview", "buttons", "sent", "settings", "launch"] and all(a == b for a, b, _ in nav)
    # 每個畫面一開始都是隱藏的（由程式依網址顯示一個），而且有自己的標題給螢幕閱讀器。
    for name, _ in views:
        assert re.search(rf'id="view-{name}"[^>]*aria-labelledby="title-{name}"[^>]*hidden', html)
        assert f'id="title-{name}"' in html
    # 腳本認得的畫面名稱跟頁面上的一樣
    assert re.search(r'views: \{ overview: \$\("view-overview"\), buttons: \$\("view-buttons"\), sent: \$\("view-sent"\), settings: \$\("view-settings"\), launch: \$\("view-launch"\) \}', script)
    # 設定頁連到上線準備的連結、服務狀態連到設定，目標都存在
    for target in set(re.findall(r'href="#([a-z]+)"', html)):
        assert target in {"overview", "buttons", "sent", "settings", "launch"}, target


def test_the_launch_view_has_the_four_steps_in_order_with_a_status_each():
    html = _read("admin.html")
    steps = re.findall(r'<details class="step card" id="(step-[a-z]+)"', html)
    assert steps == ["step-preflight", "step-probe", "step-calibrate", "step-answers"]
    for step in steps:
        assert f'id="status-{step.removeprefix("step-")}"' in html, f"{step} 沒有狀態標籤"
    numbers = re.findall(r'<span class="step-no" aria-hidden="true">(\d)</span>', html)
    assert numbers == ["1", "2", "3", "4"]
    # 只有第一步預設展開
    assert len(re.findall(r'<details class="step card" id="step-[a-z]+" open>', html)) == 1


def test_every_icon_the_page_asks_for_is_defined():
    html = _read("admin.html")
    defined = set(re.findall(r"^  (\w+): \[", _read("widget", "icons.js"), flags=re.M))
    wanted = set(re.findall(r'data-icon="(\w+)"', html))
    assert wanted and wanted <= defined, f"icons.js 沒有這些圖示：{sorted(wanted - defined)}"


def test_the_page_never_uses_inline_style_or_unsafe_apis_in_any_of_its_scripts():
    html = _read("admin.html")
    assert "<style" not in html and not re.search(r"\sstyle=|\son\w+=", html)
    banned = r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|localStorage|sessionStorage|eval\(|setAttribute\(\s*[\"']style"
    for name in ("admin.js", "charts.js", "catalog.js", "format.js"):
        assert not re.search(banned, _read("admin", name)), f"{name} 用了不該用的 API"
    assert "/static/admin/charts.js" not in html, "charts.js 由 admin.js 匯入，頁面不需要另外載入"


def test_form_inputs_keep_the_names_the_settings_api_expects_and_the_slider_has_none():
    html = _read("admin.html")
    settings_form = re.search(r'<form id="settings".*?</form>', html, re.S).group(0)
    names = re.findall(r'<input[^>]*\bname="([a-z_]+)"', settings_form)
    assert sorted(names) == sorted(["paused", "general_knowledge_enabled", "deep_enabled", "deep_max_concurrent", "llm_model", "rag_min_score"])
    slider = re.search(r'<input type="range"[^>]*>', settings_form).group(0)
    assert "name=" not in slider, "滑桿只是數字欄位的另一種輸入方式，不能多送一個欄位"
    switches = re.findall(r'<input type="checkbox" name="[a-z_]+" role="switch">', settings_form)
    assert len(switches) == 3, "三個開關都要有 role=switch，螢幕閱讀器才會念成開關"


def test_the_stylesheet_defines_the_classes_the_script_builds():
    css = _read("admin", "admin.css")
    script = _read("admin", "admin.js") + _read("admin", "charts.js") + _read("admin", "catalog.js")
    built = set()
    for match in re.finditer(r'class: "([^"]+)"', script):  # 固定的 class
        built.update(match.group(1).split())
    for match in re.finditer(r"class: `([^`]*)`", script):  # 樣板字串：${…} 的部分是動態的（狀態、系列色），只檢查固定的字
        built.update(re.sub(r"\$\{[^}]*\}", " ", match.group(1)).split())
    assert {"tile", "check", "chip", "swatch", "mark", "tip-key", "qa-col"} <= built, "沒抓到預期的 class，這個測試本身壞了"
    missing = sorted(name for name in built if not re.search(rf"\.{re.escape(name)}\b", css))
    assert not missing, f"樣式表沒有這些 class：{missing}"
    # 深色模式用同一組變數：兩個範圍（系統偏好與 data-theme）都要覆寫圖表的系列色。
    assert css.count("--s1:") >= 3 and css.count("--s2:") >= 3
    assert "prefers-color-scheme: dark" in css and ':root[data-theme="dark"]' in css
    # 有 display 的元件要能被 hidden 屬性藏起來
    assert "[hidden] { display: none !important; }" in css


# ───────────── 前端純函式（Node）─────────────

def _node_run(checks: str, with_charts: bool = False) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "package.json").write_text('{"type":"module"}', encoding="utf-8")
        for name in ("widget", "admin"):
            (root / name).mkdir()
        for name in ("format.js", "dom.js"):
            source = STATIC / "widget" / name
            (root / "widget" / name).write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        (root / "admin" / "format.js").write_text(_read("admin", "format.js"), encoding="utf-8")
        if with_charts:
            # charts.js 用絕對路徑匯入 /static/...；放進暫存資料夾時改成相對路徑。
            (root / "admin" / "charts.js").write_text(_read("admin", "charts.js").replace("/static/widget/", "../widget/"), encoding="utf-8")
        (root / "checks.js").write_text(checks, encoding="utf-8")
        return subprocess.run(["node", str(root / "checks.js")], capture_output=True, text=True, timeout=60)


@NEEDS_NODE
def test_layout_helpers_work_when_actually_executed():
    result = _node_run(
        """
        import assert from "node:assert/strict";
        import {
          dayLabel, dirtyText, fallbackDetail, fillDays, groupChecks, niceMax, preflightStatus, probeStatus, ratioText, replayStatus, serviceView,
          sweepPoints, thresholdStatus, thresholdText, timingPairs, todayIn, verdictParts,
        } from "./admin/format.js";

        // 日期：補成連續的最近 N 天，沒有人提問的日子是 0；跨月、跨年也對
        const filled = fillDays([{ day: "2026-11-24", total: 5, deep: 1, failed: 0 }, { day: "2026-11-26", total: 38, deep: 4, failed: 2 }], 4, "2026-11-26");
        assert.deepEqual(filled.map((r) => r.day), ["2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26"]);
        assert.deepEqual(filled.map((r) => r.total), [0, 5, 0, 38]);
        assert.deepEqual(filled[3], { day: "2026-11-26", total: 38, deep: 4, failed: 2 });
        assert.deepEqual(fillDays([], 3, "2027-01-01").map((r) => r.day), ["2026-12-30", "2026-12-31", "2027-01-01"]);
        assert.deepEqual(fillDays(null, 2, "2026-03-01").map((r) => r.day), ["2026-02-28", "2026-03-01"]);
        assert.equal(fillDays([{ day: "2020-01-01", total: 9, deep: 0, failed: 0 }], 2, "2026-11-26").every((r) => r.total === 0), true, "範圍外的日子不畫");
        assert.equal(dayLabel("2026-11-05"), "11/5");
        // 「今天」要用統計的時區：UTC 的 11/25 傍晚在台北已經是 11/26
        assert.equal(todayIn("Asia/Taipei", new Date("2026-11-25T18:30:00Z")), "2026-11-26");
        assert.equal(todayIn("UTC", new Date("2026-11-25T18:30:00Z")), "2026-11-25");
        assert.match(todayIn("不存在的時區"), /^\\d{4}-\\d{2}-\\d{2}$/, "時區名稱壞掉也不能讓頁面壞掉");

        // 縱軸上限：好讀的整數，而且一半也是整數
        const cases = [[0, 4], [3, 4], [4, 4], [5, 6], [7, 8], [9, 10], [11, 12], [13, 16], [17, 20], [25, 30], [38, 40], [41, 60], [90, 100], [101, 120], [999, 1000]];
        for (const [input, expected] of cases) assert.equal(niceMax(input), expected, `niceMax(${input})`);
        for (let v = 0; v <= 2000; v += 7) {
          const max = niceMax(v);
          assert.ok(max >= v && Number.isInteger(max / 2), `niceMax(${v})=${max}`);
        }
        assert.equal(niceMax(null), 4);

        // 設定頁
        assert.equal(dirtyText({}), "");
        assert.equal(dirtyText({ paused: true, rag_min_score: 0.4 }), "有 2 項尚未儲存：暫停助理、「查不到」的門檻");
        assert.equal(dirtyText({ mystery: 1 }), "有 1 項尚未儲存：mystery");
        assert.deepEqual(serviceView(true), { tone: "warn", text: "已暫停", hint: "員工現在問不了新問題" });
        assert.equal(serviceView(false).tone, "ok");
        assert.match(thresholdText(0.45), /低於 0\\.45 分就當作查不到/);
        assert.match(thresholdText(0), /不設門檻/);
        assert.match(thresholdText(""), /不設門檻/);

        // 上線前檢查：依嚴重程度分組，空的組不列
        const checks = [{ id: "a", status: "ok" }, { id: "b", status: "fail" }, { id: "c", status: "manual" }, { id: "d", status: "ok" }, { id: "e", status: "warn" }];
        assert.deepEqual(groupChecks(checks).map((g) => [g.key, g.items.length]), [["fail", 1], ["warn", 1], ["ok", 2], ["manual", 1]]);
        assert.deepEqual(groupChecks([{ id: "a", status: "ok" }]).map((g) => g.key), ["ok"]);
        assert.deepEqual(groupChecks(null), []);
        assert.deepEqual(preflightStatus({ fail: 2, warn: 1 }), { tone: "bad", text: "2 項要處理" });
        assert.deepEqual(preflightStatus({ warn: 3 }), { tone: "warn", text: "3 項要注意" });
        assert.deepEqual(preflightStatus({ ok: 9 }), { tone: "ok", text: "自動檢查通過" });
        // 伺服器沒給 detail 時的說明：帶 HTTP 狀態碼，代理逾時（502／503／504）另外講清楚
        assert.match(fallbackDetail(504), /連線逾時.*HTTP 504/);
        assert.match(fallbackDetail(502), /HTTP 502/);
        assert.equal(fallbackDetail(500), "發生錯誤（HTTP 500），請稍後再試；一直發生請看助理的紀錄。");
        assert.equal(fallbackDetail(undefined), "發生錯誤，請稍後再試。");
        assert.equal(fallbackDetail("x"), "發生錯誤，請稍後再試。");
        assert.equal(probeStatus({ verdict: "supported" }).tone, "ok");
        assert.deepEqual(probeStatus({ verdict: "unsupported" }), { tone: "bad", text: "沒有思考內容" });
        assert.equal(probeStatus({ verdict: "error" }).text, "沒檢查成");
        assert.deepEqual(thresholdStatus(0.5), { tone: "ok", text: "已設為 0.50" });
        assert.deepEqual(thresholdStatus(0), { tone: "warn", text: "尚未設定" });
        const mode = (fail, review) => ({ fail, review });
        assert.equal(replayStatus({ modes: { fast: mode(0, 0), deep: mode(2, 1) } }).text, "2 次有問題");
        assert.equal(replayStatus({ modes: { fast: mode(0, 1) } }).tone, "warn");
        assert.deepEqual(replayStatus({ modes: { fast: mode(0, 0) } }), { tone: "ok", text: "已完成" });
        assert.equal(replayStatus(null).tone, "ok");

        // 時間比較圖的資料
        const summary = { modes: {
          fast: { first_token_ms: { p50: 800, p90: 1500 }, total_ms: { p50: 3000, p90: 9000 } },
          deep: { first_token_ms: { p50: 4000, p90: 5000 }, total_ms: { p50: 40000, p90: 90000 } } } };
        const pairs = timingPairs(summary);
        assert.deepEqual(pairs.map((p) => p.label), ["首字時間・中位", "首字時間・90%", "完整回答・中位", "完整回答・90%"]);
        assert.deepEqual([pairs[0].fast, pairs[0].deep, pairs[0].ratio], [800, 4000, "深入約慢 5.0 倍"]);
        assert.equal(pairs[2].ratio, "深入約慢 13 倍");
        const onlyFast = timingPairs({ modes: { fast: summary.modes.fast } });
        assert.deepEqual([onlyFast[0].fast, onlyFast[0].deep, onlyFast[0].ratio], [800, null, ""]);
        assert.ok(timingPairs(null).every((p) => p.fast === null && p.deep === null));
        assert.equal(ratioText(1000, 1050), "兩者差不多");
        assert.equal(ratioText(1000, 500), "深入反而快 2.0 倍");
        assert.equal(ratioText(0, 500), "");
        assert.equal(ratioText(null, 500), "");

        // 判定比例條：數量是 0 的不畫；沒標示的（跑成了但沒有判定）另列
        assert.deepEqual(verdictParts({ runs: 4, errors: 1, labelled: 2, pass: 1, review: 1, fail: 0 }).map((p) => [p.key, p.count]),
                         [["pass", 1], ["review", 1], ["error", 1], ["none", 1]]);
        assert.deepEqual(verdictParts({ runs: 2, errors: 0, labelled: 2, pass: 2, review: 0, fail: 0 }).map((p) => p.key), ["pass"]);
        assert.deepEqual(verdictParts(null), []);
        assert.deepEqual(verdictParts({ runs: 0, errors: 0, labelled: 0 }), []);

        // 校準折線圖的點：沒有標示題的那一邊是 null，不是 0
        assert.deepEqual(sweepPoints([{ threshold: 0.05, recall: 1, false_answer_rate: null }]), [{ x: 0.05, recall: 1, wrong: null }]);
        assert.deepEqual(sweepPoints(null), []);
        console.log("node checks passed");
        """
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "node checks passed" in result.stdout


# 最小的 DOM 替身：夠 dom.js 與 charts.js 跑完整個繪製流程（沒有 jsdom 可用，也不需要真的瀏覽器）。
DOM_STUB = """
class FakeNode {}
class FakeText extends FakeNode { constructor(text) { super(); this.text = text; } }
class FakeEl extends FakeNode {
  constructor(tag) {
    super(); this.tag = tag; this.attrs = new Map(); this.kids = []; this.listeners = new Map(); this.style = {}; this.hidden = false;
    this.clientWidth = 0; this.offsetWidth = 120; this.offsetHeight = 60; this.parentNode = null; this.dataset = {}; this.value = ""; // 真的輸入框的 value 預設是空字串，不是 undefined
  }
  // 輸入框、選項的 value 屬性會是 value 的初始值（真的 DOM 也是這樣）
  setAttribute(key, value) { this.attrs.set(key, String(value)); if (key === "hidden") this.hidden = true; if (key === "value") this.value = String(value); }
  getAttribute(key) { return this.attrs.has(key) ? this.attrs.get(key) : null; }
  removeAttribute(key) { this.attrs.delete(key); }
  get childNodes() { return this.kids; }
  get parentElement() { return this.parentNode; }
  closest() { return null; }
  scrollIntoView() {}
  focus() {}
  set className(value) { this.setAttribute("class", value); }
  get className() { return this.attrs.get("class") || ""; }
  get classList() {
    const self = this;
    const set = () => new Set(self.className.split(/\\s+/).filter(Boolean));
    const save = (s) => self.attrs.set("class", [...s].join(" "));
    return {
      add: (c) => { const s = set(); s.add(c); save(s); }, remove: (c) => { const s = set(); s.delete(c); save(s); },
      toggle: (c, on) => { const s = set(); (on ?? !s.has(c)) ? s.add(c) : s.delete(c); save(s); }, contains: (c) => set().has(c),
    };
  }
  _put(nodes, front) {
    const list = nodes.map((n) => (n instanceof FakeNode ? n : new FakeText(String(n))));
    list.forEach((n) => { n.parentNode = this; });
    this.kids = front ? [...list, ...this.kids] : [...this.kids, ...list];
  }
  append(...nodes) { this._put(nodes, false); }
  prepend(...nodes) { this._put(nodes, true); }
  remove() { if (this.parentNode) this.parentNode.kids = this.parentNode.kids.filter((k) => k !== this); }
  // 跟真的 DOM 一樣：先清空、再放進收到的節點（null 會變成文字「null」，這種錯誤才抓得到）
  replaceChildren(...nodes) { this.kids = []; this._put(nodes, false); }
  // 跟真的 DOM 一樣：設 textContent 會把內容換成一個文字節點，讀 textContent 會拿到底下所有文字
  set textContent(value) { this.kids = []; this._put([String(value)], false); }
  get textContent() { return textOf(this); }
  addEventListener(type, fn) { if (!this.listeners.has(type)) this.listeners.set(type, []); this.listeners.get(type).push(fn); }
  fire(type, event = {}) { for (const fn of this.listeners.get(type) || []) fn({ preventDefault() {}, ...event }); }
  querySelector(selector) { return selector === ":scope > svg" ? this.kids.find((k) => k.tag === "svg") || null : null; }
  getBoundingClientRect() { return { left: 0, top: 0, width: this.clientWidth || 600, height: 100 }; }
}
globalThis.Node = FakeNode;
globalThis.document = {
  createElement: (tag) => new FakeEl(tag), createElementNS: (_ns, tag) => new FakeEl(tag), createTextNode: (text) => new FakeText(String(text)),
};
globalThis.__observers = [];
globalThis.ResizeObserver = class { constructor(cb) { this.cb = cb; globalThis.__observers.push(this); } observe() {} disconnect() { this.gone = true; } };

const walk = (el, out = []) => { out.push(el); for (const kid of el.kids || []) if (kid instanceof FakeEl) walk(kid, out); return out; };
const all = (el, test) => walk(el).filter(test);
const hasClass = (el, name) => el.className.split(/\\s+/).includes(name);
const textOf = (el) => (el instanceof FakeText ? el.text : (el.kids || []).map(textOf).join(""));
const host = (width) => { const el = new FakeEl("div"); el.clientWidth = width; return el; };
"""


@NEEDS_NODE
def test_charts_draw_and_respond_when_actually_executed():
    result = _node_run(
        DOM_STUB
        + """
        import assert from "node:assert/strict";
        import { columnChart, lineChart, pairBars, segmentBar, segmentLegend } from "./admin/charts.js";

        const noNaN = (svg) => assert.ok(all(svg, (e) => [...e.attrs.values()].some((v) => v.includes("NaN") || v.includes("undefined"))).length === 0, "座標不能有 NaN／undefined");

        // ── 直條圖 ──
        const days = [8, 0, 0, 10, 6, 6, 38].map((total, i) => ({ day: `2026-11-${20 + i}`, total, deep: i === 6 ? 4 : 0, failed: 0 }));
        const col = host(600);
        columnChart(col, days);
        let svg = col.kids.find((k) => k.tag === "svg");
        assert.ok(svg, "有畫出 svg");
        noNaN(svg);
        assert.equal(all(svg, (e) => hasClass(e, "mark")).length, 5, "沒有人提問的日子不畫柱子");
        assert.equal(all(svg, (e) => hasClass(e, "hit")).length, 7, "每一天都有一個感應區");
        assert.deepEqual(all(svg, (e) => e.tag === "text" && hasClass(e, "tick")).map(textOf).slice(0, 3), ["0", "20", "40"], "縱軸 0／一半／上限，都是整數");
        assert.deepEqual(all(svg, (e) => hasClass(e, "val")).map(textOf), ["38"], "只標出最高的一天");
        assert.ok(all(svg, (e) => e.tag === "text" && hasClass(e, "tick") && textOf(e) === "11/26").length === 1, "最後一天一定有日期");
        const bar = all(svg, (e) => hasClass(e, "mark"))[4];
        const barBox = bar.getAttribute("d");
        assert.match(barBox, /^M[\\d.]+ [\\d.]+V[\\d.]+A4 4 0 0 1/, "資料端 4px 圓角、基線端是直角");
        const tip = col.kids.find((k) => hasClass(k, "tip"));
        assert.ok(tip.hidden, "一開始不顯示數字小卡");
        const hit = all(svg, (e) => hasClass(e, "hit"))[6];
        assert.match(hit.getAttribute("aria-label"), /11\\/26：38 則提問，其中深入思考 4 則、失敗 0 則/, "鍵盤與螢幕閱讀器也讀得到數字");
        assert.equal(hit.getAttribute("tabindex"), "0");
        hit.fire("focus");
        assert.equal(tip.hidden, false);
        assert.deepEqual(all(tip, (e) => e.tag === "strong").map(textOf), ["38", "4", "0"]);
        assert.match(textOf(tip), /11\\/26.*提問.*深入思考.*失敗/);
        assert.ok(all(svg, (e) => hasClass(e, "mark") && hasClass(e, "on")).length === 1, "被指到的柱子有反應");
        hit.fire("blur");
        assert.equal(tip.hidden, true);
        assert.equal(all(svg, (e) => hasClass(e, "on")).length, 0);

        // 容器寬度是 0（還藏著）就先不畫，顯示出來再畫；重新呼叫會換掉舊的、不會疊上去
        const hidden = host(0);
        columnChart(hidden, days);
        assert.equal(hidden.kids.filter((k) => k.tag === "svg").length, 0);
        hidden.clientWidth = 480;
        globalThis.__observers.at(-1).cb();
        assert.equal(hidden.kids.filter((k) => k.tag === "svg").length, 1);
        const before = globalThis.__observers.length;
        columnChart(hidden, days);
        assert.ok(globalThis.__observers[before - 1].gone, "舊的觀察器要收掉");
        assert.equal(hidden.kids.filter((k) => k.tag === "svg").length, 1);
        assert.equal(hidden.kids.filter((k) => hasClass(k, "tip")).length, 1, "數字小卡也只有一個");
        // 全是 0 也不會壞；窄螢幕日期標籤會變稀疏
        const flat = host(320);
        columnChart(flat, days.map((d) => ({ ...d, total: 0 })));
        assert.equal(all(flat.kids[0], (e) => hasClass(e, "mark")).length, 0);
        noNaN(flat.kids[0]);
        const month = host(320);
        columnChart(month, Array.from({ length: 30 }, (_, i) => ({ day: `2026-11-${String(i + 1).padStart(2, "0")}`, total: i % 7, deep: 0, failed: 0 })));
        const labels = all(month.kids[0], (e) => e.tag === "text" && hasClass(e, "tick") && /\\//.test(textOf(e))).map(textOf);
        assert.ok(labels.length <= 6 && labels.at(-1) === "11/30", `窄螢幕日期標籤不擠在一起：${labels}`);

        // ── 成對長條 ──
        const pairs = host(600);
        pairBars(pairs, [
          { label: "首字時間・中位", fast: 800, deep: 4000, ratio: "深入約慢 5.0 倍" },
          { label: "完整回答・中位", fast: 3000, deep: null, ratio: "" },
        ]);
        svg = pairs.kids.find((k) => k.tag === "svg");
        noNaN(svg);
        assert.equal(all(svg, (e) => hasClass(e, "mark") && hasClass(e, "s1")).length, 2);
        assert.equal(all(svg, (e) => hasClass(e, "mark") && hasClass(e, "s2")).length, 1, "沒有資料的那一條不畫，標「—」");
        assert.ok(all(svg, (e) => e.tag === "text").map(textOf).includes("—"));
        assert.ok(all(svg, (e) => e.tag === "text").map(textOf).includes("4.0 秒"), "數值直接標在長條尖端");
        const [fastBar, deepBar] = all(svg, (e) => hasClass(e, "mark")).slice(0, 2).map((e) => Number(e.getAttribute("d").match(/H([\\d.]+)A/)[1]));
        assert.ok(deepBar > fastBar * 4.5 && deepBar <= 520, "同一列兩條用同一個尺：4000 是 800 的 5 倍");
        assert.match(all(svg, (e) => e.tag === "title").map(textOf)[0], /快答・首字時間・中位：800 毫秒/, "每一條都有原生提示文字");
        const empty = host(600);
        pairBars(empty, [{ label: "x", fast: null, deep: null, ratio: "" }]);
        noNaN(empty.kids[0]);

        // ── 折線圖（校準）──
        const points = Array.from({ length: 20 }, (_, i) => ({ x: i * 0.05, recall: i < 17 ? 1 : 0, wrong: i < 5 ? 1 : i === 19 ? null : 0 }));
        const line = host(640);
        lineChart(line, points, { suggested: 0.8 });
        svg = line.kids.find((k) => k.tag === "svg");
        noNaN(svg);
        const lines = all(svg, (e) => e.tag === "path" && hasClass(e, "line"));
        assert.deepEqual(lines.map((e) => e.className.includes("s1") ? "s1" : "s2").sort(), ["s1", "s2"]);
        assert.ok(lines.every((e) => /^M/.test(e.getAttribute("d"))));
        assert.equal(all(svg, (e) => e.tag === "circle" && hasClass(e, "dot")).length, 2, "兩條線的尾端各一個圓點");
        assert.ok(all(svg, (e) => e.tag === "text").map(textOf).includes("建議 0.80"));
        assert.ok(all(svg, (e) => hasClass(e, "suggest")).length === 1);
        const gap = host(640);
        lineChart(gap, [{ x: 0, recall: null, wrong: 0.2 }, { x: 0.05, recall: 0.5, wrong: 0.1 }, { x: 0.1, recall: null, wrong: 0 }, { x: 0.15, recall: 0.9, wrong: 0 }]);
        const recallPath = all(gap.kids[0], (e) => hasClass(e, "line") && hasClass(e, "s1"))[0].getAttribute("d");
        assert.equal((recallPath.match(/M/g) || []).length, 2, "沒有標示題的地方線斷開，不連成 0");
        assert.equal((recallPath.match(/L/g) || []).length, 0);
        // 滑鼠與鍵盤都能看到各門檻的數字
        const lineHit = all(svg, (e) => hasClass(e, "hit"))[0];
        const lineTip = line.kids.find((k) => hasClass(k, "tip"));
        lineHit.fire("focus");
        assert.match(textOf(lineTip), /門檻 0\\.80/, "鍵盤focus從建議的門檻開始");
        lineHit.fire("keydown", { key: "ArrowRight" });
        assert.match(textOf(lineTip), /門檻 0\\.85/);
        lineHit.fire("keydown", { key: "ArrowLeft" });
        lineHit.fire("keydown", { key: "ArrowLeft" });
        assert.match(textOf(lineTip), /門檻 0\\.75/);
        assert.deepEqual(all(lineTip, (e) => e.tag === "strong").map(textOf), ["100%", "0%"]);
        lineHit.fire("keydown", { key: "Escape" });
        assert.equal(lineTip.hidden, true);
        lineHit.fire("pointermove", { clientX: 0 });
        assert.match(textOf(lineTip), /門檻 0\\.00/, "指標在最左邊＝第一個門檻");
        lineHit.fire("pointermove", { clientX: 99999 });
        assert.match(textOf(lineTip), /門檻 0\\.95/, "指標超出右邊也不會壞");
        assert.match(textOf(lineTip), /—/, "沒有資料的那條顯示 —");
        lineHit.fire("pointerleave");
        assert.equal(lineTip.hidden, true);

        // ── 比例條 ──
        const parts = [{ key: "pass", label: "通過", count: 3 }, { key: "fail", label: "有問題", count: 1 }];
        const bar2 = segmentBar(parts, "判定比例");
        assert.equal(bar2.getAttribute("role"), "img");
        assert.equal(bar2.getAttribute("aria-label"), "判定比例");
        assert.deepEqual(bar2.kids.map((k) => k.style.flexGrow), ["3", "1"], "寬度照數量的比例");
        assert.deepEqual(bar2.kids.map((k) => k.getAttribute("title")), ["通過 3", "有問題 1"]);
        assert.deepEqual(segmentLegend(parts).kids.map(textOf), ["通過 3", "有問題 1"], "數字寫在圖例，不印在條上");
        console.log("node checks passed");
        """,
        with_charts=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "node checks passed" in result.stdout


# ───────────── 按鈕目錄與送出紀錄的純函式（Node）─────────────

@NEEDS_NODE
def test_catalog_and_sent_helpers_work_when_actually_executed():
    result = _node_run(
        """
        import assert from "node:assert/strict";
        import { bindingText, collectionOption, dateTime, roleText, sentHint, sentTiles, submissionView, todoCardHref } from "./admin/format.js";

        assert.equal(dateTime("2026-11-26T14:03:00"), "11/26 14:03");
        assert.equal(dateTime("2026-01-05T09:05:00"), "1/5 09:05");
        assert.equal(dateTime(null), "—");
        assert.equal(dateTime("不是時間"), "—");
        assert.equal(roleText(""), "所有人");
        assert.equal(roleText("meeting:user"), "meeting:user");
        assert.equal(bindingText({ system: "rag-system", collection_key: "出差規定", external_ref: "" }), "出差規定（rag-system）／整個知識庫");
        assert.equal(bindingText({ system: "", collection_key: "出差規定", external_ref: "doc-1" }), "出差規定／文件 doc-1");
        assert.equal(collectionOption({ collection_key: "出差規定", folder_path: ["管理部", "規章"] }), "出差規定（管理部 / 規章）");
        assert.equal(collectionOption({ collection_key: "出差規定", folder_path: [] }), "出差規定");

        // 管理部 TODO 卡片的連結
        assert.equal(todoCardHref("ai.corp.example", "8453", 5, 101), "http://ai.corp.example:8453/?board=5&card=101");
        assert.equal(todoCardHref("host", "8453", 5, 101, "https:"), "https://host:8453/?board=5&card=101");
        for (const bad of [[ "", "8453", 5, 1 ], ["h", "", 5, 1], ["h", "8453", null, 1], ["h", "8453", 5, null], ["h", "8453", "5", 1]]) {
          assert.equal(todoCardHref(...bad), null);
        }

        // 送出紀錄的一列
        const where = { hostname: "ai.example.com", port: "8453", protocol: "http:" };
        const sent = submissionView({ status: "sent", sent_at: "2026-11-26T14:03:00", created_at: "2026-11-26T14:02:00", display_name: "王小美", username: "amy",
          question: "差旅補助是多少？", note: "客戶 A", attempts: 1, error: "", todo_card_id: 101, todo_board_id: 5, todo_board_title: "開發紀錄" }, where);
        assert.deepEqual([sent.time, sent.who, sent.question, sent.note, sent.status, sent.tone, sent.error, sent.card, sent.href],
          ["11/26 14:03", "王小美（amy）", "差旅補助是多少？", "客戶 A", "已送出", "ok", "", "開發紀錄 #101", "http://ai.example.com:8453/?board=5&card=101"]);
        const deleted = submissionView({ status: "sent", question: "打卡問題", suggested_department: "管理部 › 人資部",
          todo_card_id: 101, todo_board_id: 5, todo_card_deleted_at: "2026-11-26T14:05:00" }, where);
        assert.deepEqual([deleted.status, deleted.department, deleted.question, deleted.card, deleted.href],
          ["已送出", "管理部 › 人資部", "打卡問題", "TODO 卡片已刪除", null]);
        const failed = submissionView({ status: "failed", created_at: "2026-11-26T14:02:00", sent_at: null, display_name: "", username: "bob", question: "q", note: "",
          attempts: 3, error: "連不上管理部的待辦系統", todo_card_id: null, todo_board_id: null, todo_board_title: "" }, where);
        assert.deepEqual([failed.time, failed.who, failed.status, failed.tone, failed.error, failed.card, failed.href],
          ["11/26 14:02", "bob", "送出失敗（試了 3 次）", "bad", "連不上管理部的待辦系統", "", null]);
        assert.equal(submissionView({ status: "failed", attempts: 1, username: "c" }, where).status, "送出失敗");
        assert.equal(submissionView({ status: "weird", username: "d" }, where).status, "weird");
        assert.equal(submissionView({ status: "sent", sent_at: "2026-11-26T14:03:00", display_name: "amy", username: "amy" }, where).who, "amy", "姓名和帳號一樣就只寫一次");

        assert.deepEqual(sentTiles({ total: 4, sent: 3, failed: 1 }).map((t) => [t.label, t.value]), [["送出次數", "4"], ["已送出", "3"], ["送出失敗", "1"]]);
        assert.equal(sentTiles({ total: 4, sent: 3, failed: 1 })[1].hint, "佔 75%");
        assert.equal(sentTiles({}).map((t) => t.value).join(), "0,0,0");
        assert.ok(sentTiles({ total: 0 }).every((t) => !t.hint.includes("NaN") && !t.hint.includes("undefined")));
        assert.match(sentHint({ total: 120, retention_days: 365 }, 50), /已顯示 50 \\/ 120 筆。送出紀錄保留 365 天/);
        assert.equal(sentHint({ total: 3, retention_days: 0 }, 3), "");
        console.log("node checks passed");
        """
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "node checks passed" in result.stdout
