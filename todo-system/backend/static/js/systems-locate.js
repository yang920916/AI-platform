// 「定位」：系統板怎麼把開發版的卡片對到這個系統。
//   稱呼（別名）：卡片標題或標籤出現這些字，就算這個系統的卡片——預設的不能改，管理者可以另外加（最多 12 個）；
//   定位到的卡片：現在對到哪些卡片、各是因為什麼對到的，對錯了就回頭改稱呼；
//   變更紀錄：誰什麼時候改過稱呼（只增不改）。
import { avatarEl } from './avatar.js';
import { h } from './dom.js';
import { icon } from './icons.js';
import { isSubmitEnter } from './ime.js';
import { shortDay } from './systems-format.js';
import { block, note } from './systems-ui.js';
import { toast } from './toast.js';

function cardRow(card, state) {
  return h('li', { class: `sy-card-row ${state}`, dataset: { card: card.id, state } },
    h('span', { class: 'sy-card-dot', 'aria-hidden': 'true' }),
    h('div', { class: 'sy-card-main' },
      h('a', { href: `/?board=${card.boardId}&card=${card.id}` }, card.title),
      h('span', { class: 'sy-card-meta' }, [card.boardTitle, card.listTitle].filter(Boolean).join(' › '), state === 'done' && card.doneAt ? `　${shortDay(card.doneAt)} 完成` : '')),
    h('span', { class: 'sy-why', title: '為什麼對到這個系統' }, card.evidence));
}

// 規劃中的系統（還沒登記中央 IAM）才有的區塊：怎麼轉成正式系統、對應到已登記的正式系統、刪除。
//   登記中央 IAM 時代號跟預定代號一樣：系統會自動轉成正式系統（稱呼與卡片都保留）；代號不同或當初沒填，用這裡對應。
//   planned＝{ targets: [{ clientId, name }…]（已登記的正式系統）, link(targetId), remove() }
function plannedBlock(system, planned) {
  const select = h('select', { class: 'input', 'aria-label': '對應到哪個正式系統' },
    h('option', { value: '' }, '選擇正式系統…'),
    planned.targets.map((target) => h('option', { value: target.clientId }, `${target.name}（${target.clientId}）`)));
  const link = h('button', { class: 'btn sm', type: 'button', onClick: () => { if (select.value) planned.link(select.value); else toast('先選一個正式系統'); } }, icon('sync'), '對應到這個正式系統');
  return block('規劃中的系統', '還沒登記中央 IAM',
    note(system.codePlaceholder ? '預定代號：還沒指定。系統登記到中央 IAM 之後，在下面對應到那個正式系統。'
      : `預定代號：${system.clientId}。中央 IAM 登記了同一個代號，會自動轉成正式系統（稱呼與卡片都保留）；登記的代號不一樣，在下面對應。`),
    h('div', { class: 'sy-planned-link' }, select, link),
    note('對應之後，這個規劃中的系統的名稱與稱呼會併入那個正式系統，規劃中的這一筆移除；卡片與代辦事項都不受影響。'),
    h('div', { class: 'sy-planned-remove' },
      h('button', { class: 'btn sm', type: 'button', onClick: () => planned.remove() }, icon('x'), '刪除這個規劃中的系統'),
      h('span', { class: 'rp-note' }, '建錯時用；卡片與代辦事項不受影響，之後可以用同一個代號重新建立。')));
}

export function locateBlocks(system, { onSave, history, planned = null }) {
  const { aliases, todo } = system.progress;
  const { defaults, custom } = aliases;
  const input = h('input', { class: 'input', type: 'text', maxlength: 30, placeholder: '新增稱呼，例如卡片標題裡的叫法', 'aria-label': '新增稱呼' });
  const add = () => {
    const value = input.value.trim();
    if (value && !defaults.concat(custom).some((name) => name.toLowerCase() === value.toLowerCase())) onSave([...custom, value]);
    else if (value) toast('這個稱呼已經有了');
  };
  input.addEventListener('keydown', (event) => { if (isSubmitEnter(event)) { event.preventDefault(); add(); } });

  const names = h('div', { class: 'sy-aliases' },
    defaults.map((name) => h('span', { class: 'sy-alias', title: '預設稱呼（來自系統名稱，不能移除）' }, name)),
    custom.map((name) => h('span', { class: 'sy-alias custom' }, name,
      h('button', { type: 'button', title: '移除', 'aria-label': `移除稱呼 ${name}`, disabled: system.archived, onClick: () => onSave(custom.filter((item) => item !== name)) }, icon('x')))));

  const cards = [...todo.open.map((card) => cardRow(card, 'open')), ...todo.done.map((card) => cardRow(card, 'done'))];
  const hidden = todo.openCount - todo.open.length;
  const summary = `進行中 ${todo.openCount} 張${hidden > 0 ? `（只列最近 ${todo.open.length} 張）` : ''}　·　最近 30 天完成 ${todo.doneCount} 張`;
  const members = [...new Set(todo.open.flatMap((card) => card.members))];

  return [
    note('把開發版的卡片對到這個系統：沒有對上的卡片，不會算進這個系統的進度。'),
    planned ? plannedBlock(system, planned) : null,
    block('稱呼', '卡片標題或標籤出現這些字就算（英文要是完整的單字），不比對內文與留言',
      h('div', { class: 'sy-alias-panel' }, names,
        system.archived ? note('已封存的系統不能修改稱呼。')
          : h('div', { class: 'sy-alias-add' }, input, h('button', { class: 'btn sm', type: 'button', onClick: add }, icon('plus'), '加入')))),
    block('定位到的卡片', summary,
      cards.length ? h('ul', { class: 'sy-cards' }, cards)
        : note('目前沒有對到任何卡片。到上面加上卡片標題裡的叫法，或在卡片上貼上這個系統名稱的標籤。'),
      members.length ? h('div', { class: 'sy-people-row' }, h('span', null, '進行中卡片的成員'), h('span', { class: 'sy-people' }, members.slice(0, 8).map((username) => avatarEl(username, system.people[username] || username)))) : null),
    block('變更紀錄', '誰什麼時候改過稱呼、系統什麼時候出現或封存（只增不改）', history.el),
  ];
}
