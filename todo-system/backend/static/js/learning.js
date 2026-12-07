// 知識庫頁（只有管理部看得到）：管理部知識庫與每日自動學習。
// 頁面是：摘要卡片、學習紀錄（每次新增／更新／合併／略過／移除／丟掉了什麼與原因）、知識條目（正本）與管理者在 RAG 的整理；
// 上線檢查（LLM、RAG、初次學習）與每日學習設定收在頁面頂端兩顆圖示按鈕打開的小視窗（learning-setup.js）。
// 學習與整理都不改看板；確認一律用頁面內的視窗。
import { api } from './api.js';
import { applyStoredTheme, mountTopbar } from './admin-page.js';
import { confirmDialog } from './dialog.js';
import { $, h, replace } from './dom.js';
import { icon } from './icons.js';
import { isSubmitEnter } from './ime.js';
import { RUN_KINDS, RUN_STATUS, adminLog, entryCard, foldTools, runsList, when } from './learning-lists.js';
import { openChecklistDialog, openSettingsDialog, syncSetupDialog, unmetCount } from './learning-setup.js';
import { state } from './store.js';
import { reportError, toast } from './toast.js';

const POLL_MS = 2500;
const isActive = (run) => run && ['queued', 'running'].includes(run.status);

let page = null; // { status, runs, moreRuns, entries, total, filters, openEntries, adminItems, tab, testResult, busy }
let tools = null; // 頁面頂端兩顆圖示按鈕：{ check, checkBadge, settings }
let timer = null;

async function loadAll() {
  const [status, runs, adminItems] = await Promise.all([api.get('/api/learning/status'), api.get('/api/learning/runs?limit=20'), api.get('/api/learning/admin-log')]);
  page = { ...(page || {}), status, runs: runs.runs, moreRuns: runs.runs.length >= 20, adminItems: adminItems.items, testResult: null };
  await loadEntries();
}

async function loadEntries() {
  const { filters } = page;
  const query = new URLSearchParams({ limit: '100' });
  for (const key of ['kind', 'state', 'managed']) if (filters[key]) query.set(key, filters[key]);
  if (filters.q.trim()) query.set('q', filters.q.trim());
  const result = await api.get(`/api/learning/entries?${query}`);
  page.entries = result.entries;
  page.total = result.total;
}

function poll() {
  clearTimeout(timer);
  if (!page || !isActive(page.status.activeRun)) return;
  timer = setTimeout(async () => {
    try {
      const status = await api.get('/api/learning/status');
      const wasActive = isActive(page.status.activeRun);
      page.status = status;
      if (wasActive && !isActive(status.activeRun)) {
        await loadAll();
        const last = status.latestRun;
        toast(last && last.status === 'failed' ? '學習失敗了，原因看學習紀錄' : '學習完成');
        render();
        return;
      }
      renderStatus();
      poll();
    } catch { poll(); }
  }, POLL_MS);
}

// ── 動作 ────────────────────────────────────────────────────────────────

async function startRun(kind) {
  const initial = kind === 'initial';
  const ok = await confirmDialog({
    title: initial ? '要執行初次學習嗎？' : '要立即學習嗎？',
    message: initial
      ? ['會把目前看板上的卡片說明、既有的留言與附件整理成知識條目，寫進管理部知識庫並推送到 RAG。', '內容多的話要幾分鐘到更久，在背景執行，可以先離開這個畫面。', '做完請先到 RAG 確認內容與權限都正確，再開啟每日自動學習。']
      : ['會從上次學到的地方接著學到現在，通常用在補跑；不取代每天的自動學習。', '在背景執行，可以先離開這個畫面。'],
    confirmLabel: initial ? '開始初次學習' : '開始學習',
  });
  if (!ok) return false;
  let started = false;
  page.busy = true;
  renderStatus();
  try {
    const { run } = await api.post('/api/learning/run', { kind });
    page.status.activeRun = run;
    started = true;
    toast('已開始學習');
    poll();
  } catch (error) { reportError(error); }
  page.busy = false;
  renderStatus();
  return started;
}

// 儲存失敗就丟出錯誤（設定視窗把它顯示在視窗裡）。
async function saveSettings(values) {
  const settings = await api.put('/api/learning/settings', values);
  page.status.settings = settings;
  page.status = await api.get('/api/learning/status');
  toast(settings.enabled ? `已儲存，每天 ${settings.runTime} 自動學習` : '已儲存（每日自動學習是關閉的）');
  renderStatus();
}

async function pushRag() {
  page.busy = true;
  renderStatus();
  try {
    const result = await api.post('/api/learning/rag/push', { force: true }); // 使用者明確按下：內容沒變也重送一版（RAG 索引失敗、卡住時才救得回來）
    page.testResult = { ok: result.ok, message: result.message };
    page.status = await api.get('/api/learning/status');
  } catch (error) { page.testResult = { ok: false, message: error.message }; }
  page.busy = false;
  renderStatus();
}

async function testRag() {
  page.testResult = { running: true };
  renderStatus();
  try { page.testResult = await api.post('/api/learning/rag/test'); } catch (error) { page.testResult = { ok: false, message: error.message }; }
  renderStatus();
}

async function setEntryState(entry, next) {
  if (next === 'disabled' && !await confirmDialog({ title: `要停用「${entry.title}」嗎？`, message: ['停用後不再推送到 RAG，也不會被自動學習學回來；之後可以在這裡重新啟用。'], confirmLabel: '停用', danger: true })) return;
  try {
    await api.post(`/api/learning/entries/${entry.id}/state`, { state: next });
    toast(next === 'active' ? '已重新啟用' : '已停用');
    await loadAll();
    render();
  } catch (error) { reportError(error); }
}

async function moreRuns() {
  try {
    const before = page.runs[page.runs.length - 1].id;
    const more = await api.get(`/api/learning/runs?limit=20&before=${before}`);
    page.runs = [...page.runs, ...more.runs];
    page.moreRuns = more.runs.length >= 20;
    renderTabs();
  } catch (error) { reportError(error); }
}

// ── 畫面 ────────────────────────────────────────────────────────────────

function jobPanel() {
  const run = page.status.activeRun;
  if (!run) return null;
  return h('div', { class: 'rp-job' }, h('strong', null, run.status === 'queued' ? '排隊中…' : `正在${RUN_KINDS[run.kind] || '學習'}…`), h('span', null, run.step || ''),
    h('div', { class: 'rp-bar', role: 'progressbar', 'aria-valuenow': String(run.progress), 'aria-valuemin': '0', 'aria-valuemax': '100' }, h('span', { style: { width: `${run.progress}%` } })),
    h('small', null, '在背景執行，可以先離開這個畫面；與其他系統共用同一套排隊。'));
}

function summaryCards() {
  const { status } = page;
  const last = status.latestRun;
  const counts = status.counts;
  const rag = status.rag.state;
  const card = (title, ...children) => h('div', { class: 'ln-card' }, h('h3', null, title), ...children);
  return h('div', { class: 'ln-cards' },
    card('知識條目', h('div', { class: 'ln-big' }, String(counts.active)), h('p', { class: 'rp-note' }, `使用中；其中 ${counts.managed} 條管理者整理過、${counts.disabled} 條停用。`),
      h('p', { class: 'rp-note' }, Object.entries(status.kinds).map(([kind, label]) => `${label} ${counts.byKind[kind]}`).join('・'))),
    card('最近一次學習', last
      ? [h('div', { class: `ln-run-status ${last.status}` }, `${RUN_KINDS[last.kind]}・${RUN_STATUS[last.status]}`), h('p', { class: 'rp-note' }, when(last.finishedAt || last.createdAt)),
        last.error ? h('p', { class: `ln-error${last.status === 'failed' ? ' bad' : ''}` }, last.error) : null]
      : h('p', { class: 'rp-note' }, '還沒有學習過。')),
    card('RAG 管理部知識庫', h('div', { class: `ln-run-status ${rag.pending ? 'failed' : (rag.lastOkAt ? 'done' : 'skipped')}` }, rag.pending ? '有條目還沒送出去' : (rag.lastOkAt ? '已同步' : '尚未建立')),
      h('p', { class: 'rp-note' }, rag.lastOkAt ? `最近一次成功 ${when(rag.lastOkAt)}（世代 ${rag.lastGeneration}）` : '還沒有推送過。'),
      rag.lastError ? h('p', { class: 'ln-error bad' }, rag.lastError) : null));
}

function entriesPanel() {
  const { filters, status } = page;
  const chip = (key, value, label) => h('button', { class: `hist-chip${filters[key] === value ? ' on' : ''}`, type: 'button', onClick: async () => { filters[key] = filters[key] === value ? '' : value; await refreshEntries(); } }, label);
  const search = h('input', { class: 'input', type: 'search', placeholder: '搜尋標題或內容', value: filters.q, 'aria-label': '搜尋知識條目' });
  search.addEventListener('keydown', async (event) => { if (isSubmitEnter(event)) { filters.q = search.value; await refreshEntries(); } });
  // 每條預設只顯示標題；展開的是哪幾條記在 page.openEntries（重畫清單、停用／啟用之後才不會全部收起來）
  const cards = page.entries.map((entry) => entryCard(entry, setEntryState, {
    open: page.openEntries.has(entry.id),
    onToggle: (open) => { if (open) page.openEntries.add(entry.id); else page.openEntries.delete(entry.id); },
  }));
  return h('div', null,
    h('div', { class: 'ln-filters' }, search,
      h('div', { class: 'hist-chips' }, Object.entries(status.kinds).map(([kind, label]) => chip('kind', kind, label)),
        chip('managed', 'edited', '管理者整理過'), chip('state', 'disabled', '已停用'), chip('state', 'removed', '來源已刪除'))),
    h('div', { class: 'ln-fold-bar' },
      h('p', { class: 'rp-note' }, `共 ${page.total} 條${page.total > page.entries.length ? `（顯示前 ${page.entries.length} 條，用篩選縮小範圍）` : ''}。管理者要修改、停用、刪除，到 RAG 的管理部知識庫整理；停用的條目要在這裡才能重新啟用。`),
      foldTools(cards)),
    page.entries.length ? h('div', { class: 'ln-entries' }, cards) : h('p', { class: 'rd-empty' }, '沒有符合的知識條目。'));
}

async function refreshEntries() {
  try { await loadEntries(); renderTabs(); } catch (error) { reportError(error); }
}

function tabsBar() {
  const button = (key, label, count) => h('button', { class: `rp-tab${page.tab === key ? ' active' : ''}`, type: 'button', role: 'tab', 'aria-selected': String(page.tab === key), onClick: () => { page.tab = key; renderTabs(); } },
    label, count === undefined ? null : h('small', { class: 'ln-tab-n' }, String(count)));
  return h('div', { class: 'rp-tabs', role: 'tablist' }, button('runs', '學習紀錄'), button('entries', '知識條目', page.status.counts.active), button('admin', '管理者在 RAG 的整理', page.adminItems.length || undefined));
}

function renderStatus() {
  const slot = $('#ln-status');
  if (!slot || !page) return;
  slot.replaceChildren(...[jobPanel(), summaryCards()].filter(Boolean));
  renderTools();
  syncSetupDialog();
}

// 頂端兩顆圖示：上線檢查（還有幾項沒完成就在角落顯示數字）與每日學習設定
function renderTools() {
  if (!tools || !page) return;
  const left = unmetCount(page.status);
  tools.checkBadge.textContent = String(left);
  tools.checkBadge.hidden = !left;
  const label = left ? `上線檢查（還有 ${left} 項沒完成）` : '上線檢查（都完成了）';
  tools.check.title = label;
  tools.check.setAttribute('aria-label', label);
}

function makeTools() {
  const ctx = { page: () => page, startRun, saveSettings, pushRag, testRag };
  const checkBadge = h('span', { class: 'ln-badge', hidden: true });
  const check = h('button', { class: 'icon-btn ln-tool', id: 'ln-open-check', type: 'button', 'aria-haspopup': 'dialog', onClick: (event) => openChecklistDialog(ctx, event.currentTarget) }, icon('checklist'), checkBadge);
  const settings = h('button', { class: 'icon-btn ln-tool', id: 'ln-open-settings', type: 'button', title: '每日學習設定', 'aria-label': '每日學習設定', 'aria-haspopup': 'dialog', onClick: (event) => openSettingsDialog(ctx, event.currentTarget) }, icon('settings'));
  tools = { check, checkBadge, settings };
}

function renderTabs() {
  const slot = $('#ln-tabs');
  if (!slot || !page) return;
  const body = page.tab === 'entries' ? entriesPanel() : (page.tab === 'admin' ? adminLog(page.adminItems) : runsList(page.runs, page.moreRuns ? moreRuns : null));
  slot.replaceChildren(tabsBar(), body);
}

function render() {
  if (!tools) makeTools(); // 重畫時沿用同一組按鈕（打開著的視窗要把焦點還給它們）
  replace($('#learning'),
    h('div', { class: 'hist-head' }, h('h1', null, '管理部知識庫'), h('span', { class: 'spacer' }),
      tools.check, tools.settings,
      h('a', { class: 'btn sm', href: '/reports?tab=final' }, icon('report'), '最終版繳交（也會學進這裡）')),
    h('div', { id: 'ln-status' }), h('div', { id: 'ln-tabs' }));
  renderStatus();
  renderTabs();
  poll();
}

async function boot() {
  try {
    state.me = await api.get('/api/me');
    applyStoredTheme(state.me);
    page = { filters: { kind: '', state: '', managed: '', q: '' }, openEntries: new Set(), tab: 'runs', testResult: null, busy: false };
    await loadAll();
  } catch (error) {
    reportError(error);
    replace($('#learning'), h('p', { class: 'history-empty' }, '無法載入知識庫，請重新整理或稍後再試。'));
    return;
  }
  mountTopbar('知識庫', 'learning');
  render();
}

boot();
