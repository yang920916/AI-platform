// 系統板詳細視窗共用的小零件：一塊內容（標題、來源小字、內容）、一行說明文字。
import { h } from './dom.js';

export const note = (...parts) => h('p', { class: 'sy-note' }, ...parts);

// 一塊內容：標題（可帶件數）、一行資料來源（小字）、內容。
export function block(title, source, ...content) {
  return h('section', { class: 'sy-block' }, h('div', { class: 'sy-block-head' }, h('h2', null, title), source ? h('span', { class: 'sy-block-source' }, source) : null), ...content);
}
