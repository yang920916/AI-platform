// 單一系統的視窗：跟看板卡片同一種大視窗，刻意很安靜，分成三個分頁——
//   目前進度：企劃書進度（以卡片上的代辦事項勾選為準，依簡稱分成各份企劃書；沒有對應代辦事項的企劃書才依文件標示的階段）、還沒完成（進行中的卡片＋HANDOFF 標示待部署的項目）、
//             目前狀態（知識庫有才出現）；右邊是最近完成（做完的卡片與 Git 提交依日合併，只列新增與修正）。
//   系統設置：位置與序號（埠、VM 路徑、Git 路徑）、前後端內容，全部唯讀、標示來源。
//   定位：怎麼把開發版的卡片對到這個系統（稱呼）、現在對到哪些卡片、變更紀錄。
// 這裡不放任何部署按鈕、不執行指令；唯一能改的是稱呼（別名）。
import { api } from './api.js';
import { avatarEl } from './avatar.js';
import { h } from './dom.js';
import { confirmDialog } from './dialog.js';
import { icon } from './icons.js';
import { ago, day, shortDay, when } from './systems-format.js';
import { historyPanel } from './systems-history.js';
import { locateBlocks } from './systems-locate.js';
import { hasPlan, planBlock, planSummary } from './systems-plan.js';
import { setupBlocks } from './systems-setup.js';
import { block, note } from './systems-ui.js';
import { codeLabel, isOverdue, sortRemaining, subjectParts, tagColor, todayKey } from './systems-overview.js';
import { reportError, toast } from './toast.js';

const STATE = {
  open: { cls: 'todo', text: '有未完成的事' },
  deploy: { cls: 'todo', text: '只剩待部署' },
  clear: { cls: 'ready', text: '目前沒有待辦' },
};
const MANAGED = { auto: '自動學習', edited: '管理者整理', created: '管理者新增' };
// 提交說明的類型：新增與修正才列出來；其餘（文件、整理、測試…）只算幾筆。
const SHOWN = { feat: '新增', fix: '修正', perf: '效能' };
const MINOR = new Set(['docs', 'chore', 'test', 'tests', 'refactor', 'style', 'build', 'ci', 'revert']);
const DAYS_PREVIEW = 5;

const TABS = [
  { key: 'progress', label: '目前進度' },
  { key: 'setup', label: '系統設置' },
  { key: 'locate', label: '定位' },
];

// 最近完成：把做完的卡片與提交依「日」合併，新的日子在上面。
export function timelineDays(progress) {
  const days = new Map();
  const at = (iso) => {
    const key = todayKey(new Date(iso));
    if (!days.has(key)) days.set(key, { key, iso, done: [], commits: [], minor: [] });
    return days.get(key);
  };
  for (const card of progress.todo.done) if (card.doneAt) at(card.doneAt).done.push(card);
  for (const commit of progress.git.commits) {
    const parts = subjectParts(commit.subject);
    (MINOR.has(parts.type) ? at(commit.date).minor : at(commit.date).commits).push({ ...commit, ...parts });
  }
  return [...days.values()].sort((a, b) => b.key.localeCompare(a.key));
}

export function createDetail(initial, ctx) {
  let system = initial;
  let showAllDays = false;
  let tab = 'progress'; // 目前在哪個分頁，重畫後維持
  const history = historyPanel(system.clientId);
  const modal = h('div', { class: 'modal sy-modal', role: 'dialog', 'aria-modal': 'true', 'aria-label': initial.name });
  const backdrop = h('div', { class: 'modal-backdrop', onMousedown: (event) => { if (event.target === backdrop) ctx.close(); } }, modal);
  const progress = () => system.progress;
  const personName = (username) => system.people[username] || username;
  const today = () => ctx.today || todayKey();

  // ── 還沒完成 ──
  function remainingItems() {
    const { todo, handoff } = progress();
    const cards = todo.open.map((card) => ({ kind: 'card', ...card }));
    const deploys = handoff.items.filter((item) => item.pending).map((item) => ({ kind: 'deploy', title: item.title, summary: item.evidence || item.summary })); // summary 欄放「提到待部署的那一句」
    return sortRemaining([...cards, ...deploys], today());
  }

  function remainingRow(item) {
    const late = isOverdue(item, today());
    if (item.kind === 'deploy') {
      return h('li', { class: 'sy-work-item k-deploy', dataset: { kind: 'deploy' } },
        h('div', { class: 'sy-work-top' }, h('span', { class: 'sy-tag k-deploy' }, '待部署'), h('span', { class: 'sy-work-title plain' }, item.title)),
        item.summary ? h('div', { class: 'sy-work-note', title: `來源：docs/HANDOFF.md 〈${progress().handoff.section}〉` }, item.summary) : null);
    }
    const comment = item.lastComment;
    return h('li', { class: `sy-work-item k-card${late ? ' late' : ''}`, dataset: { kind: 'card', card: item.id } },
      h('div', { class: 'sy-work-top' },
        h('span', { class: 'sy-tag k-card' }, '卡片'),
        h('a', { class: 'sy-work-title', href: `/?board=${item.boardId}&card=${item.id}`, title: `為什麼對到這個系統：${item.evidence}` }, item.title),
        item.dueDate ? h('span', { class: `badge due${late ? ' late' : ''}`, title: late ? '已逾期' : '到期日' }, `${late ? '逾期 ' : ''}${shortDay(item.dueDate)}`) : null),
      h('div', { class: 'sy-work-meta' },
        h('span', null, item.listTitle),
        item.members.length ? h('span', { class: 'sy-people' }, item.members.slice(0, 4).map((username) => avatarEl(username, personName(username)))) : null),
      comment ? h('div', { class: 'sy-work-note' }, `${comment.author || '留言'} · ${ago(comment.at)}：${comment.body}`) : null);
  }

  function remainingBlock() {
    const items = remainingItems();
    const { todo, handoff } = progress();
    const hidden = todo.openCount - todo.open.length;
    const source = `進行中的 TODO 卡片${handoff.section ? `，加上 HANDOFF〈${handoff.section}〉標示待部署的項目` : ''}${hidden > 0 ? `（卡片只列最近 ${todo.open.length} 張）` : ''}`;
    const unreadable = system.sources.handoff.available ? null : note('docs/HANDOFF.md 讀不到，所以待部署的項目沒有列在這裡。');
    return block(items.length ? `還沒完成　${items.length} 項` : '還沒完成', source,
      items.length ? h('ul', { class: 'sy-work' }, items.map(remainingRow))
        : note('目前沒有未完成的事：沒有對應的進行中卡片，HANDOFF 也沒有標示待部署的項目。卡片沒對上這個系統的話，到「定位」分頁加上卡片標題裡的稱呼。'),
      unreadable);
  }

  function statusBlock() {
    const entries = progress().status;
    if (!entries.length) return null;
    return block('目前狀態', '知識庫每日自動整理', entries.map((entry) => h('div', { class: 'sy-status', dataset: { entry: entry.id } },
      h('div', { class: 'sy-status-body' }, entry.body),
      h('div', { class: 'sy-status-meta' }, `${MANAGED[entry.managed] || entry.managed} · 更新於 ${day(entry.updatedAt)}`))));
  }

  // ── 規劃中的系統：對應到正式系統、刪除（成功後由頁面重讀總覽並換成對應的視窗） ──
  const enc = encodeURIComponent;
  const plannedActions = () => (system.planned && !system.archived ? {
    targets: (ctx.officialSystems ? ctx.officialSystems() : []),
    async link(targetId) {
      try {
        await api.post(`/api/systems/${enc(system.clientId)}/link`, { target: targetId });
        toast('已對應到正式系統，稱呼已併入');
        ctx.onPlannedChanged(targetId);
      } catch (error) { reportError(error); }
    },
    async remove() {
      const ok = await confirmDialog({
        title: `要刪除規劃中的系統「${system.name}」嗎？`, message: ['卡片與代辦事項不受影響，只是系統板不再有這個系統；之後還可以用同一個代號重新建立。'],
        confirmLabel: '刪除', cancelLabel: '先不要', danger: true,
      });
      if (!ok) return;
      try {
        await api.del(`/api/systems/${enc(system.clientId)}`);
        toast('已刪除規劃中的系統');
        ctx.onPlannedChanged(null);
      } catch (error) { reportError(error); }
    },
  } : null);

  async function saveAliases(names) {
    try {
      system = await api.put(`/api/systems/${encodeURIComponent(system.clientId)}/aliases`, { aliases: names });
      toast('已儲存稱呼');
      ctx.onChanged(system);
      history.reload();
      render();
    } catch (error) { reportError(error); }
  }

  // ── 右邊：最近完成 ──
  function dayHeading(entry) {
    return h('div', { class: 'sy-day-head' }, h('b', null, shortDay(entry.iso)), h('span', null, ago(entry.iso)));
  }

  function dayEntry(entry) {
    return h('li', { class: 'sy-day', dataset: { day: entry.key } },
      dayHeading(entry),
      h('ul', { class: 'sy-day-items' },
        entry.done.map((card) => h('li', { class: 'sy-day-item k-card', dataset: { kind: 'card' } }, icon('check'),
          h('a', { href: `/?board=${card.boardId}&card=${card.id}`, title: `完成的卡片 · ${card.evidence}` }, card.title))),
        entry.commits.map((commit) => h('li', { class: 'sy-day-item k-commit', dataset: { kind: 'commit' }, title: `${commit.short} · ${commit.author} · ${when(commit.date)}\n${commit.subject}` },
          SHOWN[commit.type] ? h('span', { class: `sy-type ${commit.type}` }, SHOWN[commit.type]) : h('span', { class: 'sy-type' }, '更新'),
          h('span', { class: 'sy-day-text' }, commit.text))),
        entry.minor.length ? h('li', { class: 'sy-day-item minor', title: entry.minor.map((commit) => commit.subject).join('\n') }, `另有 ${entry.minor.length} 筆文件與整理`) : null));
  }

  function doneSide() {
    const { git } = progress();
    const sources = system.sources.git;
    const days = timelineDays(progress());
    const shown = showAllDays ? days : days.slice(0, DAYS_PREVIEW);
    const source = !git.tracked ? '最近 30 天完成的卡片；這個系統不在這個 repo，沒有 Git 紀錄'
      : `最近 30 天完成的卡片${sources.available ? `；Git：${git.directory}/（HEAD ${sources.head.short}，${when(sources.head.date)}）` : ''}`;
    return h('aside', { class: 'modal-side' },
      h('div', { class: 'side-head' }, h('h3', null, icon('clock'), '最近完成')),
      h('p', { class: 'sy-block-source' }, source),
      git.tracked && !sources.available ? note(`Git 讀不到：${sources.error}。下面只有做完的卡片。`) : null,
      days.length ? h('ul', { class: 'sy-days' }, shown.map(dayEntry))
        : (git.tracked && !sources.available ? null : note('最近沒有做完的卡片，也沒有提交。')),
      days.length > DAYS_PREVIEW ? h('button', { class: 'btn sm', type: 'button', onClick: () => { showAllDays = !showAllDays; render(); } }, showAllDays ? '只看最近幾天' : `看更早（還有 ${days.length - DAYS_PREVIEW} 天）`) : null);
  }

  // ── 整個視窗 ──
  function headBar() {
    const pill = system.archived ? { cls: 'off', text: '已封存' } : STATE[progress().state];
    return h('div', { class: 'modal-head' },
      h('span', { class: `sy-state ${pill.cls}` }, pill.text),
      system.planned ? h('span', { class: 'sy-badge planned', title: '還沒登記中央 IAM 的系統（先有企劃書、再做系統）' }, '規劃中') : null,
      system.maintenance ? h('span', { class: 'sy-badge maint' }, '維護中') : null,
      h('span', { class: 'spacer' }),
      h('button', { class: 'icon-btn', type: 'button', 'aria-label': '關閉', onClick: () => ctx.close() }, icon('x')));
  }

  function lead() {
    const last = progress().lastUpdate;
    const text = last && last.source === 'Git' ? subjectParts(last.text).text : last && last.text;
    return h('div', { class: 'sy-lead' },
      last ? h('p', { class: 'sy-lead-line' }, h('b', null, `現在　${ago(last.at)}`), ` · ${text}`, h('span', { class: 'sy-lead-source' }, `（${last.source}，${when(last.at)}）`))
        : h('p', { class: 'sy-lead-line empty' }, '還沒有任何更新紀錄'),
      system.planned
        ? h('p', { class: 'sy-meta' }, h('span', { class: 'sy-code' }, codeLabel(system)), ` · 規劃中的系統：由 ${personName(system.plannedBy)} 在 ${when(system.plannedAt)} 建立，還沒登記中央 IAM`)
        : h('p', { class: 'sy-meta' }, h('span', { class: 'sy-code' }, system.clientId), ' · 名稱、標籤與維護狀態來自中央 IAM 系統清單', ctx.sync && ctx.sync.lastError ? h('span', { class: 'bad' }, '（最近一次更新失敗，可能已過期）') : `（${when(system.iamSeenAt)}）`));
  }

  // ── 分頁 ──
  function tabBar() {
    const sum = hasPlan(system.plan) ? planSummary(system.plan) : null;
    const counts = { progress: sum && sum.percent !== null ? `${sum.percent}%` : null, setup: null, locate: String(progress().todo.openCount + progress().todo.doneCount) };
    const keys = TABS.map((item) => item.key);
    return h('div', { class: 'sy-tabs', role: 'tablist', 'aria-label': '系統資料' },
      TABS.map((item) => h('button', {
        class: `sy-tab${tab === item.key ? ' on' : ''}`, type: 'button', role: 'tab', 'aria-selected': String(tab === item.key), tabIndex: tab === item.key ? 0 : -1, dataset: { tab: item.key },
        onClick: () => { tab = item.key; render(); },
        onKeydown: (event) => {
          const step = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
          if (!step) return;
          event.preventDefault();
          tab = keys[(keys.indexOf(tab) + step + keys.length) % keys.length];
          render();
          const next = typeof modal.querySelector === 'function' ? modal.querySelector('.sy-tab.on') : null;
          if (next && next.focus) next.focus();
        },
      }, item.label, counts[item.key] ? h('b', null, counts[item.key]) : null)));
  }

  function panel() {
    if (tab === 'setup') return setupBlocks(system);
    if (tab === 'locate') return locateBlocks(system, { onSave: saveAliases, history, planned: plannedActions() });
    return [planBlock(system.plan), remainingBlock(), statusBlock()];
  }

  function render() {
    const scrollTop = backdrop.scrollTop;
    modal.setAttribute('aria-label', system.name);
    modal.replaceChildren(headBar(),
      h('div', { class: `modal-body${tab === 'progress' ? '' : ' sy-single'}` },
        h('div', { class: 'modal-main' },
          h('h1', { class: 'title-static' }, system.name),
          (system.tags || []).length ? h('div', { class: 'section' }, h('div', { class: 'chips-row' }, system.tags.map((tag) => h('span', { class: `chip ${tagColor(tag)}` }, tag)))) : null,
          lead(),
          system.archived && system.planned
            ? h('div', { class: 'sy-warn info' }, icon('lock'), h('div', null, '這個規劃中的系統已經移除', `（${when(system.archivedAt)}${system.mergedInto ? `，已對應到 ${system.mergedInto}` : ''}）。紀錄都保留，但只能查看。`))
            : (system.archived ? h('div', { class: 'sy-warn info' }, icon('lock'), h('div', null, '這個系統已經不在中央 IAM 登記', `（封存於 ${when(system.archivedAt)}）。資料與紀錄都保留，但只能查看。`)) : null),
          system.planned && !system.archived ? h('div', { class: 'sy-warn info sy-planned-note' }, icon('sync'), h('div', null, h('strong', null, '這是規劃中的系統。'),
            ' 還沒有程式與部署，所以沒有 Git 與交接文件；進度來自對得到的卡片、卡片上的企劃書代辦事項與知識庫。系統做好、登記到中央 IAM 後會自動轉成正式系統（代號相同時），不同的話到「定位」分頁對應。')) : null,
          tabBar(),
          h('div', { class: 'sy-tabpanel', role: 'tabpanel', dataset: { panel: tab } }, panel())),
        tab === 'progress' ? doneSide() : null));
    backdrop.scrollTop = scrollTop;
  }

  render();
  return { el: backdrop, system: () => system, refresh: render, hasUnsaved: () => false };
}
