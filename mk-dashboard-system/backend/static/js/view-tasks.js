/* 任務頁：列表（可排序、分組、行內改狀態）與看板（拖曳換狀態），共用同一組篩選。
 * 篩選條件都放在網址（#/tasks?scope=mine&status=doing），所以重新整理不會歸零、也能把連結傳給同事；
 * 沒有指定時，用個人偏好裡的預設（預設檢視、預設範圍、分組、是否隱藏已完成）。 */
let tf = null; // 目前的篩選條件

function readTaskFilters(params) {
  const g = (k, d = '') => params.has(k) ? params.get(k) : d;
  return {
    view: g('view', prefs.taskView), scope: g('scope', prefs.taskScope), project: g('project'), role: g('role'), owner: g('owner'),
    status: g('status', 'all'), due: g('due'), q: g('q'), group: g('group', prefs.taskGroup), attn: g('attn') === '1',
    hide: params.has('hide') ? params.get('hide') === '1' : prefs.hideDone, sort: g('sort', 'due'), dir: g('dir', 'asc'),
  };
}

function matchTask(t, f) {
  if (f.scope === 'mine' && !isMine(t)) return false;
  if (f.project && t.project !== f.project) return false;
  if (f.role && t.role !== f.role) return false;
  if (f.owner === '__none') { if (t.owner) return false; } else if (f.owner && t.owner !== f.owner) return false;
  if (f.status === 'open') { if (t.status === 'done') return false; } else if (f.status !== 'all' && t.status !== f.status) return false;
  if (f.hide && f.status === 'all' && t.status === 'done') return false;
  if (f.due) {
    const d = daysTo(t.due), open = t.status !== 'done';
    if (f.due === 'overdue' && !(open && d !== null && d < 0)) return false;
    if (f.due === 'today' && !(open && d === 0)) return false;
    if (f.due === 'soon' && !(open && d !== null && d >= 0 && d <= 3)) return false;
    if (f.due === 'week' && !(open && d !== null && d >= 0 && d <= 7)) return false;
    if (f.due === 'none' && t.due) return false;
  }
  if (f.attn && !needsAttention(t)) return false;
  if (f.q) {
    const hay = [t.project, t.title, t.owner, t.focus, t.role].join(' ').toLowerCase();
    if (!f.q.toLowerCase().split(/\s+/).filter(Boolean).every(w => hay.includes(w))) return false;
  }
  return true;
}

const SORTERS = {
  due: (a, b) => (a.status === 'done') - (b.status === 'done') || (a.due || '9999').localeCompare(b.due || '9999') || a.title.localeCompare(b.title, 'zh-Hant'),
  title: (a, b) => a.title.localeCompare(b.title, 'zh-Hant'),
  project: (a, b) => a.project.localeCompare(b.project, 'zh-Hant') || SORTERS.due(a, b),
  owner: (a, b) => (a.owner || '￿').localeCompare(b.owner || '￿', 'zh-Hant') || SORTERS.due(a, b),
  status: (a, b) => STATUS_ORDER.indexOf(a.status) - STATUS_ORDER.indexOf(b.status) || SORTERS.due(a, b),
  progress: (a, b) => a.progress - b.progress || SORTERS.due(a, b),
};
function filteredTasks(f = tf || readTaskFilters(new URLSearchParams())) {
  const list = tasks.filter(t => matchTask(t, f)).sort(SORTERS[f.sort] || SORTERS.due);
  return f.dir === 'desc' ? list.reverse() : list;
}
const filtered = () => filteredTasks();
const activeFilterCount = f => ['project', 'role', 'owner', 'due', 'q'].filter(k => f[k]).length + (f.status !== 'all' ? 1 : 0) + (f.attn ? 1 : 0) + (f.scope === 'mine' ? 1 : 0);

/* ---------------- 列表 ---------------- */
function groupTasks(list, group) {
  if (group === 'none') return [{ title: '', items: list }];
  const keyOf = { project: t => t.project, owner: t => t.owner || '未指派', status: t => labels[t.status] }[group];
  const map = new Map();
  list.forEach(t => { const k = keyOf(t); (map.get(k) || map.set(k, []).get(k)).push(t); });
  let entries = [...map.entries()];
  if (group === 'status') entries.sort((a, b) => STATUS_ORDER.map(s => labels[s]).indexOf(a[0]) - STATUS_ORDER.map(s => labels[s]).indexOf(b[0]));
  return entries.map(([title, items]) => ({ title, items }));
}
function listHtml(list, f) {
  const th = (key, label, extra = '') => `<button type="button" class="th ${extra} ${f.sort === key ? 'sorted' : ''}" data-sort="${key}" aria-label="依${label}排序">${label}${f.sort === key ? `<i>${f.dir === 'desc' ? '▼' : '▲'}</i>` : ''}</button>`;
  const head = `<div class="thead" role="row"><span></span>${th('title', '任務')}${th('project', '專案', 'th-project')}<span>角色</span>${th('owner', '負責人')}${th('status', '狀態')}${th('progress', '進度')}${th('due', '截止')}</div>`;
  const groups = groupTasks(list, f.group);
  const body = groups.map(g => (g.title ? `<div class="tgroup"><b>${esc(g.title)}</b><span class="count">${g.items.length}</span></div>` : '') + g.items.map(t => taskRowHtml(t, { selected: drawerEl && drawerEl.dataset.id === t.id })).join('')).join('');
  return `<div class="tlist" role="table" aria-label="任務列表">${head}<div class="tbody">${body}</div></div>`;
}

/* ---------------- 看板 ---------------- */
function boardHtml(list, f) {
  const cols = STATUS_ORDER.filter(s => !(f.hide && s === 'done'));
  return `<div class="board">${cols.map(s => {
    const items = list.filter(t => t.status === s).sort(SORTERS.due);
    return `<section class="kcol st-${s}" data-status="${s}" aria-label="${labels[s]}"><header class="kcol-head"><span class="status status-${s}"><i class="dot"></i>${labels[s]}</span><span class="count">${items.length}</span></header><div class="kcol-body">${items.map(taskCardHtml).join('') || '<p class="kcol-empty">沒有任務</p>'}</div></section>`;
  }).join('')}</div>`;
}

/* ---------------- 頁面 ---------------- */
function renderTaskResults() {
  const box = $('#taskResults');
  if (!box) return;
  const f = tf;
  // 看板不套用「狀態」篩選（四欄本來就是狀態）。
  const list = f.view === 'board' ? tasks.filter(t => matchTask(t, { ...f, status: 'all', hide: false })).sort(SORTERS.due) : filteredTasks(f);
  const total = tasks.length, attn = list.filter(needsAttention).length;
  $('#taskSummary').innerHTML = `顯示 <b>${list.length}</b> / ${total} 項任務${attn ? ` · <span class="due-danger">${attn} 項需要處理</span>` : ''}`;
  $('#taskClear').hidden = activeFilterCount(f) === 0;
  box.innerHTML = list.length
    ? (f.view === 'board' ? boardHtml(list, f) : listHtml(list, f))
    : emptyState(tasks.length ? '沒有符合條件的任務' : '還沒有任何任務', tasks.length ? '試著放寬篩選條件。' : '建立專案後，就可以在這裡分派任務。', activeFilterCount(f) ? '<button type="button" class="btn" data-act="clear-task-filters">清除篩選</button>' : '');
}

function taskToolbarHtml(f) {
  const owners = [...new Set([...people.map(p => p.name), ...tasks.map(t => t.owner).filter(Boolean)])];
  return `<div class="toolbar">
    <div class="seg" role="group" aria-label="檢視方式"><button type="button" class="seg-btn ${f.view === 'list' ? 'on' : ''}" data-view="list" aria-pressed="${f.view === 'list'}">${icon('list')}列表</button><button type="button" class="seg-btn ${f.view === 'board' ? 'on' : ''}" data-view="board" aria-pressed="${f.view === 'board'}">${icon('board')}看板</button></div>
    <label class="search-box">${icon('search')}<input id="taskSearch" type="search" placeholder="搜尋任務、專案、負責人、重點…" value="${esc(f.q)}" aria-label="搜尋任務"></label>
    <div class="seg" role="group" aria-label="範圍"><button type="button" class="seg-btn ${f.scope === 'all' ? 'on' : ''}" data-scope="all">全部</button><button type="button" class="seg-btn ${f.scope === 'mine' ? 'on' : ''}" data-scope="mine">我的</button></div>
    <button type="button" class="btn filter-toggle" data-act="toggle-filters" aria-expanded="false">${icon('list')}篩選${activeFilterCount(f) ? `<b class="count">${activeFilterCount(f)}</b>` : ''}</button>
    <button type="button" class="btn icon-only" data-act="tasks-more" aria-label="更多" aria-haspopup="menu">${icon('more')}</button>
  </div>
  <div class="filters">
    <select data-filter="project" aria-label="專案">${options(projects.map(p => p.name), f.project, '所有專案')}</select>
    <select data-filter="role" aria-label="角色">${options(roles, f.role, '所有角色')}</select>
    <select data-filter="owner" aria-label="負責人"><option value="">所有負責人</option><option value="__none" ${f.owner === '__none' ? 'selected' : ''}>未指派</option>${owners.map(n => `<option ${n === f.owner ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select>
    <select data-filter="status" aria-label="狀態" ${f.view === 'board' ? 'disabled title="看板的四欄就是狀態"' : ''}>${options([['all', '所有狀態'], ['open', '未完成'], ['todo', '待處理'], ['doing', '進行中'], ['blocked', '卡關'], ['done', '已完成']], f.status, null)}</select>
    <select data-filter="due" aria-label="到期">${options([['', '所有到期日'], ['overdue', '已逾期'], ['today', '今天'], ['soon', '3 天內'], ['week', '7 天內'], ['none', '未設定']], f.due, null)}</select>
    <select data-filter="group" aria-label="分組" ${f.view === 'board' ? 'disabled' : ''}>${options([['none', '不分組'], ['project', '依專案分組'], ['owner', '依負責人分組'], ['status', '依狀態分組']], f.group, null)}</select>
    <label class="check-chip"><input type="checkbox" data-toggle="attn" ${f.attn ? 'checked' : ''}><span>只看需處理</span></label>
    <label class="check-chip"><input type="checkbox" data-toggle="hide" ${f.hide ? 'checked' : ''}><span>隱藏已完成</span></label>
    <button type="button" class="btn ghost small" id="taskClear" data-act="clear-task-filters" hidden>清除篩選</button>
  </div>`;
}

registerView('tasks', {
  title: '任務',
  render(root, route) {
    tf = readTaskFilters(route.params);
    root.innerHTML = pageHeader('任務', `<span id="taskSummary"></span>`, canCreateTask() ? `<button type="button" class="btn primary hide-mobile" data-act="new-task">＋ 新增任務</button>` : '')
      + `<div class="card toolbar-card">${taskToolbarHtml(tf)}</div><div id="taskResults" class="task-results"></div>`;
    renderTaskResults();
  },
});

function setTaskFilter(patch) {
  const q = {};
  Object.entries(patch).forEach(([k, v]) => { q[k] = typeof v === 'boolean' ? (v ? '1' : '0') : v; });
  setQuery(q);
  tf = readTaskFilters(currentRoute.params = parseRoute().params);
}
function toggleTaskView() {
  if (!currentRoute || currentRoute.name !== 'tasks') return;
  setTaskFilter({ view: tf.view === 'list' ? 'board' : 'list' });
  setPref('taskView', tf.view);
  renderCurrent();
}

const searchSoon = debounce(v => { setTaskFilter({ q: v }); renderTaskResults(); }, 180);
delegate(document, 'input', '#taskSearch', (e, input) => searchSoon(input.value.trim()));
delegate(document, 'change', '.view-tasks [data-filter]', (e, sel) => {
  setTaskFilter({ [sel.dataset.filter]: sel.value });
  if (sel.dataset.filter === 'group') setPref('taskGroup', sel.value);
  renderTaskResults(); $('#taskClear') && ($('#taskClear').hidden = activeFilterCount(tf) === 0);
});
delegate(document, 'change', '.view-tasks [data-toggle]', (e, box) => {
  setTaskFilter({ [box.dataset.toggle]: box.checked });
  if (box.dataset.toggle === 'hide') setPref('hideDone', box.checked);
  renderTaskResults();
});
delegate(document, 'click', '.view-tasks [data-view]', (e, b) => { setTaskFilter({ view: b.dataset.view }); setPref('taskView', b.dataset.view); renderCurrent(); });
delegate(document, 'click', '.view-tasks [data-scope]', (e, b) => { setTaskFilter({ scope: b.dataset.scope }); setPref('taskScope', b.dataset.scope); renderCurrent(); });
delegate(document, 'click', '.view-tasks [data-sort]', (e, b) => {
  const key = b.dataset.sort;
  setTaskFilter({ sort: key, dir: tf.sort === key && tf.dir === 'asc' ? 'desc' : 'asc' });
  renderTaskResults();
});
delegate(document, 'click', '[data-act="toggle-filters"]', (e, b) => { const open = b.closest('.toolbar-card').classList.toggle('filters-open'); b.setAttribute('aria-expanded', open); });
delegate(document, 'click', '[data-act="clear-task-filters"]', () => {
  ['scope', 'project', 'role', 'owner', 'status', 'due', 'q', 'attn'].forEach(k => setQuery({ [k]: '' }));
  tf = readTaskFilters(currentRoute.params = parseRoute().params);
  renderCurrent();
});
delegate(document, 'click', '[data-act="tasks-more"]', (e, b) => openMenu(b, [
  { label: '匯出目前列表為 PPTX', icon: 'download', act: 'pptx' },
  { label: '複製目前篩選的連結', icon: 'link', act: 'link' },
], item => {
  if (item.act === 'pptx') exportPptx(filteredTasks());
  if (item.act === 'link') copyText(location.href.replace(/[?&]d=[^&]*/, '')).then(ok => toast(ok ? '連結已複製' : '無法自動複製，請從網址列複製'));
}));

/* 點任務列／卡片的空白處就開啟詳情（按鈕、下拉選單、連結照常運作）。對所有頁面有效。 */
delegate(document, 'click', '[data-row]', (e, row) => {
  if (e.target.closest('button,select,a,input,label,textarea')) return;
  openTask(row.dataset.id);
});

/* 看板拖曳：把卡片拖到另一欄就更新狀態。 */
document.addEventListener('dragstart', e => {
  const card = e.target.closest && e.target.closest('.kcard[draggable="true"]');
  if (!card) return;
  e.dataTransfer.setData('text/plain', card.dataset.id); e.dataTransfer.effectAllowed = 'move';
  card.classList.add('dragging');
});
document.addEventListener('dragend', () => { $$('.kcard.dragging').forEach(c => c.classList.remove('dragging')); $$('.kcol.drop').forEach(c => c.classList.remove('drop')); });
document.addEventListener('dragover', e => { const col = e.target.closest && e.target.closest('.kcol'); if (col) { e.preventDefault(); $$('.kcol.drop').forEach(c => c !== col && c.classList.remove('drop')); col.classList.add('drop'); } });
document.addEventListener('drop', e => {
  const col = e.target.closest && e.target.closest('.kcol');
  if (!col) return;
  e.preventDefault(); col.classList.remove('drop');
  const id = e.dataTransfer.getData('text/plain');
  if (id) setTaskStatus(id, col.dataset.status);
});
