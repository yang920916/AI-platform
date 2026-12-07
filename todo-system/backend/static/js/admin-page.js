// 管理部專用頁面（歷史、月報、知識庫、系統板）共用的頂端列與主題：跟看板頁同一套深淺色規則，並且可以在這幾頁之間切換。
import { avatarEl } from './avatar.js';
import { $, h, replace } from './dom.js';
import { icon } from './icons.js';
import { state } from './store.js';

let label = '';
let active = '';
let underBrand = null; // 標題下面的小標籤（例如系統板的「重新讀取」）：每次畫頂端列時呼叫它，拿現在的節點；沒有就不放

const currentTheme = () => (document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark');

export function setTheme(theme, remember) {
  document.documentElement.setAttribute('data-theme', theme);
  if (remember) {
    try { localStorage.setItem('todo-theme', theme); } catch { /* 隱私模式存不了就只在這次生效 */ }
  }
  renderTopbar();
}

function hasLocalThemeChoice() {
  try { return ['light', 'dark'].includes(localStorage.getItem('todo-theme')); } catch { return false; }
}

// 使用者在這個瀏覽器自己選過就聽他的；沒選過，用他在中央平台選的主題。
export function applyStoredTheme(me) {
  if (!hasLocalThemeChoice() && me.theme) setTheme(me.theme, false);
}

function navLink(href, text, key, iconName) {
  const here = active === key;
  return h('a', { class: `btn ghost sm${here ? ' current' : ''}`, href, 'aria-current': here ? 'page' : null }, icon(iconName), text);
}

function renderTopbar() {
  const me = state.me;
  if (!me) return;
  replace($('#topbar'),
    h('div', { class: 'brand-block' }, h('div', { class: 'brand' }, '管理部 TODO', h('small', null, label)), underBrand ? underBrand() : null),
    h('span', { class: 'spacer' }),
    h('button', { class: 'icon-btn', type: 'button', title: '切換深色／淺色', 'aria-label': '切換深色／淺色', onClick: () => setTheme(currentTheme() === 'dark' ? 'light' : 'dark', true) },
      icon(currentTheme() === 'dark' ? 'sun' : 'moon')),
    navLink('/history', '歷史', 'history', 'clock'),
    navLink('/reports', '月報', 'reports', 'report'),
    navLink('/learning', '知識庫', 'learning', 'bot'),
    // 系統板在看板頁與系統板頁都是下方懸浮分頁列的固定頁籤（boardbar.js、systems-bar.js），頂端列不重複放；
    // 歷史、月報、知識庫這三頁沒有懸浮分頁列，頂端列還是要有入口。
    active === 'systems' ? null : navLink('/systems', '系統板', 'systems', 'server'),
    h('a', { class: 'btn ghost sm', href: '/' }, icon('back'), '回到看板'),
    h('a', { class: 'btn ghost sm hide-narrow', href: '/portal' }, '返回工具間'),
    h('span', { class: 'who', title: `${me.name}（${me.username}）` }, avatarEl(me.username, me.name), h('span', { class: 'who-name' }, me.name)),
    h('a', { class: 'btn ghost sm', href: '/logout' }, '登出'));
}

// pageLabel：品牌旁邊的小字（頁面名稱）；activePage：'history'、'reports'、'learning' 或 'systems'（頂端列對應的按鈕標成目前這一頁）；
// pillView：選填，回傳要放在標題下面的小標籤（跟看板頁的「需求同步」同一種膠囊）；狀態變了就呼叫 refreshTopbar() 重畫。
export function mountTopbar(pageLabel, activePage, pillView = null) {
  label = pageLabel;
  active = activePage;
  underBrand = pillView;
  renderTopbar();
}

export function refreshTopbar() {
  renderTopbar();
}
