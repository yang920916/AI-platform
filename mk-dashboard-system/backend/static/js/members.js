/* 成員主檔與技能（管理 › 成員與技能，只有主管）：成員的姓名、綽號、公司帳號與技能，以及技能標籤本身（就是任務的「負責角色」）。
 * 畫面名稱規則：有綽號用綽號，沒有就用姓名；任務、人力配置、星星排行都用這個名稱。
 * 任務只能指派給有該技能的成員（伺服器也會檢查）；拿掉成員的某項技能，他在這項技能下負責的任務會改為「未指派」。 */
let memberEditId = null;

const screenName = p => p.nickname || p.fullName;
const memberTaskCount = name => tasks.filter(t => t.owner === name).length;
const skillChips = skills => skills.length ? skills.map(s => `<span class="skill-chip">${esc(s)}</span>`).join('') : '<span class="muted">尚未設定技能</span>';

function membersAdminHtml() {
  const memberRows = people.length ? people.map(p => `<tr>
    <td><div class="who">${avatar(p.name, 'sm')}<div><strong>${esc(p.name)}</strong>${p.fullName && p.fullName !== p.name ? `<small>${esc(p.fullName)}</small>` : ''}</div></div></td>
    <td><div class="skill-chips">${skillChips(p.skills)}</div></td>
    <td><code>${esc(p.username)}</code></td>
    <td>${memberTaskCount(p.name)} 項</td>
    <td class="row-actions"><button class="btn small" type="button" data-edit-member="${esc(p.id)}">修改</button><button class="btn small danger-ghost" type="button" data-delete-member="${esc(p.id)}">刪除</button></td>
  </tr>`).join('') : '<tr><td colspan="5">' + emptyState('還沒有成員', '按右上角「＋ 新增成員」建立。') + '</td></tr>';
  const skillRows = roles.length ? roles.map((role, i) => `<div class="skill-row"><div class="skill-row-main"><span class="skill-chip">${esc(role)}</span><small>${people.filter(p => p.skills.includes(role)).length} 位成員・${tasks.filter(t => t.role === role).length} 項任務使用中</small></div><div class="row-actions"><button class="btn small" type="button" data-rename-skill="${i}">改名</button><button class="btn small danger-ghost" type="button" data-delete-skill="${i}">刪除</button></div></div>`).join('') : emptyState('尚未建立技能', '在下方輸入名稱新增。');
  return `<section class="card"><header class="card-head"><div><h3>成員主檔</h3><p class="muted">姓名、綽號與技能。畫面上一律顯示綽號（沒有綽號就顯示姓名）；任務只能指派給有該技能的成員。</p></div><span class="count">${people.length}</span></header>
      <div class="table-scroll"><table class="atable"><thead><tr><th>成員</th><th>技能</th><th>登入帳號</th><th>負責任務</th><th><span class="sr-only">操作</span></th></tr></thead><tbody>${memberRows}</tbody></table></div></section>
    <section class="card"><header class="card-head"><div><h3>技能標籤</h3><p class="muted">每個技能就是任務的「負責角色」：新增任務時選技能，負責人只能從有這項技能的成員中挑。</p></div><span class="count">${roles.length}</span></header>
      <div class="skill-list">${skillRows}</div>
      <form class="inline-add" id="skillAddForm"><input name="name" maxlength="40" placeholder="新增技能，例如：攝影、影片剪輯" aria-label="新技能名稱" autocomplete="off"><button class="btn primary" type="submit">＋ 新增技能</button></form></section>`;
}

registerView('admin/members', {
  title: '成員與技能', admin: true,
  render(root) {
    root.innerHTML = pageHeader('成員與技能', '誰能被指派任務，取決於他有哪些技能', '<button class="btn primary" id="addMemberBtn" type="button" data-act="add-member">＋ 新增成員</button>') + membersAdminHtml();
  },
});

/* ---------------- 新增／修改成員 ---------------- */
// 從中央 IAM 取回「有 MK_Dashboard 權限的帳號」，給新增人員時挑選。連不上時仍可手動輸入工號。
let iamUsers = [], iamUsersLoaded = false;
async function loadIamUserOptions() {
  if (iamUsersLoaded) return;
  try {
    iamUsers = (await apiGet('/api/admin/iam-users')).users;
    $('#iamUsers').innerHTML = iamUsers.map(u => `<option value="${esc(u.username)}">${esc(u.name)}${u.department ? '（' + esc(u.department) + '）' : ''}</option>`).join('');
    iamUsersLoaded = true;
  } catch (_) { /* 連不上就手動輸入 */ }
}

function openMemberDialog(id) {
  if (!isAdmin()) { toast('只有主管可以管理成員主檔'); return; }
  const person = id ? people.find(p => p.id === id) : null;
  memberEditId = person ? person.id : null;
  const form = $('#memberForm'); form.reset();
  $('#memberDialogTitle').textContent = person ? '修改成員' : '新增成員';
  form.fullName.value = person ? person.fullName : ''; form.nickname.value = person ? person.nickname : ''; form.username.value = person ? person.username : '';
  $('#memberSkills').innerHTML = roles.length ? roles.map(role => `<label class="skill-option"><input type="checkbox" name="skill" value="${esc(role)}" ${person && person.skills.includes(role) ? 'checked' : ''}><span>${esc(role)}</span></label>`).join('') : '<div class="field-hint">還沒有任何技能，請先在「技能標籤」新增。</div>';
  updateMemberNameHint();
  loadIamUserOptions();
  $('#memberDialog').showModal();
}
function updateMemberNameHint() {
  const form = $('#memberForm'), name = form.nickname.value.trim() || form.fullName.value.trim();
  $('#memberNameHint').textContent = name ? `畫面上會顯示為「${name}」（有綽號用綽號，沒有就用姓名）。` : '姓名與綽號至少要填一個。';
}
$('#memberForm').fullName.addEventListener('input', updateMemberNameHint);
$('#memberForm').nickname.addEventListener('input', updateMemberNameHint);
// 公司帳號選到 IAM 通訊錄裡的人時，姓名還空著就帶入。
$('#memberForm').username.addEventListener('input', e => {
  const hit = iamUsers.find(u => u.username === e.target.value.trim().toLowerCase()), form = $('#memberForm');
  if (hit && !form.fullName.value.trim()) { form.fullName.value = hit.name; updateMemberNameHint(); }
});

$('#memberForm').addEventListener('submit', async e => {
  if (e.submitter?.value === 'cancel') return;
  e.preventDefault();
  const form = e.currentTarget, fullName = form.fullName.value.trim(), nickname = form.nickname.value.trim(), username = form.username.value.trim().toLowerCase();
  const picked = new Set([...form.querySelectorAll('[name="skill"]:checked')].map(c => c.value)), skills = roles.filter(r => picked.has(r)); // 依技能清單的順序存，才跟伺服器回傳的順序一致
  const name = nickname || fullName;
  if (!name) { toast('姓名與綽號至少要填一個'); return; }
  if (!username) { toast('請填寫公司帳號（工號）'); return; }
  if (people.some(p => p.id !== memberEditId && p.name === name)) { toast(`已有成員使用「${name}」這個名稱，請改用不同的綽號或姓名`); return; }
  if (people.some(p => p.id !== memberEditId && p.username === username)) { toast(`帳號 ${username} 已經登記給其他成員`); return; }
  const old = memberEditId ? people.find(p => p.id === memberEditId) : null;
  if (old) {
    const removed = old.skills.filter(s => !skills.includes(s)), affected = tasks.filter(t => t.owner === old.name && removed.includes(t.role)).length;
    if (affected && !await confirmAction({ title: '確認移除技能', html: `<strong>${esc(old.name)}</strong> 在「${esc(removed.join('、'))}」下負責 <strong>${affected}</strong> 項任務。儲存後，這些任務會改為「未指派」。`, ok: '確認儲存', danger: false })) return;
    Object.assign(old, { fullName, nickname, username, skills, name });
  } else people.push({ id: newId(), name, fullName, nickname, username, skills });
  const ok = await save();
  render();
  if (!ok) return;
  $('#memberDialog').close();
  toast(old ? `${name} 已更新` : `${name} 已加入成員主檔`);
});

/* ---------------- 刪除成員 ---------------- */
async function deleteMember(id) {
  const person = people.find(p => p.id === id); if (!person) return;
  const tasksOwned = memberTaskCount(person.name), projectsOwned = projects.filter(p => p.owner === person.name).length;
  const impact = [tasksOwned ? `${tasksOwned} 項任務` : '', projectsOwned ? `${projectsOwned} 個專案的專案負責人` : ''].filter(Boolean).join('與');
  const html = impact ? `<strong>${esc(person.name)}</strong> 目前負責 ${impact}。刪除後，這些會自動改為「未指派」。` : `確定要從成員主檔刪除 <strong>${esc(person.name)}</strong> 嗎？`;
  if (!await confirmAction({ title: '確認刪除成員', html, ok: '確認刪除' })) return;
  people.splice(people.findIndex(p => p.id === id), 1);
  const ok = await save();
  render();
  if (ok) toast(`${person.name} 已刪除`);
}

/* ---------------- 技能標籤（= 角色） ---------------- */
async function addSkill(name) {
  name = name.trim();
  if (!name) { toast('技能名稱不能空白'); return false; }
  if (roles.includes(name)) { toast('已有相同技能名稱'); return false; }
  roles.push(name);
  const ok = await save();
  render();
  if (ok) toast(`已新增技能「${name}」`);
  return ok;
}

function renameSkill(i) {
  const oldName = roles[i], row = document.querySelector(`[data-rename-skill="${i}"]`).closest('.skill-row');
  row.innerHTML = `<div class="inline-editor"><input value="${esc(oldName)}" aria-label="新名稱" maxlength="40"><button class="btn small primary" type="button">儲存</button><button class="btn small" type="button">取消</button></div>`;
  const input = row.querySelector('input'), [saveBtn, cancelBtn] = row.querySelectorAll('button');
  input.focus(); input.select();
  const commit = async () => {
    const newName = input.value.trim();
    if (!newName) { toast('技能名稱不能空白'); return; }
    if (roles.some((r, n) => n !== i && r === newName)) { toast('已有相同技能名稱'); return; }
    if (newName === oldName) { render(); return; }
    roles[i] = newName;
    tasks.forEach(t => { if (t.role === oldName) t.role = newName; });
    people.forEach(p => { p.skills = p.skills.map(s => s === oldName ? newName : s); });
    pendingRoleRenames.push({ from: oldName, to: newName });
    const ok = await save();
    render();
    if (ok) toast('技能已改名，成員與任務一併更新');
  };
  saveBtn.onclick = commit; cancelBtn.onclick = () => render();
  input.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); commit(); } if (e.key === 'Escape') { e.stopPropagation(); render(); } };
}

async function deleteSkill(i) {
  const role = roles[i], used = tasks.filter(t => t.role === role).length, holders = people.filter(p => p.skills.includes(role)).length;
  if (used) { toast(`「${role}」還有 ${used} 項任務在使用，請先把這些任務改成其他角色或刪除，才能刪除這項技能`); return; }
  const html = holders ? `<strong>${esc(role)}</strong> 目前有 ${holders} 位成員具備。刪除後，這項技能會從他們身上移除。` : `確定要刪除技能 <strong>${esc(role)}</strong> 嗎？`;
  if (!await confirmAction({ title: '確認刪除技能', html, ok: '確認刪除' })) return;
  roles.splice(i, 1);
  const ok = await save();
  render();
  if (ok) toast(`技能「${role}」已刪除`);
}

delegate(document, 'click', '[data-act="add-member"]', () => openMemberDialog(null));
delegate(document, 'click', '[data-edit-member]', (e, b) => openMemberDialog(b.dataset.editMember));
delegate(document, 'click', '[data-delete-member]', (e, b) => deleteMember(b.dataset.deleteMember));
delegate(document, 'click', '[data-rename-skill]', (e, b) => renameSkill(+b.dataset.renameSkill));
delegate(document, 'click', '[data-delete-skill]', (e, b) => deleteSkill(+b.dataset.deleteSkill));
document.addEventListener('submit', e => {
  if (e.target.id !== 'skillAddForm') return;
  e.preventDefault();
  addSkill(e.target.elements.name.value).then(ok => { if (ok) { const input = $('#skillAddForm input'); input && input.focus(); } });
});
