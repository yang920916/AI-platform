// 文件檢視頁（/attachments/<編號>/view）：把卡片上的 Markdown（.md）附件用排版後的樣子顯示，不是一整面純文字。
// 內容是附件本人傳的、不可信的文字：用 md.js 以 DOM 節點組出來（不經過 innerHTML；連結只接受 http／https／mailto；圖片不載入）。
// 權限跟下載附件同一道：內容從 /api/attachments/<編號> 取得，看不到的看板（或已刪除）一律「找不到」。
// 檔案太大（超過 MAX_RENDER）就不排版，直接顯示純文字，避免瀏覽器被超長文件拖住。可以隨時切回「純文字」，也可以下載原檔。
import { h, replace } from './dom.js';
import { icon } from './icons.js';
import { render } from './md.js';

export const MAX_RENDER = 1024 * 1024; // 1 MB：超過就只顯示純文字
const ROUTE = /^\/attachments\/(\d+)\/view\/?$/;

// 「Content-Disposition: inline; filename*=UTF-8''%E6%B8%AC%E8%A9%A6.md」→「測試.md」；讀不出來回空字串。
export function fileNameFrom(disposition) {
  const found = /filename\*=UTF-8''([^;]+)/i.exec(disposition || '');
  if (!found) return '';
  try { return decodeURIComponent(found[1].trim()); } catch { return ''; }
}

export const withoutBom = (text) => String(text || '').replace(/^﻿/, '');

// 一份文件的畫面：上面一條工具列（檔名、排版／純文字切換、下載原檔），下面是內容。
export function docView({ id, name, text, forceRaw = false }) {
  const raw = forceRaw || text.length > MAX_RENDER;
  let showRaw = raw;
  const body = h('div', { class: 'dv-doc', dataset: { mode: showRaw ? 'raw' : 'markdown' } });
  const formatted = h('button', { class: 'dv-tab', type: 'button', 'aria-pressed': String(!showRaw), disabled: raw, title: raw ? '檔案太大，不做排版' : '用排版後的樣子顯示' }, '排版');
  const plain = h('button', { class: 'dv-tab', type: 'button', 'aria-pressed': String(showRaw), title: '顯示原始文字' }, '純文字');

  function draw() {
    body.dataset.mode = showRaw ? 'raw' : 'markdown';
    formatted.setAttribute('aria-pressed', String(!showRaw));
    plain.setAttribute('aria-pressed', String(showRaw));
    replace(body, showRaw ? h('pre', { class: 'dv-raw' }, text) : render(text));
  }
  formatted.addEventListener('click', () => { if (!raw) { showRaw = false; draw(); } });
  plain.addEventListener('click', () => { showRaw = true; draw(); });
  draw();

  const bar = h('header', { class: 'dv-bar' },
    h('div', { class: 'dv-title' }, h('span', { class: 'dv-ext' }, 'MD'), h('b', { title: name }, name || '文件')),
    h('span', { class: 'spacer' }),
    raw && !forceRaw ? h('span', { class: 'dv-note' }, '檔案較大，直接顯示純文字') : null,
    h('div', { class: 'dv-tabs', role: 'group', 'aria-label': '顯示方式' }, formatted, plain),
    h('a', { class: 'btn sm', href: `/api/attachments/${id}?download=1`, title: '下載原始檔案' }, icon('download'), '下載原檔'));
  return { bar, body };
}

export function messageView(text) {
  return h('p', { class: 'dv-message', role: 'status' }, text);
}

async function boot() {
  const match = ROUTE.exec(location.pathname);
  const main = document.getElementById('dv-main');
  const top = document.getElementById('dv-top');
  const id = match[1];
  try {
    const response = await fetch(`/api/attachments/${id}`, { credentials: 'same-origin' });
    if (response.status === 404) { replace(main, messageView('找不到這個附件（可能已被刪除，或你看不到它所在的看板）。')); main.removeAttribute('aria-busy'); return; }
    if (!response.ok) { replace(main, messageView(`讀取失敗（HTTP ${response.status}），請稍後再試。`)); main.removeAttribute('aria-busy'); return; }
    const name = fileNameFrom(response.headers.get('content-disposition'));
    const text = withoutBom(await response.text());
    document.title = `${name || '文件'}｜管理部 TODO｜AI 工具間`;
    const view = docView({ id, name, text });
    replace(top, view.bar);
    replace(main, view.body);
  } catch {
    replace(main, messageView('讀取失敗，請檢查網路後重新整理。'));
  }
  main.removeAttribute('aria-busy');
}

if (typeof location !== 'undefined' && ROUTE.test(location.pathname)) boot();
