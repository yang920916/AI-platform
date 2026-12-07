// 標籤、日期、成員、待辦清單的小視窗。操作完用 target.run() 更新卡片，再 ctx.rerender() 就地刷新內容。
//
// 這些小視窗有兩種用法：在卡片視窗裡（目標是「打開中的卡片」，用 modalTarget），以及從看板上小卡片的右鍵選單開啟
// （卡片沒有打開，目標由 board.js 的 boardTarget() 提供）。目標的介面：{ id, card(), run(action) }——
// card() 取得目前卡片資料（labelIds／members／dueDate），run(action) 執行會改動卡片的 API 並更新畫面。
import { api } from './api.js';
import { avatarEl } from './avatar.js';
import { h } from './dom.js';
import { isSubmitEnter } from './ime.js';
import { openPopover } from './popover.js';
import { currentBoardId, state } from './store.js';
import { cardId, mutate } from './card-context.js';
import { addChecklist } from './card-checklists.js';
import { renderDatesEditor } from './card-dates.js';
import { reportError } from './toast.js';

export const modalTarget = {
  get id() { return cardId(); },
  card: () => state.card,
  run: (action) => mutate(action),
};

const COLORS = ['red', 'orange', 'yellow', 'green', 'teal', 'blue', 'purple', 'pink', 'gray'];

function swatches(selected, onPick) {
  return h('div', { class: 'swatches' }, COLORS.map((color) => h('button', {
    class: `swatch ${color} ${selected === color ? 'selected' : ''}`, type: 'button', 'aria-label': color, 'aria-pressed': String(selected === color), onClick: () => onPick(color),
  })));
}

// ── 標籤 ────────────────────────────────────────────────────────────────

export function openLabels(anchor, target = modalTarget) {
  const form = { editing: null, name: '', color: 'blue', creating: false };
  openPopover(anchor, '標籤', (el, ctx) => {
    const labels = state.board.labels;
    const selected = new Set(target.card().labelIds);
    const toggle = async (label, on) => {
      const next = new Set(target.card().labelIds);
      if (on) next.add(label.id); else next.delete(label.id);
      await target.run(() => api.put(`/api/cards/${target.id}/labels`, { labelIds: [...next] }));
      ctx.rerender();
    };
    const editor = (label) => {
      const name = h('input', { class: 'input', maxlength: 30, placeholder: '標籤名稱', onInput: (event) => { form.name = event.target.value; } });
      name.value = form.name;
      return h('div', null, name, swatches(form.color, (color) => { form.color = color; ctx.rerender(); }),
        h('div', { class: 'pop-actions' },
          h('button', { class: 'btn primary sm', type: 'button', onClick: async () => {
            const value = form.name.trim();
            if (!value) return;
            try {
              state.board = label
                ? await api.patch(`/api/labels/${label.id}`, { name: value, color: form.color })
                : await api.post('/api/labels', { boardId: currentBoardId(), name: value, color: form.color });
              form.editing = null; form.creating = false; form.name = '';
              await target.run(async () => api.get(`/api/cards/${target.id}`));
              ctx.rerender();
            } catch (error) { reportError(error); }
          } }, label ? '儲存' : '建立標籤'),
          label ? h('button', { class: 'btn danger sm', type: 'button', onClick: async () => {
            if (!confirm(`確定刪除標籤「${label.name}」嗎？所有卡片上的這個標籤都會移除。`)) return;
            try {
              state.board = await api.del(`/api/labels/${label.id}`);
              form.editing = null;
              await target.run(async () => api.get(`/api/cards/${target.id}`));
              ctx.rerender();
            } catch (error) { reportError(error); }
          } }, '刪除') : null,
          h('button', { class: 'btn ghost sm', type: 'button', onClick: () => { form.editing = null; form.creating = false; ctx.rerender(); } }, '取消')));
    };
    el.append(
      h('div', { class: 'pop-list' }, labels.length ? labels.map((label) => (form.editing === label.id ? editor(label) : h('div', { class: 'pop-row' },
        h('input', { type: 'checkbox', checked: selected.has(label.id), 'aria-label': label.name, onChange: (event) => toggle(label, event.target.checked) }),
        h('span', { class: `chip ${label.color}` }, label.name),
        h('button', { class: 'btn ghost sm', type: 'button', onClick: () => { form.editing = label.id; form.creating = false; form.name = label.name; form.color = label.color; ctx.rerender(); } }, '編輯')))) : h('p', { class: 'muted', style: { textAlign: 'center' } }, '還沒有標籤')),
      form.creating ? editor(null) : h('button', { class: 'btn', type: 'button', style: { width: '100%', justifyContent: 'center' }, onClick: () => { form.creating = true; form.editing = null; form.name = ''; ctx.rerender(); } }, '建立新標籤'));
  });
}

// ── 日期 ────────────────────────────────────────────────────────────────

// 「日期」小視窗（V6 卡片日期）：這張卡片所有的日期——到期日，以及階段截止、開會、訪談、其他——可以新增、修改、刪除，階段截止可以勾「已達成」。
// 畫面與規則在 card-dates.js；form 記在這裡，每次重畫（改完一筆、切到編輯）才不會掉。
export function openDate(anchor, target = modalTarget) {
  const form = { editing: null, kind: 'milestone', label: '', date: '', note: '' };
  openPopover(anchor, '日期', (el, ctx) => renderDatesEditor(el, ctx, target, form), { width: 380 });
}

// ── 成員 ────────────────────────────────────────────────────────────────

export function openMembers(anchor, target = modalTarget) {
  let directory = null;
  let error = null;
  let query = '';
  const ctx = openPopover(anchor, '成員', (el, ctxInner) => {
    if (error) { el.append(h('p', { class: 'muted' }, error)); return; }
    if (!directory) { el.append(h('p', { class: 'muted', style: { textAlign: 'center' } }, '讀取人員清單中…')); return; }
    const chosen = new Set(target.card().members.map((member) => member.username));
    const search = h('input', { class: 'input', placeholder: '搜尋姓名或帳號', 'aria-label': '搜尋人員', onInput: (event) => { query = event.target.value.trim().toLowerCase(); ctxInner.rerender(); search.focus(); } });
    search.value = query;
    const rows = directory.filter((user) => !query || `${user.name} ${user.username} ${user.department}`.toLowerCase().includes(query));
    el.append(search, h('div', { class: 'pop-list' }, rows.length ? rows.map((user) => h('div', { class: 'pop-row' }, h('label', null,
      h('input', { type: 'checkbox', checked: chosen.has(user.username), onChange: async (event) => {
        const next = new Set(chosen);
        if (event.target.checked) next.add(user.username); else next.delete(user.username);
        await target.run(() => api.put(`/api/cards/${target.id}/members`, { usernames: [...next] }));
        ctxInner.rerender();
      } }),
      avatarEl(user.username, user.name),
      h('span', { class: 'who' }, user.name, h('small', null, `${user.department || '—'}${user.isAdmin ? '・管理部' : ''}`))))) : h('p', { class: 'muted', style: { textAlign: 'center' } }, '找不到符合的人員')));
    if (query) search.focus();
  });
  api.get('/api/directory').then((data) => { directory = data.users; state.directory = data.users; ctx.rerender(); }).catch((err) => { error = err.message; ctx.rerender(); });
}

// ── 待辦清單 ────────────────────────────────────────────────────────────

export function openChecklistAdd(anchor) {
  openPopover(anchor, '新增待辦清單', (el, ctx) => {
    const input = h('input', { class: 'input', maxlength: 100, placeholder: '清單標題', 'aria-label': '清單標題' });
    input.value = '待辦清單';
    const add = async () => {
      const title = input.value.trim();
      if (!title) return;
      ctx.close();
      await addChecklist(title);
    };
    input.addEventListener('keydown', (event) => { if (isSubmitEnter(event)) { event.preventDefault(); add(); } });
    el.append(input, h('div', { class: 'pop-actions' }, h('button', { class: 'btn primary sm', type: 'button', onClick: add }, '新增')));
    input.select();
  }, { width: 280 });
}
