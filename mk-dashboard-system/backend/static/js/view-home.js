/* 工作台：打開系統第一眼看到「現在該做什麼」。
 *   我的待辦   ─ 逾期 → 卡關 → 今天 → 7 天內 → 之後，每一列可以直接改狀態或勾選完成。
 *   全課需處理 ─ （主管與專案負責人）依原因分組，未指派的可以當場指派，卡關的一鍵解除；右側是專案健康度。 */

const greeting = () => { const h = new Date().getHours(); return h < 12 ? '早安' : h < 18 ? '午安' : '晚安'; };

// 主管看全部；專案負責人只看自己管理的專案。
const teamTasks = () => isAdmin() ? tasks : tasks.filter(canManageTask);

function wrow(t, { owner = false } = {}) {
  let ownerCell = '';
  if (owner) {
    ownerCell = !t.owner && canManageTask(t)
      ? `<select class="status-select owner-select" data-act="assign-owner" data-id="${esc(t.id)}" aria-label="指派${esc(t.title)}的負責人"><option value="">指派給…</option>${ownersForRole(t.role).map(n => `<option>${esc(n)}</option>`).join('')}</select>`
      : personChip(t.owner);
  }
  const unblock = t.status === 'blocked' && canUpdateTask(t) ? `<button type="button" class="btn small" data-act="unblock" data-id="${esc(t.id)}">解除卡關</button>` : '';
  return `<div class="wrow ${t.status === 'done' ? 'is-done' : ''}" data-row data-id="${esc(t.id)}">
    ${checkButton(t)}
    <div class="wr-main"><span class="t-line"><button type="button" class="t-title" data-act="open-task" data-id="${esc(t.id)}">${esc(t.title)}</button>${starChip(t)}</span><span class="wr-sub">${esc(t.project)} · ${esc(t.role)}${t.focus ? ' · ' + esc(t.focus) : ''}</span></div>
    ${owner ? `<div class="wr-owner">${ownerCell}</div>` : ''}
    <div class="wr-status">${unblock || statusControl(t)}</div>
    <div class="wr-due">${dueChip(t)}</div>
  </div>`;
}

function upcomingAgenda(days = 14) {
  const from = today(), to = addDays(from, days);
  return projects.flatMap(p => (p.agenda || []).map(a => ({ ...a, project: p })))
    .filter(a => a.date >= from && a.date <= to).sort((a, b) => (a.date + a.time).localeCompare(b.date + b.time));
}
function agendaPanel() {
  const list = upcomingAgenda().slice(0, 8);
  return `<section class="card"><header class="card-head"><h3>近期行程</h3><span class="muted">未來 14 天</span></header>${list.length
    ? `<ul class="agenda-mini">${list.map(a => `<li><div class="am-date"><b>${esc(fmtMD(a.date))}</b><small>週${weekdayOf(a.date)}</small></div><div class="am-body"><strong>${esc(a.title)}</strong><a href="#/projects/${esc(a.project.id)}">${esc(a.project.name)}</a>${a.time ? ` · ${esc(a.time)}` : ''}${a.note ? `<small>${esc(a.note)}</small>` : ''}</div></li>`).join('')}</ul>`
    : '<p class="muted pad">未來 14 天沒有行程。</p>'}</section>`;
}

function healthPanel() {
  const list = (isAdmin() ? projects : manageableProjects()).map(p => ({ p, s: projectStats(p) }))
    .filter(x => x.s.phase !== 'ended' || x.s.health === 'risk')
    .sort((a, b) => ['risk', 'watch', 'ok', 'empty', 'done'].indexOf(a.s.health) - ['risk', 'watch', 'ok', 'empty', 'done'].indexOf(b.s.health) || (projectDate(a.p) || '9').localeCompare(projectDate(b.p) || '9'));
  return `<section class="card"><header class="card-head"><h3>專案健康度</h3><a class="link" href="#/projects">全部專案</a></header>${list.length
    ? `<div class="health-list">${list.slice(0, 6).map(({ p, s }) => `<a class="hitem health-${s.health}" href="#/projects/${esc(p.id)}"><div class="hi-top"><strong>${esc(p.name)}</strong><span class="hbadge">${HEALTH_LABELS[s.health]}</span></div>${progressBar(s.progress, 'health-' + s.health)}<div class="hi-meta"><span>${s.progress}% · ${s.done}/${s.total} 完成</span><span>${s.overdue ? `逾期 ${s.overdue}` : ''}${s.overdue && s.blocked ? ' · ' : ''}${s.blocked ? `卡關 ${s.blocked}` : ''}${!s.overdue && !s.blocked ? esc(phaseText(p, s)) : ''}</span></div></a>`).join('')}</div>`
    : '<p class="muted pad">還沒有專案。</p>'}</section>`;
}

function myProjectsPanel() {
  const names = new Set([...myTasks().map(t => t.project), ...projects.filter(p => p.owner === me.memberName).map(p => p.name)]);
  const list = [...names].map(projectByName).filter(Boolean).filter(p => projectStats(p).phase !== 'ended');
  if (!list.length) return '';
  return `<section class="card"><header class="card-head"><h3>我參與的專案</h3></header><div class="health-list">${list.map(p => { const s = projectStats(p); return `<a class="hitem" href="#/projects/${esc(p.id)}"><div class="hi-top"><strong>${esc(p.name)}</strong>${companyChip(p)}</div>${progressBar(s.progress)}<div class="hi-meta"><span>${s.progress}% · ${esc(phaseText(p, s))}</span><span>${fmtMD(projectDate(p))}</span></div></a>`; }).join('')}</div></section>`;
}

/* ---------------- 我的待辦 ---------------- */
function mineSections(list) {
  const open = list.filter(t => t.status !== 'done');
  const dueOf = t => t.due ? daysTo(t.due) : 999;
  const groups = [
    { key: 'overdue', title: '已逾期', tone: 'danger', items: open.filter(t => dueOf(t) < 0) },
    { key: 'blocked', title: '卡關中', tone: 'danger', items: open.filter(t => t.status === 'blocked' && dueOf(t) >= 0) },
    { key: 'today', title: '今天到期', tone: 'warn', items: open.filter(t => t.status !== 'blocked' && dueOf(t) === 0) },
    { key: 'week', title: '7 天內', tone: '', items: open.filter(t => t.status !== 'blocked' && dueOf(t) > 0 && dueOf(t) <= 7) },
    { key: 'later', title: '之後', tone: '', items: open.filter(t => t.status !== 'blocked' && dueOf(t) > 7), collapsed: true },
  ].filter(g => g.items.length);
  const sort = items => items.sort((a, b) => (a.due || '9').localeCompare(b.due || '9'));
  const done = list.filter(t => t.status === 'done').sort((a, b) => (b.updatedAt || '').localeCompare(a.updatedAt || '')).slice(0, 5);
  return { groups: groups.map(g => ({ ...g, items: sort(g.items) })), done, openCount: open.length };
}

function renderMine() {
  if (!me.memberName) {
    return `<div class="card pad">${emptyState('你還沒有登錄在成員主檔', '主管把你的公司帳號加進「成員與技能」之後，這裡就會出現指派給你的任務。')}</div>`;
  }
  const { groups, done, openCount } = mineSections(myTasks());
  if (!openCount) {
    return `<div class="card pad">${emptyState('目前沒有待辦，太棒了', done.length ? '最近完成的任務在下面。' : '被指派任務後會出現在這裡。', canCreateTask() ? `<button type="button" class="btn primary" data-act="new-task">＋ 新增任務</button>` : '')}</div>${done.length ? doneBlock(done) : ''}`;
  }
  return groups.map(g => `<section class="card wsec ${g.tone ? 'tone-' + g.tone : ''}">${g.collapsed
    ? `<details><summary class="card-head"><h3>${g.title}</h3><span class="count">${g.items.length}</span></summary><div class="wlist">${g.items.map(t => wrow(t)).join('')}</div></details>`
    : `<header class="card-head"><h3>${g.title}</h3><span class="count">${g.items.length}</span></header><div class="wlist">${g.items.map(t => wrow(t)).join('')}</div>`}</section>`).join('') + (done.length ? doneBlock(done) : '');
}
const doneBlock = done => `<section class="card wsec"><details><summary class="card-head"><h3>最近完成</h3><span class="count">${done.length}</span></summary><div class="wlist">${done.map(t => wrow(t)).join('')}</div></details></section>`;

/* ---------------- 全課需處理 ---------------- */
function renderTeam() {
  const list = teamTasks().filter(needsAttention);
  if (!list.length) return `<div class="card pad">${emptyState('全部都在軌道上', '沒有逾期、卡關、未指派或即將到期的任務。')}</div>`;
  return ATTENTION_ORDER.map(reason => {
    const items = list.filter(t => mainReason(t) === reason).sort((a, b) => (a.due || '9').localeCompare(b.due || '9'));
    if (!items.length) return '';
    const hint = { unassigned: '選一位負責人就會立刻指派（只列出有這項技能的成員）', blocked: '確認原因後可一鍵解除', overdue: '', today: '', soon: '' }[reason];
    return `<section class="card wsec tone-${REASON_TONE[reason]}"><header class="card-head"><h3>${ATTENTION_LABELS[reason]}</h3><span class="count">${items.length}</span>${hint ? `<span class="muted">${hint}</span>` : ''}</header><div class="wlist">${items.map(t => wrow(t, { owner: true })).join('')}</div></section>`;
  }).join('');
}

/* ---------------- 頁面 ---------------- */
function kpiButtons(list, scope) {
  const count = r => list.filter(t => attentionReasons(t).includes(r)).length;
  const items = [['overdue', '已逾期', 'danger', 'due=overdue'], ['blocked', '卡關', 'danger', 'status=blocked'], ['today', '今天到期', 'warn', 'due=today'], ['soon', '3 天內', 'warn', 'due=soon']];
  if (scope === 'team') items.push(['unassigned', '未指派', 'danger', 'owner=__none']);
  return items.map(([k, label, tone, q]) => { const n = count(k); return `<button type="button" class="kpi ${n ? 'tone-' + tone : ''}" data-act="goto" data-to="tasks" data-q="scope=${scope === 'mine' ? 'mine' : 'all'}&${q}&hide=1"><b>${n}</b><span>${label}</span></button>`; }).join('')
    + `<button type="button" class="kpi kpi-star" data-act="goto" data-to="stars" title="看星星排行"><b>★ ${scope === 'mine' ? myStars() : totalStars()}</b><span>${scope === 'mine' ? '我的星星' : '全課星星'}</span></button>`;
}

registerView('home', {
  title: '工作台',
  render(root, route) {
    const manager = isManager();
    // 主管與專案負責人預設先看「全課需處理」，成員先看「我的待辦」；網址的 tab= 可以指定。
    const tab = route.params.get('tab') === 'mine' ? 'mine' : manager ? 'team' : 'mine';
    const mineList = myTasks(), teamList = teamTasks();
    const list = tab === 'mine' ? mineList : teamList;
    const attn = list.filter(needsAttention).length;
    const sub = tab === 'mine'
      ? (attn ? `有 <b>${attn}</b> 項需要你留意` : '你的任務都在軌道上')
      : (attn ? `全課有 <b>${attn}</b> 項需要處理` : '全課的任務都在軌道上');
    const tabs = manager ? `<div class="tabs" role="tablist">
      <button type="button" role="tab" class="tab ${tab === 'team' ? 'active' : ''}" data-tab="team" aria-selected="${tab === 'team'}">全課需處理 <span class="count">${teamList.filter(needsAttention).length}</span></button>
      <button type="button" role="tab" class="tab ${tab === 'mine' ? 'active' : ''}" data-tab="mine" aria-selected="${tab === 'mine'}">我的待辦 <span class="count">${mineList.filter(t => t.status !== 'done').length}</span></button></div>` : '';
    root.innerHTML = `<section class="hero"><div class="hero-text"><p class="hello">${greeting()}，${esc(myName())}</p><h2>今天 ${esc(fmtMDW(today()))}</h2><p>${sub}</p></div><div class="kpis">${kpiButtons(list, tab)}</div></section>
      ${tabs}
      <div class="wb-grid"><div class="wb-main">${tab === 'mine' ? renderMine() : renderTeam()}</div><aside class="wb-side">${tab === 'team' ? healthPanel() : myProjectsPanel()}${agendaPanel()}</aside></div>`;
  },
});

delegate(document, 'click', '.view-home [data-tab]', (e, b) => { setQuery({ tab: b.dataset.tab }); renderCurrent(); });
delegate(document, 'change', '[data-act="assign-owner"]', (e, sel) => { if (sel.value) updateTask(sel.dataset.id, { owner: sel.value }, `已指派給 ${sel.value}`); });
delegate(document, 'click', '[data-act="unblock"]', (e, b) => setTaskStatus(b.dataset.id, 'doing'));
