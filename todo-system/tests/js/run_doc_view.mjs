// 文件檢視頁（.md 附件排版）的畫面行為：排版後的標題／清單／表格／程式碼、切換純文字、太大的檔案只給純文字、
// 惡意內容不會變成腳本或圖片或危險連結、檔名從回應標頭讀出來；卡片上 .md 附件的連結開檢視頁，其他附件照舊。
// 跑的是真正的 doc-view.js、md.js、card-attachments.js（Node 裡只有 DOM 與 fetch 是最小的替身）。
import { all } from './report_dom_shim.mjs';

globalThis.fetch = async () => ({ ok: true, status: 200, json: async () => ({}), text: async () => '' });
globalThis.document.getElementById = () => ({ append: (el) => { el.remove = () => {}; } });
globalThis.location = { pathname: '/', search: '' }; // 不是檢視頁的網址：doc-view.js 載入時不會自己去讀

const { docView, fileNameFrom, withoutBom, messageView, MAX_RENDER } = await import('./doc-view.js');
const { attachmentsSection } = await import('./card-attachments.js');
const { state } = await import('./store.js');

const text = (node) => node.textContent;
const tags = (root, name) => all(root).filter((node) => node.localName === name);
const byClass = (root, name) => all(root).filter((node) => node.className.split(/\s+/).includes(name));
const out = {};
// 假 DOM 沒有 firstChild／removeChild，dom.js 的 replace 就清不掉舊內容：補上（只在這個測試裡），切換顯示方式才量得到
const elementProto = Object.getPrototypeOf(globalThis.document.createElement('div'));
Object.defineProperty(elementProto, 'firstChild', { get() { return this.childNodes[0] || null; }, configurable: true });
elementProto.removeChild = function removeChild(child) { const index = this.childNodes.indexOf(child); if (index >= 0) this.childNodes.splice(index, 1); return child; };

const SAMPLE = '# 管理部 TODO\n\n介紹一下 **粗體** 與 `行內程式碼`。\n\n- 第一項\n- 第二項\n\n| 名稱 | 說明 |\n| --- | --- |\n| 看板 | 列表與卡片 |\n\n```js\nconst a = 1;\n```\n\n[說明](https://example.com/doc)\n';

// ── 排版與切換 ──
const view = docView({ id: 7, name: 'README.md', text: SAMPLE });
const tabs = tags(view.bar, 'button');
const mode = () => view.body.dataset.mode;
const formatted = {
  mode: mode(), h1: tags(view.body, 'h1').map(text), items: tags(view.body, 'li').map(text), tableCells: tags(view.body, 'td').map(text), headCells: tags(view.body, 'th').map(text),
  code: tags(view.body, 'code').map(text), bold: tags(view.body, 'strong').map(text), pre: tags(view.body, 'pre').length, rawPre: byClass(view.body, 'dv-raw').length,
  links: tags(view.body, 'a').map((node) => node.attrs.get('href')),
};
tabs[1].listeners.get('click')[0](); // 純文字
const rawPre = byClass(view.body, 'dv-raw');
const plain = { mode: mode(), isExactSource: rawPre.length === 1 && text(rawPre[0]) === SAMPLE, h1: tags(view.body, 'h1').length, pressed: tabs.map((tab) => tab.attrs.get('aria-pressed')) };
tabs[0].listeners.get('click')[0](); // 排版
const back = { mode: mode(), h1: tags(view.body, 'h1').length, pressed: tabs.map((tab) => tab.attrs.get('aria-pressed')) };
out.view = {
  formatted, plain, back, title: text(byClass(view.bar, 'dv-title')[0]), tabLabels: tabs.map(text),
  download: tags(view.bar, 'a').map((node) => [text(node), node.attrs.get('href')]),
  tabsDisabled: tabs.map((tab) => Boolean(tab.disabled)), note: byClass(view.bar, 'dv-note').length,
};

// ── 太大的檔案：只給純文字 ──
const big = 'x'.repeat(MAX_RENDER + 10);
const large = docView({ id: 8, name: 'big.md', text: big });
const largeTabs = tags(large.bar, 'button');
largeTabs[0].listeners.get('click')[0]?.(); // 排版鈕不能用：按了也不會排版
out.large = {
  mode: large.body.dataset.mode, rawOnly: byClass(large.body, 'dv-raw').length === 1, formatDisabled: Boolean(largeTabs[0].disabled),
  note: text(byClass(large.bar, 'dv-note')[0] || { textContent: '' }), headings: tags(large.body, 'h1').length,
  exactlyAtLimit: docView({ id: 9, name: 'edge.md', text: 'y'.repeat(MAX_RENDER) }).body.dataset.mode,
};

// ── 惡意內容：不會變成腳本、圖片、危險連結 ──
const evil = docView({ id: 10, name: 'evil.md', text: '# 標題\n\n<script>alert(1)</script>\n\n<img src=x onerror=alert(1)>\n\n[點我](javascript:alert(1))\n\n![圖](https://evil.example/a.png)\n\n[好的](https://example.com/ok) 與 [信](mailto:a@example.com)\n\n<a href="javascript:alert(2)">x</a>\n' });
out.evil = {
  scripts: tags(evil.body, 'script').length, images: tags(evil.body, 'img').length, iframes: tags(evil.body, 'iframe').length,
  hrefs: tags(evil.body, 'a').map((node) => node.attrs.get('href')),
  scriptTextShown: text(evil.body).includes('<script>alert(1)</script>'),
  noInlineHandlers: all(evil.body).every((node) => ![...node.attrs.keys()].some((name) => name.startsWith('on'))),
};

// ── 小工具 ──
out.fileName = {
  encoded: fileNameFrom("inline; filename*=UTF-8''%E6%B8%AC%E8%A9%A6%20README.md"), plain: fileNameFrom("inline; filename*=UTF-8''README.md"),
  broken: fileNameFrom("inline; filename*=UTF-8''%E0%A4%A"), none: fileNameFrom('inline'), empty: fileNameFrom(null),
};
out.bom = { stripped: withoutBom('﻿# 標題'), untouched: withoutBom('# 標題'), empty: withoutBom(null) };
out.message = text(messageView('找不到這個附件'));

// ── 卡片上的附件連結 ──
state.me = { username: 'boss', name: '王主管', canEdit: true };
const file = (id, filename, inline = true) => ({ id, filename, inline, size: 2048, uploadedByName: '阿需', createdAt: '2026-11-25T09:09:00Z' });
const section = attachmentsSection({ id: 1, attachments: [file(1, 'README.md'), file(2, 'NOTES.MD'), file(3, '報價.pdf'), file(4, '備註.txt'), file(5, '表格.xlsx', false), file(6, 'notes.md.bak', false)] });
const names = byClass(section, 'name');
out.cardLinks = names.map((node) => [text(node), node.attrs.get('href'), node.attrs.get('target'), node.attrs.get('title')]);
out.cardDownloads = byClass(section, 'icon-btn').filter((node) => node.localName === 'a').map((node) => node.attrs.get('href'));

console.log(JSON.stringify(out));
