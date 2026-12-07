// 系統板對這個系統做過的事：系統出現在中央 IAM 的清單、封存、恢復、誰改了別名（改前、改後），以及規劃中系統的建立、轉為正式、對應、刪除。只增不改，由新到舊。
import { api } from './api.js';
import { h } from './dom.js';
import { when } from './systems-format.js';
import { reportError } from './toast.js';

const PAGE = 20;
const ACTION_LABELS = {
  edit: '修改', confirm: '確認', register: '出現', archive: '封存', restore: '恢復',
  planned_create: '建立規劃中', planned_convert: '轉為正式', planned_link: '對應', planned_delete: '刪除規劃中',
};

const listText = (entry) => {
  const value = entry && entry.value;
  return Array.isArray(value) ? (value.length ? value.join('、') : '（沒有）') : String(value ?? '（沒有）');
};

// 最早那版系統板寫進去的出現紀錄結尾有「（交接資料待補）」——交接那一套已經拿掉，顯示時把它去掉（紀錄本身不改）。
const summaryOf = (event) => String(event.summary || '').replace(/（交接資料待補）/g, '');

export function eventItem(event) {
  const hasDiff = (event.action === 'edit' || event.action === 'planned_link') && (event.before || event.after); // 對應到正式系統時，稱呼併入前後的樣子
  return h('li', { class: `sy-ev ${event.action}` },
    h('div', { class: 'sy-ev-head' },
      h('span', { class: 'sy-badge off' }, ACTION_LABELS[event.action] || event.action),
      h('b', null, event.actorName), h('span', null, summaryOf(event)),
      h('time', { datetime: event.at }, when(event.at))),
    hasDiff ? h('details', null, h('summary', null, '看改前與改後'),
      h('div', { class: 'sy-diff' },
        h('div', { class: 'sy-before' }, h('b', null, '之前'), listText(event.before)),
        h('div', { class: 'sy-after' }, h('b', null, '之後'), listText(event.after)))) : null);
}

// 紀錄清單：第一次顯示時才載入；改完別名之後呼叫 reload() 就會看到最新的紀錄。
export function historyPanel(clientId) {
  const list = h('ul', { class: 'sy-hist' }, h('li', { class: 'rp-note' }, '載入中…'));
  const foot = h('div', { class: 'sy-hist-foot' });
  const el = h('div', null, list, foot);
  let oldest = null;

  async function load(append) {
    try {
      const query = new URLSearchParams({ limit: String(PAGE) });
      if (append && oldest) query.set('before', String(oldest));
      const result = await api.get(`/api/systems/${encodeURIComponent(clientId)}/history?${query}`);
      if (!append) list.replaceChildren();
      if (!result.events.length && !append) list.append(h('li', { class: 'rp-note' }, '還沒有任何紀錄。'));
      result.events.forEach((event) => list.append(eventItem(event)));
      if (result.events.length) oldest = result.events[result.events.length - 1].id;
      foot.replaceChildren(...(result.more ? [h('button', { class: 'btn sm', type: 'button', onClick: () => load(true) }, '載入更早的紀錄')] : []));
    } catch (error) { reportError(error); }
  }
  load(false);
  return { el, reload: () => { oldest = null; return load(false); } };
}
