// 學習頁的清單：學習紀錄（每次學習與它的明細）、知識條目、管理者在 RAG 做的整理。全部用 DOM 文字節點，不經過 innerHTML。
import { api } from './api.js';
import { h } from './dom.js';
import { icon } from './icons.js';
import { reportError } from './toast.js';

export const ACTION_LABELS = {
  added: '新增', updated: '更新', merged: '合併', skipped: '略過', removed: '移除', dropped: '丟掉',
  admin_created: '管理者新增', admin_edited: '管理者修改', admin_disabled: '管理者停用', admin_enabled: '重新啟用', admin_deleted: '管理者刪除',
};
const ACTION_TONE = { added: 'green', updated: 'blue', merged: 'teal', skipped: 'gray', removed: 'orange', dropped: 'red' };
export const RUN_KINDS = { daily: '每日自動學習', initial: '初次學習', manual: '立即學習', report: '最終版學習' };
export const RUN_STATUS = { queued: '排隊中', running: '進行中', done: '完成', failed: '失敗', skipped: '沒有新內容', interrupted: '已中斷' };
const STATE_LABELS = { active: '使用中', disabled: '已停用', removed: '來源已刪除', deleted: '已刪除' };

export const when = (iso) => {
  if (!iso) return '—';
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString('zh-TW', { hour12: false, dateStyle: 'medium', timeStyle: 'short' });
};

// 一條來源：卡片、留言、附件連到看板上的那張卡片；最終版連到月報頁。
export function sourceLink(source) {
  if (source.t === 'report') return h('a', { href: `/reports?month=${source.month}&tab=final` }, `${source.month} 月報最終版`);
  const cardId = source.t === 'card' ? source.id : source.card;
  const label = source.t === 'attachment' ? `附件《${source.name || ''}》` : (source.t === 'comment' ? '留言' : '卡片');
  const text = `${label}${source.label ? `：${source.label}` : ''}`;
  return cardId ? h('a', { href: `/?card=${cardId}`, title: '在看板上開啟這張卡片' }, text) : h('span', null, text);
}

function sources(list) {
  if (!list || !list.length) return null;
  return h('div', { class: 'ln-sources' }, h('span', null, '來源：'), ...list.slice(0, 6).flatMap((source, index) => [index ? '、' : null, sourceLink(source)]), list.length > 6 ? ` …共 ${list.length} 個` : null);
}

function diff(before, after) {
  if (!before && !after) return null;
  return h('div', { class: 'ln-diff' },
    before ? h('div', { class: 'ln-before' }, h('b', null, '之前'), before) : null,
    after ? h('div', { class: 'ln-after' }, h('b', null, '之後'), after) : null);
}

const FOLD_TOOLS_MIN = 3; // 條目多到這個數量才放「全部展開／全部收合」

// 可收合的條目：標題列一直看得到，內容收在裡面；沒有內容可收的就只是一列（不顯示收合箭頭）。
function foldable(cls, head, content, { open = false, onToggle = null } = {}) {
  const parts = content.filter(Boolean);
  if (!parts.length) return h('div', { class: `${cls} ln-flat` }, h('div', { class: 'ln-fold-head' }, ...head));
  const card = h('details', { class: `${cls} ln-fold`, open }, h('summary', { class: 'ln-fold-head' }, ...head), h('div', { class: 'ln-fold-body' }, ...parts));
  if (onToggle) card.addEventListener('toggle', () => onToggle(card.open));
  return card;
}

// 一排條目上方的「全部展開／全部收合」。cards 是那一排條目（只有可收合的才會動）。
export function foldTools(cards) {
  const folds = cards.filter((card) => card.localName === 'details');
  if (folds.length < FOLD_TOOLS_MIN) return null;
  const all = (open) => () => { folds.forEach((card) => { card.open = open; }); };
  return h('span', { class: 'ln-fold-tools' },
    h('button', { class: 'btn ghost sm', type: 'button', onClick: all(true) }, '全部展開'),
    h('button', { class: 'btn ghost sm', type: 'button', onClick: all(false) }, '全部收合'));
}

export function itemCard(item, options = {}) {
  return foldable(`ln-item ${ACTION_TONE[item.action] || 'gray'}`, [
    h('span', { class: 'ln-act' }, ACTION_LABELS[item.action] || item.action),
    item.kindLabel ? h('span', { class: 'ln-kind' }, item.kindLabel) : null,
    h('strong', null, item.title || '（沒有標題）'),
    item.ref ? h('span', { class: 'ln-ref' }, item.ref) : null,
    item.actor && item.actor !== 'system' ? h('span', { class: 'ln-who' }, `${item.actor}・${when(item.occurredAt)}`) : null,
  ], [
    item.reason ? h('p', { class: 'ln-reason' }, item.reason) : null,
    diff(item.before, item.after),
    sources(item.sources),
  ], options);
}

// 一次學習／管理者整理的明細清單：上方有「全部展開／全部收合」。
function itemList(items) {
  const cards = items.map((item) => itemCard(item));
  const tools = foldTools(cards);
  return h('div', { class: 'ln-items-wrap' }, tools ? h('div', { class: 'ln-fold-bar' }, h('span', { class: 'rp-note' }, `${items.length} 個項目`), tools) : null, h('div', { class: 'ln-items' }, cards));
}

function counts(run) {
  const parts = [['added', '新增'], ['updated', '更新'], ['merged', '合併'], ['skipped', '略過'], ['removed', '移除'], ['dropped', '丟掉']]
    .filter(([key]) => run[key]).map(([key, label]) => `${label} ${run[key]}`);
  return parts.length ? parts.join('・') : '沒有變動';
}

function runCard(run) {
  const body = h('div', { class: 'ln-run-body' }, h('p', { class: 'rp-note' }, '載入中…'));
  const card = h('details', { class: `ln-run ${run.status}` },
    h('summary', null,
      h('span', { class: 'ln-run-kind' }, RUN_KINDS[run.kind] || run.kind),
      h('span', { class: `ln-run-status ${run.status}` }, RUN_STATUS[run.status] || run.status),
      h('span', { class: 'ln-run-when' }, when(run.finishedAt || run.createdAt)),
      h('span', { class: 'ln-run-counts' }, run.status === 'skipped' ? '這段時間沒有新內容' : counts(run))),
    body);
  let loaded = false;
  card.addEventListener('toggle', async () => {
    if (!card.open || loaded) return;
    loaded = true;
    try {
      const detail = await api.get(`/api/learning/runs/${run.id}`);
      const facts = [
        run.status === 'skipped' && run.step ? run.step : null,
        run.windowStart || run.windowEnd ? `涵蓋 ${run.windowStart ? when(run.windowStart) : '最早'} 到 ${when(run.windowEnd)} 的內容` : null,
        run.kind !== 'report' && run.status !== 'failed' ? `看了 ${run.cardsSeen} 張卡片、${run.commentsSeen} 則留言、${run.attachmentsSeen} 個附件` : null,
        run.sourceRef ? `來源：最終版 ${run.sourceRef.replace('#', ' 第 ')} 次繳交` : null,
        run.createdBy !== 'system' ? `按的人：${run.createdByName}` : '排程自動執行',
        run.ragStatus ? `RAG：${{ pushed: `已推送（世代 ${run.ragGeneration}）`, pending: `沒送出去，之後補送（${run.ragError}）`, disabled: '沒有設定 RAG' }[run.ragStatus]}` : null,
      ].filter(Boolean);
      body.replaceChildren(...[
        h('ul', { class: 'ln-facts' }, facts.map((text) => h('li', null, text))),
        run.error ? h('p', { class: `ln-error${run.status === 'failed' ? ' bad' : ''}` }, run.error) : null,
        detail.items.length ? itemList(detail.items) : h('p', { class: 'rp-note' }, '這次沒有新增、更新或丟掉任何東西。'),
      ].filter(Boolean));
    } catch (error) { loaded = false; reportError(error); }
  });
  return card;
}

export function runsList(runs, onMore) {
  if (!runs.length) return h('p', { class: 'rd-empty' }, '還沒有學習紀錄。先執行「初次學習」。');
  return h('div', { class: 'ln-runs' }, runs.map(runCard), onMore ? h('button', { class: 'btn ghost sm', type: 'button', onClick: onMore }, '載入更早的') : null);
}

export function adminLog(items) {
  return items.length
    ? itemList(items)
    : h('p', { class: 'rd-empty' }, '管理者還沒有在 RAG 整理過任何條目。');
}

// 知識條目：每條一張便條卡片，預設只顯示標題列，點開才看內容；停用的可以重新啟用（RAG 上只看得到使用中的）。
// options.open／options.onToggle：由呼叫的人記住哪幾條是展開的（重畫清單後才不會全部收起來）。
export function entryCard(entry, onState, options = {}) {
  const origin = entry.managed === 'auto' ? '自動學習' : (entry.managed === 'created' ? '管理者新增' : '管理者已整理');
  const stateful = entry.state === 'active' || entry.state === 'disabled';
  return foldable(`ln-entry ${entry.managed}${entry.state !== 'active' ? ' off' : ''}`, [
    h('span', { class: 'ln-kind' }, entry.kindLabel),
    h('strong', null, entry.title),
    h('span', { class: 'spacer' }),
    h('span', { class: `rp-pill${entry.managed === 'auto' ? '' : ' ok'}` }, origin),
    entry.state !== 'active' ? h('span', { class: 'rp-pill warn' }, STATE_LABELS[entry.state]) : null,
    h('span', { class: 'ln-ref' }, entry.ref),
  ], [
    h('p', { class: 'ln-entry-body' }, entry.body),
    entry.note ? h('p', { class: 'ln-reason' }, `備註：${entry.note}`) : null,
    sources(entry.sources),
    h('div', { class: 'ln-entry-foot' },
      h('span', { class: 'ln-who' }, `第 ${entry.revision} 版・${entry.updatedBy === 'system' ? '系統' : entry.updatedBy}・${when(entry.updatedAt)}`),
      stateful ? h('button', { class: 'btn ghost sm', type: 'button', onClick: () => onState(entry, entry.state === 'active' ? 'disabled' : 'active') },
        icon(entry.state === 'active' ? 'x' : 'check'), entry.state === 'active' ? '停用' : '重新啟用') : null),
  ], options);
}
