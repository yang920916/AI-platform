import { h } from './dom.js';
import { icon } from './icons.js';
import { markdownEditor } from './markdown-editor.js';
import { render as renderMarkdown } from './md.js';
import { canEdit, state } from './store.js';
import { clearPreview, patchCard, rerender, ui } from './card-context.js';

async function save() {
  const text = ui.descDraft;
  ui.editingDesc = false;
  clearPreview('desc');
  if (text !== state.card.description) await patchCard({ description: text });
  else rerender();
}

export function descriptionSection(card) {
  if (ui.editingDesc) {
    const editor = markdownEditor({
      value: ui.descDraft, rows: 12, maxLength: 20000, focusKey: 'desc',
      placeholder: '用 Markdown 寫描述：- 開頭是清單（縮排兩格是子項目）、**粗體**、`程式碼`、[文字](網址)、表格…（按右上角「?」看語法）',
      onInput: (value) => { ui.descDraft = value; },
      onSubmit: save,
      onCancel: () => { ui.editingDesc = false; clearPreview('desc'); rerender(); },
    });
    return h('section', { class: 'section' },
      h('div', { class: 'section-head' }, h('h3', null, icon('desc'), '描述')),
      editor.el,
      h('div', { class: 'editor-actions' },
        h('button', { class: 'btn primary sm', type: 'button', onClick: save }, '儲存'),
        h('button', { class: 'btn ghost sm', type: 'button', onClick: () => { ui.editingDesc = false; clearPreview('desc'); rerender(); } }, '取消')));
  }
  const editable = canEdit();
  if (!card.description && !editable) return null;
  const startEdit = () => { ui.editingDesc = true; ui.descDraft = card.description; rerender(); };
  return h('section', { class: 'section' },
    h('div', { class: 'section-head' }, h('h3', null, icon('desc'), '描述'), h('span', { class: 'spacer' }),
      editable && card.description ? h('button', { class: 'btn sm', type: 'button', onClick: startEdit }, '編輯') : null),
    card.description
      ? h('div', { class: 'desc' }, renderMarkdown(card.description))
      : h('button', { class: 'btn', type: 'button', onClick: startEdit, style: { width: '100%', justifyContent: 'flex-start', color: 'var(--muted)' } }, '新增更詳細的描述…'));
}
