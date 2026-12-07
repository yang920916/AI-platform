// 月報底稿文件畫面的版面行為：表格列的標籤排法、右側審查區的收合（含記住選擇）、依據與「沒列入的卡片」的摺疊與搜尋，以及設定視窗送出前的檢查。
// 跑的是真正的 report-doc.js 與 report-settings.js（只有 DOM 與 localStorage 是最小的替身）。
import { all } from './report_dom_shim.mjs';

const store = new Map();
let broken = false;
globalThis.localStorage = {
  getItem: (key) => { if (broken) throw new Error('blocked'); return store.has(key) ? store.get(key) : null; },
  setItem: (key, value) => { if (broken) throw new Error('blocked'); store.set(key, String(value)); },
};

const { reportDoc, SIDE_COLLAPSED_KEY, isKeyLine } = await import('./report-doc.js');
const { checkSettings, MAX_AXES, MAX_SYSTEMS } = await import('./report-settings.js');

const make = () => ({
  summary: { text: '摘要', refs: ['C1'], confirm: true },
  highlights: [],
  axes: [
    { axis: '新系統與流程改善', progress: '完成第一版', next: '', status: '執行中', refs: ['C1'], confirm: false },
    { axis: '權責治理與跨部門協作', progress: '完成會議時間確定', next: '', status: '執行中', refs: ['C1'], confirm: true },
    { axis: '資訊安全', progress: '完成盤點', next: '', status: '接續執行', refs: [], confirm: true },
  ],
  systems: [{ name: 'TODO', progress: '完成草稿', state: '可以開始訪談', next: '', refs: ['C1'], confirm: true }],
  nextMonth: [],
  pending: [],
  closing: { text: '', refs: [], confirm: false },
});
const facts = { C1: { ref: 'C1', cardId: 1, boardId: 1, exists: true, title: '卡片', boardTitle: '開發紀錄', listTitle: '開發', state: '進行中', members: [], description: '', stats: { comments: 1, itemsDone: 0, done: false, records: 1 }, lines: ['11/12 留言：好'] } };
const build = () => reportDoc({ content: make(), facts, axes: ['新系統與流程改善', '權責治理與跨部門協作', '資訊安全'], systems: ['TODO'], title: '標題', month: 11, nextMonth: 12, onChange: () => {} });

const text = (node) => node.textContent;
const byClass = (root, name) => all(root).filter((node) => node.className === name || node.className.split(/\s+/).includes(name));
const out = {};

// 1. 預設：展開；表格列的標籤與狀態疊在同一欄（rd-meta），而且每一列的結構一樣
let root = build();
const layout = () => all(root).find((node) => node.className.startsWith('rd-layout'));
out.defaultLayout = layout().className;
out.defaultSide = byClass(root, 'rd-side').length;
out.collapseButton = byClass(root, 'rd-side-collapse').map((node) => node.attrs.get('aria-expanded'));
const axisRows = all(root).filter((node) => node.className.startsWith('rd-block axis'));
out.axisMeta = axisRows.map((row) => {
  const meta = byClass(row, 'rd-meta')[0];
  return { headAbove: byClass(row, 'rd-block-head').length, kids: meta.childNodes.map((node) => node.className), flags: byClass(row, 'rd-flags')[0].childNodes.map(text), status: text(byClass(row, 'rd-status')[0]) };
});
const systemRow = all(root).find((node) => node.className.startsWith('rd-block system'));
out.systemMeta = { kids: byClass(systemRow, 'rd-meta')[0].childNodes.map((node) => node.className), flags: byClass(systemRow, 'rd-flags')[0].childNodes.map(text), state: text(byClass(systemRow, 'rd-state')[0]) };
const summaryBlock = all(root).find((node) => node.className.startsWith('rd-block summary'));
out.summaryHead = byClass(summaryBlock, 'rd-block-head').map((node) => node.childNodes.map(text));

// 2. 收合：整個審查區換成只剩一個帶筆數的把手，並且記住
all(root).find((node) => node.className.includes('rd-side-collapse')).dispatch('click');
out.collapsed = { layout: layout().className, side: byClass(root, 'rd-side').length, handle: byClass(root, 'rd-side-handle').map((node) => ({ text: text(node), label: node.attrs.get('aria-label'), expanded: node.attrs.get('aria-expanded') })), stored: store.get(SIDE_COLLAPSED_KEY) };
// 收起來之後，文件照常能點、能改
all(root).find((node) => node.className.startsWith('rd-block summary')).dispatch('click');
out.editWhileCollapsed = { textareas: all(root).filter((node) => node.localName === 'textarea').length, handle: byClass(root, 'rd-side-handle').length };

// 3. 記住：重新建出來的畫面一開始就是收合的；再按把手展開、也會記住
root = build();
out.restored = layout().className;
all(root).find((node) => node.className.includes('rd-side-handle')).dispatch('click');
out.expandedAgain = { layout: layout().className, side: byClass(root, 'rd-side').length, stored: store.get(SIDE_COLLAPSED_KEY) };

// 4. localStorage 讀寫失敗（隱私模式等）：當作預設展開，按收合也不會壞掉，只是不會記住
broken = true;
root = build();
out.brokenStart = layout().className;
all(root).find((node) => node.className.includes('rd-side-collapse')).dispatch('click');
out.brokenToggle = layout().className;
broken = false;

// 5. 設定視窗送出前的檢查
const ok = { team: '數位轉型專案小組', axes: 'A\nB', systems: '' };
const lines = (count) => Array.from({ length: count }, (_, index) => `項目${index}`).join('\n');
out.check = {
  ok: checkSettings(ok),
  blankLines: checkSettings({ ...ok, axes: '\nA\n  \nB\n' }),
  emptyTeam: checkSettings({ ...ok, team: '   ' }),
  noAxes: checkSettings({ ...ok, axes: ' \n ' }),
  tooManyAxes: checkSettings({ ...ok, axes: lines(MAX_AXES + 1) }),
  maxAxes: checkSettings({ ...ok, axes: lines(MAX_AXES) }),
  duplicateAxis: checkSettings({ ...ok, axes: 'A\n  A ' }),
  tooManySystems: checkSettings({ ...ok, systems: lines(MAX_SYSTEMS + 1) }),
  maxSystems: checkSettings({ ...ok, systems: lines(MAX_SYSTEMS) }),
  duplicateSystem: checkSettings({ ...ok, systems: 'X\nX' }),
  limits: [MAX_AXES, MAX_SYSTEMS],
};

// 6. 依據的摺疊與搜尋：卡片很多、紀錄很長時，留言多的排前面、預設全部收合、一次只能展開一張，每張只列最近 5 則留言／完成事項
const comment = (day, who, body) => `11/${day} ${who} 留言：${body}`;
const manyFacts = {
  C1: { ref: 'C1', cardId: 1, boardId: 1, exists: true, title: '卡片一', boardTitle: '開發紀錄', listTitle: '開發', state: '進行中', members: [], description: '', stats: { comments: 1, itemsDone: 0, done: false, records: 2 }, lines: [comment(1, '阿需', '一則留言'), '11/2 阿需 移到「開發」列表'] },
  C2: {
    ref: 'C2', cardId: 2, boardId: 1, exists: true, title: '卡片二', boardTitle: '開發紀錄', listTitle: '開發', state: '進行中', members: ['阿需'], description: '說明文字', stats: { comments: 12, itemsDone: 1, done: false, records: 15 },
    lines: [...Array.from({ length: 12 }, (_, index) => comment(index + 1, '小明', `進度 ${index} 熱詞`)), '11/3 完成待辦（清單）：做完一項', '11/4 小明 把到期日改成 11/30', '…（中間省略 2 筆）'],
  },
  C3: { ref: 'C3', cardId: 3, boardId: 1, exists: true, title: '卡片三', boardTitle: '開發紀錄', listTitle: '開發', state: '進行中', members: [], description: '', stats: { comments: 8, itemsDone: 0, done: false, records: 8 }, lines: Array.from({ length: 8 }, (_, index) => comment(index + 1, '怡君', `第 ${index} 則`)) },
  C4: { ref: 'C4', cardId: 4, boardId: 1, exists: true, title: '卡片四', boardTitle: '開發紀錄', listTitle: '開發', state: '進行中', members: [], description: '', stats: { comments: 2, itemsDone: 0, done: false, records: 2 }, lines: [comment(5, '阿需', '<b>粗體</b> 熱詞'), comment(6, '阿需', '平常的留言')] },
};
const manyContent = make();
manyContent.summary.refs = ['C1', 'C2', 'C3', 'C4', 'C9']; // C9 沒有紀錄
const manyRoot = reportDoc({ content: manyContent, facts: manyFacts, axes: ['新系統與流程改善'], systems: [], title: '標題', month: 11, nextMonth: 12, onChange: () => {} });
all(manyRoot).find((node) => node.className.startsWith('rd-block summary')).dispatch('click');
const evidence = all(manyRoot).find((node) => node.className === 'rd-ev');
const cards = () => all(evidence).filter((node) => node.localName === 'details' && node.className === 'rd-fact');
const headTitle = (card) => text(all(card).find((node) => node.className === 'rd-fact-head').childNodes[0]);
const moreSummaries = (card) => all(card).filter((node) => node.className === 'rd-more').map((node) => text(node.childNodes[0]));
out.evidence = {
  toolbar: Boolean(evidence),
  summary: text(all(evidence).find((node) => node.className === 'rd-ev-sum')),
  order: cards().map(headTitle),
  open: cards().map((card) => card.attrs.has('open')),
  counts: cards().map((card) => text(all(card).find((node) => node.className === 'rd-fact-count'))),
  c2: { more: moreSummaries(cards()[0]), shown: all(cards()[0]).filter((node) => node.className === 'rd-lines')[1].childNodes.length, desc: text(all(cards()[0]).find((node) => node.className === 'rd-fact-desc')) },
  missing: all(evidence).filter((node) => node.className === 'rd-fact' && node.localName === 'div').map(text),
  buttons: all(evidence).filter((node) => node.localName === 'button').map(text),
};
// 一次只展開一張：展開第二張，第一張自動收起
const expand = (card) => { card.open = true; card.dispatch('toggle'); };
expand(cards()[1]);
const afterFirst = cards().map((card) => card.open === true);
expand(cards()[0]);
out.accordion = { afterFirst, afterSecond: cards().map((card) => card.open === true) };
all(evidence).find((node) => node.localName === 'button' && text(node) === '全部收合').dispatch('click');
out.accordion.afterCollapseAll = cards().map((card) => card.open === true);
const search = all(evidence).find((node) => node.className.includes('rd-ev-search'));
search.value = '熱詞';
search.dispatch('input');
out.searchHit = {
  summary: text(all(evidence).find((node) => node.className === 'rd-ev-sum')),
  cards: cards().map(headTitle),
  open: cards().map((card) => card.attrs.has('open')),
  counts: cards().map((card) => text(all(card).find((node) => node.className === 'rd-fact-count'))),
  marks: all(evidence).filter((node) => node.localName === 'mark').length,
  html: evidence.outerHTML.includes('<b>') || evidence.outerHTML.includes('<script'),
  escaped: evidence.outerHTML.includes('&lt;b&gt;'),
};
search.value = 'zzz';
search.dispatch('input');
out.searchMiss = { cards: cards().length, note: all(evidence).filter((node) => node.className === 'rd-note').map(text) };
search.value = '';
search.dispatch('input');
out.searchCleared = cards().map((card) => card.attrs.has('open'));

// 卡片少、紀錄也少：沒有工具列（跟以前一樣簡單）
const fewContent = make();
fewContent.summary.refs = ['C1'];
const fewRoot = reportDoc({ content: fewContent, facts: { C1: manyFacts.C1 }, axes: [], systems: [], title: '標題', month: 11, nextMonth: 12, onChange: () => {} });
all(fewRoot).find((node) => node.className.startsWith('rd-block summary')).dispatch('click');
out.few = { toolbar: byClass(fewRoot, 'rd-ev').length, search: byClass(fewRoot, 'rd-ev-search').length, cards: byClass(fewRoot, 'rd-fact').length, open: byClass(fewRoot, 'rd-fact').map((card) => card.attrs.has('open')) };

// 7. 沒列入月報的卡片：同樣的摺疊方式，預設全部收成一行
const unlistedRoot = reportDoc({ content: make(), facts: manyFacts, // make() 已經用了 C1，所以沒列入的是 C2、C3、C4
   axes: [], systems: [], title: '標題', month: 11, nextMonth: 12, onChange: () => {} });
const unlistedBox = byClass(unlistedRoot, 'rd-unlisted')[0];
const unlistedCards = all(unlistedBox).filter((node) => node.localName === 'details' && node.className === 'rd-fact');
out.unlisted = { buttons: all(unlistedBox).filter((node) => node.localName === 'button').map(text), cards: unlistedCards.map(headTitle), open: unlistedCards.map((card) => card.attrs.has('open')), toolbar: byClass(unlistedBox, 'rd-ev-search').length, summary: text(byClass(unlistedBox, 'rd-ev-sum')[0]) };

// 8. 哪些行是留言／完成事項（進度的來源），哪些是操作紀錄（收在「其他紀錄」）
out.keyLines = {
  yes: ['11/12 王小明 留言：好', '11/3 阿需 回覆（已編輯）：好', '11/4 完成待辦（清單）：x', '11/5 標示完成', '11/5 阿需 標示完成'].map(isKeyLine),
  no: ['11/6 阿需 移到「開發」列表', '11/7 阿需 把到期日改成 11/30', '到期日 2026-11-01（整理當下已逾期）', '…（中間省略 3 筆）', '11/8 阿需 更新描述：留言：其實是描述'].map(isKeyLine),
};

// 9. 待確認清單照文件上的順序列（一、亮點、二、三、四、六），不是依資料欄位的順序
const orderContent = make();
orderContent.highlights = [{ number: '3', label: '項跨部門協作事項完成', refs: ['C1'], confirm: true }];
orderContent.nextMonth = [{ axis: '新系統與流程改善', plan: '上線', refs: ['C1'], confirm: true }];
orderContent.closing = { text: '方向不變', refs: ['C1'], confirm: true };
const orderRoot = reportDoc({ content: orderContent, facts, axes: ['新系統與流程改善', '權責治理與跨部門協作', '資訊安全'], systems: ['TODO'], title: '標題', month: 11, nextMonth: 12, onChange: () => {} });
out.reviewOrder = byClass(orderRoot, 'rd-todo-btn').map(text);

process.stdout.write(JSON.stringify(out));
