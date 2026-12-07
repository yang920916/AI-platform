// 「目前進度」的企劃書進度。兩種來源，每一塊都標示是哪一種：
//   依卡片（V2，優先）：系統的卡片上「【簡稱】V#-S# 階段名稱」代辦事項（待辦清單）的勾選——依簡稱分成各份企劃書，每份顯示各階段的狀態與完成數、
//     整份完成比例（已勾小事項 ÷ 全部小事項）、下一件；所有版本依 V 排列，全部完成的舊版本收合、沒做完的保持展開。階段完成＝小事項全勾。
//     文件（簡稱相同的）只拿來對照：不一致只提醒，系統不改任何一邊。
//   依文件標示（V1 的做法，沒有對應代辦事項的企劃書才用）：每份企劃書「分期／階段」那一節，每一期的狀態用文件裡標題括號寫的字讀出來，不推測。
//     百分比＝各階段的完成程度加總 ÷ 全部階段：標示「已實作／已完成」的算 1、有待辦清單的算勾選比例、其餘算 0；
//     沒寫狀態的階段列為「未標示」，不算完成；整份都沒有作者標的狀態就不給百分比（寧可說算不出來，也不顯示 0%）。
// 這是專案進度，不是品質或時程的判斷，也不拿來評估個人。
import { h } from './dom.js';
import { chipEl, versionLabel } from './plan-chip.js';
import { day } from './systems-format.js';
import { block, note } from './systems-ui.js';

export const PHASE = {
  done: { label: '已完成', mark: '✓' },
  doing: { label: '進行中', mark: '◐' },
  todo: { label: '未開始', mark: '○' },
  unmarked: { label: '未標示', mark: '？' },
  cancelled: { label: '已取消', mark: '—' },
};

const phasesOf = (documents) => documents.flatMap((doc) => doc.phases);

// 作者自己標了狀態的階段：不是「未標示」，也不是程式替「視需要」的列補上的未開始（marked 是 false）。
const isMarked = (phase) => phase.status !== 'unmarked' && phase.marked !== false;

// 一個階段完成了多少：完成＝1；有待辦清單的＝勾選的比例；其餘（進行中沒清單、未開始、未標示）＝0。
export const weightOf = (phase) => (phase.status === 'done' ? 1 : phase.tasks && phase.tasks.total ? phase.tasks.done / phase.tasks.total : 0);

// 卡片上的企劃書（cardPlans）的階段，不含已取消的。
const cardStages = (plan) => (plan.cardPlans || []).flatMap((item) => item.versions.flatMap((version) => version.stages)).filter((stage) => stage.status !== 'cancelled');

export function planSummary(plan) {
  if ((plan.cardPlans || []).length) {
    // 以卡片為準：階段數依階段狀態、百分比＝已勾小事項 ÷ 全部小事項（所有企劃書合在一起）。
    const stages = cardStages(plan);
    const count = (status) => stages.filter((stage) => stage.status === status).length;
    const done = stages.reduce((acc, stage) => acc + stage.done, 0);
    const total = stages.reduce((acc, stage) => acc + stage.total, 0);
    return { total: stages.length, done: count('done'), doing: count('doing'), todo: count('todo'), unmarked: 0, percent: total ? Math.round((done / total) * 100) : null, fromCards: true };
  }
  const phases = phasesOf(plan.documents || []);
  const count = (status) => phases.filter((phase) => phase.status === status).length;
  const total = phases.length;
  const sum = phases.reduce((acc, phase) => acc + weightOf(phase), 0);
  return { total, done: count('done'), doing: count('doing'), todo: count('todo'), unmarked: count('unmarked'), percent: phases.some(isMarked) ? Math.round((sum / total) * 100) : null };
}

// 有沒有任何企劃書資料（卡片上的或文件）。
export const hasPlan = (plan) => Boolean(plan && ((plan.documents || []).length || (plan.cardPlans || []).length));

// 一排小方塊，一個階段一格：完成綠、進行中橘、未開始空心、未標示斜線。
export function segments(phases) {
  const done = phases.filter((phase) => phase.status === 'done').length;
  return h('div', { class: 'sy-segs', role: 'img', 'aria-label': `${done}／${phases.length} 階段完成` },
    phases.map((phase) => h('i', { class: `seg ${phase.status}`, title: `${phase.title}：${(PHASE[phase.status] || PHASE.unmarked).label}` })));
}

const noteOf = (phase) => [phase.note, phase.tasks && phase.tasks.total ? `清單 ${phase.tasks.done}／${phase.tasks.total} 項` : ''].filter(Boolean).join(' · ');

// 這份企劃書是從哪裡讀來的：開發版卡片（連到那張卡片）、卡片的附件，或 repo 裡的檔案；同標題有較舊的版本沒有計入也說出來。
function sourceLine(doc) {
  const source = doc.source || { kind: 'repo', label: doc.path };
  const text = source.kind === 'repo' ? `repo：${source.label}` : source.label;
  const target = source.cardId ? h('a', { href: `/?board=${source.boardId}&card=${source.cardId}` }, text) : text;
  return h('div', { class: 'sy-doc-source' }, '來源：', target,
    source.truncated ? '（文件太長，只讀了前面的部分）' : '', doc.older ? `；另有 ${doc.older} 份較舊的同名版本沒有計入` : '');
}

function phaseRow(phase) {
  const state = PHASE[phase.status] || PHASE.unmarked;
  return h('li', { class: `sy-phase ${PHASE[phase.status] ? phase.status : 'unmarked'}`, dataset: { phase: phase.status } },
    h('span', { class: 'sy-phase-mark', 'aria-hidden': 'true' }, state.mark),
    h('div', { class: 'sy-phase-body' }, h('b', null, phase.title), noteOf(phase) ? h('span', { class: 'sy-phase-note' }, noteOf(phase)) : null),
    h('span', { class: 'sy-phase-state' }, state.label));
}

// 來源標籤：「依卡片」「依文件標示」，一眼看出這個進度是怎麼來的。
const sourceChip = (kind) => h('span', { class: `sy-src ${kind === 'card' ? 'by-card' : 'by-doc'}`, title: kind === 'card' ? '依開發版卡片上代辦事項的勾選' : '依文件階段標題括號寫的標示（卡片上還沒有對應的代辦事項）' }, kind === 'card' ? '依卡片' : '依文件標示');

function docGroup(doc) {
  const done = doc.phases.filter((phase) => phase.status === 'done').length;
  const version = /^V(\d+)$/i.exec(doc.version);
  const chip = doc.shortname && version ? chipEl(versionLabel(Number(version[1]), doc.shortname)) : null;
  const meta = [chip ? null : doc.version, doc.updated ? `更新 ${day(doc.updated)}` : null].filter(Boolean).join(' · ');
  return h('section', { class: 'sy-doc', dataset: { doc: doc.path } },
    h('div', { class: 'sy-doc-head' }, h('b', null, doc.title), chip, meta ? h('span', null, meta) : null, sourceChip('doc'), h('span', { class: 'sy-doc-count' }, `${done}／${doc.phases.length}`)),
    sourceLine(doc),
    doc.cardHint ? note(doc.cardHint) : null,
    (doc.numberProblems || []).length ? h('div', { class: 'sy-notices' }, h('ul', null, doc.numberProblems.map((text) => h('li', { dataset: { kind: 'doc_problem' } }, text)))) : null,
    doc.phases.length ? h('ul', { class: 'sy-phases' }, doc.phases.map(phaseRow))
      : note('這份企劃書裡找不到「分期」或「階段」那一節（標題要有「分期、開發階段、實施階段」，階段用「第一階段」「第二期」「Phase 1」開頭）。'));
}

// ── 依卡片：每份企劃書（簡稱）一塊 ──
// 全部完成、而且前面（V 比較小）的版本收合；沒做完的、最新的版本保持展開。使用者自己展開或收合過的，重畫之後維持。
export const isCollapsedVersion = (version, newest) => Boolean(version.complete) && version.v < newest;
const opened = new Map(); // `${簡稱}|${V}` → 使用者自己的選擇（true＝展開）；跟預設一樣就不記

const countText = (stage) => (stage.status === 'cancelled' ? '不計入' : stage.total ? `${stage.done}／${stage.total} 項` : '沒有小事項');
const itemText = (item) => [item.label, item.text].filter(Boolean).join(' ');

function stageRow(stage) {
  const state = PHASE[stage.status] || PHASE.todo;
  const link = stage.cardId ? h('a', { href: `/?board=${stage.boardId}&card=${stage.cardId}`, title: '到卡片上勾選' }, stage.name) : stage.name;
  return h('li', { class: `sy-phase ${stage.status}`, dataset: { phase: stage.status, stage: stage.key } },
    h('span', { class: 'sy-phase-mark', 'aria-hidden': 'true' }, state.mark),
    h('div', { class: 'sy-phase-body' }, h('b', null, `${stage.key} `, link),
      h('span', { class: 'sy-phase-note' }, countText(stage), stage.status === 'doing' && stage.next ? ` · 下一件：${itemText(stage.next)}` : '')),
    h('span', { class: 'sy-phase-state' }, state.label));
}

function versionGroup(plan, version, newest) {
  const key = `${plan.short}|${version.v}`;
  const collapsed = isCollapsedVersion(version, newest);
  const live = version.stages.filter((stage) => stage.status !== 'cancelled');
  const stats = `${live.filter((stage) => stage.status === 'done').length}／${live.length} 階段 · ${version.done}／${version.total} 項`;
  const el = h('details', {
    class: `sy-ver${collapsed ? ' collapsed' : ''}`, open: opened.has(key) ? opened.get(key) : !collapsed, dataset: { version: String(version.v), collapsed: String(collapsed) },
    onToggle: (event) => { if (event.currentTarget.open === !collapsed) opened.delete(key); else opened.set(key, event.currentTarget.open); },
  },
  h('summary', null, chipEl(versionLabel(version.v, plan.short)), h('span', { class: 'sy-ver-stats' }, stats), version.complete ? h('span', { class: 'sy-ver-done' }, '已全部完成') : null),
  h('ul', { class: 'sy-phases' }, version.stages.map(stageRow)));
  return el;
}

function notices(plan) {
  if (!(plan.notices || []).length) return null;
  return h('div', { class: 'sy-notices', role: 'status', dataset: { notices: String(plan.notices.length) } },
    h('b', null, '卡片與文件不一致'), h('span', null, '（系統只提醒，不會自動修改任何一邊；請人確認）'),
    h('ul', null, plan.notices.map((item) => h('li', { dataset: { kind: item.kind } }, item.text))));
}

function cardPlanGroup(plan) {
  const stages = plan.versions.flatMap((version) => version.stages).filter((stage) => stage.status !== 'cancelled');
  const finished = stages.filter((stage) => stage.status === 'done').length;
  const newest = Math.max(...plan.versions.map((version) => version.v));
  const links = plan.cards.map((card) => h('a', { href: `/?board=${card.boardId}&card=${card.id}` }, `卡片「${card.title}」`));
  const document = plan.document;
  return h('section', { class: 'sy-plan sy-cardplan', dataset: { plan: plan.short } },
    h('div', { class: 'sy-plan-head' },
      h('div', { class: 'sy-plan-pct', title: '已勾的小事項 ÷ 全部小事項' }, h('b', null, plan.percent === null ? '—' : String(plan.percent)), plan.percent === null ? null : h('small', null, '%')),
      h('div', { class: 'sy-plan-meta' },
        h('div', { class: 'sy-plan-title' }, h('b', null, `【${plan.short}】`), sourceChip('card')),
        h('div', { class: 'sy-plan-line' }, plan.total ? `已勾 ${plan.done}／${plan.total} 項，已完成 ${finished}／${stages.length} 階段` : '還沒有小事項可以算進度',
          plan.stages.doing ? `，進行中 ${plan.stages.doing}` : '', plan.stages.cancelled ? `，${plan.stages.cancelled} 個階段已取消或被取代（不計入）` : ''),
        segments(plan.versions.flatMap((version) => version.stages).map((stage) => ({ status: stage.status, title: `${stage.key} ${stage.name}` }))))),
    h('div', { class: `sy-next${plan.next ? '' : ' none'}` }, plan.next
      ? [h('span', { class: 'sy-tag k-card' }, '下一件'), h('span', { class: 'sy-next-text' }, itemText(plan.next)), h('span', { class: 'sy-next-stage' }, plan.next.stage)]
      : (plan.total ? '所有事項都做完了' : '')),
    h('div', { class: 'sy-doc-source' }, '來源：', ...links.flatMap((link, index) => (index ? ['、', link] : [link])),
      document ? `；文件「${document.title}」${document.version ? `（${document.version}）` : ''}只用來對照` : '；沒有找到簡稱相同的企劃書文件可以對照'),
    plan.versions.map((version) => versionGroup(plan, version, newest)),
    notices(plan));
}

// 讀不了的附件與其他提醒：列出來，不默默略過。
const extraNotes = (plan) => [
  ...(plan.skipped || []).map((item) => h('p', { class: 'sy-note sy-skip' }, '讀不了這份附件：', h('b', null, item.name), `（${item.reason}）`, item.cardTitle ? `，在卡片「${item.cardTitle}」` : '')),
  ...(plan.warnings || []).map((text) => note(text)),
];

export function planBlock(plan) {
  const title = '企劃書進度';
  if (plan === undefined) return block(title, null, note('這個版本的系統板還沒有企劃書進度的資料。'));
  const cardPlans = plan.cardPlans || [];
  const unlabelled = (plan.unlabelled || []).length
    ? note(`有 ${plan.unlabelled.length} 份待辦清單的名稱是「V#-S# …」，卻沒有【簡稱】（例如「${plan.unlabelled[0].title}」，在卡片「${plan.unlabelled[0].cardTitle}」），不知道是哪一份企劃書，沒有計入；名稱改成「【簡稱】V#-S# …」就會算進來。`)
    : null;
  if (plan.error && !cardPlans.length) return block(title, null, note(`讀不到企劃書：${plan.error}。`), ...extraNotes({ skipped: plan.skipped }));
  if (!cardPlans.length && !(plan.documents || []).length) {
    return block(title, null, note('沒有找到這個系統的企劃書。在開發版上對得到這個系統的卡片（標題或標籤有系統的稱呼）上傳企劃書（附件檔名有「企劃書」「企劃案」，或貼在卡片說明），系統會依企劃書的簡稱與 V#-S# 編號，在卡片上自動新增代辦事項，系統板就依代辦事項的勾選算進度。'), unlabelled, ...extraNotes(plan));
  }
  if (cardPlans.length) {
    const docs = plan.documents || [];
    return block(title, `依卡片 ${cardPlans.length} 份${docs.length ? `；依文件標示 ${docs.length} 份（卡片上還沒有對應的代辦事項）` : ''}`,
      h('div', { class: 'sy-plans-list' }, cardPlans.map(cardPlanGroup)),
      docs.length ? h('div', { class: 'sy-plan sy-plan-docs' }, docs.map(docGroup)) : null,
      unlabelled, ...extraNotes(plan));
  }
  const sum = planSummary(plan);
  const extra = [sum.doing ? `進行中 ${sum.doing}` : null, sum.unmarked ? `${sum.unmarked} 個階段沒標示狀態` : null].filter(Boolean);
  const fromBoard = plan.documents.filter((doc) => doc.source && doc.source.kind !== 'repo').length;
  return block(title, `來源：${plan.documents.length} 份企劃書（開發版 ${fromBoard} 份、repo ${plan.documents.length - fromBoard} 份）`,
    h('div', { class: 'sy-plan' },
      h('div', { class: 'sy-plan-head' },
        h('div', { class: 'sy-plan-pct', title: '各階段完成程度的加總 ÷ 全部階段' }, h('b', null, sum.percent === null ? '—' : String(sum.percent)), h('small', null, '%')),
        h('div', { class: 'sy-plan-meta' },
          h('div', { class: 'sy-plan-line' }, sum.percent === null ? '企劃書沒有標示階段的狀態，算不出進度' : `已完成 ${sum.done}／${sum.total} 階段`, sum.percent !== null && extra.length ? `，${extra.join('，')}` : ''),
          segments(phasesOf(plan.documents)))),
      plan.documents.map(docGroup)),
    unlabelled, ...extraNotes(plan));
}
