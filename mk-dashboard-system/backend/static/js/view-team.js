/* 團隊：把原本分散在三個地方的「人」整理成一頁，三個分頁：
 *   成員     ─ 每個人的技能與手上的工作量（點進去直接看他的任務）
 *   工作配置 ─ 每個人的工作品項與比例（圓餅圖），全員可看、主管可編輯
 * 星星排行是獨立的導覽項目（view-stars.js）；舊網址 #/team?tab=stars 會自動轉過去。 */
function workload(name) {
  const mine = tasks.filter(t => t.owner === name && t.status !== 'done');
  return { open: mine.length, overdue: mine.filter(t => daysTo(t.due) < 0).length, week: mine.filter(t => { const d = daysTo(t.due); return d !== null && d >= 0 && d <= 7; }).length, blocked: mine.filter(t => t.status === 'blocked').length };
}

function membersTabHtml() {
  if (!people.length) return emptyState('還沒有成員', isAdmin() ? '到「管理 › 成員與技能」新增成員。' : '主管建立成員後會顯示在這裡。', isAdmin() ? '<a class="btn primary" href="#/admin/members">前往成員與技能</a>' : '');
  const maxOpen = Math.max(1, ...people.map(p => workload(p.name).open));
  return `<div class="mgrid">${people.map(p => {
    const w = workload(p.name), profile = responsibilityProfiles.find(x => x.name === p.name);
    return `<a class="mcard" href="#/tasks?owner=${encodeURIComponent(p.name)}&hide=1&scope=all">
      <div class="mc-top">${avatar(p.name, 'lg')}<div class="mc-id"><strong>${esc(p.name)}</strong><small>${p.fullName && p.fullName !== p.name ? esc(p.fullName) : esc(p.username)}</small></div>${starsOf(p.name) ? `<span class="chip chip-star">★ ${starsOf(p.name)}</span>` : ''}${w.overdue ? `<span class="chip chip-danger">逾期 ${w.overdue}</span>` : ''}</div>
      <div class="skill-chips">${p.skills.length ? p.skills.map(s => `<span class="skill-chip">${esc(s)}</span>`).join('') : '<span class="muted">尚未設定技能</span>'}</div>
      <div class="mc-load"><div class="mc-load-row"><span>手上任務</span><b>${w.open}</b></div>${progressBar(w.open / maxOpen * 100)}<div class="mc-load-meta"><span>7 天內到期 ${w.week}</span><span>卡關 ${w.blocked}</span>${profile ? `<span>配置 ${responsibilityTotal(profile)}%</span>` : ''}</div></div>
    </a>`;
  }).join('')}</div>`;
}

registerView('team', {
  title: '團隊',
  render(root, route) {
    const tab = ['members', 'allocation'].includes(route.params.get('tab')) ? route.params.get('tab') : 'members';
    const tabs = [['members', '成員'], ['allocation', '工作配置']];
    const actions = tab === 'allocation' && isAdmin() ? '<button type="button" class="btn primary" data-act="add-profile">＋ 新增人員配置</button>'
      : tab === 'members' && isAdmin() ? '<a class="btn" href="#/admin/members">管理成員與技能</a>' : '';
    root.innerHTML = pageHeader('團隊', tab === 'members' ? '每位成員的技能與目前的工作量' : '每個人的工作品項與時間比例', actions)
      + `<div class="tabs" role="tablist">${tabs.map(([k, l]) => `<button type="button" role="tab" class="tab ${tab === k ? 'active' : ''}" data-ttab="${k}" aria-selected="${tab === k}">${l}</button>`).join('')}</div>`
      + `<div class="tabpanel-plain">${tab === 'members' ? membersTabHtml() : allocationHtml()}</div>`;
    if (route.params.get('tab') === 'stars') setTimeout(() => navigate('stars'), 0); // 舊網址轉到新的星星排行頁
    $('#memberNames').innerHTML = people.map(p => `<option value="${esc(p.name)}">`).join('');
  },
});
delegate(document, 'click', '[data-ttab]', (e, b) => { setQuery({ tab: b.dataset.ttab === 'members' ? '' : b.dataset.ttab }); renderCurrent(); });
