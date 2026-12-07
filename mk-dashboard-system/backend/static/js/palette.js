/* 指令面板（Ctrl／⌘ + K，或按 /）：一個輸入框找到任何東西、做任何事。
 * 輸入文字：搜尋任務、專案、成員；也可以輸入「新增」「看板」「配色」之類的指令。
 * 不輸入時顯示常用指令與你最近要處理的任務。↑↓ 選擇、Enter 執行、Esc 關閉。 */
let paletteEl = null, paletteList = [], paletteIdx = 0;

function paletteCommands() {
  const go = (id, label, ic, keys) => ({ group: '前往', label, icon: ic, hint: keys, run: () => navigate(id) });
  const list = [
    go('home', '工作台', 'home', 'G H'), go('tasks', '任務', 'tasks', 'G T'), go('projects', '專案', 'folder', 'G P'),
    go('timeline', '時間軸', 'timeline', 'G L'), go('team', '團隊', 'team', 'G M'), go('stars', '星星排行', 'star', 'G R'), go('settings', '偏好設定', 'settings', 'G S'),
  ];
  if (isAdmin()) list.push(go('admin/members', '成員與技能', 'members'), go('admin/audit', '操作紀錄', 'audit', 'G A'), go('admin/data', '資料與提醒', 'data'));
  if (canCreateTask()) list.push({ group: '動作', label: '新增任務', icon: 'plus', hint: 'N', run: newTaskAction });
  if (isAdmin()) list.push({ group: '動作', label: '新增專案', icon: 'plus', hint: '⇧ N', run: newProjectAction });
  if (canCreateTask()) list.push({ group: '動作', label: '新增行程', icon: 'calendar', run: newAgendaAction });
  list.push(
    { group: '動作', label: '只看我的任務', icon: 'user', run: () => navigate('tasks', { scope: 'mine', hide: '1' }) },
    { group: '動作', label: '顯示需要處理的任務', icon: 'alert', run: () => navigate('tasks', { attn: '1', hide: '1', scope: isManager() ? 'all' : 'mine' }) },
    { group: '動作', label: '任務看板檢視', icon: 'board', run: () => navigate('tasks', { view: 'board' }) },
    { group: '動作', label: '任務列表檢視', icon: 'list', run: () => navigate('tasks', { view: 'list' }) },
    { group: '設定', label: prefs.theme === 'tropical' ? '切換成奶油玫瑰粉配色' : '切換成淡藍奶油黃配色', icon: 'sparkle', run: () => { setPref('theme', prefs.theme === 'tropical' ? 'aurora' : 'tropical'); renderCurrent(); } },
    { group: '設定', label: prefs.density === 'compact' ? '切換成舒適密度' : '切換成精簡密度', icon: 'panel', run: () => { setPref('density', prefs.density === 'compact' ? 'comfortable' : 'compact'); renderCurrent(); } },
    { group: '設定', label: '收合／展開側欄', icon: 'panel', hint: '[', run: toggleSidebar },
    { group: '說明', label: '快捷鍵說明', icon: 'keyboard', hint: '?', run: () => openShortcuts() },
    { group: '說明', label: '返回工具間', icon: 'back', run: () => { location.href = '/portal'; } },
    { group: '說明', label: '登出', icon: 'logout', run: () => { location.href = '/logout'; } },
  );
  return list;
}

function paletteResults(q) {
  const words = q.toLowerCase().split(/\s+/).filter(Boolean), has = text => words.every(w => text.toLowerCase().includes(w));
  const commands = paletteCommands();
  if (!words.length) {
    const recent = myTasks().filter(t => t.status !== 'done').sort((a, b) => (a.due || '9').localeCompare(b.due || '9')).slice(0, 4)
      .map(t => ({ group: '我的待辦', label: t.title, sub: `${t.project} · ${dueInfo(t).text}`, icon: 'tasks', run: () => openTask(t.id) }));
    return [...recent, ...commands.filter(c => c.group === '前往' || c.group === '動作').slice(0, 12)];
  }
  const cmd = commands.filter(c => has(c.label + ' ' + c.group));
  const taskHits = tasks.filter(t => has([t.title, t.project, t.owner, t.role, t.focus].join(' '))).slice(0, 8)
    .map(t => ({ group: '任務', label: t.title, sub: `${t.project} · ${t.owner || '未指派'} · ${labels[t.status]} · ${dueInfo(t).text}`, icon: 'tasks', run: () => openTask(t.id) }));
  const projHits = projects.filter(p => has([p.name, p.location, p.owner, p.type].join(' '))).slice(0, 5)
    .map(p => ({ group: '專案', label: p.name, sub: `${dateRange(p)} · ${p.location || '地點未定'}`, icon: 'folder', run: () => navigate('projects/' + p.id) }));
  const peopleHits = people.filter(p => has([p.name, p.fullName, p.skills.join(' ')].join(' '))).slice(0, 4)
    .map(p => ({ group: '成員', label: p.name, sub: `${p.skills.join('、') || '尚未設定技能'}　→ 看他的任務`, icon: 'user', run: () => navigate('tasks', { owner: p.name, hide: '1', scope: 'all' }) }));
  return [...cmd.slice(0, 6), ...taskHits, ...projHits, ...peopleHits];
}

function renderPaletteList() {
  const box = paletteEl.querySelector('.palette-list');
  if (!paletteList.length) { box.innerHTML = '<div class="palette-empty">找不到相符的任務、專案或指令</div>'; return; }
  let group = '';
  box.innerHTML = paletteList.map((it, i) => {
    const head = it.group !== group ? `<div class="palette-group">${esc(it.group)}</div>` : '';
    group = it.group;
    return `${head}<button type="button" class="palette-item ${i === paletteIdx ? 'active' : ''}" data-i="${i}" role="option" aria-selected="${i === paletteIdx}">${icon(it.icon)}<span class="pi-main"><b>${esc(it.label)}</b>${it.sub ? `<small>${esc(it.sub)}</small>` : ''}</span>${it.hint ? `<kbd>${esc(it.hint)}</kbd>` : ''}</button>`;
  }).join('');
  const active = box.querySelector('.active'); active && active.scrollIntoView({ block: 'nearest' });
}
function runPalette(i) {
  const item = paletteList[i];
  if (!item) return;
  paletteEl.close();
  setTimeout(() => item.run(), 0);
}

function openPalette(initial = '') {
  if (!paletteEl) {
    paletteEl = document.createElement('dialog');
    paletteEl.className = 'palette';
    paletteEl.setAttribute('aria-label', '搜尋與指令');
    paletteEl.innerHTML = `<div class="palette-input">${icon('search')}<input type="text" id="paletteInput" placeholder="搜尋任務、專案、成員，或輸入指令…" autocomplete="off" aria-label="搜尋與指令"></div><div class="palette-list" role="listbox"></div><div class="palette-foot"><span><kbd>↑</kbd> <kbd>↓</kbd> 選擇</span><span><kbd>Enter</kbd> 執行</span><span><kbd>Esc</kbd> 關閉</span></div>`;
    document.body.append(paletteEl);
    const input = paletteEl.querySelector('input');
    input.addEventListener('input', () => { paletteList = paletteResults(input.value.trim()); paletteIdx = 0; renderPaletteList(); });
    input.addEventListener('keydown', e => {
      if (e.key === 'ArrowDown') { e.preventDefault(); paletteIdx = (paletteIdx + 1) % Math.max(1, paletteList.length); renderPaletteList(); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); paletteIdx = (paletteIdx - 1 + paletteList.length) % Math.max(1, paletteList.length); renderPaletteList(); }
      else if (e.key === 'Enter') { e.preventDefault(); runPalette(paletteIdx); }
    });
    paletteEl.addEventListener('click', e => { const b = e.target.closest('[data-i]'); if (b) runPalette(+b.dataset.i); else if (e.target === paletteEl) paletteEl.close(); });
    paletteEl.addEventListener('mousemove', e => { const b = e.target.closest('[data-i]'); if (b && +b.dataset.i !== paletteIdx) { paletteIdx = +b.dataset.i; paletteEl.querySelectorAll('.palette-item').forEach((el, i) => el.classList.toggle('active', i === paletteIdx)); } });
  }
  if (paletteEl.open) return;
  closeMenu();
  const input = paletteEl.querySelector('input');
  input.value = initial; paletteList = paletteResults(initial); paletteIdx = 0; renderPaletteList();
  paletteEl.showModal(); input.focus();
}
