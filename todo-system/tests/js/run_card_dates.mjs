// 卡片的多個日期（V6「卡片日期」）的畫面行為：日期的排序與狀態（逾期只算截止類、開會訪談過了只是已過）、看板小卡片上的標籤（最多兩個其他日期＋「+N」）、
// 卡片視窗的「其他日期」、「日期」小視窗的新增／修改／刪除／勾選已達成（真的送出的請求）。
// 跑的是真正的 card-dates.js（Node 裡只有 DOM 與 fetch 是最小的替身）。「今天」固定在 2026-12-10，結果不隨執行日期變。
import { all } from './report_dom_shim.mjs';

const calls = [];
globalThis.fetch = async (url, init = {}) => {
  calls.push({ method: init.method || 'GET', url: String(url), body: init.body ? JSON.parse(init.body) : null });
  return { ok: true, status: 200, json: async () => ({}) };
};
globalThis.location = { pathname: '/', search: '' };
// 假 DOM 沒有 firstChild／removeChild，dom.js 的 replace 就清不掉舊內容：補上（只在這個測試裡），小視窗重畫才量得到
const elementProto = Object.getPrototypeOf(globalThis.document.createElement('div'));
Object.defineProperty(elementProto, 'firstChild', { get() { return this.childNodes[0] || null; }, configurable: true });
elementProto.removeChild = function removeChild(child) { const index = this.childNodes.indexOf(child); if (index >= 0) this.childNodes.splice(index, 1); return child; };
elementProto.focus = () => {};

const { allDates, dateState, boardDateBadges, datesSection, renderDatesEditor, MAX_DATES } = await import('./card-dates.js');
const { replace } = await import('./dom.js');

const TODAY = new Date(2026, 11, 10); // 2026-12-10
const text = (node) => node.textContent;
const byClass = (root, name) => all(root).filter((node) => node.className.split(/\s+/).includes(name));
const tags = (root, name) => all(root).filter((node) => node.localName === name);
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
const out = {};

const date = (id, kind, day, extra = {}) => ({ id, kind, name: { milestone: '階段截止', meeting: '開會', interview: '訪談', other: extra.label || '其他' }[kind], label: '', date: day, note: '', achieved: false, ...extra });
const card = (extra = {}) => ({ id: 5, title: '新系統驗收', done: false, dueDate: null, dates: [], ...extra });

// ── 排序與狀態 ──
const mixed = card({ dueDate: '2026-12-20', dates: [date(3, 'meeting', '2026-12-20', { note: '與客戶 A' }), date(1, 'milestone', '2026-12-05'), date(2, 'interview', '2026-12-12')] });
out.sorted = allDates(mixed).map((item) => [item.key, item.kind, item.date]);
const st = (item, extra = {}) => dateState(item, { today: TODAY, ...extra });
out.states = {
  dueLate: st({ kind: 'due', date: '2026-12-09' }), dueSoon: st({ kind: 'due', date: '2026-12-11' }), dueFar: st({ kind: 'due', date: '2026-12-31' }),
  dueDoneStillLate: st({ kind: 'due', date: '2026-12-09' }, { done: true }),
  milestoneLate: st(date(1, 'milestone', '2026-12-05')), milestoneSoon: st(date(1, 'milestone', '2026-12-10')), milestoneFar: st(date(1, 'milestone', '2026-12-31')),
  milestoneAchieved: st(date(1, 'milestone', '2026-12-05', { achieved: true })), milestoneCardDone: st(date(1, 'milestone', '2026-12-05'), { done: true }),
  meetingPast: st(date(2, 'meeting', '2026-12-05')), meetingTomorrow: st(date(2, 'meeting', '2026-12-11')), meetingFar: st(date(2, 'meeting', '2026-12-31')),
  interviewPast: st(date(3, 'interview', '2026-12-01')), otherPast: st(date(4, 'other', '2026-12-01', { label: '驗收' })),
};

// ── 看板小卡片 ──
const board = card({ dueDate: '2026-12-31', dates: [
  date(1, 'milestone', '2026-12-05'), date(2, 'meeting', '2026-12-08'), date(3, 'meeting', '2026-12-12', { note: '上午' }), date(4, 'interview', '2026-12-15'), date(5, 'other', '2026-12-20', { label: '驗收' }),
] });
const badges = boardDateBadges(board, TODAY);
out.board = {
  texts: badges.map(text), classes: badges.map((node) => node.className), titles: badges.map((node) => node.attrs.get('title')),
  none: boardDateBadges(card({ dueDate: '2026-12-31' }), TODAY).length,
  allPast: boardDateBadges(card({ dates: [date(1, 'meeting', '2026-12-01'), date(2, 'interview', '2026-12-02')] }), TODAY).map(text),
  single: boardDateBadges(card({ dates: [date(1, 'meeting', '2026-12-12')] }), TODAY).map(text),
  longName: boardDateBadges(card({ dates: [date(1, 'other', '2026-12-12', { label: '教育訓練課程' })] }), TODAY).map(text),
  doneCard: boardDateBadges(card({ done: true, dates: [date(1, 'milestone', '2026-12-05')] }), TODAY).map(text),
};

// ── 卡片視窗的「其他日期」 ──
const clicked = [];
const section = datesSection(mixed, { editable: true, onOpen: (anchor) => clicked.push(anchor), today: TODAY });
const buttons = tags(section, 'button');
buttons[0].listeners.get('click')[0]({ currentTarget: buttons[0] });
const readonly = datesSection(mixed, { editable: false, today: TODAY });
out.section = {
  label: text(byClass(section, 'section-label')[0]), texts: buttons.map(text), readonlyButtons: tags(readonly, 'button').length, readonlyBadges: byClass(readonly, 'badge').length, opened: clicked.length,
  empty: datesSection(card({ dueDate: '2026-12-31' }), { today: TODAY }),
};

// ── 「日期」小視窗 ──
function editor(cardData, form = { editing: null, kind: 'milestone', label: '', date: '', note: '' }) {
  const el = globalThis.document.createElement('div');
  let rerenders = 0;
  const target = { id: cardData.id, card: () => cardData, run: async (action) => action() };
  const ctx = { close() {}, rerender() { rerenders += 1; replace(el); renderDatesEditor(el, ctx, target, form, TODAY); } };
  renderDatesEditor(el, ctx, target, form, TODAY);
  return { el, form, rerenders: () => rerenders, ctx };
}
const setValue = (node, value) => { node.value = value; for (const handler of node.listeners.get('input') || []) handler({ target: node }); };
const choose = (node, value) => { node.value = value; for (const handler of node.listeners.get('change') || []) handler({ target: node }); };
const labelled = (root, name) => all(root).find((node) => node.attrs.get('aria-label') === name);
const clickText = (root, label) => tags(root, 'button').find((node) => text(node) === label).listeners.get('click')[0]();

const base = card({ dueDate: '2026-12-31', dates: [date(7, 'milestone', '2026-12-05', { note: '初稿' }), date(8, 'meeting', '2026-12-12')] });
let view = editor(base);
out.editor = {
  rows: byClass(view.el, 'date-row').map((row) => [row.dataset.date, text(row), tags(row, 'input').length]),
  rowClasses: byClass(view.el, 'date-row').map((row) => row.className),
  addButton: tags(view.el, 'button').map(text).includes('新增日期'),
};

// 新增開會
clickText(view.el, '新增日期');
await tick();
const kindSelect = tags(view.el, 'select')[0];
out.editor.kindOptions = tags(kindSelect, 'option').map(text); // 已經有到期日：選項沒有「到期日」
choose(kindSelect, 'meeting');
await tick();
setValue(labelled(view.el, '日期'), '2026-12-18');
setValue(labelled(view.el, '備註'), '  與客戶 A  ');
calls.length = 0;
clickText(view.el, '新增');
await tick();
out.add = { requests: calls.map((c) => [c.method, c.url, c.body]), formClosed: view.form.editing, rerendered: view.rerenders() > 0 };

// 「其他」要有名稱：沒有名稱按新增不會送出
clickText(view.el, '新增日期');
await tick();
choose(tags(view.el, 'select')[0], 'other');
await tick();
setValue(labelled(view.el, '日期'), '2026-12-19');
calls.length = 0;
clickText(view.el, '新增');
await tick();
const noName = calls.length;
setValue(labelled(view.el, '其他日期的名稱'), '驗收');
clickText(view.el, '新增');
await tick();
out.other = { withoutNameRequests: noName, withNameRequests: calls.map((c) => [c.method, c.url, c.body]) };

// 沒有到期日時可以新增到期日（走卡片的 dueDate）
view = editor(card({ dates: [] }));
out.noDates = text(byClass(view.el, 'muted')[0]);
clickText(view.el, '新增日期');
await tick();
out.dueForm = { kinds: tags(tags(view.el, 'select')[0], 'option').map(text), selected: view.form.kind, noteField: Boolean(labelled(view.el, '備註')) };
setValue(labelled(view.el, '日期'), '2026-12-31');
calls.length = 0;
clickText(view.el, '新增');
await tick();
out.dueAdd = calls.map((c) => [c.method, c.url, c.body]);

// 修改、勾選已達成、刪除
view = editor(base);
calls.length = 0;
tags(byClass(view.el, 'date-row')[0], 'button')[0].listeners.get('click')[0](); // 修改階段截止
await tick();
setValue(labelled(view.el, '日期'), '2026-12-06');
clickText(view.el, '儲存');
await tick();
const edit = calls.map((c) => [c.method, c.url, c.body]);
calls.length = 0;
const checkbox = tags(byClass(view.el, 'date-row')[0], 'input')[0];
checkbox.checked = true;
checkbox.listeners.get('change')[0]({ target: checkbox });
await tick();
const achieve = calls.map((c) => [c.method, c.url, c.body]);
calls.length = 0;
tags(byClass(view.el, 'date-row')[1], 'button')[1].listeners.get('click')[0](); // 刪除開會
await tick();
const remove = calls.map((c) => [c.method, c.url, c.body]);
calls.length = 0;
tags(byClass(view.el, 'date-row').find((row) => row.dataset.date === 'due'), 'button')[1].listeners.get('click')[0](); // 刪除到期日
await tick();
const removeDue = calls.map((c) => [c.method, c.url, c.body]);
calls.length = 0;
const dueRow = byClass(view.el, 'date-row').find((row) => row.dataset.date === 'due');
tags(dueRow, 'button')[0].listeners.get('click')[0](); // 修改到期日
await tick();
const dueEdit = { kindDisabled: Boolean(tags(view.el, 'select')[0].disabled), noteField: Boolean(labelled(view.el, '備註')) };
setValue(labelled(view.el, '日期'), '2027-01-05');
clickText(view.el, '儲存');
await tick();
out.change = { edit, achieve, remove, removeDue, dueEdit, dueRequests: calls.map((c) => [c.method, c.url, c.body]) };

// 上限
const many = card({ dates: Array.from({ length: MAX_DATES }, (_, index) => date(index + 1, 'meeting', `2026-12-${String(index + 1).padStart(2, '0')}`)) });
view = editor(many);
out.full = { addButton: tags(view.el, 'button').map(text).includes('新增日期'), message: text(byClass(view.el, 'muted')[0]), max: MAX_DATES };

console.log(JSON.stringify(out));
