// 貼著按鈕開的小視窗（標籤、日期、成員、列表選單…）。點外面或按 Esc 關閉；
// 內容由 render(container, ctx) 組出來，操作完可以呼叫 ctx.rerender() 就地更新而不關掉。
import { h, clear } from './dom.js';
import { icon } from './icons.js';

let current = null;

export function closePopover() {
  if (!current) return;
  document.removeEventListener('mousedown', current.onOutside, true);
  document.removeEventListener('keydown', current.onKey, true);
  window.removeEventListener('resize', closePopover);
  current.el.remove();
  const { onClose } = current;
  current = null;
  if (onClose) onClose();
}

export function isPopoverOpen() {
  return current !== null;
}

export function openPopover(anchor, title, render, { width = 320, onClose } = {}) {
  closePopover();
  const el = h('div', { class: 'popover', role: 'dialog', 'aria-label': title, style: { width: `${width}px` } });
  const ctx = {
    close: closePopover,
    rerender: () => {
      // 重畫前焦點在小視窗裡（例如剛按了「建立新標籤」），重畫後那顆按鈕就不見了：把焦點交給小視窗裡的第一個輸入框，
      // 否則接下來打的字會跑到別的地方。
      const hadFocus = el.contains(document.activeElement);
      clear(el);
      el.append(
        h('button', { class: 'icon-btn pop-close', type: 'button', 'aria-label': '關閉', onClick: closePopover }, icon('x')),
        h('h4', null, title),
      );
      render(el, ctx);
      if (hadFocus && !el.contains(document.activeElement)) {
        const first = el.querySelector('input:not([type=checkbox]), textarea, select');
        if (first) first.focus();
      }
    },
  };
  document.body.append(el);
  ctx.rerender();

  const rect = anchor.getBoundingClientRect();
  const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
  el.style.left = `${left}px`;
  // 按鈕下方放不下（例如貼著畫面底部的看板切換列）就改放在按鈕上方，不要蓋住按鈕本身。
  const below = rect.bottom + 6;
  const fitsBelow = below + el.offsetHeight <= window.innerHeight - 8;
  const above = rect.top - 6 - el.offsetHeight;
  el.style.top = `${fitsBelow ? below : Math.max(8, above >= 8 ? above : window.innerHeight - el.offsetHeight - 8)}px`;

  const onOutside = (event) => {
    if (!el.contains(event.target) && !anchor.contains(event.target)) closePopover();
  };
  const onKey = (event) => {
    if (event.key === 'Escape') {
      event.stopPropagation();
      event.preventDefault();
      closePopover();
    }
  };
  document.addEventListener('mousedown', onOutside, true);
  document.addEventListener('keydown', onKey, true);
  window.addEventListener('resize', closePopover);
  current = { el, onOutside, onKey, onClose };
  const first = el.querySelector('input, textarea, select');
  if (first) first.focus();
  return ctx;
}
