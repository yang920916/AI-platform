// 歷史頁（只有管理部看得到）：時間軸、篩選、統計、匯出 CSV。
// 篩選條件都放在網址上（/history?from=…&actor=…），可以直接分享或重新整理；歷史本身是唯讀的，這個頁面沒有任何修改的動作。
import { api } from './api.js';
import { applyStoredTheme, mountTopbar } from './admin-page.js';
import { $, h, replace } from './dom.js';
import { isSubmitEnter } from './ime.js';
import { icon } from './icons.js';
import { state } from './store.js';
import { reportError } from './toast.js';
import { appendEvents } from './history-timeline.js';

const PAGE = 50;
const STATS_ROWS = 8;
const SEARCH_DELAY_MS = 350;
const KEYS = ['from', 'to', 'actor', 'board', 'group', 'action', 'source', 'q', 'card'];
const API_NAMES = { board: 'boardId', card: 'cardId' };
const DAY = /^\d{4}-\d{2}-\d{2}$/;

const filters = Object.fromEntries(KEYS.map((key) => [key, '']));
let meta = null;
let page = { next: null, hasMore: false, total: 0 };
let stats = null;
let seq = 0;
const expanded = new Set();
let searchTimer = null;
let composing = false;

// ── 篩選條件 ⇄ 網址 ───────────────────────────────────────────────────────

function readUrl() {
  const params = new URLSearchParams(location.search);
  for (const key of KEYS) filters[key] = params.get(key) || '';
  for (const key of ['from', 'to']) if (!DAY.test(filters[key])) filters[key] = '';
  for (const key of ['board', 'card']) if (!/^\d+$/.test(filters[key])) filters[key] = '';
}

function filterQuery(forUrl = false) {
  const params = new URLSearchParams();
  for (const key of KEYS) if (filters[key]) params.set(forUrl ? key : API_NAMES[key] || key, filters[key]);
  return params.toString();
}

const withQuery = (path, extra = '') => {
  const query = [filterQuery(), extra].filter(Boolean).join('&');
  return query ? `${path}?${query}` : path;
};

const filtering = () => KEYS.some((key) => filters[key]);

// ── 期間：今天、本月、全部（用伺服器回報的「台灣今天」算，跟 CSV 與統計的日子一致）。
// 網址上的 from／to 仍然有效（舊連結、分享出去的連結照樣能開），只是畫面上不再提供自訂日期。

function presets() {
  const today = meta.today;
  return [
    { label: '今天', from: today, to: today },
    { label: '本月', from: `${today.slice(0, 8)}01`, to: today },
    { label: '全部', from: '', to: '' },
  ];
}

// ── 畫面 ────────────────────────────────────────────────────────────────

const els = {};

function select(key, label, onChange) {
  const el = h('select', { class: 'select', id: `f-${key}`, 'aria-label': label });
  el.addEventListener('change', () => onChange(el.value));
  return el;
}

function field(label, control) {
  return h('label', { class: 'hist-field' }, h('span', { class: 'hist-field-label' }, label), control);
}

function buildLayout() {
  els.count = h('span', { class: 'hist-count' });
  els.clear = h('button', { class: 'btn ghost sm', type: 'button', onClick: clearFilters }, icon('x'), '清除篩選');
  els.export = h('a', { class: 'btn sm', id: 'export' }, icon('download'), '匯出 CSV');
  els.periods = h('div', { class: 'hist-chips', role: 'group', 'aria-label': '期間' });
  els.actor = select('actor', '成員', (value) => { filters.actor = value; reload(); });
  els.board = select('board', '看板', (value) => { filters.board = value; reload(); });
  els.source = select('source', '來源', (value) => { filters.source = value; reload(); });
  els.action = select('action', '操作類型', (value) => { filters.action = value; reload(); });
  els.q = h('input', { class: 'input', type: 'search', id: 'f-q', placeholder: '搜尋卡片、留言、說明…', maxlength: 100, autocomplete: 'off' });
  els.q.addEventListener('compositionstart', () => { composing = true; });
  els.q.addEventListener('compositionend', () => { composing = false; scheduleSearch(); });
  els.q.addEventListener('input', () => { if (!composing) scheduleSearch(); });
  els.q.addEventListener('keydown', (event) => { if (isSubmitEnter(event)) { clearTimeout(searchTimer); applySearch(); } });
  els.groups = h('div', { class: 'hist-chips', role: 'group', 'aria-label': '操作分類' });
  els.stats = h('div', { class: 'stats-grid' });
  els.timeline = h('div', { class: 'timeline' });
  els.foot = h('div', { class: 'hist-foot' });
  replace($('#history'),
    h('div', { class: 'hist-head' }, h('h1', null, '歷史紀錄'), els.count, h('span', { class: 'spacer' }), els.export),
    h('div', { class: 'hist-layout' },
      h('aside', { class: 'hist-side' },
        h('section', { class: 'hist-list' },
          h('div', { class: 'hist-strip' }, h('h2', null, '篩選'), els.clear),
          h('div', { class: 'hist-list-body' },
            h('div', { class: 'hist-search' }, icon('search'), els.q),
            els.periods,
            h('div', { class: 'hist-pair' }, field('成員', els.actor), field('看板', els.board)),
            h('div', { class: 'hist-pair' }, field('來源', els.source), field('操作類型', els.action)),
            h('div', { class: 'hist-field' }, h('span', { class: 'hist-field-label' }, '操作分類'), els.groups))),
        h('details', { class: 'hist-list hist-stats', open: window.matchMedia('(min-width: 1000px)').matches },
          h('summary', { class: 'hist-strip' }, h('h2', null, '統計')),
          h('div', { class: 'hist-list-body' }, els.stats))),
      h('div', { class: 'hist-main' }, els.timeline, els.foot)));
}

function scheduleSearch() {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(applySearch, SEARCH_DELAY_MS);
}

function applySearch() {
  const value = els.q.value.trim();
  if (value === filters.q) return;
  filters.q = value;
  reload();
}

function clearFilters() {
  for (const key of KEYS) filters[key] = '';
  reload();
}

function option(value, label) {
  return h('option', { value }, label);
}

function fillSelects() {
  const members = meta.actors.map((actor) => option(actor.username, actor.name));
  replace(els.actor, option('', '全部成員'), members);
  replace(els.board, option('', '全部看板'), meta.boards.map((board) => option(String(board.id), board.exists ? board.title : `${board.title}（已刪除）`)));
  replace(els.source, option('', '全部來源'), option('manual', '人工操作'), option('system', '系統自動'));
  const groups = meta.groups.filter((group) => !filters.group || group.group === filters.group);
  replace(els.action, option('', '全部操作'),
    groups.map((group) => h('optgroup', { label: group.label }, group.actions.map((item) => option(item.action, item.label)))));
}

function syncControls() {
  fillSelects();
  els.actor.value = filters.actor;
  els.board.value = filters.board;
  els.source.value = filters.source;
  els.action.value = filters.action;
  if (document.activeElement !== els.q) els.q.value = filters.q;
  els.clear.hidden = !filtering();
  els.export.setAttribute('href', withQuery('/api/history/export'));
  replace(els.periods, presets().map((preset) => {
    const on = preset.from === filters.from && preset.to === filters.to;
    return h('button', { class: `hist-chip ${on ? 'on' : ''}`, type: 'button', 'aria-pressed': String(on), onClick: () => { filters.from = preset.from; filters.to = preset.to; reload(); } }, preset.label);
  }));
}

function renderGroups() {
  const total = stats ? stats.total : 0;
  const chips = [h('button', { class: `hist-chip ${filters.group ? '' : 'on'}`, type: 'button', 'aria-pressed': String(!filters.group), onClick: () => setGroup('') }, '全部操作')];
  for (const group of stats ? stats.groups : []) {
    const on = filters.group === group.group;
    chips.push(h('button', { class: `hist-chip kind g-${group.group} ${on ? 'on' : ''}`, type: 'button', 'aria-pressed': String(on), disabled: !on && group.count === 0, onClick: () => setGroup(on ? '' : group.group) },
      group.label, h('span', { class: 'hist-chip-n' }, String(group.count))));
  }
  replace(els.groups, chips);
  els.groups.dataset.total = String(total);
}

function setGroup(group) {
  filters.group = group;
  if (filters.action && group && meta.groups.find((item) => item.group === group)?.actions.every((item) => item.action !== filters.action)) filters.action = '';
  reload();
}

function statsColumn(title, key, rows, toValue, toLabel) {
  const max = Math.max(1, ...rows.map((row) => row.count));
  const open = expanded.has(key);
  const shown = open ? rows : rows.slice(0, STATS_ROWS);
  const list = shown.map((row) => {
    const value = String(toValue(row));
    const on = filters[key] === value;
    return h('li', null,
      h('button', { class: `stat-row ${on ? 'on' : ''}`, type: 'button', 'aria-pressed': String(on), onClick: () => { filters[key] = on ? '' : value; if (key === 'action') filters.group = on ? filters.group : ''; reload(); } },
        h('span', { class: 'stat-bar', style: { width: `${Math.max(3, Math.round((row.count / max) * 100))}%` } }),
        h('span', { class: 'stat-name' }, toLabel(row)),
        h('span', { class: 'stat-n' }, String(row.count))));
  });
  return h('div', { class: 'stats-col' }, h('h3', null, title),
    rows.length ? h('ul', null, list) : h('p', { class: 'stat-empty' }, '沒有資料'),
    rows.length > STATS_ROWS ? h('button', { class: 'btn ghost sm', type: 'button', onClick: () => { if (open) expanded.delete(key); else expanded.add(key); renderStats(); } }, open ? '收合' : `顯示全部 ${rows.length} 項`) : null);
}

function renderStats() {
  if (!stats) return;
  replace(els.stats,
    statsColumn('成員', 'actor', stats.actors, (row) => row.username, (row) => row.name),
    statsColumn('看板', 'board', stats.boards, (row) => row.id, (row) => (row.exists ? row.title : `${row.title}（已刪除）`)),
    statsColumn('操作類型', 'action', stats.actions, (row) => row.action, (row) => row.label));
  const manual = stats.sources.manual;
  const system = stats.sources.system;
  els.stats.dataset.sources = `${manual}/${system}`;
}

function renderCount() {
  const matched = stats ? stats.total : page.total;
  const card = filters.card ? `・卡片 #${filters.card}` : '';
  els.count.textContent = (filtering() ? `符合 ${matched} 筆（共 ${meta.total} 筆）` : `共 ${matched} 筆`) + card;
}

function renderFoot(empty) {
  if (empty) {
    replace(els.foot, h('div', { class: 'history-empty' },
      meta.total === 0 ? '還沒有任何紀錄。之後在看板上的每個操作與留言都會記在這裡。' : '這個條件下沒有紀錄。',
      filtering() ? h('button', { class: 'btn sm', type: 'button', onClick: clearFilters }, '清除篩選') : null));
    return;
  }
  replace(els.foot, page.hasMore
    ? h('button', { class: 'btn', id: 'more', type: 'button', onClick: loadMore }, '載入更多')
    : h('span', { class: 'hist-end' }, '已經是最早的紀錄'));
}

// ── 載入 ────────────────────────────────────────────────────────────────

function setBusy(busy) {
  els.timeline.classList.toggle('busy', busy);
  els.timeline.setAttribute('aria-busy', String(busy));
}

async function reload() {
  const mine = ++seq;
  const url = new URL(location.href);
  url.search = filterQuery(true);
  history.replaceState(null, '', url);
  syncControls();
  setBusy(true);
  try {
    const [list, summary] = await Promise.all([api.get(withQuery('/api/history', `limit=${PAGE}`)), api.get(withQuery('/api/history/stats'))]);
    if (mine !== seq) return; // 更新的篩選已經送出了，這份舊的結果不要用
    stats = summary;
    page = { next: list.nextBefore, hasMore: list.hasMore, total: list.total };
    els.timeline.replaceChildren();
    appendEvents(els.timeline, list.events, list.hasMore);
    renderGroups();
    renderStats();
    renderCount();
    renderFoot(list.events.length === 0);
  } catch (error) {
    if (mine === seq) reportError(error);
  } finally {
    if (mine === seq) setBusy(false);
  }
}

async function loadMore() {
  const mine = seq;
  const button = $('#more');
  if (button) button.disabled = true;
  try {
    const list = await api.get(withQuery('/api/history', `limit=${PAGE}&before=${page.next}`));
    if (mine !== seq) return;
    page = { ...page, next: list.nextBefore, hasMore: list.hasMore };
    appendEvents(els.timeline, list.events, list.hasMore);
    renderFoot(false);
  } catch (error) {
    if (button) button.disabled = false;
    reportError(error);
  }
}

async function boot() {
  try {
    state.me = await api.get('/api/me');
    applyStoredTheme(state.me);
    meta = await api.get('/api/history/meta');
  } catch (error) {
    reportError(error);
    replace($('#history'), h('p', { class: 'history-empty' }, '無法載入歷史紀錄，請重新整理或稍後再試。'));
    return;
  }
  readUrl();
  mountTopbar('歷史紀錄', 'history');
  buildLayout();
  await reload();
}

boot();
