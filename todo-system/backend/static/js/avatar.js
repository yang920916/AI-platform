// 頭像：中央 IAM 上有照片就顯示照片（經由本系統 /api/avatar/{帳號} 代為取得），沒有或取不到就退回姓名縮寫的色塊。
// 哪些人有照片（與版本，換照片版本會變）隨各 API 回應一起帶來，由 api.js 收進 state.avatars。
import { h } from './dom.js';
import { avatarColor, initials } from './format.js';
import { icon } from './icons.js';
import { state } from './store.js';

export function avatarUrl(username) {
  const version = state.avatars[username];
  return version ? `/api/avatar/${encodeURIComponent(username)}?v=${encodeURIComponent(version)}` : null;
}

// size：'' 小（卡片上）、'lg' 大（留言、成員）、'sm' 更小（回覆、通知）。
export function avatarEl(username, name, size = '') {
  if (username === 'system') return h('span', { class: `avatar ${size} system`.replace(/\s+/g, ' '), title: name || '系統（自動）' }, icon('bot'));
  const el = h('span', { class: `avatar ${size}`.trim(), style: { backgroundColor: avatarColor(username) }, title: name }, initials(name));
  const url = avatarUrl(username);
  if (url) {
    const img = h('img', { src: url, alt: '', draggable: false });
    img.addEventListener('load', () => el.classList.add('has-photo'));
    img.addEventListener('error', () => img.remove()); // 取不到就留下姓名縮寫
    el.append(img);
  }
  return el;
}
