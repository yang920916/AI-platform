/* 專案：列表（卡片）與單一專案頁。
 * 單一專案頁把「這個專案的一切」放在一起：概況數字、任務、行程、說明；
 * 新增任務、新增行程、修改專案都在這一頁，不用再去別的地方找。 */
const PHASE_FILTERS = [['', '所有進度'], ['running', '進行中'], ['upcoming', '即將開始'], ['ended', '已結束'], ['undated', '待排程']];
const PRIORITY_RANK = { 緊急: 0, 高: 1, 一般: 2 };

function projectCardHtml(p) {
  const s = projectStats(p);
  const facts = [`${s.total} 項任務`, s.total ? `${s.done} 項完成` : ''].filter(Boolean).map(t => `<span>${t}</span>`).join('')
    + (s.overdue ? `<span class="warn">逾期 ${s.overdue}</span>` : '') + (s.blocked ? `<span class="warn">卡關 ${s.blocked}</span>` : '') + (s.unassigned ? `<span class="warn">未指派 ${s.unassigned}</span>` : '');
  return `<a class="pcard health-${s.health} phase-${s.phase}" href="#/projects/${esc(p.id)}">
    <div class="pc-top">${companyChip(p)}${priorityChip(p)}<span class="chip">${esc(p.type)}</span></div>
    <h3>${esc(p.name)}</h3>
    <p class="pc-line">${icon('calendar')}<span>${esc(dateRange(p))}</span><b class="phase-tag">${esc(phaseText(p, s))}</b></p>
    <p class="pc-line">${icon('pin')}<span>${esc(p.location || '地點未定')}</span></p>
    <div class="pc-progress">${progressBar(s.progress, 'health-' + s.health)}<b>${s.progress}%</b></div>
    <div class="pc-facts">${facts}</div>
    <div class="pc-foot">${p.owner ? personChip(p.owner) : '<span class="muted">未指定負責人</span>'}<span class="muted">${esc(fmtMD(projectDate(p)) || '')}</span></div>
  </a>`;
}

function readProjectFilters(params) { const g = (k, d = '') => params.get(k) ?? d; return { q: g('q'), company: g('company'), priority: g('priority'), phase: g('phase'), sort: g('sort', 'date') }; }
function listedProjects(f) {
  const q = f.q.toLowerCase();
  const rows = projects.map(p => ({ p, s: projectStats(p) })).filter(({ p, s }) =>
    (!f.company || companyOf(p) === f.company) && (!f.priority || priorityOf(p) === f.priority) && (!f.phase || s.phase === f.phase)
    && (!q || [p.name, p.location, p.type, p.owner].join(' ').toLowerCase().includes(q)));
  const date = ({ p }) => projectDate(p) || '9999';
  const sorters = {
    date: (a, b) => (a.s.phase === 'ended') - (b.s.phase === 'ended') || date(a).localeCompare(date(b)),
    progress: (a, b) => b.s.progress - a.s.progress,
    priority: (a, b) => (PRIORITY_RANK[a.p.priority] ?? 3) - (PRIORITY_RANK[b.p.priority] ?? 3) || date(a).localeCompare(date(b)),
    name: (a, b) => a.p.name.localeCompare(b.p.name, 'zh-Hant'),
  };
  return rows.sort(sorters[f.sort] || sorters.date).map(r => r.p);
}

function renderProjectList(root, route) {
  const f = readProjectFilters(route.params);
  const toolbar = `<div class="card toolbar-card"><div class="toolbar">
      <label class="search-box">${icon('search')}<input id="projectSearch" type="search" placeholder="搜尋專案名稱、地點、負責人…" value="${esc(f.q)}" aria-label="搜尋專案"></label>
      <select data-pfilter="company" aria-label="公司">${options([['', '所有公司'], ...COMPANIES.map(c => [c, c]), ['待分類', '待分類']], f.company, null)}</select>
      <select data-pfilter="priority" aria-label="優先等級">${options([['', '所有等級'], ...PRIORITIES.map(c => [c, c]), ['未設定', '未設定']], f.priority, null)}</select>
      <select data-pfilter="phase" aria-label="進度">${options(PHASE_FILTERS, f.phase, null)}</select>
      <select data-pfilter="sort" aria-label="排序">${options([['date', '依日期'], ['priority', '依優先等級'], ['progress', '依進度'], ['name', '依名稱']], f.sort, null)}</select>
    </div></div>`;
  root.innerHTML = pageHeader('專案', `<span id="projectSummary"></span>`, isAdmin() ? '<button type="button" class="btn primary" data-act="new-project">＋ 新增專案</button>' : '') + toolbar + '<div id="projectCards"></div>';
  renderProjectCards(f);
}
function renderProjectCards(f) {
  const list = listedProjects(f);
  $('#projectSummary').textContent = `${list.length} / ${projects.length} 個專案`;
  $('#projectCards').innerHTML = list.length ? `<div class="pgrid">${list.map(projectCardHtml).join('')}</div>`
    : emptyState(projects.length ? '沒有符合條件的專案' : '還沒有專案', projects.length ? '試著放寬篩選條件。' : '主管建立專案後，就可以安排行程與分派任務。', isAdmin() && !projects.length ? '<button type="button" class="btn primary" data-act="new-project">＋ 新增專案</button>' : '');
}

/* ---------------- 單一專案 ---------------- */
function agendaTabHtml(p) {
  const items = (p.agenda || []).map((a, i) => ({ ...a, i })).sort((a, b) => (a.date + a.time).localeCompare(b.date + b.time));
  const can = canManageProject(p.name);
  if (!items.length) return emptyState('還沒有行程', can ? '先把重要的日期放進來：進場、彩排、開幕…' : '', can ? `<button type="button" class="btn primary" data-act="new-agenda-in" data-project="${esc(p.name)}">＋ 新增行程</button>` : '');
  const days = [...new Set(items.map(a => a.date))];
  return `<div class="agenda">${days.map(d => `<section class="aday ${daysTo(d) < 0 ? 'past' : daysTo(d) === 0 ? 'now' : ''}"><header><b>${esc(fmtMDW(d))}</b>${daysTo(d) === 0 ? '<span class="chip chip-warn">今天</span>' : ''}</header>${items.filter(a => a.date === d).map(a => `<div class="aitem"><time>${esc(a.time)}</time><div><strong>${esc(a.title)}</strong>${a.note ? `<small>${esc(a.note)}</small>` : ''}</div>${can ? `<button type="button" class="icon-btn" data-act="edit-agenda" data-spec="${esc(p.id)}:${a.i}" aria-label="修改${esc(a.title)}">${icon('edit')}</button>` : ''}</div>`).join('')}</section>`).join('')}</div>`;
}
function overviewTabHtml(p) {
  const rows = [['專案類型', esc(p.type)], ['所屬公司', esc(companyOf(p))], ['優先等級', esc(priorityOf(p))], ['專案負責人', p.owner ? personChip(p.owner) : '未指定'], ['專案期間', esc(dateRange(p))], ['交付日期', esc(fmtYMD(p.deliveryDate) || '同結束日期')], ['地點', esc(p.location || '未定')], ['最後修改', `${esc(p.updatedBy || '—')}｜${esc(formatStamp(p.updatedAt) || '—')}`]];
  return `<div class="overview"><div class="ov-desc"><h3>專案說明</h3><p>${p.description ? esc(p.description).replace(/\n/g, '<br>') : '<span class="muted">尚未填寫專案說明。</span>'}</p></div><dl class="ov-list">${rows.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join('')}</dl></div>`;
}
function projectTasksTabHtml(p) {
  const s = projectStats(p), list = s.tasks.slice().sort(SORTERS.due);
  const can = canManageProject(p.name);
  if (!list.length) return emptyState('這個專案還沒有任務', can ? '新增第一項任務，並指派給有對應技能的成員。' : '', can ? `<button type="button" class="btn primary" data-act="new-task-in" data-project="${esc(p.name)}">＋ 新增任務</button>` : '');
  return `<div class="tlist no-project" role="table"><div class="thead" role="row"><span></span><span>任務</span><span>角色</span><span>負責人</span><span>狀態</span><span>進度</span><span>截止</span></div><div class="tbody">${list.map(t => taskRowHtml(t, { project: false })).join('')}</div></div>
    <p class="tab-foot"><a class="link" href="#/tasks?project=${encodeURIComponent(p.name)}&view=board">用看板檢視</a></p>`;
}

function renderProjectDetail(root, route) {
  const p = projectById(route.segs[1]);
  if (!p) { toast('找不到這個專案，可能已被刪除'); navigate('projects'); return; }
  const s = projectStats(p), tab = ['tasks', 'agenda', 'overview'].includes(route.params.get('tab')) ? route.params.get('tab') : 'tasks';
  const can = canManageProject(p.name), d = projectDate(p) ? daysTo(projectDate(p)) : null;
  const stat = (label, value, sub = '', tone = '') => `<div class="mstat ${tone}"><span>${label}</span><b>${value}</b>${sub ? `<small>${sub}</small>` : ''}</div>`;
  const tabs = [['tasks', `任務 <span class="count">${s.total}</span>`], ['agenda', `行程 <span class="count">${(p.agenda || []).length}</span>`], ['overview', '概況']];
  root.innerHTML = `<a class="back-link" href="#/projects">${icon('chevronLeft')}所有專案</a>
    <section class="card proj-head health-${s.health}">
      <div class="ph-main"><div class="ph-chips">${companyChip(p)}${priorityChip(p)}<span class="chip">${esc(p.type)}</span><span class="chip chip-health">${HEALTH_LABELS[s.health]}</span></div>
        <h2>${esc(p.name)}</h2>
        <p class="ph-meta"><span>${icon('calendar')}${esc(dateRange(p))}</span><span>${icon('clock')}${esc(phaseText(p, s))}</span><span>${icon('pin')}${esc(p.location || '地點未定')}</span><span>${p.owner ? personChip(p.owner) : '未指定負責人'}</span></p></div>
      <div class="ph-actions">${can ? `<button type="button" class="btn primary" data-act="new-task-in" data-project="${esc(p.name)}">＋ 新增任務</button><button type="button" class="btn" data-act="new-agenda-in" data-project="${esc(p.name)}">＋ 新增行程</button>` : ''}${isAdmin() ? `<button type="button" class="btn" data-act="edit-project" data-id="${esc(p.id)}">${icon('edit')}編輯專案</button>` : ''}</div>
    </section>
    <section class="mstats">${stat('整體進度', s.progress + '%', progressBar(s.progress, 'health-' + s.health))}${stat('任務完成', `${s.done} / ${s.total}`, s.total ? '' : '尚無任務')}${stat('需要處理', s.attention, s.attention ? [s.overdue && `逾期 ${s.overdue}`, s.blocked && `卡關 ${s.blocked}`, s.unassigned && `未指派 ${s.unassigned}`].filter(Boolean).join('・') : '一切順利', s.attention ? 'tone-danger' : '')}${stat('距離交付', d === null ? '—' : d < 0 ? '已過' : d === 0 ? '今天' : d + ' 天', projectDate(p) ? esc(fmtMDW(projectDate(p))) : '日期待確認')}</section>
    <div class="tabs" role="tablist">${tabs.map(([k, label]) => `<button type="button" role="tab" class="tab ${tab === k ? 'active' : ''}" data-ptab="${k}" aria-selected="${tab === k}">${label}</button>`).join('')}</div>
    <section class="card tabpanel">${tab === 'tasks' ? projectTasksTabHtml(p) : tab === 'agenda' ? agendaTabHtml(p) : overviewTabHtml(p)}</section>`;
}

registerView('projects', {
  title: '專案',
  render(root, route) { route.segs[1] ? renderProjectDetail(root, route) : renderProjectList(root, route); },
});

const projectSearchSoon = debounce(v => { setQuery({ q: v }); renderProjectCards(readProjectFilters(parseRoute().params)); }, 180);
delegate(document, 'input', '#projectSearch', (e, input) => projectSearchSoon(input.value.trim()));
delegate(document, 'change', '[data-pfilter]', (e, sel) => { setQuery({ [sel.dataset.pfilter]: sel.value }); renderProjectCards(readProjectFilters(parseRoute().params)); });
delegate(document, 'click', '[data-ptab]', (e, b) => { setQuery({ tab: b.dataset.ptab === 'tasks' ? '' : b.dataset.ptab }); renderCurrent(); });
delegate(document, 'click', '[data-act="new-task-in"]', (e, b) => openDrawerRoute('new-task:' + encodeURIComponent(b.dataset.project)));
delegate(document, 'click', '[data-act="new-agenda-in"]', (e, b) => openDrawerRoute('new-agenda:' + encodeURIComponent(b.dataset.project)));
delegate(document, 'click', '[data-act="edit-project"]', (e, b) => openDrawerRoute('project:' + b.dataset.id));
delegate(document, 'click', '[data-act="edit-agenda"]', (e, b) => openDrawerRoute('agenda:' + b.dataset.spec));
