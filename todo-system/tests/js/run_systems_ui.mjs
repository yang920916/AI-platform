// 系統板的畫面行為：總覽的欄（有未完成的事／只剩待部署／目前沒有待辦）與卡片（現在、還剩什麼、逾期、標籤顏色）、篩選、資料來源與讀不到時的提醒、
// 詳細視窗（很安靜：還沒完成、最近完成，加一個收起來的別名）、別名的修改。跑的是真正的 systems-format.js、systems-overview.js、systems-detail.js、
// systems-history.js、systems-bar.js（只有 DOM 與 fetch 是最小的替身）。
import { all } from './report_dom_shim.mjs';

const calls = [];
globalThis.fetch = async (url, init = {}) => {
  const body = init.body ? JSON.parse(init.body) : null;
  calls.push({ method: init.method || 'GET', url: String(url), body });
  const reply = (status, json) => ({ ok: status < 400, status, json: async () => json });
  if (String(url).includes('/history')) return reply(200, { events: [{ id: 1, action: 'edit', fieldKey: 'aliases', summary: '修改別名', actorName: '王主管', at: '2026-11-16T01:00:00Z', before: { value: [] }, after: { value: ['開會神器'] } }], more: false });
  if (init.method === 'PUT' && nextPut) return reply(nextPut.status, nextPut.json);
  return reply(200, {});
};
let nextPut = null;
globalThis.document.getElementById = () => ({ append: (el) => { el.remove = () => {}; } }); // toast 的容器
globalThis.location = { pathname: '/systems', search: '' };
const copied = [];
Object.defineProperty(globalThis, 'navigator', { value: { clipboard: { writeText: async (value) => { copied.push(value); } } }, configurable: true });

const { COLUMNS, columnOf, columnsFor, matches, badgesFor, lastLine, boardView, toolbarView, syncPillView, tagColor, remainingFor, isOverdue, overdueCount, subjectParts, todayKey } = await import('./systems-overview.js');
const { createDetail, timelineDays } = await import('./systems-detail.js');
const { planBlock, planSummary } = await import('./systems-plan.js');
const { eventItem } = await import('./systems-history.js');
const { barView } = await import('./systems-bar.js');
const { ago, shortDay } = await import('./systems-format.js');

const text = (node) => node.textContent;
const byClass = (root, name) => all(root).filter((node) => node.className.split(/\s+/).includes(name));
const buttons = (root) => all(root).filter((node) => node.localName === 'button');
const out = {};
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
const NOW = new Date(); // 「今天」用真的現在：每個日期都是相對今天算的，哪天跑結果都一樣
const iso = (days) => new Date(NOW.getTime() - days * 86400000).toISOString();

// ── 日期 ──
out.ago = [0, 1, 5, 13, 14, 40, 70, 400, 800].map((days) => ago(iso(days), NOW));
out.shortDay = [shortDay('2026-11-05T00:00:00'), shortDay(null), ago(null), shortDay('2026-11-05'), shortDay('2026-12-31')];

// ── 總覽 ──
const TODAY = todayKey(NOW); // 判斷逾期用的今天
const dkey = (days) => todayKey(new Date(NOW.getFullYear(), NOW.getMonth(), NOW.getDate() + days, 12)); // 離今天幾天的日期（YYYY-MM-DD）
const md = (key) => `${Number(key.slice(5, 7))}/${Number(key.slice(8))}`;
const progress = (over = {}) => ({ state: 'clear', lastUpdate: null, remaining: [], openCount: 0, doneCount: 0, commits14: 0, commits30: 0, pendingDeploy: 0, hasStatus: false, gitTracked: true, members: [], ...over });
const sys = (over = {}) => ({ clientId: 'a', name: 'A', registeredName: '', tags: [], maintenance: false, archived: false, ...over, progress: progress(over.progress) });
const rcard = (id, title, dueDate = null) => ({ kind: 'card', id, title, dueDate });
const rdeploy = (title) => ({ kind: 'deploy', title });
const list = [
  sys({ clientId: 'new', name: 'B 最近', tags: ['全公司', '管理部'], progress: { state: 'open', lastUpdate: { at: iso(0), text: 'fix(b): 剛修好', source: 'Git' }, openCount: 3, pendingDeploy: 1, commits14: 5,
    remaining: [rcard(1, '沒有到期日的卡片'), rcard(2, '一週後到期', dkey(7)), rcard(3, '後天到期', dkey(2)), rdeploy('淺色主題')], members: [{ username: 'boss', name: '王主管' }] } }),
  sys({ clientId: 'older', name: 'A 較早', progress: { state: 'open', lastUpdate: { at: iso(6), text: '會議系統：驗證中', source: 'TODO' }, openCount: 1, remaining: [rcard(4, '已經逾期的卡片', dkey(-6))], commits14: 1 } }),
  sys({ clientId: 'same', name: 'C 同一天（名稱排後）', progress: { state: 'open', lastUpdate: { at: iso(6), text: '同一個時間', source: 'Git' }, openCount: 1, remaining: [rcard(5, '另一張卡片')], commits14: 1 } }),
  sys({ clientId: 'dep', name: 'D 只剩待部署', progress: { state: 'deploy', lastUpdate: { at: iso(2), text: 'docs: 補文件', source: 'Git' }, pendingDeploy: 2, remaining: [rdeploy('第一個待部署'), rdeploy('第二個待部署')] } }),
  sys({ clientId: 'quiet', name: 'E 沒待辦', maintenance: true, progress: { state: 'clear', lastUpdate: { at: iso(90), text: 'docs: 舊的', source: 'Git' } } }),
  sys({ clientId: 'never', name: 'F 什麼都沒有', tags: ['範例', '業務部', '設定'], progress: { state: 'clear', gitTracked: false } }),
  sys({ clientId: 'old', name: 'G 封存', archived: true, progress: { state: 'clear' } }),
];
const none = { maintenance: false, cards: false, q: '' };
const grouped = (showArchived, filters = none) => Object.fromEntries(columnsFor(list, filters, showArchived, TODAY).map((column) => [column.key, column.systems.map((item) => item.clientId)]));
out.columnTitles = COLUMNS.map((column) => column.title);
out.columnOf = Object.fromEntries(list.map((item) => [item.clientId, columnOf(item)]));
out.grouped = grouped(false);
out.groupedWithArchived = grouped(true);
out.filters = {
  maint: grouped(false, { ...none, maintenance: true }),
  cards: grouped(false, { ...none, cards: true }),
  search: grouped(false, { ...none, q: ' 剛修好 ' }),
  searchTag: grouped(false, { ...none, q: '業務部' }),
  searchCode: grouped(false, { ...none, q: 'OLDER' }),
  searchRemaining: grouped(false, { ...none, q: '一週後' }),
  searchDeploy: grouped(false, { ...none, q: '淺色主題' }),
};
out.badges = Object.fromEntries(list.map((item) => [item.clientId, badgesFor(item).map((badge) => [badge.cls, badge.text])]));
out.lastLine = [lastLine(list[0]).text, lastLine(list[5]), lastLine(list[1]).source, lastLine(list[1]).text.endsWith('會議系統：驗證中')];
out.tagColors = ['全公司', '範例', '示範', '設定', '業務部'].map(tagColor);
out.expectedDays = { late6: md(dkey(-6)), d2: md(dkey(2)), d7: md(dkey(7)), d4: md(dkey(4)) };
out.noScore = !JSON.stringify(out.badges).includes('%') && !JSON.stringify(out.badges).includes('分');
out.subject = ['feat(todo): 新增 X', 'fix: 修 Y', 'Merge branch main', 'Feat(a-b)!: 大改', ''].map(subjectParts);
out.today = [todayKey(new Date(2026, 10, 5)), isOverdue(rcard(1, 'x', dkey(-1)), TODAY), isOverdue(rcard(1, 'x', TODAY), TODAY), isOverdue(rcard(1, 'x'), TODAY), isOverdue(rdeploy('x'), TODAY)];
out.remaining = {
  new: remainingFor(list[0], TODAY).map((item) => item.title),
  overdueFirst: remainingFor(sys({ progress: { remaining: [rdeploy('部署'), rcard(1, '沒日期'), rcard(2, '下週', dkey(7)), rcard(3, '晚逾期', dkey(-1)), rcard(4, '早逾期', dkey(-15))] } }), TODAY).map((item) => item.title),
  overdue: [overdueCount(list[0], TODAY), overdueCount(list[1], TODAY)],
  none: remainingFor(list[5], TODAY),
};

const opened = [];
const ctx = { filters: { ...none }, showArchived: false, busy: false, today: TODAY, openSystem: (id) => opened.push(id), setFilter: () => {}, setArchived: () => {}, syncNow: () => {} };
const lists = boardView({ systems: list, sync: { lastOkAt: iso(0), lastError: '' } }, ctx);
const cards = lists.flatMap((node) => byClass(node, 'card'));
const cardOf = (id) => cards.find((node) => node.dataset.system === id);
const newCard = cardOf('new');
const remainOf = (id) => {
  const node = byClass(cardOf(id), 'sy-remain')[0];
  return node && {
    cls: node.className, head: byClass(node, 'sy-remain-head').map(text)[0] || null, late: byClass(node, 'sy-late').map(text),
    items: byClass(node, 'sy-remain-item').map((item) => [item.className, byClass(item, 'sy-tag').map(text)[0], text(byClass(item, 'sy-remain-title')[0]), byClass(item, 'badge').map((badge) => [badge.className, text(badge)])]),
    more: byClass(node, 'sy-remain-more').map(text)[0] || null, text: text(node),
  };
};
out.board = {
  lists: lists.map((node) => [node.className, text(byClass(node, 'list-title')[0]), text(byClass(node, 'list-count')[0])]),
  hints: lists.map((node) => byClass(node, 'list-head')[0].attrs.get('title').length > 10),
  cards: cards.length,
  chips: byClass(newCard, 'chip').map((node) => node.className),
  last: text(byClass(newCard, 'sy-last')[0]),
  noUpdate: text(byClass(cardOf('never'), 'sy-last')[0]),
  members: byClass(newCard, 'avatar').length,
  noMembers: byClass(cardOf('older'), 'card-members').length,
  badgeClasses: byClass(newCard, 'badge').filter((node) => !node.className.includes('due')).map((node) => node.className),
  maintBadge: byClass(cardOf('quiet'), 'badge').map(text),
  empty: text(byClass(boardView({ systems: [list[0]], sync: { lastOkAt: null, lastError: '' } }, { ...ctx, today: TODAY })[1], 'list-empty')[0]),
  ordering: lists.map((node) => byClass(node, 'card').map((card) => card.dataset.system)),
  remain: { new: remainOf('new'), older: remainOf('older'), dep: remainOf('dep'), never: remainOf('never') },
  archivedHasNoRemaining: byClass(boardView({ systems: [list[6]], sync: { lastOkAt: null, lastError: '' } }, { ...ctx, showArchived: true })[3], 'sy-remain').length,
};
newCard.dispatch('click');
const enter = { key: 'Enter', shiftKey: false, ctrlKey: false, metaKey: false, altKey: false, isComposing: false, keyCode: 13, timeStamp: 9e6, target: newCard, preventDefault() {} };
newCard.listeners.get('keydown')[0](enter);
newCard.listeners.get('keydown')[0]({ ...enter, isComposing: true });
newCard.listeners.get('keydown')[0]({ ...enter, key: ' ' });
out.opened = opened;

const sources = (over = {}) => ({ git: { available: true, head: { short: 'abc1234', date: iso(0) }, error: '' }, handoff: { available: true, commit: 'abc1234', error: '' }, ...over });
const toolbarOf = (data) => toolbarView(data, ctx);
const okBar = toolbarOf({ systems: list, sync: { lastOkAt: iso(0), lastError: '' }, sources: sources() });
const okText = okBar.map(text).join(' ');
out.toolbar = {
  noSourcesLine: !okText.includes('資料來源') && !okText.includes('HEAD abc1234'),
  head: okBar.flatMap((node) => all(node)).filter((node) => ['h1', 'button'].includes(node.localName)).map((node) => `${node.localName}:${text(node)}`),
  everyButton: okBar.flatMap((node) => buttons(node)).map(text),
  otherControls: okBar.flatMap((node) => all(node)).filter((node) => ['input', 'select', 'label'].includes(node.localName)).length,
  chips: okBar.flatMap((node) => byClass(node, 'sy-chip')).length,
  warnings: okBar.flatMap((node) => byClass(node, 'sy-warn')).length,
};
// 「重新讀取」是頂端列標題下面的膠囊（跟看板頁的「需求同步」同一種 .sync-pill）：綠點＝上次成功、紅點＝失敗、灰點＝還沒讀過、讀取中不能重複按。
let pillClicks = 0;
const pillCtx = { ...ctx, syncNow: () => { pillClicks += 1; } };
const pillOf = (sync, over = {}) => {
  const node = syncPillView({ systems: list, sync }, { ...pillCtx, ...over });
  return { tag: node.localName, cls: node.className, id: node.attrs.get('id'), text: text(node), dot: byClass(node, 'dot').length, icon: all(node).filter((child) => child.localName === 'svg').length, title: node.attrs.get('title') || '', disabled: node.disabled === true, node };
};
const okPill = pillOf({ lastOkAt: iso(0), lastError: '' });
okPill.node.listeners.get('click')[0]();
out.pill = {
  ok: { ...okPill, node: undefined, title: okPill.title.startsWith('上次成功：') && okPill.title.includes('重新讀取 Git 與文件') },
  clicks: pillClicks,
  bad: (({ node, ...rest }) => rest)(pillOf({ lastOkAt: iso(1), lastError: '中央 IAM 回傳錯誤（HTTP 500）' })),
  never: (({ node, ...rest }) => rest)(pillOf({ lastOkAt: null, lastError: '' })),
  busy: (({ node, ...rest }) => rest)(pillOf({ lastOkAt: iso(0), lastError: '' }, { busy: true })),
  noData: syncPillView(null, pillCtx).className,
};
const badBar = toolbarOf({ systems: list, sync: { lastOkAt: iso(1), lastError: '中央 IAM 回傳錯誤（HTTP 500）' }, sources: sources({ git: { available: false, head: null, error: '讀不到 Git 紀錄（沒有掛進 .git）' }, handoff: { available: false, commit: null, error: '讀不到 docs/HANDOFF.md' } }) });
const badText = badBar.map(text).join(' ');
out.toolbarBad = { iam: badText.includes('這次沒有從中央 IAM 更新系統清單') && badText.includes('可能已過期'), git: badText.includes('Git 提交紀錄與 HANDOFF 讀不到') && badText.includes('不一定是真的') };
const evilLists = boardView({ systems: [sys({ name: '<img src=x onerror=alert(1)>', tags: ['<b>x</b>'], progress: { state: 'open', openCount: 1, remaining: [rcard(1, '<img src=x onerror=alert(3)>')], lastUpdate: { at: iso(0), text: '</div><script>alert(2)</script>', source: 'Git' } } })], sync: { lastOkAt: null, lastError: '' } }, ctx);
const evilHtml = evilLists.map((node) => node.outerHTML).join('');
out.evil = { html: evilHtml.includes('<script>') || evilHtml.includes('<img') || evilHtml.includes('<b>x'), escaped: evilHtml.includes('&lt;img src=x onerror=alert(1)&gt;') && evilHtml.includes('&lt;img src=x onerror=alert(3)&gt;') };

const bar = barView([{ id: 1, title: '開發紀錄', visibility: 'all', cardCount: 3 }, { id: 2, title: '開會與議程', visibility: 'admin', cardCount: 0 }]);
const tabs = all(bar).filter((node) => node.localName === 'a');
out.bar = { links: tabs.map((node) => [node.attrs.get('href'), node.className.includes('active')]), titles: tabs.map((node) => node.attrs.get('title')), solo: all(barView([])).filter((node) => node.localName === 'a').length };
out.event = text(eventItem({ id: 1, action: 'edit', fieldKey: 'aliases', summary: '修改別名', actorName: '王主管', at: iso(0), before: { value: [] }, after: { value: ['開會神器', '會議'] } }));

// ── 詳細視窗 ──
const commit = (n, days) => ({ sha: `sha${n}`, short: `abc${String(n).padStart(4, '0')}`, date: iso(days), author: '測試者', subject: `${n % 4 === 0 ? 'docs' : n % 2 ? 'feat' : 'fix'}(meeting): 第 ${n} 筆` });
const card = (id, title, over = {}) => ({ id, title, listTitle: '開發', boardId: 1, boardTitle: '開發紀錄', dueDate: null, members: [], done: false, doneAt: null, updatedAt: iso(1), lastComment: null, evidence: '標題含「會議系統」', ...over });
const sample = (over = {}) => ({
  clientId: 'meeting-system', name: 'AI 會議整理系統', registeredName: '', tags: ['全公司', '管理部'], maintenance: false, archived: false, archivedAt: null, firstSeenAt: iso(30), iamSeenAt: iso(0),
  progress: {
    aliases: { defaults: ['meeting-system', '會議系統'], custom: ['開會神器'], effective: ['meeting-system', '會議系統', '開會神器'] },
    state: 'open', lastUpdate: { at: iso(1), text: 'fix(meeting): 修正逐字稿', source: 'Git' },
    status: [{ id: 3, subject: 'AI 會議整理系統', title: '會議系統目前的狀態', body: '錄音辨識已上線\n<script>alert(1)</script>', managed: 'auto', updatedAt: iso(2), evidence: '名稱含「AI 會議整理系統」' }],
    todo: { open: [card(7, '會議系統：錄音檔辨識', { dueDate: dkey(4), members: ['boss'], lastComment: { body: '流程已經跑通，等部署', author: '管理部主管', at: iso(1) } }), card(9, '會議系統：已經逾期', { dueDate: dkey(-6) })], openCount: 2, done: [card(8, '會議系統：附件', { done: true, doneAt: iso(5) })], doneCount: 1 },
    git: { tracked: true, available: true, directory: 'meeting-system', commits: Array.from({ length: 14 }, (_, i) => commit(i + 1, i + 1)), recent14: 12, recent30: 14, windowFull: false },
    handoff: { section: 'meeting-system', available: true, items: [{ title: '淺色主題', status: '已推送；**待重建**', summary: '已推送；待重建', pending: true, evidence: '已推送；待重建' }, { title: '附件辨識', status: '已完成', summary: '已完成', pending: false, evidence: '' }], pendingCount: 1 },
  },
  plan: { documents: [
    { path: 'attachment:5', title: 'A 企劃', version: 'V0.2', updated: '2026-11-10', older: 2, source: { kind: 'attachment', cardId: 7, boardId: 1, label: '開發版卡片「A 企劃卡」的附件 a.docx', at: iso(1), truncated: true },
      phases: [{ title: '第一階段', status: 'done', note: '已完成' }, { title: '第二階段', status: 'done', note: '' }, { title: '第三階段', status: 'doing', note: '進行中', tasks: { done: 1, total: 2 } }] },
    { path: 'b.md', title: 'B 企劃', version: '', updated: null, older: 0, source: { kind: 'repo', label: 'b.md', at: iso(3) }, phases: [{ title: '第一期', status: 'unmarked', note: '' }, { title: '第二期', status: 'todo', note: '視需要' }] },
  ], skipped: [{ name: '舊版.doc', reason: '舊版 Office 格式（.doc）讀不了', cardId: 7, boardId: 1, cardTitle: 'A 企劃卡' }], warnings: ['repo 裡的企劃書讀不到：讀不到 Git 紀錄'] },
  setup: { commit: 'abc1234', readAt: iso(0),
    locations: [{ key: 'port', label: 'Port', value: '8001', source: 'compose.yaml（ports）' }, { key: 'vm', label: 'VM 路徑', value: '/srv/enterprise-ai-platform/meeting-system', source: '設定的 VM 根目錄＋系統目錄' }],
    stack: [{ key: 'backend', label: '後端', main: 'FastAPI', items: ['Uvicorn', 'psycopg2'], note: 'Python 3.11', source: 'requirements.txt' }, { key: 'frontend', label: '前端', main: '原生 JavaScript', items: ['ES modules'], note: '', source: '目錄內容' }] },
  sources: sources(), people: { boss: '管理部主管' }, avatars: {}, ...over,
});
const closed = [];
const changed = [];
const makeCtx = (over = {}) => ({ sync: { lastError: '' }, today: TODAY, close: () => closed.push(true), onChanged: (system) => changed.push(system.clientId), ...over });
const tabButtons = (d) => all(d.el).filter((node) => node.localName === 'button' && node.dataset && node.dataset.tab);
const openTab = async (d, key) => { tabButtons(d).find((node) => node.dataset.tab === key).dispatch('click'); await tick(); };
const activeTab = (d) => tabButtons(d).find((node) => node.className.split(/\s+/).includes('on')).dataset.tab;
const panelOf = (d) => byClass(d.el, 'sy-tabpanel')[0];
const heads = (root) => byClass(root, 'sy-block').map((node) => text(byClass(node, 'sy-block-head')[0].childNodes[0]));
const detail = createDetail(sample(), makeCtx());
await tick();
const detailText = text(detail.el);
const side = byClass(detail.el, 'modal-side')[0];
out.detail = {
  isModal: detail.el.className.includes('modal-backdrop') && byClass(detail.el, 'modal-body').length === 1 && byClass(detail.el, 'modal-main').length === 1 && side !== undefined,
  ribbonChips: byClass(detail.el, 'chips-row').flatMap((row) => byClass(row, 'chip')).map((node) => node.className),
  pill: text(byClass(detail.el, 'sy-state')[0]),
  lead: text(byClass(detail.el, 'sy-lead-line')[0]),
  blocks: heads(detail.el),
  blockSource: text(byClass(byClass(detail.el, 'sy-block')[1], 'sy-block-source')[0]),
  sideTitle: text(byClass(side, 'side-head')[0]),
  noFolds: byClass(detail.el, 'sy-fold').length === 0,
  noHandoffText: !/HANDOFF 的狀態/.test(detailText),
  noDeployButton: !/部署(按鈕|現在)|執行指令|SSH|終端機/.test(buttons(detail.el).map(text).join(',')),
  noHandoverFields: !/交接|待補|確認過|必填/.test(detailText),
  source: detailText.includes('中央 IAM 系統清單') && detailText.includes('Git：meeting-system/（HEAD abc1234'),
};
out.tabs = {
  labels: tabButtons(detail).map(text), selected: tabButtons(detail).map((node) => node.attrs.get('aria-selected')), roles: tabButtons(detail).map((node) => node.attrs.get('role')),
  list: byClass(detail.el, 'sy-tabs')[0].attrs.get('role'), panelRole: panelOf(detail).attrs.get('role'), panel: panelOf(detail).dataset.panel,
  twoColumns: !byClass(detail.el, 'modal-body')[0].className.includes('sy-single') && side !== undefined,
};
const planNode = byClass(detail.el, 'sy-plan')[0];
out.plan = {
  percent: text(byClass(planNode, 'sy-plan-pct')[0]), line: text(byClass(planNode, 'sy-plan-line')[0]),
  segs: byClass(planNode, 'seg').map((node) => node.className), segTitles: byClass(planNode, 'seg').map((node) => node.attrs.get('title')).slice(0, 2),
  docs: byClass(planNode, 'sy-doc').map((node) => [node.dataset.doc, text(byClass(node, 'sy-doc-head')[0])]),
  sources: byClass(planNode, 'sy-doc-source').map(text), sourceLinks: byClass(planNode, 'sy-doc-source').map((node) => all(node).filter((child) => child.localName === 'a').map((child) => child.attrs.get('href'))),
  skipped: byClass(panelOf(detail), 'sy-skip').map(text), notes: byClass(panelOf(detail), 'sy-note').map(text).filter((line) => line.startsWith('repo 裡')),
  phases: byClass(planNode, 'sy-phase').map((node) => [node.dataset.phase, text(byClass(node, 'sy-phase-body')[0]), text(byClass(node, 'sy-phase-state')[0])]),
  source: text(byClass(byClass(detail.el, 'sy-block')[0], 'sy-block-source')[0]),
  weighted: planSummary({ documents: [{ phases: [{ status: 'doing', marked: true, tasks: { done: 1, total: 2 } }, { status: 'todo', marked: true }] }] }).percent,
  summary: planSummary({ documents: sample().plan.documents }), summaryEmpty: planSummary({ documents: [] }), summaryNone: planSummary({}), summaryUnmarked: planSummary({ documents: [{ phases: [{ status: 'unmarked' }, { status: 'unmarked' }] }] }), summaryOptionalOnly: planSummary({ documents: [{ phases: [{ status: 'unmarked' }, { status: 'todo', marked: false }] }] }).percent, summaryOneMark: planSummary({ documents: [{ phases: [{ status: 'unmarked' }, { status: 'todo' }] }] }).percent,
  allUnmarked: text(planBlock({ documents: [{ path: 'x.md', title: 'X', version: '', updated: null, phases: [{ title: 'p', status: 'unmarked', note: '' }, { title: 'q', status: 'unmarked', note: '' }] }] })),
  missing: text(planBlock(undefined)), unreadable: text(planBlock({ documents: [], error: '讀不到 Git 紀錄（沒有掛進 .git）' })), noDocs: text(planBlock({ documents: [] })), noPhases: text(planBlock({ documents: [{ path: 'x.md', title: 'X', version: '', updated: null, phases: [] }] })),
};
out.status = { body: text(byClass(detail.el, 'sy-status-body')[0]), meta: text(byClass(detail.el, 'sy-status-meta')[0]), html: detail.el.outerHTML.includes('<script>') };
const work = byClass(detail.el, 'sy-work-item');
const link = (item) => all(item).find((node) => node.localName === 'a');
out.work = {
  count: work.length, kinds: work.map((item) => item.dataset.kind), classes: work.map((item) => item.className),
  order: work.map((item) => text(byClass(item, 'sy-work-title')[0])),
  href: link(work[1]).attrs.get('href'), why: link(work[1]).attrs.get('title'), target: link(work[1]).attrs.get('target'),
  tags: work.map((item) => text(byClass(item, 'sy-tag')[0])),
  lateBadge: byClass(work[0], 'badge').map((node) => [node.className, text(node)]), dueBadge: byClass(work[1], 'badge').map((node) => [node.className, text(node)]),
  meta: text(byClass(work[1], 'sy-work-meta')[0]), note: text(byClass(work[1], 'sy-work-note')[0]), noNote: byClass(work[0], 'sy-work-note').length,
  deployNote: text(byClass(work[2], 'sy-work-note')[0]), deployLink: all(work[2]).filter((node) => node.localName === 'a').length,
};
const dayTexts = () => byClass(byClass(detail.el, 'modal-side')[0], 'sy-day').map((node) => [node.dataset.day.length === 10, text(byClass(node, 'sy-day-head')[0]), byClass(node, 'sy-day-item').map((item) => text(item))]);
const firstDays = dayTexts();
out.timeline = {
  days: firstDays.length, first: firstDays[0][2], fifth: firstDays[4][2], minorDay: firstDays[3][2], types: byClass(byClass(detail.el, 'modal-side')[0], 'sy-type').slice(0, 3).map(text),
  hasHash: text(byClass(detail.el, 'modal-side')[0]).includes('abc0001'), button: buttons(byClass(detail.el, 'modal-side')[0]).map(text),
  tooltip: all(byClass(detail.el, 'modal-side')[0]).find((node) => node.dataset && node.dataset.kind === 'commit').attrs.get('title'),
};
buttons(byClass(detail.el, 'modal-side')[0]).find((node) => text(node).startsWith('看更早')).dispatch('click');
await tick();
out.timeline.afterExpand = dayTexts().length;
out.timeline.collapseLabel = buttons(byClass(detail.el, 'modal-side')[0]).map(text);
out.timeline.pure = timelineDays(sample().progress).map((entry) => [entry.done.length, entry.commits.length, entry.minor.length]).slice(0, 6);

// 分頁：系統設置（唯讀、可複製）、方向鍵切換、定位
await openTab(detail, 'setup');
const setupPanel = () => panelOf(detail);
out.setup = {
  tab: activeTab(detail), single: byClass(detail.el, 'modal-body')[0].className.includes('sy-single'), noAside: byClass(detail.el, 'modal-side').length === 0, panel: setupPanel().dataset.panel,
  blocks: heads(setupPanel()), origin: text(byClass(byClass(setupPanel(), 'sy-block')[0], 'sy-block-source')[0]),
  rows: byClass(setupPanel(), 'sy-kv-row').map((row) => [row.dataset.key, text(byClass(row, 'sy-kv-label')[0]), text(byClass(row, 'sy-kv-value')[0]), text(byClass(row, 'sy-kv-source')[0])]),
  stack: byClass(setupPanel(), 'sy-stack-card').map((node) => [node.dataset.stack, text(byClass(node, 'sy-stack-main')[0]), byClass(node, 'sy-tech').map(text), text(byClass(node, 'sy-block-source')[0])]),
  footnote: text(byClass(setupPanel(), 'sy-note').at(-1)), noButtonsExceptCopy: buttons(setupPanel()).every((node) => text(node) === '複製'),
};
buttons(setupPanel()).find((node) => node.attrs.get('aria-label') === '複製Port').dispatch('click');
await tick();
out.setup.copied = [...copied];
const arrow = (key) => { tabButtons(detail).find((node) => node.className.split(/\s+/).includes('on')).listeners.get('keydown')[0]({ key, preventDefault() {} }); };
arrow('ArrowRight'); const afterRight = activeTab(detail);
arrow('ArrowRight'); const afterWrap = activeTab(detail);
arrow('ArrowLeft'); const afterLeft = activeTab(detail);
arrow('Home');
out.keys = { afterRight, afterWrap, afterLeft, ignoresOthers: activeTab(detail) === afterLeft };
await openTab(detail, 'locate');
const panel = () => panelOf(detail);
const addInput = () => all(panel()).find((node) => node.localName === 'input');
out.locate = {
  tab: activeTab(detail), single: byClass(detail.el, 'modal-body')[0].className.includes('sy-single'), blocks: heads(panel()),
  intro: text(byClass(panel(), 'sy-note')[0]), cardsSource: text(byClass(byClass(panel(), 'sy-block')[1], 'sy-block-source')[0]),
  cards: byClass(panel(), 'sy-card-row').map((row) => [row.dataset.state, text(byClass(row, 'sy-card-main')[0]), text(byClass(row, 'sy-why')[0])]),
  hrefs: byClass(panel(), 'sy-card-row').map((row) => all(row).find((node) => node.localName === 'a').attrs.get('href')),
  events: byClass(panel(), 'sy-ev').length, hint: text(panel()).includes('沒有對上的卡片，不會算進這個系統的進度'),
};
out.aliases = { defaults: byClass(panel(), 'sy-alias').filter((node) => !node.className.includes('custom')).map(text), custom: all(panel()).filter((node) => node.className.split(/\s+/).includes('custom')).map((node) => text(node)), events: byClass(panel(), 'sy-ev').length };
nextPut = { status: 200, json: sample({ progress: { ...sample().progress, aliases: { defaults: ['meeting-system', '會議系統'], custom: ['開會神器', '新稱呼'], effective: [] } } }) };
calls.length = 0;
addInput().value = ' 新稱呼 ';
buttons(panel()).find((node) => text(node).includes('加入')).dispatch('click');
await tick(); await tick();
const put = calls.find((call) => call.method === 'PUT');
out.aliasAdd = { url: put.url, body: put.body, changed: [...changed], custom: all(panel()).filter((node) => node.className.split(/\s+/).includes('custom')).map((node) => text(node)), tabAfter: panelOf(detail).dataset.panel };
calls.length = 0;
addInput().value = '會議系統';
buttons(panel()).find((node) => text(node).includes('加入')).dispatch('click');
await tick();
out.aliasDuplicate = calls.filter((call) => call.method === 'PUT').length;
// Enter 也能加入，但輸入法選字中的 Enter 不算（ime.js 的 isSubmitEnter）
const enterEvent = { key: 'Enter', shiftKey: false, ctrlKey: false, metaKey: false, altKey: false, isComposing: false, keyCode: 13, timeStamp: 9e6, target: null, preventDefault() {} };
calls.length = 0;
addInput().value = '輸入法選字中';
addInput().listeners.get('keydown')[0]({ ...enterEvent, isComposing: true });
await tick();
out.enterWhileComposing = calls.filter((call) => call.method === 'PUT').length;
nextPut = { status: 200, json: sample({ progress: { ...sample().progress, aliases: { defaults: ['meeting-system', '會議系統'], custom: ['開會神器', '輸入法選字中'], effective: [] } } }) };
addInput().listeners.get('keydown')[0](enterEvent);
await tick(); await tick();
out.enterAdds = calls.filter((call) => call.method === 'PUT').map((call) => call.body);
calls.length = 0;
const removeButton = buttons(panel()).find((node) => node.attrs.get('aria-label') === '移除稱呼 開會神器');
nextPut = { status: 200, json: sample() };
removeButton.dispatch('click');
await tick(); await tick();
out.aliasRemove = calls.find((call) => call.method === 'PUT').body;
nextPut = null;

// 關閉：右上角的叉叉
buttons(detail.el).find((node) => node.attrs.get('aria-label') === '關閉').dispatch('click');
detail.el.listeners.get('mousedown')[0]({ target: detail.el });
detail.el.listeners.get('mousedown')[0]({ target: byClass(detail.el, 'modal')[0] });
out.closed = closed.length;

// 沒有的來源：每一塊都說清楚，不假裝
const noGit = createDetail(sample({ sources: sources({ git: { available: false, head: null, error: '讀不到 Git 紀錄（沒有掛進 .git）' }, handoff: { available: false, commit: null, error: '讀不到 docs/HANDOFF.md' } }),
  progress: { ...sample().progress, git: { ...sample().progress.git, available: false, commits: [], recent14: 0, recent30: 0 }, handoff: { section: 'meeting-system', available: false, items: [], pendingCount: 0 } } }), makeCtx());
await tick();
const noGitText = text(noGit.el);
out.noGit = { side: noGitText.includes('Git 讀不到：讀不到 Git 紀錄'), handoff: noGitText.includes('docs/HANDOFF.md 讀不到，所以待部署的項目沒有列在這裡'), todoStillThere: byClass(noGit.el, 'sy-work-item').length === 2, doneCardStillThere: byClass(noGit.el, 'sy-day-item').length === 1 };
const external = createDetail(sample({ clientId: 'crm', progress: { ...sample().progress, git: { tracked: false, available: true, directory: null, commits: [], recent14: 0, recent30: 0, windowFull: false }, handoff: { section: null, available: true, items: [], pendingCount: 0 } } }), makeCtx());
await tick();
const externalText = text(external.el);
out.external = { git: externalText.includes('這個系統不在這個 repo'), noHandoffSource: !externalText.includes('HANDOFF〈'), cards: byClass(external.el, 'sy-work-item').length };
const empty = createDetail(sample({ progress: { ...sample().progress, status: [], todo: { open: [], openCount: 0, done: [], doneCount: 0 }, lastUpdate: null, state: 'clear', git: { ...sample().progress.git, commits: [] }, handoff: { section: 'meeting-system', available: true, items: [], pendingCount: 0 } } }), makeCtx());
await tick();
const emptyText = text(empty.el);
out.empty = { statusBlock: byClass(empty.el, 'sy-status').length, blocks: heads(empty.el), work: emptyText.includes('目前沒有未完成的事'), done: emptyText.includes('最近沒有做完的卡片，也沒有提交'), lead: text(byClass(empty.el, 'sy-lead-line')[0]), pill: text(byClass(empty.el, 'sy-state')[0]) };
const deployOnly = createDetail(sample({ progress: { ...sample().progress, state: 'deploy', todo: { open: [], openCount: 0, done: [], doneCount: 0 } } }), makeCtx());
await tick();
out.deployOnly = { pill: text(byClass(deployOnly.el, 'sy-state')[0]), items: byClass(deployOnly.el, 'sy-work-item').map((item) => item.dataset.kind) };
const archived = createDetail(sample({ archived: true, archivedAt: iso(3) }), makeCtx());
await tick();
await openTab(archived, 'locate');
out.archived = { pill: text(byClass(archived.el, 'sy-state')[0]), explains: text(archived.el).includes('已經不在中央 IAM 登記'), noAliasEdit: byClass(archived.el, 'sy-alias-add').length === 0 && text(archived.el).includes('已封存的系統不能修改稱呼') };
// 沒有資料來源的分頁：說清楚，不留空白
const bare = createDetail(sample({ plan: undefined, setup: undefined }), makeCtx());
await tick();
const noPlanText = text(bare.el);
await openTab(bare, 'setup');
const crm = createDetail(sample({ clientId: 'crm', setup: { commit: 'abc1234', readAt: iso(0), locations: [], stack: [] } }), makeCtx());
await tick();
await openTab(crm, 'setup');
const broken = createDetail(sample({ setup: { commit: null, readAt: iso(0), locations: [], stack: [], error: '讀不到 Git 紀錄（沒有掛進 .git）' } }), makeCtx());
await tick();
await openTab(broken, 'setup');
out.noData = { setupError: text(broken.el).includes('讀不到系統設置：讀不到 Git 紀錄（沒有掛進 .git）'), plan: noPlanText.includes('這個版本的系統板還沒有企劃書進度的資料'), setup: text(bare.el).includes('這個版本的系統板還沒有系統設置的資料'), noRepo: text(crm.el).includes('這個系統不在這個 repo（獨立專案），沒有可以讀取的設定檔'), tabLabels: tabButtons(bare).map(text) };
// 最早那版系統板寫進去的出現紀錄結尾有「（交接資料待補）」，顯示時去掉
out.staleEvent = text(eventItem({ id: 1, action: 'register', fieldKey: null, summary: '系統出現在中央 IAM 的清單，建立主卡（交接資料待補）', actorName: '系統（自動）', at: iso(1), before: null, after: null }));
const stale = createDetail(sample(), makeCtx({ sync: { lastError: '連不上' } }));
out.staleIam = text(stale.el).includes('最近一次更新失敗，可能已過期');


// ══ 規劃中的系統（系統板 V3）══
// 先有企劃書、再做系統：還沒登記中央 IAM 的系統先建成「規劃中」，總覽有自己的一欄、卡片有「規劃中」標示，詳細視窗的「定位」分頁可以對應到正式系統或刪除。
const { codeLabel } = await import('./systems-overview.js');
const { openPlannedDialog, plannedNameFromTitle } = await import('./planned-dialog.js');
const overlays = [];
const elementProto = Object.getPrototypeOf(globalThis.document.createElement('div'));
elementProto.focus = () => {};
elementProto.select = () => {};
// 假 DOM 的 textContent 只有讀；視窗的錯誤訊息要寫它：補上寫的那一半
const textDescriptor = Object.getOwnPropertyDescriptor(elementProto, 'textContent');
Object.defineProperty(elementProto, 'textContent', { get: textDescriptor.get, configurable: true, set(value) { this.childNodes.length = 0; this.append(String(value)); } });
globalThis.document.body = { append: (node) => { overlays.push(node); node.remove = () => { overlays.splice(overlays.indexOf(node), 1); }; } };
globalThis.document.querySelectorAll = () => overlays;
globalThis.document.removeEventListener = () => {};
globalThis.document.activeElement = null;
const baseFetch = globalThis.fetch;
let createFails = null;
globalThis.fetch = async (url, init = {}) => {
  if (String(url) === '/api/systems/planned') {
    const body = init.body ? JSON.parse(init.body) : null;
    calls.push({ method: init.method || 'GET', url: String(url), body });
    return createFails ? { ok: false, status: 409, json: async () => ({ detail: createFails }) } : { ok: true, status: 201, json: async () => ({ clientId: body.clientId || 'planned-1', name: body.name, planned: true }) };
  }
  return baseFetch(url, init);
};
const pbutton = (root, label) => buttons(root).find((node) => text(node) === label);

const plannedSystem = sys({ clientId: 'planned-ab12cd34', name: '額度監控', planned: true, codePlaceholder: true, plannedBy: 'boss', plannedAt: iso(0), progress: { state: 'clear', gitTracked: false } });
const withPlanned = [...list, plannedSystem];
const planCols = columnsFor(withPlanned, none, false, TODAY);
const plainCols = columnsFor(list, none, false, TODAY);
const plannedCard = boardView({ systems: withPlanned, sync: { lastOkAt: iso(0), lastError: '' }, sources: sources() }, ctx).flatMap((node) => byClass(node, 'card')).find((node) => node.dataset.system === 'planned-ab12cd34');
out.planned = {
  firstColumn: [planCols[0].key, planCols[0].title, planCols[0].systems.map((item) => item.clientId)],
  columnKeysWith: planCols.map((column) => column.key), columnKeysWithout: plainCols.map((column) => column.key),
  columnOf: [columnOf(plannedSystem), columnOf({ ...plannedSystem, archived: true }), columnOf(sys())],
  badges: [badgesFor(plannedSystem), badgesFor(sys())],
  codes: [codeLabel(plannedSystem), codeLabel({ ...plannedSystem, codePlaceholder: false, clientId: 'quota-tracker' }), codeLabel(sys({ clientId: 'x' }))],
  card: { text: text(plannedCard), badge: byClass(plannedCard, 'badge').map(text), aria: plannedCard.attrs.get('aria-label') },
};

// 建立視窗：名稱預設取卡片標題「｜」前面的部分
out.plannedName = ['TODO系統 | 管理部', 'RAG 系統｜管理部', '額度監控', '  ', '字'.repeat(40) + ' | 部'].map(plannedNameFromTitle);
const open = openPlannedDialog({ name: '額度監控', note: '這張卡片的標題要出現系統名稱' });
const dialog = overlays[0];
const fields = all(dialog).filter((node) => node.localName === 'input');
const errorLine = () => byClass(dialog, 'pl-error')[0];
const postsBefore = calls.filter((item) => item.url === '/api/systems/planned').length;
fields[0].value = '';
pbutton(dialog, '建立').listeners.get('click')[0]();
await tick();
out.plannedDialog = { opened: overlays.length === 1, defaultName: '額度監控', fieldCount: fields.length, emptyError: text(errorLine()), emptyErrorShown: !errorLine().hidden, noPostForEmpty: calls.filter((item) => item.url === '/api/systems/planned').length === postsBefore };
fields[0].value = '額度監控';
createFails = '已經有名稱相同的系統';
pbutton(dialog, '建立').listeners.get('click')[0]();
await tick();
await tick();
out.plannedDialog.refused = { error: text(errorLine()), stillOpen: overlays.length === 1, buttonEnabled: !pbutton(dialog, '建立').disabled };
createFails = null;
fields[1].value = 'quota-tracker';
pbutton(dialog, '建立').listeners.get('click')[0]();
const created = await open;
const plannedPosts = calls.filter((item) => item.url === '/api/systems/planned');
out.plannedDialog.created = { result: [created.clientId, created.name, created.planned], bodies: plannedPosts.map((item) => item.body), closed: overlays.length === 0 };
const second = openPlannedDialog({ name: '財務儀表' });
pbutton(overlays[0], '取消').listeners.get('click')[0]();
out.plannedDialog.cancelled = { result: await second, closed: overlays.length === 0 };

// 詳細視窗：規劃中的系統有標示與說明，「定位」分頁多一個區塊（對應到正式系統、刪除）；正式系統沒有
const plannedChanged = [];
const plannedCtx = makeCtx({ officialSystems: () => [{ clientId: 'meeting-system', name: 'AI 會議整理系統' }, { clientId: 'todo', name: '管理部 TODO' }], onPlannedChanged: (id) => plannedChanged.push(id) });
const pd = createDetail(sample({ clientId: 'quota-tracker', name: '額度監控', planned: true, codePlaceholder: false, plannedBy: 'boss', plannedAt: iso(1), mergedInto: '' }), plannedCtx);
const plainDetail = createDetail(sample(), makeCtx());
out.plannedDetail = {
  badge: byClass(pd.el, 'sy-badge').map(text).includes('規劃中'), note: byClass(pd.el, 'sy-planned-note').length === 1, noteText: text(byClass(pd.el, 'sy-planned-note')[0]).includes('這是規劃中的系統'),
  meta: text(byClass(pd.el, 'sy-meta')[0]).includes('規劃中的系統：由 管理部主管 在'),
  plainBadge: byClass(plainDetail.el, 'sy-badge').map(text).includes('規劃中'), plainNote: byClass(plainDetail.el, 'sy-planned-note').length,
};
await openTab(pd, 'locate');
await openTab(plainDetail, 'locate');
const locatePanel = panelOf(pd);
const select = all(locatePanel).find((node) => node.localName === 'select');
out.plannedDetail.locate = { heads: heads(locatePanel), plainHeads: heads(panelOf(plainDetail)), options: all(select).filter((node) => node.localName === 'option').map(text), codeNote: text(locatePanel).includes('預定代號：quota-tracker') };
const linkCallsBefore = calls.length;
pbutton(locatePanel, '對應到這個正式系統').listeners.get('click')[0]();
await tick();
out.plannedDetail.linkWithoutChoice = { requests: calls.length - linkCallsBefore, changed: plannedChanged.length };
select.value = 'meeting-system';
pbutton(locatePanel, '對應到這個正式系統').listeners.get('click')[0]();
await tick();
await tick();
out.plannedDetail.linked = { request: calls.filter((item) => item.url.endsWith('/link')).map((item) => [item.method, item.url, item.body]), changed: [...plannedChanged] };
pbutton(locatePanel, '刪除這個規劃中的系統').listeners.get('click')[0]();
await tick();
out.plannedDetail.confirm = { shown: overlays.length === 1, title: text(all(overlays[0]).find((node) => node.localName === 'h2')), buttons: buttons(overlays[0]).map(text) };
pbutton(overlays[0], '先不要').listeners.get('click')[0]();
await tick();
const deletesBefore = calls.filter((item) => item.method === 'DELETE').length;
pbutton(locatePanel, '刪除這個規劃中的系統').listeners.get('click')[0]();
await tick();
pbutton(overlays[0], '刪除').listeners.get('click')[0]();
await tick();
await tick();
out.plannedDetail.deleted = { requests: calls.filter((item) => item.method === 'DELETE').slice(deletesBefore).map((item) => item.url), keptWhenDeclined: deletesBefore === 0, changed: [...plannedChanged] };
// 沒指定預定代號：說明用「還沒指定」；已移除（封存）的規劃中系統只能查看，沒有對應與刪除
const noCode = createDetail(sample({ clientId: 'planned-aa', name: '財務儀表', planned: true, codePlaceholder: true, plannedBy: 'boss', plannedAt: iso(1) }), plannedCtx);
await openTab(noCode, 'locate');
const removed = createDetail(sample({ clientId: 'quota-old', name: '舊的', planned: true, archived: true, archivedAt: iso(1), mergedInto: 'todo', plannedBy: 'boss', plannedAt: iso(9) }), plannedCtx);
await openTab(removed, 'locate');
out.plannedDetail.edgeCases = { noCodeText: text(panelOf(noCode)).includes('預定代號：還沒指定'), metaCode: text(byClass(noCode.el, 'sy-meta')[0]).includes('尚未登記中央 IAM'), removedHeads: heads(panelOf(removed)), removedWarn: text(byClass(removed.el, 'sy-warn')[0]).includes('已經移除') && text(byClass(removed.el, 'sy-warn')[0]).includes('已對應到 todo') };
out.plannedEvents = ['planned_create', 'planned_convert', 'planned_link', 'planned_delete'].map((action) => text(eventItem({ id: 1, action, summary: '摘要', actorName: '王主管', at: iso(0), before: null, after: null })).slice(0, 8));


// ══ 打開得夠快：點開系統時先出現的外殼、背景補齊期間不閃出舊的警告 ══
// 完整資料（Git、卡片、企劃書、系統設置）要現讀一下，點了卻沒有畫面回應會讓人以為沒點到；先開版型一樣的視窗外殼，讀好再整個換掉。
const { loadingDetail } = await import('./systems-loading.js');
const shellCloses = [];
const shell = loadingDetail('AI 會議整理系統', { close: () => shellCloses.push('close') });
const shellModal = byClass(shell, 'sy-modal-loading')[0];
shell.listeners.get('mousedown')[0]({ target: shellModal, currentTarget: shell }); // 點在視窗裡面：不關
const insideCloses = shellCloses.length;
shell.listeners.get('mousedown')[0]({ target: shell, currentTarget: shell }); // 點在視窗外的底色：關
const outsideCloses = shellCloses.length;
const closeButton = buttons(shell).find((node) => node.attrs.get('aria-label') === '關閉');
closeButton.listeners.get('click')[0]();
const unnamed = loadingDetail('', { close: () => {} });
out.loadingShell = {
  backdropClass: shell.className, modalClass: shellModal.className, role: shellModal.attrs.get('role'), busy: shellModal.attrs.get('aria-busy'), label: shellModal.attrs.get('aria-label'),
  name: text(byClass(shell, 'sy-sk-name')[0]), note: text(byClass(shell, 'sy-sk-note')[0]), bars: byClass(shell, 'sy-sk-bar').length,
  hasTwoColumns: byClass(shell, 'modal-main').length === 1 && byClass(shell, 'modal-side').length === 1,
  closes: { inside: insideCloses, outside: outsideCloses, button: shellCloses.length },
  unnamedLabel: byClass(unnamed, 'sy-modal-loading')[0].attrs.get('aria-label'), unnamedTitle: text(byClass(unnamed, 'sy-sk-name')[0]),
};
// 頁面剛打開、背景正在向中央 IAM 補齊時，先不顯示上一次的失敗（補齊完成後是最新的狀態）；補齊完或沒有在補齊時照常顯示
const failedSync = { sync: { lastError: '暫時無法連線到中央 IAM', lastOkAt: iso(1) }, sources: { git: { available: true }, handoff: { available: true } }, systems: [] };
out.refreshingToolbar = {
  whileRefreshing: toolbarView(failedSync, { refreshing: true }).length,
  afterwards: toolbarView(failedSync, { refreshing: false }).length,
  noFlag: toolbarView(failedSync, {}).length,
};


// ══ 頂端列：系統板的入口 ══
// 系統板是看板頁與系統板頁下方懸浮分頁列的固定頁籤，這兩頁的頂端列不重複放；歷史、月報、知識庫三頁沒有懸浮分頁列，頂端列還是要有入口。
const adminPage = await import('./admin-page.js');
const { state: topbarState } = await import('./store.js');
globalThis.document.documentElement = { getAttribute: () => 'light', setAttribute: () => {} };
topbarState.me = { username: 'boss', name: '王主管', canEdit: true };
// 每一頁用全新的節點量（假 DOM 重畫時不會清掉舊內容）
const topbarLinks = (activePage) => {
  const node = globalThis.document.createElement('header');
  globalThis.document.querySelector = (selector) => (selector === '#topbar' ? node : null);
  adminPage.mountTopbar('頁面', activePage);
  return all(node).filter((item) => item.localName === 'a').map((item) => ({ text: text(item), href: item.attrs.get('href'), current: item.className.includes('current') }));
};
out.topbar = Object.fromEntries(['history', 'reports', 'learning', 'systems'].map((page) => [page, topbarLinks(page)]));

console.log(JSON.stringify(out));
