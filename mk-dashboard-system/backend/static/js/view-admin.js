/* 管理 › 資料與提醒（只有主管）：每日提醒的預覽與測試、資料備份與匯入（提醒有人沒送成功時才會多出一塊失敗提示）。
 * 以前這兩件事藏在「專案與任務維護」視窗的最底下，和時間軸卡片裡的摺疊區。
 * 專案、行程、任務的修改則回到各自的頁面（專案頁、任務抽屜），不再集中在一個巨大的清單視窗。 */
registerView('admin/data', {
  title: '資料與提醒', admin: true,
  render(root) {
    root.innerHTML = pageHeader('資料與提醒', '預覽與測試每日提醒，以及資料的備份與匯入')
      + `<section class="card"><header class="card-head"><div><h3>每日提醒</h3><p class="muted">伺服器每天自動送出站內通知，提醒負責人與專案負責人逾期、卡關與即將到期的任務。這裡只能預覽，或寄一則測試通知給自己。</p></div><div class="head-actions"><button class="btn small" id="reminderPreviewBtn" type="button">預覽今天的提醒</button><button class="btn small" id="reminderTestBtn" type="button">寄測試通知給我</button></div></header>
          <div class="admin-list" id="reminderStatus" hidden></div><div id="reminderPreview"></div></section>
        <section class="card"><header class="card-head"><div><h3>資料備份與匯入</h3><p class="muted">資料保存在公司伺服器，全部門看到同一份。匯出備份可用來存檔或搬移；匯入會取代目前所有資料，請先匯出備份。</p></div><div class="head-actions"><button class="btn small" id="backupExport" type="button">${icon('download')}匯出資料備份</button><button class="btn small" id="backupImport" type="button">匯入資料備份</button><input type="file" id="backupInput" accept="application/json,.json" hidden></div></header>
          <ul class="plain-list"><li>匯入前會先預覽：各項筆數、還沒有對應公司帳號的人員。</li><li>確認後才會真的取代現有資料，無法復原。</li><li>備份檔包含專案、行程、任務、人員、技能與工作配置。</li></ul></section>`;
    loadReminderStatus();
  },
});
