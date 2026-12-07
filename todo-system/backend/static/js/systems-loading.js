// 點開系統時先出現的視窗外殼：版型跟真正的視窗一樣（標題、關閉、左右兩欄），內容用灰色骨架。
// 系統的完整資料（Git、卡片、企劃書、系統設置）要現讀一下，讀好之後整個換成真的視窗（createDetail）。
// 點了卻沒有任何畫面回應，使用者會以為沒點到；先開視窗就看得到「正在打開這個系統」。
import { h } from './dom.js';
import { icon } from './icons.js';

const bar = (width) => h('span', { class: `sy-sk-bar ${width}` });

export function loadingDetail(name, ctx) {
  const modal = h('div', { class: 'modal sy-modal sy-modal-loading', role: 'dialog', 'aria-modal': 'true', 'aria-busy': 'true', 'aria-label': name || '系統' },
    h('div', { class: 'modal-head' }, h('span', { class: 'sy-sk-pill' }), h('span', { class: 'spacer' }),
      h('button', { class: 'icon-btn', type: 'button', 'aria-label': '關閉', onClick: () => ctx.close() }, icon('x'))),
    h('div', { class: 'modal-body' },
      h('div', { class: 'modal-main' },
        h('h2', { class: 'sy-sk-name' }, name || '載入中…'),
        h('p', { class: 'sy-sk-note', role: 'status' }, '正在讀取這個系統的進度…'),
        bar('w80'), bar('w60'), bar('w90'), bar('w40')),
      h('div', { class: 'modal-side' }, bar('w60'), bar('w80'), bar('w40'))));
  return h('div', { class: 'modal-backdrop', onMousedown: (event) => { if (event.target === event.currentTarget) ctx.close(); } }, modal);
}
