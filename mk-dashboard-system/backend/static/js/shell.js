/* 外殼：左側導覽、頂端列、手機底部導覽、「新增」選單、使用者選單，以及全域的按鈕動作。
 * 導覽項目只在這裡定義一次，側欄、手機底部導覽、指令面板都從同一份清單產生，不會對不上。 */
const NAV = [
  { id: 'home', label: '工作台', icon: 'home', badge: () => (isManager() ? tasks.filter(needsAttention) : myTasks().filter(needsAttention)).length },
  { id: 'tasks', label: '任務', icon: 'tasks' },
  { id: 'projects', label: '專案', icon: 'folder' },
  { id: 'timeline', label: '時間軸', icon: 'timeline' },
  { id: 'team', label: '團隊', icon: 'team' },
  { id: 'stars', label: '星星排行', icon: 'star' },
];
const NAV_ADMIN = [
  { id: 'admin/members', label: '成員與技能', icon: 'members' },
  { id: 'admin/audit', label: '操作紀錄', icon: 'audit' },
  { id: 'admin/data', label: '資料與提醒', icon: 'data' },
];
const navHref = id => '#/' + id;

function renderShell() {
  const link = (n, cls = '') => `<a class="nav-item ${cls}" data-nav="${n.id}" href="${navHref(n.id)}" title="${esc(n.label)}">${icon(n.icon)}<span class="nav-label">${esc(n.label)}</span>${n.badge ? `<b class="nav-badge" data-badge="${n.id}" hidden></b>` : ''}</a>`;
  $('#sideNav').innerHTML = NAV.map(n => link(n)).join('')
    + `<div class="nav-group" id="navAdminGroup" hidden><div class="nav-group-title">管理</div>${NAV_ADMIN.map(n => link(n)).join('')}</div>`;
  $('#sideBottom').innerHTML = `${link({ id: 'settings', label: '偏好設定', icon: 'settings' })}
    <button type="button" class="user-card" data-act="user-menu" aria-haspopup="menu"><span id="userAvatar"></span><span class="user-text"><strong id="userName"></strong><small id="userRole"></small></span>${icon('chevronDown', 'user-caret')}</button>`;
  $('#tabbar').innerHTML = NAV.slice(0, 5).map(n => `<a class="tab-item" data-nav="${n.id}" href="${navHref(n.id)}">${icon(n.icon)}<span>${esc(n.label)}</span><b class="nav-badge" data-badge="${n.id}" hidden></b></a>`).join('')
    + `<button type="button" class="tab-item" data-act="more-menu">${icon('more')}<span>更多</span></button>`;
}

// 依登入者與資料刷新導覽上會變的部分：徽章數字、管理群組、新增按鈕、使用者資訊。
function renderChrome() {
  NAV.filter(n => n.badge).forEach(n => {
    const count = n.badge();
    $$(`[data-badge="${n.id}"]`).forEach(b => { b.hidden = !count; b.textContent = count > 99 ? '99+' : count; });
  });
  $('#navAdminGroup').hidden = !isAdmin();
  $('#addBtn').hidden = !(canCreateTask() || isAdmin());
  $('#userAvatar').innerHTML = avatar(myName(), 'md');
  $('#userName').textContent = myName();
  $('#userRole').textContent = `${roleLabel()}｜${me.username}`;
}

/* ---------------- 新增 ---------------- */
function currentProjectName() {
  const r = currentRoute;
  if (!r) return '';
  if (r.name === 'projects' && r.segs[1]) { const p = projectById(r.segs[1]); if (p) return p.name; }
  const named = r.params.get('project');
  if (named && projectByName(named)) return named;
  try { const last = sessionStorage.getItem('md-last-project'); if (last && projectByName(last)) return last; } catch (_) { /* 略過 */ }
  return '';
}
function newTaskAction() {
  if (!canCreateTask()) { toast('目前沒有您可以管理的專案，不能新增任務'); return; }
  const name = currentProjectName();
  openDrawerRoute(name ? 'new-task:' + encodeURIComponent(name) : 'new-task');
}
function newProjectAction() {
  if (!isAdmin()) { toast('只有主管可以建立專案'); return; }
  openDrawerRoute('new-project');
}
function newAgendaAction() {
  if (!canCreateTask()) { toast('目前沒有您可以管理的專案，不能新增行程'); return; }
  const name = currentProjectName();
  openDrawerRoute('new-agenda' + (name ? ':' + encodeURIComponent(name) : ''));
}
const openTask = id => openDrawerRoute('task:' + id);

function openAddMenu(anchor) {
  const items = [];
  if (canCreateTask()) items.push({ label: '新增任務', icon: 'tasks', act: 'new-task', kbd: 'N' });
  if (isAdmin()) items.push({ label: '新增專案', icon: 'folder', act: 'new-project', kbd: '⇧N' });
  if (canCreateTask()) items.push({ label: '新增行程', icon: 'calendar', act: 'new-agenda' });
  openMenu(anchor, items, item => ({ 'new-task': newTaskAction, 'new-project': newProjectAction, 'new-agenda': newAgendaAction })[item.act]());
}

function openUserMenu(anchor) {
  openMenu(anchor, [
    { label: '偏好設定', icon: 'settings', act: 'settings' },
    { label: '快捷鍵說明', icon: 'keyboard', act: 'shortcuts', kbd: '?' },
    { sep: true },
    { label: '返回工具間', icon: 'back', href: '/portal' },
    { label: '登出', icon: 'logout', href: '/logout' },
  ], item => { if (item.act === 'settings') navigate('settings'); if (item.act === 'shortcuts') openShortcuts(); }, { align: 'left' });
}

function openMoreMenu(anchor) {
  const items = [{ label: '星星排行', icon: 'star', act: 'go:stars' }, { label: '偏好設定', icon: 'settings', act: 'settings' }];
  if (isAdmin()) NAV_ADMIN.slice().reverse().forEach(n => items.unshift({ label: n.label, icon: n.icon, act: 'go:' + n.id }));
  items.push({ sep: true }, { label: '返回工具間', icon: 'back', href: '/portal' }, { label: '登出', icon: 'logout', href: '/logout' });
  openMenu(anchor, items, item => { if (item.act === 'settings') navigate('settings'); else if (item.act.startsWith('go:')) navigate(item.act.slice(3)); });
}

function toggleSidebar() { setPref('sidebar', prefs.sidebar === 'collapsed' ? 'expanded' : 'collapsed'); }

/* ---------------- 儲存狀態 ---------------- */
let wasSaving = false;
new MutationObserver(() => {
  const saving = document.body.classList.contains('saving');
  const box = $('#saveState');
  if (saving) { box.className = 'save-state is-saving'; box.innerHTML = '儲存中…'; }
  else if (wasSaving) { box.className = 'save-state is-saved'; box.innerHTML = `${icon('check')}<span>已儲存</span>`; clearTimeout(box._t); box._t = setTimeout(() => { box.className = 'save-state'; box.innerHTML = ''; }, 3500); }
  wasSaving = saving;
}).observe(document.body, { attributes: true, attributeFilter: ['class'] });

/* ---------------- 全域按鈕動作 ---------------- */
document.addEventListener('click', e => {
  const el = e.target.closest('[data-act]');
  if (!el) return;
  const act = el.dataset.act;
  if (act === 'palette') openPalette();
  else if (act === 'add-menu') openAddMenu(el);
  else if (act === 'user-menu') openUserMenu(el);
  else if (act === 'more-menu') openMoreMenu(el);
  else if (act === 'toggle-sidebar') toggleSidebar();
  else if (act === 'new-task') newTaskAction();
  else if (act === 'new-project') newProjectAction();
  else if (act === 'new-agenda') newAgendaAction();
  else if (act === 'open-task') { e.preventDefault(); openTask(el.dataset.id); }
  else if (act === 'goto') { e.preventDefault(); navigate(el.dataset.to, Object.fromEntries(new URLSearchParams(el.dataset.q || ''))); }
});
