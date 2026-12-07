// 系統板用的小函式：日期、「幾天前」。全部以台灣的中文習慣顯示；文字一律是純文字（不經過 innerHTML）。
export const when = (iso) => {
  if (!iso) return '—';
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? String(iso) : date.toLocaleString('zh-TW', { hour12: false, dateStyle: 'medium', timeStyle: 'short' });
};

export const day = (iso) => {
  if (!iso) return '—';
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? String(iso) : date.toLocaleDateString('zh-TW', { dateStyle: 'medium' });
};

export const shortDay = (iso) => {
  // 到期日是「YYYY-MM-DD」這種日曆上的一天，不是某個時刻：照字面算，不能被時區推到前一天。
  const plain = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || '');
  if (plain) return `${Number(plain[2])}/${Number(plain[3])}`;
  const date = iso ? new Date(iso) : null;
  return date && !Number.isNaN(date.getTime()) ? `${date.getMonth() + 1}/${date.getDate()}` : '';
};

// 「今天」「昨天」「3 天前」「2 週前」「4 個月前」（以日曆天算，不是 24 小時）。
export function ago(iso, now = new Date()) {
  const then = iso ? new Date(iso) : null;
  if (!then || Number.isNaN(then.getTime())) return '';
  const start = (date) => new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  const days = Math.round((start(now) - start(then)) / 86400000);
  if (days <= 0) return '今天';
  if (days === 1) return '昨天';
  if (days < 14) return `${days} 天前`;
  if (days < 60) return `${Math.floor(days / 7)} 週前`;
  if (days < 730) return `${Math.floor(days / 30)} 個月前`;
  return `${Math.floor(days / 365)} 年前`;
}
