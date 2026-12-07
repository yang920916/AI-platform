// 系統板總覽：跟「開發紀錄」看板同一個樣子——每一欄是一個列表（標題橫條帶橘色底線），每個系統是一張便條卡片
// （左邊色帶＝標籤顏色、頭像在最下面）。欄是「還剩什麼」：有未完成的事（有進行中的 TODO 卡片）、只剩待部署、
// 目前沒有待辦（已封存欄只在 showArchived 時才有，畫面目前沒有開關）。
// 每張卡片回答兩個問題：現在在做什麼（最近一次更新，一句話）、還剩什麼（最多 3 條，其餘「還有 N 項」）。
// 還剩的事有兩種來源：進行中的 TODO 卡片、HANDOFF 標示待部署的項目，每一條都標出是哪一種。
// 同一欄裡有逾期卡片的排前面，其餘依最近更新由新到舊；不算分數、不排名。
import { avatarEl } from './avatar.js';
import { h } from './dom.js';
import { icon } from './icons.js';
import { isSubmitEnter } from './ime.js';
import { ago, shortDay, when } from './systems-format.js';

export const COLUMNS = [
  { key: 'planned', title: '規劃中', hint: '還沒開發、還沒登記中央 IAM 的系統（先有企劃書、再做系統）：卡片對得到、企劃書讀得到、進度看得到。中央 IAM 登記同一個代號後，會自動轉成正式系統。有規劃中的系統才會出現這一欄。' },
  { key: 'open', title: '有未完成的事', hint: '有對應的進行中 TODO 卡片（標題或標籤對得上系統名稱或別名）。' },
  { key: 'deploy', title: '只剩待部署', hint: '沒有進行中的卡片，但 HANDOFF 標示了推送後還沒部署的項目。' },
  { key: 'clear', title: '目前沒有待辦', hint: '沒有進行中的卡片，HANDOFF 也沒有標示待部署的項目。不代表沒有在開發：沒掛上系統名稱的卡片、沒寫進文件的事這裡看不到。' },
  { key: 'archived', title: '已封存', hint: '中央 IAM 不再登記的系統：資料與紀錄保留，只能查看。' },
];

export const columnOf = (system) => (system.archived ? 'archived' : system.planned ? 'planned' : system.progress.state);

// 卡片上系統名稱下面那一行小字：正式系統是代號；規劃中而且沒指定預定代號的，代號是系統自己產生的暫用字串，不顯示。
export const codeLabel = (system) => (system.planned && system.codePlaceholder ? '尚未登記中央 IAM' : system.clientId);

// 中央 IAM 的標籤顏色（跟 /portal 的分類一致：全公司、公司、設定，其餘是部門）。
const TAG_COLORS = { 全公司: 'blue', 範例: 'purple', 示範: 'teal', 設定: 'gray' };
export const tagColor = (tag) => TAG_COLORS[tag] || 'orange';

// 在地的「今天」（YYYY-MM-DD），用來判斷卡片有沒有逾期；到期日本身也是這個格式，字串比大小就是日期比大小。
export const todayKey = (now = new Date()) => `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
export const isOverdue = (item, today = todayKey()) => item.kind === 'card' && Boolean(item.dueDate) && item.dueDate < today;

// 還剩的事，依這個順序：逾期的卡片（到期日早的先）、有到期日的卡片（近的先）、沒有到期日的卡片（維持原本「最近有動靜的先」）、待部署的項目。
export function sortRemaining(list, today = todayKey()) {
  const rank = (item) => (item.kind !== 'card' ? 3 : isOverdue(item, today) ? 0 : item.dueDate ? 1 : 2);
  return list.map((item, index) => ({ item, index }))
    .sort((a, b) => rank(a.item) - rank(b.item) || (rank(a.item) < 2 ? a.item.dueDate.localeCompare(b.item.dueDate) : 0) || a.index - b.index)
    .map(({ item }) => item);
}
export const remainingFor = (system, today = todayKey()) => sortRemaining(system.progress.remaining || [], today);

export const overdueCount = (system, today = todayKey()) => (system.progress.remaining || []).filter((item) => isOverdue(item, today)).length;

export function matches(system, filters) {
  const { maintenance, cards, q } = filters;
  if (maintenance && !system.maintenance) return false;
  if (cards && !(system.progress.openCount > 0)) return false;
  const text = (q || '').trim().toLowerCase();
  if (text) {
    const last = system.progress.lastUpdate;
    const plans = system.progress.plans || [];
    const haystack = [system.name, system.clientId, ...(system.tags || []), last ? last.text : '', ...(system.progress.remaining || []).map((item) => item.title),
      ...plans.flatMap((plan) => [plan.short, plan.next ? plan.next.text : ''])].join('\n').toLowerCase();
    if (!haystack.includes(text)) return false;
  }
  return true;
}

const stamp = (system) => {
  const last = system.progress.lastUpdate;
  const time = last ? new Date(last.at).getTime() : 0;
  return Number.isNaN(time) ? 0 : time;
};
const newestFirst = (a, b) => stamp(b) - stamp(a) || a.name.localeCompare(b.name, 'zh-Hant') || a.clientId.localeCompare(b.clientId);

// 每一欄的系統（有逾期卡片的在最上面，其餘最近更新的在上面）；沒勾「顯示已封存」就沒有已封存那一欄。
export function columnsFor(systems, filters, showArchived, today = todayKey()) {
  const visible = systems.filter((system) => matches(system, filters));
  const order = (a, b) => (overdueCount(b, today) > 0) - (overdueCount(a, today) > 0) || newestFirst(a, b);
  // 已封存那一欄要勾「顯示已封存」才有；規劃中那一欄有規劃中的系統才有（沒有時整個畫面跟以前一樣）。
  const shown = (column) => (column.key === 'archived' ? showArchived : column.key !== 'planned' || visible.some((system) => columnOf(system) === 'planned'));
  return COLUMNS.filter(shown).map((column) => ({ ...column, systems: visible.filter((system) => columnOf(system) === column.key).sort(order) }));
}

// 卡片上只剩幾種徽章：已封存、規劃中、維護中（其餘資訊都在「還剩什麼」與「現在」裡）。
export function badgesFor(system) {
  if (system.archived) return [{ cls: 'badge', text: '已封存' }];
  if (system.planned) return [{ cls: 'badge source planned', text: '規劃中' }];
  return system.maintenance ? [{ cls: 'badge source warn', text: '維護中' }] : [];
}

// Git 提交說明是「feat(todo): 內容」這種寫法，給人看時把前面的類型去掉；解析不了就原樣顯示。
const SUBJECT = /^([a-z]+)(?:\(([^)]*)\))?!?:\s*(.+)$/i;
export function subjectParts(subject) {
  const found = SUBJECT.exec(subject || '');
  return found ? { type: found[1].toLowerCase(), scope: found[2] || '', text: found[3] } : { type: '', scope: '', text: subject || '' };
}

// 卡片上「現在」那一行：幾天前＋一句話（Git 提交說明去掉類型，或 TODO 卡片的最新留言）。
export function lastLine(system) {
  const last = system.progress.lastUpdate;
  if (!last) return { text: '還沒有更新紀錄', empty: true };
  const text = last.source === 'Git' ? subjectParts(last.text).text : last.text;
  return { text: `${ago(last.at)} · ${text}`, empty: false, source: last.source };
}

export const REMAIN_PREVIEW = 3;
const KIND_TAG = { card: '卡片', deploy: '待部署' };

// 一條「還剩什麼」：來源標籤（卡片／待部署）＋標題＋到期日（逾期標紅）。
export function remainRow(item, today = todayKey()) {
  const late = isOverdue(item, today);
  return h('li', { class: `sy-remain-item k-${item.kind}${late ? ' late' : ''}`, dataset: { kind: item.kind } },
    h('span', { class: `sy-tag k-${item.kind}` }, KIND_TAG[item.kind] || item.kind),
    h('span', { class: 'sy-remain-title' }, item.title),
    item.dueDate ? h('span', { class: `badge due${late ? ' late' : ''}`, title: late ? '已逾期' : '到期日' }, `${late ? '逾期 ' : ''}${shortDay(item.dueDate)}`) : null);
}

// 卡片上「還剩什麼」：一行總數（有逾期就標紅），下面最多 3 條，其餘「還有 N 項」；沒有就明說沒有。
function remainingView(system, today) {
  const items = remainingFor(system, today);
  const total = system.progress.openCount + system.progress.pendingDeploy;
  if (!total) return h('div', { class: 'sy-remain none' }, '沒有未完成的事');
  const late = overdueCount(system, today);
  const rest = total - Math.min(REMAIN_PREVIEW, items.length);
  return h('div', { class: 'sy-remain' },
    h('div', { class: 'sy-remain-head' }, h('b', null, `還剩 ${total} 項`), late ? h('span', { class: 'sy-late' }, `${late} 項逾期`) : null),
    h('ul', { class: 'sy-remain-list' }, items.slice(0, REMAIN_PREVIEW).map((item) => remainRow(item, today))),
    rest > 0 ? h('div', { class: 'sy-remain-more' }, `還有 ${rest} 項`) : null);
}

// 卡片上的企劃書進度（以卡片代辦事項的勾選為準，見 systems-plan.js）：每份企劃書一行——簡稱、完成比例、下一件（編號與名稱）；最多兩份，其餘「還有 N 份」。
export const PLAN_PREVIEW = 2;
export const plansOf = (system) => (system.archived ? [] : system.progress.plans || []);
export const nextText = (plan) => (plan.next ? [plan.next.label, plan.next.text].filter(Boolean).join(' ') : plan.total ? '所有事項都做完了' : '還沒有小事項');

function plansView(system) {
  const plans = plansOf(system);
  if (!plans.length) return null;
  return h('div', { class: 'sy-plans', title: '企劃書進度：卡片代辦事項已勾的小事項 ÷ 全部小事項' },
    plans.slice(0, PLAN_PREVIEW).map((plan) => h('div', { class: 'sy-planrow', dataset: { plan: plan.short } },
      h('div', { class: 'sy-planrow-head' }, h('span', { class: 'sy-tag k-plan' }, '企劃書'), h('b', null, plan.short),
        h('span', { class: 'sy-planrow-pct' }, plan.percent === null ? '—' : `${plan.percent}%`), h('span', { class: 'sy-planrow-count' }, plan.total ? `${plan.done}／${plan.total}` : '')),
      h('div', { class: `sy-planrow-next${plan.next ? '' : ' none'}` }, plan.next ? h('b', null, '下一件 ') : null, nextText(plan)))),
    plans.length > PLAN_PREVIEW ? h('div', { class: 'sy-remain-more' }, `還有 ${plans.length - PLAN_PREVIEW} 份企劃書`) : null);
}

function card(system, ctx, today) {
  const open = () => ctx.openSystem(system.clientId);
  const last = lastLine(system);
  const el = h('article', {
    class: `card${system.archived ? ' archived' : ''}`, tabIndex: 0, role: 'button', 'aria-label': `${system.name}（${codeLabel(system)}）`, dataset: { system: system.clientId },
    title: last.empty ? '' : `最近更新（${last.source}）：${when(system.progress.lastUpdate.at)}`,
    onClick: open,
    onKeydown: (event) => {
      if (event.target !== el) return;
      if (isSubmitEnter(event) || event.key === ' ') { event.preventDefault(); open(); }
    },
  },
  system.tags && system.tags.length ? h('div', { class: 'card-labels' }, system.tags.map((tag) => h('span', { class: `chip ${tagColor(tag)}`, title: tag }, tag))) : null,
  h('div', { class: 'card-head' },
    h('div', { class: 'card-title' }, system.name, h('small', null, codeLabel(system)), h('span', { class: `sy-last${last.empty ? ' empty' : ''}` }, last.empty ? null : h('b', null, '現在 '), last.text))),
  system.archived ? null : remainingView(system, today),
  plansView(system),
  badgesFor(system).length ? h('div', { class: 'card-badges' }, badgesFor(system).map((badge) => h('span', { class: badge.cls }, badge.text))) : null,
  system.progress.members.length ? h('div', { class: 'card-members', title: `進行中的卡片成員：${system.progress.members.map((member) => member.name).join('、')}` }, system.progress.members.map((member) => avatarEl(member.username, member.name))) : null);
  return el;
}

function list(column, ctx, today) {
  return h('section', { class: 'list', dataset: { column: column.key }, 'aria-label': column.title },
    h('div', { class: 'list-head', title: column.hint }, h('h2', { class: 'list-title' }, column.title), h('span', { class: 'list-count' }, column.systems.length)),
    h('div', { class: 'list-body' }, column.systems.length ? column.systems.map((system) => card(system, ctx, today)) : h('div', { class: 'list-empty' }, '沒有符合的系統')));
}

// 欄：填進 #systems。
export function boardView(data, ctx) {
  const today = ctx.today || todayKey(); // 判斷逾期用的「今天」，一次畫面用同一個（測試可指定）
  return columnsFor(data.systems, ctx.filters, ctx.showArchived, today).map((column) => list(column, ctx, today));
}

// 「重新讀取」小標籤：跟看板頁的「需求同步」同一種膠囊（顏色點＋重新整理圖示＋文字，樣式是 .sync-pill），放在頂端列標題下面。
// 顏色點：綠＝上次讀取成功、紅＝上次讀取失敗、灰＝還沒讀過；上次成功的時間放在提示文字裡，不佔版面；讀取中圖示轉動、不能重複按。
export function syncPillView(data, ctx) {
  const sync = (data && data.sync) || {};
  const state = sync.lastError ? 'bad' : sync.lastOkAt ? 'ok' : 'off';
  const title = sync.lastError ? `${sync.lastError}（按一下重試）`
    : sync.lastOkAt ? `上次成功：${when(sync.lastOkAt)}（按一下重新向中央 IAM 取系統清單，並重新讀取 Git 與文件）`
      : '還沒讀取過，按一下立即讀取';
  return h('button', { class: `sync-pill ${state}${ctx.busy ? ' busy' : ''}`, id: 'sync-pill', type: 'button', disabled: ctx.busy, title, onClick: ctx.syncNow },
    h('span', { class: 'dot' }), icon('sync'), ctx.busy ? '讀取中…' : '重新讀取');
}

// 工具列：「重新讀取」已經搬到頂端列標題下面（syncPillView），這裡只在來源讀不到時放提醒；平常是空的（畫面上整條收起來）。
export function toolbarView(data, ctx) {
  const { sync, sources } = data;
  const items = [];
  if (sync.lastError && !ctx.refreshing) { // 頁面剛打開、背景正在向中央 IAM 補齊時，先不顯示上一次的失敗（補齊完成後是最新的狀態，避免警告一閃而過）
    items.push(h('div', { class: 'sy-warn', role: 'status' }, icon('sync'), h('div', null, h('strong', null, '這次沒有從中央 IAM 更新系統清單。'), ` ${sync.lastError}。`,
      sync.lastOkAt ? ` 下面顯示的是 ${when(sync.lastOkAt)} 取得的清單，可能已過期。` : ' 目前還沒有任何系統資料。')));
  }
  if (!sources.git.available) {
    items.push(h('div', { class: 'sy-warn', role: 'status' }, icon('lock'), h('div', null, h('strong', null, 'Git 提交紀錄與 HANDOFF 讀不到。'), ` ${sources.git.error}。其他來源（TODO 卡片、知識庫）照常顯示，但「待部署」與「現在」會缺，所以「只剩待部署」「目前沒有待辦」不一定是真的。`)));
  }
  return items;
}
