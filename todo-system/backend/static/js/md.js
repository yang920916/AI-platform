// Markdown（GFM 常用子集）：標題 1–6 級、粗體／斜體／刪除線／行內程式碼、連結、清單（可巢狀、有序、待辦 - [ ] / - [x]）、
// 引用（可巢狀）、程式碼區塊、表格、分隔線、跳脫字元（\*）。描述與留言都用這個畫出來。
//
// 安全：全程用 DOM 節點與文字節點組出來，不經過 innerHTML，所以使用者輸入的內容不可能被當成 HTML 或腳本執行；
// 連結只接受 http／https／mailto，其他（例如 javascript:）一律當成普通文字。圖片不載入（內容安全政策本來就只允許本站圖片，
// 避免透過圖片網址外洩資料），改顯示成一個連結。
import { h } from './dom.js';

const MAX_DEPTH = 4; // 巢狀的格式與引用最多幾層，避免惡意輸入造成過深的遞迴

// 底線不當斜體／粗體：TODO_REQUEST_SYNC_KEY、__init__ 這類識別字很常見，不能被吃掉底線（要粗體請用 **）。
// 星號斜體要求開頭緊接文字（a * b * c 不算）。
const INLINE = /(\\[\\`*_{}[\]()#+\-.!~|>])|(`[^`\n]+`)|(!?\[[^\]\n]+\]\((?:https?:\/\/|mailto:)[^)\s]+\))|(\*\*[^\n]+?\*\*)|(~~[^\n]+?~~)|(https?:\/\/[^\s<>()]+)|(\*[^\s*][^*\n]*\*)|(@\[[^\]\n]{1,60}\]\(u:[A-Za-z0-9._@-]{1,100}\))/g;

function link(href, children) {
  let sameSite = false;
  try { sameSite = new URL(href).origin === globalThis.location?.origin; } catch { /* 無法辨識的網址沿用原讀法 */ }
  return h('a', sameSite ? { href } : { href, target: '_blank', rel: 'noopener noreferrer' }, children);
}

// 超長的一行（例如貼進來的壓縮資料）不做格式解析，直接當文字：避免行內規則在極端輸入下花太多時間。
const MAX_INLINE_LENGTH = 4000;

export function inline(text, depth = 0) {
  if (text.length > MAX_INLINE_LENGTH) return [text];
  const nodes = [];
  let last = 0;
  const nested = (value) => (depth < MAX_DEPTH ? inline(value, depth + 1) : [value]);
  for (const match of text.matchAll(INLINE)) {
    if (match.index > last) nodes.push(text.slice(last, match.index));
    const token = match[0];
    if (match[1]) nodes.push(token.slice(1));
    else if (match[2]) nodes.push(h('code', null, token.slice(1, -1)));
    else if (match[3]) {
      const image = token.startsWith('!');
      const body = image ? token.slice(1) : token;
      const split = body.indexOf('](');
      const label = body.slice(1, split);
      nodes.push(link(body.slice(split + 2, -1), image ? `圖片：${label}` : nested(label)));
    } else if (match[4]) nodes.push(h('strong', null, ...nested(token.slice(2, -2))));
    else if (match[5]) nodes.push(h('del', null, ...nested(token.slice(2, -2))));
    else if (match[6]) {
      // 句尾的標點不算網址的一部分。
      const url = token.replace(/[.,;:!?，。；：！？、]+$/u, '');
      nodes.push(link(url, url));
      if (url.length < token.length) nodes.push(token.slice(url.length));
    } else if (match[8]) {
      // @提及：@[姓名](u:帳號) 顯示成 @姓名（只有文字，帳號放在 data-user 讓畫面標出「提到我的」）。
      const split = token.indexOf('](u:');
      nodes.push(h('span', { class: 'mention', dataset: { user: token.slice(split + 4, -1) } }, `@${token.slice(2, split)}`));
    } else nodes.push(h('em', null, ...nested(token.slice(1, -1))));
    last = match.index + token.length;
  }
  if (last < text.length) nodes.push(text.slice(last));
  return nodes;
}

const LIST_ITEM = /^(\s*)([-*+•]|\d+[.)])\s+(.*)$/;
const TASK = /^\[([ xX])\]\s+(.*)$/;
const FENCE = /^(```|~~~)\s*([\w+#.-]*)\s*$/;
const HEADING = /^(#{1,6})\s+(.*?)(?:\s+#+)?\s*$/;
const RULE = /^ {0,3}([-*_])(?:\s*\1){2,}\s*$/;
const DELIMITER_ROW = /^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$/;

// 把一列表格切成儲存格（\| 是跳脫的直線，不切開，留給行內解析還原成 |）。
function splitRow(line) {
  let text = line.trim();
  if (text.startsWith('|')) text = text.slice(1);
  if (text.endsWith('|') && !text.endsWith('\\|')) text = text.slice(0, -1);
  const cells = [];
  let current = '';
  for (let i = 0; i < text.length; i += 1) {
    if (text[i] === '\\' && text[i + 1] === '|') { current += '\\|'; i += 1; } else if (text[i] === '|') { cells.push(current.trim()); current = ''; } else current += text[i];
  }
  cells.push(current.trim());
  return cells;
}

function alignment(cell) {
  const left = cell.startsWith(':');
  const right = cell.endsWith(':');
  if (left && right) return 'center';
  return right ? 'right' : left ? 'left' : '';
}

function table(header, delimiter, bodyLines) {
  const aligns = splitRow(delimiter).map(alignment);
  const cell = (tag, text, index) => h(tag, aligns[index] ? { style: { textAlign: aligns[index] } } : null, ...inline(text));
  const columns = aligns.length;
  const pad = (cells) => Array.from({ length: columns }, (_, index) => cells[index] || '');
  return h('div', { class: 'md-table' }, h('table', null,
    h('thead', null, h('tr', null, pad(splitRow(header)).map((text, index) => cell('th', text, index)))),
    h('tbody', null, bodyLines.map((line) => h('tr', null, pad(splitRow(line)).map((text, index) => cell('td', text, index)))))));
}

function parse(lines, depth) {
  const out = [];
  let paragraph = [];
  let lists = []; // 由外而內：{ indent, ordered, el, item }
  let afterBlank = false;
  let i = 0;

  const flushParagraph = () => {
    if (!paragraph.length) return;
    const p = h('p');
    paragraph.forEach((text, index) => {
      if (index) p.append(h('br'));
      p.append(...inline(text));
    });
    out.push(p);
    paragraph = [];
  };
  const closeLists = () => { lists = []; };
  const block = (node) => { flushParagraph(); closeLists(); out.push(node); };

  while (i < lines.length) {
    const line = lines[i];
    const fence = FENCE.exec(line);
    if (fence) {
      flushParagraph(); closeLists();
      const code = [];
      i += 1;
      while (i < lines.length && !lines[i].startsWith(fence[1])) code.push(lines[i++]);
      i += 1;
      out.push(h('pre', fence[2] ? { dataset: { lang: fence[2] } } : null, h('code', null, code.join('\n'))));
      continue;
    }
    if (!line.trim()) { flushParagraph(); afterBlank = true; i += 1; continue; }

    const heading = HEADING.exec(line);
    if (heading) { block(h(`h${heading[1].length}`, null, ...inline(heading[2]))); afterBlank = false; i += 1; continue; }
    if (RULE.test(line)) { block(h('hr')); afterBlank = false; i += 1; continue; }

    if (line.includes('|') && i + 1 < lines.length && DELIMITER_ROW.test(lines[i + 1]) && lines[i + 1].includes('-')
      && splitRow(lines[i + 1]).length === splitRow(line).length) {
      const body = [];
      let next = i + 2;
      while (next < lines.length && lines[next].trim() && lines[next].includes('|')) body.push(lines[next++]);
      block(table(line, lines[i + 1], body));
      afterBlank = false;
      i = next;
      continue;
    }

    if (/^\s{0,3}>/.test(line)) {
      const quoted = [];
      while (i < lines.length && /^\s{0,3}>/.test(lines[i])) quoted.push(lines[i++].replace(/^\s{0,3}>\s?/, ''));
      block(h('blockquote', null, ...(depth < MAX_DEPTH ? parse(quoted, depth + 1) : [h('p', null, quoted.join('\n'))])));
      afterBlank = false;
      continue;
    }

    const item = LIST_ITEM.exec(line);
    if (item) {
      flushParagraph();
      const indent = item[1].replace(/\t/g, '    ').length;
      const ordered = /\d/.test(item[2]);
      while (lists.length && lists[lists.length - 1].indent > indent) lists.pop();
      let top = lists[lists.length - 1];
      if (!top || top.indent < indent || top.ordered !== ordered) {
        if (top && top.indent === indent) lists.pop();
        const list = h(ordered ? 'ol' : 'ul');
        if (ordered && Number.parseInt(item[2], 10) !== 1) list.setAttribute('start', String(Number.parseInt(item[2], 10)));
        const parent = lists.length ? lists[lists.length - 1].item : null;
        if (parent) parent.append(list); else out.push(list);
        top = { indent, ordered, el: list, item: null };
        lists.push(top);
      }
      const task = TASK.exec(item[3]);
      const li = task
        ? h('li', { class: 'task' }, h('input', { type: 'checkbox', checked: task[1] !== ' ', disabled: true, 'aria-label': task[2] }), h('span', null, ...inline(task[2])))
        : h('li', null, ...inline(item[3]));
      top.el.append(li);
      top.item = li;
      afterBlank = false;
      i += 1;
      continue;
    }

    // 清單項目下面縮排的接續行（沒有空行隔開）算同一個項目的下一行。
    if (lists.length && !afterBlank && /^\s{2,}\S/.test(line)) {
      const current = lists[lists.length - 1].item;
      current.append(h('br'), ...inline(line.trim()));
      i += 1;
      continue;
    }

    closeLists();
    afterBlank = false;
    paragraph.push(line);
    i += 1;
  }
  flushParagraph();
  return out;
}

export function render(source) {
  const lines = String(source || '').replace(/\r\n?/g, '\n').split('\n');
  return h('div', { class: 'markdown' }, ...parse(lines, 0));
}
