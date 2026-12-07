// 歷史頁的時間軸：依日期分組，每一列是「誰、什麼時候、做了什麼、在哪張卡片」，有改動內容的可以展開看改前改後。
// 全部用 DOM 建立（不經過 innerHTML）：卡片標題、留言這些是別人打的字，不可能變成標籤。
import { avatarEl } from './avatar.js';
import { h } from './dom.js';
import { icon } from './icons.js';

const WEEKDAYS = ['日', '一', '二', '三', '四', '五', '六'];
const PREVIEW_CHARS = 400;

export function dayLabel(day) {
  const [year, month, date] = day.split('-').map(Number);
  const weekday = WEEKDAYS[new Date(Date.UTC(year, month - 1, date)).getUTCDay()];
  return `${year} 年 ${month} 月 ${date} 日（週${weekday}）`;
}

// 長文字（描述、留言）先顯示前面一段，要看全部再展開。
function longText(text) {
  const value = String(text ?? '');
  if (value.length <= PREVIEW_CHARS) return h('div', { class: 'ev-text' }, value);
  const body = h('div', { class: 'ev-text' }, `${value.slice(0, PREVIEW_CHARS)}…`);
  const toggle = h('button', { class: 'ev-more', type: 'button' }, `顯示全部（${value.length} 字）`);
  let open = false;
  toggle.addEventListener('click', () => {
    open = !open;
    body.textContent = open ? value : `${value.slice(0, PREVIEW_CHARS)}…`;
    toggle.textContent = open ? '收合' : `顯示全部（${value.length} 字）`;
  });
  return h('div', { class: 'ev-long' }, body, toggle);
}

function changeBlock(change) {
  const hasBefore = Object.prototype.hasOwnProperty.call(change, 'before');
  const hasAfter = Object.prototype.hasOwnProperty.call(change, 'after');
  const empty = h('div', { class: 'ev-text empty' }, '（空白）');
  const side = (cls, label, value) => h('div', { class: `ev-side ${cls}` }, h('span', { class: 'ev-side-label' }, label), value === '' || value === null ? empty.cloneNode(true) : longText(value));
  return h('div', { class: 'ev-change' },
    h('div', { class: 'ev-field' }, change.field),
    h('div', { class: 'ev-sides' },
      hasBefore ? side('before', hasAfter ? '原本' : '刪除前的內容', change.before) : null,
      hasAfter ? side('after', hasBefore ? '改成' : '內容', change.after) : null));
}

function trail(event) {
  const parts = [];
  if (event.boardTitle) parts.push(h('span', { class: 'ev-crumb' }, event.boardTitle));
  if (event.listTitle) parts.push(h('span', { class: 'ev-crumb' }, event.listTitle));
  if (event.cardId) {
    const title = event.cardTitle || `卡片 #${event.cardId}`;
    if (event.cardExists && event.cardBoardId) {
      parts.push(h('a', { class: 'ev-crumb is-card', href: `/?board=${event.cardBoardId}&card=${event.cardId}`, title: '在看板上開啟這張卡片' }, icon('external'), title));
    } else {
      parts.push(h('span', { class: 'ev-crumb is-card is-gone', title: '這張卡片已經被刪除，紀錄裡的內容仍然保留' }, title, h('em', null, '卡片已刪除')));
    }
  }
  return parts.flatMap((part, index) => (index ? [h('span', { class: 'ev-sep', 'aria-hidden': 'true' }, '›'), part] : [part]));
}

// 改前改後的內容如果一句話的說明裡已經全部講完了（例如「將列表『研究』改名為『研究與評估』」），就不再多放一個展開鈕。
export function informativeChanges(event) {
  const summary = event.summary || '';
  const shown = (value) => value === undefined || value === null || value === '' || (String(value).length <= 60 && summary.includes(String(value)));
  return (event.changes || []).filter((change) => !(shown(change.before) && shown(change.after)));
}

export function eventRow(event) {
  const system = event.source === 'system';
  const changes = informativeChanges(event);
  return h('li', { class: `ev g-${event.group} ${system ? 'system' : ''}`.trim(), dataset: { id: event.id } },
    h('div', { class: 'ev-head' },
      avatarEl(event.actorUsername, event.actorName, 'sm'),
      h('strong', { class: 'ev-actor' }, event.actorName),
      system ? h('span', { class: 'ev-flag' }, '系統自動') : null,
      event.imported ? h('span', { class: 'ev-flag', title: '上線時從卡片活動帶入的紀錄；看板、列表、卡片名稱是帶入當下的名稱，不一定是當時的名稱' }, '匯入') : null,
      h('time', { class: 'ev-time', datetime: event.at, title: `${event.day} ${event.time}` }, event.time.slice(0, 5))),
    h('div', { class: 'ev-summary' }, event.summary),
    h('div', { class: 'ev-meta' }, h('span', { class: 'ev-kind' }, event.actionLabel), h('div', { class: 'ev-trail' }, trail(event))),
    changes.length
      ? h('details', { class: 'ev-changes' }, h('summary', null, changes.some((change) => 'before' in change && 'after' in change) ? '看改了什麼' : '看內容'), changes.map(changeBlock))
      : null);
}

// 把事件依日期分組畫成「列表」（日期標題橫條＋那天的事件卡片）。接續載入時，同一天的事件接在最後面。
// 每天的筆數顯示在標題右邊；還有更多頁沒載入時，最後一天可能只載入一部分，那天先不顯示筆數（免得顯示成不完整的數字）。
export function appendEvents(container, events, hasMore = false) {
  let section = container.lastElementChild;
  for (const event of events) {
    if (!section || section.dataset.day !== event.day) {
      section = h('section', { class: 'day', dataset: { day: event.day } },
        h('div', { class: 'hist-strip day-head' }, h('h2', null, dayLabel(event.day)), h('span', { class: 'hist-strip-n day-count' })),
        h('ol', { class: 'day-list' }));
      container.append(section);
    }
    section.querySelector('.day-list').append(eventRow(event));
  }
  const sections = [...container.children];
  sections.forEach((item, index) => {
    const count = item.querySelector('.day-count');
    count.textContent = String(item.querySelectorAll('.ev').length);
    count.hidden = hasMore && index === sections.length - 1;
  });
}
