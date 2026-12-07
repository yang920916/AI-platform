// 企劃書進度（V2）的畫面行為：系統板「依卡片」的企劃書進度（每份簡稱一塊、各版本、完成的舊版本收合、下一件、來源標示、不一致的提醒）、
// 總覽卡片上的企劃書進度行、卡片視窗的「企劃書代辦事項」區塊（讀取結果與原因）與「由系統依企劃書新增」的標示。
// 跑的是真正的 systems-plan.js、systems-overview.js、systems-detail.js、card-plan.js、card-checklists.js（只有 DOM 與 fetch 是最小的替身）。
import { all } from './report_dom_shim.mjs';

const calls = [];
globalThis.fetch = async (url, init = {}) => {
  calls.push({ method: init.method || 'GET', url: String(url), body: init.body ? JSON.parse(init.body) : null });
  const reply = (status, json) => ({ ok: status < 400, status, json: async () => json });
  if (String(url).includes('/plan-sync')) return reply(200, { id: 5, checklists: [], planSync: { sources: [], eligible: true }, attachments: [], comments: [], activities: [] });
  return reply(200, {});
};
globalThis.document.getElementById = () => ({ append: (el) => { el.remove = () => {}; } });
globalThis.location = { pathname: '/systems', search: '' };

const { planBlock, planSummary, hasPlan, isCollapsedVersion } = await import('./systems-plan.js');
const { boardView, matches, plansOf, nextText, PLAN_PREVIEW } = await import('./systems-overview.js');
const { createDetail } = await import('./systems-detail.js');
const { planSection, outcomeText } = await import('./card-plan.js');
const { checklistsSection } = await import('./card-checklists.js');
const { feedSection } = await import('./card-feed.js');
const { ui } = await import('./card-context.js');
const { state } = await import('./store.js');

const text = (node) => node.textContent;
const byClass = (root, name) => all(root).filter((node) => node.className.split(/\s+/).includes(name));
const buttons = (root) => all(root).filter((node) => node.localName === 'button');
const links = (root) => all(root).filter((node) => node.localName === 'a').map((node) => node.attrs.get('href'));
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
const out = {};

// ── 資料（跟 plan_progress.py 回傳的形狀一樣） ──
const stage = (key, name, status, done, total, over = {}) => ({
  key, v: Number(key.slice(1, key.indexOf('-'))), s: Number(key.slice(key.indexOf('-S') + 2)), name, status, done, total, empty: false, cancelledItems: 0, next: null, cardId: 7, boardId: 1, checklistId: 70, ...over,
});
const make = (over = {}) => ({
  short: '系統板', source: 'card', cards: [{ id: 7, boardId: 1, title: 'TODO系統 | 管理部' }],
  versions: [
    { v: 1, complete: true, done: 4, total: 4, stages: [stage('V1-S1', '各系統進度總覽', 'done', 2, 2), stage('V1-S2', '唯讀版本對帳', 'done', 2, 2)] },
    { v: 2, complete: false, done: 2, total: 6, stages: [
      stage('V2-S1', '編號規範', 'done', 1, 1),
      stage('V2-S2', '依卡片代辦事項算進度', 'doing', 1, 3, { next: { label: 'V2-S2-02', text: '企劃書進度改以卡片為準' } }),
      stage('V2-S3', '上傳自動新增', 'todo', 0, 2, { next: { label: 'V2-S3-01', text: '自動新增代辦事項' } }),
      stage('V2-S4', '舊的回填', 'cancelled', 0, 0, { cancelledItems: 4 }),
    ] },
  ],
  done: 6, total: 10, percent: 60, stages: { done: 3, doing: 1, todo: 1, cancelled: 1 }, next: { label: 'V2-S2-02', text: '企劃書進度改以卡片為準', stage: 'V2-S2' },
  notices: [{ kind: 'status', stage: 'V1-S2', text: 'V1-S2：文件寫「已完成」，卡片還有 1 項沒勾' }, { kind: 'card_only', stage: 'V9-S1', text: '卡片有 V9-S1 多出來的，文件裡沒有（文件刪掉或改名了？）' }],
  document: { title: '系統控管板企劃書', path: 'attachment:3', version: 'V2', updated: '2026-11-17', source: { kind: 'attachment', cardId: 7, boardId: 1, label: '開發版卡片的附件', at: '2026-11-17T01:00:00Z' } },
  ...over,
});
const plan = make();

// ── 一份依卡片的企劃書 ──
let node = planBlock({ documents: [], skipped: [], warnings: [], cardPlans: [plan], unlabelled: [] });
const group = byClass(node, 'sy-cardplan')[0];
const versions = byClass(group, 'sy-ver');
const { chipEl, groupLabelOf } = await import('./plan-chip.js');
const checklistChip = chipEl(groupLabelOf('【系統板】V2-S1 編號規範'));
const docOnly = planBlock({ documents: [{ path: 'sample.md', title: '系統板企劃書', version: 'V2', shortname: '系統板', phases: [] }] });
const badge = (chip) => [text(chip), chip.dataset.hue];
out.versionChips = {
  card: badge(checklistChip),
  versions: versions.map((version) => badge(byClass(version, 'plan-chip')[0])),
  document: badge(byClass(docOnly, 'plan-chip')[0]),
};
out.cardPlan = {
  hasGroup: Boolean(group), plan: group.dataset.plan, percent: text(byClass(group, 'sy-plan-pct')[0]), title: text(byClass(group, 'sy-plan-title')[0]), line: text(byClass(group, 'sy-plan-line')[0]),
  source: text(byClass(node, 'sy-block-source')[0]), chip: byClass(group, 'sy-src').map((item) => [item.className, text(item)]),
  segs: byClass(group, 'seg').map((item) => item.className), segTitles: byClass(group, 'seg').map((item) => item.attrs.get('title')).slice(0, 2),
  next: text(byClass(group, 'sy-next')[0]), nextTag: text(byClass(group, 'sy-next')[0].childNodes[0]),
  docSource: text(byClass(group, 'sy-doc-source')[0]), docSourceLinks: links(byClass(group, 'sy-doc-source')[0]),
  versions: versions.map((item) => [item.dataset.version, item.dataset.collapsed, item.attrs.has('open'), text(byClass(item, 'sy-ver-stats')[0]), byClass(item, 'sy-ver-done').length]),
  rows: byClass(group, 'sy-phase').map((item) => [item.dataset.stage, item.dataset.phase, text(byClass(item, 'sy-phase-body')[0]), text(byClass(item, 'sy-phase-state')[0])]),
  rowLink: links(byClass(group, 'sy-phase')[0])[0],
  notices: byClass(group, 'sy-notices').map(text), noticeKinds: all(group).filter((item) => item.localName === 'li' && item.dataset && item.dataset.kind).map((item) => item.dataset.kind),
  noDocs: byClass(node, 'sy-doc').length,
};
out.collapse = {
  rule: [isCollapsedVersion({ complete: true, v: 1 }, 2), isCollapsedVersion({ complete: true, v: 2 }, 2), isCollapsedVersion({ complete: false, v: 1 }, 2), isCollapsedVersion({ v: 1 }, 2)],
  allDoneLatest: byClass(planBlock({ documents: [], cardPlans: [make({ versions: [make().versions[0]] })] }), 'sy-ver').map((item) => [item.dataset.collapsed, item.attrs.has('open')]),
};
// 使用者自己展開了收合的舊版本：重畫之後維持
const oldVersion = byClass(group, 'sy-ver')[0];
oldVersion.open = true;
oldVersion.listeners.get('toggle')[0]({ currentTarget: oldVersion });
const again = planBlock({ documents: [], cardPlans: [make()], unlabelled: [] });
out.keepsChoice = byClass(again, 'sy-ver').map((item) => item.attrs.has('open'));
const reCollapsed = byClass(again, 'sy-ver')[0];
reCollapsed.open = false;
reCollapsed.listeners.get('toggle')[0]({ currentTarget: reCollapsed });
out.backToDefault = byClass(planBlock({ documents: [], cardPlans: [make()], unlabelled: [] }), 'sy-ver').map((item) => item.attrs.has('open'));

// 摘要（分頁旁的小數字）：以卡片為準
out.summary = {
  cards: planSummary({ documents: [], cardPlans: [plan] }), docsOnly: planSummary({ documents: [{ phases: [{ status: 'done', marked: true }, { status: 'todo', marked: true }] }] }),
  empty: planSummary({ documents: [], cardPlans: [make({ versions: [{ v: 1, complete: false, done: 0, total: 0, stages: [stage('V1-S1', '空的', 'todo', 0, 0, { empty: true })] }] })] }).percent,
  has: [hasPlan(undefined), hasPlan({ documents: [] }), hasPlan({ documents: [], cardPlans: [] }), hasPlan({ documents: [{}] }), hasPlan({ documents: [], cardPlans: [plan] })],
};

// 兩份企劃書（簡稱不同）各一塊；文件另列「依文件標示」；沒有簡稱的清單提醒
const second = make({ short: '個人版', percent: null, total: 0, done: 0, next: null, document: null, notices: [], stages: { done: 0, doing: 0, todo: 1, cancelled: 0 },
  versions: [{ v: 1, complete: false, done: 0, total: 0, stages: [stage('V1-S1', '負責人欄位', 'todo', 0, 0, { empty: true })] }] });
node = planBlock({
  documents: [{ path: 'old.md', title: '舊企劃書', version: '', updated: null, older: 0, source: { kind: 'repo', label: 'old.md', at: '2026-11-01' }, phases: [{ title: '第一階段', status: 'done', note: '已完成' }],
    shortname: '舊', cardHint: '這份企劃書有簡稱「舊」與 V#-S# 編號，但卡片上還沒有對應的代辦事項（上傳到系統的卡片後，系統會自動新增）。', numberProblems: ['V1-S2 底下沒有小事項（V#-S#-##）'] }],
  skipped: [{ name: '掃描.pdf', reason: '沒有文字層', cardId: 7, boardId: 1, cardTitle: 'TODO系統 | 管理部' }], warnings: [],
  cardPlans: [plan, second], unlabelled: [{ title: 'V1-S1 沒有簡稱', cardId: 7, boardId: 1, cardTitle: 'TODO系統 | 管理部' }],
});
out.mixed = {
  groups: byClass(node, 'sy-cardplan').map((item) => [item.dataset.plan, text(byClass(item, 'sy-plan-pct')[0])]),
  source: text(byClass(node, 'sy-block-source')[0]), docChips: byClass(byClass(node, 'sy-doc')[0], 'sy-src').map((item) => [item.className, text(item)]),
  hint: text(byClass(node, 'sy-note')[0]), problems: byClass(byClass(node, 'sy-doc')[0], 'sy-notices').map(text),
  unlabelled: byClass(node, 'sy-note').map(text).filter((line) => line.includes('沒有【簡稱】')), skipped: byClass(node, 'sy-skip').map(text),
  noNext: text(byClass(byClass(node, 'sy-cardplan')[1], 'sy-next')[0]), emptyStageCount: text(byClass(byClass(node, 'sy-cardplan')[1], 'sy-phase-body')[0]),
  secondPct: text(byClass(byClass(node, 'sy-cardplan')[1], 'sy-plan-pct')[0]),
};
out.docOnly = { source: text(byClass(planBlock({ documents: [{ path: 'x.md', title: 'X', version: '', updated: null, older: 0, source: { kind: 'repo', label: 'x.md', at: null }, phases: [{ title: 'p', status: 'done', note: '已完成' }] }] }), 'sy-block-source')[0]),
  chip: byClass(planBlock({ documents: [{ path: 'x.md', title: 'X', version: '', updated: null, older: 0, source: { kind: 'repo', label: 'x.md', at: null }, phases: [{ title: 'p', status: 'done', note: '已完成' }] }] }), 'sy-src').map(text) };
out.errorWithCards = text(planBlock({ documents: [], cardPlans: [plan], error: '讀不到 Git', warnings: ['repo 裡的企劃書讀不到：讀不到 Git'] })).includes('讀不到企劃書：') === false;
out.emptyHint = text(planBlock({ documents: [], cardPlans: [], unlabelled: [] }));

// 文字一律是純文字
const evil = planBlock({ documents: [], cardPlans: [make({ short: '<b>簡</b>', versions: [{ v: 1, complete: false, done: 0, total: 1, stages: [stage('V1-S1', '<img src=x onerror=alert(1)>', 'todo', 0, 1)] }], notices: [{ kind: 'status', stage: 'V1-S1', text: '<script>alert(2)</script>' }] })] });
const evilHtml = evil.outerHTML;
out.evil = { raw: evilHtml.includes('<script>') || evilHtml.includes('<img') || evilHtml.includes('<b>簡'), escaped: evilHtml.includes('&lt;img src=x onerror=alert(1)&gt;') && evilHtml.includes('&lt;script&gt;alert(2)&lt;/script&gt;') };

// ── 總覽卡片：每份企劃書一行（簡稱、完成比例、下一件） ──
const progress = (over = {}) => ({ state: 'clear', lastUpdate: null, remaining: [], openCount: 0, doneCount: 0, commits14: 0, commits30: 0, pendingDeploy: 0, hasStatus: false, gitTracked: true, members: [], plans: [], ...over });
const sys = (over = {}) => ({ clientId: 'a', name: 'A', registeredName: '', tags: [], maintenance: false, archived: false, ...over, progress: progress(over.progress) });
const brief = (short, done, total, next) => ({ short, done, total, percent: total ? Math.round((done / total) * 100) : null, next });
const systems = [
  sys({ clientId: 'one', name: 'One', progress: { plans: [brief('系統板', 6, 10, { label: 'V2-S2-02', text: '企劃書進度改以卡片為準', stage: 'V2-S2' })] } }),
  sys({ clientId: 'many', name: 'Many', progress: { plans: [brief('甲', 1, 2, { label: 'V1-S1-02', text: '乙', stage: 'V1-S1' }), brief('乙', 2, 2, null), brief('丙', 0, 0, null)] } }),
  sys({ clientId: 'old', name: 'Old', archived: true, progress: { plans: [brief('封存', 1, 2, null)] } }),
  sys({ clientId: 'none', name: 'None' }),
];
const columns = boardView({ systems, sync: { lastOkAt: null, lastError: '' } }, { filters: { maintenance: false, cards: false, q: '' }, showArchived: true, today: '2026-11-17', openSystem: () => {} });
const cards = columns.flatMap((column) => byClass(column, 'card'));
const cardOf = (id) => cards.find((item) => item.dataset.system === id);
out.overview = {
  one: byClass(cardOf('one'), 'sy-planrow').map(text), oneNext: text(byClass(cardOf('one'), 'sy-planrow-next')[0]),
  manyRows: byClass(cardOf('many'), 'sy-planrow').map((item) => [item.dataset.plan, text(byClass(item, 'sy-planrow-pct')[0]), text(byClass(item, 'sy-planrow-next')[0])]),
  manyMore: byClass(cardOf('many'), 'sy-remain-more').map(text), archived: byClass(cardOf('old'), 'sy-plans').length, none: byClass(cardOf('none'), 'sy-plans').length,
  preview: PLAN_PREVIEW, helpers: [plansOf(systems[2]).length, nextText(brief('x', 1, 1, null)), nextText(brief('x', 0, 0, null)), nextText(brief('x', 0, 1, { label: '', text: '臨時補的事', stage: 'V1-S1' }))],
  tag: text(byClass(cardOf('one'), 'sy-tag')[0]),
  search: [matches(systems[0], { maintenance: false, cards: false, q: '系統板' }), matches(systems[0], { maintenance: false, cards: false, q: '企劃書進度改以卡片' }), matches(systems[0], { maintenance: false, cards: false, q: '不存在' })],
};

// ── 詳細視窗：分頁旁的小數字是以卡片為準的完成比例 ──
const sample = (planOver) => ({
  clientId: 'todo', name: '管理部 TODO', registeredName: '', tags: [], maintenance: false, archived: false, archivedAt: null, firstSeenAt: '2026-11-01T00:00:00Z', iamSeenAt: '2026-11-17T00:00:00Z',
  progress: { aliases: { defaults: [], custom: [], effective: [] }, state: 'open', lastUpdate: null, status: [], todo: { open: [], openCount: 0, done: [], doneCount: 0 }, git: { tracked: false, available: false, directory: null, commits: [], recent14: 0, recent30: 0, windowFull: false }, handoff: { section: null, available: false, items: [], pendingCount: 0 } },
  plan: planOver, setup: undefined, sources: { git: { available: true, head: { short: 'abc', date: '2026-11-17T00:00:00Z' }, error: '' }, handoff: { available: true, commit: 'abc', error: '' } }, people: {}, avatars: {},
});
const detail = createDetail(sample({ documents: [], skipped: [], warnings: [], cardPlans: [plan], unlabelled: [] }), { sync: { lastError: '' }, today: '2026-11-17', close: () => {}, onChanged: () => {} });
await tick();
out.detail = { tab: text(all(detail.el).find((item) => item.localName === 'button' && item.dataset && item.dataset.tab === 'progress')), blocks: byClass(detail.el, 'sy-block').map((item) => text(byClass(item, 'sy-block-head')[0].childNodes[0])), cardPlans: byClass(detail.el, 'sy-cardplan').length };

// ── 卡片視窗：企劃書代辦事項 ──
state.me = { canEdit: true };
state.card = { id: 5 };
const src = (over) => ({ key: 'attachment:1', label: '附件 系統控管板企劃書.md', outcome: 'added', reason: '', shortname: '系統板', systems: [{ clientId: 'todo', name: '管理部 TODO' }], stageCount: 2, itemCount: 4, addedStages: ['【系統板】V1-S1 各系統進度總覽', '【系統板】V1-S2 唯讀版本對帳'], addedItems: 4, notices: [], runByName: '管理部主管', runAt: '2026-11-17T08:00:00Z', ...over });
const sections = (sync, canEdit = true) => { state.me = { canEdit }; return planSection({ id: 5, planSync: sync }); };
const sourcesText = (section) => byClass(section, 'plan-source').map((item) => [item.dataset.outcome, item.className, text(byClass(item, 'plan-mark')[0]), text(byClass(item, 'plan-line')[0])]);
const full = sections({ eligible: true, sources: [
  src(),
  src({ key: 'attachment:2', label: '附件 v2.md', outcome: 'unchanged', addedStages: [], addedItems: 0, notices: [{ kind: 'card_only', text: '卡片有 V1-S2 唯讀版本對帳，文件裡沒有，卡片沒有改動' }, { kind: 'doc_problem', text: 'V1-S9-01 放在 V1-S2 底下，編號對不上階段，沒有計入' }] }),
  src({ key: 'attachment:3', label: '附件 舊版企劃書.doc', outcome: 'unreadable', reason: '讀不了這份附件：舊版 Office 格式（.doc）讀不了。沒有建立代辦事項；換成文字版再上傳。', shortname: '', systems: [] }),
  src({ key: 'attachment:4', label: '附件 週會.md', outcome: 'no_system', reason: '這張卡片的標題或標籤對不到任何系統的稱呼，所以沒有建立代辦事項。', addedStages: [], addedItems: 0 }),
  src({ key: 'description', label: '卡片說明', outcome: 'added', addedStages: [], addedItems: 2 }),
] });
out.cardPlanSection = {
  sources: sourcesText(full), head: text(byClass(full, 'section-head')[0]), buttons: buttons(full).map(text), added: byClass(full, 'plan-added').map(text),
  sub: byClass(full, 'plan-sub').map(text), notes: byClass(full, 'plan-notes').map((item) => [item.dataset.kind, text(item)]), who: byClass(full, 'plan-when').map(text).slice(0, 1),
  hint: byClass(full, 'plan-hint').map(text),
};
const never = sections({ eligible: true, sources: [] });
out.neverRead = { hint: text(never), button: buttons(never).map(text) };
out.hidden = [sections(undefined), sections(null), sections({ eligible: false, sources: [] }), planSection({ id: 5 })].map((item) => item === null);
out.viewer = { buttons: buttons(sections({ eligible: true, sources: [src()] }, false)).length };
out.outcomeText = [outcomeText(src()), outcomeText(src({ addedStages: [], addedItems: 3 })), outcomeText(src({ outcome: 'unchanged' })), outcomeText(src({ outcome: 'unnumbered', reason: '沒有簡稱' })), outcomeText(src({ outcome: 'error', reason: '' }))];
state.me = { canEdit: true };
buttons(full)[0].dispatch('click');
await tick();
await tick();
out.reread = calls.filter((item) => item.url.includes('/plan-sync')).map((item) => [item.method, item.url]);

// ── 待辦清單上「由系統依企劃書新增」的標示 ──
const auto = (at, source = '附件 系統控管板企劃書.md') => ({ at, by: '管理部主管', source });
const checklistNodes = checklistsSection({ id: 5, checklists: [
  { id: 1, title: '【系統板】V1-S1 自動建的', auto: auto('2026-11-17T08:00:00Z'), items: [
    { id: 11, text: 'V1-S1-01 一', done: false, auto: auto('2026-11-17T08:00:00Z') }, { id: 12, text: 'V1-S1-02 升版後補的', done: false, auto: auto('2026-11-18T09:00:00Z', '附件 v2.md') }, { id: 13, text: '手動加的', done: true }] },
  { id: 2, title: '手動建的清單', items: [{ id: 21, text: '買牛奶', done: false }] },
  { id: 3, title: '手動清單裡補了系統新增的項目', items: [{ id: 31, text: 'V2-S1-01 新事項', done: false, auto: auto('2026-11-18T09:00:00Z', '附件 v2.md') }] },
] });
// 帶【簡稱】的清單會收在組裡（依簡稱分組）：這裡要看的是每一份清單本身，所以把組拆開，順序不變。
const checklists = checklistNodes.flatMap((node) => (node.className.includes('checklist-group') ? byClass(node, 'section').filter((item) => item.className.split(/\s+/).includes('checklist')) : [node]));
const sectionOf = (index) => checklists[index];
out.marks = {
  badges: checklists.map((item) => byClass(item, 'auto-badge').map(text)), badgeTitle: byClass(sectionOf(0), 'auto-badge')[0].attrs.get('title'),
  dots: checklists.map((item) => byClass(item, 'auto-dot').map((dot) => [text(dot), dot.attrs.get('title')])),
};

// ── 「企劃書代辦事項」放在右邊「留言與活動」的詳細情況裡：按「顯示詳情」才出現 ──
state.me = { canEdit: false };
const feedOf = (card, details) => { ui.showDetails = details; return feedSection(card); };
const planCard = { id: 5, comments: [], activities: [], planSync: { eligible: true, sources: [src()] } };
const plainCard = { id: 5, comments: [], activities: [] };
const feedHidden = feedOf(planCard, false);
const feedShown = feedOf(planCard, true);
out.feedDetails = {
  hiddenHasPlan: byClass(feedHidden, 'plan-sync').length, shownHasPlan: byClass(feedShown, 'plan-sync').length,
  shownTitle: byClass(feedShown, 'plan-sync')[0] ? text(byClass(byClass(feedShown, 'plan-sync')[0], 'section-head')[0]) : null,
  hiddenEmpty: text(byClass(feedHidden, 'empty-feed')[0]), plainEmpty: text(byClass(feedOf(plainCard, false), 'empty-feed')[0]),
  plainShownHasPlan: byClass(feedOf(plainCard, true), 'plan-sync').length,
};
ui.showDetails = false;

// ── 對不到系統（還沒開發、還沒登記中央 IAM 的系統）：只有管理部看得到「建成規劃中的系統」，名稱預設取卡片標題「｜」前面的部分，建好就重新讀取企劃書 ──
const overlays = [];
const elementProto = Object.getPrototypeOf(globalThis.document.createElement('div'));
elementProto.focus = () => {};
elementProto.select = () => {};
globalThis.document.body = { append: (node) => { overlays.push(node); node.remove = () => { overlays.splice(overlays.indexOf(node), 1); }; } };
globalThis.document.querySelectorAll = () => overlays;
globalThis.document.removeEventListener = () => {};
globalThis.document.activeElement = null;
const noSystem = { eligible: true, sources: [src({ key: 'attachment:4', label: '附件 額度監控企劃書.md', outcome: 'no_system', reason: '這張卡片的標題或標籤對不到任何系統的稱呼', addedStages: [], addedItems: 0, systems: [] })] };
state.me = { canEdit: true };
const noSection = planSection({ id: 5, title: '額度監控子系統 | 管理部', planSync: noSystem });
state.me = { canEdit: false };
const viewerSection = planSection({ id: 5, title: '額度監控子系統 | 管理部', planSync: noSystem });
state.me = { canEdit: true };
out.noSystem = {
  buttons: buttons(noSection).map(text), viewerButtons: buttons(viewerSection).map(text),
  readableSourceButtons: buttons(sections({ eligible: true, sources: [src()] })).map(text),
};
const postsBefore = calls.length;
buttons(noSection).find((node) => text(node) === '建成規劃中的系統').dispatch('click');
await tick();
const dialog = overlays[0];
out.noSystem.dialog = { opened: overlays.length === 1, name: all(dialog).find((node) => node.localName === 'input').value, note: text(byClass(dialog, 'pl-note')[0]) };
buttons(dialog).find((node) => text(node) === '建立').dispatch('click');
for (let i = 0; i < 6; i += 1) await tick();
out.noSystem.after = { requests: calls.slice(postsBefore).map((item) => [item.method, item.url, item.body && item.body.name]), closed: overlays.length === 0 };

console.log(JSON.stringify(out));
