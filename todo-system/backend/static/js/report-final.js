// 月報頁的「最終版繳交」分頁：管理部把「手動修改後、真的要交出去的月報」（Word 檔）繳交到這裡。
// 底稿只是參考；每次繳交是一筆、舊的都保留，最新一筆沒被撤回的就是這個月的最終版。
// 繳交後系統會自動學習這份最終版（寫法、知識、管理部的人與職責，寫進管理部知識庫）；學習的結果與紀錄在「知識庫」頁。
import { api } from './api.js';
import { confirmDialog } from './dialog.js';
import { h } from './dom.js';
import { icon } from './icons.js';
import { reportError, toast } from './toast.js';

let state = null; // { month, monthLabel, loaded, finals, drafts, file, note, basedOn, busy, error, llmConfigured }
let pane = null;
let timer = null;

const learningActive = () => Boolean(state && state.finals.some((entry) => entry.learning && ['queued', 'running'].includes(entry.learning.status)));

// 還有最終版在學習時，每幾秒看一次結果（只重畫這個分頁）。
function pollLearning() {
  clearTimeout(timer);
  if (!learningActive()) return;
  const mine = state;
  timer = setTimeout(async () => {
    try {
      const result = await api.get(`/api/reports/${mine.month}/finals`);
      if (state !== mine) return;
      mine.finals = result.finals;
      render();
    } catch { /* 下一輪再試 */ }
    if (state === mine) pollLearning();
  }, 3000);
}

const when = (iso) => {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString('zh-TW', { hour12: false, dateStyle: 'medium', timeStyle: 'short' });
};
const size = (bytes) => (bytes >= 1024 * 1024 ? `${(bytes / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`);

export function stopFinal() {
  clearTimeout(timer);
  state = null;
  pane = null;
}

export async function showFinal(container, month, monthLabel) {
  pane = container;
  if (state && state.month === month) { render(); return; }
  state = { month, monthLabel, loaded: false, finals: [], drafts: [], file: null, note: '', basedOn: '', busy: false, error: '' };
  render();
  const mine = state;
  try {
    const [finals, drafts] = await Promise.all([api.get(`/api/reports/${month}/finals`), api.get(`/api/reports/${month}/drafts`)]);
    if (state !== mine) return;
    Object.assign(mine, { finals: finals.finals, llmConfigured: finals.llmConfigured, drafts: drafts.drafts, loaded: true, basedOn: drafts.drafts[0] ? String(drafts.drafts[0].version) : '' });
  } catch (error) {
    if (state === mine) { mine.loaded = true; reportError(error); }
  }
  if (state === mine) { render(); pollLearning(); }
}

async function submit() {
  const mine = state;
  const { file } = mine;
  if (!file) return;
  const replacing = mine.finals[0];
  const message = [`檔案：${file.name}（${size(file.size)}）`];
  message.push(replacing ? `繳交後它會成為 ${mine.monthLabel} 目前的最終版；原本的「${replacing.filename}」（${when(replacing.submittedAt)}）仍會保留在繳交紀錄裡。` : `繳交後它就是 ${mine.monthLabel} 的最終版。`);
  message.push('繳交不會寄出或發佈；系統會學習這份最終版的寫法、知識與人員職責，寫進管理部知識庫。');
  if (!await confirmDialog({ title: `要繳交 ${mine.monthLabel} 的最終版嗎？`, message, confirmLabel: '繳交' })) return;
  mine.busy = true;
  mine.error = '';
  render();
  try {
    const query = new URLSearchParams({ name: file.name });
    if (mine.note.trim()) query.set('note', mine.note.trim());
    if (mine.basedOn) query.set('basedOn', mine.basedOn);
    const result = await api.upload(`/api/reports/${mine.month}/finals?${query}`, file);
    if (state !== mine) return;
    mine.finals = result.finals;
    mine.file = null;
    mine.note = '';
    toast(`已繳交 ${mine.monthLabel} 的最終版${result.learning && result.learning.started ? '，系統開始學習它' : ''}`);
    if (result.learning && !result.learning.started) mine.error = `最終版已經保存，但系統沒有開始學習：${result.learning.reason}（之後可以按卡片上的「學習這份」）`;
    pollLearning();
  } catch (error) {
    if (state === mine) mine.error = error && error.message ? error.message : '繳交失敗';
    reportError(error);
  }
  if (state === mine) { mine.busy = false; render(); }
}

async function withdraw(entry) {
  const mine = state;
  if (!await confirmDialog({
    title: `要撤回「${entry.filename}」嗎？`,
    message: ['撤回後這一筆不再出現在清單；資料庫仍留著紀錄。', mine.finals[0] === entry && mine.finals[1] ? `前一筆（${mine.finals[1].filename}）會成為目前的最終版。` : ''],
    confirmLabel: '撤回', danger: true,
  })) return;
  try {
    const result = await api.del(`/api/reports/${mine.month}/finals/${entry.version}`);
    if (state !== mine) return;
    mine.finals = result.finals;
    toast('已撤回');
    render();
  } catch (error) { reportError(error); }
}

// ── 畫面 ────────────────────────────────────────────────────────────────

const LEARN_STATUS = { queued: '排隊中', running: '學習中', done: '已學習', failed: '學習失敗', interrupted: '學習中斷', skipped: '已學習' };

async function learn(entry) {
  const mine = state;
  try {
    await api.post(`/api/reports/${mine.month}/finals/${entry.version}/learn`);
    toast('已開始學習這份最終版');
    const result = await api.get(`/api/reports/${mine.month}/finals`);
    if (state !== mine) return;
    mine.finals = result.finals;
    render();
    pollLearning();
  } catch (error) { reportError(error); }
}

function learningLine(entry) {
  const run = entry.learning;
  const active = run && ['queued', 'running'].includes(run.status);
  const summary = run && run.status === 'done' ? `新增 ${run.added}、更新 ${run.updated}、合併 ${run.merged}、略過 ${run.skipped}、丟掉 ${run.dropped}` : (run && run.error ? run.error : '');
  return h('div', { class: 'rf-learn' },
    h('span', { class: `rp-pill${run && run.status === 'done' ? ' ok' : (run && ['failed', 'interrupted'].includes(run.status) ? ' warn' : '')}` }, run ? LEARN_STATUS[run.status] : '尚未學習'),
    summary ? h('span', { class: 'rf-meta' }, summary) : null,
    run ? h('a', { class: 'rf-meta', href: '/learning' }, '看學習紀錄') : null,
    h('span', { class: 'spacer' }),
    state.llmConfigured && !active ? h('button', { class: 'btn ghost sm', type: 'button', onClick: () => learn(entry) }, icon('sync'), run ? '重新學習' : '學習這份') : null);
}

function fileCard(entry, current) {
  const draft = entry.basedOnDraft ? `依據底稿版本 ${entry.basedOnDraft}` : '';
  return h('div', { class: `rf-card${current ? ' current' : ''}` },
    h('div', { class: 'rf-card-head' },
      h('strong', null, entry.filename),
      current ? h('span', { class: 'rp-pill ok' }, '目前的最終版') : null,
      h('span', { class: 'spacer' }),
      h('a', { class: 'btn sm', href: `/api/reports/${state.month}/finals/${entry.version}/download` }, icon('download'), '下載'),
      h('button', { class: 'btn ghost sm', type: 'button', onClick: () => withdraw(entry) }, icon('trash'), '撤回')),
    h('div', { class: 'rf-meta' }, `第 ${entry.version} 次繳交・${entry.submittedByName}・${when(entry.submittedAt)}・${size(entry.size)}${draft ? `・${draft}` : ''}`),
    entry.note ? h('p', { class: 'rf-note' }, entry.note) : null,
    learningLine(entry),
    entry.preview ? h('details', { class: 'rf-preview' }, h('summary', null, `內容預覽（共 ${entry.textLength} 字）`), h('pre', null, entry.textLength > entry.preview.length ? `${entry.preview}…` : entry.preview)) : null);
}

function form() {
  const mine = state;
  const input = h('input', { type: 'file', accept: '.docx,application/vnd.openxmlformats-officedocument.wordprocessingml.document', class: 'rf-file-input', 'aria-label': '選擇 Word 檔' });
  const choose = (file) => { mine.file = file || null; mine.error = ''; render(); };
  input.addEventListener('change', () => choose(input.files && input.files[0]));
  const zone = h('div', { class: `rf-drop${mine.file ? ' has' : ''}` },
    icon('download'),
    mine.file ? h('strong', null, `${mine.file.name}（${size(mine.file.size)}）`) : h('strong', null, '把修改好的 Word 檔拖到這裡，或按下面的按鈕選檔'),
    h('span', null, '只收 Word 檔（.docx）。從「月報草稿」匯出 Word 底稿、修改完再繳交即可。'),
    h('button', { class: 'btn sm', type: 'button', onClick: () => input.click() }, icon('plus'), mine.file ? '換一個檔案' : '選擇檔案'),
    input);
  zone.addEventListener('dragover', (event) => { event.preventDefault(); });
  zone.addEventListener('drop', (event) => {
    event.preventDefault();
    const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
    if (file) choose(file);
  });
  const basedOn = h('select', { class: 'select', 'aria-label': '依據哪一版底稿修改' },
    h('option', { value: '' }, '不指定（沒有用底稿，或不確定）'),
    mine.drafts.map((item) => h('option', { value: String(item.version) }, `版本 ${item.version}・${item.source === 'llm' ? 'LLM 產生' : `${item.createdByName} 修改`}・${when(item.createdAt)}`)));
  basedOn.value = mine.basedOn;
  basedOn.addEventListener('change', () => { mine.basedOn = basedOn.value; });
  const note = h('textarea', { class: 'textarea', rows: 2, maxlength: 500, placeholder: '例如：和主管討論後調整了系統的順序（選填）' });
  note.value = mine.note;
  note.addEventListener('input', () => { mine.note = note.value; });
  return h('section', { class: 'rf-form' },
    zone,
    h('label', { class: 'rp-label' }, '這份最終版是依哪一版底稿修改的？（之後學習寫法時，用來對照「底稿 → 最終版」改了什麼）', basedOn),
    h('label', { class: 'rp-label' }, '說明（選填）', note),
    mine.error ? h('div', { class: 'rp-job failed', role: 'alert' }, mine.error) : null,
    h('div', null, h('button', { class: 'btn primary', type: 'button', disabled: !mine.file || mine.busy, onClick: submit }, icon('check'), mine.busy ? '繳交中…' : '繳交最終版')));
}

function render() {
  if (!pane || !state) return;
  if (!state.loaded) { pane.replaceChildren(h('p', { class: 'history-empty' }, '載入中…')); return; }
  const [current, ...earlier] = state.finals;
  pane.replaceChildren(...[
    h('div', { class: 'rp-notes' },
      h('p', null, `底稿只是參考。真正要交出去的 ${state.monthLabel}月報，請把手動修改後的 Word 檔繳交在這裡；每次繳交都會保留，最新一筆就是目前的最終版。`),
      h('p', null, '繳交後，系統會自動學習這份最終版：管理部的寫作方式、各系統的狀態與名詞、人員與職責，寫進管理部知識庫（到「知識庫」頁看學習紀錄與管理），之後起草月報時會用到。')),
    h('section', { class: 'hist-list rf-section' },
      h('div', { class: 'hist-strip' }, h('h2', null, '目前的最終版')),
      h('div', { class: 'hist-list-body' }, current ? fileCard(current, true) : h('p', { class: 'rd-empty' }, `${state.monthLabel}還沒有繳交最終版。`))),
    h('section', { class: 'hist-list rf-section' },
      h('div', { class: 'hist-strip' }, h('h2', null, current ? '重新繳交一份' : '繳交最終版')),
      h('div', { class: 'hist-list-body' }, form())),
    earlier.length ? h('section', { class: 'hist-list rf-section' },
      h('div', { class: 'hist-strip' }, h('h2', null, '先前的繳交紀錄'), h('span', { class: 'hist-strip-n' }, String(earlier.length))),
      h('div', { class: 'hist-list-body' }, earlier.map((entry) => fileCard(entry, false)))) : null,
  ].filter(Boolean));
}
