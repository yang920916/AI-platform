// 日期、檔案大小、人名縮寫等顯示用的小函式（全部以台灣的中文習慣顯示）。
const dateTime = new Intl.DateTimeFormat('zh-TW', { dateStyle: 'long', timeStyle: 'short' });
const dateLong = new Intl.DateTimeFormat('zh-TW', { dateStyle: 'long' });

export function parseDate(value) {
  if (!value) return null;
  // 'YYYY-MM-DD' 當作當地日期（不要被當成 UTC 而差一天）。
  const date = /^\d{4}-\d{2}-\d{2}$/.test(value) ? new Date(`${value}T00:00:00`) : new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

export function formatDateTime(value) {
  const date = parseDate(value);
  return date ? dateTime.format(date) : '—';
}

export function formatDate(value) {
  const date = parseDate(value);
  return date ? dateLong.format(date) : '—';
}

export function shortDate(value) {
  const date = parseDate(value);
  return date ? `${date.getMonth() + 1}/${date.getDate()}` : '';
}

export function relativeTime(value, now = Date.now()) {
  const date = parseDate(value);
  if (!date) return '—';
  const seconds = Math.round((now - date.getTime()) / 1000);
  if (seconds < 45) return '剛剛';
  if (seconds < 3600) return `${Math.round(seconds / 60)}分鐘前`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)}小時前`;
  return formatDateTime(value);
}

// 到期日的狀態：late＝已逾期、soon＝今明兩天內、''＝還早。
export function dueState(value, today = new Date()) {
  const due = parseDate(value);
  if (!due) return '';
  const start = new Date(today.getFullYear(), today.getMonth(), today.getDate());
  const days = Math.round((due.getTime() - start.getTime()) / 86400000);
  if (days < 0) return 'late';
  if (days <= 1) return 'soon';
  return '';
}

export function fileSize(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1048576) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1048576).toFixed(1)} MB`;
}

export function extension(filename) {
  const dot = filename.lastIndexOf('.');
  return dot > 0 && dot < filename.length - 1 ? filename.slice(dot + 1, dot + 5) : 'file';
}

export function initials(name) {
  const text = (name || '?').trim();
  return Array.from(text)[0]?.toUpperCase() || '?';
}

const AVATAR_COLORS = ['#c0562a', '#2f7fb8', '#7a5cc7', '#2f9a6e', '#b8478a', '#a07a14', '#3b6fd6', '#c2453f'];
export function avatarColor(key) {
  let hash = 0;
  for (const ch of key || '') hash = (hash * 31 + ch.charCodeAt(0)) >>> 0;
  return AVATAR_COLORS[hash % AVATAR_COLORS.length];
}
