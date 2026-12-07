import html
from iam.config import SESSION_TTL, SUPPORT_CONTACTS
from iam.icons import card_icon_html
from iam.progress_html import PROGRESS_ENTRY_CARD_CSS, progress_entry_card_html
from iam.security import form_token


BFCACHE_BUSTER_SCRIPT = """<script>
// Cache-Control: no-store 已經不足以阻止現代瀏覽器（尤其 Chrome 96+）把頁面存進
// bfcache（上一頁/下一頁快取）——bfcache 還原時只會重播記憶體中的舊畫面，完全
// 不會重新跟伺服器要資料。這裡用 pageshow 事件偵測「這次顯示是從 bfcache 還原
// 的」（event.persisted），偵測到就強制整頁重新載入，確保按上一頁一定看得到
// 最新資料，不會誤以為剛剛的操作（例如指派權限）消失了。
window.addEventListener('pageshow', function (event) {
    if (event.persisted) {
        location.reload();
    }
});
</script>"""


# 所有中央平台頁面共用的外觀主題。啟動腳本放在 head，避免頁面先以深色
# 閃現後才切成使用者儲存的淺色；完整互動與樣式放在共用靜態檔案中。
THEME_HEAD = """
<meta name="theme-color" content="#12163f">
<script>(function(){var t=localStorage.getItem('platform-theme');document.documentElement.dataset.theme=t==='light'?'light':'dark';document.documentElement.style.colorScheme=t==='light'?'light':'dark'})()</script>
<link rel="stylesheet" href="/static/theme.css">
"""

THEME_SCRIPT = '<script src="/static/theme.js" defer></script>'

# 定期問一次「這個裝置的登入還算數嗎」，發現是被另一個裝置的登入頂替掉
# 的（見 SINGLE_DEVICE_LOGIN），就直接導去登入頁並顯示明確原因，不用等
# 使用者自己點下一步操作才發現被登出。/api/session-check 只在「真的是被
# 頂替掉」這個情況才回 kicked:true，沒登入、逾時等其他情況一律回 false，
# 不會誤觸發（也因此這段 script 就算出現在還沒登入的頁面上也不會有事）。
SESSION_WATCH_SCRIPT = """<script>
(function () {
    function checkSession() {
        fetch('/api/session-check', {credentials: 'same-origin'})
            .then(function (r) { return r.json(); })
            .then(function (data) {
                if (data && data.kicked) {
                    location.href = '/login?notice=kicked';
                }
            })
            .catch(function () {});
    }
    setInterval(checkSession, 20000);
})();
</script>"""

# /portal 歡迎卡片裡「自己的會議分析工作進度」小工具——每 6 秒問一次
# /api/my-status，有進行中的工作就顯示進度條；偵測到「上一次輪詢還在
# 跑、這次變成不在跑了」就當作剛完成，跳一個提示卡（瀏覽器分頁還開著
# 才會看到，不是推播通知，使用者離開頁面後再回來就只會看到卡片消失，
# 不會補跳提示——這是刻意的取捨，避免要另外做真正的背景推播機制）。
MEETING_STATUS_WIDGET_SCRIPT = """<script>
(function () {
    var widget = document.getElementById('meeting-status-widget');
    if (!widget) { return; }
    var titleEl = document.getElementById('meeting-status-title');
    var fillEl = document.getElementById('meeting-status-fill');
    var textEl = document.getElementById('meeting-status-text');
    var queueEl = document.getElementById('meeting-status-queue');
    var welcome = widget.closest('.welcome');
    var wasActive = false;
    var lastTitle = '';

    function showCompletionToast(title) {
        var toast = document.createElement('div');
        toast.className = 'completion-toast';
        toast.setAttribute('role', 'button');
        toast.setAttribute('tabindex', '0');
        toast.setAttribute('aria-label', '會議分析已完成，開啟通知中心');
        toast.innerHTML = '<div class="completion-toast-body"><div class="completion-toast-title">會議分析已完成</div>' +
            '<div class="completion-toast-desc"></div><div class="completion-toast-hint">點擊查看通知</div></div>';
        toast.querySelector('.completion-toast-desc').textContent = title;
        function openCenter() {
            if (window.openNotificationCenter) { window.openNotificationCenter(); }
            toast.classList.remove('is-visible');
            setTimeout(function () { toast.remove(); }, 400);
        }
        toast.addEventListener('click', openCenter);
        toast.addEventListener('keydown', function (event) {
            if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                openCenter();
            }
        });
        document.body.appendChild(toast);
        requestAnimationFrame(function () { toast.classList.add('is-visible'); });
        if (window.refreshNotificationCenter) { window.refreshNotificationCenter(); }
    }

    function queueCsrfToken() {
        var center = document.getElementById('notification-center');
        return center ? center.dataset.csrf : '';
    }

    function renderQueueList(data) {
        queueEl.replaceChildren();
        if (!data || !Array.isArray(data.cases) || !data.cases.length) {
            queueEl.classList.remove('is-visible');
            return;
        }
        queueEl.classList.add('is-visible');
        var header = document.createElement('div');
        header.className = 'queue-dashboard-header';
        var currentText = data.current
            ? '目前正在執行：' + (data.current.owner_display_name || data.current.owner_username || '（未知）') + ' 的 ' + data.current.system_label + '案件'
            : '目前沒有案件正在執行';
        header.textContent = currentText + '｜排隊等待人數：' + (data.waiting_count || 0) + '（變動更新）';
        queueEl.appendChild(header);

        var list = document.createElement('div');
        list.className = 'queue-dashboard-list';
        data.cases.forEach(function (item, index) {
            var row = document.createElement('div');
            row.className = 'queue-dashboard-row' + (item.is_self ? ' is-self' : '');
            var label = document.createElement('span');
            label.className = 'queue-dashboard-label';
            label.textContent = (index + 1) + ' | 序號-' + item.priority + ' | ' + (item.status === 'running' ? '執行中' : '排隊中');
            row.appendChild(label);
            var owner = document.createElement('span');
            owner.className = 'queue-dashboard-owner';
            owner.textContent = (item.owner_display_name || item.owner_username || '（未知）') + '・' + item.system_label + (item.is_self ? '（你）' : '');
            row.appendChild(owner);
            if (item.can_cut_in) {
                var button = document.createElement('button');
                button.type = 'button';
                button.className = 'queue-cut-in-button';
                button.textContent = '插隊';
                button.addEventListener('click', function () {
                    button.disabled = true;
                    button.textContent = '送出中…';
                    fetch('/api/queue/swap-requests', {
                        method: 'POST',
                        credentials: 'same-origin',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({target_case_id: item.case_id, csrf_token: queueCsrfToken()})
                    }).then(function (response) {
                        if (!response.ok) {
                            return response.json().catch(function () { return {}; }).then(function (errorData) {
                                throw new Error(errorData.detail || '插隊請求送出失敗，請稍後再試。');
                            });
                        }
                        button.textContent = '已送出請求';
                    }).catch(function (error) {
                        button.disabled = false;
                        button.textContent = '插隊';
                        alert(error && error.message ? error.message : '插隊請求送出失敗，請稍後再試。');
                    });
                });
                row.appendChild(button);
            }
            list.appendChild(row);
        });
        queueEl.appendChild(list);
    }

    function loadQueueLive() {
        fetch('/api/queue/live', {credentials: 'same-origin', cache: 'no-store'})
            .then(function (r) { if (!r.ok) { throw new Error('unavailable'); } return r.json(); })
            .then(renderQueueList)
            .catch(function () { queueEl.classList.remove('is-visible'); queueEl.replaceChildren(); });
    }

    // 輪詢失敗（網路斷線、登入逾時、central-iam 連不到會議系統）以前是
    // 直接忽略，小工具就一直停在最後一次的進度，看不出已經沒在更新。
    // 連續失敗兩次（約 12 秒，避開單次抖動）就改成顯示「狀態已中斷」，
    // 之後只要有一次成功就恢復正常顯示。
    var STALE_AFTER_FAILED_POLLS = 2;
    var failedPolls = 0;

    function showStaleNotice() {
        if (!wasActive || widget.classList.contains('is-stale')) { return; }
        widget.classList.add('is-stale');
        textEl.textContent = '狀態已中斷，請重新整理 ';
        var refreshButton = document.createElement('button');
        refreshButton.type = 'button';
        refreshButton.className = 'status-refresh-button';
        refreshButton.textContent = '重新整理';
        refreshButton.addEventListener('click', function () { location.reload(); });
        textEl.appendChild(refreshButton);
    }

    function poll() {
        fetch('/api/my-status', {credentials: 'same-origin', cache: 'no-store'})
            .then(function (r) { if (!r.ok) { throw new Error('unavailable'); } return r.json(); })
            .then(function (data) {
                if (!data || data.unavailable) { throw new Error('unavailable'); }
                failedPolls = 0;
                widget.classList.remove('is-stale');
                var meeting = data.meeting;
                if (meeting && meeting.interrupted) {
                    // 工作隨服務重啟而中斷：不是完成，不跳完成提示，也不再更新。
                    titleEl.textContent = meeting.meeting_title || '會議分析';
                    fillEl.style.width = Math.max(0, Math.min(100, meeting.progress_percent || 0)) + '%';
                    textEl.textContent = meeting.message || '';
                    widget.classList.add('is-visible', 'is-stale');
                    queueEl.classList.remove('is-visible');
                    queueEl.replaceChildren();
                    if (welcome) { welcome.classList.add('has-active-status'); }
                    wasActive = false;
                } else if (meeting && meeting.active) {
                    lastTitle = meeting.meeting_title || '會議分析';
                    titleEl.textContent = lastTitle;
                    var percent = Math.max(0, Math.min(100, meeting.progress_percent || 0));
                    fillEl.style.width = percent + '%';
                    textEl.textContent = (meeting.stage || '') + '｜' + (meeting.message || '');
                    loadQueueLive();
                    widget.classList.add('is-visible');
                    if (welcome) { welcome.classList.add('has-active-status'); }
                    wasActive = true;
                } else {
                    if (wasActive) { showCompletionToast(lastTitle); }
                    wasActive = false;
                    widget.classList.remove('is-visible');
                    queueEl.classList.remove('is-visible');
                    queueEl.replaceChildren();
                    if (welcome) { welcome.classList.remove('has-active-status'); }
                }
            })
            .catch(function () {
                failedPolls += 1;
                if (failedPolls >= STALE_AFTER_FAILED_POLLS) { showStaleNotice(); }
            });
    }
    poll();
    setInterval(poll, 6000);
})();
</script>"""


# 中央通知中心：資料由 /api/notifications 依登入者身分取得，HTML 只放一個
# 空容器與短效 CSRF token，不把通知內容直接塞進頁面。這樣其他系統剛送來
# 的通知可以在不重新整理整頁的情況下出現；使用者離開很久再回來時也會從
# 資料庫補回，不依賴當下分頁是否開著。
NOTIFICATION_CENTER_CSS = """
.notification-center{position:relative;display:flex;align-items:center}
.notification-bell{position:relative;width:44px;height:44px;border:1px solid rgba(255,255,255,.14);border-radius:14px;background:rgba(255,255,255,.06);color:#dfe2f5;display:grid;place-items:center;cursor:pointer;transition:.2s;padding:0}
.notification-bell:hover,.notification-bell[aria-expanded="true"]{color:#fff;border-color:rgba(235,103,14,.55);background:rgba(235,103,14,.14);box-shadow:0 0 24px rgba(235,103,14,.2)}
.notification-bell:focus-visible{outline:3px solid #f0b86e;outline-offset:3px}
.notification-bell svg{width:22px;height:22px;display:block}
.notification-badge{position:absolute;top:-5px;right:-5px;min-width:20px;height:20px;padding:0 5px;border-radius:999px;background:#eb670e;color:#fff;border:2px solid #0f1232;display:grid;place-items:center;font-size:10px;font-weight:900;line-height:1}
.notification-badge[hidden]{display:none}
.notification-panel{position:absolute;top:58px;right:0;width:min(420px,calc(100vw - 32px));max-height:min(680px,calc(100vh - 96px));display:flex;flex-direction:column;background:rgba(15,18,50,.98);backdrop-filter:blur(22px);-webkit-backdrop-filter:blur(22px);border:1px solid rgba(255,255,255,.16);border-radius:20px;box-shadow:0 28px 80px rgba(0,0,0,.58),0 0 36px rgba(235,103,14,.12);overflow:hidden;z-index:40;transform-origin:top right;animation:notification-panel-in .18s ease-out}
.notification-panel[hidden]{display:none}
@keyframes notification-panel-in{from{opacity:0;transform:translateY(-8px) scale(.98)}to{opacity:1;transform:none}}
.notification-panel-head{display:flex;align-items:center;justify-content:space-between;gap:14px;padding:18px 18px 14px;border-bottom:1px solid rgba(255,255,255,.1)}
.notification-panel-title{display:flex;align-items:center;gap:9px;font-size:17px;font-weight:850;color:#fff}
.notification-head-actions{display:flex;align-items:center;gap:10px}
.notification-read-all{border:0;background:none;color:#f0b86e;font-size:12px;font-weight:750;padding:7px 2px;cursor:pointer}
.notification-read-all:disabled{color:#6e739e;cursor:default}
.notification-clear-all{border:0;background:none;color:#c4c8df;font-size:12px;font-weight:750;padding:7px 2px;cursor:pointer}
.notification-clear-all:hover{color:#ffaaaa}
.notification-clear-all:disabled{color:#62678e;cursor:default}
.notification-list{overflow-y:auto;overscroll-behavior:contain;padding:8px}
.notification-empty{padding:48px 22px;text-align:center;color:#9297bf;line-height:1.7}
.notification-item{position:relative;padding:14px;border-radius:15px;border:1px solid transparent;transition:.18s}
.notification-item+.notification-item{margin-top:5px}
.notification-item.is-unread{background:linear-gradient(120deg,rgba(235,103,14,.12),rgba(42,53,130,.2));border-color:rgba(235,103,14,.2)}
.notification-item:hover{background-color:rgba(255,255,255,.055)}
.notification-item.is-unread:before{content:"";position:absolute;left:6px;top:21px;width:6px;height:6px;border-radius:50%;background:#eb670e;box-shadow:0 0 10px rgba(235,103,14,.75)}
.notification-main{display:block;width:100%;padding:0 0 0 5px;border:0;background:none;color:inherit;text-align:left;cursor:pointer;font:inherit}
.notification-main:focus-visible{outline:2px solid #f0b86e;outline-offset:4px;border-radius:8px}
.notification-meta{display:flex;align-items:center;justify-content:space-between;gap:12px;color:#8f95be;font-size:11px;margin-bottom:6px}
.notification-source{font-weight:750;color:#c3c7df}
.notification-title{font-size:14px;font-weight:850;color:#fff;line-height:1.4;margin-bottom:4px}
.notification-message{font-size:12px;line-height:1.55;color:#aeb3d2;white-space:pre-wrap;overflow-wrap:anywhere}
.notification-open-hint{display:inline-block;margin-top:8px;color:#f0b86e;font-size:11px;font-weight:750}
.notification-actions{display:flex;gap:9px;margin:12px 0 0 5px}
.notification-action{flex:1;border-radius:10px;padding:9px 12px;font-size:12px;font-weight:800;cursor:pointer;transition:.18s}
.notification-action.approve{border:1px solid rgba(235,103,14,.55);background:linear-gradient(135deg,#eb670e,#b8500b);color:#fff}
.notification-action.reject{border:1px solid rgba(255,255,255,.18);background:rgba(255,255,255,.05);color:#d5d8ea}
.notification-action:hover{transform:translateY(-1px)}
.notification-action:disabled{opacity:.6;cursor:wait;transform:none}
.notification-result{display:inline-flex;margin:11px 0 0 5px;padding:5px 9px;border-radius:999px;font-size:11px;font-weight:800;background:rgba(255,255,255,.07);color:#bec3dc}
.notification-result.approved{background:rgba(52,199,89,.14);color:#8fe5a4;border:1px solid rgba(52,199,89,.25)}
.notification-result.rejected{background:rgba(239,80,80,.12);color:#ffaaaa;border:1px solid rgba(239,80,80,.22)}
.notification-panel-foot{padding:11px 18px;border-top:1px solid rgba(255,255,255,.09);color:#7f85af;font-size:11px;text-align:center}
@media(max-width:800px){.notification-panel{position:fixed;top:68px;left:12px;right:12px;width:auto;max-height:calc(100vh - 84px)}.notification-bell{width:42px;height:42px}.account-identity{display:none}.logout{margin-left:2px}}
@media(max-width:520px){header{padding:0 12px}.account{gap:8px}.account .avatar{display:none}.brand img{max-width:205px;height:auto}.logout{margin-left:0;white-space:nowrap;font-size:13px}}
"""


def notification_center_html(user_id: str) -> str:
    # 通知中心會在同一個已開啟的分頁裡長時間輪詢，token 有效期要跟這次
    # 登入的最長時間一致；沿用表單預設的 15 分鐘會讓使用者稍晚按同意時
    # 莫名收到 CSRF 錯誤，但仍不會比登入 session 活得更久。
    csrf = html.escape(form_token(f"notifications-{user_id}", ttl=SESSION_TTL))
    return f"""
    <div class="notification-center" id="notification-center" data-csrf="{csrf}">
      <button class="notification-bell" id="notification-bell" type="button" aria-label="通知中心" aria-expanded="false" aria-controls="notification-panel">
        <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9Z" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/><path d="M10 21h4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>
        <span class="notification-badge" id="notification-badge" hidden></span>
      </button>
      <section class="notification-panel" id="notification-panel" aria-label="通知中心" hidden>
        <div class="notification-panel-head">
          <div class="notification-panel-title">通知中心</div>
          <div class="notification-head-actions">
            <button class="notification-read-all" id="notification-read-all" type="button" disabled>全部已讀</button>
            <button class="notification-clear-all" id="notification-clear-all" type="button" disabled>清除</button>
          </div>
        </div>
        <div class="notification-list" id="notification-list"><div class="notification-empty">正在載入通知…</div></div>
        <div class="notification-panel-foot">清除後不再顯示；之後的新通知仍會正常出現</div>
      </section>
    </div>
    """


NOTIFICATION_CENTER_SCRIPT = """<script>
(function () {
    var root = document.getElementById('notification-center');
    if (!root) { return; }
    var bell = document.getElementById('notification-bell');
    var panel = document.getElementById('notification-panel');
    var badge = document.getElementById('notification-badge');
    var list = document.getElementById('notification-list');
    var readAll = document.getElementById('notification-read-all');
    var clearAll = document.getElementById('notification-clear-all');
    var csrfToken = root.dataset.csrf;
    var loading = false;
    function formatTime(epochSeconds) {
        if (!epochSeconds) { return ''; }
        try {
            return new Intl.DateTimeFormat('zh-TW', {
                month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'
            }).format(new Date(epochSeconds * 1000));
        } catch (_error) { return ''; }
    }

    function setUnreadCount(count) {
        count = Number(count || 0);
        if (count > 0) {
            badge.textContent = count > 99 ? '99+' : String(count);
            badge.hidden = false;
            bell.setAttribute('aria-label', '通知中心，' + count + ' 則未讀');
        } else {
            badge.hidden = true;
            badge.textContent = '';
            bell.setAttribute('aria-label', '通知中心，沒有未讀通知');
        }
        readAll.disabled = count === 0;
    }

    function postAction(url, payload) {
        payload = payload || {};
        payload.csrf_token = csrfToken;
        return fetch(url, {
            method: 'POST',
            credentials: 'same-origin',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(payload)
        }).then(function (response) {
            if (!response.ok) {
                return response.json().catch(function () { return {}; }).then(function (data) {
                    throw new Error(data.detail || '操作失敗，請稍後再試。');
                });
            }
            return response.json();
        });
    }

    function notificationMain(item) {
        var main = document.createElement('button');
        main.type = 'button';
        main.className = 'notification-main';
        var meta = document.createElement('div');
        meta.className = 'notification-meta';
        var source = document.createElement('span');
        source.className = 'notification-source';
        source.textContent = item.source;
        var time = document.createElement('time');
        time.textContent = formatTime(item.created_at);
        meta.appendChild(source);
        meta.appendChild(time);
        var title = document.createElement('div');
        title.className = 'notification-title';
        title.textContent = item.title;
        var message = document.createElement('div');
        message.className = 'notification-message';
        message.textContent = item.message;
        main.appendChild(meta);
        main.appendChild(title);
        main.appendChild(message);
        if (item.target_url) {
            var hint = document.createElement('span');
            hint.className = 'notification-open-hint';
            hint.textContent = '查看內容 →';
            main.appendChild(hint);
        }
        main.addEventListener('click', function () {
            postAction('/api/notifications/' + encodeURIComponent(item.id) + '/read')
                .then(function () {
                    if (item.target_url) { window.location.href = item.target_url; }
                    else { return loadNotifications(); }
                })
                .catch(showError);
        });
        return main;
    }

    function showError(error) {
        var empty = document.createElement('div');
        empty.className = 'notification-empty';
        empty.textContent = error && error.message ? error.message : '通知暫時無法載入。';
        list.replaceChildren(empty);
    }

    function render(data) {
        setUnreadCount(data.unread_count);
        var items = Array.isArray(data.notifications) ? data.notifications : [];
        clearAll.disabled = items.length === 0;
        if (!items.length) {
            var empty = document.createElement('div');
            empty.className = 'notification-empty';
            empty.appendChild(document.createTextNode('目前沒有通知'));
            list.replaceChildren(empty);
            return;
        }
        var fragment = document.createDocumentFragment();
        items.forEach(function (item) {
            var article = document.createElement('article');
            article.className = 'notification-item' + (item.is_unread ? ' is-unread' : '');
            article.appendChild(notificationMain(item));

            if (item.action_type === 'approve_reject' && item.action_status === 'pending') {
                var actions = document.createElement('div');
                actions.className = 'notification-actions';
                [['approved', '同意', 'approve'], ['rejected', '不同意', 'reject']].forEach(function (definition) {
                    var action = document.createElement('button');
                    action.type = 'button';
                    action.className = 'notification-action ' + definition[2];
                    action.textContent = definition[1];
                    action.addEventListener('click', function () {
                        Array.from(actions.querySelectorAll('button')).forEach(function (button) { button.disabled = true; });
                        postAction('/api/notifications/' + encodeURIComponent(item.id) + '/respond', {decision: definition[0]})
                            .then(loadNotifications)
                            .catch(showError);
                    });
                    actions.appendChild(action);
                });
                article.appendChild(actions);
            } else if (item.action_type === 'approve_reject') {
                var result = document.createElement('span');
                result.className = 'notification-result ' + item.action_status;
                result.textContent = item.action_status === 'approved' ? '已同意' : '已不同意';
                article.appendChild(result);
            }
            fragment.appendChild(article);
        });
        list.replaceChildren(fragment);
    }

    function loadNotifications() {
        if (loading) { return Promise.resolve(); }
        loading = true;
        return fetch('/api/notifications?limit=40', {credentials: 'same-origin'})
            .then(function (response) {
                if (!response.ok) { throw new Error('通知暫時無法載入。'); }
                return response.json();
            })
            .then(render)
            .catch(function (error) {
                if (!panel.hidden) { showError(error); }
            })
            .finally(function () { loading = false; });
    }

    function setOpen(open) {
        panel.hidden = !open;
        bell.setAttribute('aria-expanded', open ? 'true' : 'false');
        if (open) { loadNotifications(); }
    }

    bell.addEventListener('click', function () { setOpen(panel.hidden); });
    readAll.addEventListener('click', function () {
        postAction('/api/notifications/read-all').then(loadNotifications).catch(showError);
    });
    clearAll.addEventListener('click', function () {
        if (!confirm('確定要清除目前所有通知嗎？清除後不會再顯示這些通知。')) { return; }
        postAction('/api/notifications/clear').then(loadNotifications).catch(showError);
    });
    document.addEventListener('click', function (event) {
        if (!panel.hidden && !root.contains(event.target)) { setOpen(false); }
    });
    document.addEventListener('keydown', function (event) {
        if (event.key === 'Escape' && !panel.hidden) { setOpen(false); bell.focus(); }
    });
    document.addEventListener('visibilitychange', function () {
        if (!document.hidden) { loadNotifications(); }
    });

    window.refreshNotificationCenter = loadNotifications;
    window.openNotificationCenter = function () { setOpen(true); };
    loadNotifications();
    setInterval(loadNotifications, 15000);
})();
</script>"""


def account_page(title: str, content: str) -> str:
    return f"""
    <!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>{html.escape(title)}｜AI 工具間</title>
    <link rel="icon" type="image/png" href="/static/favicon.png">
    <style>
    *{{box-sizing:border-box}} body{{font-family:Inter,system-ui,-apple-system,sans-serif;background:#12163f;background-image:radial-gradient(circle at 15% 12%,rgba(235,103,14,.16) 0%,transparent 45%),radial-gradient(circle at 85% 88%,rgba(255,255,255,.05) 0%,transparent 50%);background-attachment:fixed;color:#ffffff;margin:0;min-height:100vh}}
    main{{position:relative;z-index:1;max-width:480px;margin:6vh auto;background:rgba(42,53,130,.4);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);padding:40px;border:1px solid rgba(255,255,255,.14);border-radius:24px;box-shadow:0 24px 70px rgba(0,0,0,.5);transition:.3s}}
    main:hover{{border-color:rgba(235,103,14,.55);box-shadow:0 24px 70px rgba(0,0,0,.5),0 0 44px rgba(235,103,14,.22)}}
    h1{{color:#ffffff;margin:0 0 10px;font-size:30px}} label{{display:block;margin:18px 0 7px;font-weight:750;color:#dcdff2}}
    input,select{{width:100%;padding:13px 14px;border:1px solid rgba(255,255,255,.14);border-radius:12px;background:rgba(8,10,32,.45);color:#ffffff;font-size:16px;outline:none}}
    input::placeholder{{color:#8388b0}}
    input:focus,select:focus{{border-color:#eb670e;box-shadow:0 0 0 4px rgba(235,103,14,.22)}}
    button,.button{{display:block;width:100%;margin-top:24px;padding:14px;border:0;border-radius:12px;background:linear-gradient(135deg,#eb670e,#b8500b);color:white;font-size:16px;font-weight:750;text-align:center;text-decoration:none;cursor:pointer;box-shadow:0 10px 26px rgba(235,103,14,.35);transition:.2s}}
    .button.secondary{{background:rgba(255,255,255,.04);color:#eb670e;border:1px solid rgba(235,103,14,.4);box-shadow:none}}
    .button.secondary:hover{{background:rgba(235,103,14,.1);border-color:rgba(235,103,14,.65)}}
    small,.muted{{color:#9fa4d1}} .error{{background:rgba(159,18,57,.18);color:#fda4af;padding:12px;border-radius:10px;border:1px solid rgba(159,18,57,.4)}}
    a{{color:#eb670e;font-weight:650}} .links{{display:flex;flex-wrap:wrap;justify-content:center;gap:10px 22px;margin-top:22px}} .links a{{white-space:nowrap}} .brand{{font-size:13px;letter-spacing:.12em;color:#eb670e;font-weight:800;text-transform:uppercase;margin-bottom:18px}}
    .logo-mark{{display:block;height:44px;margin:0 auto 24px}}
    </style>{THEME_HEAD}</head><body class="account-page"><main><img class="logo-mark" src="/static/logo.png" alt="示範科技">{content}</main>{BFCACHE_BUSTER_SCRIPT}{SESSION_WATCH_SCRIPT}{THEME_SCRIPT}<script src="/static/databg.js" defer></script></body></html>
    """


LOGIN_NOTICES = {
    "kicked": "您的帳號已在其他裝置登入，這個裝置已被登出。同一帳號同時只能在一個裝置上維持登入狀態，請重新登入。",
}


def login_page_html(hidden_inputs: str = "", portal_login: bool = False, notice: str = "") -> str:
    if portal_login:
        hidden_inputs += (
            f'<input type="hidden" name="portal_login" value="1">'
            f'<input type="hidden" name="csrf_token" value="{html.escape(form_token("portal-login"))}">'
        )
    notice_html = (
        f"<p class='error' style='margin-bottom:22px'>{html.escape(LOGIN_NOTICES[notice])}</p>"
        if notice in LOGIN_NOTICES
        else ""
    )
    first_login_hint = (
        "<p class='muted' style='margin-bottom:22px;background:rgba(255,255,255,.06);"
        "border:1px solid rgba(255,255,255,.14);border-radius:10px;padding:12px 14px;text-align:left'>"
        "首次登入的帳號，密碼預設與帳號（員工編號）相同，請全部輸入小寫；登入後系統會要求您立即設定新密碼。</p>"
    )
    return account_page(
        "中央登入",
        f"""<div class="brand">SECURE ACCESS</div><h1>登入AI 工具間</h1>{first_login_hint}{notice_html}<form method="post" action="/login">{hidden_inputs}<label for="username">帳號／員工編號</label><input id="username" name="username" autocomplete="username" placeholder="請輸入帳號" required autofocus><label for="password">密碼</label><input id="password" name="password" type="password" autocomplete="current-password" placeholder="請輸入密碼" required><button type="submit">登入平台</button></form><div class="links login-recovery-link"><a href="/forgot-password">忘記密碼</a></div>""",
    )


def escape_or_dash(value) -> str:
    """f-string 表達式裡不能直接寫帶反斜線跳脫的字串常值，這個小工具把
    「有值就跳脫、沒值就顯示灰色破折號」的重複邏輯抽出來，避免每個要顯示
    可能是 NULL 的欄位（部門、身份…）的地方都要各自組字串。"""
    return html.escape(value) if value else '<span class="muted">—</span>'


def support_contact_section_html() -> str:
    """首頁跟 /portal 共用的「SOS 求救站」聯絡窗口區塊，資料來源見
    SUPPORT_CONTACTS——沒有聯絡人時整段不顯示，跟 EXTENSION_DIRECTORY
    的作法一樣。「施工進度」小卡片（連到管理部 TODO，見 iam.progress_html）固定放在聯絡
    人卡片後面，跟這個區塊的可見性綁在一起，不用另外判斷。"""
    if not SUPPORT_CONTACTS:
        return ""
    cards = "".join(
        f'<div class="contact-card"{_easter_egg_attrs(item)}><div class="contact-icon">{card_icon_html("support")}</div>'
        f'<div class="contact-info"><div class="contact-name">{html.escape(item["name"])}</div>'
        f'<div class="contact-dept">{html.escape(item["department"])}</div></div>'
        f'<div class="contact-ext">分機 {html.escape(item["extension"])}</div></div>'
        for item in SUPPORT_CONTACTS
    )
    # 只有真的有卡片設了彩蛋才附上彈出圖片的腳本。
    egg_script = EASTER_EGG_SCRIPT if any(item.get("easter_egg") for item in SUPPORT_CONTACTS) else ""
    return f"""
    <section class="menu-section"><h2>SOS 求救站</h2>
    <p class="contact-lead">操作時如有任何問題，歡迎聯繫以下管理員。</p>
    <div class="contact-grid">{cards}{progress_entry_card_html()}</div>
    </section>{egg_script}
    """


def _easter_egg_attrs(item: dict) -> str:
    """聯絡人卡片的彩蛋屬性：SUPPORT_CONTACTS 項目有 "easter_egg"（圖片檔名）
    時，回傳 data-egg／data-egg-name 兩個屬性，沒有就回傳空字串，一般卡片
    的 HTML 完全不變。圖片一律從 /static/ 讀（檔名需在 static_assets.py 的白
    名單內），這裡不接受路徑，避免設定檔被誤填成任意網址。"""
    egg = item.get("easter_egg")
    if not egg:
        return ""
    return f' data-egg="/static/{html.escape(egg, quote=True)}" data-egg-name="{html.escape(item["name"], quote=True)}"'


def support_contact_list_html() -> str:
    """窄版頁面（account_page，例如「權限不足」）用的 SOS 聯絡窗口：同一份
    SUPPORT_CONTACTS，但是排成一欄的小清單、自帶樣式，不需要首頁那一整套卡片
    CSS。沒有聯絡人時回傳空字串。"""
    if not SUPPORT_CONTACTS:
        return ""
    rows = "".join(
        f'<li><span class="who">{html.escape(item["name"])}<small> {html.escape(item["department"])}</small></span>'
        f'<span class="ext">分機 {html.escape(item["extension"])}</span></li>'
        for item in SUPPORT_CONTACTS
    )
    return f"""
    <style>
    .sos-list{{list-style:none;margin:10px 0 0;padding:0}}
    .sos-list li{{display:flex;justify-content:space-between;align-items:baseline;gap:12px;padding:10px 0;border-bottom:1px solid rgba(255,255,255,.1)}}
    .sos-list li:last-child{{border-bottom:0}}
    .sos-list .who{{font-weight:750}} .sos-list .ext{{color:#eb670e;font-weight:800;white-space:nowrap}}
    </style>
    <p class="muted" style="margin:22px 0 0">如有疑問，請聯繫以下管理員：</p>
    <ul class="sos-list">{rows}</ul>
    """


# 聯絡人卡片的小彩蛋：點到帶有 data-egg 的卡片，就在畫面中央彈出一張圖，
# 點任何地方或按 Esc 關閉。刻意不給游標／聚焦提示，讓它維持是個彩蛋；圖片在
# 頁面載入後先預載，第一次點擊就不會看到圖片慢慢出現。樣式在
# SUPPORT_CONTACT_CSS（.egg-overlay／.egg-img）。
EASTER_EGG_SCRIPT = """<script>
(function () {
    var cards = document.querySelectorAll('.contact-card[data-egg]');
    if (!cards.length) return;
    var overlay = null;
    function close() {
        if (!overlay) return;
        var node = overlay;
        overlay = null;
        document.removeEventListener('keydown', onKey);
        node.classList.remove('is-open');
        setTimeout(function () { node.remove(); }, 250);
    }
    function onKey(event) {
        if (event.key === 'Escape') close();
    }
    function open(src, name) {
        if (overlay) return;
        overlay = document.createElement('div');
        overlay.className = 'egg-overlay';
        overlay.setAttribute('role', 'dialog');
        overlay.setAttribute('aria-modal', 'true');
        overlay.setAttribute('aria-label', name);
        var img = document.createElement('img');
        img.className = 'egg-img';
        img.src = src;
        img.alt = name;
        overlay.appendChild(img);
        overlay.addEventListener('click', close);
        document.body.appendChild(overlay);
        document.addEventListener('keydown', onKey);
        requestAnimationFrame(function () {
            requestAnimationFrame(function () { overlay && overlay.classList.add('is-open'); });
        });
    }
    cards.forEach(function (card) {
        new Image().src = card.dataset.egg;
        card.addEventListener('click', function () { open(card.dataset.egg, card.dataset.eggName || ''); });
    });
})();
</script>"""


# 「SOS 求救站」聯絡窗口卡片的樣式，首頁跟 /portal 各自的 <style> 區塊都
# 會內嵌這一段，確保兩邊卡片長相一致；沿用既有卡片（.menu-tile／
# .system-card）同一套玻璃擬態＋橘色強調色的視覺語言，不是另外設計一套。
# 「施工進度」卡片沿用同一個 .contact-card 外型，只在 PROGRESS_ENTRY_CARD_CSS
# 疊加少數幾條差異樣式（見 iam.progress_html），這裡一併內嵌，不用另外
# 改首頁／portal 的 <style> 區塊。
SUPPORT_CONTACT_CSS = (
    """
.contact-lead{color:#9fa4d1;font-size:14px;margin:0 0 16px}
.contact-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:14px}
.contact-card{display:flex;align-items:center;gap:14px;padding:16px 20px;background:rgba(42,53,130,.4);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);border:1px solid rgba(255,255,255,.14);border-radius:16px;transition:.25s}
.contact-card:hover{border-color:rgba(235,103,14,.55);box-shadow:0 12px 30px rgba(0,0,0,.35),0 0 24px rgba(235,103,14,.18);transform:translateY(-2px)}
.contact-icon{width:44px;height:44px;border-radius:12px;background:rgba(235,103,14,.16);color:#eb670e;display:grid;place-items:center;font-size:20px;flex-shrink:0}
.contact-info{flex:1;min-width:0}
.contact-name{font-weight:800;color:#ffffff;font-size:15px}
.contact-dept{color:#9fa4d1;font-size:12px;margin-top:2px}
.contact-ext{color:#eb670e;font-weight:800;font-size:15px;white-space:nowrap}
.egg-overlay{position:fixed;inset:0;z-index:10000;display:grid;place-items:center;padding:24px;background:rgba(10,12,34,.72);backdrop-filter:blur(6px);-webkit-backdrop-filter:blur(6px);opacity:0;transition:opacity .2s ease}
.egg-overlay.is-open{opacity:1}
.egg-img{display:block;max-width:min(92vw,560px);max-height:82vh;width:auto;height:auto;border-radius:18px;box-shadow:0 24px 60px rgba(0,0,0,.5);transform:scale(.55) rotate(-5deg);transition:transform .38s cubic-bezier(.2,1.4,.4,1)}
.egg-overlay.is-open .egg-img{transform:none}
@media (prefers-reduced-motion:reduce){.egg-overlay,.egg-img{transition:none}.egg-img{transform:none}}
"""
    + PROGRESS_ENTRY_CARD_CSS
)


def menu_tile_html(icon: str, label: str, url: str, identifier: str, in_maintenance: bool) -> str:
    """首頁「公司系統」選單裡一張卡片——維護中時整張卡片變灰、不再連去
    該系統本身，改連到 /maintenance/{identifier} 顯示維護說明；identifier
    是 client_id（AI 會議整理系統／去識別化系統）或 OTHER_COMPANY_SYSTEMS
    項目的 "key"（Web UI），兩者共用同一個維護說明頁路由。"""
    if in_maintenance:
        return (
            f'<a class="menu-tile is-maintenance" href="/maintenance/{html.escape(identifier)}">'
            f'<span class="menu-icon">{card_icon_html(icon)}</span>{html.escape(label)}'
            f'<span class="maintenance-badge">維護中</span></a>'
        )
    return f'<a class="menu-tile" href="{html.escape(url)}"><span class="menu-icon">{card_icon_html(icon)}</span>{html.escape(label)}</a>'


# 維護中卡片的灰階樣式，首頁（.menu-tile）跟 /portal（.system-card）各自
# 的 <style> 區塊都會內嵌這一段——刻意不用鮮豔色或紅色警示，維護是預期
# 中的正常操作，不是錯誤，用低對比的灰階＋琥珀色小標籤，安靜地跟正常
# 卡片區分開來，同時保留跟其他卡片一致的版面（圓角、間距、hover 過渡）。
MAINTENANCE_CARD_CSS = """
.maintenance-badge{font-size:11px;font-weight:800;letter-spacing:.03em;color:#f0b86e;background:rgba(235,167,14,.14);border:1px solid rgba(235,167,14,.35);padding:3px 9px;border-radius:999px;flex-shrink:0;white-space:nowrap}
.menu-tile.is-maintenance{background:rgba(255,255,255,.03);border-color:rgba(255,255,255,.1);color:#9195b8}
.menu-tile.is-maintenance:hover{border-color:rgba(255,255,255,.18);box-shadow:none;transform:none}
.menu-tile.is-maintenance .menu-icon{background:rgba(255,255,255,.06);color:#9195b8}
.menu-tile .maintenance-badge{margin-left:auto}
.system-card.is-maintenance{position:relative;background:rgba(255,255,255,.03);border-color:rgba(255,255,255,.1)}
.system-card.is-maintenance:hover{transform:none;border-color:rgba(255,255,255,.18);box-shadow:0 10px 30px rgba(0,0,0,.35)}
.system-card.is-maintenance .system-icon{background:rgba(255,255,255,.06);color:#9195b8}
.system-card.is-maintenance h2{color:#c7cae3}
.system-card.is-maintenance p{color:#82869f}
.system-card .maintenance-badge{position:absolute;top:26px;right:26px}
.system-card .maintenance-link{color:#f0b86e}
"""

LIVE_CLOCK_SCRIPT = """<script>
(function () {
    var el = document.getElementById('live-clock');
    if (!el) { return; }
    function tick() {
        var now = new Date();
        var h = String(now.getHours()).padStart(2, '0');
        var m = String(now.getMinutes()).padStart(2, '0');
        el.textContent = h + ':' + m;
    }
    tick();
    setInterval(tick, 1000);
})();
</script>"""

# /portal 標題列下方的全平台 AI 請求狀態列。只顯示 Gateway 回報的聚合
# 數字，不把 task_id、檔名、提示詞或來源使用者等其他人的資訊送到瀏覽器。
AI_QUEUE_STATUS_CSS = """
.ai-queue-status-bar{position:sticky;top:76px;z-index:2;min-height:38px;display:flex;align-items:center;justify-content:center;gap:9px;padding:8px 20px;background:rgba(15,18,50,.9);backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);border-bottom:1px solid rgba(255,255,255,.1);color:#c9ccec;font-size:12px;font-weight:700;letter-spacing:.01em}
.ai-queue-status-dot{width:8px;height:8px;border-radius:50%;background:#73789e;box-shadow:0 0 0 3px rgba(115,120,158,.15);flex:none}
.ai-queue-status-bar.is-idle .ai-queue-status-dot{background:#55d68b;box-shadow:0 0 0 3px rgba(85,214,139,.16)}
.ai-queue-status-bar.is-busy .ai-queue-status-dot{background:#f0b86e;box-shadow:0 0 0 3px rgba(240,184,110,.17)}
.ai-queue-status-bar.is-unavailable{color:#858aad}
"""


AI_QUEUE_STATUS_SCRIPT = """<script>
(function () {
    var bar = document.getElementById('ai-queue-status-bar');
    var textEl = document.getElementById('ai-queue-status-text');
    if (!bar || !textEl) { return; }

    function render(data) {
        bar.classList.remove('is-idle', 'is-busy', 'is-unavailable');
        if (!data || !data.available) {
            bar.classList.add('is-unavailable');
            textEl.textContent = 'AI 請求狀態暫時無法取得';
            return;
        }
        var total = Number(data.total || 0);
        var queued = Number(data.queued || 0);
        var running = Number(data.running || 0);
        if (total <= 0) {
            bar.classList.add('is-idle');
            textEl.textContent = 'AI 服務目前沒有等待或執行中的請求';
            return;
        }
        bar.classList.add('is-busy');
        var details = [];
        if (queued > 0) { details.push(queued + ' 個等待'); }
        if (running > 0) { details.push(running + ' 個執行中'); }
        textEl.textContent = '目前有 ' + total + ' 個 AI API 請求' +
            (details.length ? '（' + details.join('、') + '）' : '');
    }

    function refresh() {
        fetch('/api/queue-summary', {credentials: 'same-origin', cache: 'no-store'})
            .then(function (response) {
                if (!response.ok) { throw new Error('status unavailable'); }
                return response.json();
            })
            .then(render)
            .catch(function () { render(null); });
    }
    refresh();
    setInterval(refresh, 6000);
})();
</script>"""


# 「自己的會議分析工作進度」小工具，跟行事曆共用同一套白色玻璃感樣式
# （都是放在橘色漸層歡迎卡片裡），預設隱藏（.is-visible 才顯示），沒有
# 進行中的工作時整個卡片不佔版面。toast 是完成時跳出來的提示卡，樣式
# 沿用頁面其餘深色玻璃卡片的語言（跟 .calendar-widget 的白色玻璃刻意
# 不同，因為 toast 浮在整個頁面上，不是疊在歡迎卡片的漸層背景上）。
MEETING_STATUS_WIDGET_CSS = """
.status-widget{background:rgba(255,255,255,.08);backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);border:1px solid rgba(255,255,255,.22);border-radius:18px;padding:18px 20px;min-width:0;display:none}
.status-widget.is-visible{display:block}
.status-title{font-size:13px;font-weight:800;color:#ffffff;margin-bottom:10px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:220px}
.status-track{width:100%;height:8px;background:rgba(255,255,255,.2);border-radius:999px;overflow:hidden;margin-bottom:8px}
.status-fill{height:100%;width:0;background:#ffffff;border-radius:999px;transition:width .4s ease}
.status-text{font-size:11px;color:rgba(255,255,255,.8)}
.status-widget.is-stale .status-text{color:#ffd9a8;font-weight:750}
.status-widget.is-stale .status-fill{opacity:.45}
.status-refresh-button{margin-left:6px;border:1px solid rgba(255,255,255,.3);background:rgba(255,255,255,.08);color:#ffffff;font-size:10px;font-weight:750;padding:3px 9px;border-radius:999px;cursor:pointer;transition:.18s}
.status-refresh-button:hover{background:rgba(255,255,255,.18)}
.status-queue{margin-top:14px;padding-top:12px;border-top:1px solid rgba(255,255,255,.14);font-size:11px;color:rgba(255,255,255,.8);display:none}
.status-queue.is-visible{display:block}
.queue-dashboard-header{font-weight:750;color:#ffffff;margin-bottom:8px}
.queue-dashboard-list{display:flex;flex-direction:column;gap:6px;max-height:180px;overflow-y:auto}
.queue-dashboard-row{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 8px;border-radius:8px;background:rgba(255,255,255,.06)}
.queue-dashboard-row.is-self{background:rgba(235,103,14,.22);outline:1px solid rgba(235,103,14,.4)}
.queue-dashboard-label{flex:0 0 auto;font-weight:700;color:#ffffff;white-space:nowrap}
.queue-dashboard-owner{flex:1 1 auto;color:rgba(255,255,255,.75);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.queue-cut-in-button{flex:0 0 auto;border:1px solid rgba(255,255,255,.3);background:rgba(255,255,255,.08);color:#ffffff;font-size:10px;font-weight:750;padding:4px 9px;border-radius:999px;cursor:pointer;transition:.18s}
.queue-cut-in-button:hover{background:rgba(235,103,14,.3);border-color:rgba(235,103,14,.6)}
.queue-cut-in-button:disabled{opacity:.65;cursor:wait}
.completion-toast{position:fixed;top:92px;right:24px;max-width:340px;background:rgba(15,18,50,.95);backdrop-filter:blur(12px);-webkit-backdrop-filter:blur(12px);border:1px solid rgba(235,103,14,.5);border-radius:14px;padding:16px 18px;color:#ffffff;box-shadow:0 20px 50px rgba(0,0,0,.5);z-index:50;display:flex;gap:12px;align-items:flex-start;transform:translateX(120%);transition:transform .3s ease;cursor:pointer}
.completion-toast.is-visible{transform:translateX(0)}
.completion-toast-body{flex:1}
.completion-toast-title{font-weight:800;font-size:14px;margin-bottom:4px}
.completion-toast-desc{font-size:12px;color:#9fa4d1}
.completion-toast-hint{font-size:11px;color:#f0b86e;font-weight:750;margin-top:7px}
"""

# /portal 歡迎區的小工具固定維持單一橫列。會議進度卡只有工作進行中才
# 會出現；用不換行的 flex 之後，它出現時不會再把行事曆擠到第二列。
# 三張卡片的基準寬度依儀表板參考圖分配，窄螢幕放不下時讓這個區域本身
# 橫向捲動，仍維持單列，也不會把整個頁面撐出水平捲軸。
WELCOME_WIDGETS_CSS = """
.welcome-widgets{width:100%;display:flex;flex-flow:row nowrap;gap:16px;align-items:stretch;justify-content:flex-end;justify-content:safe flex-end;overflow-x:auto;overscroll-behavior-x:contain;scrollbar-width:thin;scrollbar-color:rgba(255,255,255,.3) transparent;padding-bottom:2px}
.welcome-widgets::-webkit-scrollbar{height:6px}
.welcome-widgets::-webkit-scrollbar-thumb{background:rgba(255,255,255,.3);border-radius:999px}
.welcome-widgets>.status-widget{flex:0 1 420px;min-width:300px}
.welcome-widgets>.status-widget .status-title{max-width:none}
.welcome-widgets>.weather-widget{flex:0 1 250px;min-width:230px}
.welcome-widgets>.calendar-widget{flex:0 1 300px;min-width:270px}
.welcome:not(.has-active-status)>.welcome-widgets{width:auto;flex:0 1 586px}
.welcome.has-active-status{flex-direction:column;align-items:stretch;gap:24px}
.welcome.has-active-status>.welcome-text{flex:none}
.welcome.has-active-status>.welcome-widgets{width:100%;flex:none;justify-content:flex-start}
"""


# 後台管理頁面（/admin、/admin/users…）底部「返回系統管理／返回系統總覽」
# 那顆浮動膠囊的樣式——這幾個頁面各自組自己的 <style> 區塊（跟 account_page()
# 本身的樣式是分開的兩層），共用同一個常數才不會每個頁面各自貼一份一模
# 一樣的 CSS，改一次全部生效。
ADMIN_FLOATING_NAV_CSS = """
.floating-nav{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:#ffffffee;backdrop-filter:blur(6px);padding:12px 26px;border-radius:999px;box-shadow:0 14px 34px #16384a26;z-index:20;margin:0}
"""


# 系統管理頂層分頁（帳號管理／管理日誌／系統維護設定／API 排隊）共用的
# 分頁式浮動列，取代舊版只有純文字連結的 ADMIN_FLOATING_NAV_CSS——原本
# 只有 /admin/audit、/admin/maintenance、/admin/queue 三頁在用，帳號管理
# 卻還是舊樣式，兩種底部列並存看起來像兩個不同的產品；獨立成共用元件放在
# 這裡（而不是留在 routes/admin_ops.py），這樣 routes/admin_users.py 也
# 能直接 import，不需要跨 routes 檔案互相引用。
ADMIN_OPS_NAV_CSS = """
.admin-ops-nav{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);display:flex;align-items:center;gap:6px;max-width:calc(100vw - 28px);padding:7px;background:rgba(15,18,50,.92);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);border:1px solid rgba(255,255,255,.14);border-radius:18px;box-shadow:0 16px 42px rgba(0,0,0,.4);z-index:20;overflow-x:auto;scrollbar-width:none}
.admin-ops-nav::-webkit-scrollbar{display:none}
.admin-ops-nav a{display:flex;align-items:center;justify-content:center;gap:7px;min-height:40px;padding:9px 14px;border:1px solid transparent;border-radius:12px;color:#aeb4d5;font-size:12px;font-weight:750;line-height:1;text-decoration:none;white-space:nowrap;transition:background .18s,border-color .18s,color .18s,transform .18s}
.admin-ops-nav a:hover{background:rgba(255,255,255,.08);border-color:rgba(255,255,255,.1);color:#fff;transform:translateY(-1px)}
.admin-ops-nav a.is-active{background:linear-gradient(135deg,#eb670e,#b8500b);border-color:rgba(255,255,255,.13);color:#fff;box-shadow:0 8px 20px rgba(235,103,14,.3)}
.admin-ops-nav .card-icon-svg{width:16px;height:16px;flex:0 0 16px}
[data-theme="light"] .admin-ops-nav{background:rgba(255,255,255,.94);border-color:var(--theme-border);box-shadow:0 14px 34px rgba(33,44,70,.16)}
[data-theme="light"] .admin-ops-nav a{color:#667085}
[data-theme="light"] .admin-ops-nav a:hover{background:#f3f4f8;border-color:var(--theme-border);color:#172033}
[data-theme="light"] .admin-ops-nav a.is-active{color:#fff;border-color:transparent}
@media(max-width:520px){.admin-ops-nav{bottom:14px;width:max-content;max-width:calc(100vw - 20px);gap:3px;padding:5px;border-radius:15px}.admin-ops-nav a{gap:5px;min-height:38px;padding:8px 10px;font-size:11px}.admin-ops-nav .card-icon-svg{width:14px;height:14px;flex-basis:14px}}
"""


def admin_ops_nav(active: str) -> str:
    """系統管理頂層分頁共用的分頁列；active 是目前所在分頁的 key，
    決定哪個分頁要套用 .is-active 高亮樣式，也直接拿來查
    iam.icons.card_icon_html 的圖示。"帳號管理"排第一個，跟 /admin 首頁
    卡片的排列順序一致。"""
    tabs = (
        ("user", "帳號管理", "/admin/users"),
        ("department", "部門架構", "/admin/departments"),
        ("audit", "管理日誌", "/admin/audit"),
        ("maintenance", "系統維護設定", "/admin/maintenance"),
        ("queue", "API 排隊", "/admin/queue"),
        ("home", "回到主頁", "/portal"),
    )
    links = "".join(
        f'''<a class="{"is-active" if key == active else ""}" href="{href}"'''
        f'''{' aria-current="page"' if key == active else ""}>'''
        f'''{card_icon_html(key)}<span>{label}</span></a>'''
        for key, label, href in tabs
    )
    return f'<nav class="admin-ops-nav" aria-label="系統管理分頁">{links}</nav>'
