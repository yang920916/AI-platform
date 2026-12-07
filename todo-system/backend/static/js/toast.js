import { h } from './dom.js';

let root = null;

export function toast(message, kind = 'info') {
  root = root || document.getElementById('toast-root');
  const el = h('div', { class: `toast ${kind === 'error' ? 'error' : ''}`, role: kind === 'error' ? 'alert' : 'status' }, message);
  root.append(el);
  setTimeout(() => el.remove(), kind === 'error' ? 6000 : 3000);
}

export function reportError(error) {
  if (error && error.status === 401) return;
  toast(error && error.message ? error.message : '發生未預期的錯誤', 'error');
}
