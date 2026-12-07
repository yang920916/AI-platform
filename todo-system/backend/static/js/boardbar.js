// 懸浮切換列：浮在畫面下方中央，每個看板一個分頁，點了就換成那個看板（每個看板是獨立的一頁，有自己的網址）。
// 管理部（canEdit）另外有「新增看板」與「目前看板的設定」（改名、誰看得到、左右移動、刪除）。
import { api } from './api.js';
import { loadBoard, renderBoard, resetBoardUi } from './board.js';
import { $, h, replace } from './dom.js';
import { icon } from './icons.js';
import { isSubmitEnter } from './ime.js';
import { openPopover } from './popover.js';
import { rememberBoard, setUrl } from './route.js';
import { canEdit, currentBoard, currentBoardId, emit, on, state } from './store.js';
import { reportError } from './toast.js';

const VISIBILITY = {
  admin: { label: '僅管理部', icon: 'lock', hint: '只有管理部（TODO:admin）看得到，適合開會、議程、內部事務。' },
  all: { label: '全公司', icon: 'user', hint: '所有有管理部 TODO 權限的同仁都看得到（唯讀）。' },
};

// 換到另一個看板。push＝加進瀏覽器歷史（上一頁會回到前一個看板）。
export async function switchBoard(id, { push = true } = {}) {
  if (id === currentBoardId()) return;
  emit('close-card');
  if (await loadBoard(id)) {
    rememberBoard(id);
    if (push) setUrl({ board: id }, { push: true });
  } else {
    setUrl({ board: currentBoardId() });
  }
}

// 管理部新增／修改看板後，用回傳的看板直接更新畫面。
function adopt(payload, { navigate = false } = {}) {
  const changedBoard = payload.boardId !== currentBoardId();
  state.board = payload;
  if (changedBoard) resetBoardUi();
  renderBoard();
  if (navigate && payload.boardId) {
    rememberBoard(payload.boardId);
    setUrl({ board: payload.boardId }, { push: true });
  }
}

function visibilityPicker(current, onPick) {
  return h('div', { class: 'visibility-picker', role: 'radiogroup', 'aria-label': '誰看得到這個看板' },
    Object.entries(VISIBILITY).map(([value, info]) => h('button', {
      class: `visibility-option ${current === value ? 'selected' : ''}`, type: 'button', role: 'radio', 'aria-checked': String(current === value),
      onClick: () => onPick(value),
    }, icon(info.icon), h('span', null, h('b', null, info.label), h('small', null, info.hint)))));
}

function openAddBoard(anchor) {
  const form = { title: '', visibility: 'admin' };
  openPopover(anchor, '新增看板', (el, ctx) => {
    const create = async () => {
      const title = form.title.trim();
      if (!title) return;
      try {
        adopt(await api.post('/api/boards', { title, visibility: form.visibility }), { navigate: true });
        ctx.close();
      } catch (error) { reportError(error); }
    };
    const input = h('input', {
      class: 'input', maxlength: 60, placeholder: '看板名稱，例如：開會與議程', 'aria-label': '看板名稱',
      onInput: (event) => { form.title = event.target.value; },
      onKeydown: (event) => { if (isSubmitEnter(event)) { event.preventDefault(); create(); } },
    });
    input.value = form.title;
    el.append(input, h('p', { class: 'section-label', style: { margin: '12px 0 6px' } }, '誰看得到'),
      visibilityPicker(form.visibility, (value) => { form.visibility = value; ctx.rerender(); }),
      h('div', { class: 'pop-actions' }, h('button', { class: 'btn primary sm', type: 'button', onClick: create }, '建立看板')));
  }, { width: 340 });
}

function openBoardMenu(anchor) {
  const board = currentBoard();
  if (!board) return;
  const form = { title: board.title };
  openPopover(anchor, '看板設定', (el, ctx) => {
    const current = currentBoard();
    if (!current) { ctx.close(); return; }
    const position = state.board.boards.findIndex((item) => item.id === current.id);
    const hasSystemList = state.board.lists.some((item) => item.systemKey);
    const blocked = hasSystemList
      ? '這個看板有系統使用的列表（需求提報同步或工具間助理代送會把卡片放在這裡），不能刪除；可以改名。'
      : (current.cardCount ? '看板裡還有卡片，請先刪除卡片再刪除看板。' : '');
    const apply = async (action) => {
      try { adopt(await action()); ctx.rerender(); } catch (error) { reportError(error); }
    };
    const save = () => {
      const title = form.title.trim();
      if (title && title !== current.title) apply(() => api.patch(`/api/boards/${current.id}`, { title }));
    };
    const input = h('input', {
      class: 'input', maxlength: 60, 'aria-label': '看板名稱',
      onInput: (event) => { form.title = event.target.value; },
      onKeydown: (event) => { if (isSubmitEnter(event)) { event.preventDefault(); save(); } },
    });
    input.value = form.title;
    el.append(
      h('div', { class: 'pop-actions', style: { marginTop: 0 } }, input, h('button', { class: 'btn sm', type: 'button', onClick: save }, '改名')),
      h('p', { class: 'section-label', style: { margin: '12px 0 6px' } }, '誰看得到'),
      visibilityPicker(current.visibility, (value) => {
        if (value !== current.visibility) apply(() => api.patch(`/api/boards/${current.id}`, { visibility: value }));
      }),
      // 順序與刪除放在同一列：← 往左移　往右移 →｜🗑 刪除看板（不能刪的原因放在按鈕的提示文字，不佔版面）。
      h('div', { class: 'board-menu-row' },
        h('button', { class: 'btn sm', type: 'button', disabled: position <= 0, onClick: () => apply(() => api.post(`/api/boards/${current.id}/move`, { index: position - 1 })) }, icon('back'), '往左移'),
        h('button', { class: 'btn sm', type: 'button', disabled: position >= state.board.boards.length - 1, onClick: () => apply(() => api.post(`/api/boards/${current.id}/move`, { index: position + 1 })) }, '往右移', icon('forward')),
        h('span', { class: 'vsep', 'aria-hidden': 'true' }),
        h('button', {
          class: 'btn danger sm', type: 'button', disabled: Boolean(blocked), title: blocked || '刪除這個看板', 'aria-label': blocked ? `刪除看板（不能刪除：${blocked}）` : '刪除看板',
          onClick: async () => {
            if (!confirm(`確定刪除看板「${current.title}」嗎？它的列表與標籤會一併刪除。`)) return;
            try { adopt(await api.del(`/api/boards/${current.id}`), { navigate: true }); ctx.close(); } catch (error) { reportError(error); }
          },
        }, icon('trash'), '刪除看板')));
  }, { width: 340 });
}

function tabEl(board) {
  const active = board.id === currentBoardId();
  const info = VISIBILITY[board.visibility] || VISIBILITY.all;
  return h('button', {
    class: `boardtab ${active ? 'active' : ''}`, type: 'button', role: 'tab', 'aria-selected': String(active), tabIndex: active ? 0 : -1,
    title: canEdit() ? `${board.title}（${info.label}）` : board.title,
    dataset: { id: board.id },
    onClick: () => switchBoard(board.id),
  }, canEdit() && board.visibility === 'admin' ? icon('lock', 'boardtab-lock') : null,
  h('span', { class: 'boardtab-title' }, board.title),
  h('span', { class: 'boardtab-count' }, board.cardCount));
}

export function renderBoardBar() {
  const root = $('#boardbar');
  if (!root || !state.board) return;
  const boards = state.board.boards;
  // 一般使用者只有一個看板可看時沒有東西可切換，不顯示切換列。
  if (!canEdit() && boards.length <= 1) {
    root.hidden = true;
    replace(root);
    return;
  }
  root.hidden = false;
  const tabs = h('div', {
    class: 'boardbar-tabs', role: 'tablist', 'aria-label': '看板',
    onKeydown: (event) => {
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      const index = boards.findIndex((board) => board.id === currentBoardId());
      const next = boards[index + (event.key === 'ArrowRight' ? 1 : -1)];
      if (next) { event.preventDefault(); switchBoard(next.id).then(() => $(`.boardtab[data-id="${next.id}"]`)?.focus()); }
    },
  }, boards.map(tabEl));
  // 「系統板」是固定的頁籤（不是看板，不參與改名、排序、可見性與刪除）：只有管理部看得到，點了到 /systems。
  replace(root, h('nav', { class: 'boardbar', 'aria-label': '切換看板' }, tabs,
    canEdit() ? h('span', { class: 'boardbar-sep' }) : null,
    canEdit() ? h('a', { class: 'boardtab boardtab-fixed', href: '/systems', title: '系統板：各系統現在做到哪、還剩什麼（不是看板）' }, icon('server', 'boardtab-lock'), h('span', { class: 'boardtab-title' }, '系統板')) : null,
    canEdit() ? h('span', { class: 'boardbar-sep' }) : null,
    canEdit() ? h('button', { class: 'boardbar-btn', type: 'button', title: '新增看板', 'aria-label': '新增看板', onClick: (event) => openAddBoard(event.currentTarget) }, icon('plus')) : null,
    canEdit() && currentBoard() ? h('button', { class: 'boardbar-btn', type: 'button', title: '目前看板的設定', 'aria-label': '目前看板的設定', onClick: (event) => openBoardMenu(event.currentTarget) }, icon('dots')) : null));
  const active = root.querySelector('.boardtab.active');
  if (active && active.scrollIntoView) active.scrollIntoView({ inline: 'center', block: 'nearest' });
}

export function mountBoardBar() {
  on('board-rendered', renderBoardBar);
}
