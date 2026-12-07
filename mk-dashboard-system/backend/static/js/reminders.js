/* 後台的「每日提醒」：預覽今天會寄給誰、寄一則測試通知給自己（只有主管）。
 * 提醒本身由伺服器每天自動送出（站內通知），這裡不能手動寄給別人。
 * 提醒的開關、時間這類伺服器設定不顯示給使用者（維運人員看 python -m backend.doctor）；
 * 只有「上一次有人沒收到」時才在這裡提示，並列出是誰、為什麼，不讓失敗悄悄發生。 */
const REMINDER_LABELS={overdue:'已逾期',today:'今天到期',blocked:'卡關',soon:'3 天內到期'};
function reminderCountsText(counts){return Object.entries(counts).map(([k,n])=>`${REMINDER_LABELS[k]||k} ${n}`).join('・')}

function reminderStatusHtml(s){
  const last=s.last;
  if(!last||!(last.failed>0||last.status==='failed'||last.status==='partial'))return ''; // 一切正常（或還沒執行過、已暫停）就什麼都不顯示
  const failures=(last.failures||[]).map(f=>`<li>${esc(f.name)}（${esc(f.username)}）：${esc(f.error)}</li>`).join('');
  return `<div class="admin-row warn"><div class="admin-row-main"><strong>${esc(last.date.replaceAll('-','/'))} 的提醒有 ${last.failed} 位沒有送出</strong><small>共 ${last.recipients} 位收件人，已送出 ${last.sent} 位。系統會在補送期限內自動重試。</small>${failures?`<ul class="reminder-failures">${failures}</ul>`:''}</div></div>`;
}

async function loadReminderStatus(){
  const box=$('#reminderStatus');
  $('#reminderPreview').innerHTML='';
  try{box.innerHTML=reminderStatusHtml(await apiGet('/api/admin/reminders'))}
  catch(_){box.innerHTML=''} // 讀不到狀態不影響預覽與測試，不顯示技術性的錯誤
  box.hidden=!box.innerHTML;
}

function reminderPreviewHtml(result){
  if(!result.recipients.length)return `<div class="empty-inline">${result.date.replaceAll('-','/')} 沒有需要提醒的任務，不會有人收到通知。</div>`;
  const rows=result.recipients.map(r=>`<details class="reminder-recipient"><summary><strong>${esc(r.name)}</strong>（${esc(r.username)}）｜${r.count} 項｜${esc(reminderCountsText(r.counts))}</summary><div class="reminder-title">${esc(r.title)}</div><pre>${esc(r.message)}</pre></details>`).join('');
  return `<p class="import-note">${result.date.replaceAll('-','/')} 如果現在就是提醒時間，會寄給下面 ${result.recipients.length} 位。這是預覽，不會寄出。</p>${rows}`;
}

async function previewReminders(){
  $('#reminderPreview').innerHTML='<p class="import-note">正在整理…</p>';
  try{$('#reminderPreview').innerHTML=reminderPreviewHtml(await apiPost('/api/admin/reminders/preview'))}
  catch(err){$('#reminderPreview').innerHTML='';toast(err.message)}
}
async function testReminder(){
  try{
    const result=await apiPost('/api/admin/reminders/test');
    toast(result.hadItems?'測試通知已送出（內容是你今天實際會收到的提醒），請到工具間通知中心查看':'測試通知已送出，請到工具間通知中心查看');
  }catch(err){toast(err.message)}
}
delegate(document,'click','#reminderPreviewBtn',previewReminders);
delegate(document,'click','#reminderTestBtn',testReminder);
