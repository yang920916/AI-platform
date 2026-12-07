// 「系統設置」：這個系統放在哪、用哪個埠、前後端用什麼做的。全部唯讀，每一項都標示來源（哪個檔案、設定）；
// 不放任何密碼、金鑰、內網位址，也沒有部署按鈕。要改設定請改 compose.yaml、各系統的 README 與設定檔。
import { h } from './dom.js';
import { when } from './systems-format.js';
import { block, note } from './systems-ui.js';
import { toast } from './toast.js';

async function copy(value) {
  try {
    await navigator.clipboard.writeText(value);
    toast('已複製');
  } catch {
    toast('瀏覽器不讓我複製，請自己選取');
  }
}

function locationRow(row) {
  return h('li', { class: 'sy-kv-row', dataset: { key: row.key } },
    h('span', { class: 'sy-kv-label' }, row.label),
    h('code', { class: 'sy-kv-value' }, row.value),
    h('button', { class: 'btn sm sy-copy', type: 'button', 'aria-label': `複製${row.label}`, onClick: () => copy(row.value) }, '複製'),
    row.source ? h('span', { class: 'sy-kv-source' }, `來源：${row.source}`) : null);
}

function stackCard(group) {
  return h('section', { class: `sy-stack-card ${group.key}`, dataset: { stack: group.key } },
    h('div', { class: 'sy-stack-label' }, group.label),
    h('div', { class: 'sy-stack-main' }, group.main),
    group.items && group.items.length ? h('div', { class: 'sy-techs' }, group.items.map((item) => h('span', { class: 'sy-tech' }, item))) : null,
    group.note ? note(group.note) : null,
    group.source ? h('p', { class: 'sy-block-source' }, `來源：${group.source}`) : null);
}

export function setupBlocks(system) {
  const setup = system.setup;
  if (setup === undefined) return [block('系統設置', null, note('這個版本的系統板還沒有系統設置的資料。'))];
  if (setup.error) return [block('系統設置', null, note(`讀不到系統設置：${setup.error}。`))];
  if (!setup.locations.length && !setup.stack.length) {
    return [block('系統設置', null, note('這個系統不在這個 repo（獨立專案），沒有可以讀取的設定檔。'))];
  }
  const origin = setup.commit ? `讀自 Git HEAD ${setup.commit}${setup.readAt ? `（${when(setup.readAt)}）` : ''}` : null;
  return [
    block('位置與序號', origin, setup.locations.length ? h('ul', { class: 'sy-kv' }, setup.locations.map(locationRow)) : note('沒有可以顯示的位置資料。')),
    block('前後端內容', '依 requirements.txt、Dockerfile 與目錄內容整理', setup.stack.length ? h('div', { class: 'sy-stack' }, setup.stack.map(stackCard)) : note('沒有可以顯示的技術資料。')),
    note('只讀：這裡不放密碼、金鑰與內網位址，也沒有部署按鈕。'),
  ];
}
