// 卡片視窗的「企劃書代辦事項」區塊（只有管理部看得到）：上傳企劃書後，系統依文件的簡稱與 V#-S# 編號在這張卡片上新增大代辦事項與項目
// （plan_sync.py）。這裡顯示每一個企劃書來源（附件或卡片說明）最近一次讀取的結果——新增了什麼、沒有新增、讀不到的原因、
// 文件與卡片不同的地方；讀不到不是默默略過。「重新讀取企劃書」用在卡片後來才對得到系統、換了標題、或上傳時讀取有問題之後。
// 規則：只新增、不刪不改不勾；事項做完直接在下面的待辦清單打勾，不用重新上傳企劃書。文字一律是純文字（不經過 innerHTML）。
import { api } from './api.js';
import { h } from './dom.js';
import { formatDateTime } from './format.js';
import { icon } from './icons.js';
import { canEdit } from './store.js';
import { cardId, mutate } from './card-context.js';
import { openPlannedDialog, plannedNameFromTitle } from './planned-dialog.js';
import { toast } from './toast.js';

export const GOOD = new Set(['added', 'unchanged']);

// 一個來源這次讀取的結果，用一句話說：新增了什麼、沒新增、或讀不到的原因。
export function outcomeText(source) {
  if (source.outcome === 'added') {
    return source.addedStages.length
      ? `新增了 ${source.addedStages.length} 個大代辦事項、${source.addedItems} 個項目`
      : `有 ${source.addedItems} 個新事項補進了卡片上現有的大代辦事項`;
  }
  if (source.outcome === 'unchanged') return `文件上的 ${source.stageCount} 個階段、${source.itemCount} 個項目，卡片上都已經有了，沒有新增`;
  return source.reason || '沒有建立代辦事項';
}

// 對不到任何系統（系統還沒開發、還沒登記中央 IAM 的企劃書）：管理部確認名稱後建成「規劃中」的系統，建好就重新讀取這張卡片的企劃書，代辦事項當場建出來。
// 名稱預設取卡片標題「｜」前面的部分，只是預設值，建立前可以改；不從卡片自動猜、不自動建立。
async function createPlanned(card) {
  const system = await openPlannedDialog({
    name: plannedNameFromTitle(card.title),
    note: `這張卡片的標題或標籤要出現系統的名稱，系統才認得它是這個系統的卡片（目前標題：「${card.title}」）。`,
  });
  if (!system) return;
  toast(`已建立規劃中的系統「${system.name}」`);
  const result = await mutate(() => api.post(`/api/cards/${cardId()}/plan-sync`, {}));
  if (result) toast('已重新讀取企劃書');
}

function sourceEntry(source, card) {
  const good = GOOD.has(source.outcome);
  const systems = (source.systems || []).map((item) => item.name).join('、');
  const problems = (source.notices || []).filter((item) => item.kind === 'doc_problem');
  const differences = (source.notices || []).filter((item) => item.kind !== 'doc_problem');
  return h('li', { class: `plan-source ${good ? 'ok' : 'warn'}`, dataset: { outcome: source.outcome, source: source.key } },
    h('div', { class: 'plan-source-head' },
      h('span', { class: 'plan-mark', 'aria-hidden': 'true' }, good ? '✓' : '!'),
      h('b', null, source.label),
      source.shortname ? h('span', { class: 'plan-short' }, `【${source.shortname}】`) : null,
      h('span', { class: 'plan-when' }, `${source.runByName || ''} · ${formatDateTime(source.runAt)}`)),
    h('p', { class: 'plan-line' }, outcomeText(source)),
    source.outcome === 'no_system' && canEdit()
      ? h('div', { class: 'plan-actions' }, h('button', { class: 'btn sm', type: 'button', title: '系統還沒開發、還沒登記中央 IAM 時，先建成規劃中的系統：這張卡片就對得到它，代辦事項馬上建出來', onClick: () => createPlanned(card) }, icon('plus'), '建成規劃中的系統'))
      : null,
    source.outcome === 'added' && source.addedStages.length ? h('ul', { class: 'plan-added' }, source.addedStages.map((title) => h('li', null, title))) : null,
    good && systems ? h('p', { class: 'plan-sub' }, `對到的系統：${systems}`) : null,
    differences.length ? h('div', { class: 'plan-notes', dataset: { kind: 'difference' } }, h('b', null, '文件與卡片不同（系統不會自動修改，請人確認）'),
      h('ul', null, differences.map((item) => h('li', null, item.text)))) : null,
    problems.length ? h('div', { class: 'plan-notes', dataset: { kind: 'problem' } }, h('b', null, '文件裡讀不準的地方'),
      h('ul', null, problems.map((item) => h('li', null, item.text)))) : null);
}

async function rereadPlans() {
  const result = await mutate(() => api.post(`/api/cards/${cardId()}/plan-sync`, {}));
  if (result) toast('已重新讀取企劃書');
}

export function planSection(card) {
  const sync = card.planSync;
  if (!sync || (!sync.sources.length && !sync.eligible)) return null;
  return h('section', { class: 'section plan-sync', dataset: { planSync: '1' } },
    h('div', { class: 'section-head' }, h('h3', null, icon('sync'), '企劃書代辦事項'), h('span', { class: 'spacer' }),
      canEdit() ? h('button', { class: 'btn sm', type: 'button', title: '重新讀取這張卡片上的企劃書（附件與卡片說明）；只新增，不刪不改不勾', onClick: rereadPlans }, icon('sync'), '重新讀取企劃書') : null),
    sync.sources.length
      ? h('ul', { class: 'plan-sources' }, sync.sources.map((source) => sourceEntry(source, card)))
      : h('p', { class: 'plan-hint' }, '這張卡片有企劃書，但還沒有讀過。按「重新讀取企劃書」，系統會依文件的簡稱與 V#-S# 編號在這張卡片上新增代辦事項。'),
    h('p', { class: 'plan-hint' }, '系統只新增、不刪不改不勾；事項做完直接在卡片的待辦清單打勾，不用重新上傳企劃書。'));
}
