// 頁面內的小視窗（知識庫頁頂端的圖示按鈕打開）：沿用月報頁設定視窗的樣子（report.css 的 .rp-modal*）。
// 視窗畫在頁面裡：Esc、右上角的關閉、點視窗外面都能關；焦點留在視窗裡循環；關掉後焦點還給打開它的那顆按鈕。
// 同一時間只開一個。視窗裡再開確認視窗時，Esc 與點外面只屬於最上面那一個。文字一律是文字節點，不經過 innerHTML。
import { h } from './dom.js';
import { icon } from './icons.js';

const FOCUSABLE = 'input:not([disabled]), textarea:not([disabled]), select:not([disabled]), button:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])';

let active = null;
let serial = 0;

export const modalOpen = () => active !== null;

// openModal({ title, opener, beforeClose, onClose }) → { body, foot, finish, requestClose, isOpen }，已經有視窗開著時回傳 null。
// beforeClose：想關掉時先問一聲（回傳 false 或 Promise<false> 就不關，例如有沒存的修改）；onClose：真的關掉之後通知。
export function openModal({ title, opener = null, beforeClose = null, onClose = null }) {
  if (active) return null;
  const previous = opener || document.activeElement;
  const overflowBefore = document.body.style.overflow;
  const titleId = `modal-title-${++serial}`;
  let finished = false;
  let closing = false;
  let downOnOverlay = false;

  const isTop = () => {
    const overlays = document.querySelectorAll('.rp-dialog-overlay');
    return overlays.length === 0 || overlays[overlays.length - 1] === overlay;
  };

  const finish = () => {
    if (finished) return;
    finished = true;
    document.removeEventListener('keydown', onKey, true);
    document.body.style.overflow = overflowBefore;
    overlay.remove();
    if (active === controller) active = null;
    if (previous && previous.focus) previous.focus();
    if (onClose) onClose();
  };

  async function requestClose() {
    if (finished || closing) return;
    closing = true;
    try {
      if (beforeClose && !(await beforeClose())) return;
    } finally { closing = false; }
    finish();
  }

  function onKey(event) {
    if (finished || !isTop()) return; // 上面還有確認視窗時，按鍵是它的
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); requestClose(); return; }
    if (event.key !== 'Tab') return;
    const items = [...dialog.querySelectorAll(FOCUSABLE)].filter((el) => el.offsetParent !== null || el === document.activeElement);
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    if (event.shiftKey && (document.activeElement === first || !dialog.contains(document.activeElement))) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && (document.activeElement === last || !dialog.contains(document.activeElement))) { event.preventDefault(); first.focus(); }
  }

  const closeButton = h('button', { class: 'icon-btn', type: 'button', title: '關閉', 'aria-label': '關閉', onClick: requestClose }, icon('x'));
  const body = h('div', { class: 'rp-modal-body' });
  const foot = h('div', { class: 'rp-modal-foot' });
  const dialog = h('div', { class: 'rp-modal', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': titleId },
    h('div', { class: 'rp-modal-head' }, h('h2', { id: titleId }, title), closeButton), body, foot);
  const overlay = h('div', {
    class: 'rp-dialog-overlay',
    onMousedown: (event) => { downOnOverlay = event.target === overlay; },
    onClick: (event) => { if (event.target === overlay && downOnOverlay) requestClose(); },
  }, dialog);

  const controller = { body, foot, finish, requestClose, isOpen: () => !finished };
  active = controller;
  document.body.style.overflow = 'hidden';
  document.body.append(overlay);
  document.addEventListener('keydown', onKey, true);
  closeButton.focus();
  return controller;
}
