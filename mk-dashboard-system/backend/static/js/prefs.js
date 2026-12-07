/* 個人偏好設定：存在帳號上（換電腦也一樣），改了馬上生效、稍後自動儲存。
 * 允許的項目與值由伺服器把關（backend/preferences.py）；這裡的預設值要跟那邊一致。
 * 配色、密度、側欄另外在這個瀏覽器留一份副本（theme-boot.js 開頁就先套用，避免閃一下預設的樣子）。 */
const PREF_DEFAULTS = {
  homeView: 'auto', taskView: 'list', taskScope: 'all', taskGroup: 'none', hideDone: false,
  density: 'comfortable', theme: 'tropical', sidebar: 'expanded', shortcuts: true, dailyReminder: true,
};
let prefs = { ...PREF_DEFAULTS };
const prefsPending = {};
let prefsTimer = null;

async function loadPrefs() {
  try {
    const result = await apiGet('/api/preferences');
    prefs = { ...PREF_DEFAULTS, ...result.preferences };
  } catch (_) { /* 讀不到就用預設值，不擋住整個系統 */ }
  applyPrefs();
}

function applyPrefs() {
  const root = document.documentElement;
  root.dataset.theme = prefs.theme;
  root.dataset.density = prefs.density;
  root.dataset.sidebar = prefs.sidebar;
  try { localStorage.setItem('md-prefs-cache', JSON.stringify({ theme: prefs.theme, density: prefs.density, sidebar: prefs.sidebar })); } catch (_) { /* 私密瀏覽等情況：沒有副本也不影響 */ }
}

function setPref(key, value) {
  prefs[key] = value;
  prefsPending[key] = value;
  applyPrefs();
  clearTimeout(prefsTimer);
  prefsTimer = setTimeout(flushPrefs, 500);
}

async function flushPrefs() {
  const patch = { ...prefsPending };
  if (!Object.keys(patch).length) return;
  Object.keys(patch).forEach(k => { if (prefsPending[k] === patch[k]) delete prefsPending[k]; });
  try {
    await apiPut('/api/preferences', { data: patch });
    document.dispatchEvent(new CustomEvent('prefs-saved'));
  } catch (err) {
    toast('偏好設定沒有儲存成功：' + err.message);
  }
}
// 離開頁面前把還沒送出的設定送出去。
window.addEventListener('pagehide', () => {
  if (!Object.keys(prefsPending).length) return;
  try { navigator.sendBeacon && fetch('/api/preferences', { method: 'PUT', keepalive: true, credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ data: prefsPending }) }); } catch (_) { /* 略過 */ }
});

// 預設首頁：auto 依身分，主管與專案負責人先看全課，成員先看自己的待辦（工作台裡的分頁）。
function homeRoute() {
  const map = { workbench: ['home'], tasks: ['tasks'], projects: ['projects'], timeline: ['timeline'] };
  return (map[prefs.homeView] || ['home'])[0];
}
