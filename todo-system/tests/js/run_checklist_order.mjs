// 卡片視窗裡待辦清單（大代辦事項）換順序的按鈕：跑的是真正的 card-checklists.js（只有 DOM 與 fetch 是最小的替身）。
// 重點：只有可以編輯、而且清單不只一份時才有把手與「上移／下移」；第一份不能再上移、最後一份不能再下移；
// 按下去先在畫面上換好，再送 index（拿掉自己之後的位置）給伺服器；伺服器失敗要退回原順序。
import { all } from './report_dom_shim.mjs';

const calls = [];
let failMove = false;
let failGet = false;
globalThis.fetch = async (url, init = {}) => {
  const call = { method: init.method || 'GET', url: String(url), body: init.body ? JSON.parse(init.body) : null };
  calls.push(call);
  if (failMove && call.url.endsWith('/move')) return { ok: false, status: 404, json: async () => ({ detail: '找不到' }) };
  if (failGet && call.method === 'GET') return { ok: false, status: 500, json: async () => ({ detail: '暫時讀不到' }) };
  return { ok: true, status: 200, json: async () => ({ id: 5, checklists: [], attachments: [], comments: [], activities: [] }) };
};
globalThis.document.getElementById = () => ({ append: (el) => { el.remove = () => {}; } });
globalThis.location = { pathname: '/', search: '' };

const { checklistsSection } = await import('./card-checklists.js');
const { setHandlers } = await import('./card-context.js');
const { state } = await import('./store.js');

const byClass = (root, name) => all(root).filter((node) => node.className.split(/\s+/).includes(name));
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
const out = {};

const lists = () => [
  { id: 1, title: '甲', items: [] },
  { id: 2, title: '乙', items: [] },
  { id: 3, title: '丙', items: [] },
];
const titles = () => state.card.checklists.map((checklist) => checklist.title);
const sections = () => checklistsSection(state.card);
const orderButtons = (section) => all(section).filter((node) => node.localName === 'button' && ['上移這份清單', '下移這份清單'].includes(node.attrs.get('aria-label')));
const grips = (section) => byClass(section, 'checklist-grip');

setHandlers(() => {}, () => {});

// ── 可以編輯、有三份清單：每份都有把手與兩顆按鈕；兩端的按鈕停用 ──
state.me = { username: 'boss', name: '王主管', canEdit: true };
state.card = { id: 5, checklists: lists() };
let built = sections();
out.buttons = built.map((section) => ({ grips: grips(section).length, disabled: orderButtons(section).map((button) => button.disabled) }));

// ── 只有一份清單：沒有把手也沒有按鈕（沒有東西可以換） ──
state.card = { id: 5, checklists: [lists()[0]] };
built = sections();
out.single = { grips: grips(built[0]).length, buttons: orderButtons(built[0]).length };

// ── 唯讀的人：看不到把手與按鈕 ──
state.me = { username: 'viewer', name: '唯讀', canEdit: false };
state.card = { id: 5, checklists: lists() };
built = sections();
out.readOnly = { grips: grips(built[0]).length, buttons: orderButtons(built[0]).length };

// ── 按「下移」（第一份）：畫面先換成 乙、甲、丙，送 index 1 ──
const moveRequests = () => calls.filter((call) => call.url.endsWith('/move')).map((call) => [call.url, call.body]);
state.me = { username: 'boss', name: '王主管', canEdit: true };
state.card = { id: 5, checklists: lists() };
calls.length = 0;
built = sections();
orderButtons(built[0])[1].listeners.get('click')[0]();
const downOrder = titles();
await tick();
await tick();
out.down = { order: downOrder, request: moveRequests() };

// ── 按「上移」（最後一份丙）：換成 乙、丙、甲，送 index 1 ──
const [first, second, third] = lists();
state.card = { id: 5, checklists: [second, first, third] };
calls.length = 0;
built = sections();
orderButtons(built[2])[0].listeners.get('click')[0]();
const upOrder = titles();
await tick();
await tick();
out.up = { order: upOrder, request: moveRequests() };

// ── 伺服器失敗：退回原順序，並向伺服器要最新的卡片 ──
state.card = { id: 5, checklists: lists() };
calls.length = 0;
failMove = true;
failGet = true; // 連最新的卡片也讀不到：畫面要停在退回後的原順序
built = sections();
orderButtons(built[0])[1].listeners.get('click')[0]();
for (let i = 0; i < 5; i += 1) await tick();
out.failed = { order: titles(), refetched: calls.some((call) => call.method === 'GET' && call.url === '/api/cards/5') };

// ══ 依企劃書版本與簡稱分組與色塊（V#-簡稱）══
const { chipEl, hueOf } = await import('./card-checklists.js');
const mk = (id, title, done = 0, total = 1) => ({ id, title, items: Array.from({ length: total }, (_, i) => ({ id: id * 10 + i, text: `項目${i}`, done: i < done })) });
const nodes = () => checklistsSection(state.card);
const groupsOut = () => nodes().map((node) => ({
  group: node.dataset ? node.dataset.group : null,
  cls: node.className,
  head: byClass(node, 'checklist-group-head').length,
  chip: byClass(node, 'plan-chip')[0] ? byClass(node, 'plan-chip')[0].textContent : null,
  count: byClass(node, 'group-count')[0] ? byClass(node, 'group-count')[0].textContent : null,
  progress: byClass(node, 'group-progress')[0] ? byClass(node, 'group-progress')[0].textContent : null,
  titles: byClass(node, 'checklist-title').map((title) => title.textContent),
}));

// 有兩份企劃書與一份手動清單：依「版本＋簡稱」分組（版本由小到大，同版本依卡片上的順序），沒有簡稱的排最後。系統板的 V1 與 V2 是兩個色塊
state.me = { username: 'boss', name: '王主管', canEdit: true };
state.card = { id: 8, checklists: [mk(1, '【系統板】V1-S1 進度總覽', 1, 2), mk(2, '【月報】V1-S1 歷史紀錄', 1, 1), mk(3, '手動建立的清單'), mk(4, '【系統板】V2-S1 編號規範', 0, 3)] };
out.groups = groupsOut();
out.hue = { same: hueOf('系統板') === hueOf('系統板'), inRange: hueOf('系統板') >= 0 && hueOf('系統板') < 360, apart: new Set(['系統板', '月報', '個人版'].map(hueOf)).size, chipHue: chipEl('系統板').dataset.hue, chipNone: chipEl('').className };

// 都沒有簡稱：維持原本一份接一份，沒有組標題
state.card = { id: 8, checklists: [mk(1, '清單甲'), mk(2, '清單乙')] };
out.flat = nodes().map((node) => ({ cls: node.className, head: byClass(node, 'checklist-group-head').length }));

// 上移／下移只在同一組裡動：系統板 A(1)、月報 B(2)、系統板 C(3)
state.card = { id: 8, checklists: [mk(1, '【系統板】V1-S1 甲'), mk(2, '【月報】V1-S1 乙'), mk(3, '【系統板】V1-S2 丙')] };
const groupButtons = nodes().flatMap((node) => byClass(node, 'section').filter((s) => s.className.includes('checklist')))
  .map((section) => ({ id: String(section.dataset.checklist), buttons: orderButtons(section).map((button) => button.disabled), grips: grips(section).length }));
out.groupButtons = groupButtons;
calls.length = 0;
const allSections = nodes().flatMap((node) => byClass(node, 'section').filter((s) => s.className.includes('checklist')));
orderButtons(allSections.find((s) => String(s.dataset.checklist) === '1'))[1].listeners.get('click')[0]();
const afterDown = state.card.checklists.map((c) => c.id);
await tick();
await tick();
out.groupDown = { order: afterDown, request: moveRequests() };
state.card = { id: 8, checklists: [mk(1, '【系統板】V1-S1 甲'), mk(2, '【月報】V1-S1 乙'), mk(3, '【系統板】V1-S2 丙')] };
calls.length = 0;
const sections2 = nodes().flatMap((node) => byClass(node, 'section').filter((s) => s.className.includes('checklist')));
orderButtons(sections2.find((s) => String(s.dataset.checklist) === '3'))[0].listeners.get('click')[0]();
const afterUp = state.card.checklists.map((c) => c.id);
await tick();
await tick();
out.groupUp = { order: afterUp, request: moveRequests() };

// 每一組預設收合；點組標題才展開，展開過的重畫之後還在
state.card = { id: 9, checklists: [mk(1, '【系統板】V1-S1 甲'), mk(2, '【月報】V1-S1 乙')] };
let rendered = nodes();
const headOf = (node) => byClass(node, 'checklist-group-head')[0];
const defaults = [rendered[0].className, rendered[1].className];
const ariaDefault = headOf(rendered[0]).getAttribute('aria-expanded');
headOf(rendered[0]).listeners.get('click')[0]();
const openedNow = rendered[0].className;
const ariaOpened = headOf(rendered[0]).getAttribute('aria-expanded');
rendered = nodes();
out.collapse = { defaults, ariaDefault, openedNow, ariaOpened, afterRedraw: [rendered[0].className, rendered[1].className] };
// 新增清單時，它所在的那一組要開著（不然剛加的清單藏在收起來的組裡）
const { addChecklist } = await import('./card-checklists.js');
state.card = { id: 10, checklists: [mk(61, '【系統板】V1-S1 甲'), mk(62, '【月報】V1-S1 乙')] };
await addChecklist('【月報】V1-S2 新加的');
state.card = { id: 10, checklists: [mk(61, '【系統板】V1-S1 甲'), mk(62, '【月報】V1-S1 乙'), mk(63, '【月報】V1-S2 新加的', 0, 0)] };
out.addedGroup = nodes().map((node) => [node.dataset.group, node.className]);
await addChecklist('手動加的清單');
state.card = { id: 10, checklists: [mk(61, '【系統板】V1-S1 甲'), mk(63, '【月報】V1-S2 新加的', 0, 0), mk(64, '手動加的清單', 0, 0)] };
out.addedManual = nodes().map((node) => [node.dataset.group, node.className]);

// ── 版本色塊（V4）：一份企劃書一個色塊，文字寫 V#-簡稱，依版本由小到大 ──
const { groupOf, groupLabelOf } = await import('./plan-chip.js');
state.card = { id: 20, checklists: [mk(1, '【獨立化優化】V3-S1 優化A', 1, 2), mk(2, '【獨立化】V1-S1 基礎', 2, 2), mk(3, '【部門權限】V2-S1 權限', 0, 1), mk(4, '【獨立化】V1-S2 其他', 0, 2), mk(5, '【手寫】自訂清單'), mk(6, '手動清單'), mk(7, '【獨立化】V3-S1 同簡稱不同版本', 0, 1)] };
out.versionGroups = groupsOut();
out.versionColors = {
  sameLabel: chipEl('V1-獨立化').dataset.hue === chipEl('V1-獨立化').dataset.hue,
  versionsApart: chipEl('V1-獨立化').dataset.hue !== chipEl('V3-獨立化').dataset.hue,
  // 同一個簡稱的相鄰版本要一眼分得開：色相至少差 90 度（黃金角 137.5 度），前五個版本任兩個至少差 45 度
  consecutiveGap: (() => {
    const gap = (a, b) => { const d = Math.abs(a - b) % 360; return Math.min(d, 360 - d); };
    const hues = [1, 2, 3, 4, 5].map((v) => Number(chipEl(`V${v}-部門權限`).dataset.hue));
    return { next: Math.min(...hues.slice(1).map((hue, i) => gap(hues[i], hue))), any: Math.min(...hues.flatMap((a, i) => hues.slice(i + 1).map((b) => gap(a, b)))) };
  })(),
  plainStillByText: chipEl('系統板').dataset.hue,
  chipText: chipEl('V3-獨立化優化').textContent, versionedTitle: chipEl('V3-獨立化優化').attrs.get('title'), plainTitle: chipEl('手寫').attrs.get('title'),
};
out.groupOf = {
  versioned: groupOf('【RAG獨立化】V3-S1 優化'), plain: groupOf('【自訂】沒有編號'), manual: groupOf('手動清單'), lowercase: groupOf('【系統板】v2-s1 小寫'),
  stageLike: groupOf('【系統板】V2-S10 兩位數階段'), notStage: groupOf('【系統板】V2-Sx 不是階段'), label: groupLabelOf('【部門權限】V2-S1 權限'), noLabel: groupLabelOf('手動'),
};
// 上移／下移只在同一個色塊裡動：V1-獨立化 有兩份（2、4），V3-獨立化 與 V3-獨立化優化 各一份
const versionButtons = nodes().flatMap((node) => byClass(node, 'section').filter((s) => s.className.includes('checklist')))
  .map((section) => ({ id: String(section.dataset.checklist), controls: orderButtons(section).length }));
out.versionButtons = versionButtons;
// 新增清單時，它所在的色塊要開著
await addChecklist('【部門權限】V2-S2 新加的');
state.card = { id: 20, checklists: [mk(3, '【部門權限】V2-S1 權限'), mk(30, '【部門權限】V2-S2 新加的', 0, 0), mk(2, '【獨立化】V1-S1 基礎')] };
out.addedVersioned = nodes().map((node) => [node.dataset.group, node.className]);

// ══ 待辦清單預設收合 ══
const flatSections = () => checklistsSection(state.card);
const view = (section) => ({
  cls: section.className, toggle: byClass(section, 'checklist-toggle').length,
  count: byClass(section, 'checklist-count')[0] ? byClass(section, 'checklist-count')[0].textContent : null,
  expanded: byClass(section, 'checklist-toggle')[0] ? byClass(section, 'checklist-toggle')[0].attrs.get('aria-expanded') : null,
});
state.me = { username: 'boss', name: '王主管', canEdit: true };
state.card = { id: 11, checklists: [mk(41, '清單甲', 1, 3), mk(42, '空清單', 0, 0)] };
let secs = flatSections();
out.fold = { defaults: secs.map(view) };
// 點箭頭展開：只換樣式；重畫之後還是展開；再點一次收回去
const toggleOf = (section) => byClass(section, 'checklist-toggle')[0];
toggleOf(secs[0]).listeners.get('click')[0]();
out.fold.opened = view(secs[0]);
out.fold.afterRedrawOpen = view(flatSections()[0]);
toggleOf(secs[0]).listeners.get('click')[0]();
out.fold.closedAgain = view(secs[0]);
out.fold.afterRedrawClosed = view(flatSections()[0]);
// 新增項目時清單要一直開著（不然新增第一個項目後清單就收起來）
state.card = { id: 11, checklists: [mk(43, '要新增項目的清單', 0, 2)] };
secs = flatSections();
const addBox = byClass(secs[0], 'add-item')[0];
const addInput = all(addBox).find((node) => node.localName === 'input');
addInput.value = '新項目';
addInput.listeners.get('input')[0]({ target: addInput });
all(addBox).find((node) => node.localName === 'button').listeners.get('click')[0]();
await tick();
await tick();
state.card = { id: 11, checklists: [mk(43, '要新增項目的清單', 0, 3)] };
out.fold.afterAdd = view(flatSections()[0]);
// 沒有簡稱的清單、有簡稱的組裡的清單，一樣預設收合
state.card = { id: 12, checklists: [mk(51, '【系統板】V1-S1 甲', 1, 2), mk(52, '【系統板】V1-S2 乙', 0, 2)] };
out.fold.inGroup = byClass(flatSections()[0], 'section').filter((node) => node.className.split(/\s+/).includes('checklist')).map(view);

console.log(JSON.stringify(out));
