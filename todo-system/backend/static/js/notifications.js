// 通知中心：頂端列的鈴鐺（未讀數）與通知清單。通知是本系統自己的站內通知——有人在留言 @你、回覆你的留言、
// 對你的留言表達表情，或你是成員的卡片有變動／有新留言時，這裡會顯示一則。未讀數隨定時檢查（每 15 秒）更新。
import { api } from './api.js';
import { avatarEl } from './avatar.js';
import { h } from './dom.js';
import { relativeTime } from './format.js';
import { icon } from './icons.js';
import { closePopover, openPopover } from './popover.js';
import { emit, state } from './store.js';
import { reportError } from './toast.js';

let panel = null;      // 打開中的通知清單：{ ctx, items }
let onUnreadChange = () => {};

export function setUnreadHandler(handler) {
  onUnreadChange = handler;
}

export function setUnread(count) {
  if (count === state.unread) return;
  state.unread = count;
  onUnreadChange(count);
}

async function load() {
  const data = await api.get('/api/notifications');
  setUnread(data.unread);
  return data.items;
}

async function markRead(payload) {
  try {
    const data = await api.post('/api/notifications/read', payload);
    setUnread(data.unread);
  } catch (error) {
    reportError(error);
  }
}

const KIND_ICON = { mention: 'at', reply: 'reply', reaction: 'smile', comment: 'comment', change: 'edit' };

// 同一張卡片短時間內連續的變動會合併成一則（count 是合併了幾次），顯示最新的一項。
function description(item) {
  return item.count > 1 ? `有 ${item.count} 項更新，最新：${item.message}` : item.message;
}

function itemEl(item, ctx) {
  return h('button', {
    class: `notice ${item.read ? '' : 'unread'}`, type: 'button',
    onClick: async () => {
      if (!item.read) await markRead({ ids: [item.id] });
      ctx.close();
      emit('open-card', item.cardId);
    },
  },
  h('span', { class: 'notice-avatar' }, avatarEl(item.actorUsername, item.actorName, 'lg'), h('span', { class: 'notice-kind' }, icon(KIND_ICON[item.kind] || 'comment'))),
  h('span', { class: 'notice-body' },
    h('span', { class: 'notice-text' }, h('b', null, item.actorName), ' ', description(item)),
    h('span', { class: 'notice-card' }, `「${item.cardTitle}」`),
    h('span', { class: 'notice-time' }, relativeTime(item.createdAt))),
  item.read ? null : h('span', { class: 'notice-dot', 'aria-label': '未讀' }));
}

function draw(el, ctx, items) {
  el.append(
    h('div', { class: 'notice-head' },
      h('span', { class: 'muted' }, state.unread ? `${state.unread} 則未讀` : '沒有未讀通知'),
      h('button', { class: 'btn ghost sm', type: 'button', disabled: !state.unread, onClick: async () => { await markRead({ all: true }); await refreshPanel(); } }, '全部標為已讀')),
    items === null ? h('p', { class: 'muted', style: { textAlign: 'center' } }, '讀取中…')
      : items.length ? h('div', { class: 'notice-list' }, items.map((item) => itemEl(item, ctx)))
        : h('p', { class: 'muted', style: { textAlign: 'center', margin: '18px 0' } }, '目前沒有通知。有人 @你、回覆你的留言，或你負責的卡片有變動時，會在這裡出現。'));
}

export async function refreshPanel() {
  if (!panel) return;
  try {
    panel.items = await load();
    if (panel) panel.ctx.rerender();
  } catch (error) {
    reportError(error);
  }
}

export function openNotifications(anchor) {
  const mine = { ctx: null, items: null };
  mine.ctx = openPopover(anchor, '通知', (el, ctx) => draw(el, ctx, mine.items), {
    width: 400,
    onClose: () => { if (panel === mine) panel = null; },
  });
  panel = mine;
  refreshPanel();
}

export function isNotificationsOpen() {
  return panel !== null;
}

// 定時檢查帶回新的未讀數時呼叫：通知清單開著就順便更新清單。
export function onPolledUnread(count) {
  const changed = count !== state.unread;
  setUnread(count);
  if (changed && panel) refreshPanel();
}

export function closeNotifications() {
  if (panel) closePopover();
}

// 剛開啟頁面時先取一次未讀數（之後靠定時檢查）。
export async function loadUnread() {
  try {
    const data = await api.get('/api/notifications');
    setUnread(data.unread);
  } catch { /* 通知失敗不影響看板 */ }
}
