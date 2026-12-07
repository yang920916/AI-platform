/* 資料層：畫面上的資料都放在這裡的全域變數，形狀沿用原型（用名稱互相參照）。
 * 資料的主人是伺服器：開啟時整份載入；畫面程式照舊直接修改這些陣列後呼叫 save()，
 * save() 比對「上次伺服器給的版本」找出差異，送出一批變更，伺服器逐筆檢查權限並回傳最新的完整資料。
 *
 * 多人同步：每筆專案、任務、人力配置都有版本號。送出變更時附上載入時的版本號（baseVersion），
 * 別人在這之間改過或刪除，伺服器會整批拒絕並回報衝突，由使用者決定「放棄自己的修改」或「用自己的版本覆蓋」
 * （見 conflict.js）。任何一筆被拒絕，整批都不會儲存，畫面會重新載入伺服器上的內容並顯示原因。 */
let tasks=[],projects=[],roles=[],people=[],members=[],responsibilityProfiles=[];
let me={username:'',displayName:'',isAdmin:false,memberName:null};
let revision=0;
let synced=null;
let pendingRoleRenames=[];

const PROJECT_FIELDS=['name','type','company','priority','owner','deliveryDate','startDate','endDate','location','description','agenda'];
const TASK_FIELDS=['project','title','role','owner','status','progress','due','focus'];
const PEOPLE_FIELDS=['fullName','nickname','username','skills']; // 成員主檔；members 是由它展開的「成員 × 技能」唯讀清單，不送回伺服器
const PROFILE_FIELDS=['name','role','color','work','added','note','brands'];

const pick=(obj,fields)=>Object.fromEntries(fields.map(f=>[f,obj[f]]));
const fingerprint=(obj,fields)=>JSON.stringify(pick(obj,fields));

/* 每筆資料記下「載入時的內容」與「載入時的版本號」。 */
function snapshot(){
  const index=(list,fields,keyOf=o=>o.id)=>new Map(list.map(o=>[keyOf(o),{fp:fingerprint(o,fields),version:o.version}]));
  return {
    roles:[...roles],
    people:index(people,PEOPLE_FIELDS),
    projects:index(projects,PROJECT_FIELDS),
    tasks:index(tasks,TASK_FIELDS),
    profiles:index(responsibilityProfiles,PROFILE_FIELDS,p=>p.name)
  };
}

function applyServerState(state){
  me=state.me;revision=state.revision;
  $('#syncBanner').hidden=true; // 剛載入的就是最新資料，「有人更新了資料」的提示不再成立
  roles=state.roles;people=state.people;members=state.members;projects=state.projects;tasks=state.tasks;responsibilityProfiles=state.responsibilities;
  pendingRoleRenames=[];
  synced=snapshot();
}

const withVersion=(op,old)=>{if(old&&old.version!==undefined)op.baseVersion=old.version;return op};

function diffEntities(entity,list,fields,before,ops){
  const seen=new Set();
  list.forEach(item=>{
    seen.add(item.id);
    const old=before.get(item.id);
    if(!old||old.fp!==fingerprint(item,fields))ops.push(withVersion({entity,op:'upsert',id:item.id,data:pick(item,fields)},old));
  });
  [...before.entries()].filter(([id])=>!seen.has(id)).forEach(([id,old])=>ops.push(withVersion({entity,op:'delete',id},old)));
}

function buildOps(){
  const ops=[];
  let known=[...synced.roles];
  pendingRoleRenames.forEach(({from,to})=>{ops.push({entity:'role',op:'rename',from,to});known=known.map(r=>r===from?to:r)});
  roles.filter(r=>!known.includes(r)).forEach(name=>ops.push({entity:'role',op:'create',name}));
  known.filter(r=>!roles.includes(r)).forEach(name=>ops.push({entity:'role',op:'delete',name}));
  diffEntities('member',people,PEOPLE_FIELDS,synced.people,ops);
  diffEntities('project',projects,PROJECT_FIELDS,synced.projects,ops);
  diffEntities('task',tasks,TASK_FIELDS,synced.tasks,ops);
  responsibilityProfiles.forEach(p=>{
    const old=synced.profiles.get(p.name);
    if(!old||old.fp!==fingerprint(p,PROFILE_FIELDS))ops.push(withVersion({entity:'responsibility',op:'upsert',data:pick(p,PROFILE_FIELDS)},old));
  });
  [...synced.profiles.entries()].filter(([name])=>!responsibilityProfiles.some(p=>p.name===name)).forEach(([name,old])=>ops.push(withVersion({entity:'responsibility',op:'delete',name},old)));
  return ops;
}

/* 一次只送一批，依序處理；回傳 true 代表已儲存（或沒有變動），false 代表沒有儲存（被拒絕，或使用者選了放棄；畫面已還原成伺服器上的內容）。 */
let saveQueue=Promise.resolve();
function save(){
  const run=saveQueue.then(commitChanges);
  saveQueue=run.catch(()=>{});
  return run;
}

async function reloadAfterFailure(){
  try{applyServerState(await apiGet('/api/state'))}catch(_){}
}

async function commitChanges(){
  const ops=buildOps();
  if(!ops.length)return true;
  document.body.classList.add('saving');
  try{
    applyServerState(await apiPost('/api/changes',{ops}));
    return true;
  }catch(err){
    document.body.classList.remove('saving');
    if(err.status===409&&err.data&&Array.isArray(err.data.conflicts)){
      // 別人在這之間改過（或刪掉）：由使用者決定，不會悄悄蓋掉別人的修改。
      if(await askConflictResolution(err.data.conflicts,ops)==='overwrite'){
        document.body.classList.add('saving');
        try{
          applyServerState(await apiPost('/api/changes',{ops,force:true}));
          toast('已用你的版本覆蓋');
          return true;
        }catch(err2){
          toast(err2.message||'儲存失敗');
        }
      }else toast('已放棄你的修改，畫面已更新為最新內容');
      await reloadAfterFailure();
      return false;
    }
    toast(err.message||'儲存失敗');
    await reloadAfterFailure();
    return false;
  }finally{
    document.body.classList.remove('saving');
  }
}

async function reloadState(){
  applyServerState(await apiGet('/api/state'));
}
