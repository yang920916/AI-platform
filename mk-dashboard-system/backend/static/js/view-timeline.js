/* 時間軸：每個專案一條橫條（開始 → 結束），依公司分組，今天有一條線，交付日用 ◆ 標出來。
 * 比原本堆疊的卡片更容易一眼看出「哪些專案重疊、哪段時間最忙」。點橫條進入專案頁。
 * 期間（從哪個月開始、看幾個月）與篩選都放在網址裡。 */
const ymOf = iso => iso.slice(0, 7);
const addMonths = (ym, n) => { const d = new Date(+ym.slice(0, 4), +ym.slice(5, 7) - 1 + n, 1); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`; };
const daysInMonth = ym => new Date(+ym.slice(0, 4), +ym.slice(5, 7), 0).getDate();
const GROUP_ORDER = ['示範', '範例', '跨公司', '待分類'];

function readTimelineParams(params) {
  const span = [3, 6, 9, 12].includes(+params.get('span')) ? +params.get('span') : 6;
  const from = /^\d{4}-\d{2}$/.test(params.get('from') || '') ? params.get('from') : ymOf(today());
  return { span, from, company: params.get('company') || '', priority: params.get('priority') || '', owner: params.get('owner') || '' };
}

function ganttHtml(f) {
  const rangeStart = f.from + '-01', rangeEnd = addMonths(f.from, f.span - 1) + '-' + String(daysInMonth(addMonths(f.from, f.span - 1))).padStart(2, '0');
  const total = daysBetween(rangeStart, rangeEnd) + 1;
  const pct = iso => Math.max(0, Math.min(100, daysBetween(rangeStart, iso) / total * 100));
  const months = Array.from({ length: f.span }, (_, i) => addMonths(f.from, i));
  const ownerOf = p => [p.owner, ...tasksOf(p).map(t => t.owner)].filter(Boolean);
  const pass = p => (!f.company || companyOf(p) === f.company) && (!f.priority || priorityOf(p) === f.priority) && (!f.owner || ownerOf(p).includes(f.owner));
  const all = projects.filter(pass);
  const dated = all.filter(p => p.startDate && p.endDate), pending = all.filter(p => !(p.startDate && p.endDate));
  const visible = dated.filter(p => p.endDate >= rangeStart && p.startDate <= rangeEnd);
  const outside = dated.length - visible.length;

  const scale = months.map(ym => `<div class="g-month ${ym === ymOf(today()) ? 'now' : ''}" style="width:${daysInMonth(ym) / total * 100}%"><b>${+ym.slice(5)}月</b>${ym.slice(5) === '01' || ym === f.from ? `<small>${ym.slice(0, 4)}</small>` : ''}</div>`).join('');
  const lines = months.map(ym => `<i class="g-line" style="left:${pct(ym + '-01')}%"></i>`).join('');
  const t = today(), todayLine = t >= rangeStart && t <= rangeEnd ? `<i class="g-today" style="left:${pct(t)}%"><span>今天</span></i>` : '';

  const groups = GROUP_ORDER.map(name => ({ name, items: visible.filter(p => companyOf(p) === name).sort((a, b) => a.startDate.localeCompare(b.startDate)) })).filter(g => g.items.length);
  const rows = groups.map(g => `<div class="g-group"><span>${esc(g.name)}</span><b>${g.items.length}</b></div>` + g.items.map(p => {
    const s = projectStats(p), left = pct(p.startDate), right = pct(addDays(p.endDate, 1)), width = Math.max(right - left, 0.6);
    const cutL = p.startDate < rangeStart, cutR = p.endDate > rangeEnd, short = width < 14; // 太短的橫條放不下名稱，名稱改放在旁邊
    const deliver = p.deliveryDate && p.deliveryDate >= rangeStart && p.deliveryDate <= rangeEnd && p.deliveryDate !== p.endDate ? `<span class="g-delivery" style="left:${pct(p.deliveryDate)}%" title="交付日 ${esc(fmtMDW(p.deliveryDate))}">◆</span>` : '';
    return `<div class="g-row"><a class="g-label" href="#/projects/${esc(p.id)}" title="${esc(p.name)}">${p.owner ? avatar(p.owner, 'sm') : ''}<span class="g-name">${esc(p.name)}</span><small>${s.progress}%</small></a>
      <div class="g-track"><a class="g-bar pr-${({ 緊急: 'urgent', 高: 'high', 一般: 'normal' })[p.priority] || 'none'} ${s.phase === 'ended' ? 'ended' : ''} ${cutL ? 'cut-l' : ''} ${cutR ? 'cut-r' : ''} ${short ? 'short' : ''} health-${s.health}" style="left:${left}%;width:${width}%" href="#/projects/${esc(p.id)}" title="${esc(p.name)}｜${esc(dateRange(p))}｜進度 ${s.progress}%"><i style="width:${s.progress}%"></i><span>${esc(p.name)}</span></a>${short ? `<span class="g-out ${left + width > 78 ? 'on-left' : ''}" style="${left + width > 78 ? `right:${100 - left}%` : `left:${left + width}%`}">${esc(p.name)}・${esc(fmtMD(p.startDate))}${p.endDate !== p.startDate ? '–' + esc(fmtMD(p.endDate)) : ''}</span>` : ''}${deliver}</div></div>`;
  }).join('')).join('');

  const body = visible.length ? `<div class="gantt-scroll"><div class="gantt"><div class="g-head"><div class="g-corner">專案</div><div class="g-scale">${scale}</div></div><div class="g-body">${rows}<div class="g-layer">${lines}${todayLine}</div></div></div></div>`
    : emptyState('這段期間沒有符合條件的專案', outside ? `有 ${outside} 個專案在其他月份，可以用上方的 ‹ › 切換。` : '建立專案後會顯示在這裡。');
  const pendingHtml = pending.length ? `<section class="card pad pending"><h3>待排程（還沒有開始與結束日期）<span class="count">${pending.length}</span></h3><div class="chips">${pending.map(p => `<a class="chip-link" href="#/projects/${esc(p.id)}">${esc(p.name)}${companyChip(p)}</a>`).join('')}</div></section>` : '';
  return { html: body + pendingHtml, summary: `${visible.length} 個專案${outside ? `（另有 ${outside} 個在其他月份）` : ''}${pending.length ? `，${pending.length} 個待排程` : ''}`, label: `${f.from.replace('-', '/')} – ${addMonths(f.from, f.span - 1).replace('-', '/')}` };
}

registerView('timeline', {
  title: '時間軸',
  render(root, route) {
    const f = readTimelineParams(route.params), g = ganttHtml(f);
    const owners = [...new Set([...people.map(p => p.name), ...projects.map(p => p.owner)].filter(Boolean))];
    root.innerHTML = pageHeader('專案時間軸', `<span>${g.summary}</span>`, `<button type="button" class="btn" data-act="timeline-export">${icon('download')}匯出 PPTX</button>`)
      + `<div class="card toolbar-card"><div class="toolbar">
          <div class="seg" role="group"><button type="button" class="seg-btn icon-only" data-shift="-1" aria-label="往前">${icon('chevronLeft')}</button><button type="button" class="seg-btn" data-shift="0">今天</button><button type="button" class="seg-btn icon-only" data-shift="1" aria-label="往後">${icon('chevronRight')}</button></div>
          <b class="range-label">${esc(g.label)}</b>
          <select data-tl="span" aria-label="顯示幾個月">${options([[3, '3 個月'], [6, '6 個月'], [9, '9 個月'], [12, '12 個月']], f.span, null)}</select>
          <select data-tl="company" aria-label="公司">${options([['', '所有公司'], ...COMPANIES.map(c => [c, c]), ['待分類', '待分類']], f.company, null)}</select>
          <select data-tl="priority" aria-label="優先等級">${options([['', '所有等級'], ...PRIORITIES.map(c => [c, c]), ['未設定', '未設定']], f.priority, null)}</select>
          <select data-tl="owner" aria-label="人員">${options([['', '所有人員'], ...owners.map(n => [n, n])], f.owner, null)}</select>
        </div>
        <div class="legend"><span class="lg pr-urgent">緊急</span><span class="lg pr-high">高</span><span class="lg pr-normal">一般</span><span class="lg pr-none">未設定</span><span class="lg ended">已結束</span><span class="lg-d">◆ 交付日</span><span class="muted">橫條內的深色是整體進度</span></div></div>`
      + g.html;
  },
});

function shiftTimeline(dir) {
  const f = readTimelineParams(parseRoute().params);
  const step = Math.max(1, Math.round(f.span / 2));
  setQuery({ from: dir === 0 ? '' : addMonths(f.from, dir * step) });
  renderCurrent();
}
delegate(document, 'click', '[data-shift]', (e, b) => shiftTimeline(+b.dataset.shift));
delegate(document, 'change', '[data-tl]', (e, sel) => { setQuery({ [sel.dataset.tl]: sel.value }); renderCurrent(); });
delegate(document, 'click', '[data-act="timeline-export"]', () => exportPptx(tasks.slice().sort(SORTERS.due)));
