/* 任務的共用零件：列表的一列、看板卡片、行內改狀態、一鍵完成與「復原」。
 * 工作台、任務頁、專案頁都用同一套，所以在哪裡看到任務，操作方式都一樣。 */

const REASON_TONE = { overdue: 'danger', blocked: 'danger', unassigned: 'danger', today: 'warn', soon: 'warn' };
const reasonChips = t => attentionReasons(t).slice(0, 2).map(r => chip(ATTENTION_LABELS[r], REASON_TONE[r])).join('');
const findTask = id => tasks.find(t => t.id === id);

/* ---------------- 改狀態與進度（立刻儲存，附復原） ---------------- */
// 狀態改成「已完成」進度固定 100；從「已完成」改回去時，進度不能還停在 100。
function applyStatus(t, status) {
  t.status = status;
  if (status === 'done') t.progress = 100;
  else if (t.progress >= 100) t.progress = 90;
}

// patch 套用到任務、儲存、重畫；成功就提示並提供復原。回傳是否成功。
async function updateTask(id, patch, message = '已更新') {
  const t = findTask(id);
  if (!t) return false;
  const before = { status: t.status, progress: t.progress, owner: t.owner, due: t.due, focus: t.focus };
  const starsBefore = t.stars || 0;
  if ('status' in patch) applyStatus(t, patch.status);
  Object.entries(patch).forEach(([k, v]) => { if (k !== 'status') t[k] = v; });
  const ok = await save();
  render();
  if (!ok) return false;
  const fresh = findTask(id);
  const gotStars = fresh && (fresh.stars || 0) > starsBefore;
  toast(gotStars ? '提前完成！已獲得 5 顆星 ★' : message, { undo: () => undoTask(id, before) });
  return true;
}
async function undoTask(id, before) {
  const t = findTask(id);
  if (!t) return;
  Object.assign(t, before);
  const ok = await save();
  render();
  if (ok) toast('已復原');
}

function setTaskStatus(id, status) {
  const t = findTask(id);
  if (!t) return;
  if (!canUpdateTask(t)) { toast('這項任務由其他人負責，您可以查看，但不能修改'); render(); return; }
  if (t.status === status) return;
  updateTask(id, { status }, `已改為「${labels[status]}」`);
}
function toggleDone(id) {
  const t = findTask(id);
  if (!t) return;
  if (!canUpdateTask(t)) { toast('這項任務由其他人負責，您可以查看，但不能修改'); return; }
  setTaskStatus(id, t.status === 'done' ? 'doing' : 'done');
}

/* ---------------- 列表的一列 ---------------- */
function statusControl(t) {
  if (!canUpdateTask(t)) return statusPill(t.status);
  return `<select class="status-select status-${t.status}" data-act="set-status" data-id="${esc(t.id)}" aria-label="${esc(t.title)}的狀態">${STATUS_ORDER.map(s => `<option value="${s}" ${s === t.status ? 'selected' : ''}>${labels[s]}</option>`).join('')}</select>`;
}
function checkButton(t) {
  const can = canUpdateTask(t);
  return `<button type="button" class="check ${t.status === 'done' ? 'on' : ''}" data-act="toggle-done" data-id="${esc(t.id)}" aria-label="${t.status === 'done' ? '改回進行中' : '標記為完成'}" ${can ? '' : 'disabled'}>${icon('check')}</button>`;
}

function taskRowHtml(t, { selected = false, project = true } = {}) {
  const reasons = reasonChips(t);
  return `<div class="trow ${t.status === 'done' ? 'is-done' : ''} ${selected ? 'selected' : ''}" role="row" data-row data-id="${esc(t.id)}">
    <div class="tcell tcell-check">${checkButton(t)}</div>
    <div class="tcell tcell-title"><span class="t-line"><button type="button" class="t-title" data-act="open-task" data-id="${esc(t.id)}">${esc(t.title)}</button>${starChip(t)}</span><span class="t-focus">${esc(t.focus || '尚未填寫目前重點')}</span></div>
    ${project ? `<div class="tcell tcell-project"><span class="proj-link" title="${esc(t.project)}">${esc(t.project)}</span></div>` : ''}
    <div class="tcell tcell-role">${chip(t.role, 'role')}</div>
    <div class="tcell tcell-owner">${personChip(t.owner)}</div>
    <div class="tcell tcell-status">${statusControl(t)}</div>
    <div class="tcell tcell-progress"><span class="pct">${t.progress}%</span>${progressBar(t.progress)}</div>
    <div class="tcell tcell-due">${dueChip(t)}${reasons ? `<span class="reasons">${reasons}</span>` : ''}</div>
  </div>`;
}

/* ---------------- 看板卡片 ---------------- */
function taskCardHtml(t) {
  const can = canUpdateTask(t);
  return `<article class="kcard ${t.status === 'done' ? 'is-done' : ''}" data-row data-id="${esc(t.id)}" draggable="${can}">
    <div class="kc-top"><span class="proj-link" title="${esc(t.project)}">${esc(t.project)}</span><button type="button" class="icon-btn kc-menu" data-act="task-menu" data-id="${esc(t.id)}" aria-label="更多">${icon('more')}</button></div>
    <button type="button" class="kc-title" data-act="open-task" data-id="${esc(t.id)}">${esc(t.title)}</button>
    <div class="kc-meta">${chip(t.role, 'role')}${starChip(t)}${dueChip(t)}</div>
    <div class="kc-foot">${personChip(t.owner)}<span class="kc-pct">${t.progress}%</span></div>
    ${t.progress ? progressBar(t.progress) : ''}
  </article>`;
}

// 手機沒辦法拖曳，卡片右上角的「⋯」用選單換狀態。
function openTaskMenu(anchor, id) {
  const t = findTask(id);
  if (!t) return;
  const items = [{ label: '開啟詳情', icon: 'edit', act: 'open' }, { sep: true }];
  if (canUpdateTask(t)) STATUS_ORDER.filter(s => s !== t.status).forEach(s => items.push({ label: `移到「${labels[s]}」`, act: 'st:' + s }));
  items.push({ sep: true }, { label: '複製連結', icon: 'link', act: 'link' });
  openMenu(anchor, items, item => {
    if (item.act === 'open') openTask(id);
    else if (item.act === 'link') copyTaskLink(id);
    else setTaskStatus(id, item.act.slice(3));
  });
}
async function copyTaskLink(id) {
  const ok = await copyText(`${location.origin}${location.pathname}#/tasks?d=task:${id}`);
  toast(ok ? '連結已複製，貼給同事就能直接開啟這項任務' : '無法自動複製，請從網址列複製');
}

/* ---------------- 全域事件：在任何頁面都有效 ---------------- */
document.addEventListener('click', e => {
  const done = e.target.closest('[data-act="toggle-done"]');
  if (done) { e.preventDefault(); e.stopPropagation(); toggleDone(done.dataset.id); return; }
  const menu = e.target.closest('[data-act="task-menu"]');
  if (menu) { e.preventDefault(); e.stopPropagation(); openTaskMenu(menu, menu.dataset.id); }
});
document.addEventListener('change', e => {
  const sel = e.target.closest('[data-act="set-status"]');
  if (sel) setTaskStatus(sel.dataset.id, sel.value);
});
