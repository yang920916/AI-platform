// 留言裡的 @提及：輸入「@」跳出同事清單（依姓名、帳號或部門篩選），選了就插入 @[姓名](u:帳號)。
// 被提及的人會收到站內通知；畫面上（md.js）顯示成 @姓名。清單用 /api/directory（管理部才取得到，留言本來就只有管理部能寫）。
import { api } from './api.js';
import { avatarEl } from './avatar.js';
import { h, replace } from './dom.js';
import { isImeEvent } from './ime.js';
import { state } from './store.js';

const MAX_SHOWN = 6;
// 帳號只有這些字元才寫得成後端認得的提及格式（見後端 notifications.MENTION）；其他的帳號不提供提及。
const MENTIONABLE = /^[A-Za-z0-9._@-]{1,100}$/;
let loading = null;

async function loadDirectory() {
  if (state.directory) return state.directory;
  if (!loading) {
    loading = api.get('/api/directory').then((data) => { state.directory = data.users; return data.users; }).finally(() => { loading = null; });
  }
  return loading;
}

export function mentionToken(user) {
  const name = (user.name || user.username).replace(/[[\]\n]/g, '').slice(0, 60) || user.username;
  return `@[${name}](u:${user.username}) `;
}

export function createMentionPicker(textarea) {
  const el = h('div', { class: 'mention-pop', role: 'listbox', 'aria-label': '提及同事', hidden: true });
  let range = null;
  let matches = [];
  let active = 0;

  // 游標前面是不是正在輸入「@某某」：@ 必須在行首或空白後面（email 不算），後面不能有空白、不能是已插入的 @[…]。
  function currentQuery() {
    if (textarea.selectionStart !== textarea.selectionEnd) return null;
    const caret = textarea.selectionStart;
    const before = textarea.value.slice(0, caret);
    const at = before.lastIndexOf('@');
    if (at < 0 || (at > 0 && !/\s/.test(before[at - 1]))) return null;
    const query = before.slice(at + 1);
    if (/\s/.test(query) || query.length > 20 || query.startsWith('[')) return null;
    return { start: at, end: caret, query };
  }

  function close() {
    range = null;
    el.hidden = true;
    replace(el);
  }

  function draw(message) {
    replace(el, message ? h('div', { class: 'mention-empty' }, message) : matches.map((user, index) => h('button', {
      class: `mention-item ${index === active ? 'active' : ''}`, type: 'button', role: 'option', 'aria-selected': String(index === active),
      onMousedown: (event) => event.preventDefault(), // 不讓輸入框失去焦點
      onClick: () => pick(user),
    }, avatarEl(user.username, user.name, 'sm'), h('span', { class: 'mention-name' }, user.name, h('small', null, `${user.department || '—'}・${user.username}`)))));
    el.hidden = false;
  }

  function pick(user) {
    if (!range) return;
    const token = mentionToken(user);
    const value = textarea.value.slice(0, range.start) + token + textarea.value.slice(range.end);
    const caret = range.start + token.length;
    close();
    textarea.value = value;
    textarea.setSelectionRange(caret, caret);
    textarea.focus();
    textarea.dispatchEvent(new Event('input', { bubbles: true }));
  }

  async function update() {
    if (!currentQuery()) { close(); return; }
    let users;
    try {
      users = await loadDirectory();
    } catch {
      range = currentQuery();
      if (range) draw('無法取得同事清單，請稍後再試');
      return;
    }
    range = currentQuery(); // 等清單載入的期間使用者可能又打了字
    if (!range) { close(); return; }
    const query = range.query.toLowerCase();
    matches = users
      .filter((user) => MENTIONABLE.test(user.username) && user.username !== state.me.username
        && (!query || `${user.name} ${user.username} ${user.department}`.toLowerCase().includes(query)))
      .slice(0, MAX_SHOWN);
    active = 0;
    draw(matches.length ? null : '找不到符合的同事');
  }

  // 回傳 true＝這個按鍵由選單處理了（呼叫端不要再處理）。輸入法選字中的按鍵一律不攔。
  function handleKey(event) {
    if (el.hidden || isImeEvent(event)) return false;
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(); return true; }
    if (!matches.length) return false;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      active = (active + (event.key === 'ArrowDown' ? 1 : -1) + matches.length) % matches.length;
      draw();
      return true;
    }
    if ((event.key === 'Enter' || event.key === 'Tab') && !event.shiftKey && !event.ctrlKey && !event.metaKey) {
      event.preventDefault();
      pick(matches[active]);
      return true;
    }
    return false;
  }

  textarea.addEventListener('blur', close);
  textarea.addEventListener('click', update);
  textarea.addEventListener('keyup', (event) => { if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) update(); });
  return { el, update, handleKey, close };
}
