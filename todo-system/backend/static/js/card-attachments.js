import { api } from './api.js';
import { h } from './dom.js';
import { extension, fileSize, formatDateTime } from './format.js';
import { icon } from './icons.js';
import { canEdit } from './store.js';
import { cardId, mutate } from './card-context.js';
import { reportError, toast } from './toast.js';

export async function uploadFiles(files) {
  for (const file of files) {
    toast(`上傳中：${file.name}…`);
    try {
      const card = await api.upload(`/api/cards/${cardId()}/attachments?name=${encodeURIComponent(file.name)}`, file);
      await mutate(async () => card);
    } catch (error) {
      reportError(error);
    }
  }
}

export function pickFiles() {
  const input = h('input', { type: 'file', multiple: true, style: { display: 'none' } });
  input.addEventListener('change', () => { uploadFiles([...input.files]); input.remove(); });
  document.body.append(input);
  input.click();
}

export function attachmentsSection(card) {
  const editable = canEdit();
  if (!card.attachments.length && !editable) return null;
  return h('section', { class: 'section', dataset: { dropzone: 1 } },
    h('div', { class: 'section-head' }, h('h3', null, icon('clip'), '附件'), h('span', { class: 'spacer' }),
      editable ? h('button', { class: 'btn sm', type: 'button', onClick: pickFiles }, icon('plus'), '上傳') : null),
    card.attachments.map((file) => {
      const open = `/api/attachments/${file.id}`;
      // Markdown（.md）用排版後的檢視頁打開（看起來像文件，不是一整面純文字）；其他照舊直接開或下載。
      const markdown = /\.md$/i.test(file.filename);
      return h('div', { class: 'attach' },
        h('div', { class: 'ext' }, extension(file.filename)),
        h('div', { class: 'meta' },
          h('a', { class: 'name', href: markdown ? `/attachments/${file.id}/view` : file.inline ? open : `${open}?download=1`, target: file.inline ? '_blank' : null, rel: 'noopener noreferrer',
            title: markdown ? '用排版後的樣子開啟（可切換成純文字、下載原檔）' : null }, file.filename),
          h('div', { class: 'sub' }, `${file.uploadedByName}・${formatDateTime(file.createdAt)}・${fileSize(file.size)}`)),
        h('div', { class: 'acts' },
          h('a', { class: 'icon-btn', href: `${open}?download=1`, title: '下載', 'aria-label': `下載 ${file.filename}` }, icon('download')),
          editable ? h('button', {
            class: 'icon-btn', type: 'button', title: '刪除', 'aria-label': `刪除 ${file.filename}`,
            onClick: () => { if (confirm(`確定刪除附件「${file.filename}」嗎？`)) mutate(() => api.del(`/api/attachments/${file.id}`)); },
          }, icon('trash')) : null));
    }),
    editable ? h('div', { class: 'drop-hint' }, '也可以把檔案直接拖到這個視窗上傳') : null);
}
