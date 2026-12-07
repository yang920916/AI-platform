// 「需求資訊」：從需求提報系統自動帶過來的唯讀內容（提報內容、往來回覆與時間、附件）。
import { h } from './dom.js';
import { extension, fileSize, formatDateTime } from './format.js';
import { icon } from './icons.js';
import { state } from './store.js';

const BRANCH = { prototype: '有專案草稿', idea: '無專案草稿（從問題開始）' };

function portalUrl() {
  return `${location.protocol}//${location.hostname}:${state.me.requestPortalPort}/`;
}

function fileLink(card, file) {
  return h('a', {
    href: `/api/cards/${card.id}/source-attachments/${file.id}`, target: '_blank', rel: 'noopener noreferrer', title: '開啟或下載（由看板代為取得）',
  }, icon('clip'), ` ${file.name} `, h('span', { class: 'muted' }, `（${fileSize(file.size)}）`));
}

// 一項「標籤＋內容」包在同一個 div 裡（dl 裡允許用 div 把 dt／dd 成組）：.kv 是格狀排版，標籤與內容各自變成一格的話，
// 它們會被分到不同欄、不同列，看起來全部錯開；成組之後每一項是一格，標籤在上、內容在下。沒有內容的項目整個不放。
function pair(label, value) {
  return value ? h('div', { class: 'kv-item' }, h('dt', null, label), h('dd', null, value)) : null;
}

export function sourceSection(card) {
  const source = card.source;
  if (!source) return null;
  const offSchedule = source.status && source.status !== '已列入排程';
  const head = h('div', { class: 'source-head' },
    icon('inbox'), h('h3', null, '需求資訊'), h('span', { class: 'badge source' }, source.ref),
    h('a', { class: 'btn sm', href: portalUrl(), target: '_blank', rel: 'noopener noreferrer', style: { textDecoration: 'none' } }, icon('external'), '到需求提報系統'));
  const warn = offSchedule
    ? h('div', { class: 'source-warn' }, `這筆需求狀態已變更為「${source.status}」。`)
    : null;

  if (!source.detailsVisible) {
    return h('section', { class: 'section source-panel' }, head,
      h('p', { class: 'source-note' }, '這張卡片是從需求提報系統自動建立的。需求的內容、往來回覆與附件只有管理部看得到。'),
      warn,
      h('dl', { class: 'kv' }, pair('需求編號', source.ref), pair('處理狀態', source.status), pair('緊急程度', source.priority)));
  }

  const data = source.data || {};
  const thread = (data.messages || []).map((message) => h('div', { class: `bubble ${message.role}` },
    h('div', { class: 'who' }, h('b', null, message.author || (message.role === 'admin' ? '管理部' : '提報人')), formatDateTime(message.createdAt)),
    message.body ? h('div', { class: 'body' }, message.body) : null,
    message.attachments.length ? h('div', { class: 'files' }, message.attachments.map((file) => fileLink(card, file))) : null));

  return h('section', { class: 'section source-panel' }, head,
    h('p', { class: 'source-note' }, `自動從需求提報系統帶入（唯讀，每分鐘同步一次）。最後同步：${formatDateTime(source.syncedAt)}`),
    warn,
    h('dl', { class: 'kv' },
      pair('提出人', data.requester), pair('使用部門', data.department), pair('緊急程度', data.priority),
      pair('提報類型', BRANCH[data.branch] || data.branch), pair('需求處理狀態', data.status), pair('負責單位', data.ownerUnit),
      pair('提出時間', data.createdAt ? formatDateTime(data.createdAt) : ''), pair('列入排程時間', data.scheduledAt ? formatDateTime(data.scheduledAt) : '')),
    (data.fields || []).length ? [h('h4', null, '使用者提出的需求'),
      (data.fields || []).map((field) => h('div', { class: 'field-row' }, h('div', { class: 'k' }, field.label), h('div', { class: 'v' }, field.value)))] : null,
    thread.length ? [h('h4', null, '管理部與提報人的往來（含回覆時間）'), h('div', { class: 'thread' }, thread)] : null,
    (data.attachments || []).length ? [h('h4', null, '管理部收到的附件（提報時一併送出）'),
      h('div', { class: 'files', style: { display: 'grid', gap: '4px' } }, data.attachments.map((file) => h('div', null, fileLink(card, file), h('span', { class: 'muted' }, `　${formatDateTime(file.createdAt)}`))))] : null);
}
