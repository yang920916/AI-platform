// 管理部在看板上對小卡片按右鍵時，卡片旁邊的功能選單（卡片本身變成可直接改標題的輸入框，見 board.js 的 quickEditEl）。
// 功能：開啟卡片、編輯標籤、編輯成員、編輯日期、移動、標示完成、刪除。
// 標籤／成員／日期用卡片視窗同一套小視窗（card-popovers.js），只是目標換成看板上的卡片（boardTarget）。
import { api } from './api.js';
import { boardTarget, closeQuick, deleteCardFlow, findCard, getQuick, renderBoard, setCardDone } from './board.js';
import { openDate, openLabels, openMembers } from './card-popovers.js';
import { h } from './dom.js';
import { icon } from './icons.js';
import { openPopover } from './popover.js';
import { canEdit, emit, on, state } from './store.js';
import { reportError } from './toast.js';

let menu = null;

// 選單項目點下去後會被重畫掉，小視窗要貼著「當時的位置」，所以用一個只記位置的假錨點。
function virtualAnchor(element) {
  const rect = element.getBoundingClientRect();
  return { getBoundingClientRect: () => rect, contains: () => false };
}

function listOf(cardId) {
  return state.board.lists.find((list) => list.cards.some((card) => card.id === cardId));
}

function openMove(anchor, summary) {
  const current = listOf(summary.id);
  const form = { listId: current ? current.id : state.board.lists[0].id, index: null };
  openPopover(anchor, '移動卡片', (el, ctx) => {
    const targetList = state.board.lists.find((list) => list.id === form.listId);
    const others = targetList.cards.filter((card) => card.id !== summary.id); // 目標列表上除了這張以外的卡片
    const sameList = current && current.id === form.listId;
    // 位置：同一個列表預設是原本的位置，換列表預設放最下面。
    const wanted = form.index === null ? (sameList ? targetList.cards.findIndex((card) => card.id === summary.id) : others.length) : form.index;
    const index = Math.min(Math.max(wanted, 0), others.length);
    form.index = index;
    const listSelect = h('select', {
      class: 'select', 'aria-label': '移到哪個列表',
      onChange: (event) => { form.listId = Number(event.target.value); form.index = null; ctx.rerender(); },
    }, state.board.lists.map((list) => h('option', { value: list.id, selected: list.id === form.listId }, list.title)));
    const positionSelect = h('select', { class: 'select', 'aria-label': '放在第幾個', onChange: (event) => { form.index = Number(event.target.value); } },
      Array.from({ length: others.length + 1 }, (_, position) => h('option', { value: position, selected: position === index },
        position === 0 ? '第 1 個（最上面）' : position === others.length ? `第 ${position + 1} 個（最下面）` : `第 ${position + 1} 個`)));
    const move = async () => {
      try {
        state.board = await api.post(`/api/cards/${summary.id}/move`, { listId: form.listId, index: form.index });
        ctx.close();
        closeQuick();
        emit('card-changed', summary.id);
      } catch (error) { reportError(error); }
    };
    el.append(
      h('p', { class: 'section-label', style: { margin: '2px 0 4px' } }, '列表'), listSelect,
      h('p', { class: 'section-label', style: { margin: '10px 0 4px' } }, '位置'), positionSelect,
      h('div', { class: 'pop-actions' }, h('button', { class: 'btn primary sm', type: 'button', onClick: move }, '移動'),
        h('button', { class: 'btn ghost sm', type: 'button', onClick: ctx.close }, '取消')));
  }, { width: 300 });
}

function item(iconName, text, onClick, extra = '') {
  return h('button', { class: `quick-item ${extra}`.trim(), type: 'button', role: 'menuitem', onClick: (event) => onClick(event.currentTarget) }, icon(iconName), text);
}

export function placeQuickMenu() {
  const cardEl = document.querySelector('.card.quick-editing');
  if (!menu || !cardEl) return;
  const rect = cardEl.getBoundingClientRect();
  const width = menu.offsetWidth;
  const height = menu.offsetHeight;
  let left = rect.right + 8;
  if (left + width > window.innerWidth - 8) left = Math.max(8, rect.left - width - 8);
  const top = Math.max(8, Math.min(rect.top, window.innerHeight - height - 8));
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
}

export function syncQuickMenu() {
  if (menu) { menu.remove(); menu = null; }
  const quick = getQuick();
  if (!quick || !canEdit()) return;
  const summary = findCard(quick.id);
  if (!summary || !document.querySelector('.card.quick-editing')) return;
  const target = boardTarget(summary);
  menu = h('div', { class: 'quick-menu', role: 'menu', 'aria-label': '卡片功能' },
    item('desc', '開啟卡片', () => { closeQuick(); emit('open-card', summary.id); }),
    item('tag', '編輯標籤', (button) => openLabels(virtualAnchor(button), target)),
    item('user', '編輯成員', (button) => openMembers(virtualAnchor(button), target)),
    item('clock', '編輯日期', (button) => openDate(virtualAnchor(button), target)),
    item('move', '移動', (button) => openMove(virtualAnchor(button), summary)),
    item('checkbox', summary.done ? '取消完成' : '標示完成', () => { closeQuick(); setCardDone(summary.id, !summary.done); }),
    item('trash', '刪除', async () => { if (await deleteCardFlow(summary)) renderBoard(); }, 'danger'));
  document.body.append(menu);
  placeQuickMenu();
}

export function mountQuickMenu() {
  on('board-rendered', syncQuickMenu);
  window.addEventListener('resize', placeQuickMenu);
  document.addEventListener('scroll', placeQuickMenu, true);
}
