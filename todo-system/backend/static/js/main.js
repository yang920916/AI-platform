// 進入點：載入使用者與看板、建立頂端列、定時檢查有沒有別人改過資料。
import { api } from './api.js';
import { avatarEl } from './avatar.js';
import { initBoardDnd, isDragging, loadBoard, mountBoard, refreshBoard, renderBoard } from './board.js';
import { applyBackground } from './background.js';
import { openBackgroundPanel } from './background-panel.js';
import { mountBoardBar, renderBoardBar, switchBoard } from './boardbar.js';
import { closeCard, isCardOpen, mountModal, openCard, refreshOpenCard, setBoardLoader } from './card-modal.js';
import { $, h, replace } from './dom.js';
import { icon } from './icons.js';
import { closeNotifications, isNotificationsOpen, loadUnread, onPolledUnread, openNotifications, setUnreadHandler } from './notifications.js';
import { mountQuickMenu } from './quick-menu.js';
import { parseLocation, rememberBoard, savedBoardId, setUrl } from './route.js';
import { currentBoard, currentBoardId, on, state } from './store.js';
import { reportError, toast } from './toast.js';

const POLL_SECONDS = 15;
const BOOT_TIMEOUT_MS = 12000;
let pollTimer = null;
let ticks = 0;

// ── 主題 ────────────────────────────────────────────────────────────────

function currentTheme() {
  return document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark';
}

function setTheme(theme, remember) {
  document.documentElement.setAttribute('data-theme', theme);
  if (remember) {
    try { localStorage.setItem('todo-theme', theme); } catch { /* 隱私模式存不了就只在這次生效 */ }
  }
}

function hasLocalThemeChoice() {
  try { return ['light', 'dark'].includes(localStorage.getItem('todo-theme')); } catch { return false; }
}

// ── 頂端列 ──────────────────────────────────────────────────────────────

// 需求同步小標籤（放在標題下面）：只用顏色點表示狀態，上次同步時間放在提示文字裡，不佔版面。
function syncPillProps(status) {
  if (!status) return { cls: 'off', text: '需求同步', title: '讀取中…' };
  if (!status.enabled) return { cls: 'off', text: '需求同步未啟用', title: status.disabledReason || '' };
  if (status.lastError) return { cls: 'bad', text: '需求同步失敗', title: `${status.lastError}（按一下重試）` };
  if (status.lastOkAt) {
    const when = new Date(status.lastOkAt);
    return { cls: 'ok', text: '需求同步', title: `上次成功：${when.toLocaleString('zh-TW')}（每 ${status.intervalSeconds} 秒自動同步，按一下立即同步）` };
  }
  return { cls: 'off', text: '需求同步', title: '還沒執行過，按一下立即同步' };
}

// 通知鈴鐺只建一次、之後就地更新數字：通知清單開著時（它貼著這顆鈕），定時更新不會把鈕換掉。
function bellButton() {
  let bell = $('#bell');
  if (!bell) {
    bell = h('button', {
      class: 'icon-btn bell', id: 'bell', type: 'button', title: '通知',
      onClick: (event) => { if (isNotificationsOpen()) closeNotifications(); else openNotifications(event.currentTarget); },
    }, icon('bell'));
  }
  return bell;
}

function updateBell() {
  const bell = $('#bell');
  if (!bell) return;
  bell.querySelector('.bell-badge')?.remove();
  if (state.unread) bell.append(h('span', { class: 'bell-badge' }, state.unread > 99 ? '99+' : String(state.unread)));
  bell.setAttribute('aria-label', state.unread ? `通知（${state.unread} 則未讀）` : '通知');
  bell.title = state.unread ? `${state.unread} 則未讀通知` : '通知';
}

function renderTopbar() {
  const me = state.me;
  const pill = syncPillProps(state.syncStatus);
  const bell = bellButton();
  replace($('#topbar'),
    h('div', { class: 'brand-block' },
      h('div', { class: 'brand' }, '管理部 TODO', h('small', { id: 'brand-board' }, currentBoard() ? currentBoard().title : '')),
      me.canEdit ? h('button', { class: `sync-pill ${pill.cls}`, id: 'sync-pill', type: 'button', title: pill.title, onClick: runSync }, h('span', { class: 'dot' }), icon('sync'), pill.text) : null),
    h('span', { class: 'spacer' }),
    me.canEdit ? null : h('span', { class: 'mode-pill', title: '你可以查看進度，但不能修改' }, '檢視模式'),
    bell,
    h('button', { class: 'icon-btn', type: 'button', title: '個人背景（只有你自己看得到）', 'aria-label': '個人背景', onClick: (event) => openBackgroundPanel(event.currentTarget) }, icon('palette')),
    h('button', { class: 'icon-btn', type: 'button', title: '切換深色／淺色', 'aria-label': '切換深色／淺色', onClick: () => setTheme(currentTheme() === 'dark' ? 'light' : 'dark', true) },
      icon(currentTheme() === 'dark' ? 'sun' : 'moon')),
    me.canEdit ? h('a', { class: 'btn ghost sm', href: '/history', title: '誰在什麼時候做了什麼（只有管理部看得到）' }, icon('clock'), '歷史') : null,
    me.canEdit ? h('a', { class: 'btn ghost sm', href: '/reports', title: '每個月的工作整理與月報底稿（只有管理部看得到）' }, icon('report'), '月報') : null,
    me.canEdit ? h('a', { class: 'btn ghost sm', href: '/learning', title: '管理部知識庫與每日自動學習（只有管理部看得到）' }, icon('bot'), '知識庫') : null,
    h('a', { class: 'btn ghost sm', href: '/portal' }, icon('back'), '返回工具間'),
    h('span', { class: 'who', title: `${me.name}（${me.username}）` }, avatarEl(me.username, me.name), h('span', { class: 'who-name' }, me.name)),
    h('a', { class: 'btn ghost sm', href: '/logout' }, '登出'));
  updateBell();
}

async function loadSyncStatus() {
  if (!state.me.canEdit) return;
  try {
    state.syncStatus = await api.get('/api/sync/status');
    renderTopbar();
  } catch { /* 狀態小標籤失敗不影響看板 */ }
}

async function runSync() {
  const pill = $('#sync-pill');
  if (pill) pill.classList.add('busy');
  try {
    const { result, status } = await api.post('/api/sync/run');
    state.syncStatus = status;
    if (result.skipped) toast(result.error);
    else if (!result.ok) toast(`同步失敗：${result.error}`, 'error');
    else if (result.created || result.updated) toast(`已同步：新增 ${result.created} 張、更新 ${result.updated} 張卡片`);
    else toast('已同步，需求提報系統沒有新的變動');
    await refreshBoard();
    await refreshOpenCard();
  } catch (error) {
    reportError(error);
  }
  renderTopbar();
}

// ── 定時檢查 ────────────────────────────────────────────────────────────

async function poll() {
  if (document.hidden || isDragging()) return;
  ticks += 1;
  try {
    const { revision, unread } = await api.get('/api/board/revision');
    onPolledUnread(unread);
    if (revision !== state.board.revision) {
      await refreshBoard();
      if (isCardOpen()) await refreshOpenCard();
    }
    if (ticks % 4 === 0) loadSyncStatus();
  } catch { /* 暫時連不上，下一輪再試 */ }
}

function startPolling() {
  clearInterval(pollTimer);
  pollTimer = setInterval(poll, POLL_SECONDS * 1000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });
}

// ── 啟動 ────────────────────────────────────────────────────────────────

function updateBrand() {
  const label = $('#brand-board');
  const board = currentBoard();
  if (label) label.textContent = board ? board.title : '';
  const unread = state.unread ? `(${state.unread}) ` : '';
  document.title = board ? `${unread}${board.title}｜管理部 TODO｜AI 工具間` : `${unread}管理部 TODO｜AI 工具間`;
}

// 瀏覽器的上一頁／下一頁：網址（看板與卡片）就是狀態，跟著網址走。
async function onPopState() {
  const route = parseLocation();
  if (route.board && route.board !== currentBoardId() && !route.card) {
    closeCard({ updateUrl: false });
    await switchBoard(route.board, { push: false });
  } else if (route.card) {
    await openCard(route.card);
  } else if (isCardOpen()) {
    closeCard({ updateUrl: false });
  }
  // 看板不存在或沒有權限時畫面會退回別的看板：把網址校正成實際顯示的狀態（只改寫，不新增歷史）。
  if (currentBoardId()) setUrl({ board: currentBoardId(), card: isCardOpen() ? state.card.id : null });
}

async function firstBoard(route, signal) {
  // 想看的看板：網址指定的 > 上次看的；不存在或沒有權限時退回伺服器挑的第一個。
  const wanted = route.board || (route.card ? null : savedBoardId());
  if (wanted) {
    try { return await api.get(`/api/board?boardId=${wanted}`, { signal }); } catch (error) { if (error.status !== 404) throw error; }
  }
  return api.get('/api/board', { signal });
}

async function boot() {
  const route = parseLocation();
  const root = $('#board');
  replace(root, h('p', { class: 'board-empty', role: 'status' }, '載入中…'));
  const signal = AbortSignal.timeout(BOOT_TIMEOUT_MS);
  try {
    const [me, board] = await Promise.all([api.get('/api/me', { signal }), firstBoard(route, signal)]);
    if (!me || !board) throw new Error('伺服器未回傳可讀取的資料');
    state.me = me;
    state.board = board;
  } catch (error) {
    if (error.status !== 401) {
      replace(root, h('div', { class: 'board-empty board-start-error' },
        h('p', { role: 'alert' }, `無法載入看板。${error.message}`),
        h('button', { class: 'btn ghost sm', type: 'button', onClick: boot }, '重新讀取')));
    }
    return;
  }
  if (!hasLocalThemeChoice() && state.me.theme) setTheme(state.me.theme, false);
  state.background = state.me.background;
  applyBackground(state.background);
  mountBoard(root);
  initBoardDnd();
  mountQuickMenu();
  setUnreadHandler(() => { updateBell(); updateBrand(); });
  loadUnread();
  mountModal($('#modal-root'));
  mountBoardBar();
  setBoardLoader(loadBoard);
  on('open-card', openCard);
  on('close-card', () => closeCard({ updateUrl: false }));
  on('board-rendered', updateBrand);
  on('board-fallback', () => { if (currentBoardId()) { rememberBoard(currentBoardId()); setUrl({ board: currentBoardId() }); } });
  renderBoard();
  renderTopbar();
  if (currentBoardId()) { rememberBoard(currentBoardId()); setUrl({ board: currentBoardId(), card: route.card }); }
  startPolling();
  loadSyncStatus();
  if (route.card) openCard(route.card);
  window.addEventListener('popstate', onPopState);
}

boot();
