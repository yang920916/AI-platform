// 留言與活動的編輯器「取消」：沒寫東西直接收起來；寫了字先問「尚未儲存，確定要放棄嗎？」，選「繼續編輯」留著、選「放棄」才丟掉。
// 重點還有焦點：新留言展開前的單行輸入框跟展開後的編輯器 key 不一樣，取消／儲存之後焦點不會被還給單行輸入框（它一拿到焦點就又展開）。
// 跑的是真正的 card-feed.js、card-context.js、dialog.js、markdown-editor.js（只有 DOM 與 fetch 是最小的替身）。
import { all } from './report_dom_shim.mjs';

const calls = [];
globalThis.fetch = async (url, init = {}) => {
  calls.push({ method: init.method || 'GET', url: String(url), body: init.body ? JSON.parse(init.body) : null });
  return { ok: true, status: 200, json: async () => ({ id: 5, comments: [], activities: [], checklists: [], attachments: [] }) };
};
// confirmDialog 把視窗接在 document.body 上：這裡收下來，讓測試按「繼續編輯」「放棄」
const dialogs = [];
globalThis.document.body = { append: (node) => { dialogs.push(node); node.remove = () => { dialogs.splice(dialogs.indexOf(node), 1); }; } };
globalThis.document.activeElement = null;
globalThis.document.removeEventListener = () => {};
globalThis.document.getElementById = () => ({ append: (el) => { el.remove = () => {}; } });
globalThis.location = { pathname: '/', search: '' };

// 假 DOM 的 textContent 只有讀，markdown-editor.js 會寫它（即時預覽的開關文字）：補上寫的那一半
const elementProto = Object.getPrototypeOf(globalThis.document.createElement('div'));
const textDescriptor = Object.getOwnPropertyDescriptor(elementProto, 'textContent');
Object.defineProperty(elementProto, 'textContent', {
  get: textDescriptor.get, configurable: true,
  set(value) { this.childNodes.length = 0; this.append(String(value)); },
});

elementProto.focus = () => {};
elementProto.querySelectorAll = () => []; // 留言內容轉成 HTML 後，card-feed 會找裡面的 @ 提及 // 假 DOM 沒有 focus：編輯器與確認視窗都會呼叫
const { feedSection } = await import('./card-feed.js');
const { ui, setHandlers, resetDrafts, editingFocusKey } = await import('./card-context.js');
const { state } = await import('./store.js');

const byClass = (root, name) => all(root).filter((node) => node.className.split(/\s+/).includes(name));
const buttons = (root) => all(root).filter((node) => node.localName === 'button');
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
const out = {};
let renders = 0;
setHandlers(() => { renders += 1; }, () => { out.cardClosed = true; });

state.me = { username: 'boss', name: '王主管', canEdit: true, reactionEmojis: [] };
state.card = { id: 5, comments: [], activities: [] };
const feed = () => feedSection(state.card);
const cancelButton = (root) => buttons(root).find((button) => button.textContent === '取消');
const dialogButtons = () => buttons(dialogs[0]);
const clickDialog = async (label) => { dialogButtons().find((button) => button.textContent === label).listeners.get('click')[0](); await tick(); };

// ── 收起來的單行輸入框：key 跟編輯器不一樣；點進去（取得焦點）才展開 ──
resetDrafts();
const closedBox = all(feed()).find((node) => node.localName === 'textarea');
out.closed = { key: closedBox.attrs.get('data-focus-key'), editingKey: editingFocusKey() };
closedBox.listeners.get('focus')[0]();
out.opened = { commentOpen: ui.commentOpen, editingKey: editingFocusKey(), renders };

// ── 展開了還沒寫東西：取消直接收起來，不問 ──
let root = feed();
const rendersBeforeEmpty = renders;
cancelButton(root).listeners.get('click')[0]();
await tick();
out.emptyCancel = { asked: dialogs.length, commentOpen: ui.commentOpen, rendered: renders - rendersBeforeEmpty, editingKey: editingFocusKey() };

// ── 寫了字：取消會先問；選「繼續編輯」什麼都不變 ──
ui.commentOpen = true;
ui.commentDraft = '還沒寫完的留言';
root = feed();
cancelButton(root).listeners.get('click')[0]();
await tick();
out.asked = { dialogs: dialogs.length, title: dialogs[0] ? all(dialogs[0]).find((node) => node.localName === 'h2').textContent : null, buttons: dialogs[0] ? dialogButtons().map((button) => button.textContent) : [] };
const rendersBeforeKeep = renders;
await clickDialog('繼續編輯');
out.keepEditing = { dialogs: dialogs.length, commentOpen: ui.commentOpen, draft: ui.commentDraft, rendered: renders - rendersBeforeKeep };

// ── 選「放棄」才丟掉草稿、收起來 ──
cancelButton(feed()).listeners.get('click')[0]();
await tick();
await clickDialog('放棄');
out.discard = { dialogs: dialogs.length, commentOpen: ui.commentOpen, draft: ui.commentDraft, editingKey: editingFocusKey() };

// ── 只有空白也算沒寫 ──
ui.commentOpen = true;
ui.commentDraft = '   \n ';
cancelButton(feed()).listeners.get('click')[0]();
await tick();
out.blankOnly = { asked: dialogs.length, commentOpen: ui.commentOpen };

// ── 儲存：之後也收起來（焦點不會還給單行輸入框）──
ui.commentOpen = true;
ui.commentDraft = '新留言';
buttons(feed()).find((button) => button.textContent === '儲存').listeners.get('click')[0]();
await tick();
await tick();
out.save = { commentOpen: ui.commentOpen, draft: ui.commentDraft, posted: calls.filter((call) => call.method === 'POST').map((call) => [call.url, call.body]), editingKey: editingFocusKey() };

// ── 回覆框：同樣的規則 ──
state.card = { id: 5, comments: [{ id: 7, parentId: null, authorUsername: 'boss', authorName: '王主管', body: '舊留言', createdAt: '2026-11-23T01:00:00Z', editedAt: null, reactions: [] }], activities: [] };
resetDrafts();
ui.replyingTo = 7;
ui.replyDraft = '回覆到一半';
const replyCancel = () => buttons(feed()).filter((button) => button.textContent === '取消').pop();
replyCancel().listeners.get('click')[0]();
await tick();
out.replyAsked = { dialogs: dialogs.length, replyingTo: ui.replyingTo, draft: ui.replyDraft };
await clickDialog('放棄');
out.replyDiscard = { replyingTo: ui.replyingTo, draft: ui.replyDraft };
ui.replyingTo = 7;
ui.replyDraft = '';
replyCancel().listeners.get('click')[0]();
await tick();
out.replyEmpty = { asked: dialogs.length, replyingTo: ui.replyingTo };

// ── 編輯自己的留言：沒改就直接取消，改了才問 ──
resetDrafts();
ui.editingComment = 7;
ui.commentEditDraft = '舊留言';
buttons(feed()).filter((button) => button.textContent === '取消').pop().listeners.get('click')[0]();
await tick();
out.editUnchanged = { asked: dialogs.length, editing: ui.editingComment };
ui.editingComment = 7;
ui.commentEditDraft = '舊留言，改了一半';
buttons(feed()).filter((button) => button.textContent === '取消').pop().listeners.get('click')[0]();
await tick();
out.editChanged = { asked: dialogs.length, editing: ui.editingComment };
await clickDialog('放棄');
out.editDiscard = { editing: ui.editingComment };

// ── Esc：寫了字先問（就算畫面重畫過、編輯器是用草稿重新蓋的）；什麼都沒寫才直接關掉卡片 ──
state.card = { id: 5, comments: [], activities: [] };
resetDrafts();
const editorBox = () => all(feed()).find((node) => node.localName === 'textarea' && node.className.split(/\s+/).includes('md-input'));
const press = (node) => node.listeners.get('keydown')[0]({ key: 'Escape', ctrlKey: false, metaKey: false, stopPropagation() {}, preventDefault() {} });
ui.commentOpen = true;
ui.commentDraft = '重畫過之後才按 Esc';
out.cardClosed = false;
press(editorBox());
await tick();
out.escWithText = { asked: dialogs.length, cardClosed: out.cardClosed, commentOpen: ui.commentOpen };
await clickDialog('繼續編輯');
ui.commentDraft = '';
press(editorBox());
await tick();
out.escEmpty = { asked: dialogs.length, cardClosed: out.cardClosed };

console.log(JSON.stringify(out));
