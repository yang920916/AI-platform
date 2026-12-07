/* 共用的畫面元件：圖示、標籤、進度條、選單、側邊抽屜、確認視窗、表單欄位。
 * 規則：資料用側邊抽屜編輯（列表留在背景，不用跳頁）；確認、衝突這類「要你先決定」的事才用置中視窗。 */

/* ---------------- 圖示（線條風格，跟文字同色） ---------------- */
const ICONS = {
  home: '<path d="M3 11.5 12 4l9 7.5"/><path d="M5.5 10v9.5h13V10"/><path d="M10 19.5v-5h4v5"/>',
  tasks: '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="m8.5 12 2.5 2.5 4.5-5"/>',
  folder: '<path d="M3.5 7.5a2 2 0 0 1 2-2H10l2 2.5h6.5a2 2 0 0 1 2 2v7.5a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z"/>',
  timeline: '<path d="M4 6h9M4 12h14M4 18h7"/><circle cx="16" cy="6" r="1.6"/><circle cx="21" cy="12" r="0.01"/><circle cx="14" cy="18" r="1.6"/>',
  team: '<circle cx="9" cy="9" r="3.2"/><path d="M3.5 19c.6-3 2.9-4.7 5.5-4.7s4.9 1.7 5.5 4.7"/><path d="M16 6.2a3 3 0 0 1 0 5.6M17.5 14.6c1.7.5 3 1.9 3.5 4.4"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M12 3.5v2.2M12 18.3v2.2M20.5 12h-2.2M5.7 12H3.5M18 6l-1.6 1.6M7.6 16.4 6 18M18 18l-1.6-1.6M7.6 7.6 6 6"/>',
  members: '<circle cx="12" cy="8.5" r="3.3"/><path d="M5.5 20c.5-3.6 3.1-5.6 6.5-5.6s6 2 6.5 5.6"/>',
  audit: '<path d="M7 4.5h10a1.5 1.5 0 0 1 1.5 1.5v13L15 17l-3 2-3-2-3.5 2V6A1.5 1.5 0 0 1 7 4.5z"/><path d="M9 9h6M9 12.5h4"/>',
  data: '<ellipse cx="12" cy="6.5" rx="7" ry="2.8"/><path d="M5 6.5v11c0 1.6 3.1 2.8 7 2.8s7-1.2 7-2.8v-11"/><path d="M5 12c0 1.6 3.1 2.8 7 2.8s7-1.2 7-2.8"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.5"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  x: '<path d="M6 6l12 12M18 6 6 18"/>',
  more: '<circle cx="5.5" cy="12" r="1.3"/><circle cx="12" cy="12" r="1.3"/><circle cx="18.5" cy="12" r="1.3"/>',
  chevronLeft: '<path d="m14.5 6-6 6 6 6"/>',
  chevronRight: '<path d="m9.5 6 6 6-6 6"/>',
  chevronDown: '<path d="m6 9.5 6 6 6-6"/>',
  calendar: '<rect x="4" y="5.5" width="16" height="14.5" rx="2.5"/><path d="M4 10h16M8.5 3.5v4M15.5 3.5v4"/>',
  clock: '<circle cx="12" cy="12" r="8"/><path d="M12 7.5V12l3 2"/>',
  pin: '<path d="M12 21s6.5-5.7 6.5-11a6.5 6.5 0 0 0-13 0c0 5.3 6.5 11 6.5 11z"/><circle cx="12" cy="10" r="2.3"/>',
  list: '<path d="M8.5 6.5H20M8.5 12H20M8.5 17.5H20"/><circle cx="4.5" cy="6.5" r="1"/><circle cx="4.5" cy="12" r="1"/><circle cx="4.5" cy="17.5" r="1"/>',
  board: '<rect x="4" y="4.5" width="4.8" height="15" rx="1.5"/><rect x="10.1" y="4.5" width="4.8" height="9" rx="1.5"/><rect x="16.2" y="4.5" width="3.8" height="12" rx="1.5"/>',
  star: '<path d="m12 4 2.4 5 5.4.7-4 3.8 1 5.4-4.8-2.7-4.8 2.7 1-5.4-4-3.8 5.4-.7z"/>',
  flag: '<path d="M6 20.5V4.5M6 5h11l-2.2 3.5L17 12H6"/>',
  alert: '<path d="M12 4 3.5 19h17z"/><path d="M12 10v4M12 16.6v.01"/>',
  check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
  undo: '<path d="M9 7 4.5 11.5 9 16"/><path d="M5 11.5h9a5 5 0 0 1 0 10"/>',
  link: '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
  trash: '<path d="M5 7h14M10 7V4.5h4V7M7 7l.8 12.5h8.4L17 7"/>',
  edit: '<path d="M4.5 19.5 5 15.5 15.7 4.8a2 2 0 0 1 2.8 0l.7.7a2 2 0 0 1 0 2.8L8.5 19z"/>',
  download: '<path d="M12 4.5v10M7.5 10.5 12 15l4.5-4.5M5 19.5h14"/>',
  logout: '<path d="M14 5H7a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h7"/><path d="M10.5 12H20M17 8.5 20.5 12 17 15.5"/>',
  back: '<path d="M10 6 4.5 12 10 18M5 12h15"/>',
  keyboard: '<rect x="3" y="6.5" width="18" height="11" rx="2.5"/><path d="M7 10.5h.01M10.5 10.5h.01M14 10.5h.01M17.5 10.5h.01M8 14h8"/>',
  menu: '<path d="M4.5 7h15M4.5 12h15M4.5 17h15"/>',
  panel: '<rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><path d="M9.5 4.5v15"/>',
  sparkle: '<path d="M12 4v4M12 16v4M4 12h4M16 12h4M7 7l2 2M15 15l2 2M17 7l-2 2M9 15l-2 2"/>',
  moon: '<path d="M19.5 14.5A7.5 7.5 0 1 1 9.5 4.5a6 6 0 0 0 10 10z"/>',
  user: '<circle cx="12" cy="8.5" r="3.5"/><path d="M5 20c.5-3.8 3.2-6 7-6s6.5 2.2 7 6"/>',
};
const icon = (name, cls = '') => `<svg class="ico ${cls}" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name] || ''}</svg>`;

/* ---------------- 小元件 ---------------- */
const chip = (text, tone = '') => `<span class="chip ${tone ? 'chip-' + tone : ''}">${esc(text)}</span>`;
const statusPill = status => `<span class="status status-${status}"><i class="dot"></i>${labels[status]}</span>`;
const progressBar = (pct, tone = '') => `<span class="bar ${tone}"><i style="width:${Math.max(0, Math.min(100, +pct || 0))}%"></i></span>`;
const starChip = t => t.stars ? chip('★ ' + t.stars, 'star') : ''; // 這項任務提前完成得到的星星
const companyChip = p => chip(companyOf(p), 'co-' + ({ 示範: 'a', 範例: 'b', 跨公司: 'c' }[companyOf(p)] || 'n'));
const priorityChip = p => p.priority ? chip(p.priority, 'pr-' + ({ 緊急: 'urgent', 高: 'high', 一般: 'normal' }[p.priority])) : '';
const dueChip = t => { const d = dueInfo(t); return `<span class="due due-${d.tone}">${esc(d.text)}</span>`; };
function emptyState(title, hint = '', action = '') {
  return `<div class="empty"><div class="empty-art">${icon('sparkle')}</div><strong>${esc(title)}</strong>${hint ? `<p>${esc(hint)}</p>` : ''}${action}</div>`;
}
const pageHeader = (title, sub = '', actions = '') => `<div class="page-head"><div><h2>${esc(title)}</h2>${sub ? `<p>${sub}</p>` : ''}</div><div class="page-actions">${actions}</div></div>`;

/* ---------------- 表單欄位（錯誤顯示在欄位下方，不用 toast 一閃而過） ---------------- */
function field(name, label, control, { hint = '', span = false, required = false } = {}) {
  return `<div class="field ${span ? 'span-2' : ''}" data-field="${esc(name)}"><label for="f-${esc(name)}">${esc(label)}${required ? '<b class="req" aria-hidden="true">*</b>' : ''}</label>${control}${hint ? `<small class="field-hint">${hint}</small>` : ''}<small class="field-error" role="alert" hidden></small></div>`;
}
function setFieldError(root, name, message) {
  const box = root.querySelector(`[data-field="${name}"]`);
  if (!box) return;
  const el = box.querySelector('.field-error');
  el.textContent = message || ''; el.hidden = !message;
  box.classList.toggle('has-error', !!message);
  if (message) { const input = box.querySelector('input,select,textarea'); input && input.setAttribute('aria-invalid', 'true'); }
}
function clearFieldErrors(root) {
  root.querySelectorAll('.field.has-error').forEach(box => { box.classList.remove('has-error'); box.querySelector('.field-error').hidden = true; box.querySelectorAll('[aria-invalid]').forEach(i => i.removeAttribute('aria-invalid')); });
}
// 顯示一組欄位錯誤並把游標放到第一個有問題的欄位。回傳是否有錯。
function showFieldErrors(root, errors) {
  clearFieldErrors(root);
  const names = Object.keys(errors);
  names.forEach(n => setFieldError(root, n, errors[n]));
  if (names.length) { const first = root.querySelector(`[data-field="${names[0]}"] input,[data-field="${names[0]}"] select,[data-field="${names[0]}"] textarea`); first && first.focus(); }
  return names.length > 0;
}
const options = (list, current = '', blank = '') => (blank !== null && blank !== '' ? `<option value="">${esc(blank)}</option>` : '') + list.map(item => { const [v, l] = Array.isArray(item) ? item : [item, item]; return `<option value="${esc(v)}" ${String(v) === String(current) ? 'selected' : ''}>${esc(l)}</option>`; }).join('');

/* ---------------- 彈出選單（更多、新增、使用者） ---------------- */
let openMenuEl = null;
function closeMenu() { if (openMenuEl) { openMenuEl.remove(); openMenuEl = null; } }
// items: [{label, icon, act|href, danger, sep}]；選了以後呼叫 onPick(item)。
function openMenu(anchor, items, onPick, { align = 'right' } = {}) {
  closeMenu();
  const menu = document.createElement('div');
  menu.className = 'menu'; menu.setAttribute('role', 'menu');
  menu.innerHTML = items.map((it, i) => it.sep ? '<div class="menu-sep"></div>' : `<${it.href ? 'a href="' + esc(it.href) + '"' : 'button type="button"'} role="menuitem" class="menu-item ${it.danger ? 'danger' : ''}" data-i="${i}">${it.icon ? icon(it.icon) : ''}<span>${esc(it.label)}</span>${it.kbd ? `<kbd>${esc(it.kbd)}</kbd>` : ''}</${it.href ? 'a' : 'button'}>`).join('');
  const host = anchor.closest('dialog[open]') || document.body;
  host.append(menu);
  const r = anchor.getBoundingClientRect(), m = menu.getBoundingClientRect();
  const left = align === 'right' ? Math.max(8, Math.min(innerWidth - m.width - 8, r.right - m.width)) : Math.max(8, Math.min(innerWidth - m.width - 8, r.left));
  const below = r.bottom + 6 + m.height < innerHeight || r.top < m.height + 12;
  menu.style.left = left + 'px';
  menu.style.top = (below ? r.bottom + 6 : r.top - m.height - 6) + 'px';
  menu.addEventListener('click', e => { const el = e.target.closest('[data-i]'); if (!el) return; const item = items[+el.dataset.i]; closeMenu(); if (item.act !== undefined && onPick) onPick(item); });
  openMenuEl = menu;
  const first = menu.querySelector('.menu-item'); first && first.focus();
  menu.addEventListener('keydown', e => {
    const list = [...menu.querySelectorAll('.menu-item')], i = list.indexOf(document.activeElement);
    if (e.key === 'ArrowDown') { e.preventDefault(); list[(i + 1) % list.length].focus(); }
    if (e.key === 'ArrowUp') { e.preventDefault(); list[(i - 1 + list.length) % list.length].focus(); }
  });
}
document.addEventListener('mousedown', e => { if (openMenuEl && !openMenuEl.contains(e.target)) closeMenu(); });
document.addEventListener('keydown', e => { if (e.key === 'Escape' && openMenuEl) { e.stopPropagation(); closeMenu(); } }, true);
window.addEventListener('scroll', () => closeMenu(), true);

/* ---------------- 側邊抽屜 ---------------- */
// 用原生 <dialog>：焦點會困在抽屜裡、Esc 可關、背景不能操作，這些都不用自己做。
let drawerEl = null, drawerState = null;
const drawerIsOpen = () => !!(drawerEl && drawerEl.open);
const drawerIsDirty = () => !!(drawerState && drawerState.dirty);

function openDrawer({ title, subtitle = '', body, footer = '', onClose = null, wide = false }) {
  if (!drawerEl) {
    drawerEl = document.createElement('dialog');
    drawerEl.className = 'drawer';
    drawerEl.addEventListener('cancel', e => { e.preventDefault(); requestCloseDrawer(); });
    drawerEl.addEventListener('mousedown', e => { if (e.target === drawerEl) requestCloseDrawer(); }); // 點背景空白處
    drawerEl.addEventListener('input', () => { if (drawerState) drawerState.dirty = true; drawerEl.classList.add('dirty'); });
    drawerEl.addEventListener('change', () => { if (drawerState) drawerState.dirty = true; drawerEl.classList.add('dirty'); });
    delegate(drawerEl, 'click', '[data-act="drawer-close"]', () => requestCloseDrawer());
    document.body.append(drawerEl);
  }
  drawerState = { dirty: false, onClose, opener: document.activeElement };
  drawerEl.classList.toggle('wide', wide);
  drawerEl.classList.remove('dirty');
  drawerEl.setAttribute('aria-label', title);
  drawerEl.innerHTML = `<header class="drawer-head"><div><h2>${title}</h2>${subtitle ? `<p>${subtitle}</p>` : ''}</div><button type="button" class="icon-btn" data-act="drawer-close" aria-label="關閉">${icon('x')}</button></header><div class="drawer-body">${body}</div>${footer ? `<footer class="drawer-foot">${footer}</footer>` : ''}`;
  if (!drawerEl.open) drawerEl.showModal();
  const first = drawerEl.querySelector('[data-autofocus]') || drawerEl.querySelector('input:not([disabled]),select:not([disabled]),textarea:not([disabled])');
  first && first.focus();
  return drawerEl;
}

async function requestCloseDrawer(force = false) {
  if (!drawerIsOpen()) return true;
  if (!force && drawerIsDirty() && !await confirmAction({ title: '放棄未儲存的變更？', html: '這個視窗裡有還沒儲存的內容，關閉後會遺失。', ok: '放棄變更', danger: true })) return false;
  closeDrawerNow();
  return true;
}
function closeDrawerNow() {
  if (!drawerIsOpen()) return;
  const { onClose, opener } = drawerState || {};
  drawerEl.close();
  drawerState = null;
  onClose && onClose();
  opener && opener.isConnected && opener.focus && opener.focus({ preventScroll: true });
}
function markDrawerClean() { if (drawerState) drawerState.dirty = false; drawerEl && drawerEl.classList.remove('dirty'); }

/* ---------------- 確認視窗（要你先決定才能繼續的事） ---------------- */
// 回傳 true（按了確認）或 false（取消、按 × 或 Esc）。
function confirmAction({ title, html, ok = '確認', danger = true }) {
  const dialog = $('#confirmDialog');
  $('#confirmTitle').textContent = title; $('#confirmMessage').innerHTML = html;
  const okButton = $('#confirmOk'); okButton.textContent = ok; okButton.classList.toggle('danger', danger);
  return new Promise(resolve => {
    let answer = false;
    const finish = value => { answer = value; dialog.close(); };
    okButton.onclick = () => finish(true); $('#confirmCancel').onclick = () => finish(false); $('#confirmClose').onclick = () => finish(false);
    dialog.onclose = () => resolve(answer);
    dialog.showModal();
    okButton.focus();
  });
}
