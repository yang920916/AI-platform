import { all } from './report_dom_shim.mjs';
import { pendingTotal, reportDoc, usedRefs } from './report-doc.js';

const content = {
  summary: { text: '<script>alert(1)</script>', refs: ['C1'], confirm: true },
  highlights: [{ number: '3', label: '項成果', refs: ['C1'], confirm: false }],
  axes: [
    { axis: '新系統與流程改善', progress: '完成第一版\n完成驗證', next: '', status: '驗證中', refs: ['C1'], confirm: false },
    { axis: '資訊安全', progress: '', next: '', status: '待確認', refs: [], confirm: true }, // 舊版草稿留下的空列
  ],
  systems: [{ name: 'TODO', progress: '完成草稿', next: '', refs: ['C1'], confirm: false }], // 舊版草稿沒有 state
  nextMonth: [{ axis: '新系統與流程改善', plan: '上線', refs: ['C1'], confirm: false }],
  pending: [{ text: '確認格式', refs: [], confirm: false }],
  closing: { text: '方向不變', refs: ['C1'], confirm: false },
};
const facts = {
  C1: {
    ref: 'C1', cardId: 1, boardId: 1, exists: true, title: '<img src=x onerror=alert(1)>', boardTitle: '開發紀錄', listTitle: '開發', state: '進行中', members: ['王小明'],
    description: '卡片說明', stats: { comments: 1, itemsDone: 0, done: false, records: 1 },
    lines: ['11/12 王小明 留言：</div><script>alert(2)</script>'],
  },
  C2: {
    ref: 'C2', cardId: 2, boardId: 1, exists: true, title: '只有計畫的卡片', boardTitle: '開發紀錄', listTitle: '開發', state: '進行中', members: [],
    description: '', stats: { comments: 2, itemsDone: 0, done: false, records: 2 }, lines: ['11/3 阿需 留言：預計 12 月開始', '11/4 阿需 留言：還沒動工'],
  },
  C3: { ref: 'C3', cardId: 3, boardId: 1, exists: true, title: '只有逾期的卡片', boardTitle: '開發紀錄', listTitle: '', state: '進行中', members: [], description: '', stats: { comments: 0, itemsDone: 0, done: false, records: 0 }, lines: ['到期日 2026-11-01（整理當下已逾期）'] },
};
const changes = [];
const root = reportDoc({
  content, facts, axes: ['新系統與流程改善', '資訊安全', 'AI 使用效益量化'], systems: ['TODO'], title: '115 年 11 月數位轉型專案小組工作月報（草稿）', month: 11, nextMonth: 12,
  onChange: () => changes.push(true),
});

const find = (predicate) => all(root).find(predicate);
const text = (node) => node.textContent;
const out = {};

// 一開始：只是讀（沒有任何輸入框），舊版草稿留下的空主軸列不顯示
out.initialInputs = all(root).filter((node) => ['textarea', 'input'].includes(node.localName)).length;
out.axisRows = all(root).filter((node) => node.className.startsWith('rd-block axis')).length;
out.bulletLines = all(root).filter((node) => node.className === 'rd-bullets').map(text);
out.unusedChips = all(root).filter((node) => node.className === 'rd-chip').map(text);
out.pendingTotal = pendingTotal(content);
out.used = [...usedRefs(content)];
out.todoList = all(root).filter((node) => node.className === 'rd-todo-btn').map(text);
const unlistedBox = all(root).find((node) => node.className === 'rd-unlisted');
out.unlisted = all(unlistedBox).filter((node) => node.localName === 'details' && node.className === 'rd-fact')
  .map((node) => `${text(all(node).find((inner) => inner.className === 'rd-fact-head').childNodes[0])}|${text(all(node).find((inner) => inner.className === 'rd-fact-count'))}|${node.attrs.has('open') ? 'open' : 'closed'}`);
out.sideHint = text(all(root).find((node) => node.className === 'rd-side')).includes('點一下左邊的任何一段');

// 點一下摘要：變成可以修改，右邊出現依據
find((node) => node.className.startsWith('rd-block summary')).dispatch('click');
const summary = find((node) => node.localName === 'textarea' && node.value.includes('<script>'));
out.selectedBlocks = all(root).filter((node) => node.className.includes(' sel')).length;
out.html = root.outerHTML; // 這時右邊展開著卡片與留言（含惡意字串）
out.evidenceTitles = all(root).filter((node) => node.className === 'rd-fact-head').map(text);
summary.value = '人修改後的摘要';
summary.dispatch('input');
out.summary = content.summary.text;
out.changesAfterTyping = changes.length;
out.stillSameTextarea = find((node) => node.localName === 'textarea' && node.value === '人修改後的摘要') === summary; // 打字時不重畫

// 取消「待確認」：重畫、待確認清單清空
const box = find((node) => node.localName === 'input' && node.attrs.get('type') === 'checkbox');
box.checked = false;
box.dispatch('change');
out.pendingAfterClear = pendingTotal(content);
out.confirm = content.summary.confirm;

// 新增系統：多一列、而且直接進入修改
find((node) => node.localName === 'button' && text(node).includes('新增系統')).dispatch('click');
out.systems = content.systems.length;
out.newSystemSelected = all(root).some((node) => node.className.includes(' sel') && node.className.includes('system'));

// 沒完成事項的主軸：點一下 chip 新增
find((node) => node.className === 'rd-chip' && text(node).includes('資訊安全')).dispatch('click');
out.axesAfterChip = content.axes.length;

// 刪除這一列
find((node) => node.localName === 'button' && text(node).includes('刪除這一列')).dispatch('click');
out.axesAfterRemove = content.axes.length;

// 沒有依據的段落：右邊明說
find((node) => node.className.startsWith('rd-block pending')).dispatch('click');
out.pendingNote = text(all(root).find((node) => node.className === 'rd-side')).includes('沒有對應的卡片');

process.stdout.write(JSON.stringify(out));
