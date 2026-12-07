import { api } from './api.js';
import { chipEl, groupLabelOf, groupOf, hueOf, shortOf, withoutShort } from './plan-chip.js';
import { h } from './dom.js';
import { icon } from './icons.js';
import { isSubmitEnter } from './ime.js';
import { formatDateTime } from './format.js';
import { canEdit, state } from './store.js';
import { cardId, mutate, rerender, ui } from './card-context.js';

export { chipEl, hueOf, shortOf }; // 色塊、顏色、簡稱的規則在 plan-chip.js（系統板的企劃書進度也用）；這裡照舊匯出

const KEEP = (event) => event.preventDefault(); // 按鈕按下時不要讓輸入框先失焦（避免失焦儲存跟按鈕互相打架）

// ── 拖移排序 ─────────────────────────────────────────────────────────────
// 拖左邊的小把手（不是整列，這樣輸入框裡還能選字）。可以在同一份清單內換順序，也可以拖到同一張卡片的另一份清單。
// 用自訂的資料類型，拖到輸入框上不會被當成文字貼進去。
const DRAG_TYPE = 'application/x-todo-item';
let drag = null;

function clearIndicators() {
  document.querySelectorAll('.item-indicator').forEach((node) => node.remove());
}

function endDrag() {
  drag = null;
  clearIndicators();
  document.querySelectorAll('.item.dragging').forEach((node) => node.classList.remove('dragging'));
}

// ── 待辦清單預設收合 ──────────────────────────────────────────────────────
// 每份待辦清單（大代辦事項）預設只顯示一列：標題、已勾／全部與進度，點標題左邊的箭頭才展開項目。
// 展開過的記在 expandedLists（只記在這個畫面；重新整理又回到收合）。沒有任何項目的清單一律展開（沒東西可收，而且要看得到新增項目的輸入框）；
// 正在新增項目、或被丟進項目的清單也會自動展開，不然新增第一個項目後清單就收起來，使用者會以為沒加成功。
const expandedLists = new Set();
export const isOpen = (checklist) => checklist.items.length === 0 || expandedLists.has(checklist.id);

// 把項目搬到 checklistId 的第 index 個位置（index 是拿掉它自己之後的位置）。先在畫面上換好，伺服器失敗再還原。
async function moveItem(itemId, checklistId, index) {
  expandedLists.add(checklistId);
  const before = structuredClone(state.card);
  let moved = null;
  for (const checklist of state.card.checklists) {
    const position = checklist.items.findIndex((item) => item.id === itemId);
    if (position >= 0) { [moved] = checklist.items.splice(position, 1); break; }
  }
  const target = state.card.checklists.find((checklist) => checklist.id === checklistId);
  if (!moved || !target) { state.card = before; return; }
  target.items.splice(Math.min(index, target.items.length), 0, moved);
  rerender();
  const result = await mutate(() => api.post(`/api/items/${itemId}/move`, { checklistId, index }));
  if (!result && state.card && state.card.id === before.id) {
    // 失敗（例如項目剛被別人刪掉）：先退回原樣，再向伺服器要最新的卡片。
    state.card = before;
    try { state.card = await api.get(`/api/cards/${before.id}`); } catch { /* 下次輪詢會再補上 */ }
    rerender();
  }
}

// ── 待辦清單（大的那一層）換順序 ───────────────────────────────────────────
// 拖清單標題左邊的把手，或按「上移／下移」（清單很長、卡片要捲動時，按鈕比拖移好用，觸控裝置也只有按鈕）。
// 只換順序：不改名稱、項目與勾選；跟待辦項目換順序一樣不寫活動紀錄。
const LIST_DRAG_TYPE = 'application/x-todo-checklist';
let listDrag = null;

const isChecklistSection = (node) => node.classList && node.classList.contains('section') && node.classList.contains('checklist');

function clearListIndicators() {
  document.querySelectorAll('.checklist-indicator').forEach((node) => node.remove());
}

function endListDrag() {
  if (listDrag) {
    listDrag.parent.removeEventListener('dragover', listDrag.over);
    listDrag.parent.removeEventListener('drop', listDrag.drop);
  }
  listDrag = null;
  clearListIndicators();
  document.querySelectorAll('.section.checklist.dragging').forEach((node) => node.classList.remove('dragging'));
}

// ── 依企劃書版本與簡稱分組 ──────────────────────────────────────────────────
// 上傳企劃書自動新增的大代辦事項，名稱是「【簡稱】V#-S# 階段名稱」（plan_sync.py）。同一張卡片上有好幾份企劃書時，
// 依「版本＋簡稱」分組、一份企劃書一個固定顏色的色塊，文字寫 V#-簡稱（V1-獨立化、V2-部門權限、V3-獨立化優化；plan-chip.js）；
// 沒有簡稱的（手動建立的）放在最後的「其他」。分組只是畫面，卡片上的順序還是同一份。
// 依「版本＋簡稱」分組：版本由小到大（同一個版本維持卡片上出現的順序），名稱裡沒有版本的【簡稱】清單排在有版本的後面，沒有簡稱的排最後。
export function groupsOf(card) {
  const groups = [];
  const byName = new Map();
  for (const checklist of card.checklists) {
    const info = groupOf(checklist.title);
    const name = info ? info.label : '';
    if (!byName.has(name)) { const group = { name, version: info ? info.v : null, checklists: [] }; byName.set(name, group); groups.push(group); }
    byName.get(name).checklists.push(checklist);
  }
  const rank = (group) => (group.version === null ? Number.MAX_SAFE_INTEGER : group.version);
  const named = groups.filter((group) => group.name).map((group, index) => ({ group, index }))
    .sort((a, b) => (rank(a.group) === rank(b.group) ? a.index - b.index : rank(a.group) < rank(b.group) ? -1 : 1)).map((item) => item.group);
  return named.concat(groups.filter((group) => !group.name));
}

// 每一組預設收合（只剩一列：色塊、幾份清單、已勾／全部），點組標題才展開；展開過的記在 expandedGroups（`${卡片}|${色塊文字}`，只記在這個畫面，
// 重新整理又回到收合）。組裡的每份清單本來也是預設收合的（見 expandedLists），所以展開一組看到的是一列一列的階段，項目要再點才展開。
const expandedGroups = new Set();

// 同一組裡「拿掉它自己之後」的第 localIndex 個位置 → 整張卡片上拿掉它自己之後的位置（moveChecklist 要的是後者）。
function cardIndexInGroup(card, checklistId, localIndex) {
  const me = card.checklists.find((checklist) => checklist.id === checklistId);
  const name = groupLabelOf(me.title);
  const rest = card.checklists.filter((checklist) => checklist.id !== checklistId);
  const mates = rest.filter((checklist) => groupLabelOf(checklist.title) === name);
  if (!mates.length) return rest.length;
  if (localIndex < mates.length) return rest.indexOf(mates[localIndex]); // 放在這一份前面
  return rest.indexOf(mates[mates.length - 1]) + 1; // 放在組裡最後一份後面
}

// 把清單搬到卡片上的第 index 個位置（index 是拿掉它自己之後的位置）。先在畫面上換好，伺服器失敗再還原。
async function moveChecklist(checklistId, index) {
  const before = structuredClone(state.card);
  const from = state.card.checklists.findIndex((checklist) => checklist.id === checklistId);
  if (from < 0) return;
  const [moved] = state.card.checklists.splice(from, 1);
  const to = Math.min(index, state.card.checklists.length);
  if (to === from) { state.card.checklists.splice(from, 0, moved); return; } // 放回原位：什麼都沒變，不用打擾伺服器
  state.card.checklists.splice(to, 0, moved);
  rerender();
  const result = await mutate(() => api.post(`/api/checklists/${checklistId}/move`, { index }));
  if (!result && state.card && state.card.id === before.id) {
    state.card = before;
    try { state.card = await api.get(`/api/cards/${before.id}`); } catch { /* 下次輪詢會再補上 */ }
    rerender();
  }
}

// 游標目前在哪兩份清單之間：回傳「不含被拖的那份」的清單們，以及要插入的位置。
function listDropPoint(parent, clientY) {
  const sections = [...parent.children].filter((node) => isChecklistSection(node) && !node.classList.contains('dragging'));
  let index = sections.length;
  for (let i = 0; i < sections.length; i += 1) {
    const rect = sections[i].getBoundingClientRect();
    if (clientY < rect.top + rect.height / 2) { index = i; break; }
  }
  return { sections, index };
}

function listGripEl(checklist) {
  const grip = h('span', { class: 'item-grip checklist-grip', draggable: true, title: '按住拖移，改變清單的順序', 'aria-hidden': 'true' }, icon('grip'));
  grip.addEventListener('dragstart', (event) => {
    const section = grip.closest('.section.checklist');
    const parent = section.parentNode;
    const over = (dragEvent) => {
      if (!listDrag) return;
      dragEvent.preventDefault();
      dragEvent.dataTransfer.dropEffect = 'move';
      const { sections, index } = listDropPoint(parent, dragEvent.clientY);
      clearListIndicators();
      const indicator = h('div', { class: 'checklist-indicator' });
      if (sections[index]) parent.insertBefore(indicator, sections[index]);
      else parent.insertBefore(indicator, sections.length ? sections[sections.length - 1].nextSibling : section.nextSibling);
      listDrag.index = index;
    };
    const drop = (dropEvent) => {
      if (!listDrag) return;
      dropEvent.preventDefault();
      const { id, index } = listDrag;
      endListDrag();
      if (index !== undefined && state.card) moveChecklist(id, cardIndexInGroup(state.card, id, index));
    };
    listDrag = { id: checklist.id, parent, over, drop };
    parent.addEventListener('dragover', over);
    parent.addEventListener('drop', drop);
    event.dataTransfer.effectAllowed = 'move';
    event.dataTransfer.setData(LIST_DRAG_TYPE, String(checklist.id));
    // 跟著游標走的只放標題那一列：整份清單可能很長，整個拖會遮住要放的位置。
    const head = grip.closest('.section-head');
    const box = head.getBoundingClientRect();
    event.dataTransfer.setDragImage(head, Math.max(0, event.clientX - box.left), Math.max(0, event.clientY - box.top));
    requestAnimationFrame(() => section.classList.add('dragging'));
  });
  grip.addEventListener('dragend', endListDrag);
  return grip;
}

// 上移／下移是在「同一組」裡移動一格（沒有分組時，同一組就是整張卡片上的所有清單）。
const matesOf = (card, checklist) => card.checklists.filter((item) => groupLabelOf(item.title) === groupLabelOf(checklist.title));

function listMoveButtons(card, checklist) {
  const mates = matesOf(card, checklist);
  const position = mates.findIndex((item) => item.id === checklist.id);
  const button = (label, name, disabled, localIndex) => h('button', {
    class: 'icon-btn', type: 'button', 'aria-label': label, title: label, disabled,
    onClick: () => moveChecklist(checklist.id, cardIndexInGroup(state.card, checklist.id, localIndex)),
  }, icon(name));
  return h('span', { class: 'checklist-order' },
    button('上移這份清單', 'chevronUp', position <= 0, position - 1),
    button('下移這份清單', 'chevronDown', position >= mates.length - 1, position + 1));
}

function wireItemDrop(section, checklist) {
  const itemsOf = () => [...section.querySelectorAll('.item:not(.dragging)')];
  section.addEventListener('dragover', (event) => {
    if (!drag || !isOpen(checklist)) return; // 收著的清單看不到項目，不能丟進去（先展開再丟）
    event.preventDefault();
    event.dataTransfer.dropEffect = 'move';
    const rows = itemsOf();
    let index = rows.length;
    for (let i = 0; i < rows.length; i += 1) {
      const rect = rows[i].getBoundingClientRect();
      if (event.clientY < rect.top + rect.height / 2) { index = i; break; }
    }
    clearIndicators();
    const holder = section.querySelector('.items');
    holder.insertBefore(h('div', { class: 'item-indicator' }), rows[index] || null);
    drag.target = { checklistId: checklist.id, index };
  });
  section.addEventListener('dragleave', (event) => {
    if (!section.contains(event.relatedTarget)) clearIndicators();
  });
  section.addEventListener('drop', (event) => {
    if (!drag || !drag.target) return;
    event.preventDefault();
    const { id, target } = drag;
    endDrag();
    moveItem(id, target.checklistId, target.index);
  });
}

function gripEl(item) {
  const grip = h('span', { class: 'item-grip', draggable: true, title: '按住拖移，改變順序', 'aria-hidden': 'true' }, icon('grip'));
  grip.addEventListener('dragstart', (event) => {
    drag = { id: item.id };
    event.dataTransfer.effectAllowed = 'move';
    event.dataTransfer.setData(DRAG_TYPE, String(item.id));
    // 拖的時候跟著游標走的是整列，不只是小把手。
    const row = grip.closest('.item');
    const box = row.getBoundingClientRect();
    event.dataTransfer.setDragImage(row, Math.max(0, event.clientX - box.left), Math.max(0, event.clientY - box.top));
    requestAnimationFrame(() => row.classList.add('dragging'));
  });
  grip.addEventListener('dragend', endDrag);
  return grip;
}

// strip＝名稱前面的【簡稱】已經由所屬的組標題顯示了，這裡只顯示後面的階段名稱（點一下改名時還是完整的名稱）。
function titleEl(checklist, strip = false) {
  if (ui.editingChecklist === checklist.id) {
    const save = async () => {
      if (ui.editingChecklist !== checklist.id) return;
      const title = ui.checklistDraft.trim();
      ui.editingChecklist = null;
      if (title && title !== checklist.title) await mutate(() => api.patch(`/api/checklists/${checklist.id}`, { title }));
      else holder.replaceWith(titleEl(checklist, strip)); // 沒有改：只換回文字，不重畫整個視窗（理由同待辦項目的編輯框）
    };
    const input = h('input', {
      class: 'input', maxlength: 100, 'data-focus-key': `cl-title-${checklist.id}`,
      onInput: (event) => { ui.checklistDraft = event.target.value; },
      onKeydown: (event) => {
        if (isSubmitEnter(event)) { event.preventDefault(); save(); }
        else if (event.key === 'Escape') { event.stopPropagation(); event.preventDefault(); ui.editingChecklist = null; rerender(); }
      },
      onBlur: () => { if (!ui.rendering) save(); },
    });
    input.value = ui.checklistDraft;
    const holder = h('div', { class: 'checklist-title' }, input);
    return holder;
  }
  const hint = [strip ? checklist.title : '', canEdit() ? '點一下改名' : ''].filter(Boolean).join('（') + (strip && canEdit() ? '）' : '');
  return h('div', {
    class: 'checklist-title', title: hint || null,
    onClick: canEdit() ? () => { ui.editingChecklist = checklist.id; ui.checklistDraft = checklist.title; rerender(); } : null,
  }, strip ? withoutShort(checklist.title) : checklist.title);
}

// 「由系統依企劃書新增」的標示：上傳企劃書時系統自動新增的待辦清單與項目（plan_sync.py）。人工建立的沒有。
const autoTitle = (auto) => `由系統依企劃書新增：${auto.by || '系統'}上傳「${auto.source}」時新增（${formatDateTime(auto.at)}）`;
const autoBadge = (checklist) => (checklist.auto ? h('span', { class: 'auto-badge', title: autoTitle(checklist.auto) }, icon('sync'), '由系統依企劃書新增') : null);
// 項目只在「跟所屬清單不是同一次新增的」才加小標示（例如升版後補進舊清單的新事項），不然整份清單每一列都有，太吵。
const autoMark = (item, checklist) => (item.auto && (!checklist.auto || checklist.auto.at !== item.auto.at) ? h('span', { class: 'auto-dot', title: autoTitle(item.auto) }, '系統新增') : null);

function itemEl(item, checklist) {
  const editable = canEdit();
  const staticText = () => h('div', { class: 'item-text', onClick: editable ? () => { ui.editingItem = item.id; ui.itemDraft = item.text; rerender(); } : null }, item.text);
  let text;
  if (ui.editingItem === item.id) {
    const save = async () => {
      if (ui.editingItem !== item.id) return;
      const value = ui.itemDraft.trim();
      ui.editingItem = null;
      if (value && value !== item.text) await mutate(() => api.patch(`/api/items/${item.id}`, { text: value }));
      // 沒有改：只把這個編輯框換回文字，不重畫整個視窗。編輯框常常是因為使用者去點別的東西（例如另一個勾選框）而失焦的，
      // 整個重畫會把他正要點的那個元素換掉，這一下點擊就沒作用、要點第二次。
      else text.replaceWith(staticText());
    };
    text = h('input', {
      class: 'input item-text', maxlength: 500, 'data-focus-key': `item-edit-${item.id}`,
      onInput: (event) => { ui.itemDraft = event.target.value; },
      onKeydown: (event) => {
        if (isSubmitEnter(event)) { event.preventDefault(); save(); }
        else if (event.key === 'Escape') { event.stopPropagation(); event.preventDefault(); ui.editingItem = null; rerender(); }
      },
      onBlur: () => { if (!ui.rendering) save(); },
    });
    text.value = ui.itemDraft;
  } else {
    text = staticText();
  }
  const row = h('div', { class: `item ${item.done ? 'done' : ''}` },
    editable ? gripEl(item) : null,
    h('input', {
      type: 'checkbox', checked: item.done, disabled: !editable, 'aria-label': item.text,
      onChange: (event) => mutate(() => api.patch(`/api/items/${item.id}`, { done: event.target.checked })),
    }),
    text,
    autoMark(item, checklist),
    editable ? h('button', { class: 'icon-btn', type: 'button', 'aria-label': '刪除這個項目', onClick: () => mutate(() => api.del(`/api/items/${item.id}`)) }, icon('x')) : null);
  return row;
}

function addItemEl(checklist) {
  const add = async () => {
    const text = (ui.newItem[checklist.id] || '').trim();
    if (!text) return;
    ui.newItem[checklist.id] = '';
    expandedLists.add(checklist.id); // 新增項目時清單要一直開著
    await mutate(() => api.post(`/api/checklists/${checklist.id}/items`, { text }));
  };
  const input = h('input', {
    class: 'input', maxlength: 500, placeholder: '新增項目…（Enter 加入）', 'data-focus-key': `item-new-${checklist.id}`,
    onInput: (event) => { ui.newItem[checklist.id] = event.target.value; },
    onKeydown: (event) => { if (isSubmitEnter(event)) { event.preventDefault(); add(); } },
  });
  input.value = ui.newItem[checklist.id] || '';
  return h('div', { class: 'add-item' }, input, h('button', { class: 'btn', type: 'button', onMousedown: KEEP, onClick: add }, icon('plus'), '加入'));
}

function checklistEl(card, checklist, strip) {
  const total = checklist.items.length;
  const done = checklist.items.filter((item) => item.done).length;
  const percent = total ? Math.round((done / total) * 100) : 0;
  const reorderable = canEdit() && matesOf(card, checklist).length > 1; // 同一組裡只有一份就沒有東西可以換
  const open = isOpen(checklist);
  let section = null;
  const toggle = total ? h('button', {
    class: 'icon-btn checklist-toggle', type: 'button', 'aria-expanded': String(open), 'aria-label': open ? '收合這份清單' : '展開這份清單', title: open ? '收合這份清單' : '展開這份清單',
    onClick: () => {
      const opening = !expandedLists.has(checklist.id);
      if (opening) expandedLists.add(checklist.id); else expandedLists.delete(checklist.id);
      section.classList.toggle('collapsed', !opening); // 只換樣式，不重畫整個視窗
      toggle.setAttribute('aria-expanded', String(opening));
      toggle.setAttribute('aria-label', opening ? '收合這份清單' : '展開這份清單');
      toggle.setAttribute('title', opening ? '收合這份清單' : '展開這份清單');
    },
  }, icon('chevronDown')) : null;
  section = h('section', { class: `section checklist${open ? '' : ' collapsed'}`, dataset: { checklist: checklist.id } },
    h('div', { class: 'section-head' },
      reorderable ? listGripEl(checklist) : null,
      toggle,
      h('h3', null, icon('checkbox')), titleEl(checklist, strip), autoBadge(checklist),
      total ? h('span', { class: 'checklist-count', title: `已勾 ${done}／${total}` }, `${done}／${total}`) : null,
      reorderable ? listMoveButtons(card, checklist) : null,
      canEdit() ? h('button', {
        class: 'btn ghost sm', type: 'button',
        onClick: () => { if (confirm(`確定刪除待辦清單「${checklist.title}」嗎？`)) mutate(() => api.del(`/api/checklists/${checklist.id}`)); },
      }, '刪除') : null),
    total ? h('div', { class: `progress ${done === total ? 'complete' : ''}` }, `${percent}%`, h('div', { class: 'bar' }, h('i', { style: { width: `${percent}%` } }))) : null,
    h('div', { class: 'items' }, checklist.items.map((item) => itemEl(item, checklist))),
    canEdit() ? addItemEl(checklist) : null);
  if (canEdit()) wireItemDrop(section, checklist);
  return section;
}

// 一組（同一份企劃書的同一個版本）的標題：色塊、有幾份清單、已勾／全部；點一下收合或展開（只收在這個畫面，不存到伺服器）。
function groupEl(card, group) {
  const key = `${card.id}|${group.name}`;
  const total = group.checklists.reduce((sum, checklist) => sum + checklist.items.length, 0);
  const done = group.checklists.reduce((sum, checklist) => sum + checklist.items.filter((item) => item.done).length, 0);
  const percent = total ? Math.round((done / total) * 100) : 0;
  const body = h('div', { class: 'checklist-group-body' }, group.checklists.map((checklist) => checklistEl(card, checklist, Boolean(group.name))));
  let wrapper = null;
  const head = h('button', {
    class: 'checklist-group-head', type: 'button', 'aria-expanded': String(expandedGroups.has(key)),
    title: '點一下收合或展開這一組',
    onClick: () => {
      const opening = !expandedGroups.has(key);
      if (opening) expandedGroups.add(key); else expandedGroups.delete(key);
      wrapper.classList.toggle('collapsed', !opening);
      head.setAttribute('aria-expanded', String(opening));
    },
  }, icon('chevronDown'), chipEl(group.name, { big: true }),
  h('span', { class: 'group-count' }, `${group.checklists.length} 份清單`),
  h('span', { class: 'spacer' }),
  total ? h('span', { class: `group-progress${done === total ? ' complete' : ''}` }, `已勾 ${done}／${total}・${percent}%`) : null);
  wrapper = h('div', { class: `checklist-group${expandedGroups.has(key) ? '' : ' collapsed'}`, dataset: { group: group.name } }, head, body);
  return wrapper;
}

export function checklistsSection(card) {
  // 沒有任何一份帶【簡稱】（都是手動建立的）：維持原本一份接一份，不加組標題。
  if (!card.checklists.some((checklist) => groupLabelOf(checklist.title))) return card.checklists.map((checklist) => checklistEl(card, checklist, false));
  return groupsOf(card).map((group) => groupEl(card, group));
}

export async function addChecklist(title) {
  // 新增的清單所在的那一組要開著：組預設收合，不然剛加的清單會藏在收起來的組裡，使用者以為沒加成功。
  expandedGroups.add(`${cardId()}|${groupLabelOf(title)}`);
  return mutate(() => api.post(`/api/cards/${cardId()}/checklists`, { title }));
}
