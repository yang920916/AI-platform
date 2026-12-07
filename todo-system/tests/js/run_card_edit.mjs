// 卡片視窗裡待辦文字、清單名稱的編輯：跑的是真正的 card-checklists.js 與 card-context.js（只有 DOM 與 fetch 是最小的替身）。
// 重點：重畫後焦點要給「正在編輯的那一個」輸入框（用它自己的 key，不是畫面上第一個輸入框＝卡片標題）；編輯框沒改就收起來時，
// 只把這個編輯框換回文字、不重畫整個視窗（不然使用者正要點的別的勾選框會被換掉，這一下點擊就沒作用）；改了才送出儲存。
import { all } from './report_dom_shim.mjs';

const calls = [];
globalThis.fetch = async (url, init = {}) => {
  calls.push({ method: init.method || 'GET', url: String(url), body: init.body ? JSON.parse(init.body) : null });
  return { ok: true, status: 200, json: async () => ({ id: 5, checklists: [], attachments: [], comments: [], activities: [] }) };
};
globalThis.document.getElementById = () => ({ append: (el) => { el.remove = () => {}; } });
globalThis.location = { pathname: '/', search: '' };

const { checklistsSection } = await import('./card-checklists.js');
const { ui, editingFocusKey, setHandlers, resetDrafts } = await import('./card-context.js');
const { state } = await import('./store.js');

const text = (node) => node.textContent;
const byClass = (root, name) => all(root).filter((node) => node.className.split(/\s+/).includes(name));
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
const out = {};

state.me = { username: 'boss', name: '王主管', canEdit: true };
const card = { id: 5, checklists: [{ id: 1, title: '清單甲', items: [{ id: 11, text: '第一項', done: false }, { id: 12, text: '第二項', done: false }] }] };
state.card = card;
let renders = 0;
setHandlers(() => { renders += 1; }, () => {});

const build = () => checklistsSection(card)[0]; // 重畫：用目前的草稿狀態重新蓋一份清單
const itemRow = (section, id) => byClass(section, 'item')[id === 11 ? 0 : 1];
const editorOf = (section, id) => all(itemRow(section, id)).find((node) => node.localName === 'input' && node.className.includes('item-text'));
const staticOf = (section, id) => all(itemRow(section, id)).find((node) => node.localName === 'div' && node.className.includes('item-text'));
const keyOf = (node) => (node ? node.attrs.get('data-focus-key') : null);

// ── 點待辦文字：進入編輯，並且重畫一次 ──
let section = build();
staticOf(section, 11).listeners.get('click')[0]();
out.afterClick = { editingItem: ui.editingItem, draft: ui.itemDraft, renders, focusKey: editingFocusKey() };

// ── 重畫之後：編輯框有它自己的 key，焦點 key 就是它（不是標題的 "title"） ──
section = build();
const editor = editorOf(section, 11);
out.editor = { key: keyOf(editor), value: editor.value, otherRowIsStatic: Boolean(staticOf(section, 12) && !editorOf(section, 12)) };

// ── 沒改就失焦（例如去點另一個勾選框）：只把編輯框換回文字，不重畫整個視窗，也不送出任何請求 ──
const rendersBefore = renders;
const callsBefore = calls.length;
editor.listeners.get('blur')[0]();
await tick();
out.unchangedBlur = {
  rendersAfter: renders - rendersBefore, requests: calls.length - callsBefore, editingItem: ui.editingItem,
  rowHasEditor: Boolean(editorOf(section, 11)), rowText: staticOf(section, 11) ? text(staticOf(section, 11)) : null,
};
// 換回來的文字還是能再點一下進入編輯
const swapped = staticOf(section, 11);
if (swapped) swapped.listeners.get('click')[0]();
else { ui.editingItem = 11; ui.itemDraft = '第一項'; } // 沒有換回文字（舊行為）時，讓後面的步驟照樣跑，失敗訊息才指得到真正的原因
out.reopened = { hadText: Boolean(swapped), editingItem: ui.editingItem, renders: renders - rendersBefore };

// ── 改了字才送出儲存（儲存成功後才整個重畫） ──
section = build();
const changing = editorOf(section, 11);
changing.value = '第一項（改過）';
changing.listeners.get('input')[0]({ target: changing });
changing.listeners.get('blur')[0]();
await tick();
await tick();
const patch = calls.find((call) => call.method === 'PATCH' && call.url === '/api/items/11');
out.changedBlur = { patch: patch ? patch.body : null, editingItem: ui.editingItem };

// ── 清單名稱：同樣的規則 ──
resetDrafts();
section = build();
const titleOf = (root) => byClass(root, 'checklist-title')[0];
titleOf(section).listeners.get('click')[0]();
const afterTitleClick = { editingChecklist: ui.editingChecklist, focusKey: editingFocusKey() };
section = build();
const titleInput = all(titleOf(section)).find((node) => node.localName === 'input');
const titleRendersBefore = renders;
const titleCallsBefore = calls.length;
const titleKey = keyOf(titleInput);
titleInput.listeners.get('blur')[0]();
await tick();
out.title = {
  ...afterTitleClick, key: titleKey, rendersAfter: renders - titleRendersBefore, requests: calls.length - titleCallsBefore, editingChecklist: ui.editingChecklist,
  stillInput: Boolean(all(section).find((node) => node.localName === 'input' && keyOf(node) === 'cl-title-1')), text: text(byClass(section, 'checklist-title')[0]),
};

// ── 重畫後焦點給誰：正在編輯的那一個，永遠不會是卡片標題 ──
resetDrafts();
const keys = [];
keys.push(editingFocusKey());
ui.editingItem = 3; keys.push(editingFocusKey()); ui.editingItem = null;
ui.editingChecklist = 2; keys.push(editingFocusKey()); ui.editingChecklist = null;
ui.editingDesc = true; keys.push(editingFocusKey()); ui.editingDesc = false;
ui.replyingTo = 7; keys.push(editingFocusKey()); ui.replyingTo = null;
ui.editingComment = 9; keys.push(editingFocusKey()); ui.editingComment = null;
ui.editingItem = 4; ui.editingChecklist = 2; keys.push(editingFocusKey());
out.keys = keys;

console.log(JSON.stringify(out));
