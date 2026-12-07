// 月報頁（只有管理部看得到）：選月份；三個分頁——數字摘要（月度摘要快照、整理／重新整理、匯出數字底稿）、月報草稿（LLM 底稿，參考用）、
// 最終版繳交（把手動修改後的 Word 檔繳交進來）。
// 摘要的數字全部由系統從歷史紀錄計算（沒有 LLM）；快照存起來之後，卡片再怎麼改、刪，這份月報的依據都不會變。
import { api } from './api.js';
import { applyStoredTheme, mountTopbar } from './admin-page.js';
import { confirmDialog } from './dialog.js';
import { $, h, replace } from './dom.js';
import { icon } from './icons.js';
import { applySettings, showDraft, stopDraft } from './report-draft.js';
import { showFinal, stopFinal } from './report-final.js';
import { openSettings } from './report-settings.js';
import { lists, tiles } from './report-view.js';
import { state } from './store.js';
import { reportError, toast } from './toast.js';

let months = [];
let auto = null;
let month = '';
let tab = 'summary'; // summary＝數字摘要；draft＝月報草稿；final＝最終版繳交
let view = null; // { month, isCurrent, snapshot }
let busy = false;
let seq = 0;

const monthLabel = (key) => `${key.slice(0, 4)} 年 ${Number(key.slice(5, 7))} 月`;

function whenLabel(iso) {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString('zh-TW', { hour12: false, dateStyle: 'medium', timeStyle: 'short' });
}

function readUrl() {
  const params = new URLSearchParams(location.search);
  const wanted = params.get('month');
  month = months.some((item) => item.month === wanted) ? wanted : (months[0] ? months[0].month : '');
  const wantedTab = params.get('tab');
  tab = wantedTab === 'draft' || wantedTab === 'final' ? wantedTab : 'summary';
}

function writeUrl() {
  const params = new URLSearchParams();
  if (month) params.set('month', month);
  if (tab !== 'summary') params.set('tab', tab);
  const url = new URL(location.href);
  url.search = params.toString() ? `?${params}` : '';
  history.replaceState(null, '', url);
}

function setTab(next) {
  if (next === tab) return;
  stopTabs();
  tab = next;
  writeUrl();
  render();
}

function stopTabs() {
  stopDraft();
  stopFinal();
}

function tabs() {
  const button = (key, label) => h('button', { class: `rp-tab${tab === key ? ' active' : ''}`, type: 'button', role: 'tab', 'aria-selected': String(tab === key), onClick: () => setTab(key) }, label);
  return h('div', { class: 'rp-tabs', role: 'tablist' }, button('summary', '數字摘要'), button('draft', '月報草稿'), button('final', '最終版繳交'));
}

function step(delta) {
  const index = months.findIndex((item) => item.month === month) + delta;
  if (index >= 0 && index < months.length) select(months[index].month);
}

function header() {
  const index = months.findIndex((item) => item.month === month);
  const picker = h('select', { class: 'select rp-month', id: 'rp-month', 'aria-label': '月份' },
    months.map((item) => h('option', { value: item.month }, `${monthLabel(item.month)}${item.isCurrent ? '（本月）' : ''}${item.hasSnapshot ? ' ✓' : ''}`)));
  picker.value = month;
  picker.addEventListener('change', () => select(picker.value));
  const snapshot = view && view.snapshot;
  return h('div', { class: 'hist-head' },
    h('h1', null, '月報'),
    h('div', { class: 'rp-nav' },
      h('button', { class: 'icon-btn', type: 'button', title: '前一個月', 'aria-label': '前一個月', disabled: index >= months.length - 1, onClick: () => step(1) }, icon('back')),
      picker,
      h('button', { class: 'icon-btn rp-next', type: 'button', title: '後一個月', 'aria-label': '後一個月', disabled: index <= 0, onClick: () => step(-1) }, icon('forward'))),
    h('span', { class: 'spacer' }),
    // 月報草稿的寫法設定（團隊名稱、計畫主軸、系統）與 LLM 連線測試：頂端一顆小齒輪，打開小視窗
    tab !== 'draft' ? null : h('button', {
      class: 'icon-btn rp-gear', id: 'rp-settings', type: 'button', title: 'LLM 與寫法設定', 'aria-label': 'LLM 與寫法設定', 'aria-haspopup': 'dialog',
      onClick: (event) => openSettings({ opener: event.currentTarget, onSaved: applySettings }),
    }, icon('settings')),
    tab !== 'summary' ? null : h('button', { class: 'btn sm', id: 'rp-refresh', type: 'button', disabled: busy || !month, onClick: refresh }, icon('sync'), snapshot ? '重新整理' : '整理這個月'),
    tab !== 'summary' ? null : (snapshot
      ? h('a', { class: 'btn sm', id: 'rp-export', href: `/api/reports/${month}/export.docx`, title: '只有系統算的數字與清單（不含 LLM 草稿）' }, icon('download'), '匯出數字底稿')
      : h('button', { class: 'btn sm', id: 'rp-export', type: 'button', disabled: true, title: '要先整理這個月才能匯出' }, icon('download'), '匯出數字底稿')));
}

function notes(snapshot) {
  const data = snapshot.data;
  const lines = [
    `整理於 ${whenLabel(snapshot.generatedAt)}（${snapshot.auto ? '每月自動整理' : `${snapshot.generatedByName || snapshot.generatedBy}按的${snapshot.refreshCount ? `，重新整理過 ${snapshot.refreshCount} 次` : ''}`}）。`
      + `以下是那個當下的內容，之後卡片再怎麼改、刪都不會變；要更新請按「重新整理」。`,
  ];
  if (data.partialHistory) {
    lines.push(data.historyFirstDay
      ? `歷史紀錄從 ${data.historyFirstDay} 才開始，這個月在那之前的操作沒有紀錄，數字可能偏少。`
      : '目前還沒有任何歷史紀錄。');
  }
  const current = months.find((item) => item.month === month);
  if (current && current.isCurrent) lines.push('這是本月到目前為止的內容；每月 1 日會自動整理上個月。');
  return h('div', { class: 'rp-notes' }, lines.map((line) => h('p', null, line)));
}

function render() {
  const root = $('#report');
  if (!months.length) {
    replace(root, header(), h('div', { class: 'history-empty' }, '還沒有任何歷史紀錄，所以沒有月份可以整理。'));
    return;
  }
  if (tab === 'draft' || tab === 'final') {
    const pane = h('div', { id: 'rp-pane' });
    replace(root, header(), tabs(), pane);
    if (tab === 'draft') showDraft(pane, month, monthLabel(month), { openFinal: () => setTab('final') });
    else showFinal(pane, month, monthLabel(month));
    return;
  }
  if (!view) {
    replace(root, header(), tabs(), h('p', { class: 'history-empty' }, '載入中…'));
    return;
  }
  if (!view.snapshot) {
    replace(root, header(), tabs(), h('div', { class: 'history-empty rp-blank' },
      h('strong', null, `${monthLabel(month)}還沒有整理`),
      h('span', null, `按「整理這個月」，系統會依歷史紀錄算出這個月的數字與清單，存成一份快照。${auto && !auto.enabled ? '（每月 1 日的自動整理目前已關閉。）' : '每月 1 日也會自動整理上個月。'}`),
      h('button', { class: 'btn primary', type: 'button', onClick: refresh }, icon('sync'), '整理這個月')));
    return;
  }
  const data = view.snapshot.data;
  replace(root, header(), tabs(), notes(view.snapshot), tiles(data.totals), lists(data));
}

async function select(next) {
  stopTabs();
  month = next;
  view = null;
  writeUrl();
  render();
  const mine = ++seq;
  try {
    const result = await api.get(`/api/reports/${month}`);
    if (mine !== seq) return;
    view = result;
  } catch (error) {
    if (mine === seq) reportError(error);
  }
  if (mine === seq) render();
}

async function refresh() {
  if (busy || !month) return;
  if (view && view.snapshot && !await confirmDialog({
    title: `要重新整理「${monthLabel(month)}」嗎？`,
    message: `會用現在的資料覆蓋目前這份快照（${whenLabel(view.snapshot.generatedAt)} 整理的）。`,
    confirmLabel: '重新整理',
  })) return;
  busy = true;
  render();
  const mine = ++seq;
  try {
    const result = await api.post(`/api/reports/${month}/refresh`);
    if (mine === seq) {
      view = result;
      const item = months.find((entry) => entry.month === month);
      if (item) Object.assign(item, { hasSnapshot: true, generatedAt: result.snapshot.generatedAt, generatedBy: result.snapshot.generatedBy });
      toast(`已整理 ${monthLabel(month)}`);
    }
  } catch (error) {
    reportError(error);
  }
  busy = false;
  render();
}

async function boot() {
  try {
    state.me = await api.get('/api/me');
    applyStoredTheme(state.me);
    const result = await api.get('/api/reports/months');
    months = result.months;
    auto = result.auto;
  } catch (error) {
    reportError(error);
    replace($('#report'), h('p', { class: 'history-empty' }, '無法載入月報，請重新整理或稍後再試。'));
    return;
  }
  mountTopbar('月報', 'reports');
  $('#report').addEventListener('rp-toggle', render);
  readUrl();
  if (!month) { render(); return; }
  await select(month);
}

boot();
