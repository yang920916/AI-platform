/* 資料匯出／匯入（只有主管）。
 * 匯入前一定先預覽：伺服器會真的跑一遍再還原，回報各項筆數，以及哪些人員還沒有對應的公司帳號
 * （沒有帳號的人不會被建立，他們的任務與專案改為未指派）。確認後才會真的取代現有資料。 */
let importDraft=null;

function downloadJson(filename,payload){
  const blob=new Blob([JSON.stringify(payload,null,2)],{type:'application/json'}),url=URL.createObjectURL(blob),a=document.createElement('a');
  a.href=url;a.download=filename;a.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}

async function exportBackup(){
  try{
    downloadJson(`行銷課專案資料_${today()}.json`,await apiGet('/api/admin/export'));
    toast('備份已下載');
  }catch(err){toast(err.message)}
}

function readMapping(){
  const mapping={...importDraft.usernames};
  document.querySelectorAll('#importBody [data-map-name]').forEach(input=>{
    const value=input.value.trim();
    if(value)mapping[input.dataset.mapName]=value;else delete mapping[input.dataset.mapName];
  });
  return mapping;
}

function importSummaryHtml(report){
  const c=report.counts,unmapped=report.unmapped||[];
  const counts=[['專案',c.projects],['行程',c.agenda],['任務',c.tasks],['角色',c.roles],['人員',c.people],['工作配置',c.responsibilities]].map(([label,n])=>`<div class="import-count"><strong>${n}</strong><small>${label}</small></div>`).join('');
  const mapRows=unmapped.map(name=>`<label class="import-map"><span>${esc(name)}</span><input data-map-name="${esc(name)}" list="iamUsers" autocomplete="off" placeholder="公司帳號（工號）" value="${esc(importDraft.usernames[name]||'')}"></label>`).join('');
  return `<div class="import-counts">${counts}</div>`
    +(unmapped.length?`<div class="import-warn"><strong>${unmapped.length} 位人員還沒有對應的公司帳號</strong><p>請填入帳號後按「重新檢查」。不填的話，這些人不會被建立，他們負責的任務與專案會改為「未指派」。</p>${mapRows}</div>`:'<div class="import-ok">所有人員都已對應到公司帳號。</div>')
    +'<p class="import-note">這是預覽，還沒有寫入任何資料。確認匯入後，會取代目前所有專案、任務、人員、角色與工作配置，無法復原；建議先在「資料備份與匯入」按「匯出資料備份」存檔。</p>';
}

async function previewImport(){
  $('#importConfirm').disabled=true;
  $('#importBody').innerHTML='<p class="import-note">正在檢查檔案…</p>';
  try{
    const report=await apiPost('/api/admin/import',{data:importDraft.data,usernames:importDraft.usernames,dryRun:true});
    importDraft.report=report;
    $('#importBody').innerHTML=importSummaryHtml(report);
    $('#importConfirm').disabled=false;
  }catch(err){
    importDraft.report=null;
    $('#importBody').innerHTML=`<div class="import-warn"><strong>檔案無法匯入</strong><p>${esc(err.message)}</p></div>`;
  }
}

async function confirmImport(){
  importDraft.usernames=readMapping();
  const missing=(importDraft.report?.unmapped||[]).filter(name=>!importDraft.usernames[name]);
  const extra=missing.length?`\n\n還有 ${missing.length} 位人員沒有公司帳號（${missing.join('、')}），他們不會被建立。`:'';
  if(!confirm(`確定要匯入嗎？這會取代目前所有資料，無法復原。${extra}`))return;
  $('#importConfirm').disabled=true;
  try{
    const report=await apiPost('/api/admin/import',{data:importDraft.data,usernames:importDraft.usernames,dryRun:false});
    await reloadState();
    $('#importDialog').close();
    render();
    toast(`資料已匯入：${report.counts.projects} 個專案、${report.counts.tasks} 項任務`);
  }catch(err){
    toast(err.message);
    $('#importConfirm').disabled=false;
  }
}

async function chooseBackupFile(e){
  const file=e.target.files[0];
  e.target.value='';
  if(!file)return;
  let data;
  try{data=JSON.parse(await file.text())}catch(_){toast('無法讀取：這不是有效的 JSON 檔');return}
  importDraft={data,usernames:{},report:null};
  loadIamUserOptions();
  $('#importDialog').showModal();
  previewImport();
}
delegate(document,'click','#backupExport',exportBackup);
delegate(document,'click','#backupImport',()=>$('#backupInput').click());
document.addEventListener('change',e=>{if(e.target.id==='backupInput')chooseBackupFile(e)});
$('#importRecheck').onclick=()=>{if(!importDraft)return;importDraft.usernames=readMapping();previewImport()};
$('#importConfirm').onclick=confirmImport;
$('#importClose').onclick=()=>$('#importDialog').close();
