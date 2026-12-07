// 付費 AI 工具申請分頁：五步申請、我的申請／案件管理、案件明細（補件對話、審核、處理狀態）。
// 共用 app.js 的 $、esc、attr、api、toast、show、views、profile、role 與明細對話框；選項與規則來自 /api/ai/options。
const AI_STEPS=[
  {title:'申請人基本資料',hint:'用於案件聯繫及結果通知。',body:aiBasics},
  {title:'方案與使用期間',hint:'先填使用期間，系統會顯示可申請的方案與帳號安排方式。',body:aiPlan,sync:aiSyncPlan},
  {title:'使用用途與付費原因',hint:'可複選用途與付費原因；VM 初步評估由系統產生，供管理部參考。',body:aiPurpose,sync:aiSyncPurpose},
  {title:'資料與資訊安全',hint:'協助管理部判斷資料使用情境。',body:aiSecurity},
  {title:'確認並送出',hint:'請確認以下資料正確，送出後顯示「需求已送至管理部審核中」。',body:aiSummary}
];
// 長期方案的官網美元參考價（2026/10/27 查詢）；價格調整時先更新這裡
const AI_PRICING=[
  ['ChatGPT Business','標準席位：每人每月 US$25（月繳）／US$20（年繳）；進階席位：每人每月 US$125（月繳）／US$100（年繳）。至少 2 席。'],
  ['Claude Pro','每月 US$20；年繳 US$200／年'],
  ['Google AI Pro','每月 US$19.99'],
  ['ChatGPT Pro','Pro 100：每月 US$100；Pro 200：每月 US$200；Pro 500：每月 US$500'],
  ['Claude Max','Max 5x：每月 US$100'],
  ['Claude Ultra','每月 US$200（原 Max 20x，2026/10/30 改名，價格不變）']
];
const AI_PRICE_LINKS=[['ChatGPT Business 官網','https://openai.com/business/pricing/'],['ChatGPT Pro 官網','https://help.openai.com/en/articles/9793128-about-chatgpt-pro-tiers'],['Claude 官網','https://claude.com/pricing'],['Google One 官網','https://one.google.com/about/plans?hl=zh_TW']];
const AI_FIELDS=['department','email','extension','requested_plan','plan_tier','other_plan','plan_url','start_date','end_date','usage_frequency','expected_users','purposes','other_purpose','usage_description','current_usage','paid_reasons','paid_reason_other','expected_benefit','requires_installation','data_types','upload_internal_files','security_agreement'];
const AI_LIST_FIELDS=['purposes','data_types','paid_reasons'];
const AI_APPROVE=['full_approve','partial_approve','trial_approve','approve'];
const AI_FILE_TYPES='.pdf,.docx,.xlsx,.pptx,.png,.jpg,.jpeg,.txt';
let aiOptions=null, aiStep=0, aiDraft={}, aiEditing=null, aiDetail=null, aiPage='info', aiFile=null, aiPeople=null, aiLastChanges=[], aiLogOpen=false;

function aiLabel(list,code){return (aiOptions[list].find(x=>x[0]===code)||[])[1]||code||'—'}
function aiOptionTags(list,selected=''){return aiOptions[list].map(([v,l])=>`<option value="${attr(v)}" ${v===selected?'selected':''}>${esc(l)}</option>`).join('')}
function aiStatusTag(status){return `<span class="ai-status ai-${attr(status)}">${esc(aiLabel('statuses',status))}</span>`}
async function aiLoadOptions(){if(!aiOptions)aiOptions=await api('/api/ai/options');return aiOptions}
function aiKindOf(start,end){if(!start||!end)return null;const begin=new Date(`${start}T12:00:00`),finish=new Date(`${end}T12:00:00`);if(finish<begin)return null;const limit=new Date(begin.getFullYear(),begin.getMonth()+6,1);limit.setDate(Math.min(begin.getDate(),new Date(limit.getFullYear(),limit.getMonth()+1,0).getDate()));limit.setHours(12);return finish<=limit?'short':'long'}
function aiReasons(x){const list=(x.paid_reasons||[]).map(code=>aiLabel('paid_reasons',code));if(x.paid_reason_other)list.push(x.paid_reason_other);return list.join('、')}
function aiFlags(x){return (x.attention||[]).map(code=>`<span class="ai-flag ai-flag-${attr(code)}">${esc(aiLabel('attention',code))}${code==='needs_data'&&x.needs?.length?`：${esc(x.needs.join('、'))}`:''}</span>`).join('')}
function aiDecision(x){return x.decision?aiLabel('review_result_labels',x.decision):'尚未審核'}
function aiSeatsText(x){return x.approved_seats==null?'未核定':`${x.approved_seats} 席`}
function aiNeedsVm(purposes,install){return install!=='web'||aiOptions.purposes.some(([v,,vm])=>vm&&purposes.includes(v))}

// ── 我的申請／案件管理 ─────────────────────────────────────────────
async function aiShowList(){
  show('ai');views.ai.className='dashboard-view';views.ai.innerHTML='<div class="loading">正在整理申請…</div>';
  try{
    await aiLoadOptions();const admin=role==='admin';
    views.ai.innerHTML=`<section class="dash-shell"><div class="dash-heading"><div><p class="kicker-red">${admin?'AI TOOL APPLICATIONS':'MY AI TOOL APPLICATIONS'}</p><h1>${admin?'付費 AI 工具申請管理':'我的付費 AI 工具申請'}</h1><p>${admin?'檢視待辦案件、篩選申請並追蹤處理狀態。':'提出付費 AI 工具使用需求並追蹤申請進度。'}</p></div><div class="dash-buttons">${admin?'<a class="ghost" id="aiExport" href="/api/ai/export.csv">匯出目前結果 CSV</a>':''}<button class="primary" id="aiNew">＋ 新增申請</button></div></div><div class="stat-row${admin?' seven':' four'}" id="aiStats"></div><section class="request-table-card">${admin?aiFilters():''}<div class="table-scroll"><table><thead><tr>${admin?'<th>編號／申請方案</th><th>申請人／部門</th><th>申請類型</th><th>使用期間</th><th title="申請人數／核定席位／已指派人數">申請／核定／指派</th><th>下次評估</th><th>狀態／審核結果</th><th>申請日期</th>':'<th>編號／申請方案</th><th>申請類型</th><th>使用期間</th><th>VM 評估</th><th>狀態</th><th>申請日期</th>'}</tr></thead><tbody id="aiRows"></tbody></table></div><div id="aiEmpty" class="empty" hidden></div></section></section>`;
    $('#aiNew').onclick=()=>aiStartForm();
    $('#aiRows').onclick=e=>{const row=e.target.closest('tr');if(row)aiOpenDetail(row.dataset.id)};
    if(admin){let timer;$('#aiQ').oninput=()=>{clearTimeout(timer);timer=setTimeout(aiRefresh,250)};$$('.ai-filters select,.ai-filters input[type="date"]').forEach(el=>el.onchange=aiRefresh);$('#aiClearFilters').onclick=()=>{$$('.ai-filters input,.ai-filters select').forEach(el=>el.value='');aiRefresh()}}
    await aiRefresh();
  }catch(err){views.ai.innerHTML=`<div class="empty">${esc(err.message)}</div>`}
}
function aiFilters(){const select=(id,label,options)=>`<label><span>${label}</span><select id="${id}"><option value="">全部</option>${options}</select></label>`;return `<div class="ai-filters"><label class="ai-search"><span>關鍵字</span><input id="aiQ" placeholder="編號、姓名、Email 或用途"></label>${select('aiDepartment','部門','')}${select('aiPlanFilter','申請方案',aiOptionTags('plans'))}${select('aiTypeFilter','申請類型',aiOptionTags('types'))}${select('aiVmFilter','VM 評估',aiOptionTags('vm_assessments'))}${select('aiStatusFilter','狀態',aiOptionTags('statuses'))}${select('aiDecisionFilter','審核結果',aiOptionTags('review_result_labels'))}${select('aiAttentionFilter','需要處理',aiOptionTags('attention'))}<label><span>申請日期起</span><input type="date" id="aiFrom"></label><label><span>申請日期迄</span><input type="date" id="aiTo"></label><button type="button" class="ghost" id="aiClearFilters">清除篩選</button></div>`}
function aiQuery(){if(role!=='admin')return '';const filters={q:$('#aiQ').value.trim(),department:$('#aiDepartment').value,requested_plan:$('#aiPlanFilter').value,application_type:$('#aiTypeFilter').value,vm_assessment:$('#aiVmFilter').value,status:$('#aiStatusFilter').value,decision:$('#aiDecisionFilter').value,evaluation:$('#aiAttentionFilter').value,date_from:$('#aiFrom').value,date_to:$('#aiTo').value};return new URLSearchParams(Object.entries(filters).filter(([,v])=>v)).toString()}
async function aiRefresh(){
  try{
    const query=aiQuery(),data=await api(`/api/ai/applications${query?`?${query}`:''}`),admin=role==='admin',s=data.stats;
    const tiles=admin?[['管理部審核中',s.pending],['待補件',s.supplement],['管理部已核准',s.approved],['請購／分配／開通中',s.in_progress],['待評估',s.due],['逾期未評估',s.overdue],['本月申請',s.this_month]]:[['我的申請',s.all],['審核中',s.pending],['請購／分配／開通中',s.in_progress],['已開通／結案',s.done]];
    $('#aiStats').innerHTML=tiles.map(([label,n])=>`<article><span>${label}</span><strong>${n}</strong></article>`).join('');
    if(admin){const dept=$('#aiDepartment'),keep=dept.value;dept.innerHTML=`<option value="">全部</option>${data.departments.map(d=>`<option value="${attr(d)}" ${d===keep?'selected':''}>${esc(d)}</option>`).join('')}`;$('#aiExport').href=`/api/ai/export.csv${query?`?${query}`:''}`}
    $('#aiRows').innerHTML=data.items.map(x=>aiRow(x,admin)).join('');
    $('#aiEmpty').hidden=!!data.items.length;$('#aiEmpty').textContent=admin?'沒有符合條件的案件':'尚無申請紀錄。有付費 AI 工具使用需求時，從「＋ 新增申請」開始。';
  }catch(err){toast(err.message)}
}
function aiRow(x,admin){
  if(!admin)return `<tr data-id="${x.id}"><td><b>${esc(x.application_no)}</b><span>${esc(x.plan_label)}</span></td><td>${esc(aiLabel('types',x.application_type))}</td><td>${esc(x.start_date)}<small class="sub">至 ${esc(x.end_date)}</small></td><td>${esc(aiLabel('vm_assessments',x.vm_assessment))}</td><td>${aiStatusTag(x.status)}</td><td>${formatDate(x.created_at)}</td></tr>`;
  const next=x.next_evaluation;
  return `<tr data-id="${x.id}"><td><b>${esc(x.application_no)}</b><span>${esc(x.plan_label)}</span></td><td>${esc(x.applicant_name)}<small class="sub">${esc(x.department)}</small></td><td>${esc(aiLabel('types',x.application_type))}<small class="sub">VM：${esc(aiLabel('vm_assessments',x.vm_assessment))}</small></td><td>${esc(x.start_date)}<small class="sub">至 ${esc(x.end_date)}</small></td><td class="ai-seat-cell" title="申請人數／核定席位／已指派人數">${x.expected_users}／${x.approved_seats??'—'}／${x.assigned_count??0}</td><td>${next?`${esc(next.due_date)}<small class="sub">${esc(next.kind_label)}</small>`:'—'}<span class="ai-flags">${aiFlags(x)}</span></td><td>${aiStatusTag(x.status)}<small class="sub">${esc(aiDecision(x))}</small></td><td>${formatDate(x.created_at)}</td></tr>`;
}
function aiRefreshList(){if(!views.ai.hidden&&$('#aiRows'))aiRefresh()}

// ── 五步申請（新增與修改共用）──────────────────────────────────────
async function aiStartForm(item){
  try{await aiLoadOptions()}catch(err){toast(err.message);return}
  if($('#detailDialog').open)$('#detailDialog').close();
  aiEditing=item||null;aiStep=0;
  aiDraft=item?Object.fromEntries(AI_FIELDS.map(key=>[key,item[key]])):{email:profile?.email||''};
  if(item)aiDraft.expected_users=String(item.expected_users);
  aiRenderStep();
}
function aiRenderStep(){
  show('ai');views.ai.className='form-view';
  const step=AI_STEPS[aiStep],last=aiStep===AI_STEPS.length-1,draftAllowed=!aiEditing||aiEditing.status==='draft',resubmit=aiEditing&&aiEditing.status!=='draft';
  views.ai.innerHTML=`<div class="form-top"><button type="button" class="back-home" id="aiLeave">← ${aiEditing?'返回申請明細':'返回申請列表'}</button><div class="step-track">${AI_STEPS.map((_,i)=>`<span class="${i<=aiStep?'active':''}">${i+1}</span>`).join('')}</div><p>步驟 ${aiStep+1} / ${AI_STEPS.length}</p></div><form id="aiForm"><div class="form-heading"><p>${aiEditing?`編輯 ${esc(aiEditing.application_no)}`:'付費 AI 工具申請'}</p><h1>${step.title}</h1><span>${resubmit&&last?'送出後案件會重新送至管理部審核。':step.hint}</span></div>${step.body()}<p class="form-error" id="aiFormError"></p><div class="form-actions">${aiStep?'<button type="button" class="ghost" id="aiPrev">上一步</button>':''}${last&&draftAllowed?'<button type="submit" class="ghost" value="draft">儲存草稿</button>':''}<button type="submit" class="primary" value="submit">${last?(aiEditing?'送出資料':'送出申請'):'儲存並繼續 →'}</button></div></form>`;
  aiRestore();step.sync?.();
  $('#aiLeave').onclick=()=>{if(!confirm('確定離開目前填寫流程？尚未送出的內容不會保留。'))return;const back=aiEditing;aiEditing=null;aiDraft={};aiShowList().then(()=>back&&aiOpenDetail(back.id))};
  $('#aiPrev')?.addEventListener('click',()=>{aiCollect();aiStep--;aiRenderStep()});
  $('#aiForm').addEventListener('change',()=>step.sync?.());
  $('#aiForm').onsubmit=async e=>{e.preventDefault();const problem=aiStepProblem();if(problem){$('#aiFormError').textContent=problem;return}aiCollect();if(!last){aiStep++;aiRenderStep();return}await aiSubmit(e.submitter)};
}
function aiInput(label,name,type='text',{required=true,placeholder='',extra=''}={}){return `<label class="field"><span>${label}${required?' <em>*</em>':''}</span><input name="${name}" type="${type}" ${required?'required':''} placeholder="${attr(placeholder)}" ${extra}></label>`}
function aiChoices(title,name,list,type='checkbox'){return `<fieldset class="field full"><legend>${title} <em>*</em></legend><div class="chips">${list.map(([v,l])=>`<label><input type="${type}" name="${name}" value="${attr(v)}" ${type==='radio'?'required':''}><span>${esc(l)}</span></label>`).join('')}</div></fieldset>`}
function aiBasics(){return `<div class="form-grid"><label class="field"><span>申請人姓名</span><input value="${attr(profile?.name||'')}" readonly></label>${profile?.department?`<label class="field"><span>所屬部門</span><input value="${attr(profile.department)}" readonly></label>`:aiInput('所屬部門','department','text',{placeholder:'例如：業務部',extra:'maxlength="100"'})}${aiInput('公司電子郵件','email','email',{placeholder:'name@company.com',extra:'maxlength="254"'})}${aiInput('聯絡分機','extension','text',{required:false,placeholder:'例如：123',extra:'maxlength="20"'})}</div><p class="field-help">姓名${profile?.department?'與部門':''}來自中央帳號，不需要另外填寫。</p>`}
function aiPlan(){return `<div class="form-grid">${aiInput('預計開始日期','start_date','date')}${aiInput('預計結束日期','end_date','date')}</div><div class="info-box" id="aiTypePreview"></div><div class="info-box soft" id="aiFulfillment"></div><div class="form-grid section-gap"><label class="field"><span>申請方案 <em>*</em></span><select name="requested_plan" required></select></label><label class="field" id="aiTierWrap"><span>方案級距 <em>*</em></span><select name="plan_tier" required></select><small class="field-help">請依預計用量選擇具體級距。</small></label><div class="ai-pair full" id="aiOtherPlanWrap">${aiInput('其他方案名稱','other_plan','text',{extra:'maxlength="100"'})}${aiInput('官方方案網址','plan_url','url',{required:false,placeholder:'https://…',extra:'maxlength="200"'})}</div><label class="field"><span>預計使用頻率 <em>*</em></span><select name="usage_frequency" required><option value="">請選擇</option>${aiOptionTags('frequencies')}</select></label>${aiInput('預計使用人數','expected_users','number',{placeholder:'例如：1',extra:'min="1" step="1"'})}</div><section class="ai-pricing" id="aiPricing" hidden><div class="ai-pricing-head"><h3>方案價格參考</h3><p>僅供長期使用申請參考；官網美元價格，實際採購金額以結帳地區、稅金及採購條件為準。</p></div><div class="table-scroll"><table><thead><tr><th>方案</th><th>參考價格</th></tr></thead><tbody>${AI_PRICING.map(([plan,price])=>`<tr><td>${plan}</td><td>${price}</td></tr>`).join('')}</tbody></table></div><p class="ai-pricing-foot">價格查詢日期：2026/10/27（Claude 方案：2026/11/25）。${AI_PRICE_LINKS.map(([label,url])=>`<a href="${url}" target="_blank" rel="noopener noreferrer">${label}</a>`).join(' · ')}</p></section>`}
function aiToggle(selector,on){const wrap=$(selector);wrap.hidden=!on;wrap.querySelectorAll('input,select,textarea').forEach(el=>el.disabled=!on)}
function aiSyncPlan(){
  const start=$('[name="start_date"]').value,end=$('[name="end_date"]').value,kind=aiKindOf(start,end);
  $('#aiTypePreview').textContent=!start||!end?'填寫日期後，系統會自動判斷短期或長期使用。':kind?`本次申請類型：${aiLabel('types',kind)}`:'結束日期不可早於開始日期。';
  $('#aiTypePreview').classList.toggle('accent',!!kind);
  $('#aiFulfillment').textContent=kind==='short'?'短期使用：由管理部安排公司現有帳號，僅提供 ChatGPT Business 標準席位、Claude Pro、Google AI Pro。':kind==='long'?'長期使用：可申請完整方案，統一由管理部進行採購及帳號管理。':'短期由管理部安排公司現有帳號；長期由管理部統一採購及管理帳號。';
  const plan=$('[name="requested_plan"]'),keep=plan.value||aiDraft.requested_plan||'';
  const plans=kind?aiOptions.plans.filter(([v])=>kind==='long'||aiOptions.short_term_plans.includes(v)):[];
  plan.replaceChildren(new Option(kind?'請選擇':'請先填寫使用期間',''),...plans.map(([v,l])=>new Option(l,v)));
  plan.value=plans.some(([v])=>v===keep)?keep:'';plan.disabled=!kind;
  const tier=$('[name="plan_tier"]'),keepTier=tier.value||aiDraft.plan_tier||'';
  const tiers=kind==='short'&&plan.value==='ChatGPT Business'?[]:(aiOptions.plan_tiers[plan.value]||[]);
  tier.replaceChildren(new Option('請選擇級距',''),...tiers.map(([v,l])=>new Option(l,v)));
  tier.value=tiers.some(([v])=>v===keepTier)?keepTier:'';
  aiToggle('#aiTierWrap',tiers.length>0);aiToggle('#aiOtherPlanWrap',plan.value==='other');
  $('#aiPricing').hidden=kind!=='long';
}
function aiPurpose(){return `<div class="form-grid">${aiChoices('使用 AI 工具之主要用途（可複選）','purposes',aiOptions.purposes)}<div class="full" id="aiOtherPurposeWrap">${aiInput('其他用途說明','other_purpose','text',{extra:'maxlength="200"'})}</div><label class="field full"><span>申請用途及業務需求說明 <em>*</em></span><textarea name="usage_description" rows="5" maxlength="5000" required placeholder="請具體說明工作內容、目前作業問題及申請付費方案的原因。"></textarea></label>${aiChoices('目前使用情形','current_usage',aiOptions.current_usages,'radio')}${aiChoices('付費方案申請原因（可複選）','paid_reasons',aiOptions.paid_reasons)}<div class="full" id="aiOtherReasonWrap">${aiInput('其他申請原因說明','paid_reason_other','text',{extra:'maxlength="200"',placeholder:'請說明其他需要付費方案的原因'})}</div><label class="field full"><span>預期效益 <em>*</em></span><textarea name="expected_benefit" rows="3" maxlength="2000" required placeholder="${attr(aiOptions.expected_benefit_hint)}"></textarea></label>${aiChoices('是否需要安裝、下載或執行程式？','requires_installation',aiOptions.installations,'radio')}</div><p class="field-help">目前使用情形與付費原因以整體申請為準，不需要逐一填寫每位使用者。使用開發工具、Computer Use 或下載軟體時，請選「需要安裝或執行程式」。</p><div class="info-box" id="aiVmPreview"></div>`}
function aiSyncPurpose(){
  const picked=$$('[name="purposes"]:checked').map(x=>x.value),install=$('[name="requires_installation"]:checked')?.value;
  aiToggle('#aiOtherPurposeWrap',picked.includes('other'));
  aiToggle('#aiOtherReasonWrap',$$('[name="paid_reasons"]:checked').some(x=>x.value==='other'));
  const ready=!!install&&picked.length>0;
  $('#aiVmPreview').textContent=ready?`VM 初步評估：${aiNeedsVm(picked,install)?'需要管理部進一步評估':'原則上不需要'}`:'選擇用途與使用方式後，顯示 VM 初步評估。';
  $('#aiVmPreview').classList.toggle('accent',ready);
}
function aiSecurity(){return `<div class="form-grid">${aiChoices('預計處理之資料類型（可複選）','data_types',aiOptions.data_types)}${aiChoices('是否需要上傳公司資料？','upload_internal_files',aiOptions.uploads,'radio')}</div><div class="security-note ai-policy"><b>AI 工具使用規範</b><p>本人已知悉使用 AI 工具應遵守公司資訊安全及資料保密相關規範，不得擅自輸入或上傳未經核准之機密資訊，亦不得將公司提供之帳號或使用權限轉交他人使用。</p><label class="check-line"><input type="checkbox" name="security_agreement" required><span>本人已詳閱並同意遵守上述規範。</span></label></div>`}
function aiSummary(){
  const d=aiDraft,kind=aiKindOf(d.start_date,d.end_date),tier=(aiOptions.plan_tiers[d.requested_plan]||[]).find(([v])=>v===d.plan_tier)?.[1];
  const plan=d.requested_plan==='other'?d.other_plan:kind==='short'&&d.requested_plan==='ChatGPT Business'?'ChatGPT Business · 標準席位（公司提供）':`${d.requested_plan}${tier?` · ${tier}`:''}`;
  const purposes=(d.purposes||[]).map(code=>aiLabel('purposes',code)).join('、')+(d.other_purpose?`：${d.other_purpose}`:'');
  const rows=[['申請人',profile?.name],['所屬部門',profile?.department||d.department],['公司電子郵件',d.email],['聯絡分機',d.extension||'—'],['申請方案',plan],['使用期間',`${d.start_date} — ${d.end_date}`],['申請類型',aiLabel('types',kind)],['帳號安排',kind==='short'?'由管理部安排公司現有帳號':'由管理部統一採購及管理帳號'],['預計使用頻率',aiLabel('frequencies',d.usage_frequency)],['預計使用人數',`${d.expected_users} 人`],['主要用途',purposes],['VM 初步評估',aiNeedsVm(d.purposes||[],d.requires_installation)?'需要管理部進一步評估':'原則上不需要'],['申請用途及業務需求說明',d.usage_description],['目前使用情形',aiLabel('current_usages',d.current_usage)],['付費方案申請原因',aiReasons(d)],['預期效益',d.expected_benefit||'—'],['安裝或執行程式',aiLabel('installations',d.requires_installation)],['預計處理資料類型',(d.data_types||[]).map(code=>aiLabel('data_types',code)).join('、')],['需上傳公司資料',aiLabel('uploads',d.upload_internal_files)],['使用規範','已確認遵守']];
  return `<div class="summary-card"><span class="type-tag">${esc(aiLabel('types',kind))}</span>${rows.map(([label,value])=>`<div><small>${label}</small><p>${esc(value||'—')}</p></div>`).join('')}</div><div class="submission-notice"><strong>送出後會產生專屬申請編號</strong><p>管理部審核後，會以站內通知與中央通知中心告訴你結果；需要補件時，請到申請明細的「補件對話」回覆。</p></div>`;
}
function aiStepProblem(){
  if(aiStep===1&&!aiKindOf($('[name="start_date"]').value,$('[name="end_date"]').value))return '結束日期不可早於開始日期。';
  if(aiStep===2&&!$$('[name="purposes"]:checked').length)return '請至少選擇一項主要用途。';
  if(aiStep===2&&!$('[name="current_usage"]:checked'))return '請選擇目前使用情形。';
  if(aiStep===2&&!$$('[name="paid_reasons"]:checked').length)return '請至少選擇一項付費方案申請原因。';
  if(aiStep===3&&!$$('[name="data_types"]:checked').length)return '請至少選擇一項預計處理之資料類型。';
  return '';
}
function aiCollect(){const form=$('#aiForm');if(!form)return;const fd=new FormData(form);for(const name of new Set([...form.elements].map(el=>el.name).filter(Boolean))){if(AI_LIST_FIELDS.includes(name))aiDraft[name]=fd.getAll(name);else if(name==='security_agreement')aiDraft[name]=fd.has(name);else aiDraft[name]=fd.get(name)??''}}
function aiRestore(){for(const el of $('#aiForm').elements){if(!el.name||!(el.name in aiDraft))continue;const value=aiDraft[el.name];if(el.type==='checkbox')el.checked=Array.isArray(value)?value.includes(el.value):!!value;else if(el.type==='radio')el.checked=value===el.value;else if(el.tagName!=='SELECT'||[...el.options].some(o=>o.value===value))el.value=value??''}}
async function aiSubmit(button){
  const action=button?.value==='draft'?'draft':'submit',label=button?.textContent;
  $$('#aiForm button').forEach(b=>b.disabled=true);if(button)button.textContent='送出中…';
  try{
    const body=JSON.stringify({...aiDraft,action}),headers={'Content-Type':'application/json'};
    const item=aiEditing?await api(`/api/ai/applications/${aiEditing.id}`,{method:'PATCH',headers,body}):await api('/api/ai/applications',{method:'POST',headers,body});
    const resubmitted=!!aiEditing&&aiEditing.status!=='draft';aiEditing=null;aiDraft={};aiSuccess(item,resubmitted);
  }catch(err){$('#aiFormError').textContent=err.message;$$('#aiForm button').forEach(b=>b.disabled=false);if(button)button.textContent=label}
}
function aiSuccess(item,resubmitted){
  const draft=item.status==='draft';
  views.ai.innerHTML=`<section class="success-view"><div class="success-mark">✓</div><p class="kicker-red">${draft?'DRAFT SAVED':'APPLICATION SUBMITTED'}</p><h1>${draft?'草稿已儲存':resubmitted?'資料已重新送審':'申請已送出'}</h1><p class="request-number">${esc(item.application_no)}</p><p>${draft?'草稿還沒有送到管理部；確認內容後，請從申請明細按「編輯草稿」再送出。':'管理部審核後，你會在站內通知與中央通知中心收到結果；如需補件，請到申請明細的「補件對話」回覆。'}</p><div class="submission-notice"><strong>${esc(aiLabel('types',item.application_type))}</strong><p>${item.application_type==='short'?'短期使用由管理部安排公司現有帳號。':'長期使用統一由管理部進行採購及帳號管理。'}</p></div><div><button class="ghost" id="aiBackList">回到申請列表</button><button class="primary" id="aiSeeItem">查看申請明細</button></div></section>`;
  scrollTo({top:0,behavior:'smooth'});
  $('#aiBackList').onclick=aiShowList;$('#aiSeeItem').onclick=()=>aiShowList().then(()=>aiOpenDetail(item.id));
}

// ── 案件明細（共用 #detailDialog）──────────────────────────────────
async function aiOpenFromLink(id){if(views.ai.hidden||!$('#aiRows'))await aiShowList();await aiOpenDetail(id)}
async function aiOpenDetail(id,page,keepChanges){
  try{
    await aiLoadOptions();const x=await api(`/api/ai/applications/${id}`);if(!aiDetail||String(aiDetail.id)!==String(x.id))aiLogOpen=false;aiDetail=x;aiFile=null;if(!keepChanges)aiLastChanges=[];
    aiPage=page||(role!=='admin'&&x.status==='supplement'?'conversation':role==='admin'&&x.attention.length&&AI_APPROVE.includes(x.decision)?'seats':'info');
    $('#detailContent').innerHTML=`<article class="detail ai-detail"><button class="dialog-close" id="detailClose" aria-label="關閉">×</button><header class="detail-head"><p class="kicker-red">${esc(x.application_no)}</p><h2>${esc(x.plan_label)}</h2><div class="detail-meta"><span>${esc(x.applicant_name)}</span><span>${esc(x.department)}</span><span>${esc(aiLabel('types',x.application_type))}</span><span class="ai-meta-pair">審核結果：<b>${esc(aiDecision(x))}</b></span><span class="ai-meta-pair">處理狀態：${aiStatusTag(x.status)}</span></div><div class="ai-head-tools"><a class="ghost ai-pdf" href="/api/ai/applications/${x.id}/export.pdf" download>匯出 PDF</a></div></header><div class="detail-main"><nav class="pager"><div class="pager-tabs" id="aiPager"></div></nav><div id="aiDetailPage"></div></div>${aiHistory(x)}</article>`;
    aiShowPage();
    if(!$('#detailDialog').open)$('#detailDialog').showModal();
    $('#detailClose').onclick=()=>$('#detailDialog').close();
    $('#aiLogToggle').onclick=aiToggleLog;
    $('.ai-detail').addEventListener('click',e=>{const go=e.target.closest('[data-ai-page]');if(go)aiShowPage(go.dataset.aiPage)});
  }catch(err){toast(err.message)}
}
function aiShowPage(page){
  const x=aiDetail;if(page)aiPage=page;
  const seatsTab=AI_APPROVE.includes(x.decision)||x.evaluations.length>0;
  if(aiPage==='seats'&&!seatsTab)aiPage='info';
  const tabs=[['info','申請內容'],...(seatsTab?[['seats',role==='admin'?'席位與評估':'核定與評估']]:[]),['conversation',`補件對話${x.messages.length?` · ${x.messages.length}`:''}`],...(x.reviews.length?[['reviews',`審核紀錄 · ${x.reviews.length}`]]:[])];
  $('#aiPager').innerHTML=tabs.map(([key,label])=>`<button type="button" class="pager-tab${key===aiPage?' active':''}" data-ai-page="${key}">${label}</button>`).join('');
  $('#aiDetailPage').innerHTML=aiPage==='conversation'?aiConversation(x):aiPage==='reviews'?aiReviews(x):aiPage==='seats'?aiSeatPage(x):aiInfo(x)+aiActions(x);
  $('.ai-detail .detail-main').scrollTop=0;
  aiBindPage(x);
}
function aiMissing(){return '<span class="ai-missing">舊案件未填（重新編輯或送審時補上）</span>'}
function aiToday(){const d=new Date();return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`}
function aiStateLabel(state){return {due:'待評估',overdue:'逾期未評估',scheduled:'已排定'}[state]||''}
function aiInfo(x){
  const row=(label,value,full)=>`<div${full?' class="full"':''}><small>${label}</small><p>${value}</p></div>`;
  const tags=list=>`<span class="ai-tags">${list.map(t=>`<span>${esc(t)}</span>`).join('')}</span>`;
  return `<section class="detail-body">${row('申請人',`${esc(x.applicant_name)}（${esc(x.applicant_username)}）`)}${row('所屬部門',esc(x.department))}${row('公司電子郵件',esc(x.email))}${row('聯絡分機',esc(x.extension||'—'))}${row('申請方案',esc(x.plan_label))}${row('申請類型',esc(aiLabel('types',x.application_type)))}${row('使用期間',`${esc(x.start_date)} — ${esc(x.end_date)}`)}${row('預計使用頻率',esc(aiLabel('frequencies',x.usage_frequency)))}${row('預計使用人數（申請人數）',`${x.expected_users} 人`)}${row('目前核定席位',esc(aiSeatsText(x)))}${x.plan_url?linkRow('官方方案網址',x.plan_url):''}<div class="full"><p class="info-box">${x.application_type==='short'?'短期使用由管理部安排公司現有帳號。':'長期使用統一由管理部進行採購及帳號管理。'}</p></div>${row('主要用途',tags([...x.purposes.map(code=>aiLabel('purposes',code)),...(x.other_purpose?[x.other_purpose]:[])]),true)}${row('申請用途及業務需求說明',esc(x.usage_description),true)}${row('目前使用情形',x.current_usage?esc(aiLabel('current_usages',x.current_usage)):aiMissing())}${row('付費方案申請原因',x.paid_reasons.length?tags([...x.paid_reasons.map(code=>aiLabel('paid_reasons',code)),...(x.paid_reason_other?[x.paid_reason_other]:[])]):aiMissing(),true)}${row('預期效益',x.expected_benefit?esc(x.expected_benefit):aiMissing(),true)}${row('安裝或執行程式需求',esc(aiLabel('installations',x.requires_installation)))}${row('VM 初步評估',esc(aiLabel('vm_assessments',x.vm_assessment)))}${row('預計處理資料類型',tags(x.data_types.map(code=>aiLabel('data_types',code))),true)}${row('需上傳公司資料',esc(aiLabel('uploads',x.upload_internal_files)))}${row('使用規範',x.security_agreement?'已確認遵守':'未確認')}${row('申請日期',formatDateTime(x.created_at))}${row('最近更新',formatDateTime(x.updated_at))}${x.closing_note?row('結案內容',`${esc(x.closing_note)}<small class="sub">${formatDateTime(x.closed_at)} 結案</small>`,true):''}${x.service_ended_on?row('停止使用',`${esc(x.service_ended_on)} 確認終止使用，不再評估`):''}</section>`;
}
function aiActions(x){
  const admin=role==='admin',parts=[];
  if(!admin&&x.status==='supplement'&&x.can_reply)parts.push(`<section class="admin-editor supplement"><h3>管理部請你補件</h3><p>請到「補件對話」回覆，或修改申請資料後重新送出。</p><button class="primary" type="button" data-ai-page="conversation">前往補件對話</button></section>`);
  if(x.can_edit||x.can_cancel||x.can_delete)parts.push(`<section class="admin-editor"><h3>案件操作</h3>${x.status==='draft'?'<p class="ai-hint">這是草稿，還沒有送到管理部。</p>':x.can_edit?'<p class="ai-hint">修改已送出的資料後，案件會重新送至管理部審核。</p>':''}<div class="ai-buttons">${x.can_edit?`<button class="primary" type="button" id="aiEdit">${x.status==='draft'?'編輯草稿':'修改申請資料'}</button>`:''}${x.can_cancel?'<button class="ghost" type="button" id="aiCancel">取消申請</button>':''}${x.can_delete?'<button class="ghost danger" type="button" id="aiDelete">刪除申請資料</button>':''}</div>${x.can_delete?'<p class="ai-hint">刪除會移除案件與補件附件，無法復原；取消申請會保留處理紀錄。</p>':''}</section>`);
  if(x.can_review)parts.push(aiReviewForm(x));
  if(x.status_options.length)parts.push(aiStatusForm(x));
  if(admin&&x.can_reply&&!x.messages.length)parts.push('<p class="ai-hint">需要申請人補資料時，可以在「補件對話」提出，或在審核結果選「要求補件」。</p>');
  return parts.join('');
}
function aiReviewForm(x){const n=x.expected_users;return `<section class="admin-editor"><h3>審核申請</h3><p class="ai-hint">申請人數 <b>${n}</b> 人。核定席位數是實際要配置的席位，可以少於申請人數，但不可多於；補件、暫緩、不核准不核定席位。</p><div class="editor-grid"><label>審核結果<select id="aiResult"><option value="">請選擇</option>${aiOptionTags('review_results')}</select></label><label>申請類型調整<select id="aiType">${aiOptionTags('types',x.application_type)}</select></label><label class="ai-approve" hidden>核定席位數<input id="aiSeats" type="number" min="1" max="${n}" step="1" value="${n}"><small class="ai-label-hint">全數核准固定等於申請人數</small></label><label class="ai-approve" hidden>實際核准方案<input id="aiApprovedPlan" maxlength="100" value="${attr(x.plan_label)}"></label><label class="ai-approve full" hidden>核定說明<small class="ai-label-hint">核定席位數與申請人數不同時必填</small><textarea id="aiSeatNote" rows="2" maxlength="2000" placeholder="例如：先核定 2 席，確認使用情形後再評估是否增加"></textarea></label><label class="ai-trial" hidden>試行開始日期<input id="aiTrialStart" type="date" value="${attr(x.start_date)}"></label><label class="ai-trial" hidden>試行結束日期<input id="aiTrialEnd" type="date"></label><label class="ai-trial" hidden>下次評估日期<input id="aiNextEval" type="date"><small class="ai-label-hint">預設為試行結束日，可調整</small></label><label class="ai-approve" hidden>實際使用方式<select id="aiUsage"><option value="">請選擇</option>${aiOptionTags('usage_methods')}</select></label><label class="ai-approve" hidden>VM 處理結果<select id="aiVmResult"><option value="">請選擇</option>${aiOptionTags('vm_results')}</select></label><label class="full">審核意見（申請人看得到）<textarea id="aiComment" rows="3" maxlength="2000" placeholder="補件、暫緩或不核准時，請寫明原因"></textarea></label></div><p class="ai-hint">選「補件」會同時在補件對話留言，案件轉為待補件；選「暫緩」案件停在暫緩，申請人只能查看，之後可重新審核。</p><button class="primary" type="button" id="aiReviewSave">儲存審核結果</button></section>`}
// V3：管理部已核准 → 送審至請購需求單（買新的）→ 帳號開通中 → 已結案；或 → 帳號分配中（配發既有帳號）→ 已結案
function aiNeedsActivation(x,next){return !x.activated_on&&(next==='active'||(next==='closed'&&['provisioning','allocating'].includes(x.status)))}
function aiStatusForm(x){
  const guide=x.status==='approved'?'<p class="ai-hint">要買新的帳號選「送審至請購需求單」；配發公司現有帳號選「帳號分配中」。</p>':x.status==='purchasing'?'<p class="ai-hint">請購需求單跑完後，改為「帳號開通中」。</p>':['provisioning','allocating'].includes(x.status)?'<p class="ai-hint">帳號交付給同仁後改為「已結案」，並填寫結案內容與實際啟用日；結案後仍會照規則評估使用情形。</p>':'';
  return `<section class="admin-editor"><h3>更新處理狀態</h3>${guide}<div class="editor-grid"><label>新狀態<select id="aiNextStatus"><option value="">請選擇</option>${x.status_options.map(([v,l])=>`<option value="${attr(v)}">${esc(l)}</option>`).join('')}</select></label><label class="ai-activate" hidden>實際啟用日<input id="aiActivatedOn" type="date" max="${aiToday()}"><small class="ai-label-hint">帳號實際交付給同仁的日期；長期案件以此日加 ${aiOptions.evaluation_rules.first_days} 天排首次評估</small></label><label class="full ai-closing" hidden>結案內容（申請人看得到）<textarea id="aiClosingNote" rows="3" maxlength="2000" placeholder="例如：已配發公司 Claude Team 帳號 2 席，邀請信已寄至公司信箱；或說明為什麼不開帳號"></textarea><small class="ai-label-hint">請勿填寫帳號密碼或其他登入憑證</small></label><label class="full ai-status-comment">處理說明<textarea id="aiStatusComment" rows="2" maxlength="2000" placeholder="例如：請購單號 PR-1234，預計下週核准"></textarea></label></div><p class="ai-hint">改為送審至請購需求單、帳號分配中、帳號開通中或已結案時會通知申請人。</p><button class="primary" type="button" id="aiStatusSave">更新狀態</button></section>`;
}
function aiSeatPage(x){
  const admin=role==='admin',next=x.next_evaluation;
  const cards=`<section class="ai-seat-summary"><article><span>申請人數</span><strong>${x.expected_users}</strong><small>申請時填寫</small></article><article><span>目前核定席位</span><strong>${x.approved_seats??'—'}</strong><small>${esc(aiDecision(x))}</small></article><article><span>已指派人數</span><strong>${x.assigned_count}</strong><small>一席對應一位同仁</small></article><article><span>下一次評估</span><strong class="ai-date">${next?esc(next.due_date):'—'}</strong><small>${next?`${esc(next.kind_label)} · ${esc(aiStateLabel(next.state))}`:'尚未排定'}</small></article></section>`;
  const trial=x.decision==='trial_approve'&&x.trial_start?`<p class="info-box">試行期間：${esc(x.trial_start)}～${esc(x.trial_end)}</p>`:'';
  if(!admin)return cards+trial+aiEvalHistory(x,false);
  const changes=aiLastChanges.length?`<div class="ai-auto-box"><b>系統剛剛自動做了這些變更</b><ul>${aiLastChanges.map(c=>`<li>${esc(c)}</li>`).join('')}</ul></div>`:'';
  const flags=x.attention.length?`<div class="ai-flags ai-flags-row">${aiFlags(x)}</div>`:'';
  return changes+cards+flags+trial+aiOpenEvals(x)+aiSeatActions(x)+aiServiceForm(x)+aiAssignments(x)+aiAnomalyForm(x)+aiPeriodForm(x)+aiEvalHistory(x,true);
}
function aiOpenEvals(x){const open=x.evaluations.filter(e=>e.status==='open');if(!x.can_manage&&!open.length)return '';return `<section class="admin-editor"><h3>待完成的評估</h3>${open.length?open.map(e=>aiEvalCard(x,e)).join(''):`<p class="ai-hint">${x.application_type==='long'&&!x.activated_on?`長期案件填寫實際啟用日後，系統會以啟用日加 ${aiOptions.evaluation_rules.first_days} 天排定首次評估。`:'目前沒有排定的評估。'}</p>`}</section>`}
function aiReminderText(e){const extra=e.reminder_error?`；${esc(e.reminder_error)}`:'';if(e.overdue_sent_at)return `已發逾期提醒（${formatShort(e.overdue_sent_at)}）${extra}`;if(e.reminder_sent_at)return `已發到期前提醒（${formatShort(e.reminder_sent_at)}）${extra}`;if(e.reminder_error)return `提醒尚未送出：${esc(e.reminder_error)}`;return `評估日前 ${aiOptions.evaluation_rules.remind_days} 天會以站內通知與中央通知中心提醒管理部`}
function aiEvalCard(x,e){return `<article class="ai-eval ai-eval-${attr(e.state)}"><header><b>${esc(e.kind_label)}</b><span class="ai-state ai-state-${attr(e.state)}">${esc(aiStateLabel(e.state))}</span><time>評估日期 ${esc(e.due_date)}</time></header><p class="ai-hint">${esc(e.basis||'')}${e.reason_note?`：${esc(e.reason_note)}`:''}<br>${aiReminderText(e)}</p><button type="button" class="ghost" data-eval-open="${e.id}">填寫評估</button><div class="ai-eval-form" id="aiEvalForm${e.id}" hidden>${aiEvalForm(x,e)}</div></article>`}
function aiEvalForm(x,e){const sel=(id,list)=>`<select id="${id}${e.id}"><option value="">請選擇</option>${aiOptionTags(list)}</select>`;return `<div class="editor-grid"><label>實際使用情形${sel('aiUsageState','actual_usages')}</label><label>是否遇到額度或功能不足${sel('aiQuota','yes_no_unsure')}</label><label>是否仍有未滿足的使用需求${sel('aiUnmet','yes_no_unsure')}</label><label>評估結果${sel('aiEvalResult','evaluation_results')}</label><label>建議後續席位數量<input id="aiSuggested${e.id}" type="number" min="0" step="1" value="${x.approved_seats??''}"><small class="ai-label-hint">目前核定 ${esc(aiSeatsText(x))}</small></label><label class="ai-extend" data-eval="${e.id}" hidden>延長觀察後的下次評估日期<input id="aiNextDue${e.id}" type="date" min="${aiToday()}"></label><label class="full">評估說明（申請人看得到）<textarea id="aiEvalNote${e.id}" rows="3" maxlength="2000" placeholder="調整原因及後續處理方式；選「無法取得使用資料」時請寫判斷依據"></textarea></label><label class="full">管理部內部備註（只有管理部看得到，選填）<textarea id="aiEvalInternal${e.id}" rows="2" maxlength="2000"></textarea></label></div><p class="ai-hint">增加或減少席位只會先記成待處理；實際採購或取消完成後，再到「席位調整」確認，才會更新目前核定席位。系統不會依推測自動改席位。</p><button class="primary" type="button" data-eval-save="${e.id}">完成評估</button>`}
function aiSeatActions(x){
  const list=x.evaluations.filter(e=>e.seat_action==='pending');if(!list.length)return '';
  const card=e=>{
    const terminate=e.result==='terminate';
    const what=terminate?`評估建議<b>終止使用</b>。確認已向供應商取消並解除所有授權人員後再按確認，之後不再排定評估。`:`建議把核定席位從 <b>${e.seats_before??'未核定'}</b> 改為 <b>${e.suggested_seats}</b> 席。`;
    return `<article class="ai-eval"><header><b>${esc(e.kind_label)}：${esc(e.result_label)}</b><time>${formatDateTime(e.completed_at)}</time></header><p>${what}${e.note?`<br>${esc(e.note)}`:''}</p><label class="supplement-response"><span>說明（決定不${terminate?'終止':'調整'}時必填）</span><textarea id="aiSeatActionNote${e.id}" rows="2" maxlength="2000"></textarea></label><div class="ai-buttons"><button class="primary" type="button" data-seat-done="${e.id}">${terminate?'已取消，確認終止使用':'已完成採購／取消，更新核定席位'}</button><button class="ghost" type="button" data-seat-drop="${e.id}">${terminate?'決定繼續使用':'決定不調整'}</button></div></article>`;
  };
  return `<section class="admin-editor supplement"><h3>席位調整與終止（待確認）</h3>${list.map(card).join('')}</section>`;
}
function aiServiceForm(x){if(!x.can_manage)return '';const legacy=x.can_set_seats?`<section class="admin-editor supplement"><h3>補填核定席位數（舊案件）</h3><p class="ai-hint">這筆案件沒有核定席位數（V1 以前核准）。請依實際採購數量補填，系統不會從申請人數推算。</p><div class="editor-grid"><label>核定席位數<input id="aiLegacySeats" type="number" min="1" max="${x.expected_users}" step="1"></label><label class="full">依據說明<textarea id="aiLegacyNote" rows="2" maxlength="2000" placeholder="例如：目前實際採購 2 席"></textarea></label></div><button class="primary" type="button" id="aiLegacySave">補填核定席位數</button></section>`:'';return `${legacy}<section class="admin-editor"><h3>開通與訂閱日期</h3><div class="editor-grid"><label>實際啟用日<input id="aiActivated" type="date" max="${aiToday()}" value="${attr(x.activated_on||'')}"><small class="ai-label-hint">帳號實際完成開通的日期；長期案件以此日加 ${aiOptions.evaluation_rules.first_days} 天排首次評估</small></label><label>訂閱到期日<input id="aiSubEnd" type="date" value="${attr(x.subscription_end||'')}"></label><label>已知取消期限（選填）<input id="aiCancelBy" type="date" value="${attr(x.cancel_deadline||'')}"><small class="ai-label-hint">沒有填時，續訂前評估排在到期前 ${aiOptions.evaluation_rules.renewal_days} 天</small></label></div><button class="primary" type="button" id="aiServiceSave">儲存日期</button></section>`}
function aiAssignments(x){
  const all=x.assignments||[],active=all.filter(a=>!a.released_at),past=all.filter(a=>a.released_at);
  if(!x.can_manage&&!all.length)return '';
  const left=x.approved_seats==null?0:x.approved_seats-active.length;
  const picker=x.can_assign?(left<=0?`<p class="ai-hint">已達核定席位數 ${x.approved_seats} 席；要再指派請先解除其他人員，或透過評估增加席位。</p>`:`<div class="ai-assign"><div class="ai-assign-tools"><input id="aiPeopleSearch" type="search" placeholder="搜尋姓名、帳號或部門" autocomplete="off" aria-label="搜尋同仁"><select id="aiPeopleDept" aria-label="依部門篩選"><option value="">全部部門</option></select></div><p class="ai-pick-count" id="aiPeopleCount" aria-live="polite">正在載入中央 IAM 人員名單…</p><ul class="ai-pick" id="aiPeopleList"></ul></div><p class="ai-hint">還可以指派 ${left} 位。每個核定席位只對應一位同仁，不可多人共用登入帳號；名單來自中央 IAM（有需求提報系統權限的同仁）。</p>`):x.can_manage&&x.approved_seats==null?'<p class="ai-hint">補填核定席位數後才能指派人員。</p>':'';
  return `<section class="admin-editor"><h3>實際授權人員 <small>${active.length} / ${x.approved_seats??'—'} 席</small></h3>${active.length?`<ul class="ai-people">${active.map(a=>`<li><span><b>${esc(a.name)}</b><small>${esc(a.username)}${a.department?` · ${esc(a.department)}`:''} · ${formatDate(a.assigned_at)} 指派</small></span><button type="button" class="ghost danger" data-release="${a.id}">解除</button></li>`).join('')}</ul>`:'<p class="ai-hint">尚未指派授權人員。</p>'}${picker}${past.length?`<details class="ai-past"><summary>已解除的人員（${past.length}）</summary><ul class="ai-people">${past.map(a=>`<li><span><b>${esc(a.name)}</b><small>${esc(a.username)} · ${formatDate(a.assigned_at)} 指派 · ${formatDate(a.released_at)} 由 ${esc(a.released_by_name)} 解除${a.release_note?`：${esc(a.release_note)}`:''}</small></span></li>`).join('')}</ul></details>`:''}</section>`;
}
function aiAnomalyForm(x){if(!x.can_manage)return '';return `<details class="admin-editor ai-fold"><summary>提前建立異常評估</summary><div class="editor-grid"><label>原因<select id="aiAnomalyReason"><option value="">請選擇</option>${aiOptionTags('anomaly_reasons')}</select></label><label>評估日期<input id="aiAnomalyDate" type="date" min="${aiToday()}" value="${aiToday()}"></label><label class="full">說明（原因選其他時必填）<textarea id="aiAnomalyNote" rows="2" maxlength="2000"></textarea></label></div><p class="ai-hint">系統不會依供應商用量自動建立異常評估，由管理部判斷後建立。</p><button class="primary" type="button" id="aiAnomalySave">建立異常評估</button></details>`}
function aiPeriodForm(x){if(!x.can_manage)return '';return `<details class="admin-editor ai-fold"><summary>展延或轉為長期（調整使用期間／類型）</summary><div class="editor-grid"><label>使用期間結束日<input id="aiPeriodEnd" type="date" min="${attr(x.start_date)}" value="${attr(x.end_date)}"></label><label>申請類型<select id="aiPeriodType">${aiOptionTags('types',x.application_type)}</select></label><label class="full">調整原因<textarea id="aiPeriodNote" rows="2" maxlength="2000" placeholder="例如：專案延長到明年 6 月，改為長期使用"></textarea></label></div><p class="ai-hint">儲存後系統會依新的期間與類型重新排定評估，並在處理歷程顯示改了什麼。短期案件不套用每 ${aiOptions.evaluation_rules.periodic_days} 天的週期。</p><button class="primary" type="button" id="aiPeriodSave">儲存調整</button></details>`}
function aiEvalHistory(x,admin){
  const done=x.evaluations.filter(e=>e.status!=='open');
  if(!done.length)return admin?'':'<p class="ai-hint">目前還沒有評估結果。</p>';
  const card=e=>{
    if(e.status==='cancelled')return `<article class="msg ai-eval-cancelled"><header><b>${esc(e.kind_label)}（已取消）</b><time>原訂 ${esc(e.due_date)}</time></header><p>${esc(e.cancel_reason||'')}</p></article>`;
    const seat=['increase','decrease'].includes(e.result)?`<div><dt>建議席位</dt><dd>${e.seats_before??'未核定'} → ${e.suggested_seats} 席</dd></div><div><dt>席位調整</dt><dd>${esc(aiLabel('seat_actions',e.seat_action))}</dd></div>`:'';
    const inner=admin?`${seat}<div><dt>實際使用情形</dt><dd>${esc(aiLabel('actual_usages',e.actual_usage))}</dd></div><div><dt>額度或功能不足</dt><dd>${esc(aiLabel('yes_no_unsure',e.quota_shortage))}</dd></div><div><dt>仍有未滿足需求</dt><dd>${esc(aiLabel('yes_no_unsure',e.unmet_needs))}</dd></div>${e.next_due_date?`<div><dt>重新設定的評估日期</dt><dd>${esc(e.next_due_date)}</dd></div>`:''}${e.internal_note?`<div class="full"><dt>管理部內部備註</dt><dd>${esc(e.internal_note)}</dd></div>`:''}`:seat;
    return `<article class="msg msg-admin"><header><b>${esc(e.kind_label)}：${esc(e.result_label)}</b><time>${formatDateTime(e.completed_at)}${admin&&e.evaluator_name?` · ${esc(e.evaluator_name)}`:''}</time></header>${e.note?`<p>${esc(e.note)}</p>`:''}${inner?`<dl class="ai-review-grid">${inner}</dl>`:''}</article>`;
  };
  return `<section class="round"><h3>評估紀錄</h3>${done.slice().reverse().map(card).join('')}</section>`;
}
async function aiBindPeople(x){
  const count=$('#aiPeopleCount');
  try{if(!aiPeople)aiPeople=(await api('/api/ai/people')).items}catch(err){count.textContent=err.message;return}
  const list=$('#aiPeopleList'),search=$('#aiPeopleSearch'),dept=$('#aiPeopleDept');
  if(!list)return;  // 等名單時已經換到別的畫面
  const taken=new Set((x.assignments||[]).filter(a=>!a.released_at).map(a=>a.username.toLowerCase()));
  const zh=(a,b)=>(a||'').localeCompare(b||'','zh-Hant');
  const people=aiPeople.filter(p=>!taken.has(p.username.toLowerCase())).sort((a,b)=>zh(a.department,b.department)||zh(a.name,b.name));
  const departments=[...new Set(people.map(p=>p.department).filter(Boolean))].sort(zh);
  dept.innerHTML=`<option value="">全部部門（${people.length}）</option>${departments.map(d=>`<option value="${attr(d)}">${esc(d)}（${people.filter(p=>p.department===d).length}）</option>`).join('')}`;
  const limit=30;
  const render=()=>{
    const q=search.value.trim().toLowerCase(),d=dept.value;
    const hits=people.filter(p=>(!d||p.department===d)&&(!q||[p.name,p.username,p.department].some(v=>(v||'').toLowerCase().includes(q))));
    count.textContent=!hits.length?'沒有符合的同仁':hits.length>limit?`符合 ${hits.length} 位，先列出前 ${limit} 位；輸入姓名或選部門可以縮小範圍`:`符合 ${hits.length} 位`;
    list.innerHTML=hits.slice(0,limit).map(p=>`<li><span class="ai-pick-avatar" aria-hidden="true">${esc((p.name||p.username).slice(0,1))}</span><span class="ai-pick-name"><b>${esc(p.name)}</b><small>${esc(p.username)}${p.department?` · ${esc(p.department)}`:''}</small></span><button type="button" class="ghost" data-assign="${attr(p.username)}" data-name="${attr(p.name)}" aria-label="指派 ${attr(p.name)}">指派</button></li>`).join('');
  };
  search.oninput=render;dept.onchange=render;render();
  list.onclick=e=>{const button=e.target.closest('[data-assign]');if(button)aiPost(x.id,'assignments',{username:button.dataset.assign},`已指派 ${button.dataset.name}`)};
}
async function aiPost(id,path,payload,message){
  $$('.ai-detail button').forEach(b=>b.disabled=true);
  try{const item=await api(`/api/ai/applications/${id}/${path}`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});aiLastChanges=item.auto_changes||[];toast(message+(aiLastChanges.length?'；系統已自動更新評估排程':''));await aiOpenDetail(id,'seats',true);aiRefreshList()}
  catch(err){toast(err.message);$$('.ai-detail button').forEach(b=>b.disabled=false)}
}
function aiCompleteEval(x,id){
  const v=key=>$(`#${key}${id}`).value;
  const payload={actual_usage:v('aiUsageState'),quota_shortage:v('aiQuota'),unmet_needs:v('aiUnmet'),result:v('aiEvalResult'),suggested_seats:v('aiSuggested'),next_due_date:v('aiNextDue'),note:v('aiEvalNote').trim(),internal_note:v('aiEvalInternal').trim()};
  if(!payload.actual_usage||!payload.quota_shortage||!payload.unmet_needs||!payload.result){toast('請完成實際使用情形、額度或功能不足、未滿足需求與評估結果四個選項');return}
  if(payload.result==='extend'&&!payload.next_due_date){toast('延長觀察請設定下次評估日期');return}
  aiPost(x.id,`evaluations/${id}/complete`,payload,'評估已完成');
}
function aiSeatChange(x,id,action){const terminate=x.evaluations.find(e=>String(e.id)===String(id))?.result==='terminate';const note=$(`#aiSeatActionNote${id}`).value.trim();if(action==='dropped'&&!note){toast('請寫明原因');return}if(action==='done'&&!confirm(terminate?'確認已取消並停止使用？確認後不再排定評估。':'確認實際採購或取消已完成？確認後會更新目前核定席位。'))return;aiPost(x.id,`evaluations/${id}/seat-change`,{action,note},action==='done'?(terminate?'已確認終止使用':'核定席位已更新'):'已記錄決定')}

function aiAttachment(m){const label=`▣ ${esc(m.attachment_name)} <i>${fileSize(m.attachment_size)}</i>`,url=`/api/ai/attachments/${m.id}`;return m.previewable?`<span class="attachment-row"><a class="attachment" href="${url}" target="_blank" rel="noopener">${label}</a><a class="attachment-save" href="${url}?download=1">下載</a></span>`:`<a class="attachment" href="${url}">${label}</a>`}
function aiConversation(x){
  const admin=role==='admin';
  const card=m=>`<article class="msg msg-${m.author_role}"><header><b>${esc(m.author_name)}</b><time>${formatDateTime(m.created_at)}</time></header>${m.body?`<p>${esc(m.body)}</p>`:''}${m.attachment_name?`<div class="msg-files">${aiAttachment(m)}</div>`:''}</article>`;
  const box=`<section class="admin-editor reply-box"><h3>${admin?'提出補件要求或回覆':'回覆補件'}</h3><label class="supplement-response"><span>回覆內容</span><textarea id="aiReplyBody" rows="4" maxlength="2000" placeholder="${admin?'請說明需要申請人補充哪些資料':'請輸入補件內容或回覆訊息'}"></textarea></label><label class="dropzone reply-drop"><input id="aiReplyFile" type="file" accept="${AI_FILE_TYPES}"><span class="upload-icon">↑</span><strong>附加一個檔案（選填）</strong><small>PDF、Word、Excel、PowerPoint、PNG、JPG、TXT；上限 10 MB</small></label><div id="aiReplyFileList" class="file-list compact"></div><p class="ai-hint">${admin?'送出後案件會改為「待補件」，申請人會收到通知。':'送出後案件會回到「需求已送至管理部審核中」，管理部會收到通知。'}</p><button class="primary" type="button" id="aiReplySave">送出</button></section>`;
  return `<section class="round"><h3>補件對話<small>共 ${x.messages.length} 則</small></h3>${x.messages.length?x.messages.map(card).join(''):`<p class="round-empty">${admin?'尚無補件訊息。需要申請人補資料時，可以在下方提出。':'目前沒有補件訊息。'}</p>`}</section>${x.can_reply?box:'<p class="ai-hint">目前案件不可新增補件訊息，仍可查看先前對話與附件。</p>'}`;
}
function aiReviews(x){return `<section class="round"><h3>管理部審核紀錄</h3>${x.reviews.map(r=>`<article class="msg msg-admin"><header><b>${esc(aiLabel('review_result_labels',r.review_result))}</b><time>${formatDateTime(r.reviewed_at)} · ${esc(r.reviewer_name)}</time></header><p>${esc(r.review_comment||'無審核意見')}</p>${AI_APPROVE.includes(r.review_result)?`<dl class="ai-review-grid">${r.approved_seats!=null?`<div><dt>申請人數／核定席位</dt><dd>${r.requested_users??'—'} 人／${r.approved_seats} 席</dd></div>`:''}<div><dt>實際核准方案</dt><dd>${esc(r.approved_plan)}</dd></div><div><dt>實際使用方式</dt><dd>${esc(aiLabel('usage_methods',r.actual_usage_method))}</dd></div><div><dt>VM 處理結果</dt><dd>${esc(aiLabel('vm_results',r.vm_result))}</dd></div>${r.trial_start?`<div><dt>試行期間</dt><dd>${esc(r.trial_start)}～${esc(r.trial_end)}</dd></div><div><dt>下次評估日期</dt><dd>${esc(r.next_evaluation_date)}</dd></div>`:''}${r.seat_note?`<div class="full"><dt>核定說明</dt><dd>${esc(r.seat_note)}</dd></div>`:''}</dl>`:''}</article>`).join('')}</section>`}
// 處理歷程與異動：預設收合，不擋住上面的內容；同一筆案件操作後維持使用者選的開合，換一筆就收回去
function aiHistory(x){const auto=x.timeline.filter(h=>h.auto).length;return `<aside class="detail-log ai-log${aiLogOpen?'':' collapsed'}"><button type="button" class="ai-log-toggle" id="aiLogToggle" aria-expanded="${aiLogOpen}" aria-controls="aiLogBody"><span><b>處理歷程與異動</b><small>${x.timeline.length} 筆${auto?`，其中 ${auto} 筆系統自動`:''}</small></span><span class="ai-log-action">${aiLogOpen?'收合 ▲':'展開 ▼'}</span></button><section class="history-block" id="aiLogBody"${aiLogOpen?'':' hidden'}>${x.timeline.map(h=>`<p class="${h.auto?'ai-auto':''}">${h.auto?'<span class="ai-auto-tag">系統自動</span>':''}<b>${esc(h.title)}</b>${h.before||h.after?`<span class="ai-diff">${esc(h.before||'—')} → ${esc(h.after||'—')}</span>`:''}${h.detail?`<span class="ai-note">${esc(h.detail)}</span>`:''}<time>${formatShort(h.at)} · ${esc(h.actor)}</time></p>`).join('')}</section></aside>`}
function aiToggleLog(){aiLogOpen=!aiLogOpen;const log=$('.ai-log'),button=$('#aiLogToggle');log.classList.toggle('collapsed',!aiLogOpen);$('#aiLogBody').hidden=!aiLogOpen;button.setAttribute('aria-expanded',aiLogOpen);button.querySelector('.ai-log-action').textContent=aiLogOpen?'收合 ▲':'展開 ▼'}
function aiRenderFile(){const list=$('#aiReplyFileList');if(list)list.innerHTML=aiFile?`<div><span>▣</span><p><b>${esc(aiFile.name)}</b><small>${fileSize(aiFile.size)}</small></p><button type="button" data-remove-ai-file aria-label="移除 ${attr(aiFile.name)}">×</button></div>`:''}
function aiBindPage(x){
  $('#aiEdit')?.addEventListener('click',()=>aiStartForm(x));
  $('#aiCancel')?.addEventListener('click',()=>{if(confirm('確定取消這筆申請？取消後會保留處理紀錄。'))aiAction(x.id,'cancel',{},'申請已取消')});
  $('#aiDelete')?.addEventListener('click',()=>aiDelete(x.id));
  $('#aiResult')?.addEventListener('change',e=>{const v=e.target.value;$$('.ai-approve').forEach(el=>el.hidden=!AI_APPROVE.includes(v));$$('.ai-trial').forEach(el=>el.hidden=v!=='trial_approve');const seats=$('#aiSeats');if(seats){seats.readOnly=v==='full_approve';if(v==='full_approve')seats.value=x.expected_users}});
  $('#aiTrialEnd')?.addEventListener('change',e=>{const next=$('#aiNextEval');if(!next.value||next.dataset.auto==='1'){next.value=e.target.value;next.dataset.auto='1'}});
  $('#aiNextEval')?.addEventListener('input',e=>e.target.dataset.auto='0');
  $('#aiNextStatus')?.addEventListener('change',e=>{const next=e.target.value;$('.ai-activate').hidden=!aiNeedsActivation(x,next);$('.ai-closing').hidden=next!=='closed';$('.ai-status-comment').hidden=next==='closed'});
  $$('[data-eval-open]').forEach(b=>b.onclick=()=>{const form=$(`#aiEvalForm${b.dataset.evalOpen}`);form.hidden=!form.hidden});
  $$('[id^="aiEvalResult"]').forEach(sel=>sel.onchange=()=>{const id=sel.id.replace('aiEvalResult','');const extend=$(`.ai-extend[data-eval="${id}"]`);if(extend)extend.hidden=sel.value!=='extend';const seats=$(`#aiSuggested${id}`);if(sel.value==='terminate')seats.value=0;else if(['keep','extend'].includes(sel.value)&&x.approved_seats!=null)seats.value=x.approved_seats});
  $$('[data-eval-save]').forEach(b=>b.onclick=()=>aiCompleteEval(x,b.dataset.evalSave));
  $$('[data-seat-done]').forEach(b=>b.onclick=()=>aiSeatChange(x,b.dataset.seatDone,'done'));
  $$('[data-seat-drop]').forEach(b=>b.onclick=()=>aiSeatChange(x,b.dataset.seatDrop,'dropped'));
  $$('[data-release]').forEach(b=>b.onclick=()=>{const note=prompt('確定解除這位同仁的授權？可填寫說明（選填）','');if(note===null)return;aiPost(x.id,`assignments/${b.dataset.release}/release`,{note},'已解除授權人員')});
  $('#aiServiceSave')?.addEventListener('click',()=>aiPost(x.id,'service-dates',{activated_on:$('#aiActivated').value,subscription_end:$('#aiSubEnd').value,cancel_deadline:$('#aiCancelBy').value},'日期已儲存'));
  $('#aiLegacySave')?.addEventListener('click',()=>aiPost(x.id,'approved-seats',{approved_seats:$('#aiLegacySeats').value,note:$('#aiLegacyNote').value.trim()},'核定席位數已補填'));
  $('#aiAnomalySave')?.addEventListener('click',()=>aiPost(x.id,'anomalies',{reason:$('#aiAnomalyReason').value,due_date:$('#aiAnomalyDate').value,note:$('#aiAnomalyNote').value.trim()},'已建立異常評估'));
  $('#aiPeriodSave')?.addEventListener('click',()=>aiPost(x.id,'period',{end_date:$('#aiPeriodEnd').value,application_type:$('#aiPeriodType').value,note:$('#aiPeriodNote').value.trim()},'使用期間已調整'));
  if($('#aiPeopleList'))aiBindPeople(x);
  $('#aiReviewSave')?.addEventListener('click',()=>aiReview(x.id));
  $('#aiStatusSave')?.addEventListener('click',()=>aiStatus(x.id));
  $('#aiReplySave')?.addEventListener('click',e=>aiReply(x.id,e.currentTarget));
  $('#aiReplyFile')?.addEventListener('change',e=>{const file=e.target.files[0];e.target.value='';if(file&&file.size>10*1024*1024){toast('附件不可超過 10 MB');return}aiFile=file||aiFile;aiRenderFile()});
  $('#aiReplyFileList')?.addEventListener('click',e=>{if(e.target.closest('[data-remove-ai-file]')){aiFile=null;aiRenderFile()}});
  aiRenderFile();
}
async function aiAction(id,action,payload,message){
  $$('.ai-detail button').forEach(b=>b.disabled=true);
  try{const item=await api(`/api/ai/applications/${id}/${action}`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});aiLastChanges=item.auto_changes||[];toast(message+(aiLastChanges.length?'；系統已自動更新評估排程':''));await aiOpenDetail(id,role==='admin'&&aiLastChanges.length?'seats':'info',true);aiRefreshList()}
  catch(err){toast(err.message);$$('.ai-detail button').forEach(b=>b.disabled=false)}
}
async function aiDelete(id){if(!confirm('確定永久刪除這筆申請及補件紀錄？刪除後無法復原。'))return;try{await api(`/api/ai/applications/${id}`,{method:'DELETE'});$('#detailDialog').close();toast('申請資料已刪除');aiShowList()}catch(err){toast(err.message)}}
function aiReview(id){
  const x=aiDetail,result=$('#aiResult').value,comment=$('#aiComment').value.trim();
  if(!result){toast('請選擇審核結果');return}
  if(['supplement','hold','reject'].includes(result)&&!comment){toast('補件、暫緩或不核准時，請在審核意見寫明原因');$('#aiComment').focus();return}
  const payload={review_result:result,review_comment:comment,application_type:$('#aiType').value};
  if(AI_APPROVE.includes(result)){
    Object.assign(payload,{approved_plan:$('#aiApprovedPlan').value.trim(),actual_usage_method:$('#aiUsage').value,vm_result:$('#aiVmResult').value,approved_seats:$('#aiSeats').value,seat_note:$('#aiSeatNote').value.trim()});
    if(!payload.approved_plan||!payload.actual_usage_method||!payload.vm_result){toast('核准時請填寫實際核准方案、使用方式與 VM 處理結果');return}
    if(String(payload.approved_seats)!==String(x.expected_users)&&!payload.seat_note){toast('核定席位數與申請人數不同，請填寫核定說明');$('#aiSeatNote').focus();return}
    if(result==='trial_approve'){Object.assign(payload,{trial_start:$('#aiTrialStart').value,trial_end:$('#aiTrialEnd').value,next_evaluation_date:$('#aiNextEval').value});if(!payload.trial_start||!payload.trial_end||!payload.next_evaluation_date){toast('試行核准請填寫試行起訖日期與下次評估日期');return}}
  }
  aiAction(id,'review',payload,'審核結果已儲存並通知申請人');
}
function aiStatus(id){
  const x=aiDetail,status=$('#aiNextStatus').value;if(!status){toast('請選擇新的處理狀態');return}
  const payload={status,comment:$('#aiStatusComment').value.trim()};
  if(aiNeedsActivation(x,status)){const activated=$('#aiActivatedOn');if(!activated.value){toast('請填寫實際啟用日（帳號實際交付的日期）');activated.focus();return}payload.activated_on=activated.value}
  if(status==='closed'){payload.closing_note=$('#aiClosingNote').value.trim();payload.comment='';if(!payload.closing_note){toast('結案時請填寫結案內容');$('#aiClosingNote').focus();return}}
  aiAction(id,'status',payload,'處理狀態已更新');
}
async function aiReply(id,button){
  const body=$('#aiReplyBody').value.trim();
  if(!body&&!aiFile){toast('請填寫回覆內容或上傳附件');$('#aiReplyBody').focus();return}
  button.disabled=true;
  try{const fd=new FormData();fd.append('payload',JSON.stringify({body}));if(aiFile)fd.append('attachments',aiFile);await api(`/api/ai/applications/${id}/messages`,{method:'POST',body:fd});toast(role==='admin'?'已送出，申請人會收到補件通知':'回覆已送出，管理部會收到通知');await aiOpenDetail(id,'conversation');aiRefreshList()}
  catch(err){toast(err.message);button.disabled=false}
}

$('#aiNewButton').onclick=()=>aiStartForm();
$('#aiListButton').onclick=aiShowList;
