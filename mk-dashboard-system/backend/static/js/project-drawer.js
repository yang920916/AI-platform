/* 專案與行程的抽屜：新增／修改／刪除專案（只有主管），新增／修改／刪除行程（主管與該專案的負責人）。
 * 以前公司、優先等級、專案負責人、交付日要到另一個視窗改；現在專案的所有欄位都在同一個抽屜。 */

const COMPANY_OPTIONS = [['', '待分類'], ['示範', '示範'], ['範例', '範例'], ['跨公司', '跨公司']];
const PRIORITY_OPTIONS = [['', '未設定'], ['緊急', '緊急'], ['高', '高'], ['一般', '一般']];

function projectFormBody(p) {
  const owners = [...new Set([...people.map(x => x.name), p.owner].filter(Boolean))];
  return `<form id="projectForm" novalidate>
    ${field('name', '專案名稱', `<input id="f-name" name="name" maxlength="120" value="${esc(p.name)}" placeholder="例如：秋季品牌展覽" data-autofocus required>`, { required: true })}
    <div class="form-grid">
      ${field('type', '專案類型', `<select id="f-type" name="type">${options(PROJECT_TYPES, p.type, null)}</select>`)}
      ${field('company', '所屬公司', `<select id="f-company" name="company">${options(COMPANY_OPTIONS, p.company || '', null)}</select>`)}
      ${field('priority', '優先等級', `<select id="f-priority" name="priority">${options(PRIORITY_OPTIONS, p.priority || '', null)}</select>`)}
      ${field('owner', '專案負責人', `<select id="f-owner" name="owner"><option value="">未指定</option>${owners.map(n => `<option ${n === p.owner ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select>`, { hint: '可管理這個專案的任務與行程' })}
      ${field('startDate', '開始日期', `<input id="f-startDate" name="startDate" type="date" value="${esc(p.startDate)}">`)}
      ${field('endDate', '結束日期', `<input id="f-endDate" name="endDate" type="date" value="${esc(p.endDate)}">`)}
      ${field('deliveryDate', '交付日期（選填）', `<input id="f-deliveryDate" name="deliveryDate" type="date" value="${esc(p.deliveryDate)}">`, { hint: '時間軸依交付日排列；留白則用結束日期', span: true })}
    </div>
    <p class="field-note">開始與結束日期都留白時，專案會列在時間軸的「待排程」。</p>
    ${field('location', '地點', `<input id="f-location" name="location" maxlength="200" value="${esc(p.location)}" placeholder="例如：南港展覽館 1 館">`)}
    ${field('description', '專案說明', `<textarea id="f-description" name="description" rows="4" maxlength="2000" placeholder="目標、對象或主管需要掌握的事項">${esc(p.description)}</textarea>`)}
  </form>`;
}

function readProjectForm(form) {
  const f = new FormData(form), get = k => (f.get(k) ?? '').toString().trim();
  return { name: get('name'), type: get('type'), company: get('company'), priority: get('priority'), owner: get('owner'), startDate: get('startDate'), endDate: get('endDate'), deliveryDate: get('deliveryDate'), location: get('location'), description: get('description') };
}
function validateProject(v, selfId) {
  const errors = {};
  if (!v.name) errors.name = '請輸入專案名稱';
  else if (projects.some(p => p.id !== selfId && p.name === v.name)) errors.name = '已有相同名稱的專案，請換一個名稱';
  if (!!v.startDate !== !!v.endDate) errors[v.startDate ? 'endDate' : 'startDate'] = '開始與結束日期要一起填，或都留白';
  else if (v.startDate && v.endDate < v.startDate) errors.endDate = '結束日期不能早於開始日期';
  return errors;
}

function openProjectDrawer(id) {
  if (!isAdmin()) { toast('只有主管可以修改專案資料'); return false; }
  const creating = id === 'new';
  const p = creating ? { name: '', type: PROJECT_TYPES[0], company: '', priority: '', owner: '', startDate: '', endDate: '', deliveryDate: '', location: '', description: '' } : projectById(id);
  if (!p) { toast('找不到這個專案，可能已被刪除'); return false; }
  const tasksCount = creating ? 0 : tasksOf(p).length;
  const footer = `${creating ? '' : `<button type="button" class="btn danger-ghost" data-act="project-delete" aria-label="刪除專案" title="刪除專案">${icon('trash')}<span class="lbl">刪除專案</span></button>`}<span class="grow"><span class="dirty-note">尚未儲存</span></span>
    <button type="button" class="btn" data-act="drawer-close">取消</button><button type="submit" form="projectForm" class="btn primary">${creating ? '建立專案' : '儲存'} <kbd>${MOD_KEY} ↵</kbd></button>`;
  const el = openDrawer({
    title: creating ? '新增專案' : '修改專案',
    subtitle: creating ? '建立後可以馬上新增行程與任務' : `${tasksCount} 項任務、${(p.agenda || []).length} 項行程；最後修改 ${esc(p.updatedBy || '—')}｜${esc(formatStamp(p.updatedAt) || '—')}`,
    body: projectFormBody(p), footer, wide: true,
  });
  el.dataset.kind = 'project';
  const form = el.querySelector('#projectForm');
  form.addEventListener('submit', e => { e.preventDefault(); submitProject(creating ? null : id); });
  const start = form.elements.startDate, end = form.elements.endDate;
  start.addEventListener('change', () => { if (start.value && (!end.value || end.value < start.value)) end.value = start.value; });
  delegate(el, 'click', '[data-act="project-delete"]', () => deleteProjectFlow(id));
  return true;
}

async function submitProject(id) {
  const form = $('#projectForm'), v = readProjectForm(form);
  if (showFieldErrors(form, validateProject(v, id))) return;
  let target, oldName;
  if (id) {
    target = projectById(id); if (!target) { toast('這個專案已被刪除'); closeDrawerNow(); return; }
    oldName = target.name;
    Object.assign(target, v);
    if (oldName !== v.name) tasks.forEach(t => { if (t.project === oldName) t.project = v.name; });
  } else {
    target = { id: newId(), ...v, agenda: [] };
    projects.push(target);
  }
  const newProjectId = target.id;
  const ok = await save();
  render();
  if (!ok) return;
  markDrawerClean(); closeDrawerNow();
  if (id) toast('專案已更新');
  else { toast(`專案「${v.name}」已建立，接著可以新增行程與任務`); navigate('projects/' + newProjectId); }
}

async function deleteProjectFlow(id) {
  const p = projectById(id);
  if (!p || !isAdmin()) return;
  const n = tasksOf(p).length, a = (p.agenda || []).length;
  if (!await confirmAction({ title: '刪除這個專案？', html: `確定要刪除 <strong>${esc(p.name)}</strong> 嗎？<br>會同時刪除 <b>${n}</b> 項任務與 <b>${a}</b> 項行程，無法復原（操作紀錄仍會留下這次刪除）。`, ok: '刪除專案及相關資料' })) return;
  tasks = tasks.filter(t => t.project !== p.name);
  projects.splice(projects.findIndex(x => x.id === id), 1);
  const ok = await save();
  render();
  if (!ok) return;
  markDrawerClean(); closeDrawerNow();
  toast(`「${p.name}」已刪除`);
  if (currentRoute.name === 'projects' && currentRoute.segs[1]) navigate('projects');
}

/* ---------------- 行程 ---------------- */
function agendaFormBody(a, projectName) {
  return `<form id="agendaForm" novalidate>
    ${field('project', '所屬專案', `<select id="f-project" name="project">${projectOptions(projectName)}</select>`, { required: true })}
    <div class="form-grid">
      ${field('date', '日期', `<input id="f-date" name="date" type="date" value="${esc(a.date)}" required>`, { required: true })}
      ${field('time', '時間', `<input id="f-time" name="time" type="time" value="${esc(a.time)}" required>`, { required: true })}
    </div>
    ${field('title', '行程／事件名稱', `<input id="f-title" name="title" maxlength="120" value="${esc(a.title)}" placeholder="例如：開幕導覽、講師彩排" data-autofocus required>`, { required: true })}
    ${field('note', '備註（選填）', `<input id="f-note" name="note" maxlength="200" value="${esc(a.note)}" placeholder="地點、對象或注意事項">`)}
  </form>`;
}

// spec：'' 或專案名稱 = 新增；'<專案編號>:<第幾筆>' = 修改。
function openAgendaDrawer(spec, editing = false) {
  if (!manageableProjects().length) { toast('目前沒有您可以管理的專案，不能新增行程'); return false; }
  let a = { date: '', time: '09:00', title: '', note: '' }, p = projectByName(spec) || manageableProjects()[0], index = -1;
  if (editing) {
    const [pid, i] = spec.split(':'); p = projectById(pid); index = +i;
    if (!p || !p.agenda || !p.agenda[index]) { toast('找不到這筆行程，可能已被刪除'); return false; }
    if (!canManageProject(p.name)) { toast('只有主管或這個專案的負責人可以修改行程'); return false; }
    a = p.agenda[index];
  } else if (p && p.startDate) a.date = p.startDate >= today() ? p.startDate : (p.endDate >= today() ? today() : p.startDate);
  const footer = `${editing ? `<button type="button" class="btn danger-ghost" data-act="agenda-delete" aria-label="刪除行程" title="刪除行程">${icon('trash')}<span class="lbl">刪除</span></button>` : ''}<span class="grow"><span class="dirty-note">尚未儲存</span></span>
    <button type="button" class="btn" data-act="drawer-close">取消</button>${editing ? '' : '<button type="button" class="btn" data-act="agenda-more">儲存並繼續新增</button>'}<button type="submit" form="agendaForm" class="btn primary">${editing ? '儲存' : '加入行程'} <kbd>${MOD_KEY} ↵</kbd></button>`;
  const el = openDrawer({ title: editing ? '修改行程' : '新增行程', subtitle: p ? `${esc(p.name)}｜${esc(dateRange(p))}` : '', body: agendaFormBody(a, p ? p.name : ''), footer });
  el.dataset.kind = 'agenda';
  const form = el.querySelector('#agendaForm');
  form.addEventListener('submit', e => { e.preventDefault(); submitAgenda(editing ? { pid: p.id, index } : null, false); });
  form.elements.project.addEventListener('change', () => { const q = projectByName(form.elements.project.value); el.querySelector('.drawer-head p').textContent = q ? `${q.name}｜${dateRange(q)}` : ''; });
  delegate(el, 'click', '[data-act="agenda-more"]', () => submitAgenda(null, true));
  delegate(el, 'click', '[data-act="agenda-delete"]', () => deleteAgenda(p.id, index));
  return true;
}

async function submitAgenda(edit, more) {
  const form = $('#agendaForm'), f = new FormData(form), get = k => (f.get(k) ?? '').toString().trim();
  const v = { project: get('project'), date: get('date'), time: get('time'), title: get('title'), note: get('note') };
  const p = edit ? projectById(edit.pid) : projectByName(v.project), errors = {};
  if (!v.title) errors.title = '請輸入行程名稱';
  if (!v.date) errors.date = '請選擇日期'; else if (p && p.startDate && p.endDate && (v.date < p.startDate || v.date > p.endDate)) errors.date = `日期要在專案期間內（${dateRange(p)}）`;
  if (!v.time) errors.time = '請選擇時間';
  if (!p) errors.project = '請選擇專案';
  if (showFieldErrors(form, errors)) return;
  const item = { date: v.date, time: v.time, title: v.title, note: v.note };
  if (edit) {
    const target = projectById(edit.pid), moved = v.project !== target.name;
    if (moved) { const dest = projectByName(v.project); target.agenda.splice(edit.index, 1); (dest.agenda || (dest.agenda = [])).push(item); }
    else target.agenda[edit.index] = item;
  } else (p.agenda || (p.agenda = [])).push(item);
  const ok = await save();
  render();
  if (!ok) return;
  markDrawerClean();
  toast(edit ? '行程已更新' : `已加入行程「${v.title}」`);
  if (more) { form.elements.title.value = ''; form.elements.note.value = ''; clearFieldErrors(form); form.elements.title.focus(); return; }
  closeDrawerNow();
}

async function deleteAgenda(pid, index) {
  const p = projectById(pid), a = p && p.agenda && p.agenda[index];
  if (!a) return;
  if (!await confirmAction({ title: '刪除這筆行程？', html: `確定要刪除 <strong>${esc(a.title)}</strong>（${esc(fmtMD(a.date))} ${esc(a.time)}）嗎？`, ok: '確認刪除' })) return;
  p.agenda.splice(index, 1);
  const ok = await save();
  render();
  if (!ok) return;
  markDrawerClean(); closeDrawerNow();
  toast('行程已刪除');
}

registerDrawer('new-project', () => openProjectDrawer('new'));
registerDrawer('project', id => openProjectDrawer(id));
registerDrawer('new-agenda', name => openAgendaDrawer(name));
registerDrawer('agenda', spec => openAgendaDrawer(spec, true));
