// 時間與數字的顯示。時間一律用瀏覽器所在時區；「現在」以伺服器時間為準（避免使用者電腦的時鐘不準）。

let skew = 0;
export function setServerTime(serverTime) {
  if (serverTime) skew = serverTime - Date.now() / 1000;
}
export const now = () => Date.now() / 1000 + skew;

const clockFormat = new Intl.DateTimeFormat("zh-TW", { month: "numeric", day: "numeric", weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false });
const timeOnly = new Intl.DateTimeFormat("zh-TW", { hour: "2-digit", minute: "2-digit", hour12: false });

// 「11/23 週一 16:03」：不使用括號，因為它常被放在括號裡。
export function clock(ts) {
  if (!ts) return "";
  const parts = Object.fromEntries(clockFormat.formatToParts(new Date(ts * 1000)).map((part) => [part.type, part.value]));
  return `${parts.month}/${parts.day} ${parts.weekday} ${parts.hour}:${parts.minute}`;
}

export function clockShort(ts) {
  return ts ? timeOnly.format(new Date(ts * 1000)) : "";
}

export function duration(seconds) {
  seconds = Math.max(0, Math.round(seconds));
  if (seconds < 60) return "不到 1 分鐘";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} 分鐘`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return minutes % 60 ? `${hours} 小時 ${minutes % 60} 分` : `${hours} 小時`;
  const days = Math.floor(hours / 24);
  return hours % 24 ? `${days} 天 ${hours % 24} 小時` : `${days} 天`;
}

export function ago(ts) {
  if (!ts) return "尚未更新";
  const seconds = now() - ts;
  return seconds < 90 ? "剛剛更新" : `${duration(seconds)}前更新`;
}

export function until(ts) {
  const seconds = ts - now();
  return seconds <= 0 ? "即將重設" : `${duration(seconds)}後重設`;
}

// 已用百分比 → 嚴重程度：與後端提醒門檻一致（80% 注意、95% 警示）。
export function severity(used) {
  if (used === null || used === undefined) return "none";
  if (used >= 95) return "crit";
  if (used >= 80) return "warn";
  return "ok";
}

export const percent = (value) => `${Number.isInteger(value) ? value : value.toFixed(1)}%`;

export const PROVIDER_NAMES = { codex: "Codex", claude: "Claude" };
// 卡片副標題裡的「識別碼 cfe4b1」：跟回報程式 --list 印出的識別碼前 6 碼相同就是同一個帳號。
export const accountRefLabel = (account) => (account && account.account_ref ? `識別碼 ${account.account_ref}` : null);
export const STATUS_LABELS = {
  live: ["●", "即時"],
  stale: ["◔", "參考值"],
  unavailable: ["▲", "無法取得"],
  pending: ["…", "等待回報"],
};
