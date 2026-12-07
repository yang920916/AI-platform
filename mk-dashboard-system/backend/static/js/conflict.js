/* 衝突提示：儲存時發現別人已經改過（或刪掉）同一筆資料。
 * 列出是哪些資料、誰在什麼時候改了什麼、你自己改了什麼，讓使用者決定：
 *   「放棄我的修改，載入最新內容」或「用我的版本覆蓋」。必須二選一（Esc 不會關閉）。 */
const ENTITY_LABELS={role:'角色',member:'成員',project:'專案',task:'任務',responsibility:'人力配置',system:'系統'};
const FIELD_LABELS={
  project:{name:'名稱',type:'類型',company:'公司',priority:'優先等級',owner:'專案負責人',deliveryDate:'交付日期',startDate:'開始日期',endDate:'結束日期',location:'地點',description:'說明',agenda:'行程'},
  task:{project:'所屬專案',title:'任務名稱',role:'角色',owner:'負責人',status:'狀態',progress:'進度',due:'截止日',focus:'目前重點',stars:'星星'},
  member:{fullName:'姓名',nickname:'綽號',username:'公司帳號',skills:'技能',name:'姓名',role:'角色'},
  role:{name:'角色名稱',holders:'擁有此技能的人數'},
  responsibility:{role:'職務',color:'代表色',work:'工作品項',added:'交接新增職責',note:'備註',brands:'事業體'},
  system:{projects:'專案',agenda:'行程',tasks:'任務',roles:'角色',members:'成員',responsibilities:'人力配置',unmapped:'未建立的人員'}
};
const ACTION_LABELS={create:'新增',update:'修改',delete:'刪除',import:'匯入'};
const fieldLabel=(entity,field)=>(FIELD_LABELS[entity]||{})[field]||field;
const fieldLabels=(entity,fields)=>fields.map(f=>fieldLabel(entity,f)).join('、');

/* 這個人自己改了哪些欄位：把送出的內容跟「載入時的內容」比對。 */
function describeMyChange(op){
  if(op.op==='delete')return '你要刪除這筆資料';
  const before=op.entity==='task'?synced.tasks.get(op.id):op.entity==='project'?synced.projects.get(op.id):op.entity==='responsibility'?synced.profiles.get(op.data.name):null;
  if(!before)return '你的修改';
  const old=JSON.parse(before.fp),fields=Object.keys(op.data).filter(f=>JSON.stringify(old[f])!==JSON.stringify(op.data[f]));
  return fields.length?`你改了：${fieldLabels(op.entity,fields)}`:'你的修改';
}

function conflictHtml(c,ops){
  const mine=ops.find(op=>op.entity===c.entity&&(op.id===c.id||(op.entity==='responsibility'&&(op.data?.name||op.name)===c.id)));
  const recent=(c.recent||[]).slice(0,3).map(r=>`<li>${esc(r.by||'某人')}｜${esc(formatStamp(r.at))}｜${r.action==='delete'?'刪除了這筆資料':(ACTION_LABELS[r.action]||r.action)+(r.fields&&r.fields.length?'：'+esc(fieldLabels(c.entity,r.fields)):'')}</li>`).join('');
  return `<div class="conflict-item"><div class="conflict-title"><strong>${esc(ENTITY_LABELS[c.entity]||c.entity)}「${esc(c.label)}」</strong><span class="conflict-kind ${esc(c.kind)}">${c.kind==='deleted'?'已被刪除':'已被修改'}</span></div>${recent?`<ul class="conflict-recent">${recent}</ul>`:''}${mine?`<div class="conflict-mine">${esc(describeMyChange(mine))}</div>`:''}</div>`;
}

$('#conflictDialog').addEventListener('cancel',e=>e.preventDefault());

function askConflictResolution(conflicts,ops){
  return new Promise(resolve=>{
    $('#conflictList').innerHTML=conflicts.map(c=>conflictHtml(c,ops)).join('');
    const dialog=$('#conflictDialog'),finish=choice=>{dialog.close();resolve(choice)};
    $('#conflictReload').onclick=()=>finish('reload');
    $('#conflictOverwrite').onclick=()=>finish('overwrite');
    dialog.showModal();
  });
}
