// 卡片上的「需求資訊」（從需求提報系統自動帶過來）的排版：每一項「標籤＋內容」成一組、一格；沒有內容的項目不放。
// 使用者回報：標籤和內容全部錯開（提出人的內容跑到下一欄、使用部門的標籤跑到最右邊…），原因是 dt／dd 各自佔一格。
// 跑的是真正的 card-source.js（Node 裡只有 DOM 是最小的替身）。
import { all } from './report_dom_shim.mjs';

globalThis.location = { protocol: 'http:', hostname: 'todo.example.com', pathname: '/', search: '' };
const { sourceSection } = await import('./card-source.js');
const { state } = await import('./store.js');

state.me = { username: 'boss', name: '王主管', canEdit: true, requestPortalPort: '8443' };
const text = (node) => node.textContent;
const byClass = (root, name) => all(root).filter((node) => node.className.split(/\s+/).includes(name));
const tags = (root, name) => all(root).filter((node) => node.localName === name);
const out = {};

const full = {
  ref: 'REQ-2026-0013', status: '已列入排程', priority: '中', syncedAt: '2026-11-12T05:59:00Z', detailsVisible: true,
  data: {
    requester: '林雅婷', department: '產品部', priority: '中', branch: 'prototype', status: '已列入排程', ownerUnit: '',
    createdAt: '2026-10-14T06:16:00Z', scheduledAt: '2026-11-05T01:27:00Z', fields: [{ label: '需求說明', value: '想要一個報價單範本' }], messages: [], attachments: [],
  },
};
const panel = sourceSection({ id: 1, source: full });
const list = byClass(panel, 'kv')[0];
const items = [...list.childNodes];
out.full = {
  listTag: list.localName,
  directChildren: items.map((node) => node.localName + '.' + node.className),
  items: items.map((item) => [text(tags(item, 'dt')[0]), text(tags(item, 'dd')[0]), tags(item, 'dt').length, tags(item, 'dd').length]),
  strayDtDd: items.filter((node) => node.localName === 'dt' || node.localName === 'dd').length,
};

// 沒有內容的項目整個不放（負責單位是空的）；只有管理部看得到的內容：精簡版也是一項一組
const trimmed = sourceSection({ id: 2, source: { ref: 'REQ-2026-0014', status: '已列入排程', priority: '', syncedAt: null, detailsVisible: false, data: null } });
const trimmedItems = [...byClass(trimmed, 'kv')[0].childNodes];
out.trimmed = trimmedItems.map((item) => [item.className, text(tags(item, 'dt')[0]), text(tags(item, 'dd')[0])]);

out.noSource = sourceSection({ id: 3, source: null });
console.log(JSON.stringify(out));
