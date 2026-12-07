/* 人力／職掌參考：每個人的工作品項與比例（圓餅圖）、交接新增職責、配置提醒。全員可看，只有主管能編輯。 */
function responsibilityTotal(profile){return profile.work.reduce((sum,item)=>sum+(Number(item[1])||0),0)}
function mixPersonColor(hex,amount){const clean=String(hex||'#3157ed').replace('#',''),value=parseInt(clean.length===3?clean.split('').map(c=>c+c).join(''):clean,16),r=value>>16,g=value>>8&255,b=value&255,mix=c=>Math.round(c+(255-c)*amount);return `#${[mix(r),mix(g),mix(b)].map(c=>c.toString(16).padStart(2,'0')).join('')}`}
const responsibilityPastels=['#79c1c5','#8bd68f','#ffc48b','#ff9a9a','#f4cf73','#b9ace8','#8cc2e8','#f0a8ca','#a8d9c2','#f5b58d','#a9c9a9','#c8b9e8'];
function responsibilityPalette(profile){return profile.work.map((_,i)=>responsibilityPastels[i%responsibilityPastels.length])}
function responsibilityPie(profile){const total=responsibilityTotal(profile),denominator=Math.max(100,total||100),colors=responsibilityPalette(profile);let cursor=0;const segments=profile.work.map((item,i)=>{const value=Number(item[1])||0,share=value/denominator*100,segment={value,share,start:cursor,color:colors[i]};cursor+=share;return segment});if(cursor<100)segments.push({value:Math.max(0,100-total),share:100-cursor,start:cursor,color:'#e4e8ef',remainder:true});return{total,colors,segments}}
function responsibilityBrandTags(profile){const brands=profile.brands||[],dual=brands.includes('示範')&&brands.includes('範例');if(!brands.length)return'';return `<div class="brand-tags">${dual?'<span class="brand-tag dual">示範＋範例（雙事業體）</span>':brands.map(b=>`<span class="brand-tag">${esc(b)}</span>`).join('')}</div>`}
function responsibilityChart(profile){const pie=responsibilityPie(profile),rings=pie.segments.map(segment=>{const draw=Math.max(0,segment.share-.55);return `<circle cx="60" cy="60" r="43" fill="none" stroke="${segment.color}" stroke-width="25" pathLength="100" stroke-dasharray="${draw} ${100-draw}" stroke-dashoffset="${-segment.start}" transform="rotate(-90 60 60)"/>`}).join(''),labels=pie.segments.filter(segment=>!segment.remainder&&segment.value>0).map((segment,i)=>{const angle=(segment.start+segment.share/2)/100*Math.PI*2-Math.PI/2,radius=i%2?44:42,x=60+Math.cos(angle)*radius,y=60+Math.sin(angle)*radius;return `<text class="pie-label" x="${x.toFixed(1)}" y="${y.toFixed(1)}" text-anchor="middle" dominant-baseline="middle">${segment.value}%</text>`}).join('');return `<div class="work-chart" aria-label="${esc(profile.name)}工作比例圓餅圖"><div class="work-pie"><svg viewBox="0 0 120 120" role="img" aria-label="${esc(profile.name)}各工作品項比例">${rings}<circle cx="60" cy="60" r="29" fill="#fff"/>${labels}</svg></div><div class="work-legend">${profile.work.map((w,i)=>`<div class="work-legend-row"><i style="background:${pie.colors[i]}"></i><span title="${esc(w[0])}">${esc(w[0])}</span><b>${Number(w[1])||0}%</b></div>`).join('')}</div></div>`}
function emptyProfilesHTML(){return '<div class="empty-inline">尚未建立人員工作配置。'+(isAdmin()?'請按右上角「＋ 新增人員配置」。':'')+'</div>'}
/* 工作配置頁（團隊 › 工作配置）：每個人的工作品項與比例、交接新增職責、配置提醒。 */
function allocationHtml(){
  responsibilityProfiles.forEach(p=>p.load=responsibilityTotal(p));
  const total=responsibilityProfiles.reduce((sum,p)=>sum+p.load,0),full=responsibilityProfiles.filter(p=>p.load===100).length,added=responsibilityProfiles.reduce((sum,p)=>sum+p.added.length,0),average=responsibilityProfiles.length?Math.round(total/responsibilityProfiles.length):0;
  const summary=`<div class="mstats"><div class="mstat"><span>部門成員</span><b>${responsibilityProfiles.length}</b><small>已建立工作配置</small></div><div class="mstat"><span>平均現行配置</span><b>${average}%</b><small>總配置 ${total}% ÷ ${responsibilityProfiles.length} 人</small></div><div class="mstat ${responsibilityProfiles.length-full?'tone-warn':''}"><span>配置正好 100%</span><b>${full} 人</b><small>其餘人員需確認比例</small></div><div class="mstat"><span>交接新增職責</span><b>${added} 項</b><small>尚未計入現行工作比例</small></div></div>`;
  const cards=responsibilityProfiles.map((p,i)=>{const load=p.load,balance=load===100?'配置合計正好 100%。':load<100?`目前尚餘 ${100-load}% 可配置。`:`目前超出 ${load-100}%，請重新分配。`;return `<article class="acard" style="--person-color:${esc(p.color)}"><div class="person-head"><div class="person-id"><div class="person-badge">${esc(p.name.slice(0,1))}</div><div><h3>${esc(p.name)}</h3><div class="person-role">${esc(p.role)}</div>${responsibilityBrandTags(p)}</div></div><div class="load-actions"><div class="load-number ${load===100?'':'off'}">${load}%<small>現行配置</small></div>${isAdmin()?`<button class="btn small" type="button" data-edit-responsibility="${i}">編輯</button>`:''}</div></div><div class="capacity-bar"><i style="width:${Math.min(load,100)}%"></i></div><div class="person-section-title">現行工作</div><div class="work-list">${p.work.map(w=>`<div class="work-item"><span>${esc(w[0])}</span><b>${Number(w[1])||0}%</b></div>`).join('')}</div>${responsibilityChart(p)}${p.added.length?`<div class="person-section-title">交接新增職責</div><div class="new-list">${p.added.map(a=>`<span class="new-chip pending">＋ ${esc(a)}</span>`).join('')}</div>`:''}<div class="source-note">共 ${p.work.length} 項工作。${esc(balance)}</div></article>`}).join('')||emptyProfilesHTML();
  const imbalanced=responsibilityProfiles.filter(p=>p.load!==100),dual=responsibilityProfiles.filter(p=>(p.brands||[]).includes('示範')&&(p.brands||[]).includes('範例'));
  const risks=[imbalanced.length?{c:'high',t:`${imbalanced.length} 位成員配置不是 100%`,d:imbalanced.map(p=>`${p.name} ${p.load}%`).join('、')}:{c:'open',t:'全員配置合計皆為 100%',d:'修改品項或比例後，圓餅圖與配置提醒會即時更新。'},dual.length?{c:'',t:`${dual.length} 位成員跨示範與範例雙事業體`,d:`${dual.map(p=>p.name).join('、')} 已標註為雙事業體。`}:null].filter(Boolean);
  const risk=responsibilityProfiles.length?`<aside class="risk-board"><h3>主管待確認</h3><p>依簡報中的比例與交接新增職責整理。新增工作尚未計入目前配置比例。</p><div class="risk-list">${risks.map(r=>`<div class="risk-item ${r.c}"><strong>${esc(r.t)}</strong><span>${esc(r.d)}</span></div>`).join('')}</div></aside>`:'';
  return `${summary}<div class="alloc-layout"><div class="alloc-grid">${cards}</div>${risk}</div><p class="source-note">工作比例代表各項工作占個人每日工作時間的估計，不等同忙碌程度。右側新增職責需要在承接前重新分配原有工作。</p>`;
}
delegate(document,'click','[data-edit-responsibility]',(e,b)=>openResponsibilityEditor(+b.dataset.editResponsibility));
delegate(document,'click','[data-act="add-profile"]',()=>openResponsibilityEditor(-1));
let editingResponsibility=-1;
function responsibilityRow(item=['',0]){return `<div class="allocation-row"><label>工作品項<input name="workName" required value="${esc(item[0])}" placeholder="輸入工作內容"></label><label>比例（%）<input name="workPercent" type="number" min="0" max="100" step="1" required value="${Number(item[1])||0}"></label><button class="remove-allocation" type="button" aria-label="刪除品項">×</button></div>`}
function renderResponsibilityPreview(){const values=[...$('#responsibilityItems').querySelectorAll('[name="workPercent"]')].map(input=>Number(input.value)||0),total=values.reduce((sum,value)=>sum+value,0),preview=$('#responsibilityPreview');preview.textContent=total===100?`配置合計 ${total}%｜比例正確，儲存後圓餅圖會同步更新。`:total<100?`配置合計 ${total}%｜尚餘 ${100-total}% 可分配。`:`配置合計 ${total}%｜超出 ${total-100}%，請調整後再儲存。`;preview.classList.toggle('warn',total!==100)}
function openResponsibilityEditor(index){
  const creating=index<0,profile=creating?{name:'',role:'',color:'#3157ed',work:[['',0]],added:[],note:'',brands:[]}:responsibilityProfiles[index];
  if(!profile)return;
  editingResponsibility=index;
  $('#responsibilityDialogTitle').textContent=creating?'新增人員工作配置':`編輯 ${profile.name} 的工作配置`;
  $('#responsibilityIdentity').hidden=!creating;
  $('#profileName').value=profile.name;$('#profileRole').value=profile.role;$('#profileColor').value=profile.color;
  $('#responsibilityBrandChecks').innerHTML=['示範','範例'].map(brand=>`<label class="brand-check"><input type="checkbox" name="brand" value="${brand}" ${(profile.brands||[]).includes(brand)?'checked':''}>${brand}</label>`).join('');
  $('#responsibilityItems').innerHTML=profile.work.map(responsibilityRow).join('');
  renderResponsibilityPreview();
  $('#responsibilityDialog').showModal();
}
$('#addResponsibilityItem').onclick=()=>{$('#responsibilityItems').insertAdjacentHTML('beforeend',responsibilityRow());renderResponsibilityPreview();$('#responsibilityItems').lastElementChild.querySelector('input').focus()};
$('#responsibilityItems').addEventListener('input',renderResponsibilityPreview);
$('#responsibilityItems').addEventListener('click',event=>{const button=event.target.closest('.remove-allocation');if(!button)return;if($('#responsibilityItems').children.length===1){toast('至少保留一個工作品項');return}button.closest('.allocation-row').remove();renderResponsibilityPreview()});
$('#responsibilityForm').addEventListener('submit',async event=>{
  if(event.submitter?.value==='cancel')return;
  event.preventDefault();
  const creating=editingResponsibility<0,rows=[...$('#responsibilityItems').querySelectorAll('.allocation-row')],work=rows.map(row=>[row.querySelector('[name="workName"]').value.trim(),Number(row.querySelector('[name="workPercent"]').value)]);
  if(work.some(item=>!item[0])){toast('工作品項名稱不能空白');return}
  if(work.some(item=>!Number.isFinite(item[1])||item[1]<0||item[1]>100)){toast('每個品項比例需介於 0% 到 100%');return}
  let profile;
  if(creating){
    const name=$('#profileName').value.trim();
    if(!name){toast('請填寫姓名');return}
    if(responsibilityProfiles.some(p=>p.name===name)){toast('已有這位人員的工作配置');return}
    profile={name,role:$('#profileRole').value.trim(),color:$('#profileColor').value,work:[],added:[],note:'',brands:[]};
    responsibilityProfiles.push(profile);
  }else profile=responsibilityProfiles[editingResponsibility];
  profile.work=work;profile.load=responsibilityTotal(profile);
  profile.brands=[...$('#responsibilityBrandChecks').querySelectorAll('[name="brand"]:checked')].map(input=>input.value);
  const name=profile.name;
  if(!await save()){render();return}
  $('#responsibilityDialog').close();render();
  toast(creating?`${name} 的工作配置已建立`:`${name} 的工作配置已更新`);
});
