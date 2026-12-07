// 右側「留言與活動」：留言（管理部可新增、回覆、對別人的留言回應表情、用 @ 提及同事）與活動紀錄
// （誰在什麼時候做了什麼，含系統自動做的修改）。
import { api } from './api.js';
import { avatarEl } from './avatar.js';
import { h } from './dom.js';
import { formatDateTime, relativeTime } from './format.js';
import { icon } from './icons.js';
import { markdownEditor } from './markdown-editor.js';
import { render as renderMarkdown } from './md.js';
import { openPopover } from './popover.js';
import { canEdit, state } from './store.js';
import { cardId, clearPreview, mutate, rerender, ui } from './card-context.js';
import { confirmDialog } from './dialog.js';
import { planSection } from './card-plan.js';

// ── 表情 ────────────────────────────────────────────────────────────────

function toggleReaction(commentId, emoji, active) {
  return mutate(() => api.put(`/api/comments/${commentId}/reactions`, { emoji, active }));
}

function openEmojiPicker(anchor, comment) {
  openPopover(anchor, '回應表情', (el, ctx) => {
    const mine = new Set(comment.reactions.filter((group) => group.users.some((user) => user.username === state.me.username)).map((group) => group.emoji));
    el.append(h('div', { class: 'emoji-grid' }, (state.me.reactionEmojis || []).map((emoji) => h('button', {
      class: `emoji-pick ${mine.has(emoji) ? 'on' : ''}`, type: 'button', 'aria-label': emoji, 'aria-pressed': String(mine.has(emoji)),
      onClick: () => { ctx.close(); toggleReaction(comment.id, emoji, !mine.has(emoji)); },
    }, emoji))));
  }, { width: 232 });
}

function reactionsRow(comment) {
  if (!comment.reactions.length && !canEdit()) return null;
  const me = state.me.username;
  const chips = comment.reactions.map((group) => {
    const active = group.users.some((user) => user.username === me);
    const names = group.users.map((user) => user.name).join('、');
    const content = [h('span', { class: 'emoji' }, group.emoji), h('span', { class: 'count' }, String(group.users.length))];
    return canEdit()
      ? h('button', { class: `reaction ${active ? 'on' : ''}`, type: 'button', title: `${names}${active ? '（再按一次收回）' : ''}`, 'aria-pressed': String(active), onClick: () => toggleReaction(comment.id, group.emoji, !active) }, content)
      : h('span', { class: 'reaction static', title: names }, content);
  });
  return h('div', { class: 'reactions' }, chips,
    canEdit() ? h('button', { class: 'reaction add', type: 'button', title: '回應表情', 'aria-label': '回應表情', onClick: (event) => openEmojiPicker(event.currentTarget, comment) }, icon('smile')) : null);
}

// ── 留言 ────────────────────────────────────────────────────────────────

// 放棄還沒儲存的內容之前先問一次（寫了字才問；什麼都沒寫的取消直接收起來）。回傳 true＝可以放棄。
// 確認視窗關掉後會把焦點還給原本的輸入框，所以選「繼續編輯」可以接著寫。
const confirmDiscard = (what) => confirmDialog({
  title: '尚未儲存，確定要放棄嗎？', message: [`${what}還沒有儲存，放棄之後剛剛寫的內容不會保留。`], confirmLabel: '放棄', cancelLabel: '繼續編輯', danger: true,
});

function composer() {
  const submit = async () => {
    const body = ui.commentDraft.trim();
    if (!body) return;
    ui.commentDraft = '';
    ui.commentOpen = false;
    clearPreview('comment-new');
    await mutate(() => api.post(`/api/cards/${cardId()}/comments`, { body }));
  };
  const dirty = () => ui.commentDraft.trim() !== '';
  const cancel = async () => {
    if (dirty() && !await confirmDiscard('這則留言')) return;
    ui.commentOpen = false; ui.commentDraft = ''; clearPreview('comment-new'); rerender();
  };
  if (!ui.commentOpen) {
    // 收起來的時候只是一個單行輸入框；點進去才展開成 Markdown 編輯器。key 要跟編輯器的 'comment-new' 不一樣：
    // 取消或儲存之後焦點不會被還給它（它一拿到焦點就又展開，「取消」就按不掉）；展開時焦點由 editingFocusKey 交給編輯器。
    const closed = h('textarea', {
      class: 'textarea', maxlength: 5000, placeholder: '撰寫評論…（支援 Markdown，輸入 @ 可以提及同事）', 'data-focus-key': 'comment-new-closed', rows: 1,
      onFocus: () => { ui.commentOpen = true; rerender(); },
    });
    closed.value = ui.commentDraft;
    return h('div', { class: 'comment-box' }, closed);
  }
  const editor = markdownEditor({
    value: ui.commentDraft, rows: 5, maxLength: 5000, focusKey: 'comment-new', placeholder: '用 Markdown 撰寫評論…，輸入 @ 提及同事', mentions: true,
    onInput: (value) => { ui.commentDraft = value; },
    onSubmit: submit,
    onCancel: cancel,
    isDirty: dirty,
  });
  return h('div', { class: 'comment-box open' }, editor.el,
    ui.commentOpen ? h('div', { class: 'editor-actions' },
      h('button', { class: 'btn primary sm', type: 'button', onMousedown: (event) => event.preventDefault(), onClick: submit }, '儲存'),
      h('button', { class: 'btn ghost sm', type: 'button', onMousedown: (event) => event.preventDefault(), onClick: cancel }, '取消')) : null);
}

function replyBox(comment) {
  const key = `reply-${comment.id}`;
  const dirty = () => ui.replyDraft.trim() !== '';
  const close = async () => {
    if (dirty() && !await confirmDiscard('這則回覆')) return;
    ui.replyingTo = null; ui.replyDraft = ''; clearPreview(key); rerender();
  };
  const submit = async () => {
    const body = ui.replyDraft.trim();
    if (!body) return;
    ui.replyingTo = null;
    ui.replyDraft = '';
    clearPreview(key);
    await mutate(() => api.post(`/api/cards/${cardId()}/comments`, { body, parentId: comment.id }));
  };
  const editor = markdownEditor({
    value: ui.replyDraft, rows: 4, maxLength: 5000, focusKey: key, placeholder: `回覆 ${comment.authorName}…`, mentions: true,
    onInput: (value) => { ui.replyDraft = value; }, onSubmit: submit, onCancel: close, isDirty: dirty,
  });
  return h('div', { class: 'reply-box' }, editor.el, h('div', { class: 'editor-actions' },
    h('button', { class: 'btn primary sm', type: 'button', onClick: submit }, '回覆'),
    h('button', { class: 'btn ghost sm', type: 'button', onMousedown: (event) => event.preventDefault(), onClick: close }, '取消')));
}

// replyTo：這則是回覆誰的留言（回覆串裡回覆「回覆」時，標出對象）。
function commentEntry(comment, { reply = false, replyTo = null } = {}) {
  const mine = state.me.username === comment.authorUsername;
  let body;
  if (ui.editingComment === comment.id) {
    const save = async () => {
      const text = ui.commentEditDraft.trim();
      ui.editingComment = null;
      clearPreview(`comment-edit-${comment.id}`);
      if (text && text !== comment.body) await mutate(() => api.patch(`/api/comments/${comment.id}`, { body: text }));
      else rerender();
    };
    const dirty = () => ui.commentEditDraft.trim() !== comment.body.trim();
    const cancel = async () => {
      if (dirty() && !await confirmDiscard('這則留言的修改')) return;
      ui.editingComment = null; clearPreview(`comment-edit-${comment.id}`); rerender();
    };
    const editor = markdownEditor({
      value: ui.commentEditDraft, rows: 5, maxLength: 5000, focusKey: `comment-edit-${comment.id}`, mentions: true,
      onInput: (value) => { ui.commentEditDraft = value; },
      onSubmit: save,
      onCancel: cancel,
      isDirty: dirty,
    });
    body = h('div', null, editor.el, h('div', { class: 'editor-actions' },
      h('button', { class: 'btn primary sm', type: 'button', onClick: save }, '儲存'),
      h('button', { class: 'btn ghost sm', type: 'button', onMousedown: (event) => event.preventDefault(), onClick: cancel }, '取消')));
  } else {
    const rendered = renderMarkdown(comment.body);
    // 提到我的 @ 標出來。
    rendered.querySelectorAll('.mention').forEach((node) => { if (node.dataset.user === state.me.username) node.classList.add('me'); });
    body = h('div', { class: 'comment-bubble' }, rendered);
  }
  const editing = ui.editingComment === comment.id;
  return h('div', { class: `entry ${reply ? 'reply' : ''}` }, avatarEl(comment.authorUsername, comment.authorName, reply ? 'sm' : 'lg'),
    h('div', { class: 'body' },
      h('div', { class: 'meta' },
        h('b', null, comment.authorName),
        replyTo ? h('span', { class: 'reply-to' }, icon('reply'), `回覆 ${replyTo.authorName}`) : null,
        h('span', { title: formatDateTime(comment.createdAt) }, relativeTime(comment.createdAt)), comment.editedAt ? '（已編輯）' : null),
      body,
      editing ? null : reactionsRow(comment),
      canEdit() && !editing ? h('div', { class: 'links' },
        h('button', { type: 'button', onClick: () => { ui.replyingTo = comment.id; ui.replyDraft = ''; rerender(); } }, '回覆'),
        mine ? h('button', { type: 'button', onClick: () => { ui.editingComment = comment.id; ui.commentEditDraft = comment.body; rerender(); } }, '編輯') : null,
        h('button', { type: 'button', onClick: () => { if (confirm('確定刪除這則留言嗎？')) mutate(() => api.del(`/api/comments/${comment.id}`)); } }, '刪除')) : null,
      ui.replyingTo === comment.id ? replyBox(comment) : null));
}

// 一則留言和它底下的回覆（回覆依時間由舊到新排在下面，縮排一層；回覆的回覆標出回覆的對象）。
function thread(root, repliesByRoot, byId) {
  const replies = repliesByRoot.get(root.id) || [];
  return h('div', { class: 'thread-group' }, commentEntry(root),
    replies.length ? h('div', { class: 'replies' }, replies.map((item) => commentEntry(item, { reply: true, replyTo: item.parentId !== root.id ? byId.get(item.parentId) : null }))) : null);
}

function activityEntry(activity) {
  return h('div', { class: 'entry activity' }, avatarEl(activity.actorUsername, activity.actorName, 'lg'),
    h('div', { class: 'body' },
      h('div', { class: 'text' }, h('b', null, activity.actorName), ` ${activity.message}`),
      h('div', { class: 'meta' }, h('span', { title: formatDateTime(activity.createdAt) }, formatDateTime(activity.createdAt)))));
}

export function feedSection(card) {
  const byId = new Map(card.comments.map((comment) => [comment.id, comment]));
  const rootOf = (comment) => {
    let current = comment;
    for (let guard = 0; current.parentId && byId.has(current.parentId) && guard < 50; guard += 1) current = byId.get(current.parentId);
    return current;
  };
  const roots = card.comments.filter((comment) => !comment.parentId || !byId.has(comment.parentId));
  const repliesByRoot = new Map();
  for (const comment of card.comments) {
    if (!comment.parentId || !byId.has(comment.parentId)) continue;
    const root = rootOf(comment);
    if (!repliesByRoot.has(root.id)) repliesByRoot.set(root.id, []);
    repliesByRoot.get(root.id).push(comment);
  }
  for (const list of repliesByRoot.values()) list.sort((a, b) => (a.createdAt < b.createdAt ? -1 : a.createdAt > b.createdAt ? 1 : a.id - b.id));
  const entries = [
    ...roots.map((comment) => ({ at: comment.createdAt, node: () => thread(comment, repliesByRoot, byId) })),
    ...(ui.showDetails ? card.activities.map((activity) => ({ at: activity.createdAt, node: () => activityEntry(activity) })) : []),
  ].sort((a, b) => (a.at < b.at ? 1 : a.at > b.at ? -1 : 0));
  // 「企劃書代辦事項」（上傳企劃書後系統自動新增代辦事項的讀取結果）屬於詳細情況：按「顯示詳情」才出現，放在留言框下面、活動紀錄上面。
  const plan = planSection(card);
  const whatDetailsHold = plan ? '卡片的所有異動紀錄與企劃書代辦事項的讀取結果' : '卡片的所有異動紀錄';
  return h('aside', { class: 'modal-side' },
    h('div', { class: 'side-head' }, h('h3', null, icon('comment'), '留言與活動'),
      h('button', { class: 'btn sm', type: 'button', onClick: () => { ui.showDetails = !ui.showDetails; rerender(); } }, ui.showDetails ? '隱藏詳情' : '顯示詳情')),
    canEdit() ? composer() : null,
    ui.showDetails ? plan : null,
    entries.length ? h('div', { class: 'feed' }, entries.map((entry) => entry.node()))
      : h('div', { class: 'empty-feed' }, ui.showDetails ? '還沒有任何紀錄' : `還沒有留言。按「顯示詳情」可以看到${whatDetailsHold}。`));
}
