// 「建立規劃中的系統」小視窗：系統板（新增按鈕）與卡片的「企劃書代辦事項」（對不到系統時）共用。
// 先有企劃書、再做系統：系統還沒開發、還沒登記到中央 IAM 時，先在這裡建立，卡片才對得到、企劃書上傳後代辦事項才建得出來、系統板才看得到進度。
// 一律由管理部確認名稱後才建立（卡片標題只是預設值）。視窗畫在頁面裡，用 base.css 的 .rp-dialog（系統板頁與看板頁都有），
// 所有文字都是文字節點、不經過 innerHTML。回傳 Promise：建立成功＝系統（API 回傳的樣子），取消＝null。
import { api } from './api.js';
import { h } from './dom.js';
import { isSubmitEnter } from './ime.js';

export const NAME_MAX = 30;

// 卡片標題「系統名稱 ｜ 部門」這種寫法，預設名稱取前面的部分；沒有分隔就用整個標題。
export function plannedNameFromTitle(title) {
  const text = String(title || '').trim();
  const first = text.split(/[|｜]/)[0].trim();
  return (first || text).replace(/\s+/g, ' ').slice(0, NAME_MAX).trim();
}

export function openPlannedDialog({ name = '', note = '' } = {}) {
  return new Promise((resolve) => {
    const previous = document.activeElement;
    let settled = false;
    let busy = false;

    const nameInput = h('input', { class: 'input', type: 'text', maxlength: NAME_MAX, 'aria-label': '系統名稱', autocomplete: 'off' });
    const codeInput = h('input', { class: 'input', type: 'text', maxlength: 100, placeholder: '例如 quota-tracker', 'aria-label': '預定的系統代號（選填）', autocomplete: 'off', spellcheck: 'false' });
    nameInput.value = name;
    const error = h('p', { class: 'pl-error', role: 'alert', hidden: true });
    const cancel = h('button', { class: 'btn', type: 'button', onClick: () => finish(null) }, '取消');
    const create = h('button', { class: 'btn primary', type: 'button', onClick: () => submit() }, '建立');

    const isTop = () => {
      const overlays = document.querySelectorAll('.rp-dialog-overlay');
      return overlays.length === 0 || overlays[overlays.length - 1] === overlay;
    };
    const onKey = (event) => {
      if (event.key === 'Escape' && isTop()) { event.preventDefault(); event.stopPropagation(); finish(null); }
    };
    function finish(result) {
      if (settled) return;
      settled = true;
      overlay.remove();
      document.removeEventListener('keydown', onKey, true);
      if (previous && previous.focus) previous.focus();
      resolve(result);
    }
    const show = (message) => { error.textContent = message; error.hidden = false; };

    async function submit() {
      if (busy) return;
      const body = { name: nameInput.value.trim(), clientId: codeInput.value.trim() || null, aliases: [] };
      if (!body.name) { show('請輸入系統名稱。'); nameInput.focus(); return; }
      busy = true;
      create.disabled = true;
      error.hidden = true;
      try {
        finish(await api.post('/api/systems/planned', body));
      } catch (failure) {
        show(failure && failure.message ? failure.message : '建立失敗，請稍後再試。');
        busy = false;
        create.disabled = false;
      }
    }
    const onEnter = (event) => { if (isSubmitEnter(event)) { event.preventDefault(); submit(); } };
    nameInput.addEventListener('keydown', onEnter);
    codeInput.addEventListener('keydown', onEnter);

    const overlay = h('div', { class: 'rp-dialog-overlay', onClick: (event) => { if (event.target === overlay && !busy) finish(null); } },
      h('div', { class: 'rp-dialog pl-dialog', role: 'dialog', 'aria-modal': 'true', 'aria-label': '建立規劃中的系統' },
        h('h2', null, '建立規劃中的系統'),
        h('p', null, '系統還沒開發、還沒登記到中央 IAM 時，先在這裡建立：卡片標題或標籤出現這個名稱，就算它的卡片；上傳企劃書後代辦事項會建出來，進度也看得到。日後中央 IAM 登記了同一個代號，會自動轉成正式系統。'),
        note ? h('p', { class: 'pl-note' }, note) : null,
        h('label', { class: 'pl-field' }, '系統名稱', nameInput, h('small', null, `2～${NAME_MAX} 個字。卡片的標題或標籤要出現這個名稱（之後可以到系統板的「定位」分頁加其他稱呼）。`)),
        h('label', { class: 'pl-field' }, '預定的系統代號（選填）', codeInput, h('small', null, '日後登記中央 IAM 時要用的代號（小寫英文、數字、- _ .）。沒填也可以，之後再手動對應到正式系統。')),
        error,
        h('div', { class: 'rp-dialog-actions' }, cancel, create)));
    document.addEventListener('keydown', onKey, true);
    document.body.append(overlay);
    nameInput.focus();
    if (nameInput.select) nameInput.select();
  });
}
