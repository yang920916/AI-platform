// 系統板（只有管理部看得到）：各系統現在做到哪。畫面沿用「開發紀錄」看板的樣子——欄是「還剩什麼」（有未完成的事、只剩待部署、目前沒有待辦）、
// 系統是便條卡片、點開是大視窗、下方是懸浮切換列。進度全部是現讀的（Git 提交紀錄、TODO 卡片與留言、HANDOFF.md、知識庫），
// 系統清單從中央 IAM 長出來；唯一能改的是別名。沒有任何部署按鈕、不連 VM、不執行指令。
import { api } from './api.js';
import { applyStoredTheme, mountTopbar, refreshTopbar } from './admin-page.js';
import { applyBackground } from './background.js';
import { $, h, replace } from './dom.js';
import { icon } from './icons.js';
import { createDetail } from './systems-detail.js';
import { loadingDetail } from './systems-loading.js';
import { mountBar } from './systems-bar.js';
import { boardView, syncPillView, toolbarView } from './systems-overview.js';
import { openPlannedDialog } from './planned-dialog.js';
import { state } from './store.js';
import { reportError, toast } from './toast.js';

const TITLE = '系統板｜管理部 TODO｜AI 工具間';
const NO_FILTERS = { maintenance: false, cards: false, q: '' }; // 畫面上沒有搜尋與篩選，總覽永遠是全部（不含已封存）的系統
// refreshing＝畫面已經出來之後，背景正在向中央 IAM 補齊（見 refreshInBackground）；shell＝點開系統後，外殼已經出現、完整資料還在讀；ticket 用來丟掉過期的讀取結果。
const page = { data: null, busy: false, refreshing: false, detail: null, shell: false, ticket: 0, stale: false };

const currentSystemId = () => new URLSearchParams(location.search).get('system');

// 頁面自己的操作（建立規劃中的系統、改別名、對應、關掉視窗）之後重讀總覽：只讀本機資料（quick），不需要也不該為此等中央 IAM。
async function loadOverview() {
  page.data = await api.get('/api/systems?quick=true');
}

// 畫面出來之後，補上第一次顯示時略過的事：向中央 IAM 更新系統清單、取人員姓名與大頭照。
// 有變才重畫；失敗只提醒一下，畫面維持現在的內容（中央 IAM 慢或連不上，都不會讓頁面卡住）。
async function refreshInBackground() {
  page.refreshing = true;
  refreshTopbar();
  let fresh = null;
  try {
    fresh = await api.get('/api/systems');
  } catch (error) { reportError(error); }
  page.refreshing = false;
  if (fresh && JSON.stringify(fresh) !== JSON.stringify(page.data)) {
    page.data = fresh;
    renderAll();
  } else {
    refreshTopbar();
  }
}

// ── 總覽：工具列＋欄 ──────────────────────────────────────────────────────

function viewCtx() {
  return {
    filters: NO_FILTERS, showArchived: false, busy: page.busy || page.refreshing, refreshing: page.refreshing,
    openSystem: (id) => openSystem(id),
    syncNow,
  };
}

function renderBoard() {
  const board = $('#systems');
  replace(board, ...boardView(page.data, viewCtx()));
  board.removeAttribute('aria-busy'); // 打開頁面時 systems.html 先畫了骨架（aria-busy），資料來了就是真的內容
}

// 「新增規劃中的系統」：還沒開發、還沒登記中央 IAM 的系統，先有企劃書就先建在這裡（名稱由管理部確認，不從卡片自動猜）。
async function addPlanned(opener) {
  const system = await openPlannedDialog({});
  if (!system) return;
  toast('已建立規劃中的系統');
  try { await loadOverview(); } catch (error) { reportError(error); }
  renderAll();
  await openSystem(system.clientId);
}

function actionsView() {
  return h('button', { class: 'btn sm', type: 'button', id: 'sy-add-planned', onClick: (event) => addPlanned(event.currentTarget), title: '先有企劃書、還沒做出來的系統：先建在這裡，卡片就對得到、企劃書就讀得到、進度就看得到' },
    icon('plus'), '新增規劃中的系統');
}

function renderAll() {
  replace($('#sy-actions'), actionsView());
  replace($('#sy-toolbar'), ...toolbarView(page.data, viewCtx()));
  refreshTopbar(); // 標題下面的「重新讀取」小標籤跟著狀態（讀取中、成功、失敗）重畫
  renderBoard();
}

async function syncNow() {
  page.busy = true;
  renderAll();
  try {
    page.data = await api.post('/api/systems/sync');
    toast(page.data.sync.lastError ? '沒有取得新的清單，仍顯示上次的內容' : '已重新讀取');
  } catch (error) { reportError(error); }
  page.busy = false;
  renderAll();
}

// ── 單一系統的視窗 ──────────────────────────────────────────────────────

const modalRoot = () => $('#modal-root');

function closeModalNow() {
  page.detail = null;
  page.shell = false;
  page.ticket += 1; // 還在讀的完整資料回來時，視窗已經關了，就不要再打開
  replace(modalRoot());
  document.body.style.overflow = '';
  document.title = TITLE;
}

async function refreshAfterModal() {
  if (!page.stale) return;
  page.stale = false;
  try { await loadOverview(); } catch (error) { reportError(error); }
  renderAll();
}

async function showDetail(clientId) {
  // 先開視窗外殼（標題、版型、灰色骨架），完整資料（Git、卡片、企劃書、系統設置）讀好再換成真的內容：點了馬上有回應。
  const ticket = ++page.ticket;
  page.detail = null;
  page.shell = true;
  const summary = ((page.data && page.data.systems) || []).find((item) => item.clientId === clientId);
  replace(modalRoot(), loadingDetail(summary ? summary.name : '', { close: () => closeSystem() }));
  document.body.style.overflow = 'hidden';
  let system;
  try {
    system = await api.get(`/api/systems/${encodeURIComponent(clientId)}`);
  } catch (error) {
    if (page.ticket !== ticket) return; // 讀的時候已經關掉視窗或點了別的系統
    reportError(error);
    history.replaceState(null, '', location.pathname);
    closeModalNow();
    return;
  }
  if (page.ticket !== ticket) return;
  page.shell = false;
  document.title = `${system.name}｜${TITLE}`;
  page.detail = createDetail(system, {
    sync: page.data && page.data.sync,
    close: () => closeSystem(),
    onChanged: () => { page.stale = true; }, // 關掉視窗時重新讀取總覽，卡片上的別名對應才會跟上
    // 規劃中的系統「對應到正式系統」需要選項：已登記中央 IAM、沒封存的正式系統
    officialSystems: () => ((page.data && page.data.systems) || []).filter((item) => !item.planned && !item.archived).map((item) => ({ clientId: item.clientId, name: item.name })),
    // 對應或刪除之後：重讀總覽；對應到某個正式系統就打開它的視窗，刪除就關掉視窗
    onPlannedChanged: async (targetId) => {
      try { await loadOverview(); } catch (error) { reportError(error); }
      renderAll();
      if (targetId) { await openSystem(targetId); return; }
      page.stale = false;
      if (currentSystemId()) history.pushState(null, '', location.pathname);
      closeModalNow();
    },
  });
  replace(modalRoot(), page.detail.el);
}

async function openSystem(clientId) {
  if (currentSystemId() !== clientId) history.pushState(null, '', `${location.pathname}?system=${encodeURIComponent(clientId)}`);
  await showDetail(clientId);
}

async function closeSystem() {
  if (currentSystemId()) history.pushState(null, '', location.pathname);
  closeModalNow();
  await refreshAfterModal();
}

// 瀏覽器的上一頁／下一頁：網址就是狀態（跟看板開卡片一樣）。
async function onPopState() {
  const id = currentSystemId();
  if (id && page.detail && page.detail.system().clientId === id) return;
  if (!id && !page.detail && !page.shell) return;
  if (id) { await showDetail(id); return; }
  closeModalNow();
  await refreshAfterModal();
}

function onKeydown(event) {
  if (event.key === 'Escape' && (page.detail || page.shell)) closeSystem();
}

async function boot() {
  // 頁面一打開，使用者資料與「只讀本機資料」的總覽同時開始讀；systems.html 已經先畫了骨架，所以不是空白的。
  // 向中央 IAM 更新清單、人員姓名與大頭照等補齊的事，等畫面出來之後再在背景做（refreshInBackground）。
  const meRequest = api.get('/api/me');
  const overviewRequest = api.get('/api/systems?quick=true');
  overviewRequest.catch(() => {}); // 錯誤在下面統一處理（沒有權限時兩個都會失敗，先看使用者資料那個）
  try {
    state.me = await meRequest;
    applyStoredTheme(state.me);
    applyBackground(state.me.background);
    mountTopbar('系統板', 'systems', () => (page.data ? syncPillView(page.data, viewCtx()) : null));
    mountBar($('#boardbar'));
    page.data = await overviewRequest;
  } catch (error) {
    reportError(error);
    $('#systems').removeAttribute('aria-busy');
    replace($('#systems'), h('p', { class: 'board-empty' }, error.message || '載入失敗'));
    return;
  }
  window.addEventListener('popstate', onPopState);
  document.addEventListener('keydown', onKeydown);
  renderAll();
  refreshInBackground();
  const id = currentSystemId();
  if (id) await showDetail(id);
}

boot();
