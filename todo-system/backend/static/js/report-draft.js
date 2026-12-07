// 月報頁的「月報草稿」分頁：請 LLM 產生底稿（背景執行、顯示進度）、版本（可以刪除不滿意的）、直接修改、匯出 Word 底稿。
// 寫法設定與 LLM 連線測試在頁面頂端齒輪打開的小視窗（report-settings.js）。底稿只是參考；真正要交出去的是「最終版繳交」分頁裡繳交的檔案。
// 底稿永遠不會自動寄出或發佈。
// 所有確認都用頁面內的視窗（dialog.js），不依賴瀏覽器內建的 confirm()（有些環境會把它擋掉，按鈕就像沒反應）。
import { api } from './api.js';
import { confirmDialog } from './dialog.js';
import { h } from './dom.js';
import { icon } from './icons.js';
import { pendingTotal, reportDoc } from './report-doc.js';
import { reportError, toast } from './toast.js';

const POLL_MS = 2500;

let state = null; // { month, monthLabel, options, loaded, llm, settings, drafts, version, draft, edited, dirty, job, starting, notice }
let pane = null;
let parts = null; // 畫面上固定的幾塊：只更新有變的那一塊，正在修改的文件不會被進度更新重畫
let closeMore = null; // 目前開著的「⋯」選單的關閉函式
let timer = null;

const when = (iso) => {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString('zh-TW', { hour12: false, dateStyle: 'medium', timeStyle: 'short' });
};
const isActive = (job) => job && ['queued', 'running'].includes(job.status);
const versionLabel = (item) => `版本 ${item.version}・${item.source === 'llm' ? 'LLM 產生' : `${item.createdByName} 修改`}・${when(item.createdAt)}`;

function warnUnsaved(event) {
  event.preventDefault();
  event.returnValue = true;
}

function setDirty(draftState, dirty) {
  if (!draftState || draftState.dirty === dirty) return;
  draftState.dirty = dirty;
  if (dirty) globalThis.addEventListener?.('beforeunload', warnUnsaved);
  else globalThis.removeEventListener?.('beforeunload', warnUnsaved);
}

export function stopDraft() {
  if (closeMore) closeMore();
  clearTimeout(timer);
  timer = null;
  setDirty(state, false);
  state = null;
  pane = null;
  parts = null;
}

// options: { openFinal() }：切到「最終版繳交」分頁
export async function showDraft(container, month, monthLabel, options = {}) {
  pane = container;
  if (!state || state.month !== month) {
    clearTimeout(timer);
    setDirty(state, false);
    state = { month, monthLabel, options, loaded: false, llm: null, settings: null, drafts: [], version: null, draft: null, edited: null, dirty: false, job: null, starting: false, notice: null };
    renderAll();
    await load();
  } else {
    state.options = options;
    renderAll();
  }
}

async function load(selectVersion) {
  const mine = state;
  try {
    const [listing, job] = await Promise.all([api.get(`/api/reports/${mine.month}/drafts`), api.get(`/api/reports/${mine.month}/draft/job`)]);
    if (state !== mine) return;
    Object.assign(mine, { llm: listing.llm, settings: listing.settings, drafts: listing.drafts, job: job.job, loaded: true });
    const wanted = selectVersion || (mine.drafts[0] && mine.drafts[0].version) || null;
    await openVersion(wanted, false);
    poll();
  } catch (error) {
    if (state === mine) { mine.loaded = true; reportError(error); renderAll(); }
  }
}

async function openVersion(version, rerender = true) {
  const mine = state;
  if (version === null) {
    Object.assign(mine, { version: null, draft: null, edited: null });
  } else {
    const draft = await api.get(`/api/reports/${mine.month}/drafts/${version}`);
    if (state !== mine) return;
    Object.assign(mine, { version, draft, edited: JSON.parse(JSON.stringify(draft.content)) });
  }
  setDirty(mine, false);
  if (rerender || state === mine) renderAll();
}

function poll() {
  clearTimeout(timer);
  if (!state || !isActive(state.job)) return;
  const mine = state;
  timer = setTimeout(async () => {
    try {
      const { job } = await api.get(`/api/reports/${mine.month}/draft/job`);
      if (state !== mine) return;
      const wasActive = isActive(mine.job);
      mine.job = job;
      if (wasActive && !isActive(job)) {
        if (job.status === 'done') {
          toast('月報底稿已產生');
          if (mine.dirty) { mine.drafts = (await api.get(`/api/reports/${mine.month}/drafts`)).drafts; mine.notice = { kind: 'info', text: `新的底稿（版本 ${job.draftVersion}）已經產生；你目前的修改還沒存，所以沒有切過去。` }; renderNotice(); renderJob(); renderBar(); return; }
          await load(job.draftVersion);
          return;
        }
        renderJob(); renderBar();
        return;
      }
      renderJob();
      poll();
    } catch { if (state === mine) poll(); }
  }, POLL_MS);
}

// ── 動作 ────────────────────────────────────────────────────────────────

async function generate() {
  const again = state.drafts.length > 0;
  const message = [];
  if (again) message.push('會多出一個新版本，現有的版本都會保留（不滿意的版本之後可以刪掉）。');
  message.push('產生需要幾分鐘，在背景執行，可以先離開這個畫面；與其他系統共用同一套排隊。');
  if (state.dirty) message.push('注意：你目前的修改還沒存成版本，重新產生不會自動存下它們；要保留請先按「儲存為新版本」。');
  if (!await confirmDialog({ title: again ? '要重新產生一版底稿嗎？' : '要產生月報底稿嗎？', message, confirmLabel: again ? '重新產生' : '開始產生' })) return;
  const mine = state;
  mine.starting = true;
  mine.notice = null;
  renderNotice();
  renderBar();
  try {
    const { job } = await api.post(`/api/reports/${mine.month}/draft/generate`);
    if (state !== mine) return;
    mine.job = job;
    renderJob();
    poll();
  } catch (error) {
    if (state === mine) mine.notice = { kind: 'error', text: error && error.message ? error.message : '無法開始產生底稿' };
    reportError(error);
  }
  if (state === mine) { mine.starting = false; renderNotice(); renderBar(); }
}

async function save() {
  try {
    const draft = await api.post(`/api/reports/${state.month}/drafts`, { baseVersion: state.version, content: state.edited });
    toast(`已存成版本 ${draft.version}`);
    await load(draft.version);
  } catch (error) { reportError(error); }
}

async function removeVersion() {
  const { version } = state;
  const item = state.drafts.find((entry) => entry.version === version);
  const message = ['刪除後這一版不會再出現在清單，其他版本不受影響；版本號不會被重複使用。', '（資料庫裡仍留著這筆紀錄，只是畫面上看不到。）'];
  if (state.dirty) message.unshift('這一版上有尚未儲存的修改，也會一起消失。');
  if (!await confirmDialog({ title: `要刪除版本 ${version} 嗎？`, message: [item ? versionLabel(item) : '', ...message], confirmLabel: '刪除這一版', danger: true })) return;
  const mine = state;
  try {
    const result = await api.del(`/api/reports/${mine.month}/drafts/${version}`);
    if (state !== mine) return;
    mine.drafts = result.drafts;
    toast(`已刪除版本 ${version}`);
    await openVersion((mine.drafts[0] && mine.drafts[0].version) || null);
  } catch (error) { reportError(error); }
}

async function switchVersion(picker) {
  if (state.dirty && !await confirmDialog({ title: '要切換版本嗎？', message: '目前的修改還沒存成版本，切換後會捨棄。', confirmLabel: '捨棄並切換', danger: true })) {
    picker.value = String(state.version);
    return;
  }
  try { await openVersion(Number(picker.value)); } catch (error) { reportError(error); }
}

// 設定視窗儲存成功之後：新的主軸清單馬上反映在文件裡（「沒列出的主軸」、主軸下拉）與標題上，其他都不動。
export function applySettings(settings) {
  if (!state || !state.loaded) return;
  state.settings = settings;
  renderDoc();
}

// ── 畫面 ────────────────────────────────────────────────────────────────

function docTitle() {
  const [year, month] = state.month.split('-').map(Number);
  return `${year - 1911} 年 ${month} 月${state.settings.teamName}工作月報（草稿）`;
}

function renderNotice() {
  if (!parts) return;
  const { llm } = state;
  // 沒設定 LLM 的時候一直提醒（原本設定區塊會自動展開）；要看缺哪些設定，到頂端齒輪的視窗
  const notice = state.notice || (llm && !llm.configured
    ? { kind: 'info', text: '尚未設定 LLM，所以還不能產生底稿；點頁面右上角的齒輪可以看缺哪些設定。月度摘要與 Word 數字底稿不受影響。' } : null);
  parts.notice.replaceChildren(...(notice ? [h('div', { class: `rp-job ${notice.kind === 'error' ? 'failed' : ''}`, role: notice.kind === 'error' ? 'alert' : 'status' }, notice.text)] : []));
}

function renderJob() {
  if (!parts) return;
  const { job } = state;
  if (!job || job.status === 'done') { parts.job.replaceChildren(); return; }
  if (isActive(job)) {
    parts.job.replaceChildren(h('div', { class: 'rp-job' }, h('strong', null, job.status === 'queued' ? '排隊中…' : '正在產生底稿…'), h('span', null, job.step || ''),
      h('div', { class: 'rp-bar', role: 'progressbar', 'aria-valuenow': String(job.progress), 'aria-valuemin': '0', 'aria-valuemax': '100' }, h('span', { style: { width: `${job.progress}%` } })),
      h('small', null, '在背景執行，可以先離開這個畫面；與其他系統共用同一套排隊。')));
    return;
  }
  parts.job.replaceChildren(h('div', { class: `rp-job ${job.status}` },
    h('strong', null, job.status === 'interrupted' ? '狀態已中斷' : '上一次產生失敗'),
    h('span', null, `${job.error || ''}（${when(job.finishedAt || job.createdAt)}，${job.createdByName}）`)));
}

// 版本列上的按鈕：窄的時候只剩圖示（文字收進 .rp-btn-label，由 CSS 依版本列的寬度決定要不要顯示），所以一定要有 aria-label 與 title。
const barAction = (tag, props, iconName, label, hint) => h(tag, { ...props, 'aria-label': label, title: hint || label }, icon(iconName), h('span', { class: 'rp-btn-label' }, label));

function generateButton() {
  const busy = isActive(state.job) || state.starting;
  const label = state.starting ? '送出中…' : (state.drafts.length ? '重新產生一版' : '產生月報底稿');
  return barAction('button', {
    class: `btn sm rp-act${state.drafts.length ? '' : ' primary'}`, type: 'button', disabled: busy || !state.llm.configured, onClick: generate,
  }, 'sync', label, state.llm.configured ? label : '尚未設定 LLM（點頁面右上角的齒輪，看「LLM 與寫法設定」）');
}

// 低頻、不能反悔的動作收進「⋯」選單，不佔版面、也不會順手點到；真正刪除前還有一次確認視窗（removeVersion）。
function openMoreMenu(button) {
  if (closeMore) { closeMore(); return; }
  const menu = h('div', { class: 'quick-menu rp-more-menu', role: 'menu', 'aria-label': '更多動作' },
    h('button', { class: 'quick-item danger', type: 'button', role: 'menuitem', title: '刪掉這一版底稿（其他版本不受影響）', onClick: () => { const stop = closeMore; if (stop) stop(); removeVersion(); } }, icon('trash'), '刪除這一版'));
  const onOutside = (event) => { if (!menu.contains(event.target) && !button.contains(event.target)) closeMore(); };
  const onKey = (event) => { if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); const back = button; closeMore(); back.focus(); } };
  closeMore = () => {
    document.removeEventListener('mousedown', onOutside, true);
    document.removeEventListener('keydown', onKey, true);
    window.removeEventListener('resize', closeMore);
    window.removeEventListener('scroll', closeMore, true);
    button.setAttribute('aria-expanded', 'false');
    menu.remove();
    closeMore = null;
  };
  document.body.append(menu);
  const rect = button.getBoundingClientRect();
  menu.style.left = `${Math.max(8, Math.min(rect.right - menu.offsetWidth, window.innerWidth - menu.offsetWidth - 8))}px`;
  menu.style.top = `${rect.bottom + 6}px`;
  button.setAttribute('aria-expanded', 'true');
  document.addEventListener('mousedown', onOutside, true);
  document.addEventListener('keydown', onKey, true);
  window.addEventListener('resize', closeMore);
  window.addEventListener('scroll', closeMore, true);
  menu.firstChild.focus({ preventScroll: true });
}

// 版本列永遠只有一列：版本選單可以縮、提示固定佔一格、按鈕窄的時候縮成圖示、再窄就橫向捲動（見 report.css）。
function renderBar() {
  if (!parts) return;
  if (closeMore) closeMore(); // 列要重畫了，開著的選單會失去它的按鈕
  const { drafts, version, draft } = state;
  if (!draft) {
    parts.bar.replaceChildren(h('div', { class: 'rp-versionbar rp-bar-empty' }, h('span', { class: 'rp-pill' }, '還沒有底稿'), h('span', { class: 'spacer' }), generateButton()));
    return;
  }
  const picker = h('select', { class: 'select rp-version', 'aria-label': '版本' }, drafts.map((item) => h('option', { value: String(item.version) }, versionLabel(item))));
  picker.value = String(version);
  picker.addEventListener('change', () => switchVersion(picker));
  const pending = state.dirty ? pendingTotal(state.edited) : draft.pending;
  parts.bar.replaceChildren(h('div', { class: 'rp-versionbar' },
    picker,
    // 兩顆提示固定佔著一格：「未儲存」沒出現的時候也留著空位，按鈕不會跟著動
    h('div', { class: 'rp-flags' },
      pending ? h('span', { class: 'rp-pill warn' }, `${pending} 處待確認`) : h('span', { class: 'rp-pill ok' }, '沒有待確認'),
      h('span', { class: `rp-pill warn${state.dirty ? '' : ' rp-ghost'}`, title: '有尚未儲存的修改；按「儲存為新版本」才會留下', 'aria-hidden': state.dirty ? null : 'true' }, '未儲存')),
    h('span', { class: 'spacer' }),
    barAction('button', { class: 'btn sm primary rp-act rp-act-main', type: 'button', disabled: !state.dirty, onClick: save }, 'check', '儲存為新版本', state.dirty ? '把目前的修改存成新版本' : '沒有尚未儲存的修改'),
    barAction('a', { class: 'btn sm rp-act', href: `/api/reports/${state.month}/drafts/${version}/export.docx` }, 'download', '匯出 Word 底稿', '匯出這一版的 Word 底稿；改好之後到「最終版繳交」繳交'),
    state.options.openFinal ? barAction('button', { class: 'btn sm rp-act', type: 'button', onClick: state.options.openFinal }, 'forward', '去繳交最終版', '到「最終版繳交」繳交改好的月報') : null,
    generateButton(),
    h('button', { class: 'icon-btn rp-more', type: 'button', 'aria-label': '更多', title: '更多（刪除這一版）', 'aria-haspopup': 'menu', 'aria-expanded': 'false', onClick: (event) => openMoreMenu(event.currentTarget) }, icon('dots'))));
}

function renderDoc() {
  if (!parts) return;
  if (!state.draft) {
    parts.doc.replaceChildren(h('div', { class: 'history-empty rp-blank' }, h('strong', null, `${state.monthLabel}還沒有月報底稿`),
      h('span', null, '按「產生月報底稿」，系統會把這個月卡片上的留言、完成的待辦整理給 LLM，照管理部現行月報的格式寫出「本月完成了什麼」。每一段都附依據，沒把握的標「待確認」。底稿只是參考，不會自動寄出；改好之後請到「最終版繳交」繳交最終版。')));
    return;
  }
  const settings = state.settings;
  const month = Number(state.month.split('-')[1]);
  parts.doc.replaceChildren(reportDoc({
    content: state.edited, facts: state.draft.facts, axes: settings.axes, systems: settings.systems, title: docTitle(), month, nextMonth: (month % 12) + 1,
    onChange: () => { setDirty(state, true); renderBar(); },
  }));
}

function renderAll() {
  if (!pane || !state) return;
  if (!state.loaded) { pane.replaceChildren(h('p', { class: 'history-empty' }, '載入中…')); parts = null; return; }
  parts = { notice: h('div'), job: h('div'), bar: h('div'), doc: h('div', { class: 'rd-host' }) };
  pane.replaceChildren(parts.notice, parts.job, parts.bar, parts.doc);
  renderNotice();
  renderJob();
  renderBar();
  renderDoc();
}
