/* 多人同步：定時問伺服器「資料有沒有變」（只問一個修訂號，很輕量），變了就更新畫面。
 * 使用者正在編輯（開著視窗、或抽屜裡有還沒儲存的內容）時不會硬蓋掉，改成跳出提示讓他自己決定。 */
const SYNC_INTERVAL_MS = 20000;
const hasOpenDialog = () => $$('dialog').some(d => d.open && d !== drawerEl && !d.classList.contains('palette'));

function showSyncBanner() { $('#syncBanner').hidden = false; }

async function refreshNow() {
  try {
    await reloadState();
    $('#syncBanner').hidden = true;
    render();
  } catch (err) { toast(err.message); }
}

async function checkRemote() {
  if (document.hidden || !me.username || document.body.classList.contains('saving')) return;
  let remote;
  try { remote = (await apiGet('/api/revision')).revision; } catch (_) { return; }
  if (remote === revision) return;
  // 抽屜開著但沒有未儲存的內容：直接更新（抽屜會跟著重畫）；有未儲存的內容或其他視窗開著：先提示。
  if (hasOpenDialog() || drawerIsDirty()) { showSyncBanner(); return; }
  await refreshNow();
  toast('資料已更新（別人有修改）');
}

$('#syncRefresh').onclick = refreshNow;
setInterval(checkRemote, SYNC_INTERVAL_MS);
document.addEventListener('visibilitychange', () => { if (!document.hidden) checkRemote(); });
