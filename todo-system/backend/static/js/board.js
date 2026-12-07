// 看板：列表（大卡片）與卡片（小卡片）的畫面、拖曳排序、新增與改名。
// 資料一律來自 state.board；畫面每次整個重畫，輸入到一半的內容（新增卡片／列表的文字）存在 ui 裡不會掉。
import { api } from './api.js';
import { avatarEl } from './avatar.js';
import { boardDateBadges } from './card-dates.js';
import { autoGrow, h, replace } from './dom.js';
import { dueState, shortDate } from './format.js';
import { icon } from './icons.js';
import { isSubmitEnter } from './ime.js';
import { closePopover, isPopoverOpen, openPopover } from './popover.js';
import { boardApiUrl, canEdit, currentBoardId, emit, labelById, state } from './store.js';
import { reportError, toast } from './toast.js';

// quick＝正在「右鍵快速編輯」的卡片（{ id, title }）：卡片變成可以直接改標題的輸入框，旁邊跑出功能選單（見 quick-menu.js）。
const ui = { composerList: null, composerText: '', addingList: false, newListText: '', renamingList: null, renameText: '', quick: null };
// 需求提報系統裡哪些狀態算「還在排程流程中」：離開這些狀態時卡片上會提醒（與後端 mapper.SYNCED_STATUSES 一致）。
export const SYNCED_STATUSES = ['待排程', '已列入排程'];
let drag = null; // { type: 'card' | 'list', id, target? }
let boardEl = null;

export function isDragging() {
  return drag !== null;
}

export function mountBoard(element) {
  boardEl = element;
}

// ── 畫面 ────────────────────────────────────────────────────────────────

function cardBadges(card) {
  const badges = [];
  if (card.source) {
    const status = card.source.status;
    const offSchedule = status && !SYNCED_STATUSES.includes(status);
    const parts = [card.source.ref, card.source.priority, offSchedule ? status : null].filter(Boolean);
    badges.push(
      h('span', { class: `badge source ${offSchedule ? 'warn' : ''}`, title: offSchedule ? `需求提報系統的處理狀態已變更為「${status}」` : '從需求提報系統自動建立' },
        icon('inbox'), parts.join('・')),
    );
  }
  if (card.hasDescription) badges.push(h('span', { class: 'badge', title: '有描述' }, icon('desc')));
  if (card.dueDate) {
    badges.push(h('span', { class: `badge due ${dueState(card.dueDate)}`, title: `到期日 ${card.dueDate}` }, icon('clock'), shortDate(card.dueDate)));
  }
  badges.push(...boardDateBadges(card)); // 其他日期（階段截止、開會、訪談、其他）；到期日在上面照舊
  if (card.checklist.total) {
    const complete = card.checklist.done === card.checklist.total;
    badges.push(h('span', { class: `badge checklist ${complete ? 'complete' : ''}`, title: '待辦清單進度' }, icon('checkbox'), `${card.checklist.done}/${card.checklist.total}`));
  }
  if (card.commentCount) badges.push(h('span', { class: 'badge', title: '留言' }, icon('comment'), card.commentCount));
  if (card.attachmentCount) badges.push(h('span', { class: 'badge', title: '附件' }, icon('clip'), card.attachmentCount));
  return badges;
}

// 卡片左邊的圓形核取：管理部點一下就標示完成／取消完成；一般同仁看得到狀態但不能改。
function doneMark(card) {
  if (!canEdit()) return card.done ? h('span', { class: 'card-check on static', role: 'img', 'aria-label': '已完成', title: '已完成' }, icon('check')) : null;
  return h('button', {
    class: `card-check ${card.done ? 'on' : ''}`, type: 'button', role: 'checkbox', 'aria-checked': String(card.done),
    'aria-label': card.done ? `取消完成「${card.title}」` : `將「${card.title}」標示為完成`, title: card.done ? '取消完成' : '標示為完成',
    // 點核取不要打開卡片，也不要開始拖曳。
    onClick: (event) => { event.stopPropagation(); setCardDone(card.id, !card.done); },
    onMousedown: (event) => event.stopPropagation(),
    onKeydown: (event) => event.stopPropagation(),
  }, card.done ? icon('check') : null);
}

function cardLabelsRow(card) {
  const labels = card.labelIds.map(labelById).filter(Boolean);
  return labels.length ? h('div', { class: 'card-labels' }, labels.map((label) => h('span', { class: `chip ${label.color}`, title: label.name }, label.name))) : null;
}

// 右鍵快速編輯中的卡片：標題直接變成輸入框（Enter 或「儲存」存檔，Esc 取消），功能選單在旁邊（quick-menu.js）。
function quickEditEl(card) {
  const textarea = h('textarea', {
    class: 'textarea quick-title', rows: 3, maxlength: 200, 'aria-label': '卡片標題', 'data-quick': card.id,
    onInput: (event) => { ui.quick.title = event.target.value; autoGrow(event.target); },
    onKeydown: (event) => {
      if (isSubmitEnter(event)) { event.preventDefault(); saveQuick(); }
      else if (event.key === 'Escape') { event.preventDefault(); closeQuick(); }
    },
  });
  textarea.value = ui.quick.title;
  requestAnimationFrame(() => autoGrow(textarea));
  return h('article', { class: 'card quick-editing', dataset: { id: card.id }, 'aria-label': `編輯「${card.title}」` },
    cardLabelsRow(card), textarea,
    h('div', { class: 'quick-actions' }, h('button', { class: 'btn primary sm', type: 'button', onClick: saveQuick }, '儲存')));
}

function cardEl(card) {
  if (ui.quick && ui.quick.id === card.id && canEdit()) return quickEditEl(card);
  const members = card.members.slice(0, 4);
  const el = h('article', {
    class: `card ${canEdit() ? 'can-edit' : ''} ${card.done ? 'done' : ''}`,
    tabIndex: 0,
    role: 'button',
    'aria-label': card.title,
    draggable: canEdit(),
    dataset: { id: card.id },
    onClick: () => emit('open-card', card.id),
    // 管理部按右鍵：卡片變成快速編輯，旁邊跑出功能選單。一般同仁沒有可用的功能，維持瀏覽器原本的右鍵選單。
    onContextmenu: (event) => {
      if (!canEdit() || event.target.closest('a')) return;
      event.preventDefault();
      openQuick(card);
    },
    onKeydown: (event) => {
      if (event.target !== el) return;
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        emit('open-card', card.id);
      }
    },
  },
  cardLabelsRow(card),
  h('div', { class: 'card-head' }, doneMark(card), h('div', { class: 'card-title' }, card.title)),
  h('div', { class: 'card-badges' }, cardBadges(card)),
  members.length ? h('div', { class: 'card-members' }, members.map((person) => avatarEl(person.username, person.name)), card.members.length > 4 ? h('span', { class: 'avatar system' }, `+${card.members.length - 4}`) : null) : null);
  if (canEdit()) {
    el.addEventListener('dragstart', (event) => {
      drag = { type: 'card', id: card.id };
      event.dataTransfer.effectAllowed = 'move';
      event.dataTransfer.setData('text/plain', String(card.id));
      requestAnimationFrame(() => el.classList.add('dragging'));
    });
    el.addEventListener('dragend', endDrag);
  }
  return el;
}

function composerEl(list) {
  const textarea = h('textarea', {
    class: 'textarea', placeholder: '輸入卡片標題…（Enter 新增，Esc 取消）', maxlength: 200, rows: 2, 'data-composer': list.id,
    onInput: (event) => { ui.composerText = event.target.value; },
    onKeydown: (event) => {
      if (isSubmitEnter(event)) {
        event.preventDefault();
        submitCard(list.id);
      } else if (event.key === 'Escape') {
        event.preventDefault();
        ui.composerList = null;
        ui.composerText = '';
        renderBoard();
      }
    },
  });
  textarea.value = ui.composerText;
  return h('div', { class: 'composer' }, textarea,
    h('div', { class: 'composer-actions' },
      h('button', { class: 'btn primary sm', type: 'button', onClick: () => submitCard(list.id) }, '新增卡片'),
      h('button', { class: 'icon-btn', type: 'button', 'aria-label': '取消', onClick: () => { ui.composerList = null; ui.composerText = ''; renderBoard(); } }, icon('x'))));
}

function listMenu(anchor, list) {
  openPopover(anchor, '列表', (el, ctx) => {
    const isSystem = Boolean(list.systemKey);
    const blocked = isSystem ? '這是系統使用的列表（需求提報同步或工具間助理代送會把卡片放在這裡），不能刪除' : (list.cards.length ? '列表裡還有卡片，請先移走或刪除' : '');
    el.append(
      h('div', { class: 'pop-list' },
        h('button', { class: 'btn', type: 'button', onClick: () => { ctx.close(); ui.renamingList = list.id; ui.renameText = list.title; renderBoard(); } }, icon('edit'), '重新命名'),
        h('button', { class: 'btn danger', type: 'button', disabled: Boolean(blocked), title: blocked, onClick: async () => {
          ctx.close();
          if (!confirm(`確定刪除列表「${list.title}」嗎？`)) return;
          try { state.board = await api.del(`/api/lists/${list.id}`); renderBoard(); } catch (error) { reportError(error); }
        } }, icon('trash'), '刪除列表'),
        blocked ? h('p', { class: 'muted', style: { margin: '4px 2px', fontSize: '12px' } }, blocked) : null),
    );
  }, { width: 240 });
}

function listHeadEl(list, element) {
  if (ui.renamingList === list.id) {
    const input = h('input', {
      class: 'input list-title-input', maxlength: 60, 'data-rename': list.id,
      onInput: (event) => { ui.renameText = event.target.value; },
      onKeydown: (event) => {
        if (isSubmitEnter(event)) { event.preventDefault(); commitRename(list); }
        else if (event.key === 'Escape') { event.preventDefault(); ui.renamingList = null; renderBoard(); }
      },
      onBlur: () => commitRename(list),
    });
    input.value = ui.renameText;
    return h('div', { class: 'list-head' }, input);
  }
  const head = h('div', { class: 'list-head', draggable: canEdit() },
    h('h2', { class: 'list-title' }, list.title),
    h('span', { class: 'list-count' }, list.cards.length),
    canEdit() ? h('button', { class: 'icon-btn', type: 'button', 'aria-label': `「${list.title}」列表選單`, onClick: (event) => listMenu(event.currentTarget, list) }, icon('dots')) : null);
  if (canEdit()) {
    head.addEventListener('dragstart', (event) => {
      drag = { type: 'list', id: list.id };
      event.dataTransfer.effectAllowed = 'move';
      event.dataTransfer.setData('text/plain', String(list.id));
      requestAnimationFrame(() => element.classList.add('dragging'));
    });
    head.addEventListener('dragend', endDrag);
  }
  return head;
}

function listEl(list) {
  const body = h('div', { class: 'list-body', dataset: { id: list.id } },
    list.cards.map(cardEl),
    list.cards.length ? null : h('div', { class: 'list-empty' }, canEdit() ? '還沒有卡片' : '目前沒有項目'));
  if (canEdit()) wireCardDrop(body, list);
  const el = h('section', { class: `list ${canEdit() ? 'can-edit' : ''}`, dataset: { id: list.id }, 'aria-label': list.title });
  el.append(listHeadEl(list, el), body);
  if (canEdit()) {
    el.append(ui.composerList === list.id
      ? composerEl(list)
      : h('div', { class: 'list-foot' },
        h('button', { class: 'add-card-btn', type: 'button', onClick: () => { ui.composerList = list.id; ui.composerText = ''; renderBoard(); } }, icon('plus'), '新增卡片')));
  }
  return el;
}

function addListEl() {
  if (!canEdit()) return null;
  if (!ui.addingList) {
    return h('div', { class: 'add-list' }, h('button', { class: 'btn add-list-btn', type: 'button', onClick: () => { ui.addingList = true; ui.newListText = ''; renderBoard(); } }, icon('plus'), '新增列表'));
  }
  const input = h('input', {
    class: 'input', maxlength: 60, placeholder: '輸入列表名稱…', 'data-new-list': 1,
    onInput: (event) => { ui.newListText = event.target.value; },
    onKeydown: (event) => {
      if (isSubmitEnter(event)) { event.preventDefault(); submitList(); }
      else if (event.key === 'Escape') { event.preventDefault(); ui.addingList = false; renderBoard(); }
    },
  });
  input.value = ui.newListText;
  return h('div', { class: 'add-list' }, h('div', { class: 'composer' }, input,
    h('div', { class: 'composer-actions', style: { marginTop: '8px' } },
      h('button', { class: 'btn primary sm', type: 'button', onClick: submitList }, '新增列表'),
      h('button', { class: 'icon-btn', type: 'button', 'aria-label': '取消', onClick: () => { ui.addingList = false; renderBoard(); } }, icon('x')))));
}

export function renderBoard() {
  if (!boardEl || !state.board) return;
  const scrollLeft = boardEl.scrollLeft;
  const scrollTops = new Map([...boardEl.querySelectorAll('.list-body')].map((body) => [body.dataset.id, body.scrollTop]));
  if (state.board.boardId === null) {
    replace(boardEl, h('p', { class: 'board-empty' }, '目前沒有開放給你的看板。'));
  } else {
    const hint = canEdit() && !state.board.lists.length && !ui.addingList
      ? h('p', { class: 'board-hint' }, '這個看板還沒有列表。先新增幾個列表吧，例如「待討論」「進行中」「已完成」。') : null;
    replace(boardEl, state.board.lists.map(listEl), hint, addListEl());
  }
  boardEl.scrollLeft = scrollLeft;
  boardEl.querySelectorAll('.list-body').forEach((body) => { body.scrollTop = scrollTops.get(body.dataset.id) || 0; });
  boardEl.classList.toggle('can-edit', canEdit());
  const focusTarget = boardEl.querySelector('[data-composer], [data-rename], [data-new-list], [data-quick]');
  if (focusTarget && document.activeElement === document.body && !isPopoverOpen()) {
    focusTarget.focus();
    const end = focusTarget.value.length;
    if (focusTarget.setSelectionRange) focusTarget.setSelectionRange(end, end);
  }
  emit('board-rendered');
}

// ── 新增與改名 ──────────────────────────────────────────────────────────

async function submitCard(listId) {
  const title = ui.composerText.trim();
  if (!title) return;
  ui.composerText = '';
  try {
    await api.post('/api/cards', { listId, title });
    state.board = await api.get(boardApiUrl());
    ui.composerList = null; // 新增完就收合回「新增卡片」按鈕（要連續新增再點一次）
  } catch (error) {
    ui.composerText = title; // 失敗時保留輸入的內容，讓使用者可以再試
    reportError(error);
  }
  renderBoard();
}

async function submitList() {
  const title = ui.newListText.trim();
  if (!title) { ui.addingList = false; renderBoard(); return; }
  try {
    state.board = await api.post('/api/lists', { boardId: currentBoardId(), title });
    ui.addingList = false;
    ui.newListText = '';
  } catch (error) {
    reportError(error);
  }
  renderBoard();
  boardEl.scrollLeft = boardEl.scrollWidth;
}

async function commitRename(list) {
  if (ui.renamingList !== list.id) return;
  const title = ui.renameText.trim();
  ui.renamingList = null;
  if (title && title !== list.title) {
    try { state.board = await api.patch(`/api/lists/${list.id}`, { title }); } catch (error) { reportError(error); }
  }
  renderBoard();
}

// ── 卡片的快速操作（核取完成、右鍵快速編輯、刪除）────────────────────────

export function findCard(cardId) {
  for (const list of state.board.lists) {
    const card = list.cards.find((item) => item.id === cardId);
    if (card) return card;
  }
  return null;
}

// 標示完成／取消完成：先立刻改畫面，失敗再還原。
export async function setCardDone(cardId, done) {
  const card = findCard(cardId);
  if (card) { card.done = done; renderBoard(); }
  try {
    await api.patch(`/api/cards/${cardId}`, { done });
    emit('card-changed', cardId);
  } catch (error) {
    reportError(error);
  }
  await refreshBoard();
}

// 刪除一張卡片（先確認）；成功回傳 true。從需求提報系統自動建立的卡片，刪除後同步不會再把它長回來。
export async function deleteCardFlow(card) {
  const fromRequest = card.source
    ? '\n\n這張卡片是從需求提報系統自動建立的：刪除後，在該需求離開「待排程」與「已列入排程」之前，不會再自動建立。'
    : '';
  if (!confirm(`確定刪除卡片「${card.title}」嗎？\n\n卡片的留言、待辦清單與附件都會一併刪除，無法復原。${fromRequest}`)) return false;
  try {
    state.board = await api.del(`/api/cards/${card.id}`);
    if (ui.quick && ui.quick.id === card.id) ui.quick = null;
    renderBoard();
    toast('已刪除卡片');
    return true;
  } catch (error) {
    reportError(error);
    if (error.status === 404) refreshBoard();
    return false;
  }
}

export const getQuick = () => ui.quick;

export function openQuick(card) {
  closePopover();
  ui.quick = { id: card.id, title: card.title };
  renderBoard();
  const textarea = boardEl && boardEl.querySelector('[data-quick]');
  if (textarea) { textarea.focus(); textarea.select(); }
}

export function closeQuick() {
  if (!ui.quick) return;
  ui.quick = null;
  closePopover();
  renderBoard();
}

async function saveQuick() {
  if (!ui.quick) return;
  const { id, title } = ui.quick;
  const card = findCard(id);
  const value = title.trim();
  if (!value || !card || value === card.title) { closeQuick(); return; }
  try {
    await api.patch(`/api/cards/${id}`, { title: value });
    emit('card-changed', id);
  } catch (error) {
    reportError(error);
    return; // 失敗時留在編輯狀態，標題不會掉
  }
  ui.quick = null;
  closePopover();
  await refreshBoard();
}

// 從小卡片的功能選單開標籤／成員／日期小視窗時用的「目標」：卡片還沒有打開，資料來自看板上的摘要，
// 每次操作後用伺服器回傳的完整卡片更新，並同步看板。介面跟卡片視窗那一邊（card-popovers.js 的 modalTarget）一樣。
export function boardTarget(summary) {
  let card = { id: summary.id, labelIds: [...summary.labelIds], members: [...summary.members], dueDate: summary.dueDate, dates: [...(summary.dates || [])], done: summary.done };
  return {
    get id() { return summary.id; },
    card: () => card,
    async run(action) {
      try {
        const result = await action();
        if (result && Array.isArray(result.checklists)) card = result;
        emit('card-changed', summary.id);
        await refreshBoard();
        return result;
      } catch (error) {
        reportError(error);
        return null;
      }
    },
  };
}

// 快速編輯中：點到卡片、功能選單與小視窗以外的地方，或按 Esc，就結束快速編輯。
function wireQuickDismiss() {
  document.addEventListener('mousedown', (event) => {
    if (!ui.quick || event.target.closest('.card.quick-editing, .quick-menu, .popover')) return;
    closeQuick();
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && ui.quick && !isPopoverOpen() && !event.defaultPrevented) { event.preventDefault(); closeQuick(); }
  });
}

// ── 拖曳 ────────────────────────────────────────────────────────────────

function indicator(vertical = false) {
  return h('div', { class: `drop-indicator ${vertical ? 'vertical' : ''}`, dataset: { indicator: 1 } });
}

function clearIndicators() {
  document.querySelectorAll('[data-indicator]').forEach((node) => node.remove());
  document.querySelectorAll('.list-body.drop-target').forEach((node) => node.classList.remove('drop-target'));
}

function endDrag() {
  drag = null;
  clearIndicators();
  document.querySelectorAll('.dragging').forEach((node) => node.classList.remove('dragging'));
}

function wireCardDrop(body, list) {
  body.addEventListener('dragover', (event) => {
    if (!drag || drag.type !== 'card') return;
    event.preventDefault();
    event.dataTransfer.dropEffect = 'move';
    const cards = [...body.querySelectorAll('.card:not(.dragging)')];
    let index = cards.length;
    for (let i = 0; i < cards.length; i += 1) {
      const rect = cards[i].getBoundingClientRect();
      if (event.clientY < rect.top + rect.height / 2) { index = i; break; }
    }
    clearIndicators();
    body.classList.add('drop-target');
    body.insertBefore(indicator(), cards[index] || null);
    drag.target = { listId: list.id, index };
  });
  body.addEventListener('dragleave', (event) => {
    if (!body.contains(event.relatedTarget)) clearIndicators();
  });
  body.addEventListener('drop', (event) => {
    if (!drag || drag.type !== 'card' || !drag.target) return;
    event.preventDefault();
    const { id, target } = drag;
    endDrag();
    moveCard(id, target.listId, target.index);
  });
}

function wireListDrop() {
  boardEl.addEventListener('dragover', (event) => {
    if (!drag || drag.type !== 'list') return;
    event.preventDefault();
    const lists = [...boardEl.querySelectorAll('.list:not(.dragging)')];
    let index = lists.length;
    for (let i = 0; i < lists.length; i += 1) {
      const rect = lists[i].getBoundingClientRect();
      if (event.clientX < rect.left + rect.width / 2) { index = i; break; }
    }
    clearIndicators();
    boardEl.insertBefore(indicator(true), lists[index] || boardEl.querySelector('.add-list'));
    drag.target = { index };
  });
  boardEl.addEventListener('drop', (event) => {
    if (!drag || drag.type !== 'list' || !drag.target) return;
    event.preventDefault();
    const { id, target } = drag;
    endDrag();
    moveList(id, target.index);
  });
}

export function initBoardDnd() {
  wireListDrop();
  wireQuickDismiss();
}

async function moveCard(cardId, listId, index) {
  const before = structuredClone(state.board);
  let moved = null;
  for (const list of state.board.lists) {
    const position = list.cards.findIndex((card) => card.id === cardId);
    if (position >= 0) { [moved] = list.cards.splice(position, 1); break; }
  }
  const target = state.board.lists.find((list) => list.id === listId);
  if (!moved || !target) { state.board = before; return; }
  target.cards.splice(Math.min(index, target.cards.length), 0, moved);
  renderBoard();
  try {
    state.board = await api.post(`/api/cards/${cardId}/move`, { listId, index });
  } catch (error) {
    state.board = before;
    reportError(error);
    try { state.board = await api.get(boardApiUrl()); } catch { /* 下次輪詢會再補上 */ }
  }
  renderBoard();
  emit('board-changed');
}

async function moveList(listId, index) {
  const before = structuredClone(state.board);
  const position = state.board.lists.findIndex((list) => list.id === listId);
  if (position < 0) return;
  const [moved] = state.board.lists.splice(position, 1);
  state.board.lists.splice(Math.min(index, state.board.lists.length), 0, moved);
  renderBoard();
  try {
    state.board = await api.post(`/api/lists/${listId}/move`, { index });
  } catch (error) {
    state.board = before;
    reportError(error);
  }
  renderBoard();
}

export function resetBoardUi() {
  Object.assign(ui, { composerList: null, composerText: '', addingList: false, newListText: '', renamingList: null, renameText: '', quick: null });
  if (boardEl) boardEl.scrollLeft = 0;
}

// 切換到另一個看板（boardId 為 null＝伺服器挑第一個看得到的）；回傳是否成功。
export async function loadBoard(boardId) {
  try {
    state.board = await api.get(boardApiUrl(boardId));
  } catch (error) {
    reportError(error);
    return false;
  }
  resetBoardUi();
  renderBoard();
  emit('board-changed');
  return true;
}

export async function refreshBoard() {
  try {
    state.board = await api.get(boardApiUrl());
    renderBoard();
    emit('board-changed');
  } catch (error) {
    if (error.status === 404) {
      // 正在看的看板被刪掉，或管理部把它改成不對一般同仁開放：退回第一個看得到的看板。
      toast('這個看板已被刪除，或已不再開放給你，已切換到其他看板', 'error');
      if (await loadBoard(null)) emit('board-fallback');
      return;
    }
    reportError(error);
  }
}
