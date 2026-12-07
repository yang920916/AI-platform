// 知識庫頁的畫面行為：條目（知識條目、學習紀錄明細）預設只顯示標題、可收合；「全部展開／全部收合」；
// 上線檢查各項的判斷（頂端圖示上的未完成項數）。跑的是真正的 learning-lists.js 與 learning-setup.js（只有 DOM 是最小的替身）。
import { all } from './report_dom_shim.mjs';

const { entryCard, itemCard, foldTools, adminLog } = await import('./learning-lists.js');
const { setupSteps, unmetCount } = await import('./learning-setup.js');

const text = (node) => node.textContent;
const byClass = (root, name) => all(root).filter((node) => node.className.split(/\s+/).includes(name));
const out = {};

const entry = (over = {}) => ({
  id: 1, ref: 'K1', kind: 'status', kindLabel: '系統狀態', title: '系統 A 目前的狀態', body: '內容第一行\n內容第二行', managed: 'auto', state: 'active', note: '',
  revision: 1, updatedBy: 'system', updatedAt: '2026-11-16T02:00:00+00:00', sources: [{ t: 'card', id: 3, label: '卡片三' }], ...over,
});

// 1. 知識條目：預設只有標題列，內容在收合的區塊裡
const card = entryCard(entry(), () => {});
out.entry = {
  tag: card.localName,
  open: card.attrs.has('open'),
  summaryText: text(card.childNodes[0]),
  summaryTag: card.childNodes[0].localName,
  bodyInside: card.childNodes[1].className,
  bodyText: byClass(card, 'ln-entry-body').map(text),
  footButtons: byClass(card, 'ln-entry-foot').flatMap((foot) => all(foot).filter((n) => n.localName === 'button').map(text)),
};

// 2. 開著的狀態由呼叫的人帶進來，改變時回報（重畫清單之後才不會全部收起來）
const toggles = [];
const opened = entryCard(entry({ id: 2 }), () => {}, { open: true, onToggle: (value) => toggles.push(value) });
out.openedAttr = opened.attrs.has('open');
opened.open = false; opened.dispatch('toggle');
opened.open = true; opened.dispatch('toggle');
out.toggles = toggles;

// 3. 停用的條目：標題列上有「已停用」，按鈕變成「重新啟用」
const off = entryCard(entry({ id: 3, state: 'disabled', managed: 'edited' }), () => {});
out.disabled = { summary: text(off.childNodes[0]), button: byClass(off, 'ln-entry-foot').flatMap((foot) => all(foot).filter((n) => n.localName === 'button').map(text)), cls: off.className };

// 4. 學習紀錄的明細：預設只有標題列；沒有任何內容可收的就只是一列（不顯示收合箭頭）
const fat = itemCard({ action: 'updated', kindLabel: '系統狀態', title: '更新的條目', ref: 'K2', reason: '有新的留言', before: '舊', after: '新', sources: [{ t: 'card', id: 3, label: '卡片三' }], actor: 'system' });
const bare = itemCard({ action: 'skipped', kindLabel: '', title: '什麼都沒有', ref: '', reason: '', before: '', after: '', sources: [] });
out.item = { fat: { tag: fat.localName, open: fat.attrs.has('open'), head: text(fat.childNodes[0]), inside: byClass(fat, 'ln-reason').length + byClass(fat, 'ln-diff').length + byClass(fat, 'ln-sources').length },
  bare: { tag: bare.localName, hasBody: byClass(bare, 'ln-fold-body').length, flat: bare.className.includes('ln-flat') } };

// 5. 全部展開／全部收合：三條以上才出現；沒有內容的（純一列）不動
const many = [1, 2, 3].map((id) => entryCard(entry({ id }), () => {}));
const bar = foldTools([...many, bare]);
const buttons = all(bar).filter((n) => n.localName === 'button');
out.tools = { labels: buttons.map(text), underThree: foldTools(many.slice(0, 2)) };
buttons[0].dispatch('click');
out.afterExpand = many.map((c) => c.open);
buttons[1].dispatch('click');
out.afterCollapse = many.map((c) => c.open);
out.bareUntouched = bare.open === undefined;

// 6. 文字一律是純文字（標題、內容、原因都不會變成標籤）
const evil = entryCard(entry({ title: '<img src=x onerror=alert(1)>', body: '</div><script>alert(2)</script>' }), () => {});
out.html = evil.outerHTML;
out.adminEmpty = text(adminLog([]));
out.adminFolded = all(adminLog([{ action: 'admin_edited', title: 'T', reason: 'R', before: 'a', after: 'b', sources: [], actor: '王小明', occurredAt: '2026-11-16T02:00:00+00:00' }])).filter((n) => n.localName === 'details').length;

// 7. 上線檢查：各項的判斷與頂端圖示上的數字
const base = () => ({
  llm: { configured: false, missing: ['TODO_LLM_URL'], chunkModel: '', finalModel: '' },
  rag: { configured: false, knowledgeWriteConfigured: false, state: { lastGeneration: 0, lastOkAt: null } },
  settings: { initialDoneAt: null, enabled: false, runTime: '18:00' },
  nextRunAt: null,
});
const fresh = base();
out.fresh = { keys: setupSteps(fresh).map((s) => s.key), ok: setupSteps(fresh).map((s) => s.ok), unmet: unmetCount(fresh) };
const ready = base();
ready.llm = { configured: true, missing: [], chunkModel: 'a', finalModel: 'b' };
ready.rag = { configured: true, knowledgeWriteConfigured: true, state: { lastGeneration: 2, lastOkAt: '2026-11-16T02:00:00+00:00' } };
ready.settings = { initialDoneAt: '2026-11-16T03:00:00+00:00', enabled: true, runTime: '18:00' };
out.ready = { ok: setupSteps(ready).map((s) => s.ok), unmet: unmetCount(ready) };
const noPush = structuredClone(ready);
noPush.rag.state = { lastGeneration: 3, lastOkAt: null };
out.noPush = setupSteps(noPush).find((s) => s.key === 'kb').ok;
out.freshDetail = setupSteps(fresh)[0].detail;

console.log(JSON.stringify(out));
