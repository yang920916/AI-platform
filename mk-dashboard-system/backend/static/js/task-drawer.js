/* 任務抽屜：查看、更新、新增、刪除任務都在同一個側邊面板，列表留在背景不用跳頁。
 *   - 負責人（或主管、專案負責人）可改狀態、進度、目前重點；
 *   - 主管與專案負責人還可改名稱、專案、角色、負責人、截止日，並刪除；
 *   - 欄位的錯誤顯示在欄位下面；沒儲存就關閉會先問一下；Ctrl／⌘ + Enter 直接儲存。 */

const ownerOptions = (role, current = '') => {
  const list = ownersForRole(role), extra = current && !list.includes(current) ? [current] : [];
  return `<option value="">未指派</option>` + [...extra, ...list].map(n => `<option value="${esc(n)}" ${n === current ? 'selected' : ''}>${esc(n)}${extra.includes(n) ? '（沒有此技能）' : ''}</option>`).join('');
};
const projectOptions = (current = '') => manageableProjects().map(p => `<option value="${esc(p.name)}" ${p.name === current ? 'selected' : ''}>${esc(p.name)}｜${esc(dateRange(p))}</option>`).join('');

const statusSegment = current => `<div class="seg seg-status" role="radiogroup" aria-label="狀態">${STATUS_ORDER.map(s => `<label class="seg-opt st-${s}"><input type="radio" name="status" value="${s}" ${s === current ? 'checked' : ''}><span>${labels[s]}</span></label>`).join('')}</div>`;

function progressField(value, disabled) {
  return `<div class="slider-row"><input id="f-progress" name="progress" type="range" min="0" max="100" step="5" value="${value}" ${disabled ? 'disabled' : ''}><output class="slider-value" id="progressOut">${value}%</output></div>`
    + (disabled ? '' : `<div class="quick-chips">${[0, 25, 50, 75, 100].map(n => `<button type="button" class="chip-btn" data-set-progress="${n}">${n}%</button>`).join('')}</div>`);
}

/* ---------------- 查看／更新既有任務 ---------------- */
function openTaskDrawer(id) {
  const t = findTask(id);
  if (!t) { toast('找不到這項任務，可能已被刪除'); return false; }
  const manage = canManageTask(t), update = canUpdateTask(t);
  const body = `<form id="taskForm" novalidate>
    ${manage ? field('title', '任務名稱', `<input id="f-title" name="title" maxlength="200" value="${esc(t.title)}" required>`, { required: true }) : ''}
    <div class="field" data-field="status"><label>狀態</label>${update ? statusSegment(t.status) : `<div>${statusPill(t.status)}</div>`}</div>
    <div class="field" data-field="progress"><label for="f-progress">完成進度</label>${progressField(t.progress, !update || t.status === 'done')}</div>
    <div class="form-grid">
      ${field('owner', '負責人', manage ? `<select id="f-owner" name="owner">${ownerOptions(t.role, t.owner)}</select>` : `<div class="static-value">${personChip(t.owner)}</div>`)}
      ${field('due', '截止日', manage ? `<input id="f-due" name="due" type="date" value="${esc(t.due)}" required>` : `<div class="static-value">${esc(fmtMDW(t.due) || '未設定')}</div>`, { required: manage, hint: manage ? `<span class="quick-chips inline"><button type="button" class="chip-btn" data-set-due="1">+1 天</button><button type="button" class="chip-btn" data-set-due="7">+1 週</button><button type="button" class="chip-btn" data-set-due="today">今天</button></span>` : '' })}
    </div>
    ${field('focus', '目前重點', `<textarea id="f-focus" name="focus" rows="4" maxlength="2000" placeholder="本週正在處理什麼？下一步是什麼？" ${update ? '' : 'disabled'}>${esc(t.focus)}</textarea>`)}
    ${manage ? `<details class="more"><summary>更多設定（專案、角色）</summary><div class="form-grid">
        ${field('project', '所屬專案', `<select id="f-project" name="project">${projectOptions(t.project)}</select>`)}
        ${field('role', '負責角色', `<select id="f-role" name="role">${options(roles, t.role, null)}</select>`)}
      </div></details>` : ''}
    ${update ? '' : '<div class="notice">這項任務由其他人負責，您可以查看，但不能修改。</div>'}
    <div class="drawer-meta"><span>${icon('star')} 提前完成（截止日前標為完成）自動獲得 5 顆星${t.stars ? `，這項已獲得 <b>${t.stars}</b> 顆` : ''}</span><span>最後修改：${esc(t.updatedBy || '—')}｜${esc(formatStamp(t.updatedAt) || '—')}</span></div>
  </form>`;
  const footer = `${manage ? `<button type="button" class="btn danger-ghost" data-act="task-delete" aria-label="刪除任務" title="刪除任務">${icon('trash')}<span class="lbl">刪除</span></button>` : ''}
    <button type="button" class="btn ghost" data-act="task-copy-link" aria-label="複製連結" title="複製連結">${icon('link')}<span class="lbl">複製連結</span></button><span class="grow"><span class="dirty-note">尚未儲存</span></span>
    <button type="button" class="btn" data-act="drawer-close">${update ? '取消' : '關閉'}</button>${update ? `<button type="submit" form="taskForm" class="btn primary" id="taskSave">儲存 <kbd>${MOD_KEY} ↵</kbd></button>` : ''}`;
  const el = openDrawer({
    title: esc(t.title),
    subtitle: `<a class="proj-link" href="#/projects/${esc(projectByName(t.project)?.id || '')}">${esc(t.project)}</a>${chip(t.role, 'role')}${starChip(t)}`,
    body, footer,
  });
  el.dataset.kind = 'task'; el.dataset.id = id;
  drawerState.refresh = () => { if (findTask(id)) openTaskDrawerKeepSpec(id); else closeDrawerNow(); };
  bindTaskForm(el, id);
  return true;
}
// 資料更新後重畫抽屜內容（只在沒有未儲存內容時），網址上的 d= 不變。
function openTaskDrawerKeepSpec(id) {
  const { onClose, opener } = drawerState, spec = drawerEl.dataset.spec, scroll = drawerEl.querySelector('.drawer-body').scrollTop;
  openTaskDrawer(id);
  drawerEl.dataset.spec = spec; drawerState.onClose = onClose; drawerState.opener = opener;
  drawerEl.querySelector('.drawer-body').scrollTop = scroll;
}

/* ---------------- 新增任務 ---------------- */
function openNewTaskDrawer(projectName = '', keep = null) {
  const list = manageableProjects();
  if (!list.length) { toast('目前沒有您可以管理的專案，不能新增任務'); return false; }
  const project = keep?.project || (list.some(p => p.name === projectName) ? projectName : list[0].name);
  const role = keep?.role || roles[0] || '';
  const body = `<form id="taskForm" novalidate>
    ${field('title', '任務名稱', `<input id="f-title" name="title" maxlength="200" placeholder="例如：主視覺完稿" data-autofocus required>`, { required: true })}
    <div class="form-grid">
      ${field('project', '所屬專案', `<select id="f-project" name="project">${projectOptions(project)}</select>`, { required: true, span: true })}
      ${field('role', '負責角色', `<select id="f-role" name="role">${options(roles, role, null)}</select>`, { required: true })}
      ${field('owner', '負責人', `<select id="f-owner" name="owner">${ownerOptions(role, keep?.owner || '')}</select>`, { hint: '只列出有這項技能的成員' })}
      ${field('due', '截止日', `<input id="f-due" name="due" type="date" value="${esc(keep?.due || addDays(today(), 7))}" required>`, { required: true, hint: `<span class="quick-chips inline"><button type="button" class="chip-btn" data-set-due="today">今天</button><button type="button" class="chip-btn" data-set-due="3">+3 天</button><button type="button" class="chip-btn" data-set-due="7">+1 週</button><button type="button" class="chip-btn" data-set-due="14">+2 週</button></span>` })}
      <div class="field" data-field="status"><label>狀態</label>${statusSegment('todo')}</div>
    </div>
    ${field('focus', '目前重點（選填）', `<textarea id="f-focus" name="focus" rows="3" maxlength="2000" placeholder="本週正在處理什麼？下一步是什麼？"></textarea>`)}
  </form>`;
  const footer = `<span class="grow"><span class="dirty-note">尚未儲存</span></span><button type="button" class="btn" data-act="drawer-close">取消</button>
    <button type="button" class="btn" data-act="task-create-more">儲存並繼續新增</button><button type="submit" form="taskForm" class="btn primary">建立任務 <kbd>${MOD_KEY} ↵</kbd></button>`;
  const el = openDrawer({ title: '新增任務', subtitle: '建立後會立刻出現在任務列表，並提醒負責人', body, footer });
  el.dataset.kind = 'new-task';
  bindTaskForm(el, null);
  return true;
}

/* ---------------- 共用：表單事件、驗證、儲存 ---------------- */
function bindTaskForm(el, id) {
  const form = el.querySelector('#taskForm');
  if (form.dataset.bound) return;
  form.dataset.bound = '1';
  form.addEventListener('submit', e => { e.preventDefault(); submitTaskForm(id, false); });
  const role = form.elements.role, owner = form.elements.owner;
  if (role && owner) role.addEventListener('change', () => { const keep = owner.value; owner.innerHTML = ownerOptions(role.value, keep); if (keep && !ownersForRole(role.value).includes(keep)) { owner.value = ''; toast(`「${keep}」沒有「${role.value}」這項技能，負責人已改為未指派`); } });
  const range = form.elements.progress;
  if (range) range.addEventListener('input', () => { $('#progressOut').textContent = range.value + '%'; });
  $$('input[name="status"]', form).forEach(r => r.addEventListener('change', () => {
    if (!range) return;
    if (r.value === 'done') { range.value = 100; $('#progressOut').textContent = '100%'; range.disabled = true; }
    else { if (+range.value >= 100) { range.value = 90; $('#progressOut').textContent = '90%'; } range.disabled = false; }
  }));
  delegate(el, 'click', '[data-set-progress]', (e, b) => { if (range.disabled) return; range.value = b.dataset.setProgress; range.dispatchEvent(new Event('input', { bubbles: true })); });
  delegate(el, 'click', '[data-set-due]', (e, b) => {
    const input = form.elements.due, v = b.dataset.setDue;
    input.value = v === 'today' ? today() : addDays(/^\d{4}-/.test(input.value) ? input.value : today(), +v);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
  delegate(el, 'click', '[data-act="task-create-more"]', () => submitTaskForm(null, true));
  delegate(el, 'click', '[data-act="task-copy-link"]', () => copyTaskLink(id));
  delegate(el, 'click', '[data-act="task-delete"]', () => deleteTaskFlow(id));
}

function readTaskForm(form) {
  const f = new FormData(form), get = k => (f.get(k) ?? '').toString();
  return { title: get('title').trim(), project: get('project'), role: get('role'), owner: get('owner'), due: get('due'), status: get('status'), progress: +get('progress'), focus: get('focus').trim() };
}

async function submitTaskForm(id, more) {
  const form = $('#taskForm'), v = readTaskForm(form), creating = !id;
  const t = creating ? null : findTask(id);
  if (!creating && !t) { toast('這項任務已被刪除'); closeDrawerNow(); return; }
  const manage = creating || canManageTask(t), update = creating || canUpdateTask(t);
  const errors = {};
  if (manage) {
    if (!v.title) errors.title = '請輸入任務名稱';
    if (!v.due) errors.due = '請選擇截止日';
    if (!v.project) errors.project = '請選擇專案';
    if (!v.role) errors.role = '請選擇負責角色';
  }
  if (showFieldErrors(form, errors)) return;
  const btn = $('#taskSave') || form.closest('dialog').querySelector('[type="submit"]'); btn && (btn.disabled = true);
  let starsBefore = 0, createdId = id;
  if (creating) {
    createdId = newId();
    tasks.push({ id: createdId, project: v.project, type: projectByName(v.project)?.type || '', title: v.title, role: v.role, owner: v.owner, status: v.status, progress: v.status === 'done' ? 100 : 0, due: v.due, focus: v.focus, stars: 0 });
    try { sessionStorage.setItem('md-last-project', v.project); } catch (_) { /* 略過 */ }
  } else {
    starsBefore = t.stars || 0;
    if (manage) Object.assign(t, { title: v.title, project: v.project, role: v.role, owner: v.owner, due: v.due });
    if (update) { t.status = v.status; t.progress = v.status === 'done' ? 100 : v.progress; t.focus = v.focus; }
  }
  const ok = await save();
  render();
  btn && (btn.disabled = false);
  if (!ok) return; // 被伺服器拒絕：資料已還原、原因已顯示，抽屜保持開啟讓使用者修正
  markDrawerClean();
  if (creating) {
    toast(`已建立「${v.title}」`);
    if (more) { // 連續新增：專案、角色、負責人、截止日保留，只清掉名稱與重點
      form.elements.title.value = ''; form.elements.focus.value = '';
      clearFieldErrors(form); markDrawerClean(); form.elements.title.focus();
      return;
    }
  } else {
    const fresh = findTask(id);
    toast(fresh && (fresh.stars || 0) > starsBefore ? '提前完成！已獲得 5 顆星 ★' : '任務已更新');
  }
  closeDrawerNow();
}

async function deleteTaskFlow(id) {
  const t = findTask(id);
  if (!t || !canManageTask(t)) return;
  if (!await confirmAction({ title: '刪除這項任務？', html: `確定要刪除 <strong>${esc(t.title)}</strong> 嗎？刪除後無法復原（操作紀錄仍會留下這次刪除）。`, ok: '確認刪除' })) return;
  tasks.splice(tasks.findIndex(x => x.id === id), 1);
  const ok = await save();
  render();
  if (!ok) return;
  markDrawerClean(); closeDrawerNow();
  toast(`「${t.title}」已刪除`);
}

registerDrawer('task', id => openTaskDrawer(id));
registerDrawer('new-task', name => openNewTaskDrawer(name));

// 資料更新（儲存、同步）後，抽屜如果沒有未儲存的內容就跟著更新。
function refreshDrawer() { if (drawerIsOpen() && drawerState && drawerState.refresh && !drawerIsDirty()) drawerState.refresh(); }
