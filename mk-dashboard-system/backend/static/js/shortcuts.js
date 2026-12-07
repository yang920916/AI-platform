/* 鍵盤快捷鍵。可以在「偏好設定」關掉（Ctrl／⌘ + K 與 Ctrl／⌘ + Enter 不受影響）。
 * 在輸入框、下拉選單裡打字，或有視窗開著的時候，單鍵快捷鍵不會觸發，不會誤按。
 * 清單同時列出 Mac 與 Windows 兩種按鍵（只有 ⌘／Ctrl、⇧／Shift、return／Enter 的寫法不同）；
 * 實際按的時候兩種修飾鍵在任何電腦上都有效，所以不論用哪一種都不會按不動。 */
const KEY_LABELS = {
  mac: { MOD: '⌘', SHIFT: '⇧', ENTER: 'return', ESC: 'esc' },
  win: { MOD: 'Ctrl', SHIFT: 'Shift', ENTER: 'Enter', ESC: 'Esc' },
};
const keyLabel = (platform, token) => KEY_LABELS[platform][token] || token;

// 按鍵用代號寫（MOD、SHIFT、ENTER、ESC），顯示時再換成各平台的寫法。
const SHORTCUT_GROUPS = () => [
  { title: '一般', items: [[['MOD', 'K'], '搜尋與指令面板'], [['/'], '搜尋與指令面板'], [['?'], '顯示這份快捷鍵說明'], [['['], '收合或展開側欄'], [['ESC'], '關閉視窗、抽屜或選單']] },
  { title: '前往（先按 G，再按字母）', items: [[['G', 'H'], '工作台'], [['G', 'T'], '任務'], [['G', 'P'], '專案'], [['G', 'L'], '時間軸'], [['G', 'M'], '團隊'], [['G', 'R'], '星星排行'], [['G', 'S'], '偏好設定'], ...(isAdmin() ? [[['G', 'A'], '操作紀錄']] : [])] },
  { title: '新增與編輯', items: [[['N'], '新增任務'], ...(isAdmin() ? [[['SHIFT', 'N'], '新增專案']] : []), [['MOD', 'ENTER'], '儲存目前開著的表單']] },
  { title: '列表上操作', items: [[['J'], '往下一項'], [['K'], '往上一項'], [['ENTER'], '開啟選取的任務'], [['X'], '完成／取消完成選取的任務'], [['V'], '切換列表與看板（任務頁）']] },
];

// Mac 與 Windows 並排的快捷鍵表（快捷鍵說明視窗與偏好設定頁共用）。
function shortcutTableHtml() {
  const keys = (platform, list) => `<span class="keys">${list.map(k => `<kbd>${esc(keyLabel(platform, k))}</kbd>`).join('<i>＋</i>')}</span>`;
  const mine = platform => (platform === 'mac') === IS_MAC;
  const col = (platform, name) => `<span class="${mine(platform) ? 'me' : ''}">${name}${mine(platform) ? '<em>你目前用的</em>' : ''}</span>`;
  return `<div class="sheet-table" role="table"><div class="srow scols" role="row"><span>操作</span>${col('mac', 'Mac')}${col('win', 'Windows')}</div>${SHORTCUT_GROUPS().map(g => `<h3>${esc(g.title)}</h3>${g.items.map(([ks, label]) => `<div class="srow" role="row"><span>${esc(label)}</span>${keys('mac', ks)}${keys('win', ks)}</div>`).join('')}`).join('')}</div>`;
}

function openShortcuts() {
  const el = document.createElement('dialog');
  el.className = 'sheet';
  el.setAttribute('aria-label', '快捷鍵說明');
  el.innerHTML = `<div class="modal-head"><h2>鍵盤快捷鍵</h2><button class="close" type="button" aria-label="關閉">×</button></div>${shortcutTableHtml()}
    <div class="modal-body sheet-foot"><p>兩種電腦只有按鍵的寫法不同：<b>⌘ ＝ Ctrl</b>、<b>⇧ ＝ Shift</b>、<b>return ＝ Enter</b>，其他單鍵完全一樣。</p><p>${prefs.shortcuts ? '單鍵快捷鍵目前是開啟的。' : '單鍵快捷鍵目前是關閉的，可以在偏好設定開啟。'}<a class="link" href="#/settings">前往偏好設定</a></p></div>`;
  document.body.append(el);
  el.addEventListener('close', () => el.remove());
  el.addEventListener('click', e => { if (e.target === el || e.target.closest('.close') || e.target.closest('a')) el.close(); });
  el.showModal();
}

/* ---------------- 列表上的鍵盤選取 ---------------- */
function kbRows() { return $$('#view [data-row]').filter(r => r.offsetParent !== null); }
function kbMove(step) {
  const rows = kbRows();
  if (!rows.length) return;
  const cur = rows.findIndex(r => r.classList.contains('kb-focus'));
  rows.forEach(r => r.classList.remove('kb-focus'));
  const next = rows[cur < 0 ? (step > 0 ? 0 : rows.length - 1) : Math.max(0, Math.min(rows.length - 1, cur + step))];
  next.classList.add('kb-focus');
  next.scrollIntoView({ block: 'nearest' });
}
const kbCurrent = () => $('#view .kb-focus');

let gPending = false, gTimer = null;
const anyDialogOpen = () => $$('dialog').some(d => d.open);

document.addEventListener('keydown', e => {
  const mod = e.ctrlKey || e.metaKey, key = e.key;
  if (mod && key.toLowerCase() === 'k') { e.preventDefault(); if (paletteEl && paletteEl.open) paletteEl.close(); else openPalette(); return; }
  if (mod && key === 'Enter' && drawerIsOpen()) { const form = drawerEl.querySelector('form'); if (form) { e.preventDefault(); form.requestSubmit(); } return; }
  if (!prefs.shortcuts || mod || e.altKey) return;
  if (e.target.closest && e.target.closest('input,textarea,select,[contenteditable="true"]')) return;
  if (anyDialogOpen()) return;

  if (gPending) {
    gPending = false; clearTimeout(gTimer);
    const dest = { h: 'home', t: 'tasks', p: 'projects', l: 'timeline', m: 'team', r: 'stars', s: 'settings', a: isAdmin() ? 'admin/audit' : '' }[key.toLowerCase()];
    if (dest) { e.preventDefault(); navigate(dest); }
    return;
  }
  if (key === 'g') { gPending = true; gTimer = setTimeout(() => { gPending = false; }, 1200); return; }
  if (key === '/') { e.preventDefault(); openPalette(); }
  else if (key === '?') { e.preventDefault(); openShortcuts(); }
  else if (key === '[') toggleSidebar();
  else if (key === 'n') { e.preventDefault(); newTaskAction(); }
  else if (key === 'N') { e.preventDefault(); newProjectAction(); }
  else if (key === 'v') toggleTaskView();
  else if (key === 'j') { e.preventDefault(); kbMove(1); }
  else if (key === 'k') { e.preventDefault(); kbMove(-1); }
  else if (key === 'Enter') { const row = kbCurrent(); if (row && !(document.activeElement && document.activeElement.closest('button,a'))) { e.preventDefault(); openTask(row.dataset.id); } }
  else if (key === 'x') { const row = kbCurrent(); if (row) { e.preventDefault(); toggleDone(row.dataset.id); } }
});
