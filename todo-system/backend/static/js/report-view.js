// 月報頁的畫面零件：數字方塊、各個「列表」（完成、新增、有進展、逾期、需求、下月到期、各看板、依成員）。
// 全部用 DOM 建立（不經過 innerHTML）：卡片標題是別人打的字，不可能變成標籤。
import { h } from './dom.js';

const PREVIEW = 8;
const expanded = new Set();

const dayLabel = (day) => (day ? `${Number(day.slice(5, 7))}/${Number(day.slice(8, 10))}` : '');
const names = (list) => (list && list.length ? `負責：${list.join('、')}` : '');

function cardTitle(entry) {
  const title = entry.title || (entry.cardId ? `卡片 #${entry.cardId}` : '（沒有標題）');
  if (entry.exists && entry.boardId) {
    return h('a', { class: 'rp-title', href: `/?board=${entry.boardId}&card=${entry.cardId}`, title: '在看板上開啟這張卡片' }, title);
  }
  return h('span', { class: 'rp-title gone' }, title, entry.cardId ? h('em', null, '已刪除') : null);
}

function miniCard(entry, stripe, meta) {
  return h('li', { class: `rp-card ${stripe}` },
    cardTitle(entry),
    h('div', { class: 'rp-sub' }, entry.boardTitle ? h('span', { class: 'rp-crumb' }, entry.boardTitle) : null, meta.filter(Boolean).map((text) => h('span', null, text))));
}

// 清單太長時先顯示前幾筆，其餘按鈕展開（展開狀態記在記憶體，重新載入同一份月報時不會收回去）。
function listSection(key, title, entries, render, { emptyText, note, truncated } = {}) {
  const open = expanded.has(key);
  const shown = open ? entries : entries.slice(0, PREVIEW);
  return h('section', { class: 'hist-list rp-list', dataset: { list: key } },
    h('div', { class: 'hist-strip' }, h('h2', null, title), h('span', { class: 'hist-strip-n' }, String(entries.length))),
    h('div', { class: 'hist-list-body' },
      note ? h('p', { class: 'rp-note' }, note) : null,
      entries.length ? h('ul', { class: 'rp-cards' }, shown.map(render)) : h('p', { class: 'rp-empty' }, emptyText || '沒有'),
      entries.length > PREVIEW
        ? h('button', { class: 'btn ghost sm rp-more', type: 'button', onClick: (event) => { if (open) expanded.delete(key); else expanded.add(key); event.currentTarget.dispatchEvent(new CustomEvent('rp-toggle', { bubbles: true })); } }, open ? '收合' : `顯示全部 ${entries.length} 張`)
        : null,
      truncated ? h('p', { class: 'rp-note' }, '清單太長，只保留最近的 200 筆。') : null));
}

export function tiles(totals) {
  const items = [
    ['新增卡片', totals.created, 'blue'], ['完成卡片', totals.completed, 'green'], ['移動卡片', totals.moved, 'purple'],
    ['完成待辦項目', totals.itemsDone, 'teal'], ['留言', totals.comments, 'orange'],
  ];
  return h('div', { class: 'rp-tiles' }, items.map(([label, value, color]) =>
    h('div', { class: `rp-tile ${color}` }, h('span', { class: 'rp-tile-n' }, String(value)), h('span', { class: 'rp-tile-label' }, label))));
}

function progressText(card) {
  return [
    card.moved ? `移動 ${card.moved}` : '', card.itemsDone ? `完成待辦 ${card.itemsDone}` : '', card.comments ? `留言 ${card.comments}` : '',
    card.descriptions ? `改描述 ${card.descriptions}` : '', card.attachments ? `附件 ${card.attachments}` : '', card.requestUpdates ? `需求更新 ${card.requestUpdates}` : '',
  ].filter(Boolean).join('・');
}

function boardsList(boards) {
  const active = boards.filter((board) => ['created', 'completed', 'moved', 'itemsDone', 'comments'].some((key) => board[key]));
  return h('section', { class: 'hist-list rp-list', dataset: { list: 'boards' } },
    h('div', { class: 'hist-strip' }, h('h2', null, '各看板'), h('span', { class: 'hist-strip-n' }, String(active.length))),
    h('div', { class: 'hist-list-body' },
      active.length
        ? h('ul', { class: 'rp-cards' }, active.map((board) => h('li', { class: 'rp-card orange' },
          h('span', { class: 'rp-title' }, board.title),
          h('div', { class: 'rp-sub rp-counts' },
            [['新增', 'created'], ['完成', 'completed'], ['移動', 'moved'], ['待辦', 'itemsDone'], ['留言', 'comments']].map(([label, key]) => h('span', null, `${label} `, h('b', null, String(board[key]))))))))
        : h('p', { class: 'rp-empty' }, '這個月各看板沒有操作紀錄。')));
}

function requestsList(requests, truncated) {
  const statuses = Object.entries(requests.byStatus);
  return h('section', { class: 'hist-list rp-list', dataset: { list: 'requests' } },
    h('div', { class: 'hist-strip' }, h('h2', null, '需求提報系統'), h('span', { class: 'hist-strip-n' }, String(requests.created))),
    h('div', { class: 'hist-list-body' },
      statuses.length ? h('div', { class: 'hist-chips' }, statuses.map(([status, count]) => h('span', { class: 'rp-status' }, `${status} `, h('b', null, String(count))))) : null,
      requests.items.length
        ? h('ul', { class: 'rp-cards' }, requests.items.slice(0, expanded.has('requests') ? undefined : PREVIEW).map((item) =>
          miniCard({ ...item, boardTitle: '' }, 'pink', [item.ref, item.status, dayLabel(item.date) && `${dayLabel(item.date)} 送來`])))
        : h('p', { class: 'rp-empty' }, '這個月沒有從需求提報系統新增的需求。'),
      requests.items.length > PREVIEW
        ? h('button', { class: 'btn ghost sm rp-more', type: 'button', onClick: (event) => { if (expanded.has('requests')) expanded.delete('requests'); else expanded.add('requests'); event.currentTarget.dispatchEvent(new CustomEvent('rp-toggle', { bubbles: true })); } }, expanded.has('requests') ? '收合' : `顯示全部 ${requests.items.length} 筆`)
        : null,
      truncated ? h('p', { class: 'rp-note' }, '清單太長，只保留最近的 200 筆。') : null));
}

function membersList(members) {
  return h('details', { class: 'hist-list rp-list rp-members', dataset: { list: 'members' } },
    h('summary', { class: 'hist-strip' }, h('h2', null, '依成員'), h('span', { class: 'hist-strip-n' }, String(members.length))),
    h('div', { class: 'hist-list-body' },
      h('p', { class: 'rp-note' }, '只是數字素材，依姓名排列、不排名；月報底稿不放個人件數。'),
      members.length
        ? h('ul', { class: 'rp-cards' }, members.map((member) => h('li', { class: 'rp-card gray' },
          h('span', { class: 'rp-title' }, member.name),
          h('div', { class: 'rp-sub rp-counts' },
            [['新增', 'created'], ['完成', 'completed'], ['移動', 'moved'], ['待辦', 'itemsDone'], ['留言', 'comments']].map(([label, key]) => h('span', null, `${label} `, h('b', null, String(member[key]))))))))
        : h('p', { class: 'rp-empty' }, '沒有人工操作紀錄。')));
}

export function lists(data) {
  const t = data.truncated;
  return h('div', { class: 'rp-grid' },
    listSection('completed', '本月完成的卡片', data.completedCards,
      (card) => miniCard(card, 'green', [`${dayLabel(card.doneDate)} 完成`, names(card.members)]),
      { emptyText: '這個月沒有標示完成的卡片。', truncated: t.completedCards }),
    listSection('progress', '有進展、還沒完成', data.progressCards,
      (card) => miniCard(card, 'orange', [progressText(card), `最近 ${dayLabel(card.lastDay)}`, names(card.members)]),
      { emptyText: '這個月沒有進行中的卡片有進展。', note: '本月有移動、完成待辦、留言、改描述、附件或需求更新，到月底還沒完成的卡片。', truncated: t.progressCards }),
    listSection('created', '本月新增的卡片', data.createdCards,
      (card) => miniCard(card, 'blue', [`${dayLabel(card.date)} ${card.system ? '需求自動建立' : `${card.by} 新增`}`]),
      { emptyText: '這個月沒有新增的卡片。', truncated: t.createdCards }),
    listSection('overdue', '逾期未完成', data.overdueCards,
      (card) => miniCard(card, 'red', [`${card.dueLabel || '到期'} ${card.dueDate}`, `逾期 ${card.daysOverdue} 天`, names(card.members)]),
      { emptyText: '整理當下沒有逾期未完成的卡片。', note: '這一項是整理當下的現況（不是歷史）。' }),
    requestsList(data.requests, t.requests),
    listSection('upcoming', '下月到期、尚未完成', data.upcomingCards,
      (card) => miniCard(card, 'teal', [`${card.dueLabel || '到期'} ${card.dueDate}`, names(card.members)]),
      { emptyText: '下個月沒有到期的卡片。', note: '給「下月預計工作」當素材。' }),
    boardsList(data.boards),
    membersList(data.members));
}
