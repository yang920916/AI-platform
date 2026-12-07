// 卡片視窗：標題、標籤、日期、成員、描述、待辦清單、附件、需求資訊，右邊留言與活動。
// 管理部（canEdit）看得到所有編輯按鈕；一般使用者看到同樣的畫面，但全部唯讀。
import { api } from './api.js';
import { attachmentsSection, pickFiles, uploadFiles } from './card-attachments.js';
import { checklistsSection } from './card-checklists.js';
import { editingFocusKey, patchCard, rerender, resetDrafts, setHandlers, ui } from './card-context.js';
import { descriptionSection } from './card-description.js';
import { feedSection } from './card-feed.js';
import { openChecklistAdd, openDate, openLabels, openMembers } from './card-popovers.js';
import { datesSection } from './card-dates.js';
import { sourceSection } from './card-source.js';
import { avatarEl } from './avatar.js';
import { autoGrow, h, replace } from './dom.js';
import { dueState, formatDate, formatDateTime } from './format.js';
import { icon } from './icons.js';
import { isSubmitEnter } from './ime.js';
import { closePopover, isPopoverOpen } from './popover.js';
import { canEdit, currentBoardId, labelById, on, state } from './store.js';
import { setUrl } from './route.js';
import { deleteCardFlow, refreshBoard } from './board.js';
import { reportError } from './toast.js';

let root = null;
// 開卡片時，如果它在另一個看板上，要先切過去（由 main.js 注入，避免跟看板切換列互相引用）。
let boardLoader = null;

export function setBoardLoader(loader) {
  boardLoader = loader;
}

export function mountModal(element) {
  root = element;
  setHandlers(render, closeCard);
  // 看板上的快速操作（右鍵選單、核取完成…）改了這張卡片：重新讀一次，畫面才不會顯示舊的內容。
  on('card-changed', (id) => { if (state.card && state.card.id === id) refreshOpenCard(); });
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape' || !state.card || isPopoverOpen()) return;
    const { tagName, type, value } = event.target;
    // 有自己處理 Esc 的輸入框（標題、Markdown 編輯器、清單改名…）會先攔下，不會走到這裡。走到這裡的欄位：
    // 勾選框、下拉選單、空的輸入框，Esc 就是關閉卡片；有輸入到一半的文字就不動，避免一按 Esc 就掉字。
    const typing = (tagName === 'TEXTAREA' || (tagName === 'INPUT' && !['checkbox', 'radio', 'button', 'submit', 'file'].includes(type))) && value !== '';
    if (typing) return;
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(tagName)) event.target.blur();
    event.preventDefault(); // 這次 Esc 是用來關卡片的，不要同時讓瀏覽器退出全螢幕
    closeCard();
  });
}

export const isCardOpen = () => state.card !== null;

export async function openCard(id) {
  try {
    const card = await api.get(`/api/cards/${id}`);
    if (card.boardId !== currentBoardId() && boardLoader) await boardLoader(card.boardId);
    resetDrafts();
    state.card = card;
    render();
    setUrl({ board: card.boardId, card: card.id });
  } catch (error) {
    reportError(error);
    if (error.status === 404) setUrl({ board: currentBoardId() });
  }
}

// updateUrl=false：因為切換看板（或瀏覽器的上一頁／下一頁）而關閉時，網址由呼叫端處理，這裡不能改寫，
// 否則會蓋掉瀏覽器剛導向的那一筆歷史。
export function closeCard({ updateUrl = true } = {}) {
  closePopover();
  state.card = null;
  resetDrafts();
  if (root) replace(root);
  document.body.style.overflow = '';
  if (updateUrl) setUrl({ board: currentBoardId() });
}

// 別人改了資料時由輪詢呼叫：重新讀這張卡片再畫（輸入到一半的草稿不會掉）。
export async function refreshOpenCard() {
  if (!state.card) return;
  try {
    state.card = await api.get(`/api/cards/${state.card.id}`);
    render();
  } catch (error) {
    if (error.status === 404) { closeCard(); reportError(new Error('這張卡片已被刪除')); } else reportError(error);
  }
}

// ── 畫面 ────────────────────────────────────────────────────────────────

// 標題左邊的核取：標示這張卡片完成（管理部可點；一般同仁只看得到狀態）。
function doneCheck(card) {
  if (!canEdit()) return card.done ? h('span', { class: 'card-check on lg static', role: 'img', 'aria-label': '已完成', title: '已完成' }, icon('check')) : null;
  return h('button', {
    class: `card-check lg ${card.done ? 'on' : ''}`, type: 'button', role: 'checkbox', 'aria-checked': String(card.done),
    'aria-label': card.done ? '取消完成' : '標示為完成', title: card.done ? '取消完成' : '標示為完成',
    onClick: () => patchCard({ done: !card.done }),
  }, card.done ? icon('check') : null);
}

function titleRow(card) {
  return h('div', { class: `title-row ${card.done ? 'done' : ''}` }, doneCheck(card), titleBlock(card));
}

function titleBlock(card) {
  if (!canEdit()) return h('h1', { class: 'title-static' }, card.title);
  const save = async () => {
    if (ui.rendering || ui.titleDraft === null) return;
    const title = ui.titleDraft.trim();
    ui.titleDraft = null;
    if (title && title !== card.title) await patchCard({ title });
    else rerender();
  };
  const area = h('textarea', {
    class: 'title-input', rows: 1, maxlength: 200, 'aria-label': '卡片標題', 'data-focus-key': 'title',
    onInput: (event) => { ui.titleDraft = event.target.value; autoGrow(event.target); },
    onKeydown: (event) => {
      if (isSubmitEnter(event)) { event.preventDefault(); event.target.blur(); }
      else if (event.key === 'Escape') {
        event.stopPropagation();
        event.preventDefault();
        // 標題沒改：Esc 直接關閉卡片；改到一半：先還原成原本的標題（再按一次 Esc 才關閉）。
        if (ui.titleDraft === null || ui.titleDraft === card.title) { closeCard(); return; }
        ui.titleDraft = null;
        rerender();
      }
    },
    onBlur: save,
  });
  area.value = ui.titleDraft !== null ? ui.titleDraft : card.title;
  requestAnimationFrame(() => autoGrow(area));
  return area;
}

// 刪除這張卡片（連同它的留言、待辦清單、附件與活動紀錄）；確認與刪除的流程跟看板上的右鍵選單共用（board.js）。
async function deleteCard(card) {
  if (await deleteCardFlow(card)) closeCard();
}

function header(card) {
  let listControl;
  if (canEdit()) {
    listControl = h('select', {
      class: 'select list-select', 'aria-label': '移到其他列表',
      onChange: async (event) => {
        try {
          await api.post(`/api/cards/${card.id}/move`, { listId: Number(event.target.value), index: 100000 });
          state.card = await api.get(`/api/cards/${card.id}`);
          render();
          refreshBoard();
        } catch (error) { reportError(error); render(); }
      },
    }, state.board.lists.map((list) => h('option', { value: list.id, selected: list.id === card.listId }, list.title)));
  } else {
    listControl = h('span', { class: 'list-pill' }, card.listTitle);
  }
  return h('div', { class: 'modal-head' }, listControl, h('span', { class: 'spacer' }),
    canEdit() ? h('button', { class: 'btn danger sm', type: 'button', title: '刪除這張卡片', onClick: () => deleteCard(card) }, icon('trash'), '刪除卡片') : null,
    h('button', { class: 'icon-btn', type: 'button', 'aria-label': '關閉', onClick: closeCard }, icon('x')));
}

function actionRow() {
  const button = (iconName, text, handler) => h('button', { class: 'btn', type: 'button', onClick: (event) => handler(event.currentTarget) }, icon(iconName), text);
  return h('div', { class: 'action-row' },
    button('tag', '標籤', openLabels),
    button('clock', '日期', openDate),
    button('checkbox', '待辦清單', openChecklistAdd),
    button('clip', '附件', () => pickFiles()),
    button('user', '成員', openMembers));
}

function membersSection(card) {
  if (!card.members.length && !canEdit()) return null;
  return h('section', { class: 'section' }, h('p', { class: 'section-label' }, '成員'),
    h('div', { class: 'members-row' },
      card.members.map((member) => avatarEl(member.username, `${member.name}（${member.username}）`, 'lg')),
      canEdit() ? h('button', { class: 'member-add', type: 'button', 'aria-label': '編輯成員', onClick: (event) => openMembers(event.currentTarget) }, icon('plus')) : null));
}

function labelsSection(card) {
  const labels = card.labelIds.map(labelById).filter(Boolean);
  if (!labels.length) return null;
  return h('section', { class: 'section' }, h('p', { class: 'section-label' }, '標籤'),
    h('div', { class: `chips-row ${canEdit() ? 'editable' : ''}` },
      labels.map((label) => h('span', { class: `chip ${label.color}`, onClick: canEdit() ? (event) => openLabels(event.currentTarget) : null }, label.name))));
}

function dueSection(card) {
  if (!card.dueDate) return null;
  const state_ = dueState(card.dueDate);
  const text = state_ === 'late' ? '（已逾期）' : state_ === 'soon' ? '（即將到期）' : '';
  return h('section', { class: 'section' }, h('p', { class: 'section-label' }, '到期日'),
    h('button', { class: `badge due ${state_}`, type: 'button', style: { border: 0, fontSize: '13px', padding: '4px 10px' }, disabled: !canEdit(), onClick: (event) => openDate(event.currentTarget) },
      icon('clock'), `${formatDate(card.dueDate)}${text}`));
}

function build(card) {
  const main = h('div', { class: `modal-main ${canEdit() ? 'can-edit' : ''}` },
    titleRow(card),
    card.done ? h('p', { class: 'done-note' }, icon('check'), `已完成・${formatDateTime(card.doneAt)}`) : null,
    canEdit() ? actionRow() : null,
    membersSection(card),
    labelsSection(card),
    dueSection(card),
    datesSection(card, { editable: canEdit(), onOpen: openDate }),
    descriptionSection(card),
    checklistsSection(card),
    attachmentsSection(card),
    sourceSection(card));
  const modal = h('div', { class: 'modal', role: 'dialog', 'aria-modal': 'true', 'aria-label': card.title },
    header(card), h('div', { class: 'modal-body' }, main, feedSection(card)));
  const backdrop = h('div', { class: 'modal-backdrop', onMousedown: (event) => { if (event.target === backdrop) closeCard(); } }, modal);
  if (canEdit()) {
    backdrop.addEventListener('dragover', (event) => { if (event.dataTransfer && [...event.dataTransfer.types].includes('Files')) event.preventDefault(); });
    backdrop.addEventListener('drop', (event) => {
      if (!event.dataTransfer || !event.dataTransfer.files.length) return;
      event.preventDefault();
      uploadFiles([...event.dataTransfer.files]);
    });
  }
  return backdrop;
}

function render() {
  if (!root || !state.card) return;
  const previous = root.querySelector('.modal-backdrop');
  const scrollTop = previous ? previous.scrollTop : 0;
  const active = document.activeElement;
  const focus = active && active.dataset && active.dataset.focusKey && root.contains(active)
    ? { key: active.dataset.focusKey, start: active.selectionStart, end: active.selectionEnd }
    : null;

  ui.rendering = true;
  try {
    replace(root, build(state.card));
  } finally {
    ui.rendering = false;
  }
  document.body.style.overflow = 'hidden';
  const backdrop = root.querySelector('.modal-backdrop');
  // 標題的輸入框先長到實際高度再還原捲動位置：標題有好幾行時，不然這一瞬間內容比較矮，位置會偏掉一下又彈回來。
  root.querySelectorAll('.title-input').forEach(autoGrow);
  backdrop.scrollTop = scrollTop;
  // 把焦點還給原本有焦點的輸入框，沒有的話給「正在編輯的那一個」（editingFocusKey）。聚焦時不讓瀏覽器為了聚焦而捲動：
  // 使用者剛點的地方本來就在畫面上，捲動只會把畫面拉走。
  const key = focus ? focus.key : editingFocusKey();
  const find = (name) => (name ? root.querySelector(`[data-focus-key="${CSS.escape(name)}"]`) : null);
  // 原本有焦點的輸入框重畫後不在了（例如新留言的單行輸入框展開成編輯器、或編輯器取消後收回去）：展開時改給「正在編輯的那一個」；
  // 取消或儲存之後沒有正在編輯的，就不要把焦點硬塞回別的輸入框。以前收起來的單行輸入框跟編輯器用同一個 key，取消後焦點被還給它，它一拿到焦點
  // 又展開——「取消」按了等於沒按，要先點別的地方才收得起來。
  const target = find(key) || (focus ? find(editingFocusKey()) : null);
  if (!target) return;
  target.focus({ preventScroll: true });
  if (focus && target.setSelectionRange && focus.start !== null) target.setSelectionRange(focus.start, focus.end);
}

