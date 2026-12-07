// 知識庫頁頂端兩顆圖示按鈕打開的小視窗：「上線檢查」（LLM、RAG、初次學習做到哪裡）與「每日學習設定」（開關、時間、不學習的看板、補跑）。
// 頁面本身只留摘要卡片與學習紀錄；這裡的內容都是「設一次、偶爾回來看」的東西。
// 視窗裡的資料一律向 ctx.page() 要最新的（學習在背景跑、頁面每 2.5 秒會更新狀態），設定視窗只更新按鈕的可不可以按，
// 不重畫表單（不然填到一半的內容會被蓋掉）。文字一律是文字節點，不經過 innerHTML。
import { confirmDialog } from './dialog.js';
import { h } from './dom.js';
import { icon } from './icons.js';
import { when } from './learning-lists.js';
import { openModal } from './modal.js';

const isActive = (run) => Boolean(run) && ['queued', 'running'].includes(run.status);

// 上線檢查的各項（只有資料，沒有畫面，方便測試）。
export function setupSteps(status) {
  const { llm, rag, settings } = status;
  const state = rag.state;
  return [
    { key: 'llm', ok: llm.configured, label: 'LLM 已設定',
      detail: llm.configured ? `分段整理用 ${llm.chunkModel}，合併用 ${llm.finalModel}` : `要在服務的環境變數設定：${llm.missing.join('、')}` },
    { key: 'rag', ok: rag.configured, label: 'RAG 連線已設定',
      detail: rag.configured ? null : '要設定 TODO_RAG_URL 與 TODO_RAG_SYSTEM_KEY（RAG 那邊填同一把金鑰：RAG_TODO_SYSTEM_KEY）' },
    { key: 'write', ok: rag.knowledgeWriteConfigured, label: '管理者在 RAG 整理後能回送',
      detail: rag.knowledgeWriteConfigured ? null : '要設定 TODO_KNOWLEDGE_WRITE_API_KEY（RAG 那邊填同一把：TODO_KNOWLEDGE_WRITE_API_KEY）；沒設定時管理者在 RAG 的修改會失敗' },
    { key: 'kb', ok: state.lastGeneration > 0 && Boolean(state.lastOkAt), label: '知識庫已在 RAG 建立',
      detail: state.lastOkAt
        ? `最近一次推送 ${when(state.lastOkAt)}（世代 ${state.lastGeneration}）。請到 RAG 管理頁把「管理部知識庫」放進「管理部」資料夾，確認只有管理部看得到——新建的知識庫一開始只有 RAG 管理者看得到。RAG 管理頁若一直顯示「尚未啟用」，代表索引還在處理或失敗：按上面的「測試連線」看索引狀態，失敗了修好後按「重新推送」。`
        : '先按「建立知識庫」：會推送一份空的（或目前已有的條目）到 RAG，讓管理者先把權限設好，再開始學習。' },
    { key: 'initial', ok: Boolean(settings.initialDoneAt), label: '已做過初次學習',
      detail: settings.initialDoneAt
        ? `完成於 ${when(settings.initialDoneAt)}。請到 RAG 確認內容與權限都正確，再開啟每日自動學習。`
        : '把目前看板上的卡片說明、留言與附件整理進知識庫。' },
    { key: 'daily', ok: Boolean(settings.enabled), label: '每日自動學習',
      detail: settings.enabled
        ? `每天 ${settings.runTime}（台灣時間）自動學習；下一次 ${when(status.nextRunAt)}。`
        : '目前是關閉的；做完初次學習、確認內容與權限都正確後，到「每日學習設定」開啟。' },
  ];
}

export const unmetCount = (status) => setupSteps(status).filter((step) => !step.ok).length;

let current = null; // 開著的視窗：{ sync }

// 頁面狀態變了（背景學習進度、按鈕忙碌中、測試結果…）就呼叫，讓開著的視窗跟上。
export function syncSetupDialog() {
  if (current) current.sync();
}

// ── 上線檢查 ────────────────────────────────────────────────────────────────

function checkRow(step, action) {
  return h('li', { class: `ln-check ${step.ok ? 'ok' : 'todo'}` },
    h('span', { class: 'ln-check-mark', 'aria-hidden': 'true' }, icon(step.ok ? 'check' : 'clock')),
    h('div', { class: 'ln-check-text' }, h('strong', null, step.label), step.detail ? h('span', null, step.detail) : null),
    action || null);
}

export function openChecklistDialog(ctx, opener) {
  const entry = { sync: () => {} };
  const modal = openModal({ title: '上線檢查', opener, onClose: () => { if (current === entry) current = null; } });
  if (!modal) return;
  let drawn = '';

  function draw() {
    const { status, busy, testResult } = ctx.page();
    // 沒有任何顯示的東西變了就不重畫（背景學習時每 2.5 秒會呼叫一次；重畫會搶走正按著的按鈕的焦點）
    const signature = JSON.stringify([setupSteps(status), busy, testResult, isActive(status.activeRun)]);
    if (signature === drawn) return;
    drawn = signature;
    const steps = setupSteps(status);
    const left = steps.filter((step) => !step.ok).length;
    const actions = {
      rag: h('button', { class: 'btn sm', type: 'button', disabled: busy || !status.rag.configured, onClick: ctx.testRag }, icon('sync'), '測試連線'),
      kb: h('button', { class: 'btn sm', type: 'button', disabled: busy || !status.rag.configured, onClick: ctx.pushRag }, icon('sync'), status.rag.state.lastOkAt ? '重新推送' : '建立知識庫'),
      initial: h('button', {
        class: `btn sm${status.settings.initialDoneAt ? '' : ' primary'}`, type: 'button',
        disabled: busy || isActive(status.activeRun) || !status.llm.configured,
        onClick: async () => { if (await ctx.startRun('initial')) modal.finish(); },
      }, status.settings.initialDoneAt ? '再做一次' : '開始初次學習'),
    };
    const tested = testResult && !testResult.running
      ? h('span', { class: `ln-test ${testResult.ok ? 'ok' : 'bad'}` }, testResult.message)
      : (testResult && testResult.running ? h('span', { class: 'ln-test' }, '測試中…') : null);
    modal.body.replaceChildren(
      h('p', { class: `ln-check-sum${left ? ' todo' : ' ok'}` }, left ? `還有 ${left} 項沒完成（共 ${steps.length} 項）` : `${steps.length} 項都完成了`),
      h('ol', { class: 'ln-checks' }, steps.map((step) => checkRow(step, actions[step.key])), tested ? h('li', { class: 'ln-test-row' }, tested) : null));
  }

  entry.sync = draw;
  current = entry;
  draw();
  modal.foot.replaceChildren(h('button', { class: 'btn', type: 'button', onClick: modal.requestClose }, '關閉'));
}

// ── 每日學習設定 ────────────────────────────────────────────────────────────

export function openSettingsDialog(ctx, opener) {
  const { status } = ctx.page();
  const { settings } = status;
  const form = {
    enabled: h('input', { type: 'checkbox', id: 'ln-enabled' }),
    time: h('input', { type: 'time', class: 'input ln-time', id: 'ln-time', value: settings.runTime }),
    boards: status.boards.map((board) => ({ id: board.id, title: board.title, box: h('input', { type: 'checkbox' }) })),
  };
  form.enabled.checked = settings.enabled;
  form.boards.forEach((item) => { item.box.checked = settings.excludedBoardIds.includes(item.id); });

  const values = () => ({ enabled: form.enabled.checked, runTime: form.time.value || '18:00', excludedBoardIds: form.boards.filter(({ box }) => box.checked).map(({ id }) => id) });
  const snapshot = () => JSON.stringify(values());
  let initial = snapshot();
  const dirty = () => snapshot() !== initial;

  const entry = { sync: () => {} };
  const modal = openModal({
    title: '每日學習設定', opener,
    beforeClose: async () => !dirty() || confirmDialog({ title: '要放棄尚未儲存的修改嗎？', message: '關掉之後，剛剛改的內容不會保留。', confirmLabel: '放棄修改', cancelLabel: '繼續編輯', danger: true }),
    onClose: () => { if (current === entry) current = null; },
  });
  if (!modal) return;

  let saving = false;
  const error = h('p', { class: 'rp-form-error', role: 'alert', hidden: true });
  const hint = h('small', null);
  const save = h('button', { class: 'btn primary', type: 'button', onClick: onSave }, icon('check'), '儲存設定');
  const manual = h('button', {
    class: 'btn sm', type: 'button',
    onClick: async () => { if (await ctx.startRun('manual') && !dirty()) modal.finish(); },
  }, icon('sync'), '立即學習（補跑）');

  function refresh() {
    const { status: now, busy } = ctx.page();
    hint.textContent = now.settings.initialDoneAt ? '' : '（要先做過初次學習才能開啟）';
    manual.disabled = busy || isActive(now.activeRun) || !now.llm.configured;
    save.disabled = saving || busy || !dirty();
    save.lastChild.textContent = saving ? '儲存中…' : '儲存設定';
  }

  async function onSave() {
    if (saving) return;
    saving = true;
    error.hidden = true;
    refresh();
    try {
      await ctx.saveSettings(values());
      saving = false;
      initial = snapshot();
      modal.finish();
    } catch (failure) {
      saving = false;
      error.textContent = failure && failure.message ? failure.message : '儲存失敗，請稍後再試。';
      error.hidden = false;
      if (modal.isOpen()) refresh();
    }
  }

  for (const el of [form.enabled, form.time, ...form.boards.map((item) => item.box)]) el.addEventListener('input', () => { error.hidden = true; refresh(); });
  entry.sync = refresh;
  current = entry;

  modal.body.replaceChildren(
    h('label', { class: 'ln-toggle' }, form.enabled, h('span', null, '開啟每日自動學習'), hint),
    h('label', { class: 'rp-label', for: 'ln-time' }, '每天幾點開始（台灣時間）', form.time),
    h('div', { class: 'rp-label' }, '不要學習的看板（勾選的看板整個略過）',
      h('div', { class: 'ln-boards' }, form.boards.length ? form.boards.map((item) => h('label', { class: 'ln-board' }, item.box, item.title)) : h('span', { class: 'rp-note' }, '還沒有看板。'))),
    h('p', { class: 'rp-note' }, '預設每天都跑（含假日），當天沒有新內容就略過、不呼叫 LLM；失敗會隔幾分鐘重試，仍失敗的話下一次會從上次學到的地方接著學，不會漏。'),
    h('div', { class: 'ln-manual' },
      h('div', null, h('strong', null, '補跑'), h('span', { class: 'rp-note' }, '從上次學到的地方接著學到現在，通常用在補跑；不取代每天的自動學習。在背景執行，可以先離開這個畫面。')),
      manual),
    error);
  modal.foot.replaceChildren(h('button', { class: 'btn', type: 'button', onClick: modal.requestClose }, '關閉'), save);
  refresh();
  form.enabled.focus();
}
