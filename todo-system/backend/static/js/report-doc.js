// 月報底稿的「文件」畫面：左邊像一份真正的月報（一、本月執行摘要 … 六、階段性說明），平常只是讀，點一下某一段才變成可以修改；
// 右邊是審查區：選到的那一段是根據哪幾張卡片、哪幾則留言寫的（全部展開、不用再點開）、還標著「待確認」的段落清單、
// 以及「本月有紀錄卻沒有列入月報」的卡片（避免漏掉該寫的事）。月報只寫本月完成的事，沒有完成事項的主軸不會列出來。
// 所有文字都用 DOM 的文字節點與 value 設定（不經過 innerHTML）。
import { h } from './dom.js';
import { icon } from './icons.js';
import { isSubmitEnter } from './ime.js';

export const STATUS_CHOICES = ['執行中', '接續執行', '建置中', '持續執行', '準備中', '驗證中', '已完成', '待確認'];

// 右側審查區收合與否記在這個瀏覽器（讀寫失敗——隱私模式、被擋——就當作預設：展開）。
export const SIDE_COLLAPSED_KEY = 'todo-report-side-collapsed';
function readSideCollapsed() {
  try { return localStorage.getItem(SIDE_COLLAPSED_KEY) === '1'; } catch { return false; }
}
function writeSideCollapsed(collapsed) {
  try { localStorage.setItem(SIDE_COLLAPSED_KEY, collapsed ? '1' : '0'); } catch { /* 存不了就只在這次生效 */ }
}

// 依據的一行是「留言／回覆／完成待辦／標示完成」（進度與完成事項的來源）還是操作紀錄（移動、改到期日、改標題…）。
// 這些行是系統（report_facts.py）用固定格式寫的，所以可以直接判斷；判斷不出來的一律當操作紀錄——收在「其他紀錄」裡，不會被丟掉。
const KEY_LINE = /^\d{1,2}\/\d{1,2} (?:(?:\S+ )?(?:留言|回覆)(?:（已編輯）)?：|完成待辦（|(?:\S+ )?標示完成$)/;
export const isKeyLine = (text) => KEY_LINE.test(text);
const KEY_SHOWN = 5; // 每張卡片預設只顯示最近幾則留言／完成事項，更早的收在「較早的 N 則」
const TOOLBAR_MIN_CARDS = 3; // 卡片少、行數也少的時候不需要工具列
const TOOLBAR_MIN_LINES = 12;

const lines = (text) => String(text || '').split('\n').map((line) => line.trim()).filter(Boolean);
const hasAxisText = (item) => Boolean(item.progress || item.next); // 舊版草稿留下的空列（沒有內容的主軸）不算
const grow = (el) => { el.style.height = 'auto'; el.style.height = `${el.scrollHeight + 2}px`; };

// 可以標「待確認」的段落，順序跟文件上看到的一樣（一、亮點、二、三、四、六）——右邊的待確認清單照這個順序列，不會跳來跳去。
function flaggable(c) {
  return [c.summary, ...c.highlights, ...c.axes.filter(hasAxisText), ...c.systems, ...c.nextMonth, c.closing];
}

export function pendingTotal(c) {
  return flaggable(c).filter((item) => item.confirm).length;
}

export function usedRefs(c) {
  const refs = new Set();
  for (const item of [...flaggable(c), ...c.pending]) (item.refs || []).forEach((ref) => refs.add(ref));
  return refs;
}

// ctx: { content（正在修改的內容，直接改它）, facts, axes（設定的主軸）, systems（設定的系統）, title, month（數字）, nextMonth（數字）, onChange() }
export function reportDoc(ctx) {
  const c = ctx.content;
  const root = h('div', { class: 'rd' });
  let selected = null; // 正在修改的那一段（用物件本身比對）
  let focusTarget = null;
  let collapsed = readSideCollapsed(); // 右側審查區是否收起來（只剩一個帶「待確認」筆數的把手）
  let sideToggle = null; // 目前畫面上那顆收合／展開按鈕（切換之後把鍵盤焦點交給它）
  const registry = new Map(); // item → 畫面上的元素
  const inline = typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia('(max-width: 1100px)').matches;

  const changed = () => ctx.onChange();
  const redraw = () => { draw(); changed(); };

  function select(item) {
    if (selected === item) return;
    selected = item;
    draw();
    const el = registry.get(item);
    if (el && el.scrollIntoView) el.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }

  function done() {
    selected = null;
    draw();
  }

  // ── 欄位 ────────────────────────────────────────────────────────────────

  function field(tag, item, key, props = {}) {
    const el = h(tag, { class: tag === 'textarea' ? 'textarea rd-edit' : 'input rd-edit', ...props });
    el.value = item[key] ?? '';
    el.addEventListener('input', () => {
      item[key] = el.value;
      if (tag === 'textarea') grow(el);
      changed(); // 只更新上方的狀態列；不重畫文件，打到一半的游標與輸入法才不會被打斷
    });
    if (tag === 'textarea') queueMicrotask(() => grow(el));
    if (!focusTarget) focusTarget = el;
    return el;
  }

  const labeled = (text, control) => h('label', { class: 'rd-label' }, text, control);

  function statusSelect(item) {
    const el = h('select', { class: 'select rd-edit rd-status-select', 'aria-label': '狀態' }, STATUS_CHOICES.map((status) => h('option', { value: status }, status)));
    el.value = STATUS_CHOICES.includes(item.status) ? item.status : '待確認';
    el.addEventListener('change', () => { item.status = el.value; changed(); });
    return el;
  }

  function flagToggle(item) {
    const box = h('input', { type: 'checkbox' });
    box.checked = Boolean(item.confirm);
    const label = h('label', { class: `rd-flag${item.confirm ? ' on' : ''}`, title: '勾起來表示這一段還要人確認；確認過了就取消勾選' }, box, '待確認');
    box.addEventListener('change', () => { item.confirm = box.checked; redraw(); });
    return label;
  }

  // ── 依據 ────────────────────────────────────────────────────────────────

  // 搜尋的關鍵字標色：整段文字拆成「一般文字／符合的文字」，全部用文字節點，不經過 innerHTML。
  function highlight(text, query) {
    if (!query) return [text];
    const lower = text.toLowerCase();
    const needle = query.toLowerCase();
    const parts = [];
    let from = 0;
    for (let at = lower.indexOf(needle); at >= 0; at = lower.indexOf(needle, from)) {
      if (at > from) parts.push(text.slice(from, at));
      parts.push(h('mark', { class: 'rd-hit' }, text.slice(at, at + needle.length)));
      from = at + needle.length;
    }
    if (from < text.length) parts.push(text.slice(from));
    return parts;
  }

  function lineItem(text, query = '') {
    const match = /^(\d{1,2}\/\d{1,2}) (.*)$/s.exec(text);
    return match ? h('li', null, h('time', null, match[1]), ' ', highlight(match[2], query)) : h('li', null, highlight(text, query));
  }

  // 一張卡片的依據（摺疊式）：一行摘要（標題、留言數、狀態）＋展開後是卡片說明、最近的留言與完成事項、
  // 「較早的 N 則」、「其他紀錄 N 筆」。什麼都不丟，只是折起來並標明筆數。有搜尋關鍵字時只列符合的行（全部展開）。
  function factCard(fact, open, query, hits = 0) {
    // 管理部知識庫的條目（代號 K12）：不是卡片，沒有連結；顯示是「管理者已整理」還是「自動學習・尚未整理」。
    const knowledge = fact.kind === 'knowledge';
    const title = knowledge
      ? h('span', { class: 'rd-kb' }, fact.title)
      : fact.exists && fact.boardId
        ? h('a', { href: `/?board=${fact.boardId}&card=${fact.cardId}`, title: '在看板上開啟這張卡片' }, fact.title)
        : h('span', { class: 'gone' }, fact.title, h('em', null, '已刪除'));
    const all = fact.lines.map((text) => ({ text, key: isKeyLine(text) }));
    const list = (items) => h('ul', { class: 'rd-lines' }, items.map((line) => lineItem(line.text, query)));
    let body;
    if (knowledge) {
      body = [list(query ? all.filter((line) => line.text.toLowerCase().includes(query.toLowerCase())) : all)];
    } else if (query) {
      const needle = query.toLowerCase();
      body = [list(all.filter((line) => line.text.toLowerCase().includes(needle)))];
    } else {
      const key = all.filter((line) => line.key);
      const other = all.filter((line) => !line.key);
      const recent = key.slice(-KEY_SHOWN);
      const earlier = key.slice(0, key.length - recent.length);
      body = [
        fact.description ? h('p', { class: 'rd-fact-desc' }, `卡片說明：${fact.description}`) : null,
        earlier.length ? h('details', { class: 'rd-more' }, h('summary', null, `較早的 ${earlier.length} 則`), list(earlier)) : null,
        recent.length ? list(recent) : null,
        other.length ? h('details', { class: 'rd-more', open: !key.length }, h('summary', null, `其他紀錄 ${other.length} 筆（移動、改日期、改標題…）`), list(other)) : null,
      ];
    }
    const comments = fact.stats ? fact.stats.comments : 0;
    return h('details', { class: 'rd-fact', open },
      h('summary', { class: 'rd-fact-sum' },
        h('div', { class: 'rd-fact-head' }, title,
          h('span', null, `${fact.boardTitle}${fact.listTitle ? `／${fact.listTitle}` : ''}・${fact.state}`),
          fact.members && fact.members.length ? h('span', null, `負責：${fact.members.join('、')}`) : null),
        h('span', { class: 'rd-fact-count', title: `${fact.lines.length} 行紀錄` }, query ? `符合 ${hits} 行` : (knowledge ? '知識庫' : (comments ? `${comments} 則留言` : `${fact.lines.length} 筆紀錄`)))),
      ...body);
  }

  // 一串卡片（「這一段的依據」與「沒列入月報的卡片」共用）：卡片很多、紀錄很長的時候也一眼看得完——
  // 留言多的卡片排前面、預設只展開前 openCount 張（0＝全部收合），其餘收成一行；工具列有總數、全部展開／收合、關鍵字搜尋（只重畫列表，不影響輸入）。
  // single：一次只展開一張（展開一張時其他的自動收起；沒有「全部展開」，搜尋時也維持收合、右邊標籤顯示符合幾行）。
  // entries：[{ ref, fact }]，fact 沒有代表找不到這張卡片的紀錄。
  function cardList(entries, { openCount = 0, single = false, placeholder }) {
    const ordered = entries.map((entry, index) => ({ ...entry, index }))
      .sort((a, b) => ((b.fact ? b.fact.stats.comments : -1) - (a.fact ? a.fact.stats.comments : -1)) || (a.index - b.index));
    const known = ordered.filter((entry) => entry.fact);
    const totalLines = known.reduce((sum, entry) => sum + entry.fact.lines.length, 0);
    const totalComments = known.reduce((sum, entry) => sum + entry.fact.stats.comments, 0);
    const list = h('div', { class: 'rd-facts' });
    const status = h('span', { class: 'rd-ev-sum' });
    let query = '';
    let cardEls = [];

    function renderList() {
      const needle = query.trim();
      cardEls = [];
      const children = [];
      let hits = 0;
      let hitCards = 0;
      ordered.forEach((entry, position) => {
        if (!entry.fact) { children.push(h('div', { class: 'rd-fact' }, h('strong', null, entry.ref), '（找不到這張卡片的紀錄）')); return; }
        let count = 0;
        if (needle) {
          count = entry.fact.lines.filter((text) => text.toLowerCase().includes(needle.toLowerCase())).length;
          if (!count) return;
          hits += count;
          hitCards += 1;
        }
        // 搜尋時：可以多張同時展開的清單全部展開；一次只展開一張的清單維持收合，點哪張看哪張符合的行
        const el = factCard(entry.fact, needle ? !single : position < openCount, needle, count);
        if (single) {
          el.addEventListener('toggle', () => { if (el.open) cardEls.forEach((other) => { if (other !== el && other.open) other.open = false; }); });
        }
        cardEls.push(el);
        children.push(el);
      });
      if (needle && !hits) children.push(h('p', { class: 'rd-note' }, `沒有符合「${needle}」的紀錄。`));
      list.replaceChildren(...children);
      status.replaceChildren(needle
        ? `符合 ${hits} 行（${hitCards} 張卡片）`
        : `共 ${known.length} 張卡片、${totalComments} 則留言・留言多的在前${single ? '・點一張看內容，一次只展開一張' : (openCount ? `，前 ${Math.min(openCount, known.length)} 張已展開` : '')}`);
    }

    renderList();
    if (known.length < TOOLBAR_MIN_CARDS && totalLines <= TOOLBAR_MIN_LINES) return list;
    const search = h('input', { class: 'input rd-ev-search', type: 'search', placeholder, 'aria-label': placeholder });
    search.addEventListener('input', () => { query = search.value; renderList(); });
    const setAll = (open) => cardEls.forEach((el) => { el.open = open; });
    return h('div', { class: 'rd-ev' },
      h('div', { class: 'rd-ev-bar' }, status,
        h('div', { class: 'rd-ev-tools' }, search,
          single ? null : h('button', { class: 'btn ghost sm', type: 'button', onClick: () => setAll(true) }, '全部展開'),
          h('button', { class: 'btn ghost sm', type: 'button', onClick: () => setAll(false) }, '全部收合'))),
      list);
  }

  const evidenceView = (refs) => cardList(refs.map((ref) => ({ ref, fact: ctx.facts[ref] })), { single: true, placeholder: '在依據裡搜尋關鍵字' });

  function evidenceOf(item) {
    const refs = item.refs || [];
    if (!refs.length) {
      return c.pending.includes(item)
        ? h('p', { class: 'rd-note' }, '這是需要人補充或確認的事項，沒有對應的卡片。')
        : h('p', { class: 'rd-note warn' }, '這一段沒有依據（模型沒有給、或是人寫的），請人確認內容是否屬實。');
    }
    return evidenceView(refs);
  }

  // ── 一段（一個可以點選、修改的區塊）─────────────────────────────────────────

  // 一段上的小標籤：「待確認」（有才出現）在左、「依據 N」永遠在最右邊，所以每一段的依據標籤都在同一個位置。
  function flagBadges(kind, item) {
    const refs = (item.refs || []).length;
    return [
      item.confirm ? h('span', { class: 'rd-badge warn' }, '待確認') : null,
      kind === 'pending' ? null : (refs ? h('span', { class: 'rd-badge basis' }, icon('link'), `依據 ${refs}`) : h('span', { class: 'rd-badge none', title: '沒有依據，請人確認' }, '沒有依據')),
    ];
  }

  // inRow：表格型的列（主軸、系統）把標籤放進自己最右邊那一欄（flags 傳給 read），跟「狀態」疊在同一欄、靠右對齊；
  // 其他段落（摘要、亮點…）標籤放在段落右上角。修改中一律放在段落右上角。
  function block(kind, item, label, { read, edit, remove, inRow = false }) {
    const isSelected = selected === item;
    const el = h('div', {
      class: `rd-block ${kind}${isSelected ? ' sel' : ''}${item.confirm ? ' flag' : ''}`,
      ...(isSelected ? { role: 'group', 'aria-label': `修改：${label}` } : { role: 'button', tabIndex: 0, 'aria-label': `修改：${label}` }),
    });
    if (isSelected || !inRow) el.append(h('div', { class: 'rd-block-head' }, flagBadges(kind, item)));
    if (!isSelected) el.append(h('span', { class: 'rd-hint' }, icon('edit'), '點一下修改'));
    if (isSelected) {
      el.append(edit());
      if (inline) el.append(h('div', { class: 'rd-inline-evidence' }, h('h4', null, '這一段的依據'), evidenceOf(item)));
      el.append(h('div', { class: 'rd-block-foot' },
        kind === 'pending' ? null : flagToggle(item),
        h('span', { class: 'spacer' }),
        remove ? h('button', { class: 'btn ghost sm', type: 'button', onClick: () => { remove(); if (selected === item) selected = null; redraw(); } }, icon('trash'), '刪除這一列') : null,
        h('button', { class: 'btn sm', type: 'button', onClick: done }, icon('check'), '完成')));
    } else {
      el.append(read(h('div', { class: 'rd-flags' }, flagBadges(kind, item))));
      el.addEventListener('click', () => select(item));
      el.addEventListener('keydown', (event) => {
        if (event.target === el && (isSubmitEnter(event) || event.key === ' ')) { event.preventDefault(); select(item); }
      });
    }
    registry.set(item, el);
    return el;
  }

  const removeFrom = (list, item) => () => { const index = list.indexOf(item); if (index >= 0) list.splice(index, 1); };
  const bullets = (text) => h('ul', { class: 'rd-bullets' }, lines(text).map((line) => h('li', null, line)));
  const adder = (label, onClick) => h('button', { class: 'btn ghost sm rd-add', type: 'button', onClick }, icon('plus'), label);
  const section = (title, count, ...children) => h('section', { class: 'rd-section' }, h('h2', null, title, count === null ? null : h('span', null, String(count))), ...children);

  function addAndSelect(list, item) {
    list.push(item);
    selected = item;
    redraw();
    const el = registry.get(item);
    if (el && el.scrollIntoView) el.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }

  // ── 各個章節 ─────────────────────────────────────────────────────────────

  function summarySection() {
    const textBlock = (kind, item, label, placeholder) => block(kind, item, label, {
      read: () => (item.text ? h('p', { class: 'rd-text' }, item.text) : h('p', { class: 'rd-empty' }, '（尚無內容，點一下補充）')),
      edit: () => field('textarea', item, 'text', { rows: 4, placeholder }),
    });
    return section('一、本月執行摘要', null,
      textBlock('summary', c.summary, '一、本月執行摘要', '本月最重要的完成事項與整體狀況（一段話）'),
      h('div', { class: 'rd-tiles' },
        c.highlights.map((item) => block('highlight', item, `亮點：${item.number} ${item.label}`, {
          read: () => h('div', { class: 'rd-tile' }, h('b', null, item.number), h('span', null, item.label)),
          edit: () => h('div', { class: 'rd-tile-edit' }, field('input', item, 'number', { placeholder: '數字', maxlength: 20 }), field('input', item, 'label', { placeholder: '說明（例如 項系統完成上線）', maxlength: 40 })),
          remove: removeFrom(c.highlights, item),
        })),
        c.highlights.length < 4 ? adder('新增亮點數字', () => addAndSelect(c.highlights, { number: '', label: '', refs: [], confirm: false })) : null));
  }

  function axesSection() {
    const rows = c.axes.filter((item) => hasAxisText(item) || item === selected); // 正在新增的空列要看得到；改完還是空的就不列
    const unused = ctx.axes.filter((axis) => !rows.some((item) => item.axis === axis));
    return section('二、計畫執行情形', rows.length,
      rows.length ? h('div', { class: 'rd-table axes' },
        h('div', { class: 'rd-row head' }, h('span', null, '計畫主軸'), h('span', null, `${ctx.month} 月完成事項`), h('span', { class: 'rd-col-end' }, '狀態')),
        rows.map((item) => block('axis', item, `二、${item.axis}`, {
          inRow: true,
          read: (flags) => h('div', { class: 'rd-row' },
            h('strong', null, item.axis),
            h('div', null, bullets(item.progress), item.next ? h('p', { class: 'rd-next' }, `下一步：${item.next}`) : null),
            h('div', { class: 'rd-meta' }, flags, h('span', { class: 'rd-status' }, item.status))),
          edit: () => h('div', { class: 'rd-form' },
            h('div', { class: 'rd-form-row' }, labeled('計畫主軸', field('input', item, 'axis', { list: 'rd-axes', maxlength: 60 })), labeled('狀態', statusSelect(item))),
            labeled('本月完成事項（一項一行）', field('textarea', item, 'progress', { rows: 4, placeholder: '例如：11/3 提交預計工期給行銷課' })),
            labeled('下一步（選填，月報預設只寫完成的事）', field('textarea', item, 'next', { rows: 2 }))),
          remove: removeFrom(c.axes, item),
        }))) : h('p', { class: 'rd-empty' }, '本月沒有任何主軸有完成事項可寫。'),
      unused.length
        ? h('div', { class: 'rd-unused' }, h('span', null, '沒有完成事項、所以沒列出的主軸（要補就點一下）：'),
          unused.map((axis) => h('button', { class: 'rd-chip', type: 'button', onClick: () => addAndSelect(c.axes, { axis, progress: '', next: '', status: '執行中', refs: [], confirm: false }) }, icon('plus'), axis)))
        : null,
      h('datalist', { id: 'rd-axes' }, ctx.axes.map((axis) => h('option', { value: axis }))));
  }

  function systemsSection() {
    return section('三、新系統與流程改善', c.systems.length,
      c.systems.length ? h('div', { class: 'rd-table systems' },
        h('div', { class: 'rd-row head' }, h('span', null, '專案／系統'), h('span', null, `${ctx.month} 月完成事項`), h('span', null, '目前狀況')),
        c.systems.map((item) => block('system', item, `三、${item.name || '（未命名）'}`, {
          inRow: true,
          read: (flags) => h('div', { class: 'rd-row' },
            h('strong', null, item.name || '（未命名）'),
            h('div', null, bullets(item.progress), item.next ? h('p', { class: 'rd-next' }, `下一步：${item.next}`) : null),
            h('div', { class: 'rd-meta' }, flags, h('span', { class: 'rd-state' }, item.state || '—'))),
          edit: () => h('div', { class: 'rd-form' },
            labeled('專案／系統名稱', field('input', item, 'name', { list: 'rd-systems', maxlength: 60 })),
            labeled('本月完成事項（一項一行）', field('textarea', item, 'progress', { rows: 4 })),
            labeled('目前狀況（一句話）', field('textarea', item, 'state', { rows: 2, placeholder: '例如：功能大致完善，可以開始訪談' })),
            labeled('下一步（選填）', field('textarea', item, 'next', { rows: 2 }))),
          remove: removeFrom(c.systems, item),
        }))) : h('p', { class: 'rd-empty' }, '本月沒有系統進度可以整理。'),
      c.systems.length < 20 ? adder('新增系統', () => addAndSelect(c.systems, { name: '', progress: '', state: '', next: '', refs: [], confirm: false })) : null,
      h('datalist', { id: 'rd-systems' }, (ctx.systems || []).map((name) => h('option', { value: name }))));
  }

  function nextSection() {
    return section(`四、${ctx.nextMonth} 月份工作重點`, c.nextMonth.length,
      c.nextMonth.length ? h('div', { class: 'rd-table next' },
        c.nextMonth.map((item, index) => block('next', item, `四、${item.axis || `第 ${index + 1} 列`}`, {
          read: () => h('div', { class: 'rd-row' }, h('span', { class: 'rd-no' }, String(index + 1)), h('strong', null, item.axis || '—'), h('div', null, bullets(item.plan))),
          edit: () => h('div', { class: 'rd-form' },
            labeled('工作主軸', field('input', item, 'axis', { list: 'rd-axes', maxlength: 60 })),
            labeled('預定工作', field('textarea', item, 'plan', { rows: 3 }))),
          remove: removeFrom(c.nextMonth, item),
        }))) : h('p', { class: 'rd-empty' }, '（沒有資料可以推算；月報預設只寫完成的事，需要的話自己補。）'),
      c.nextMonth.length < 12 ? adder('新增一列', () => addAndSelect(c.nextMonth, { axis: '', plan: '', refs: [], confirm: false })) : null);
  }

  function pendingSection() {
    return section('五、本月待確認與後續補充', c.pending.length,
      c.pending.length ? h('div', { class: 'rd-table pending' },
        c.pending.map((item) => block('pending', item, `五、${(item.text || '').slice(0, 16)}`, {
          read: () => h('p', { class: 'rd-text' }, item.text),
          edit: () => field('textarea', item, 'text', { rows: 3, placeholder: '目前還不能確定、需要補充或確認的事' }),
          remove: removeFrom(c.pending, item),
        }))) : h('p', { class: 'rd-empty' }, '目前沒有待確認事項。'),
      c.pending.length < 12 ? adder('新增一項', () => addAndSelect(c.pending, { text: '', refs: [], confirm: false })) : null);
  }

  function closingSection() {
    return section('六、階段性說明', null, block('closing', c.closing, '六、階段性說明', {
      read: () => (c.closing.text ? h('p', { class: 'rd-text' }, c.closing.text) : h('p', { class: 'rd-empty' }, '（尚無內容，點一下補充）')),
      edit: () => field('textarea', c.closing, 'text', { rows: 4, placeholder: '整體推動方向與重心的變化' }),
    }));
  }

  // ── 審查區（右側）─────────────────────────────────────────────────────────

  function labelOf(item) {
    if (item === c.summary) return '一、本月執行摘要';
    if (item === c.closing) return '六、階段性說明';
    if (c.highlights.includes(item)) return `亮點：${item.number} ${item.label}`;
    if (c.axes.includes(item)) return `二、${item.axis}`;
    if (c.systems.includes(item)) return `三、${item.name || '（未命名）'}`;
    if (c.nextMonth.includes(item)) return `四、${item.axis || '預定工作'}`;
    return '五、待確認與後續補充';
  }

  function panelCard(title, count, ...children) {
    return h('section', { class: 'rd-panel' }, h('h3', null, title, count === null ? null : h('span', null, String(count))), ...children);
  }

  function evidencePanel() {
    if (!selected) {
      return panelCard('這一段的依據', null, h('p', { class: 'rd-note' }, '點一下左邊的任何一段：可以直接修改，這裡會列出它是根據哪幾張卡片、哪幾則留言寫的。'));
    }
    return panelCard('這一段的依據', null, h('p', { class: 'rd-note strong' }, labelOf(selected)), evidenceOf(selected));
  }

  function reviewPanel() {
    const flagged = flaggable(c).filter((item) => item.confirm);
    return panelCard('待確認', flagged.length,
      flagged.length
        ? h('ul', { class: 'rd-todo' }, flagged.map((item) => h('li', null, h('button', { class: 'rd-todo-btn', type: 'button', onClick: () => select(item) }, labelOf(item)))))
        : h('p', { class: 'rd-note' }, '沒有還標著「待確認」的段落。'));
  }

  function unlistedPanel() {
    const used = usedRefs(c);
    const unlisted = Object.values(ctx.facts || {})
      .filter((fact) => !used.has(fact.ref) && (fact.stats ? fact.stats.records > 0 : false))
      .sort((a, b) => (b.stats.comments - a.stats.comments) || (b.lines.length - a.lines.length));
    return panelCard('本月有紀錄、但沒列入月報的卡片', unlisted.length,
      h('p', { class: 'rd-note' }, '月報只寫完成的事，所以只有計畫、討論、還沒做完的卡片不會列入。看看有沒有該寫卻漏掉的，有的話在左邊補上。'),
      unlisted.length
        // 一樣的摺疊方式：預設全部收成一行（要核對有沒有漏寫，先掃標題與留言數，需要的再點開）
        ? h('div', { class: 'rd-unlisted' }, cardList(unlisted.map((fact) => ({ ref: fact.ref, fact })), { openCount: 0, placeholder: '在這些卡片裡搜尋關鍵字' }))
        : h('p', { class: 'rd-note' }, '沒有，本月有紀錄的卡片都列入了。'));
  }

  // ── 整份畫面 ─────────────────────────────────────────────────────────────

  function setCollapsed(next) {
    collapsed = next;
    writeSideCollapsed(next);
    draw();
    if (sideToggle && sideToggle.focus) sideToggle.focus(); // 按鈕被重畫掉了，焦點不能掉到頁面最上面
  }

  // 收起來的時候只留這個小把手：帶著「待確認」筆數，按一下展開。
  function sideHandle() {
    const count = flaggable(c).filter((item) => item.confirm).length;
    sideToggle = h('button', {
      class: 'rd-side-handle', type: 'button', 'aria-expanded': 'false', 'aria-controls': 'rd-side',
      title: `展開審查區（${count ? `${count} 處待確認` : '沒有待確認'}）`, 'aria-label': `展開審查區，${count ? `${count} 處待確認` : '沒有待確認'}`,
      onClick: () => setCollapsed(false),
    }, icon('chevronLeft'), h('b', { class: `rd-handle-count${count ? ' warn' : ''}` }, String(count)), h('span', { class: 'rd-handle-text' }, '審查區'));
    return h('aside', { class: 'rd-side-collapsed', id: 'rd-side', 'aria-label': '審查區（已收合）' }, sideToggle);
  }

  function sideBar() {
    sideToggle = h('button', { class: 'icon-btn rd-side-collapse', type: 'button', 'aria-expanded': 'true', 'aria-controls': 'rd-side', title: '收合審查區', 'aria-label': '收合審查區', onClick: () => setCollapsed(true) }, icon('chevronRight'));
    return h('div', { class: 'rd-side-bar' }, h('span', null, '審查區'), sideToggle);
  }

  function draw() {
    registry.clear();
    focusTarget = null;
    const paper = h('article', { class: 'rd-paper' },
      h('h1', null, ctx.title),
      h('p', { class: 'rd-lead' }, '這是參考用的底稿，只寫本月完成的事。點一下任何一段就能修改，右邊可以對照依據。'),
      summarySection(), axesSection(), systemsSection(), nextSection(), pendingSection(), closingSection());
    const side = collapsed
      ? sideHandle()
      : h('aside', { class: 'rd-side', id: 'rd-side', 'aria-label': '審查區' }, sideBar(), evidencePanel(), reviewPanel(), unlistedPanel());
    root.replaceChildren(h('div', { class: `rd-layout${collapsed ? ' side-collapsed' : ''}` }, paper, side));
    if (focusTarget && focusTarget.focus) focusTarget.focus();
  }

  draw();
  return root;
}
