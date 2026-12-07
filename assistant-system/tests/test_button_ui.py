"""V4-S3／S4：按鈕目錄畫面。純函式用 Node 直接跑；文件挑選器與整個「挑選／試試看」流程用最小的 DOM 替身真的執行 catalog.js
（沒有 jsdom 可用），所以「挑了系統就帶入網址、名稱、代號」「角色挑選」「試試看送什麼」「讀不到清單時退回自己輸入」都是真的跑過。"""

import re
import shutil
import subprocess
import tempfile
import textwrap
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "backend" / "static"
NEEDS_NODE = pytest.mark.skipif(shutil.which("node") is None, reason="需要 Node.js")


def _run(checks: str) -> None:
    """把 widget 與 admin 兩個資料夾放進暫存目錄（catalog.js 用絕對路徑匯入 /static/widget/，放進去時改成相對路徑），用 Node 跑 checks。"""
    from test_admin_ui import DOM_STUB

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "package.json").write_text('{"type":"module"}', encoding="utf-8")
        for name in ("widget", "admin"):
            (root / name).mkdir()
            for source in (STATIC / name).glob("*.js"):
                text = source.read_text(encoding="utf-8").replace("/static/widget/", "../widget/")
                (root / name / source.name).write_text(text, encoding="utf-8")
        (root / "checks.js").write_text(DOM_STUB.replace("const host = ", "const host0 = ") + textwrap.dedent(checks), encoding="utf-8")
        result = subprocess.run(["node", str(root / "checks.js")], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "node checks passed" in result.stdout


@NEEDS_NODE
def test_picker_helpers_work_when_actually_executed():
    _run(
        """
        import assert from "node:assert/strict";
        import {
          CUSTOM, autoButtonId, bindingText, buttonPreview, collectionOption, documentOption, previewView, roleGroups, roleText, slugId, suggestFromSystem,
        } from "./admin/format.js";

        // 預設代號：btn- 加 6 個小寫英數字，跟既有的不重複，而且合乎代號規定
        const fixed = () => 0; // 永遠抽到第一個字元 a
        assert.equal(autoButtonId([], fixed), "btn-aaaaaa");
        assert.match(autoButtonId([]), /^btn-[a-z0-9]{6}$/);
        assert.match(autoButtonId(["btn-aaaaaa"], (() => { let n = 0; return () => (n++ < 6 ? 0 : 0.5); })()), /^btn-[a-z0-9]{6}$/, "撞到就重抽");
        assert.notEqual(autoButtonId(["btn-aaaaaa"], (() => { let n = 0; return () => (n++ < 6 ? 0 : 0.5); })()), "btn-aaaaaa");
        assert.ok(/^[a-z0-9][a-z0-9-]{1,39}$/.test(autoButtonId([])));

        // 表單右邊的預覽
        assert.deepEqual(buttonPreview({ name: " 前往需求提報 ", url: "http://{host}:8004/login", role: "", enabled: true }),
          { label: "前往需求提報", empty: false, where: "http://{host}:8004/login", who: "所有人", state: "啟用中", enabled: true });
        const blank = buttonPreview({});
        assert.deepEqual([blank.label, blank.empty, blank.where, blank.who, blank.enabled], ["（還沒有名稱）", true, "（還沒有網址）", "所有人", true]);
        assert.equal(buttonPreview({ name: "甲", role: "request:user" }, { label: "使用者" }).who, "有 使用者（request:user） 角色的員工");
        assert.equal(buttonPreview({ name: "甲", role: "x:y" }).who, "有 x:y 角色的員工");
        assert.equal(buttonPreview({ name: "甲", enabled: false }).state, "已停用，不會顯示給員工");
        assert.ok(!/undefined|null|NaN/.test(JSON.stringify([buttonPreview({}), buttonPreview({ name: null, url: undefined })])));

        // 綁定的白話：有看得懂的名稱就用它，綁文件有標題就顯示標題；找不到時退回舊的樣子
        const collections = [{ system: "meeting-system", collection_key: "ws-1", label: "會議知識｜示範（128 份）" }, { system: "rag-system", collection_key: "出差規定" }];
        assert.equal(bindingText({ system: "meeting-system", collection_key: "ws-1", external_ref: "" }, collections), "會議知識｜示範（128 份）／整個知識庫");
        assert.equal(bindingText({ system: "meeting-system", collection_key: "ws-1", external_ref: "r1", document_title: "報帳規定" }, collections), "會議知識｜示範（128 份）／文件「報帳規定」");
        assert.equal(bindingText({ system: "meeting-system", collection_key: "ws-1", external_ref: "r1", document_title: "" }, collections), "會議知識｜示範（128 份）／文件 r1");
        assert.equal(bindingText({ system: "rag-system", collection_key: "出差規定", external_ref: "" }, collections), "出差規定（rag-system）／整個知識庫", "清單裡的知識庫沒有名稱就退回代號");
        assert.equal(bindingText({ system: "x", collection_key: "不在清單", external_ref: "" }, collections), "不在清單（x）／整個知識庫");
        assert.equal(bindingText({ system: "", collection_key: "k", external_ref: "d" }), "k／文件 d", "沒給清單（舊用法）照舊");
        assert.equal(collectionOption({ label: "會議知識｜示範（128 份）", collection_key: "ws-1" }), "會議知識｜示範（128 份）");
        assert.equal(collectionOption({ collection_key: "出差規定", folder_path: ["管理部"] }), "出差規定（管理部）");

        // 角色：清單裡有標題就顯示「標題（角色）」
        assert.equal(roleText(""), "所有人");
        assert.equal(roleText("request:user"), "request:user");
        assert.equal(roleText("request:user", { label: "使用者" }), "使用者（request:user）");
        assert.equal(roleText("x:y", { label: "" }), "x:y");
        assert.deepEqual(roleGroups([
          { role: "request:user", label: "使用者", system: "需求提報系統" }, { role: "request:admin", label: "管理者", system: "需求提報系統" },
          { role: "old:role", label: "", system: "自訂" }, { role: "meeting:user", label: "使用者", system: "AI 會議整理系統" }, { role: "no:system", label: "x" },
        ]), [
          { system: "需求提報系統", items: [{ value: "request:user", text: "使用者（request:user）" }, { value: "request:admin", text: "管理者（request:admin）" }] },
          { system: "自訂", items: [{ value: "old:role", text: "old:role" }] },
          { system: "AI 會議整理系統", items: [{ value: "meeting:user", text: "使用者（meeting:user）" }] },
          { system: "其他", items: [{ value: "no:system", text: "x（no:system）" }] },
        ]);
        assert.deepEqual(roleGroups(null), []);
        assert.equal(CUSTOM, "__custom__");

        // 文件選項：同標題才加編號尾巴
        const docs = [{ external_ref: "native-111-aaaaaaaa", title: "同名" }, { external_ref: "native-222-bbbbbbbb", title: "同名" }, { external_ref: "r3", title: "獨一無二" }];
        assert.equal(documentOption(docs[0], docs), "同名（aaaaaaaa）");
        assert.equal(documentOption(docs[2], docs), "獨一無二");

        // 代號與建議
        assert.equal(slugId("internal-request-portal"), "internal-request-portal");
        assert.equal(slugId("MK_Dashboard Team!"), "mk-dashboard-team");
        assert.equal(slugId("中文"), "", "不合規定就不帶入");
        assert.equal(slugId("a"), "", "至少 2 個字");
        assert.equal(slugId("x".repeat(60)).length, 40);
        assert.deepEqual(suggestFromSystem({ id: "internal-request-portal", name: "需求提報系統", url: "http://{host}:8004/login" }),
          { id: "internal-request-portal", name: "前往需求提報系統", url: "http://{host}:8004/login" });
        assert.equal(Array.from(suggestFromSystem({ id: "x", name: "很".repeat(40), url: "" }).name).length, 30, "名稱最多 30 字");

        // 試試看的結果
        const results = [
          { id: "a", name: "甲", status: "shown", position: 1, level: "document", reason: "" },
          { id: "b", name: "乙", status: "need_role", position: null, level: "collection", reason: "這位員工沒有角色 request:user" },
          { id: "c", name: "丙", status: "disabled", position: null, level: "collection", reason: "這顆按鈕已停用" },
          { id: "d", name: "丁", status: "over_limit", position: null, level: "collection", reason: "符合，但一次最多 3 顆" },
          { id: "e", name: "戊", status: "missing", position: null, level: "collection", reason: "綁定指向的按鈕已經不存在" },
        ];
        const view = previewView(results, 3);
        assert.equal(view.tone, "ok");
        assert.equal(view.summary, "這位員工會在答案下面看到 1 顆按鈕（一次最多 3 顆）。");
        assert.deepEqual(view.rows.map((row) => [row.chip, row.tone]), [["會出現 第 1 顆", "ok"], ["缺角色", "warn"], ["已停用", "manual"], ["超過上限", "warn"], ["按鈕不存在", "bad"]]);
        assert.equal(view.rows[0].detail, "綁在這份文件上");
        assert.equal(view.rows[1].detail, "這位員工沒有角色 request:user（綁在整個知識庫上）");
        assert.match(previewView([], 3).summary, /沒有任何按鈕綁到這個知識庫/);
        assert.equal(previewView([results[1]], 3).tone, "warn");
        assert.match(previewView([results[1]], 3).summary, /看不到任何按鈕/);
        assert.ok(!/undefined|null|NaN/.test(JSON.stringify(previewView(results, 3))));
        console.log("node checks passed");
        """
    )


@NEEDS_NODE
def test_the_document_picker_loads_titles_filters_and_falls_back_to_typing():
    _run(
        """
        import assert from "node:assert/strict";
        import { docPicker } from "./admin/catalog.js";

        const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
        const calls = [];
        let answer = async () => ({ documents: [{ external_ref: "r-1", title: "出差報帳規定" }, { external_ref: "r-2", title: "請假辦法" }], truncated: false });
        const request = (method, path) => { calls.push([method, path]); return answer(path); };
        let collection = { collection_id: "c-1", collection_key: "出差規定" };
        let changes = 0;
        const picker = docPicker({ request, getCollection: () => collection, onChange: () => { changes += 1; } });
        const [scope, box] = picker.el.kids;
        const [filter, select, typed, note] = box.kids;
        const options = () => select.kids.map((option) => [option.getAttribute("value"), textOf(option)]);

        // 一開始是「整個知識庫」：沒有文件編號、不讀文件清單、文件區塊是藏起來的
        assert.equal(picker.ref(), "");
        assert.equal(box.hidden, true);
        assert.deepEqual(calls, []);

        // 改成「只綁某一份文件」：讀這個知識庫的文件標題（只傳知識庫編號），選項顯示標題
        scope.value = "doc";
        scope.fire("change");
        assert.equal(box.hidden, false);
        await wait(20);
        assert.deepEqual(calls, [["GET", "/api/admin/buttons/documents?collection_id=c-1&q="]]);
        assert.deepEqual(options(), [["r-1", "出差報帳規定"], ["r-2", "請假辦法"]]);
        assert.equal(textOf(note), "2 份文件");
        select.value = "r-2";
        assert.equal(picker.ref(), "r-2", "綁的是文件編號，畫面上挑的是標題");
        assert.ok(changes >= 1);

        // 篩選：停下打字片刻才再讀一次，帶上關鍵字（編碼過）
        filter.value = " 請假 ";
        filter.fire("input");
        filter.fire("input");
        await wait(450);
        assert.equal(calls.length, 2, "連續打字只讀一次");
        assert.equal(calls[1][1], "/api/admin/buttons/documents?collection_id=c-1&q=%E8%AB%8B%E5%81%87");

        // 沒有符合的：說明，而且不能選到東西
        answer = async () => ({ documents: [], truncated: false });
        filter.value = "不存在";
        filter.fire("input");
        await wait(450);
        assert.deepEqual(options(), [["", "沒有符合的文件"]]);

        // 清單被截短：明講只列前 500 份
        answer = async () => ({ documents: [{ external_ref: "r-9", title: "九" }], truncated: true });
        collection = { collection_id: "c-1", collection_key: "出差規定" };
        picker.refresh();
        await wait(20);
        assert.match(textOf(note), /只列出前 500 份/);

        // 換了知識庫，還沒回來的舊結果要丟掉（後讀的才算）
        let release;
        answer = () => new Promise((resolve) => { release = resolve; });
        picker.refresh();
        collection = { collection_id: "c-2", collection_key: "別的" };
        answer = async () => ({ documents: [{ external_ref: "n-1", title: "新知識庫的文件" }], truncated: false });
        picker.refresh();
        await wait(20);
        release({ documents: [{ external_ref: "old", title: "舊的結果" }], truncated: false });
        await wait(20);
        assert.deepEqual(options(), [["n-1", "新知識庫的文件"]]);

        // 讀不到文件清單：退回自己輸入編號，並說明原因
        answer = async () => { throw new Error("知識庫暫時無法提供文件清單"); };
        picker.refresh();
        await wait(20);
        assert.equal(typed.hidden, false);
        assert.equal(select.hidden, true);
        assert.match(textOf(note), /知識庫暫時無法提供文件清單.*直接輸入文件編號/);
        typed.value = " doc-77 ";
        assert.equal(picker.ref(), "doc-77");

        // 知識庫沒有編號（舊版 RAG）：不送請求，直接退回輸入
        const before = calls.length;
        collection = { collection_key: "舊版" };
        picker.refresh();
        await wait(20);
        assert.equal(calls.length, before);
        assert.match(textOf(note), /沒有文件清單可以挑/);

        // 改回「整個知識庫」：不帶文件編號
        scope.value = "all";
        scope.fire("change");
        assert.equal(picker.ref(), "");
        assert.equal(box.hidden, true);
        picker.reset();
        assert.ok(!/undefined|null/.test(textOf(picker.el)));
        console.log("node checks passed");
        """
    )


# 把整個畫面需要的元素與資料放進替身，真的執行 initButtons
HARNESS = """
import assert from "node:assert/strict";
import { initButtons } from "./admin/catalog.js";

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const el = (tag = "div") => new FakeEl(tag);
const input = () => { const e = el("input"); e.value = ""; e.readOnly = false; e.checked = false; return e; };
const registry = {};
for (const id of ["btn-range", "btn-new", "buttons-error", "buttons-message", "button-form-title", "button-cancel", "button-save", "button-list",
  "button-empty", "orphans", "orphan-count", "orphan-list", "try-card", "url-pick", "role-pick", "url-hint", "role-hint", "url-chips", "preview-box",
  "preview-cta", "preview-url", "preview-who", "preview-state"]) registry[id] = el(id === "url-pick" || id === "role-pick" ? "select" : "div");
registry["button-form"] = el("form");
registry["button-form"].elements = { id: input(), name: input(), url: input(), required_role: input(), enabled: input() };
registry["button-form"].elements.enabled.checked = true;
document.getElementById = (id) => registry[id];
// 只有「勾選的核取方塊」這一種查詢用得到
FakeEl.prototype.querySelectorAll = function (selector) {
  if (selector === "input[type=checkbox]:checked") return all(this, (e) => e.tag === "input" && e.getAttribute("type") === "checkbox" && (e.checked === true || e.getAttribute("checked") !== null));
  return [];
};
globalThis.confirm = () => true;

const requests = [];
const shown = [];
const show = (target, message, tone) => shown.push([target, message, tone]);
const form = registry["button-form"];
const f = form.elements;
const urlPick = registry["url-pick"];
const rolePick = registry["role-pick"];
const tryCard = registry["try-card"];
const optionTexts = (select) => all(select, (e) => e.tag === "option").map((option) => textOf(option));

const DATA = {
  days: 30, directory_ok: true,
  buttons: [{ id: "request-portal", name: "前往需求提報系統", url: "http://{host}:8004/login", required_role: "request:user", enabled: true, clicks: 0, position: 0,
              bindings: [{ id: 1, button_id: "request-portal", system: "rag-system", collection_key: "出差規定", external_ref: "r-1", document_title: "出差報帳規定" }] }],
  orphan_bindings: [],
  collections: [{ collection_id: "c-1", system: "rag-system", collection_key: "出差規定", folder_path: ["管理部"], label: "RAG 自建｜出差規定（管理部，12 份）", document_count: 12 }],
  systems: [{ id: "portal", name: "工具間首頁", url: "http://{host}:8000/portal" }, { id: "internal-request-portal", name: "需求提報系統", url: "http://{host}:8004/login" },
            { id: "meeting-system", name: "AI 會議整理系統", url: "http://{host}:8001/login" }],
  roles: [{ role: "request:user", label: "使用者", system: "需求提報系統" }, { role: "request:admin", label: "管理者", system: "需求提報系統" },
          { role: "meeting:user", label: "使用者", system: "AI 會議整理系統" }],
};
let data = DATA;
let previewResults = [{ id: "request-portal", name: "前往需求提報系統", status: "need_role", position: null, level: "document", reason: "這位員工沒有角色 request:user" }];
const request = async (method, path, body) => {
  requests.push([method, path, body]);
  if (path.startsWith("/api/admin/buttons?")) return data;
  if (path === "/api/admin/buttons/preview") return { limit: 3, results: previewResults };
  if (path.startsWith("/api/admin/buttons/documents")) return { documents: [{ external_ref: "r-1", title: "出差報帳規定" }], truncated: false };
  return {};
};
"""


@NEEDS_NODE
def test_the_button_form_picks_system_and_role_and_fills_in_the_rest():
    _run(HARNESS + textwrap.dedent(
        """
        const ui = initButtons({ request, show });
        await ui.load();
        registry["btn-new"].fire("click");

        // 新增：去處下拉有「自己輸入」＋每個系統；角色下拉有「所有人」＋依系統分組的角色＋「其他角色」，沒有「[object …]」這種字
        assert.deepEqual(optionTexts(urlPick), ["（自己輸入網址）", "工具間首頁", "需求提報系統", "AI 會議整理系統"]);
        assert.deepEqual(optionTexts(rolePick), ["所有人（不限制）", "使用者（request:user）", "管理者（request:admin）", "使用者（meeting:user）", "其他角色（自己輸入）"]);
        assert.deepEqual(all(rolePick, (e) => e.tag === "optgroup").map((g) => g.getAttribute("label")), ["需求提報系統", "AI 會議整理系統"]);
        assert.ok(!/object|undefined|null/i.test(textOf(urlPick) + textOf(rolePick)), textOf(urlPick) + textOf(rolePick));
        assert.equal(urlPick.value, "");
        assert.equal(f.id.readOnly, false);
        assert.match(f.id.value, /^btn-[a-z0-9]{6}$/, "代號一開始就自動取好了，不用管它");
        assert.equal(f.required_role.hidden, true, "挑得到清單時，角色輸入框先藏起來");
        assert.match(textOf(registry["url-hint"]), /自動帶入網址/);

        // 去處的晶片：自己輸入＋每個系統一顆，目前選的那顆是按下去的狀態
        const chips = () => all(registry["url-chips"], (e) => e.tag === "button");
        assert.deepEqual(chips().map((c) => textOf(c)), ["自己輸入網址", "工具間首頁", "需求提報系統", "AI 會議整理系統"]);
        assert.deepEqual(chips().map((c) => c.getAttribute("aria-pressed")), ["true", "false", "false", "false"]);
        assert.ok(chips().every((c) => c.getAttribute("type") === "button"), "晶片不能是會送出表單的按鈕");

        // 右邊的預覽：還沒填的時候是提示字，狀態是啟用中
        assert.equal(textOf(registry["preview-cta"]), "（還沒有名稱）");
        assert.equal(registry["preview-cta"].dataset.empty, "true");
        assert.equal(textOf(registry["preview-who"]), "所有人");
        assert.equal(textOf(registry["preview-state"]), "啟用中");

        // 挑了系統（點晶片）：帶入網址、名稱、代號，晶片與預覽跟著變
        const first = f.id.value;
        chips()[2].fire("click");
        assert.equal(urlPick.value, "internal-request-portal", "晶片與隱藏的下拉永遠同步");
        assert.equal(f.url.value, "http://{host}:8004/login");
        assert.equal(f.name.value, "前往需求提報系統");
        assert.equal(f.id.value, "internal-request-portal");
        assert.notEqual(f.id.value, first);
        assert.deepEqual(chips().map((c) => c.getAttribute("aria-pressed")), ["false", "false", "true", "false"]);
        assert.equal(textOf(registry["preview-cta"]), "前往需求提報系統 ↗");
        assert.equal(registry["preview-cta"].dataset.empty, "false");
        assert.equal(textOf(registry["preview-url"]), "http://{host}:8004/login");

        // 還沒動過就再挑別的系統：自動帶入的名稱、代號跟著換
        chips()[3].fire("click");
        assert.equal(f.name.value, "前往AI 會議整理系統");
        assert.equal(f.id.value, "meeting-system");
        assert.equal(f.url.value, "http://{host}:8001/login");

        // 使用者自己改過名稱和代號之後再挑：網址換掉，名稱和代號絕不蓋掉
        f.name.value = "我自己取的名字";
        f.id.value = "my-own-id";
        urlPick.value = "internal-request-portal";
        urlPick.fire("change");
        assert.equal(f.url.value, "http://{host}:8004/login");
        assert.equal(f.name.value, "我自己取的名字");
        assert.equal(f.id.value, "my-own-id");
        assert.equal(textOf(registry["preview-cta"]), "我自己取的名字 ↗");

        // 選「自己輸入」：什麼都不動
        chips()[0].fire("click");
        assert.equal(f.url.value, "http://{host}:8004/login");
        assert.equal(chips()[0].getAttribute("aria-pressed"), "true");
        f.url.value = "https://example.com/x";
        form.fire("input");
        assert.equal(textOf(registry["preview-url"]), "https://example.com/x", "打字時預覽跟著變");

        // 角色：挑一個，輸入框藏起來、值帶進去；挑「其他角色」才顯示輸入框；挑回「所有人」值清空
        rolePick.value = "request:user";
        rolePick.fire("change");
        assert.equal(f.required_role.value, "request:user");
        assert.equal(f.required_role.hidden, true);
        assert.equal(textOf(registry["preview-who"]), "有 使用者（request:user） 角色的員工", "預覽用角色的標題");
        rolePick.value = "__custom__";
        rolePick.fire("change");
        assert.equal(f.required_role.hidden, false);
        f.required_role.value = "legacy:role";
        rolePick.value = "";
        rolePick.fire("change");
        assert.equal(f.required_role.value, "");

        // 儲存：用輸入框裡的值送出（代號轉小寫、角色是挑的那個）
        rolePick.value = "meeting:user";
        rolePick.fire("change");
        f.enabled.checked = false;
        form.fire("change");
        assert.equal(textOf(registry["preview-state"]), "已停用，不會顯示給員工");
        assert.equal(registry["preview-box"].dataset.enabled, "false", "停用時預覽整個變淡");
        f.enabled.checked = true;
        form.fire("change");
        assert.equal(registry["preview-box"].dataset.enabled, "true");
        form.fire("submit");
        await wait(20);
        const put = requests.find((r) => r[0] === "PUT");
        assert.equal(put[1], "/api/admin/buttons/my-own-id");
        assert.deepEqual(put[2], { name: "我自己取的名字", url: "https://example.com/x", required_role: "meeting:user", enabled: true });
        console.log("node checks passed");
        """
    ))


@NEEDS_NODE
def test_editing_a_button_shows_its_current_system_and_role_and_keeps_unknown_ones():
    _run(HARNESS + textwrap.dedent(
        """
        data = { ...DATA, buttons: [DATA.buttons[0], { ...DATA.buttons[0], id: "old", name: "舊按鈕", url: "https://example.com/x", required_role: "legacy:role" }],
                 roles: [...DATA.roles, { role: "legacy:role", label: "", system: "自訂" }] };
        const ui = initButtons({ request, show });
        await ui.load();
        const cards = registry["button-list"].kids;
        const edit = (card) => all(card, (e) => e.tag === "button").find((b) => textOf(b) === "修改");

        // 修改：網址剛好是某個系統的，下拉就停在那個系統；代號不能改；角色停在目前的
        edit(cards[0]).fire("click");
        assert.equal(urlPick.value, "internal-request-portal");
        assert.equal(f.id.readOnly, true);
        assert.equal(f.id.value, "request-portal");
        assert.deepEqual(all(registry["url-chips"], (e) => e.tag === "button").map((c) => c.getAttribute("aria-pressed")), ["false", "false", "true", "false"], "修改時，晶片停在目前的系統");
        assert.equal(textOf(registry["preview-cta"]), "前往需求提報系統 ↗");
        assert.equal(textOf(registry["preview-who"]), "有 使用者（request:user） 角色的員工");
        assert.equal(rolePick.value, "request:user");
        assert.equal(f.required_role.hidden, true);

        // 外部網址：停在「自己輸入」；清單裡本來就有的自訂角色也能選回來
        edit(cards[1]).fire("click");
        assert.equal(urlPick.value, "");
        assert.equal(f.url.value, "https://example.com/x");
        assert.equal(rolePick.value, "legacy:role");

        // 角色清單裡沒有的（清單拿到之後才出現的舊值）：停在「其他角色」並顯示輸入框
        data = { ...data, roles: DATA.roles };
        await ui.load();
        edit(registry["button-list"].kids[1]).fire("click");
        assert.equal(rolePick.value, "__custom__");
        assert.equal(f.required_role.hidden, false);
        assert.equal(f.required_role.value, "legacy:role");

        // 按鈕卡片上的角色顯示「標題（角色）」，綁定顯示看得懂的知識庫名稱與文件標題
        const text = textOf(registry["button-list"].kids[0]);
        assert.match(text, /使用者（request:user）/);
        assert.match(text, /RAG 自建｜出差規定（管理部，12 份）／文件「出差報帳規定」/);
        assert.ok(!/undefined|null|\\[object/.test(text), text);
        console.log("node checks passed");
        """
    ))


@NEEDS_NODE
def test_missing_button_bindings_are_clear_cards_with_a_named_safe_action():
    _run(HARNESS + textwrap.dedent(
        """
        data = { ...DATA, orphan_bindings: [{ id: 91, button_id: "missing-button", system: "rag-system", collection_key: "出差規定",
                                                external_ref: "r-1", document_title: "出差報帳規定" }] };
        const confirmations = [];
        globalThis.confirm = (message) => { confirmations.push(message); return true; };
        const ui = initButtons({ request, show });
        await ui.load();

        assert.equal(registry["orphans"].hidden, false);
        assert.equal(textOf(registry["orphan-count"]), "1 筆");
        const item = registry["orphan-list"].kids[0];
        const text = textOf(item);
        assert.match(text, /暫時不顯示/);
        assert.match(text, /缺少的按鈕代號.*missing-button.*目錄中找不到/);
        assert.match(text, /原本綁定位置.*RAG 自建｜出差規定（管理部，12 份）／文件「出差報帳規定」/);
        assert.match(text, /重新建立代號「missing-button」.*自動恢復/);
        assert.ok(!text.includes("×"), "失效綁定不能再用意思不明的叉叉當動作");

        const remove = all(item, (e) => e.tag === "button").find((button) => textOf(button) === "刪除綁定");
        assert.ok(remove, "刪除動作要直接寫清楚");
        remove.fire("click");
        await wait(20);
        assert.match(confirmations[0], /刪除.*即使.*重建.*不會自動恢復/);
        assert.ok(requests.some((call) => call[0] === "DELETE" && call[1] === "/api/admin/bindings/91"));
        assert.ok(shown.some((entry) => entry[1] === "已移除綁定。" && entry[2] === "ok"));
        console.log("node checks passed");
        """
    ))


@NEEDS_NODE
def test_the_form_falls_back_to_typing_when_iam_is_down():
    _run(HARNESS + textwrap.dedent(
        """
        data = { ...DATA, directory_ok: false, systems: [DATA.systems[0]], roles: [], collections: [] };
        const ui = initButtons({ request, show });
        await ui.load();
        registry["btn-new"].fire("click");
        assert.deepEqual(optionTexts(urlPick), ["（自己輸入網址）", "工具間首頁"], "只剩助理自己知道的首頁");
        assert.deepEqual(all(registry["url-chips"], (e) => e.tag === "button").map((c) => textOf(c)), ["自己輸入網址", "工具間首頁"]);
        assert.match(textOf(registry["url-hint"]), /中央 IAM 暫時連不上/);
        assert.equal(rolePick.hidden, true, "沒有角色清單：下拉收起來");
        assert.equal(f.required_role.hidden, false, "角色改成自己輸入");
        assert.match(textOf(registry["role-hint"]), /角色請直接輸入/);

        // 綁定也退回自己輸入知識庫名稱與文件編號（RAG 也連不上時）
        const bindForm = all(registry["button-list"], (e) => e.tag === "form")[0];
        const typed = all(bindForm, (e) => e.tag === "input").map((e) => e.getAttribute("placeholder"));
        assert.deepEqual(typed, ["知識庫名稱", "文件編號（選填，留空＝整個知識庫）"]);
        assert.equal(all(bindForm, (e) => e.tag === "select").length, 0);
        assert.equal(tryCard.hidden, false);
        console.log("node checks passed");
        """
    ))


@NEEDS_NODE
def test_the_try_it_panel_sends_the_chosen_collection_document_and_roles():
    _run(HARNESS + textwrap.dedent(
        """
        const ui = initButtons({ request, show });
        await ui.load();
        await wait(250);
        assert.equal(tryCard.hidden, false);

        // 一開始：第一個知識庫、整個知識庫、沒有任何角色
        let preview = requests.filter((r) => r[1] === "/api/admin/buttons/preview").at(-1);
        assert.deepEqual(preview[2], { system: "rag-system", collection_key: "出差規定", external_ref: "", roles: [] });
        assert.deepEqual(optionTexts(all(tryCard, (e) => e.tag === "select")[0]), ["RAG 自建｜出差規定（管理部，12 份）"]);
        assert.equal(all(tryCard, (e) => e.tag === "select")[0].value, "0", "知識庫下拉一開始就選了第一個（不是一個空白選項）")
        assert.match(textOf(tryCard), /沒有按鈕會出現|看不到任何按鈕|缺角色/);
        assert.match(textOf(tryCard), /這位員工沒有角色 request:user（綁在這份文件上）/);

        // 勾一個角色：馬上重算，送出的角色清單帶上它，標題顯示已選幾個
        const boxes = all(tryCard, (e) => e.tag === "input" && e.getAttribute("type") === "checkbox");
        assert.deepEqual(boxes.map((b) => b.getAttribute("value")), ["request:user", "request:admin", "meeting:user"]);
        boxes[0].checked = true;
        previewResults = [{ id: "request-portal", name: "前往需求提報系統", status: "shown", position: 1, level: "collection", reason: "" }];
        boxes[0].fire("change");
        await wait(350);
        preview = requests.filter((r) => r[1] === "/api/admin/buttons/preview").at(-1);
        assert.deepEqual(preview[2].roles, ["request:user"]);
        assert.match(textOf(tryCard), /員工的角色（已選 1 個）/);
        assert.match(textOf(tryCard), /這位員工會在答案下面看到 1 顆按鈕/);
        assert.match(textOf(tryCard), /會出現 第 1 顆/);

        // 重新載入頁面資料（例如新增了按鈕）：已勾的角色不會被洗掉
        await ui.load();
        await wait(350);
        preview = requests.filter((r) => r[1] === "/api/admin/buttons/preview").at(-1);
        assert.deepEqual(preview[2].roles, ["request:user"]);
        assert.ok(!/undefined|null|\\[object/.test(textOf(tryCard)), textOf(tryCard));

        // 沒有任何按鈕時，整塊「試試看」不顯示
        data = { ...DATA, buttons: [] };
        await ui.load();
        assert.equal(tryCard.hidden, true);
        console.log("node checks passed");
        """
    ))


@NEEDS_NODE
def test_the_try_it_panel_has_a_typed_fallback_for_roles():
    _run(HARNESS + textwrap.dedent(
        """
        data = { ...DATA, directory_ok: false, roles: [] };
        const ui = initButtons({ request, show });
        await ui.load();
        await wait(250);
        const typed = all(tryCard, (e) => e.tag === "input" && e.getAttribute("aria-label") === "員工的角色")[0];
        assert.equal(typed.hidden, false);
        typed.value = "request:user  meeting:user";
        typed.fire("input");
        await wait(350);
        const preview = requests.filter((r) => r[1] === "/api/admin/buttons/preview").at(-1);
        assert.deepEqual(preview[2].roles, ["request:user", "meeting:user"]);
        console.log("node checks passed");
        """
    ))


def test_the_page_wires_the_new_fields_and_explains_when_buttons_appear():
    html = (STATIC / "admin.html").read_text(encoding="utf-8")
    for needle in ('id="url-pick"', 'id="role-pick"', 'id="try-card"', 'id="url-hint"', 'id="role-hint"', 'name="required_role"', "什麼時候會出現"):
        assert needle in html, needle
    assert re.search(r'name="required_role"[^>]*hidden', html), "角色輸入框預設藏起來，沒有清單時才顯示"
    # 去處在最前面，代號在名稱後面：先挑系統，名稱與代號才帶得進來
    assert html.index('id="url-pick"') < html.index('name="name"') < html.index('id="role-pick"') < html.index('name="id"')
    # 代號收進「進階」（系統會自動取，不用使用者管）；預覽放在表單右邊
    assert re.search(r'<details class="advanced">\s*<summary>進階：按鈕代號</summary>\s*<input name="id"', html)
    for needle in ('id="url-chips"', 'id="preview-box"', 'id="preview-cta"', 'id="preview-url"', 'id="preview-who"', 'id="preview-state"', 'class="step-no"'):
        assert needle in html, needle
    assert html.index('class="form-main"') < html.index('class="form-preview"')
    assert "不確定時，用上面的「試試看」" in html
    script = (STATIC / "admin" / "catalog.js").read_text(encoding="utf-8")
    assert '"/api/admin/buttons/preview"' in script and "/api/admin/buttons/documents?collection_id=" in script
    assert "innerHTML" not in script
    # Element.append／replaceChildren 不會把陣列攤平（會變成「[object HTMLOptionElement]」這種文字）：不能把陣列當成引數直接丟進去（要攤開 ...，或交給 h()）
    for call in re.finditer(r"\.(?:append|replaceChildren)\(", script):
        depth, index, arg_start, args = 1, call.end(), call.end(), []
        while depth and index < len(script):
            char = script[index]
            depth += char in "([{"
            depth -= char in ")]}"
            if char == "," and depth == 1:
                args.append(script[arg_start:index])
                arg_start = index + 1
            index += 1
        args.append(script[arg_start:index - 1])
        for arg in args:
            assert not re.match(r"\s*(?!\.\.\.)[\w$][\w.$]*\.map\(", arg), f"陣列直接丟進 append：{script[call.start():index][:120]}"
