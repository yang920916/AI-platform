/* 偏好設定：每個人自己的使用習慣，存在帳號上，換電腦也一樣。改了馬上生效、自動儲存，不需要按「儲存」。
 * 只影響自己的畫面（每日提醒的開關也只影響自己），不會改到別人看到的東西。 */
const seg = (key, current, items) => `<div class="seg" role="group">${items.map(([v, l]) => `<button type="button" class="seg-btn ${String(current) === String(v) ? 'on' : ''}" data-pref="${key}" data-value="${v}" aria-pressed="${String(current) === String(v)}">${l}</button>`).join('')}</div>`;
const prefRow = (title, hint, control) => `<div class="pref-row"><div class="pref-text"><strong>${title}</strong>${hint ? `<small>${hint}</small>` : ''}</div><div class="pref-control">${control}</div></div>`;
const switchControl = (key, on, label) => `<label class="switch"><input type="checkbox" role="switch" data-pref-switch="${key}" ${on ? 'checked' : ''} aria-label="${label}"><span class="knob"></span></label>`;
const themeSwatch = (v, label, cls) => `<button type="button" class="swatch ${prefs.theme === v ? 'on' : ''}" data-pref="theme" data-value="${v}" aria-pressed="${prefs.theme === v}"><i class="theme-swatch ${cls}"></i>${label}</button>`;

registerView('settings', {
  title: '偏好設定',
  render(root) {
    root.innerHTML = pageHeader('偏好設定', '只影響你自己的畫面。改了馬上生效，並自動儲存在你的帳號上。', '<span class="save-state is-saved" id="prefsState" hidden>' + icon('check') + '<span>已儲存</span></span>')
      + `<div class="settings">
        <section class="card"><header class="card-head"><h3>外觀</h3></header>
          ${prefRow('配色', '選一個看起來舒服的主題', `<div class="swatches">${themeSwatch('tropical', '淡藍奶油黃', 'tropical-swatch')}${themeSwatch('aurora', '奶油玫瑰粉', 'aurora-swatch')}</div>`)}
          ${prefRow('版面密度', '精簡模式讓同一個畫面放得下更多任務', seg('density', prefs.density, [['comfortable', '舒適'], ['compact', '精簡']]))}
          ${prefRow('側欄', '也可以隨時按 [ 鍵收合或展開', seg('sidebar', prefs.sidebar, [['expanded', '展開'], ['collapsed', '收合']]))}
        </section>
        <section class="card"><header class="card-head"><h3>開啟系統時</h3></header>
          ${prefRow('預設首頁', '「依身分」：主管與專案負責人先看全課需處理，成員先看自己的待辦', `<select data-pref-select="homeView" aria-label="預設首頁">${options([['auto', '依身分（建議）'], ['workbench', '工作台'], ['tasks', '任務'], ['projects', '專案'], ['timeline', '時間軸']], prefs.homeView, null)}</select>`)}
        </section>
        <section class="card"><header class="card-head"><h3>任務頁</h3></header>
          ${prefRow('預設檢視', '', seg('taskView', prefs.taskView, [['list', '列表'], ['board', '看板']]))}
          ${prefRow('預設範圍', '', seg('taskScope', prefs.taskScope, [['all', '全部任務'], ['mine', '只看我的']]))}
          ${prefRow('列表分組', '', `<select data-pref-select="taskGroup" aria-label="列表分組">${options([['none', '不分組'], ['project', '依專案'], ['owner', '依負責人'], ['status', '依狀態']], prefs.taskGroup, null)}</select>`)}
          ${prefRow('隱藏已完成的任務', '需要時可以在任務頁勾掉', switchControl('hideDone', prefs.hideDone, '隱藏已完成的任務'))}
        </section>
        <section class="card"><header class="card-head"><h3>鍵盤快捷鍵</h3><span class="muted">Mac 與 Windows 兩種按鍵都列在下面</span></header>
          ${prefRow('啟用單鍵快捷鍵', '關掉後只剩搜尋（⌘／Ctrl + K）與儲存（⌘／Ctrl + Enter）；輸入文字時單鍵不會觸發', switchControl('shortcuts', prefs.shortcuts, '鍵盤快捷鍵'))}
          <div class="pref-table">${shortcutTableHtml()}</div>
        </section>
        <section class="card"><header class="card-head"><h3>通知</h3></header>
          ${prefRow('每日提醒', '每個上班日 08:30 的站內通知：你負責的、或你管理的專案裡，逾期、卡關與即將到期的任務。不寄電子郵件。', switchControl('dailyReminder', prefs.dailyReminder, '每日提醒'))}
        </section>
        <section class="card"><header class="card-head"><h3>帳號</h3></header>
          ${prefRow('登入身分', `公司帳號 ${esc(me.username)}`, `<span class="person">${avatar(myName(), 'sm')}<span class="person-name">${esc(myName())}</span></span> ${chip(roleLabel(), 'role')}`)}
          ${prefRow('離開', '', '<a class="btn small" href="/portal">返回工具間</a> <a class="btn small" href="/logout">登出</a>')}
        </section></div>`;
  },
});

delegate(document, 'click', '.view-settings [data-pref]', (e, b) => { setPref(b.dataset.pref, b.dataset.value); renderCurrent(); });
delegate(document, 'change', '.view-settings [data-pref-select]', (e, sel) => setPref(sel.dataset.prefSelect, sel.value));
delegate(document, 'change', '.view-settings [data-pref-switch]', (e, box) => setPref(box.dataset.prefSwitch, box.checked));
delegate(document, 'click', '[data-act="show-shortcuts"]', () => openShortcuts());
document.addEventListener('prefs-saved', () => { const s = $('#prefsState'); if (s) { s.hidden = false; clearTimeout(s._t); s._t = setTimeout(() => { s.hidden = true; }, 2500); } });
