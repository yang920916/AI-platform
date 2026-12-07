/* 操作紀錄（只有主管）：誰、何時、對什麼資料、做了什麼、改了哪些欄位（含修改前後）。
 * 紀錄只能新增，不能修改或刪除（資料庫層就不允許）；保留一年。 */
const auditState={entity:'',project:'',q:'',next:null,loading:false};

function formatAuditValue(entity,field,value){
  if(value===null||value===undefined||value===''||(Array.isArray(value)&&!value.length))return '（空白）';
  if(entity==='system')return Array.isArray(value)?value.join('、'):String(value); // 匯入摘要：各項筆數（欄位名稱與專案的行程等同名，不能套用下面的格式）
  if(entity==='task'&&field==='status')return labels[value]||value;
  if(field==='progress')return value+'%';
  if(['due','deliveryDate','startDate','endDate'].includes(field))return String(value).replaceAll('-','/');
  if(field==='agenda'&&Array.isArray(value))return value.map(a=>`${String(a.date).replaceAll('-','/')} ${a.time||''} ${a.title}${a.note?'（'+a.note+'）':''}`.replace(/\s+/g,' ')).join('\n');
  if(field==='work'&&Array.isArray(value))return value.map(w=>`${w[0]} ${w[1]}%`).join('\n');
  if(field==='stars')return '★ '+value;
  if(Array.isArray(value))return value.join('、');
  return String(value);
}

const shorten=(text,max=36)=>text.length>max?text.slice(0,max)+'…':text;

function auditEntryHtml(e){
  const rows=(e.changes||[]).map(c=>`<tr><th>${esc(fieldLabel(e.entity,c.field))}</th><td>${e.action==='create'?'':esc(formatAuditValue(e.entity,c.field,c.before))}</td><td>${e.action==='delete'?'':esc(formatAuditValue(e.entity,c.field,c.after))}</td></tr>`).join('');
  const preview=e.action==='update'?(e.changes||[]).slice(0,2).map(c=>`${esc(fieldLabel(e.entity,c.field))}：${esc(shorten(formatAuditValue(e.entity,c.field,c.before).split('\n')[0]))} → ${esc(shorten(formatAuditValue(e.entity,c.field,c.after).split('\n')[0]))}`).join('；'):`${(e.changes||[]).length} 個欄位`;
  const target=e.entity==='system'?esc(e.label):`${esc(ENTITY_LABELS[e.entity]||e.entity)}「${esc(e.label)}」`;
  return `<article class="audit-entry"><header><time>${esc(formatStamp(e.at))}</time><strong>${esc(e.by)}</strong><span class="audit-action is-${esc(e.action)}">${esc(ACTION_LABELS[e.action]||e.action)}</span><span class="audit-target">${target}</span>${e.project&&e.entity!=='project'?`<span class="audit-project">${esc(e.project)}</span>`:''}</header>${rows?`<details><summary>${preview}</summary><table class="audit-diff"><thead><tr><th>欄位</th><th>修改前</th><th>修改後</th></tr></thead><tbody>${rows}</tbody></table></details>`:''}</article>`;
}

async function loadAudit(append){
  if(auditState.loading)return;
  auditState.loading=true;
  const params=new URLSearchParams({limit:'50'});
  if(append&&auditState.next)params.set('before',auditState.next);
  ['entity','project','q'].forEach(k=>{if(auditState[k])params.set(k,auditState[k])});
  try{
    const data=await apiGet('/api/admin/audit?'+params);
    if(!$('#auditList'))return; // 已經離開這一頁
    const html=data.entries.map(auditEntryHtml).join('');
    $('#auditList').innerHTML=(append?$('#auditList').innerHTML:'')+html;
    if(!append&&!data.entries.length)$('#auditList').innerHTML=emptyState('沒有符合條件的紀錄','換個條件再找找看。');
    auditState.next=data.next;
    $('#auditMore').hidden=!data.next;
  }catch(err){toast(err.message)}
  finally{auditState.loading=false}
}

registerView('admin/audit',{
  title:'操作紀錄',admin:true,
  render(root){
    root.innerHTML=pageHeader('操作紀錄','誰、何時、改了什麼（含修改前後內容）。紀錄不能修改或刪除，保留一年。')
      +`<div class="card toolbar-card"><div class="toolbar"><label class="search-box">${icon('search')}<input id="auditSearch" type="search" placeholder="搜尋名稱、專案或操作者…" aria-label="搜尋操作紀錄" value="${esc(auditState.q)}"></label>
        <select id="auditEntity" aria-label="資料類型">${options([['','所有類型'],['project','專案'],['task','任務'],['member','人員'],['role','角色'],['responsibility','人力配置'],['system','匯入']],auditState.entity,null)}</select>
        <select id="auditProject" aria-label="專案">${options([['','所有專案'],...projects.map(p=>[p.name,p.name])],auditState.project,null)}</select></div></div>
      <div id="auditList" class="audit-list"></div><div class="audit-more"><button class="btn" id="auditMore" type="button" hidden>載入更多</button></div>`;
    loadAudit(false);
  },
});
document.addEventListener('click',e=>{if(e.target.id==='auditMore')loadAudit(true)});
document.addEventListener('change',e=>{
  if(e.target.id==='auditEntity'){auditState.entity=e.target.value;loadAudit(false)}
  if(e.target.id==='auditProject'){auditState.project=e.target.value;loadAudit(false)}
});
let auditSearchTimer=null;
document.addEventListener('input',e=>{if(e.target.id!=='auditSearch')return;clearTimeout(auditSearchTimer);auditSearchTimer=setTimeout(()=>{auditState.q=e.target.value.trim();loadAudit(false)},300)});
