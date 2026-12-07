/* 啟動：先向伺服器載入全部資料與偏好設定，再畫出外殼與目前的頁面。 */
// 資料有變動（儲存、同步）之後，整個畫面一起更新：導覽徽章、目前頁面、開著的抽屜。
function render() { renderChrome(); renderCurrent(); refreshDrawer(); }

async function boot() {
  try {
    await Promise.all([reloadState(), loadPrefs()]);
  } catch (err) {
    const box = $('#bootError');
    box.hidden = false;
    box.innerHTML = `<div><h2>無法載入資料</h2><p>${esc(err.message)}</p><button class="btn primary" id="bootRetry" type="button">重新載入</button></div>`;
    $('#bootRetry').onclick = () => location.reload();
    return;
  }
  $('#paletteKbd').textContent = IS_MAC ? '⌘ K' : 'Ctrl K';
  renderShell();
  renderChrome();
  applyDeepLink();
  applyRoute(true);
}

/* 通知點進來的連結：/?task=<任務編號> 直接打開那項任務，/?attention=1 只看需處理項目。
 * 這兩種網址是通知中心在用的，改版後仍然有效。 */
function applyDeepLink() {
  const params = new URLSearchParams(location.search), taskId = params.get('task');
  if (!taskId && !params.get('attention')) return;
  history.replaceState(null, '', location.pathname); // 網址列回到乾淨的樣子，重新整理不會一直套用
  if (taskId) {
    if (!findTask(taskId)) { toast('找不到這項任務，可能已被刪除'); return; }
    location.hash = hrefFor('tasks', { scope: 'all', d: 'task:' + taskId });
  } else {
    location.hash = hrefFor('tasks', { attn: '1', hide: '1', scope: isManager() ? 'all' : 'mine' });
  }
}

boot();
