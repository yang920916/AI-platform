// 卡片的日期（V6「卡片日期」）：到期日（卡片自己的欄位 dueDate，行為不變）加上其他日期（階段截止、開會、訪談、其他），一張卡片可以同時有很多個。
// 這個檔案放三件事：①日期的規則（排序、狀態：逾期／快到期／已過／已達成）；②看板小卡片與卡片視窗上的日期標籤；③「日期」小視窗裡的編輯畫面。
// 逾期只算截止類（到期日、還沒達成的階段截止）；開會、訪談、其他過了只是「已過」，變淡、不標紅。文字（備註、自訂名稱）一律以文字節點顯示。
import { api } from './api.js';
import { h } from './dom.js';
import { dueState, formatDate, shortDate } from './format.js';
import { icon } from './icons.js';
import { isSubmitEnter } from './ime.js';

export const KINDS = [
  { kind: 'milestone', name: '階段截止', icon: 'flag', deadline: true },
  { kind: 'meeting', name: '開會', icon: 'users', deadline: false },
  { kind: 'interview', name: '訪談', icon: 'comment', deadline: false },
  { kind: 'other', name: '其他', icon: 'calendar', deadline: false },
];
const KIND_BY = { due: { kind: 'due', name: '到期日', icon: 'clock', deadline: true }, ...Object.fromEntries(KINDS.map((item) => [item.kind, item])) };
export const MAX_DATES = 20; // 一張卡片最多幾個日期（含到期日）；跟伺服器的上限一致
export const BOARD_DATES = 2; // 看板上的卡片最多顯示幾個其他日期，其餘收成「+N」
const MAX_LABEL = 10;
const MAX_NOTE = 60;

export const isDeadline = (item) => item.kind === 'due' || item.kind === 'milestone';

// 這張卡片所有的日期（到期日加其他日期），依日期排序；同一天到期日在前。
export function allDates(card) {
  const list = (card.dates || []).map((item) => ({ key: `d${item.id}`, id: item.id, kind: item.kind, name: item.name || KIND_BY[item.kind].name, label: item.label || '', date: item.date, note: item.note || '', achieved: Boolean(item.achieved) }));
  if (card.dueDate) list.push({ key: 'due', id: null, kind: 'due', name: '到期日', label: '', date: card.dueDate, note: '', achieved: false });
  const rank = (item) => (item.kind === 'due' ? -1 : item.id);
  return list.sort((a, b) => a.date.localeCompare(b.date) || rank(a) - rank(b));
}

// 一個日期現在的狀態：late＝逾期（截止類、還沒完成）、soon＝今明兩天（截止類）、achieved＝階段截止已達成、past＝已經過去（開會、訪談、其他，
// 或卡片已完成後的階段截止）、''＝還沒到。到期日的判斷跟以前完全一樣（不管卡片完不完成）。
export function dateState(item, { done = false, today = new Date() } = {}) {
  const state = dueState(item.date, today);
  if (item.kind === 'due') return state;
  if (item.kind === 'milestone') {
    if (item.achieved) return 'achieved';
    return done ? (state === 'late' ? 'past' : '') : state;
  }
  return state === 'late' ? 'past' : state === 'soon' ? 'soon-event' : '';
}

const STATE_TEXT = { late: '（已逾期）', soon: '（即將到期）', achieved: '（已達成）', past: '（已過）' };
const short = (text, max) => (text.length > max ? `${text.slice(0, max)}…` : text);

function tipOf(item, state) {
  return `${item.name} ${item.date}${item.note ? `：${item.note}` : ''}${STATE_TEXT[state] || ''}`;
}

// 一個日期的小標籤。board＝true 是看板小卡片上的精簡寫法（種類縮寫＋月/日），否則是卡片視窗裡的完整寫法。
export function dateBadge(item, state, { board = false, onClick = null, disabled = false } = {}) {
  const kind = KIND_BY[item.kind];
  const cls = `badge date kind-${item.kind}${state ? ` ${state}` : ''}`;
  const text = board ? `${short(item.name, 4)} ${shortDate(item.date)}` : `${item.name} ${formatDate(item.date)}${item.note ? `・${item.note}` : ''}${STATE_TEXT[state] || ''}`;
  const content = [icon(state === 'achieved' ? 'check' : kind.icon), text];
  if (onClick) return h('button', { class: cls, type: 'button', style: { border: 0, fontSize: '13px', padding: '4px 10px' }, disabled, title: tipOf(item, state), onClick }, content);
  return h('span', { class: cls, title: tipOf(item, state) }, content);
}

// 看板小卡片：到期日照舊（board.js 自己畫），這裡只負責「其他日期」：還沒過的、以及逾期沒達成的階段截止，逾期的排前面再依日期，
// 最多顯示 BOARD_DATES 個，其餘（包含已經過去的）收成「+N」，滑過可以看全部。
export function boardDateBadges(card, today = new Date()) {
  const others = allDates(card).filter((item) => item.kind !== 'due');
  if (!others.length) return [];
  const states = new Map(others.map((item) => [item.key, dateState(item, { done: card.done, today })]));
  const live = others.filter((item) => !['past', 'achieved'].includes(states.get(item.key)));
  const rank = (item) => (states.get(item.key) === 'late' ? 0 : 1);
  const shown = [...live].sort((a, b) => rank(a) - rank(b) || a.date.localeCompare(b.date) || a.id - b.id).slice(0, BOARD_DATES);
  const badges = shown.map((item) => dateBadge(item, states.get(item.key), { board: true }));
  const more = others.length - shown.length;
  if (more > 0) {
    const rest = others.filter((item) => !shown.includes(item));
    badges.push(h('span', { class: 'badge date more', title: rest.map((item) => tipOf(item, states.get(item.key))).join('\n') }, `+${more}`));
  }
  return badges;
}

// 卡片視窗裡的「其他日期」：每個日期一個標籤（種類、日期、備註、狀態），管理部點了打開「日期」小視窗。
export function datesSection(card, { editable = false, onOpen = null, today = new Date() } = {}) {
  const others = allDates(card).filter((item) => item.kind !== 'due');
  if (!others.length) return null;
  return h('section', { class: 'section', dataset: { dates: '1' } }, h('p', { class: 'section-label' }, '其他日期'),
    h('div', { class: 'dates-row' }, others.map((item) => dateBadge(item, dateState(item, { done: card.done, today }), { onClick: editable && onOpen ? (event) => onOpen(event.currentTarget) : null, disabled: !editable }))));
}

// ── 「日期」小視窗的編輯畫面 ──────────────────────────────────────────────

export function newDateForm(card) {
  // 還沒有到期日，先預設成「到期日」（最常用）；已經有了就預設「階段截止」。
  return { editing: 'new', kind: card.dueDate ? 'milestone' : 'due', label: '', date: '', note: '' };
}

function kindOptions(card, form) {
  const options = KINDS.map((item) => item);
  const canDue = !card.dueDate || form.editing === 'due';
  return canDue ? [{ kind: 'due', name: '到期日' }, ...options] : options;
}

function editor(card, form, ctx, run) {
  const adding = form.editing === 'new';
  const editingDue = form.editing === 'due';
  const kind = h('select', { class: 'input', 'aria-label': '日期種類', disabled: editingDue, onChange: (event) => { form.kind = event.target.value; ctx.rerender(); } },
    kindOptions(card, form).map((item) => h('option', { value: item.kind, selected: item.kind === form.kind }, item.name)));
  const label = form.kind === 'other'
    ? h('input', { class: 'input', placeholder: '名稱（例如：驗收）', maxLength: MAX_LABEL, 'aria-label': '其他日期的名稱', value: form.label, onInput: (event) => { form.label = event.target.value; } }) : null;
  const date = h('input', { class: 'input', type: 'date', 'aria-label': '日期', value: form.date, onInput: (event) => { form.date = event.target.value; } });
  const note = form.kind === 'due' ? null
    : h('input', { class: 'input', placeholder: '備註（選填，例如：與客戶 A）', maxLength: MAX_NOTE, 'aria-label': '備註', value: form.note, onInput: (event) => { form.note = event.target.value; } });
  const submit = async () => {
    if (!form.date) { date.focus(); return; }
    if (form.kind === 'other' && !form.label.trim()) { label.focus(); return; }
    const done = () => { form.editing = null; ctx.rerender(); };
    if (form.kind === 'due') {
      await run(() => api.patch(`/api/cards/${card.id}`, { dueDate: form.date }));
    } else if (adding) {
      await run(() => api.post(`/api/cards/${card.id}/dates`, { kind: form.kind, label: form.label.trim(), date: form.date, note: form.note.trim() }));
    } else {
      await run(() => api.patch(`/api/dates/${form.editing.slice(1)}`, { kind: form.kind, label: form.label.trim(), date: form.date, note: form.note.trim() }));
    }
    done();
  };
  const enter = (event) => { if (isSubmitEnter(event)) { event.preventDefault(); submit(); } };
  for (const input of [label, date, note]) if (input) input.addEventListener('keydown', enter);
  return h('div', { class: 'date-form' }, kind, label, date, note,
    h('div', { class: 'pop-actions' },
      h('button', { class: 'btn primary sm', type: 'button', onClick: submit }, adding ? '新增' : '儲存'),
      h('button', { class: 'btn ghost sm', type: 'button', onClick: () => { form.editing = null; ctx.rerender(); } }, '取消')));
}

function row(card, item, form, ctx, run, today) {
  const state = dateState(item, { done: card.done, today });
  const kind = KIND_BY[item.kind];
  const toggle = item.kind === 'milestone'
    ? h('input', { type: 'checkbox', checked: item.achieved, 'aria-label': `${item.name} ${item.date} 已達成`, title: '已達成', onChange: async (event) => { await run(() => api.patch(`/api/dates/${item.id}`, { achieved: event.target.checked })); ctx.rerender(); } }) : null;
  return h('div', { class: `date-row${state === 'past' || state === 'achieved' ? ' dim' : ''}`, dataset: { date: item.key } },
    toggle,
    h('span', { class: `badge date kind-${item.kind}${state && state !== 'soon-event' ? ` ${state}` : ''}` }, icon(state === 'achieved' ? 'check' : kind.icon), item.name),
    h('span', { class: 'date-text' }, formatDate(item.date), item.note ? h('small', null, item.note) : null, STATE_TEXT[state] ? h('em', null, STATE_TEXT[state]) : null),
    h('button', { class: 'icon-btn', type: 'button', title: '修改', 'aria-label': `修改 ${item.name} ${item.date}`, onClick: () => { Object.assign(form, { editing: item.key, kind: item.kind, label: item.label, date: item.date, note: item.note }); ctx.rerender(); } }, icon('edit')),
    h('button', { class: 'icon-btn', type: 'button', title: '刪除', 'aria-label': `刪除 ${item.name} ${item.date}`, onClick: async () => {
      if (item.kind === 'due') await run(() => api.patch(`/api/cards/${card.id}`, { dueDate: null }));
      else await run(() => api.del(`/api/dates/${item.id}`));
      ctx.rerender();
    } }, icon('trash')));
}

// el＝小視窗的內容區；ctx＝{ close, rerender }；target＝{ id, card(), run(action) }（跟標籤、成員小視窗同一種目標）；form 由呼叫端保存，重畫才不會掉。
export function renderDatesEditor(el, ctx, target, form, today = new Date()) {
  const card = target.card();
  const items = allDates(card);
  const run = (action) => target.run(action);
  const full = items.length >= MAX_DATES;
  el.append(
    items.length ? h('div', { class: 'date-list' }, items.map((item) => (form.editing === item.key ? editor(card, form, ctx, run) : row(card, item, form, ctx, run, today))))
      : h('p', { class: 'muted', style: { textAlign: 'center', margin: '4px 0 10px' } }, '還沒有日期'),
    form.editing === 'new' ? editor(card, form, ctx, run)
      : full ? h('p', { class: 'muted' }, `一張卡片最多 ${MAX_DATES} 個日期（含到期日）。`)
        : h('button', { class: 'btn', type: 'button', style: { width: '100%', justifyContent: 'center' }, onClick: () => { Object.assign(form, newDateForm(card)); ctx.rerender(); } }, icon('plus'), '新增日期'));
}
