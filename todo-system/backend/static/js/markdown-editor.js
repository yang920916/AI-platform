// Markdown 編輯器：描述與留言共用。工具列（粗體、斜體、標題、清單、待辦、引用、程式碼、連結、表格…）、
// 編輯／預覽切換、即時預覽（邊打字邊在下方看排好版的樣子，可關）、語法說明，以及寫清單時的小幫手（Enter 自動接續、Tab／Shift+Tab 縮排）。
// 內容本身就是純文字的 Markdown，存到伺服器的也是原文；畫出來由 md.js 負責（全程 DOM、不會執行輸入的 HTML）。
// 即時預覽只是在文字框「旁邊」多畫一塊，完全不碰文字框本身（不改內容、不搶游標、不影響輸入法選字）。
import { requestClose, ui } from './card-context.js';
import { h } from './dom.js';
import { icon } from './icons.js';
import { isImeEvent } from './ime.js';
import { createMentionPicker } from './mention-picker.js';
import { render } from './md.js';
import { openPopover } from './popover.js';

// ── 即時預覽的開關（記在這台瀏覽器，描述與留言共用；預設開）──

const LIVE_KEY = 'todo-md-live';
const LIVE_EVENT = 'md-live-change';
const LIVE_DELAY_MS = 80; // 停手一下才重畫，連續打字不會每個字都重畫

function liveEnabled() {
  try { return localStorage.getItem(LIVE_KEY) !== '0'; } catch { return true; }
}

function setLiveEnabled(on) {
  try { localStorage.setItem(LIVE_KEY, on ? '1' : '0'); } catch { /* 隱私模式存不了就只在這次開著的頁面生效 */ }
  document.dispatchEvent(new Event(LIVE_EVENT));
}

// ── 對 textarea 的編輯動作（每個動作回傳新的 { value, start, end }，由 apply 寫回並通知 input 事件）──

function apply(textarea, change) {
  textarea.value = change.value;
  textarea.setSelectionRange(change.start, change.end);
  textarea.focus();
  textarea.dispatchEvent(new Event('input', { bubbles: true }));
}

function lineRange(value, start, end) {
  const from = value.lastIndexOf('\n', start - 1) + 1;
  const next = value.indexOf('\n', end);
  return [from, next === -1 ? value.length : next];
}

// 選取的文字前後加上記號（再按一次就拿掉）；沒有選取時放一段範例文字並選起來，方便直接蓋掉。
export function wrapSelection(value, start, end, before, after, sample) {
  const selected = value.slice(start, end);
  if (selected && value.slice(start - before.length, start) === before && value.slice(end, end + after.length) === after) {
    return { value: value.slice(0, start - before.length) + selected + value.slice(end + after.length), start: start - before.length, end: end - before.length };
  }
  if (selected.startsWith(before) && selected.endsWith(after) && selected.length >= before.length + after.length) {
    const inner = selected.slice(before.length, selected.length - after.length);
    return { value: value.slice(0, start) + inner + value.slice(end), start, end: start + inner.length };
  }
  const text = selected || sample;
  return { value: value.slice(0, start) + before + text + after + value.slice(end), start: start + before.length, end: start + before.length + text.length };
}

// 每一行前面加上記號（全部都已經有就拿掉）；makePrefix(index) 讓有序清單可以編號。
export function toggleLinePrefix(value, start, end, makePrefix, pattern) {
  const [from, to] = lineRange(value, start, end);
  const lines = value.slice(from, to).split('\n');
  const all = lines.every((line) => pattern.test(line));
  const next = lines.map((line, index) => (all ? line.replace(pattern, '') : `${makePrefix(index)}${line.replace(pattern, '')}`));
  const text = next.join('\n');
  return { value: value.slice(0, from) + text + value.slice(to), start: from, end: from + text.length };
}

function insertBlock(value, start, end, block) {
  const before = value.slice(0, start);
  const after = value.slice(end);
  const lead = before && !before.endsWith('\n\n') ? (before.endsWith('\n') ? '\n' : '\n\n') : '';
  const tail = after && !after.startsWith('\n') ? '\n\n' : '';
  const text = `${lead}${block}${tail}`;
  return { value: before + text + after, start: before.length + lead.length, end: before.length + lead.length + block.length };
}

const BULLET = /^(\s*)[-*+]\s+(?!\[[ xX]\]\s)/;
const NUMBERED = /^(\s*)\d+[.)]\s+/;
const TASK = /^(\s*)[-*+]\s+\[[ xX]\]\s+/;
const QUOTE = /^\s*>\s?/;
const HEADING = /^#{1,6}\s+/;
const LIST_MARKER = /^(\s*)([-*+]|\d+[.)])(\s+)(\[[ xX]\]\s+)?/;

const ACTIONS = {
  bold: (v, s, e) => wrapSelection(v, s, e, '**', '**', '粗體文字'),
  italic: (v, s, e) => wrapSelection(v, s, e, '*', '*', '斜體文字'),
  strike: (v, s, e) => wrapSelection(v, s, e, '~~', '~~', '刪除線文字'),
  code: (v, s, e) => (v.slice(s, e).includes('\n') ? insertBlock(v, s, e, `\`\`\`\n${v.slice(s, e)}\n\`\`\``) : wrapSelection(v, s, e, '`', '`', '程式碼')),
  heading: (v, s, e) => toggleLinePrefix(v, s, e, () => '## ', HEADING),
  bullet: (v, s, e) => toggleLinePrefix(v, s, e, () => '- ', BULLET),
  numbered: (v, s, e) => toggleLinePrefix(v, s, e, (index) => `${index + 1}. `, NUMBERED),
  task: (v, s, e) => toggleLinePrefix(v, s, e, () => '- [ ] ', TASK),
  quote: (v, s, e) => toggleLinePrefix(v, s, e, () => '> ', QUOTE),
  link: (v, s, e) => {
    const selected = v.slice(s, e);
    if (/^https?:\/\//.test(selected)) return { value: `${v.slice(0, s)}[連結文字](${selected})${v.slice(e)}`, start: s + 1, end: s + 5 };
    const label = selected || '連結文字';
    const value = `${v.slice(0, s)}[${label}](https://)${v.slice(e)}`;
    const urlStart = s + label.length + 3;
    return { value, start: urlStart, end: urlStart + 8 };
  },
  table: (v, s, e) => insertBlock(v, s, e, '| 欄位 1 | 欄位 2 |\n| --- | --- |\n| 內容 | 內容 |'),
  rule: (v, s, e) => insertBlock(v, s, e, '---'),
};

// Enter：在清單項目上按，自動接續下一個項目（有序清單自動加一、待辦接續成未完成）；空的項目再按一次就結束清單。
export function continueList(value, start, end) {
  if (start !== end) return null;
  const [from, to] = lineRange(value, start, end);
  if (start !== to) return null; // 游標在行中間時照一般換行處理
  const line = value.slice(from, to);
  const match = LIST_MARKER.exec(line);
  if (!match) return null;
  const rest = line.slice(match[0].length);
  if (!rest.trim()) {
    return { value: value.slice(0, from) + value.slice(to), start: from, end: from };
  }
  const ordered = /\d/.test(match[2]);
  const marker = ordered ? `${Number.parseInt(match[2], 10) + 1}${match[2].slice(-1)}` : match[2];
  const insert = `\n${match[1]}${marker}${match[3]}${match[4] ? '[ ] ' : ''}`;
  return { value: value.slice(0, start) + insert + value.slice(end), start: start + insert.length, end: start + insert.length };
}

// Tab／Shift+Tab：選取範圍裡的清單項目往內／往外縮兩格（不是清單就回傳 null，維持瀏覽器原本的 Tab 行為）。
export function indentList(value, start, end, outdent) {
  const [from, to] = lineRange(value, start, end);
  const lines = value.slice(from, to).split('\n');
  if (!lines.every((line) => LIST_MARKER.test(line))) return null;
  const next = lines.map((line) => (outdent ? line.replace(/^ {1,2}/, '') : `  ${line}`));
  const text = next.join('\n');
  const delta = text.length - (to - from);
  const first = outdent ? next[0].length - lines[0].length : 2;
  return { value: value.slice(0, from) + text + value.slice(to), start: Math.max(from, start + first), end: end + delta };
}

// ── 語法說明 ────────────────────────────────────────────────────────────

const CHEATSHEET = [
  ['**粗體**', '*斜體*', '~~刪除線~~'],
  ['`程式碼`', '[文字](https://example.com)'],
  ['## 標題（1～6 個 #）'],
  ['- 項目\n  - 子項目（縮排兩格）'],
  ['1. 第一\n2. 第二'],
  ['- [ ] 待辦\n- [x] 完成'],
  ['> 引用'],
  ['| 欄位 | 欄位 |\n| --- | --- |\n| 內容 | 內容 |'],
  ['---'],
];

function openHelp(anchor) {
  openPopover(anchor, 'Markdown 語法', (el) => {
    el.append(
      h('div', { class: 'md-help' }, CHEATSHEET.map((samples) => h('div', { class: 'md-help-row' },
        h('code', null, samples.join('\n')), h('div', { class: 'md-help-result' }, render(samples.join('\n'))))),
      h('p', { class: 'muted', style: { margin: '10px 2px 0', fontSize: '12px', lineHeight: 1.6 } },
        '空一行是新的段落；一般換行會保留。要寫 * 或 ` 本身，前面加 \\（例如 \\*）。圖片不會載入，只會顯示成連結。')));
  }, { width: 380 });
}

// ── 編輯器 ──────────────────────────────────────────────────────────────

const TOOLS = [
  ['bold', '粗體（Ctrl／⌘+B）', () => h('b', null, 'B')],
  ['italic', '斜體（Ctrl／⌘+I）', () => h('i', null, 'I')],
  ['strike', '刪除線', () => h('s', null, 'S')],
  ['heading', '標題', () => 'H'],
  ['bullet', '項目清單', () => '•'],
  ['numbered', '編號清單', () => '1.'],
  ['task', '待辦清單（- [ ]）', () => '☑'],
  ['quote', '引用', () => '❝'],
  ['code', '程式碼', () => '</>'],
  ['link', '連結（Ctrl／⌘+K）', () => icon('link')],
  ['table', '表格', () => '▦'],
  ['rule', '分隔線', () => '—'],
];

// 在游標處插入「@」並開始選同事（前面不是空白就先補一個空白，@ 才認得出來）。
const startMention = (v, s, e) => {
  const lead = s > 0 && !/\s/.test(v[s - 1]) ? ' ' : '';
  const caret = s + lead.length + 1;
  return { value: `${v.slice(0, s)}${lead}@${v.slice(e)}`, start: caret, end: caret };
};

// mentions＝允許用 @ 提及同事（留言用；描述不用）。
// isDirty（選填）：有沒有尚未儲存的內容；沒給就拿「文字跟一開始給的 value 不一樣」當作有。重畫會用目前的草稿重蓋編輯器，
// 所以草稿已經打了字、重畫後 value 就等於草稿，這時要用 isDirty 才知道還有沒存的字，Esc 才不會把整張卡片連同草稿關掉。
export function markdownEditor({ value = '', placeholder = '', rows = 8, maxLength, focusKey, onInput, onSubmit, onCancel, isDirty = null, mentions = false }) {
  const preview = h('div', { class: 'md-preview', hidden: true });
  let picker = null;
  const textarea = h('textarea', {
    class: 'textarea md-input', rows, maxlength: maxLength, placeholder, 'data-focus-key': focusKey, spellcheck: 'false',
    onInput: (event) => { if (onInput) onInput(event.target.value); if (picker) picker.update(); },
    onKeydown: (event) => {
      if (picker && picker.handleKey(event)) return;
      const mod = event.ctrlKey || event.metaKey;
      const run = (action) => { event.preventDefault(); apply(textarea, action(textarea.value, textarea.selectionStart, textarea.selectionEnd)); };
      if (mod && event.key === 'Enter') { event.preventDefault(); if (onSubmit) onSubmit(); return; }
      if (event.key === 'Escape') {
        event.stopPropagation();
        event.preventDefault(); // 這次 Esc 由編輯器處理，不要同時讓瀏覽器退出全螢幕
        // 什麼都沒改（空的新留言、沒動過的描述）：Esc 直接關閉卡片；已經打了字：先取消這次編輯。
        const dirty = isDirty ? isDirty() : textarea.value !== value;
        if (!dirty) requestClose(); else if (onCancel) onCancel();
        return;
      }
      if (mod && !event.shiftKey && !event.altKey) {
        const shortcut = { b: ACTIONS.bold, i: ACTIONS.italic, k: ACTIONS.link }[event.key.toLowerCase()];
        if (shortcut) { run(shortcut); return; }
      }
      if (isImeEvent(event)) return; // 注音／拼音選字中（含 Safari 剛選完字的那一下），Enter 是在選字，不是換行或接續清單
      if (event.key === 'Enter' && !event.shiftKey && !mod && !event.altKey) {
        const next = continueList(textarea.value, textarea.selectionStart, textarea.selectionEnd);
        if (next) { event.preventDefault(); apply(textarea, next); }
      } else if (event.key === 'Tab' && !mod && !event.altKey) {
        const next = indentList(textarea.value, textarea.selectionStart, textarea.selectionEnd, event.shiftKey);
        if (next) { event.preventDefault(); apply(textarea, next); }
      }
    },
  });
  textarea.value = value;
  if (mentions) picker = createMentionPicker(textarea);

  const toolButtons = TOOLS.map(([name, title, label]) => h('button', {
    class: 'md-tool', type: 'button', title, 'aria-label': title,
    // 按工具列時不要讓文字框先失去焦點（選取範圍要留著）。
    onMousedown: (event) => event.preventDefault(),
    onClick: () => apply(textarea, ACTIONS[name](textarea.value, textarea.selectionStart, textarea.selectionEnd)),
  }, label()));
  const helpButton = h('button', { class: 'md-tool', type: 'button', title: 'Markdown 語法說明', 'aria-label': 'Markdown 語法說明', onMousedown: (event) => event.preventDefault(), onClick: (event) => openHelp(event.currentTarget) }, '?');
  const mentionButton = mentions
    ? h('button', {
      class: 'md-tool', type: 'button', title: '提及同事（輸入 @）', 'aria-label': '提及同事',
      onMousedown: (event) => event.preventDefault(),
      onClick: () => apply(textarea, startMention(textarea.value, textarea.selectionStart, textarea.selectionEnd)),
    }, icon('at'))
    : null;
  const tools = h('div', { class: 'md-tools' }, toolButtons, mentionButton, helpButton);

  // 即時預覽：文字框下面多一塊，邊打邊用同一個渲染器（md.js）畫出來，所以打 `- 項目` 當下就看到圓點。
  // 沒有內容、或正在看整頁預覽（文字框被收起來）、或使用者關掉時不顯示。
  const liveBody = h('div', { class: 'md-live-body' });
  const live = h('div', { class: 'md-live', hidden: true, role: 'group', 'aria-label': '即時預覽' }, h('div', { class: 'md-live-label' }, '即時預覽'), liveBody);
  const liveToggle = h('button', {
    class: 'md-live-toggle', type: 'button', title: '邊打字邊在下方看排好版的樣子',
    onMousedown: (event) => event.preventDefault(), // 按它時文字框不要失去焦點
    onClick: () => setLiveEnabled(!liveEnabled()),
  });
  let liveTimer = null;
  function updateLive() {
    const show = liveEnabled() && !textarea.hidden && textarea.value.trim() !== '';
    live.hidden = !show;
    if (show) liveBody.replaceChildren(render(textarea.value));
  }
  function syncLiveToggle() {
    const on = liveEnabled();
    liveToggle.setAttribute('aria-pressed', String(on));
    liveToggle.textContent = on ? '即時預覽：開' : '即時預覽：關';
  }
  textarea.addEventListener('input', () => { clearTimeout(liveTimer); liveTimer = setTimeout(updateLive, LIVE_DELAY_MS); });
  const onLiveChange = () => {
    if (!el.isConnected) { document.removeEventListener(LIVE_EVENT, onLiveChange); return; } // 這個編輯器已經被換掉了
    syncLiveToggle();
    updateLive();
  };
  document.addEventListener(LIVE_EVENT, onLiveChange);

  const editTab = h('button', { class: 'md-tab', type: 'button', onClick: () => setPreview(false) }, '編輯');
  const previewTab = h('button', { class: 'md-tab', type: 'button', onClick: () => setPreview(true) }, '預覽');

  function setPreview(on) {
    ui.mdPreview[focusKey] = on;
    textarea.hidden = on;
    preview.hidden = !on;
    if (picker) picker.close();
    tools.hidden = on;
    editTab.classList.toggle('active', !on);
    previewTab.classList.toggle('active', on);
    if (on) {
      preview.replaceChildren(textarea.value.trim() ? render(textarea.value) : h('p', { class: 'muted' }, '（還沒有內容）'));
    } else {
      textarea.focus();
    }
    updateLive();
  }

  const el = h('div', { class: 'md-editor' },
    h('div', { class: 'md-bar' }, h('div', { class: 'md-tabs', role: 'tablist' }, editTab, previewTab), tools),
    textarea, picker ? picker.el : null, preview, live,
    h('div', { class: 'md-foot' },
      h('span', null, mentions ? '支援 Markdown　・　輸入 @ 提及同事（會通知對方）　・　Ctrl／⌘+Enter 儲存' : '支援 Markdown　・　Ctrl／⌘+Enter 儲存'),
      liveToggle));
  syncLiveToggle();
  setPreview(Boolean(ui.mdPreview[focusKey]));
  if (!ui.mdPreview[focusKey]) { textarea.hidden = false; }
  return { el, textarea };
}
