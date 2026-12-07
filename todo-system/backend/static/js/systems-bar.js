// 系統板頁面下方的懸浮切換列：跟看板頁同一條——左邊是各個看板（點了回到那個看板），右邊「系統板」固定在這一頁亮著。
// 看板清單取不到時只剩「系統板」，不影響這一頁。
import { api } from './api.js';
import { h } from './dom.js';
import { icon } from './icons.js';

export function barView(boards) {
  return h('nav', { class: 'boardbar', 'aria-label': '切換看板與系統板' },
    boards.length ? h('div', { class: 'boardbar-tabs', role: 'list' }, boards.map((board) => h('a', {
      class: 'boardtab', href: `/?board=${board.id}`, role: 'listitem', title: board.visibility === 'admin' ? `${board.title}（僅管理部）` : board.title,
    }, board.visibility === 'admin' ? icon('lock', 'boardtab-lock') : null, h('span', { class: 'boardtab-title' }, board.title), h('span', { class: 'boardtab-count' }, board.cardCount)))) : null,
    boards.length ? h('span', { class: 'boardbar-sep' }) : null,
    h('a', { class: 'boardtab active boardtab-fixed', href: '/systems', 'aria-current': 'page', title: '系統板：各系統現在做到哪、還剩什麼（不是看板）' }, icon('server', 'boardtab-lock'), h('span', { class: 'boardtab-title' }, '系統板')));
}

export async function mountBar(root) {
  let boards = [];
  try {
    boards = (await api.get('/api/board')).boards || [];
  } catch { /* 看板清單取不到：只顯示系統板 */ }
  root.hidden = false;
  root.replaceChildren(barView(boards));
}
