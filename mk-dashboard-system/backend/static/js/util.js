/* 共用小工具：選取器、日期、跳脫、事件委派、提示訊息、狀態標籤。 */
const $ = s => document.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];

// 本機時區的 YYYY-MM-DD（原型用 UTC，台灣早上 8 點前會差一天）。
const today = () => new Date().toLocaleDateString('sv-SE');
// 伺服器給的最後修改時間已經是本機時區（2026-11-04T14:20:11+08:00），直接取到分鐘。
const formatStamp = iso => iso ? String(iso).slice(0, 16).replace('T', ' ').replaceAll('-', '/') : '';

const labels = { todo: '待處理', doing: '進行中', blocked: '卡關', done: '已完成' };
const STATUS_ORDER = ['todo', 'doing', 'blocked', 'done'];
const WEEKDAYS = ['日', '一', '二', '三', '四', '五', '六'];

function esc(s) { return String(s ?? '').replace(/[&<>"']/g, m => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[m])); }

/* ---------------- 日期 ---------------- */
const isoDate = d => d.toLocaleDateString('sv-SE');
function addDays(iso, n) { const d = new Date(iso + 'T12:00:00'); d.setDate(d.getDate() + n); return isoDate(d); }
function daysBetween(from, to) { return Math.round((new Date(to + 'T12:00:00') - new Date(from + 'T12:00:00')) / 86400000); }
function daysTo(date) { return date ? daysBetween(today(), date) : null; }
const fmtMD = iso => iso ? iso.slice(5, 7) + '/' + iso.slice(8, 10) : '';
const weekdayOf = iso => WEEKDAYS[new Date(iso + 'T12:00:00').getDay()];
const fmtMDW = iso => iso ? `${fmtMD(iso)}（${weekdayOf(iso)}）` : '';
const fmtYMD = iso => iso ? iso.replaceAll('-', '/') : '';
function dateRange(p) {
  if (!p.startDate && !p.endDate) return '日期待確認';
  if (!p.endDate) return fmtYMD(p.startDate);
  if (!p.startDate) return fmtYMD(p.endDate);
  return p.startDate === p.endDate ? fmtYMD(p.startDate) : `${fmtYMD(p.startDate)} ～ ${fmtYMD(p.endDate)}`;
}

// 新資料的識別碼在瀏覽器產生（UUID v4）；內網 http 沒有 crypto.randomUUID，所以用 getRandomValues。
function newId() {
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = b[6] & 15 | 64; b[8] = b[8] & 63 | 128;
  const h = [...b].map(x => x.toString(16).padStart(2, '0')).join('');
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

/* ---------------- 事件 ---------------- */
// 事件委派：畫面一直重畫，把監聽器掛在不會被換掉的外層，用選取器找到目標。
function delegate(root, type, selector, handler) {
  root.addEventListener(type, event => {
    const target = event.target.closest && event.target.closest(selector);
    if (target && root.contains(target)) handler(event, target);
  });
}
function debounce(fn, ms = 200) { let t; return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); }; }

/* ---------------- 提示訊息 ---------------- */
// toast('已儲存')；toast('已完成', {undo: () => …}) 會多一個「復原」按鈕，停留較久。
function toast(msg, opts = {}) {
  const t = $('#toast');
  t.innerHTML = `<span>${esc(msg)}</span>` + (opts.undo ? '<button type="button" class="toast-undo">復原</button>' : '');
  t.classList.add('show');
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.remove('show'), opts.undo ? 7000 : 2800);
  if (opts.undo) {
    t.querySelector('.toast-undo').onclick = () => { t.classList.remove('show'); opts.undo(); };
  }
}

// 複製文字到剪貼簿（內網 http 沒有 navigator.clipboard，退回 execCommand）。
async function copyText(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); return true; }
  } catch (_) { /* 退回舊作法 */ }
  const box = document.createElement('textarea');
  box.value = text; box.style.cssText = 'position:fixed;opacity:0'; document.body.append(box); box.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch (_) { /* 略過 */ }
  box.remove();
  return ok;
}

/* ---------------- 作業系統（快捷鍵的按鍵寫法：Mac 是 ⌘／⇧／return，Windows 是 Ctrl／Shift／Enter） ---------------- */
const IS_MAC = /Mac|iPhone|iPad/.test(navigator.platform);
const MOD_KEY = IS_MAC ? '⌘' : 'Ctrl'; // 畫面上的小提示依你正在用的電腦顯示；完整清單兩種都列出來
