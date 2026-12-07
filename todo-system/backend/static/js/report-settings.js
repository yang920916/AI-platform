// 月報頁頂端齒輪按鈕打開的小視窗：「LLM 與寫法設定」——LLM 連線狀態與測試、團隊名稱、計畫主軸、系統。
// 資料是打開時才向後端讀的（所以不依賴哪個分頁有沒有載入）；儲存、欄位上限與驗證都在後端（report_store.save_settings），
// 這裡只在送出前擋掉明顯不行的（空的團隊名稱、超過上限、重複），後端回的錯誤也顯示在視窗裡。
// 視窗用法跟其他確認視窗一樣畫在頁面裡（Esc、關閉按鈕、點視窗外面都能關；有沒存的修改會先問）。文字一律是文字節點，不經過 innerHTML。
import { api } from './api.js';
import { confirmDialog } from './dialog.js';
import { h } from './dom.js';
import { icon } from './icons.js';
import { toast } from './toast.js';

export const MAX_AXES = 12;
export const MAX_SYSTEMS = 30;
export const MAX_TEAM = 40;

let active = null; // 同一時間只開一個

const names = (text) => String(text || '').split('\n').map((line) => line.trim()).filter(Boolean);
const FOCUSABLE = 'input:not([disabled]), textarea:not([disabled]), select:not([disabled]), button:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])';

// 送出前的檢查（回傳錯誤說明；沒問題回傳空字串）。後端會再檢查一次，這裡只是讓人不用等一趟才知道。
export function checkSettings({ team, axes, systems }) {
  const teamName = String(team || '').trim();
  if (!teamName) return '團隊名稱不能是空的。';
  if (teamName.length > MAX_TEAM) return `團隊名稱最多 ${MAX_TEAM} 個字。`;
  const problem = (label, list, minimum, maximum) => {
    if (list.length < minimum || list.length > maximum) return minimum ? `${label}要有 ${minimum} 到 ${maximum} 項（現在 ${list.length} 項）。` : `${label}最多 ${maximum} 項（現在 ${list.length} 項）。`;
    const seen = new Set();
    for (const name of list) {
      const key = name.replace(/\s+/g, ' ');
      if (seen.has(key)) return `${label}「${key}」重複了。`;
      seen.add(key);
    }
    return '';
  };
  return problem('計畫主軸', names(axes), 1, MAX_AXES) || problem('系統', names(systems), 0, MAX_SYSTEMS);
}

export function closeSettings() {
  if (active) active.finish();
}

// opener：打開視窗的那顆按鈕（關掉之後把焦點還給它）；onSaved(settings)：儲存成功後通知畫面（例如月報草稿的主軸清單）。
export async function openSettings({ opener = null, onSaved } = {}) {
  if (active) return;
  const previous = opener || document.activeElement;
  const state = { llm: null, settings: null, testResult: null, saving: false, asking: false, error: '' };
  let initial = '';
  let form = null;
  let downOnOverlay = false;

  const snapshot = () => JSON.stringify([form.team.value.trim(), names(form.axes.value), names(form.systems.value)]);
  const dirty = () => Boolean(form) && snapshot() !== initial;

  const finish = () => {
    document.removeEventListener('keydown', onKey, true);
    document.body.style.overflow = overflowBefore;
    overlay.remove();
    active = null;
    if (previous && previous.focus) previous.focus();
  };

  // 有沒存的修改就先問；問的時候（確認視窗開著）Esc 與點外面都只屬於確認視窗。
  async function requestClose() {
    if (state.saving || state.asking) return;
    if (dirty()) {
      state.asking = true;
      const leave = await confirmDialog({ title: '要放棄尚未儲存的修改嗎？', message: '關掉之後，剛剛改的內容不會保留。', confirmLabel: '放棄修改', cancelLabel: '繼續編輯', danger: true });
      state.asking = false;
      if (!leave) return;
    }
    finish();
  }

  function onKey(event) {
    if (state.asking) return;
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); requestClose(); return; }
    if (event.key !== 'Tab') return;
    // 焦點留在視窗裡循環（背後的頁面不該被 Tab 到）
    const items = [...dialog.querySelectorAll(FOCUSABLE)].filter((el) => el.offsetParent !== null || el === document.activeElement);
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    if (event.shiftKey && (document.activeElement === first || !dialog.contains(document.activeElement))) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && (document.activeElement === last || !dialog.contains(document.activeElement))) { event.preventDefault(); first.focus(); }
  }

  const close = h('button', { class: 'icon-btn', type: 'button', title: '關閉', 'aria-label': '關閉', onClick: requestClose }, icon('x'));
  const body = h('div', { class: 'rp-modal-body' }, h('p', { class: 'rp-note' }, '載入中…'));
  const foot = h('div', { class: 'rp-modal-foot' });
  const dialog = h('div', { class: 'rp-modal', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'rp-settings-title' },
    h('div', { class: 'rp-modal-head' }, h('h2', { id: 'rp-settings-title' }, 'LLM 與寫法設定'), close), body, foot);
  const overlay = h('div', {
    class: 'rp-dialog-overlay',
    onMousedown: (event) => { downOnOverlay = event.target === overlay; },
    onClick: (event) => { if (event.target === overlay && downOnOverlay) requestClose(); },
  }, dialog);
  const overflowBefore = document.body.style.overflow;

  // ── 畫面 ──────────────────────────────────────────────────────────────

  function llmBlock() {
    const { llm, testResult } = state;
    const results = testResult && !testResult.running
      ? h('ul', { class: 'rp-test' }, testResult.message ? h('li', { class: 'bad' }, testResult.message) : null,
        (testResult.models || []).map((item) => h('li', { class: item.ok ? 'ok' : 'bad' }, `${item.label}（${item.model}）：${item.ok ? `可以使用，${item.seconds} 秒` : item.message}`)))
      : null;
    return h('div', { class: 'rp-llm' },
      llm.configured
        ? h('span', null, `LLM：分段整理用 ${llm.chunkModel}，最後彙整用 ${llm.finalModel}`)
        : h('span', { class: 'bad' }, `尚未設定 LLM（要在服務的環境變數設定：${llm.missing.join('、')}）；月度摘要與 Word 數字底稿不受影響。`),
      llm.configured ? h('button', { class: 'btn ghost sm', type: 'button', disabled: Boolean(testResult && testResult.running), onClick: testLlm }, icon('sync'), testResult && testResult.running ? '測試中…' : '測試連線') : null,
      results);
  }

  function refreshLlm() {
    const old = body.querySelector('.rp-llm');
    if (old && form) old.replaceWith(llmBlock());
  }

  // 輸入、儲存狀態改變之後更新：錯誤說明、儲存按鈕（沒改東西就不能按）、各欄的筆數
  function refreshFoot() {
    if (!form) return;
    form.error.textContent = state.error || '';
    form.error.hidden = !state.error;
    form.save.disabled = state.saving || !dirty();
    form.save.textContent = state.saving ? '儲存中…' : '儲存設定';
    form.axesCount.textContent = `${names(form.axes.value).length} / ${MAX_AXES}`;
    form.systemsCount.textContent = `${names(form.systems.value).length} / ${MAX_SYSTEMS}`;
  }

  function renderForm() {
    const { settings } = state;
    const input = (el) => { el.addEventListener('input', () => { state.error = ''; refreshFoot(); }); return el; };
    form = {
      team: input(h('input', { class: 'input', id: 'rp-set-team', value: settings.teamName, maxlength: MAX_TEAM })),
      axes: input(h('textarea', { class: 'textarea', id: 'rp-set-axes', rows: 8 })),
      systems: input(h('textarea', { class: 'textarea', id: 'rp-set-systems', rows: 6 })),
      axesCount: h('span', { class: 'rp-count' }),
      systemsCount: h('span', { class: 'rp-count' }),
      error: h('p', { class: 'rp-form-error', role: 'alert', hidden: true }),
      save: h('button', { class: 'btn primary', type: 'button', onClick: save }, '儲存設定'),
    };
    form.axes.value = settings.axes.join('\n');
    form.systems.value = settings.systems.join('\n');
    initial = snapshot();
    body.replaceChildren(
      llmBlock(),
      h('p', { class: 'rp-note' }, '底稿依這裡的「計畫主軸」歸類卡片、寫成主軸表；「系統」是寫新系統表時的提示。一行一項，下一次產生底稿起生效。'),
      h('label', { class: 'rp-label', for: 'rp-set-team' }, '團隊名稱（標題用）', form.team),
      h('label', { class: 'rp-label', for: 'rp-set-axes' }, h('span', { class: 'rp-label-line' }, `計畫主軸（最多 ${MAX_AXES} 項）`, form.axesCount), form.axes),
      h('label', { class: 'rp-label', for: 'rp-set-systems' }, h('span', { class: 'rp-label-line' }, `系統（最多 ${MAX_SYSTEMS} 項，可以留空）`, form.systemsCount), form.systems),
      form.error);
    foot.replaceChildren(h('button', { class: 'btn', type: 'button', onClick: requestClose }, '關閉'), form.save);
    refreshFoot();
    form.team.focus();
  }

  // ── 動作 ──────────────────────────────────────────────────────────────

  async function testLlm() {
    state.testResult = { running: true };
    refreshLlm();
    try {
      state.testResult = await api.post('/api/reports/llm/test');
    } catch (error) { state.testResult = { ok: false, message: error.message, models: [] }; }
    if (active) refreshLlm();
  }

  async function save() {
    if (state.saving || !form) return;
    const problem = checkSettings({ team: form.team.value, axes: form.axes.value, systems: form.systems.value });
    if (problem) { state.error = problem; refreshFoot(); return; }
    state.saving = true;
    state.error = '';
    refreshFoot();
    try {
      const saved = await api.put('/api/reports/settings', { teamName: form.team.value, axes: form.axes.value.split('\n'), systems: form.systems.value.split('\n') });
      state.saving = false;
      toast('已儲存寫法設定（下一次產生底稿起生效）');
      if (onSaved) onSaved(saved);
      if (active) finish();
    } catch (error) {
      state.saving = false;
      state.error = error && error.message ? error.message : '儲存失敗，請稍後再試。';
      if (active) refreshFoot();
    }
  }

  // ── 開啟 ──────────────────────────────────────────────────────────────

  active = { finish };
  document.body.style.overflow = 'hidden';
  document.body.append(overlay);
  document.addEventListener('keydown', onKey, true);
  close.focus();
  try {
    const [settings, llm] = await Promise.all([api.get('/api/reports/settings'), api.get('/api/reports/llm')]);
    if (active && active.finish === finish) {
      Object.assign(state, { settings, llm });
      renderForm();
    }
  } catch (error) {
    if (active && active.finish === finish) {
      body.replaceChildren(h('p', { class: 'rp-form-error', role: 'alert' }, error && error.message ? error.message : '無法載入設定，請稍後再試。'));
      foot.replaceChildren(h('button', { class: 'btn', type: 'button', onClick: requestClose }, '關閉'));
    }
  }
}
