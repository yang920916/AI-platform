// 頁面內的確認視窗（取代瀏覽器內建的 confirm()）：
// 內建的確認視窗在有些環境（內嵌瀏覽器、被勾了「不要再顯示」的分頁）會被直接擋掉，按鈕看起來「沒有反應」；
// 這個視窗畫在頁面裡，一定看得到，也能寫清楚按下去會發生什麼事。文字一律用文字節點加入，不經過 innerHTML。
import { h } from './dom.js';

// confirmDialog({ title, message（字串或字串陣列，每個一段）, confirmLabel, cancelLabel, danger }) → Promise<boolean>
export function confirmDialog({ title, message = [], confirmLabel = '確定', cancelLabel = '取消', danger = false }) {
  return new Promise((resolve) => {
    const previous = document.activeElement;
    let settled = false;
    const finish = (answer) => {
      if (settled) return;
      settled = true;
      overlay.remove();
      document.removeEventListener('keydown', onKey, true);
      if (previous && previous.focus) previous.focus();
      resolve(answer);
    };
    const onKey = (event) => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); finish(false); }
    };
    const ok = h('button', { class: `btn ${danger ? 'danger-solid' : 'primary'}`, type: 'button', onClick: () => finish(true) }, confirmLabel);
    const cancel = h('button', { class: 'btn', type: 'button', onClick: () => finish(false) }, cancelLabel);
    const paragraphs = (Array.isArray(message) ? message : [message]).filter(Boolean).map((text) => h('p', null, text));
    const overlay = h('div', { class: 'rp-dialog-overlay', onClick: (event) => { if (event.target === overlay) finish(false); } },
      h('div', { class: 'rp-dialog', role: 'alertdialog', 'aria-modal': 'true', 'aria-label': title },
        h('h2', null, title), ...paragraphs, h('div', { class: 'rp-dialog-actions' }, cancel, ok)));
    document.addEventListener('keydown', onKey, true);
    document.body.append(overlay);
    (danger ? cancel : ok).focus();
  });
}
