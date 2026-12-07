// 登入由中央 IAM 管理。管理畫面的 API（/api/admin、/v2/tasks）一旦回 401，代表 session
// 已到期（或被登出），直接導回 /login 重新驗證，而不是留在一個什麼都載不出來的畫面。
// 只處理這兩類路徑：「LLM 測試」等分頁用的是使用者輸入的 API Key，回 401 是金鑰錯誤。
(() =>{
    const nativeFetch = window.fetch.bind(window);
    const sessionPaths = /^\/(api\/admin|v2\/tasks)(\/|$)/;
    window.fetch = async (input, init) =>{
        const response = await nativeFetch(input, init);
        if (response.status === 401) {
            const url = new URL(typeof input === 'string' ? input : (input.url || String(input)), window.location.href);
            if (url.origin === window.location.origin && sessionPaths.test(url.pathname)) {
                window.location.href = '/login';
            }
        }
        return response;
    };
})();

let currentKeys = [];
let currentLogs = [];
let currentQueueTasks = [];
let currentClusterNodes = [];
let activeTab = 'dashboard';
let queueAutoRefreshInterval = null;
let editingTaskId = null;
let keyVisibilityMap = {};

document.addEventListener('DOMContentLoaded', () =>{
    initApp();
});

function initApp() {
    fillGatewayUrlExamples();
    setupTabNavigation();
    fetchDashboardData();
    fetchQueueTasks();
    fetchClusterNodes();
    initLlmPlayground();
    initLiveStream();
    setupEventListeners();
    startQueueAutoRefresh();
}

// API 串接說明裡的範例網址：用使用者現在實際連進來的網址，不寫死任何主機。
function fillGatewayUrlExamples() {
    document.querySelectorAll('.payload-box code').forEach(el =>{
        if (el.textContent.includes('<GATEWAY_URL>')) {
            el.textContent = el.textContent.split('<GATEWAY_URL>').join(window.location.origin);
        }
    });
}

// ----------------- Tab 分頁導覽 -----------------
function setupTabNavigation() {
    const tabButtons = document.querySelectorAll('.nav-tab');
    
    tabButtons.forEach(btn =>{
        btn.addEventListener('click', () =>{
            const targetTab = btn.getAttribute('data-tab');
            if (!targetTab) return;
            
            tabButtons.forEach(b =>b.classList.remove('active'));
            btn.classList.add('active');
            
            document.querySelectorAll('.tab-page-content').forEach(c =>{
                c.classList.remove('active');
            });
            
            let targetEl = null;
            if (targetTab === 'dashboard') targetEl = document.getElementById('tabContentDashboard');
            else if (targetTab === 'ollama') targetEl = document.getElementById('tabContentOllama');
            else if (targetTab === 'whisper') targetEl = document.getElementById('tabContentWhisper');
            else if (targetTab === 'llm-test') {
                targetEl = document.getElementById('tabContentLlmTest');
                updateLlmPlaygroundControls();
            }
            else if (targetTab === 'live-logs') {
                targetEl = document.getElementById('tabContentLiveLogs');
                if (!isLiveStreamPaused && !liveStreamEventSource) {
                    startLiveStream();
                }
            }
            else if (targetTab === 'queue') targetEl = document.getElementById('tabContentQueue');
            else if (targetTab === 'cluster') targetEl = document.getElementById('tabContentCluster');
            
            if (targetEl) {
                targetEl.classList.add('active');
            }
            
            activeTab = targetTab;
            if (activeTab === 'queue') {
                fetchQueueTasks();
            } else if (activeTab === 'cluster') {
                fetchClusterNodes();
            }
        });
    });
}

function startQueueAutoRefresh() {
    if (queueAutoRefreshInterval) clearInterval(queueAutoRefreshInterval);
    queueAutoRefreshInterval = setInterval(() =>{
        const toggle = document.getElementById('autoRefreshQueueToggle');
        if (toggle && toggle.checked && activeTab === 'queue') {
            fetchQueueTasks();
        }
    }, 2000);
}

// ----------------- 資料獲取與 API 呼叫 -----------------
async function fetchDashboardData() {
    try {
        await Promise.all([
            fetchStats(),
            fetchKeys(),
            fetchLogs('ollama'),
            fetchLogs('whisper'),
            fetchQueueTasks()
        ]);
    } catch (e) {
        console.error('Error fetching dashboard data:', e);
    }
}

async function fetchStats() {
    try {
        const res = await fetch('/api/admin/stats');
        if (!res.ok) return;
        const data = await res.json();
        
        const statOllama = document.getElementById('statOllama');
        if (statOllama) {
            if (data.local_ollama_online) {
                statOllama.textContent = '本地在線';
            } else if (data.cluster_ollama_online) {
                statOllama.textContent = `叢集在線 (${data.online_workers_count || 1} 節點)`;
            } else {
                statOllama.textContent = '離線';
            }
        }
        
        const statKeys = document.getElementById('statKeys');
        if (statKeys) statKeys.textContent = `${data.active_keys || 0} / ${data.total_keys || 0}`;
        
        const statRequests = document.getElementById('statRequests');
        if (statRequests) statRequests.textContent = data.total_requests || 0;
        
        const statTokens = document.getElementById('statTokens');
        if (statTokens) statTokens.textContent = formatTokens(data.total_tokens || 0);

        const statLlmRequests = document.getElementById('statLlmRequests');
        if (statLlmRequests) statLlmRequests.textContent = data.llm ? (data.llm.requests || 0) : 0;

        const statLlmTokens = document.getElementById('statLlmTokens');
        if (statLlmTokens) statLlmTokens.textContent = formatTokens(data.llm ? (data.llm.tokens || 0) : 0);

        const statAudioRequests = document.getElementById('statAudioRequests');
        if (statAudioRequests) statAudioRequests.textContent = data.audio ? (data.audio.requests || 0) : 0;

        const statAudioCharacters = document.getElementById('statAudioCharacters');
        if (statAudioCharacters) statAudioCharacters.textContent = formatTokens(data.audio ? (data.audio.characters || 0) : 0);
        
        // GPU 狀態指示器
        const gpuIndicator = document.getElementById('gpuStatusIndicator');
        const gpuText = document.getElementById('gpuStatusText');
        if (gpuIndicator && gpuText) {
            if (data.gpu_available) {
                gpuIndicator.classList.remove('hidden', 'offline');
                gpuIndicator.classList.add('online');
                gpuText.textContent = `GPU 加速 (${data.gpu_name || 'NVIDIA GPU'})`;
            } else {
                gpuIndicator.classList.remove('hidden', 'online');
                gpuIndicator.classList.add('offline');
                gpuText.textContent = 'CPU 模式 (未檢測到 CUDA 顯卡)';
            }
        }
        
        // Ollama 在線狀態
        const ollamaIndicator = document.getElementById('ollamaStatusIndicator');
        const ollamaText = document.getElementById('ollamaStatusText');
        if (ollamaIndicator && ollamaText) {
            if (data.local_ollama_online) {
                ollamaIndicator.classList.remove('offline');
                ollamaIndicator.classList.add('online');
                ollamaText.textContent = '本地 Ollama 在線 (Port 11434)';
            } else if (data.cluster_ollama_online) {
                ollamaIndicator.classList.remove('offline');
                ollamaIndicator.classList.add('online');
                const count = data.online_workers_count || 1;
                ollamaText.textContent = `叢集算力在線 (${count} 台客體節點分流)`;
            } else if (!data.enable_local_inference) {
                ollamaIndicator.classList.remove('online');
                ollamaIndicator.classList.add('offline');
                ollamaText.textContent = '純母體調度模式 (未連線客體節點)';
            } else {
                ollamaIndicator.classList.remove('online');
                ollamaIndicator.classList.add('offline');
                ollamaText.textContent = 'Ollama 離線 / 無可用算力節點';
            }
        }
    } catch (e) {
        console.error('Fetch stats failed:', e);
    }
}

async function fetchKeys() {
    try {
        const res = await fetch('/api/admin/keys');
        if (!res.ok) return;
        currentKeys = await res.json();
        renderKeysTable(currentKeys);
        updateTestApiKeySelect(currentKeys);
        updateLlmPlaygroundControls();
    } catch (e) {
        console.error('Fetch keys failed:', e);
    }
}

function updateTestApiKeySelect(keys) {
    const select = document.getElementById('testApiKeySelect');
    if (!select) return;
    const prevVal = select.value;
    const activeKeys = keys.filter(k =>k.is_active);
    select.innerHTML = '<option value="">請選擇 API Key...</option>' + 
        activeKeys.map(k =>`<option value="${k.key}">${escapeHtml(k.name)} (${k.key.substring(0, 14)}...)</option>`).join('');
    if (prevVal && activeKeys.some(k =>k.key === prevVal)) {
        select.value = prevVal;
    } else if (activeKeys.length >0 && !select.value) {
        select.value = activeKeys[0].key;
    }
    updateWhisperNodeOptionsByKey();
}

function updateWhisperNodeOptionsByKey() {
    const keySelect = document.getElementById('testApiKeySelect');
    const secSelect = document.getElementById('testAudioSecurityLevel');
    const nodeSelect = document.getElementById('testAudioNodeSelect');
    if (!nodeSelect) return;

    const curVal = nodeSelect.value;
    const allowedSet = getAllowedNodeSetForKeyAndSec(
        keySelect ? keySelect.value : '',
        secSelect ? secSelect.value : '5'
    );

    const allNodesList = [];
    const localNodeInCluster = currentClusterNodes.find(n =>n.id === 'local');
    allNodesList.push({
        id: 'local',
        label: 'Local Master (母機 - 內建語音轉譯)',
        status: localNodeInCluster ? localNodeInCluster.status : 'online',
        supportsAudio: true
    });

    currentClusterNodes.forEach(n =>{
        if (n.id !== 'local') {
            const isOnline = n.status === 'online';
            const statusLabel = isOnline ? '在線' : '離線';

            let caps = n.capabilities || [];
            if (typeof caps === 'string') {
                try { caps = JSON.parse(caps); } catch(e) { caps = []; }
            }
            if (!Array.isArray(caps)) caps = [];

            let models = n.discovered_models || [];
            if (typeof models === 'string') {
                try { models = JSON.parse(models); } catch(e) { models = []; }
            }
            if (!Array.isArray(models)) models = [];

            const hasAudioModel = models.some(m =>{
                const sl = String(m).toLowerCase();
                return sl.startsWith('whisper') || sl.startsWith('breeze');
            });

            const supportsAudio = caps.includes('audio') || Boolean(n.has_whisper) || hasAudioModel;
            const audioDesc = supportsAudio ? '支援語音' : '僅支援 LLM (無 Whisper)';

            allNodesList.push({
                id: n.id,
                label: `${n.name} [${statusLabel}] (${n.gpu_name || '客體'} - ${audioDesc})`,
                status: n.status,
                supportsAudio: supportsAudio
            });
        }
    });

    const permittedNodes = allNodesList.filter(n =>allowedSet === null || allowedSet.has(n.id));
    if (permittedNodes.length === 0) {
        nodeSelect.innerHTML = '<option value="none" disabled selected>此金鑰於當前機密等級無授權節點</option>';
    } else {
        let options = '<option value="auto">自動智慧調度 (僅限已就緒之語音算力節點)</option>';
        permittedNodes.forEach(n =>{
            const isDisabled = (!n.supportsAudio || n.status !== 'online');
            const disabledAttr = isDisabled ? 'disabled' : '';
            options += `<option value="${escapeHtml(n.id)}" ${disabledAttr}>${escapeHtml(n.label)}</option>`;
        });
        nodeSelect.innerHTML = options;

        // 若先前選中的節點存在且具備語音能力且在線，保留其選中狀態；否則自動切回 'auto'
        const selectedNode = permittedNodes.find(n =>n.id === curVal);
        if (curVal && curVal !== 'auto' && selectedNode && selectedNode.supportsAudio && selectedNode.status === 'online') {
            nodeSelect.value = curVal;
        } else {
            nodeSelect.value = 'auto';
        }
    }
}

async function fetchLogs(category) {
    try {
        const res = await fetch(`/api/admin/logs?category=${category}`);
        if (!res.ok) return;
        const logs = await res.json();
        if (category === 'ollama') {
            renderLogsTable('ollamaLogsTableBody', logs, 7);
        } else if (category === 'whisper') {
            renderLogsTable('whisperLogsTableBody', logs, 7);
        }
        
        logs.forEach(log =>{
            const idx = currentLogs.findIndex(l =>l.id === log.id);
            if (idx >= 0) {
                currentLogs[idx] = log;
            } else {
                currentLogs.push(log);
            }
        });
    } catch (e) {
        console.error('Fetch logs failed:', e);
    }
}

async function fetchQueueTasks() {
    try {
        const res = await fetch('/v2/tasks');
        if (!res.ok) return;
        const data = await res.json();
        currentQueueTasks = data.tasks || [];
        renderQueueTable(currentQueueTasks);
    } catch (e) {
        console.error('Fetch queue tasks failed:', e);
    }
}

// ----------------- Key 遮罩與全域剪貼簿 / Toast -----------------
function maskKey(keyStr) {
    if (!keyStr) return '';
    if (keyStr.length <= 18) return keyStr;
    return `${keyStr.substring(0, 14)}...${keyStr.substring(keyStr.length - 6)}`;
}

function toggleKeyVisibility(id) {
    keyVisibilityMap[id] = !keyVisibilityMap[id];
    renderKeysTable(currentKeys);
}

// 支援在非 HTTPS 內網 HTTP IP 環境下的強固複製方案
function copyToClipboard(text, btnElement = null, successMsg = '已複製') {
    if (!text) return;

    if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(text).then(() =>{
            showCopyFeedback(btnElement, successMsg);
        }).catch(() =>{
            fallbackCopy(text, btnElement, successMsg);
        });
        return;
    }

    fallbackCopy(text, btnElement, successMsg);
}

function fallbackCopy(text, btnElement, successMsg) {
    try {
        const textarea = document.createElement('textarea');
        textarea.value = text;
        textarea.setAttribute('readonly', '');
        textarea.style.position = 'fixed';
        textarea.style.top = '0';
        textarea.style.left = '0';
        textarea.style.width = '2em';
        textarea.style.height = '2em';
        textarea.style.padding = '0';
        textarea.style.border = 'none';
        textarea.style.outline = 'none';
        textarea.style.boxShadow = 'none';
        textarea.style.background = 'transparent';
        textarea.style.opacity = '0.01';
        document.body.appendChild(textarea);
        textarea.focus();
        textarea.select();
        textarea.setSelectionRange(0, textarea.value.length);
        const successful = document.execCommand('copy');
        document.body.removeChild(textarea);
        if (successful) {
            showCopyFeedback(btnElement, successMsg);
        } else {
            prompt('請手動按下 Ctrl+C 複製 API 金鑰：', text);
        }
    } catch (err) {
        prompt('請手動按下 Ctrl+C 複製 API 金鑰：', text);
    }
}

function showCopyFeedback(btnElement, message) {
    if (btnElement) {
        const originalHtml = btnElement.innerHTML;
        btnElement.innerHTML = `<span style="color:var(--accent-green); font-weight:600;">${message}</span>`;
        btnElement.disabled = true;
        setTimeout(() =>{
            btnElement.innerHTML = originalHtml;
            btnElement.disabled = false;
        }, 1800);
    }
    showToast(message.includes('複製') ? '已成功複製至剪貼簿' : message, 'success');
}

function showToast(message, type = 'success', duration = 3000) {
    const container = document.getElementById('toastContainer');
    if (!container) return;
    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;
    toast.innerHTML = `<span class="toast-mark" aria-hidden="true"></span><span>${escapeHtml(message)}</span>`;
    container.appendChild(toast);
    setTimeout(() =>toast.classList.add('show'), 10);
    setTimeout(() =>{
        toast.classList.remove('show');
        setTimeout(() =>toast.remove(), 300);
    }, duration);
}

function copyFullKey(keyStr, btnElement = null) {
    copyToClipboard(keyStr, btnElement, '已複製');
}

function copyKeyFromDataset(btnElement) {
    if (!btnElement) return;
    const key = btnElement.getAttribute('data-key');
    if (key) {
        copyToClipboard(key, btnElement, '已複製');
    }
}

// ----------------- UI 表格渲染 -----------------
function renderKeysTable(keys) {
    const tbody = document.getElementById('keysTableBody');
    if (!tbody) return;
    
    if (keys.length === 0) {
        tbody.innerHTML = '<tr><td colspan="8" class="empty-cell">尚無金鑰，請點選右上角「建立金鑰」</td></tr>';
        return;
    }
    
    tbody.innerHTML = keys.map(k =>{
        const isExpired = k.expires_at && new Date(k.expires_at) < new Date();
        const statusBadge = !k.is_active ? 
            '<span class="badge badge-secondary">已停用</span>' :
            (isExpired ? '<span class="badge badge-danger">已過期</span>' : '<span class="badge badge-success">啟用中</span>');
            
        const isVisible = keyVisibilityMap[k.id] || false;
        const displayKey = isVisible ? k.key : maskKey(k.key);
        
        let nodeBadge = '<span class="badge badge-secondary">全域自動 (*)</span>';
        if (k.allowed_node_ids && k.allowed_node_ids !== '*') {
            try {
                const arr = JSON.parse(k.allowed_node_ids);
                nodeBadge = `<span class="badge badge-primary" style="background:rgba(99,102,241,0.2); color:#a5b4fc; border:1px solid rgba(99,102,241,0.3);">${arr.length} 個指定節點</span>`;
            } catch(e) {
                nodeBadge = `<span class="badge badge-primary">${escapeHtml(k.allowed_node_ids)}</span>`;
            }
        }

        const hasPolicy = k.security_policy && k.security_policy.trim().length >0;
        const policyBadge = hasPolicy ?
            '<span class="badge" style="background:rgba(16,185,129,0.15); color:#6ee7b7; border:1px solid rgba(16,185,129,0.3); font-size:0.7rem;">分級已設</span>' :
            '<span class="badge" style="background:rgba(255,255,255,0.05); color:var(--text-muted); font-size:0.7rem;">預設 5 級</span>';
        const payloadBadge = Number(k.store_payloads ?? 1) === 0
            ? '<span class="badge" style="background:rgba(16,185,129,0.15); color:#6ee7b7; border:1px solid rgba(16,185,129,0.3); font-size:0.7rem;">僅統計，不記內容</span>'
            : '<span class="badge" title="這把金鑰會把完整的請求與回答存進資料庫與日誌，管理者看得到內容" style="background:rgba(245,158,11,0.15); color:#fcd34d; border:1px solid rgba(245,158,11,0.3); font-size:0.7rem;">保存請求與回答</span>';
        
        return `
            <tr>
                <td><b>${escapeHtml(k.name)}</b></td>
                <td>
                    <div style="display: flex; align-items: center; gap: 6px;">
                        <code class="key-code" style="font-family: monospace; font-size: 0.85rem;">${escapeHtml(displayKey)}</code>
                        <button class="btn btn-secondary btn-sm" title="顯示/隱藏完整金鑰" onclick="toggleKeyVisibility('${k.id}')" style="padding: 2px 6px;">
                            ${isVisible ? '隱藏' : '顯示'}
                        </button>
                        <button class="btn btn-secondary btn-sm" title="複製完整 API 金鑰" data-key="${escapeHtml(k.key)}" onclick="copyKeyFromDataset(this)" style="padding: 2px 8px; font-size: 0.75rem;">
                             複製
                        </button>
                    </div>
                </td>
                <td>
                    <div style="display: flex; flex-direction: column; gap: 6px;">
                        <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
                            ${nodeBadge}
                            ${policyBadge}
                            ${payloadBadge}
                        </div>
                        <button class="btn btn-secondary btn-sm" title="設定此金鑰之節點授權邊界與 1~5 級機密分流規範" onclick="openKeyUnifiedSettingsModal('${k.id}', '${escapeHtml(k.name)}')" style="padding: 3px 8px; font-size: 0.78rem; border-color: rgba(139,92,246,0.4); color: #c4b5fd;">
                             節點授權與機密矩陣
                        </button>
                    </div>
                </td>
                <td>${statusBadge}</td>
                <td>${k.request_count || 0} 次</td>
                <td>${formatDate(k.created_at)}</td>
                <td>${k.expires_at ? formatDate(k.expires_at) : '永不過期'}</td>
                <td class="action-cell">
                    <button class="btn btn-secondary btn-sm" onclick="toggleKeyStatus('${k.id}', ${!k.is_active})">
                        ${k.is_active ? '停用' : '啟用'}
                    </button>
                    <button class="btn btn-danger btn-sm" onclick="deleteKey('${k.id}')">
                         刪除
                    </button>
                </td>
            </tr>
        `;
    }).join('');
}

function renderLogsTable(tbodyId, logs, colSpan) {
    const tbody = document.getElementById(tbodyId);
    if (!tbody) return;
    
    if (logs.length === 0) {
        tbody.innerHTML = `<tr><td colspan="${colSpan}" class="empty-cell">目前尚無呼叫日誌</td></tr>`;
        return;
    }
    
    tbody.innerHTML = logs.map(log =>{
        const time = formatTime(log.timestamp);
        const keyName = log.key_name ? escapeHtml(log.key_name) : '<span class="text-muted">已刪除金鑰</span>';
        const model = log.model || '<span class="text-muted">未知</span>';
        const tokens = `${log.prompt_tokens} / ${log.completion_tokens}`;
        const duration = log.duration_ms ? `${(log.duration_ms / 1000).toFixed(2)}s` : '-';
        
        const statusBadge = log.status_code >= 200 && log.status_code < 300 ?
            `<span class="badge badge-success">${log.status_code}</span>` :
            `<span class="badge badge-danger">${log.status_code}</span>`;
            
        return `
            <tr>
                <td>${time}</td>
                <td>${keyName}</td>
                <td>${escapeHtml(model)}</td>
                <td>${tokens}</td>
                <td>${duration}</td>
                <td>${statusBadge}</td>
                <td>
                    <button class="btn btn-secondary btn-sm" onclick="openLogDetailModal('${log.id}')">
                         檢視明細
                    </button>
                </td>
            </tr>
        `;
    }).join('');
}

function formatDurationMmSs(sec) {
    if (sec === null || sec === undefined || isNaN(sec)) return '-';
    const s = Math.max(0, Math.round(Number(sec)));
    const mins = Math.floor(s / 60);
    const rem = s % 60;
    return mins >0 ? `${mins}分${rem}秒 (${s}s)` : `${rem}秒`;
}

function renderQueueTable(tasks) {
    const tbody = document.getElementById('queueTasksTableBody');
    if (!tbody) return;
    
    if (tasks.length === 0) {
        tbody.innerHTML = '<tr><td colspan="8" class="empty-cell">目前母機與所有算力子機皆閒置中，佇列無排隊任務</td></tr>';
        return;
    }
    
    tbody.innerHTML = tasks.map((t, idx) =>{
        let statusBadge = '<span class="badge badge-secondary">未知</span>';
        const pct = typeof t.progress_pct === 'number' ? t.progress_pct : (t.status === 'completed' ? 100 : 0);
        const pMsg = t.progress_msg || '';
        const etaStr = (t.eta_sec !== null && t.eta_sec !== undefined && t.status === 'running')
            ? ` · 預估剩 ${formatDurationMmSs(t.eta_sec)}`
            : '';
        const durBadge = (t.audio_duration_sec && t.task_type === 'audio')
            ? `<div style="font-size:0.73rem; color:#93c5fd; margin-top:2px;">音檔總長: ${formatDurationMmSs(t.audio_duration_sec)}</div>`
            : '';

        if (t.status === 'running') {
            const isYielding = pMsg.includes('讓位');
            statusBadge = isYielding
                ? `<span class="badge badge-warning">切片間隙讓位中 (${pct}%)</span>`
                : `<span class="badge badge-success">GPU 執行中 (${pct}%)</span>`;
        } else if (t.status === 'queued') {
            statusBadge = `<span class="badge badge-warning">排隊候命中 (順位 #${idx + 1})</span>`;
        } else if (t.status === 'completed') {
            statusBadge = '<span class="badge badge-secondary">已完成 (100%)</span>';
        } else if (t.status === 'cancelled') {
            statusBadge = '<span class="badge badge-danger">已取消</span>';
        } else if (t.status === 'failed') {
            statusBadge = '<span class="badge badge-danger">失敗</span>';
        }
        
        const typeBadge = t.task_type === 'audio' ? '語音聽寫 (Audio軌)' : 'LLM 對話 (LLM軌)';
        const modelTag = t.model_name ? `<div style="margin-top:3px;"><span class="node-model-tag">${escapeHtml(t.model_name)}</span></div>` : '';
        const isQueued = t.status === 'queued';

        // 金鑰與機密等級規則顯示
        const keyDisplay = t.key_name ? `<b>${escapeHtml(t.key_name)}</b>` : '<span class="text-muted">系統/未知金鑰</span>';
        const secLvl = t.security_level || 5;
        let secColor = 'rgba(16,185,129,0.18); color:#6ee7b7;';
        if (secLvl <= 2) secColor = 'rgba(239,68,68,0.2); color:#fca5a5;';
        else if (secLvl === 3) secColor = 'rgba(245,158,11,0.2); color:#fcd34d;';
        const secBadge = `<span class="badge" style="background:${secColor} font-size:0.7rem; margin-top:3px; display:inline-block;">機密 L${secLvl}</span>`;

        // 目標子機 / 實際派發節點顯示
        let nodeDisplay = '';
        if (t.node_name) {
            nodeDisplay = `<span class="badge badge-primary" style="background:rgba(139,92,246,0.22); color:#c4b5fd; border:1px solid rgba(139,92,246,0.4);">${escapeHtml(t.node_name)}</span>`;
            if (t.target_desc) {
                nodeDisplay += `<div style="font-size:0.72rem; color:var(--text-muted); margin-top:3px;">${escapeHtml(t.target_desc)}</div>`;
            }
        } else if (t.target_desc) {
            nodeDisplay = `<span style="font-size:0.82rem; color:#93c5fd; font-weight:600;">${escapeHtml(t.target_desc)}</span>`;
        } else {
            nodeDisplay = `<span style="font-size:0.82rem; color:var(--text-muted);">${escapeHtml(t.node_id || 'Local Master')}</span>`;
        }

        // 進度條區塊
        const showProgressBar = (t.status === 'running' || t.status === 'queued');
        const progressHtml = showProgressBar ? `
            <div style="margin-top:5px; width:100%; height:6px; background:rgba(255,255,255,0.08); border-radius:999px; overflow:hidden;">
                <div style="width:${pct}%; height:100%; background:linear-gradient(90deg, #8b5cf6, #10b981); transition:width 0.3s ease;"></div>
            </div>
            <div style="font-size:0.73rem; color:var(--text-muted); margin-top:3px;">${escapeHtml(pMsg)}${escapeHtml(etaStr)}</div>
            ${durBadge}
        ` : `${durBadge}`;
        
        return `
            <tr style="${t.status === 'running' ? 'background-color: rgba(16, 185, 129, 0.05);' : ''}">
                <td><code>${escapeHtml(t.task_id)}</code></td>
                <td>${typeBadge}${modelTag}<span style="font-size:0.72rem; color:var(--text-muted);">${escapeHtml(t.endpoint)}</span></td>
                <td>${keyDisplay}<br>${secBadge}</td>
                <td>${nodeDisplay}</td>
                <td><b style="color: var(--accent-orange); font-size:1.1rem;">${t.priority}</b></td>
                <td>${statusBadge}${progressHtml}</td>
                <td>${formatTime(t.created_at)}</td>
                <td class="action-cell">
                    ${isQueued ? `
                        <button class="btn btn-secondary btn-sm" title="提高優先序 (數字-1 插隊)" onclick="promotePriority('${t.task_id}', ${t.priority})">
                             插隊
                        </button>
                        <button class="btn btn-secondary btn-sm" title="降低優先序 (數字+1)" onclick="demotePriority('${t.task_id}', ${t.priority})">
                             下移
                        </button>
                        <button class="btn btn-secondary btn-sm" title="自訂優先序數字" onclick="openEditPriorityModal('${t.task_id}', ${t.priority})">
                             編輯
                        </button>
                    ` : ''}
                    ${t.status === 'queued' || t.status === 'running' ? `
                        <button class="btn btn-danger btn-sm" title="強制取消此任務" onclick="cancelTaskFromQueue('${t.task_id}')">
                             取消
                        </button>
                    ` : '<span class="text-muted">-</span>'}
                </td>
            </tr>
        `;
    }).join('');
}

// ----------------- 排隊優先序操作邏輯 -----------------
async function promotePriority(taskId, currentPriority) {
    const newPriority = Math.max(1, currentPriority - 1);
    await updateTaskPriority(taskId, newPriority);
}

async function demotePriority(taskId, currentPriority) {
    const newPriority = currentPriority + 1;
    await updateTaskPriority(taskId, newPriority);
}

async function updateTaskPriority(taskId, newPriority) {
    try {
        const res = await fetch(`/v2/tasks/${taskId}/priority`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ priority: newPriority })
        });
        const data = await res.json();
        if (res.ok) {
            fetchQueueTasks();
        } else {
            alert(data.detail || '修改優先序失敗');
        }
    } catch (e) {
        alert('連線失敗：' + e.message);
    }
}

async function cancelTaskFromQueue(taskId) {
    if (!confirm(`確定要取消任務 ${taskId} 嗎？`)) return;
    try {
        const res = await fetch(`/v2/tasks/${taskId}/cancel`, { method: 'POST' });
        const data = await res.json();
        if (res.ok) {
            alert(data.message || '任務已成功取消！');
            fetchQueueTasks();
        } else {
            alert(data.detail || '取消任務失敗');
        }
    } catch (e) {
        alert('取消失敗：' + e.message);
    }
}

function openEditPriorityModal(taskId, currentPriority) {
    editingTaskId = taskId;
    document.getElementById('targetTaskIdDisplay').textContent = taskId;
    document.getElementById('newPriorityInput').value = currentPriority;
    document.getElementById('editPriorityModal').classList.add('show');
}

// ----------------- 明細檢視彈窗 -----------------
let currentActiveLogData = null;

// 這把金鑰刻意不保存內容時，內容欄的空白不是「沒有輸入／輸出」，畫面要明講是被隱藏的。
const HIDDEN_REQUEST_TEXT = '（已隱藏：這把金鑰設定為不保存請求內容，系統刻意沒有記錄，不是這次沒有輸入）';
const HIDDEN_RESPONSE_TEXT = '（已隱藏：這把金鑰設定為不保存回應內容，系統刻意沒有記錄，不是這次沒有輸出）';
function isPayloadHidden(log) {
    return Number(log.store_payloads ?? 1) === 0 && !log.request_content && !log.response_content;
}

async function openLogDetailModal(logId) {
    try {
        let log = currentLogs.find(l =>l.id === logId);
        
        if (!log) {
            try {
                const res = await fetch(`/api/admin/logs/${logId}/full`);
                if (res.ok) {
                    log = await res.json();
                }
            } catch(e) {
                console.error('Fetch log detail fallback failed:', e);
            }
        }
        
        if (!log) {
            alert('找不到該筆日誌記錄 (ID: ' + logId + ')');
            return;
        }
        
        const modal = document.getElementById('logDetailModal');
        if (modal) {
            modal.classList.add('show');
        }
        
        try { document.getElementById('detailTime').textContent = formatTime(log.timestamp); } catch(e) { document.getElementById('detailTime').textContent = log.timestamp || '-'; }
        try { document.getElementById('detailKey').textContent = log.key_name || '未知/已刪除'; } catch(e) {}
        try { document.getElementById('detailModel').textContent = log.model || 'N/A'; } catch(e) {}
        try { document.getElementById('detailEndpoint').textContent = log.endpoint || '-'; } catch(e) {}
        
        const reqCode = document.getElementById('detailRequestContent');
        const respCode = document.getElementById('detailResponseContent');
        
        const payloadHidden = isPayloadHidden(log);
        const privacyNote = document.getElementById('detailPrivacyNote');
        if (privacyNote) privacyNote.style.display = payloadHidden ? 'block' : 'none';

        let reqContent = log.request_content || (payloadHidden ? HIDDEN_REQUEST_TEXT : '（無輸入內容）');
        let respContent = log.response_content || (payloadHidden ? HIDDEN_RESPONSE_TEXT : '（無輸出結果）');
        
        if (reqCode) reqCode.textContent = reqContent;
        if (respCode) respCode.textContent = respContent;
        
        if (reqContent.includes('[FILE:') || respContent.includes('[FILE:')) {
            try {
                const res = await fetch(`/api/admin/logs/${logId}/full`);
                if (res.ok) {
                    const fullData = await res.json();
                    reqContent = fullData.request_content || reqContent;
                    respContent = fullData.response_content || respContent;
                    if (reqCode) reqCode.textContent = reqContent;
                    if (respCode) respCode.textContent = respContent;
                }
            } catch (e) {
                console.error('Fetch full log failed:', e);
            }
        }
        
        currentActiveLogData = {
            id: log.id,
            time: formatTime(log.timestamp),
            model: log.model,
            request: reqContent,
            response: respContent
        };
    } catch (err) {
        console.error('Error opening log detail modal:', err);
        alert('開啟彈窗時發生錯誤：' + err.message);
    }
}

// ----------------- 金鑰操作相關函數 -----------------
async function toggleKeyStatus(id, isChecked) {
    try {
        const response = await fetch(`/api/admin/keys/${id}/status`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ is_active: isChecked })
        });
        if (response.ok) {
            fetchKeys();
        } else {
            alert('更新金鑰狀態失敗');
        }
    } catch (err) {
        alert('網路請求失敗');
    }
}

async function deleteKey(id) {
    if (!confirm('確定要刪除此 API 金鑰嗎？刪除後使用此金鑰的請求將被拒絕。')) return;
    try {
        const response = await fetch(`/api/admin/keys/${id}`, { method: 'DELETE' });
        if (response.ok) {
            fetchDashboardData();
        } else {
            alert('刪除金鑰失敗');
        }
    } catch (err) {
        alert('網路請求失敗');
    }
}

// ----------------- 叢集節點管理 (Cluster Nodes) -----------------
async function fetchClusterNodes() {
    try {
        const res = await fetch('/api/admin/cluster/nodes');
        if (!res.ok) return;
        const data = await res.json();
        currentClusterNodes = data.nodes || [];
        renderClusterNodesTable(currentClusterNodes);
        renderNodeCheckboxes('customNodesCheckboxList', [], 'createKeyNode_');
        updateLlmPlaygroundControls();
        updateWhisperNodeOptionsByKey();
    } catch (e) {
        console.error('Fetch cluster nodes failed:', e);
    }
}

function renderClusterTelemetryOverview(nodes) {
    const grid = document.getElementById('clusterTelemetryCardsGrid');
    const updatedText = document.getElementById('telemetryLastUpdatedText');
    if (!grid) return;

    if (updatedText) {
        const nowStr = new Date().toLocaleTimeString('zh-TW', { hour12: false });
        updatedText.textContent = `最後更新：${nowStr}`;
    }

    if (!nodes || nodes.length === 0) {
        grid.innerHTML = '<div style="color:var(--text-muted); font-size:0.82rem;">尚未加入任何算力節點</div>';
        return;
    }

    grid.innerHTML = nodes.map(n =>{
        const isLocal = n.is_local || n.id === 'local';
        const tel = n.hardware_telemetry || {};
        const cp = n.capacity_plan || {};
        const maxLlmSlots = n.max_concurrency || (String(n.name || '').toUpperCase().includes('GB10') ? 2 : 1);
        const maxAudioSlots = n.max_audio_concurrency || (String(n.name || '').toUpperCase().includes('GB10') ? 4 : 2);

        const isOnline = n.status === 'online' || n.status === 'busy';
        const tempC = tel.gpu_temp_c;
        const utilPct = tel.gpu_util_pct;
        const pwrDraw = tel.power_draw_w;
        const pwrLimit = tel.power_limit_w;
        const vramUsed = tel.vram_used_gb;
        const vramTotal = tel.vram_total_gb || cp.vram_total_gb || 16;
        const isRealVram = Boolean(tel.vram_total_gb || cp.is_real_vram);
        const ollamaVram = tel.ollama_vram_gb;
        const activeVramModels = Array.isArray(tel.active_vram_models) ? tel.active_vram_models : [];

        // 溫度顏色判定
        let tempBadge = '<span style="color:var(--text-muted);">--</span>';
        if (tempC !== null && tempC !== undefined) {
            const tempColor = tempC >= 80 ? '#f87171' : (tempC >= 65 ? '#fbbf24' : '#34d399');
            const tempLabel = tempC >= 80 ? '高溫' : (tempC >= 65 ? '溫熱' : '良好');
            tempBadge = `<span style="color:${tempColor}; font-weight:700;">${tempC}°C (${tempLabel})</span>`;
        } else if (isOnline && !isLocal) {
            tempBadge = `<span style="color:var(--text-muted); font-size:0.74rem;" title="子機重啟更新版 worker_agent.py 後即可回傳 GPU 溫度與功耗">待子機更新</span>`;
        }

        // GPU 負載與功耗
        const utilDisplay = (utilPct !== null && utilPct !== undefined)
            ? `<b style="color:#60a5fa;">${utilPct}%</b>`
            : `<span style="color:var(--text-muted);">--</span>`;
        const pwrDisplay = (pwrDraw !== null && pwrDraw !== undefined)
            ? `<b>${pwrDraw}W</b>${pwrLimit ? ` / ${pwrLimit}W` : ''}`
            : `<span style="color:var(--text-muted);">--</span>`;

        // 顯存即時使用量 vs 預估峰值
        let memPercent = 0;
        let memLabelHtml = '';
        if (vramUsed !== null && vramUsed !== undefined) {
            memPercent = Math.min(100, Math.round((vramUsed / Math.max(1, vramTotal)) * 100));
            memLabelHtml = `<span style="color:#34d399; font-weight:600;">實測已用 ${vramUsed} GB</span>/ ${vramTotal} GB (${memPercent}%)`;
        } else if (ollamaVram !== null && ollamaVram !== undefined && ollamaVram >0) {
            memPercent = Math.min(100, Math.round((ollamaVram / Math.max(1, vramTotal)) * 100));
            memLabelHtml = `<span style="color:#60a5fa; font-weight:600;">Ollama 實測駐留 ${ollamaVram} GB</span>/ 總計 ${vramTotal} GB (${memPercent}%)`;
        } else {
            const estPeak = cp.est_peak_vram_gb || 10.5;
            memPercent = Math.min(100, Math.round((estPeak / Math.max(1, vramTotal)) * 100));
            memLabelHtml = `<span style="color:#c4b5fd;">雙軌滿載峰值預估 ~${estPeak} GB</span>/ ${vramTotal} GB (${memPercent}%)`;
        }

        const sourceTag = (tel.telemetry_source === 'nvidia-smi' || tel.telemetry_source === 'torch.cuda' || tel.telemetry_source === 'unified_meminfo')
            ? '<span style="font-size:0.68rem; padding:1px 6px; border-radius:4px; background:rgba(16,185,129,0.16); color:#34d399; border:1px solid rgba(16,185,129,0.3);">實測遙測</span>'
            : (tel.telemetry_source === 'ollama_ps'
                ? '<span style="font-size:0.68rem; padding:1px 6px; border-radius:4px; background:rgba(59,130,246,0.16); color:#93c5fd; border:1px solid rgba(59,130,246,0.3);">/api/ps 實測顯存</span>'
                : '<span style="font-size:0.68rem; padding:1px 6px; border-radius:4px; background:rgba(139,92,246,0.16); color:#c4b5fd; border:1px solid rgba(139,92,246,0.3);">規格推算</span>');

        const activeModelsLine = activeVramModels.length >0
            ? `<div style="margin-top:6px; font-size:0.72rem; color:#93c5fd;">常駐顯存模型：<b>${activeVramModels.map(m =>escapeHtml(m)).join('、')}</b></div>`
            : `<div style="margin-top:6px; font-size:0.72rem; color:var(--text-muted);">目前顯存無常駐 LLM (閒置省電中)</div>`;

        const hasGpu = n.gpu_name && !n.gpu_name.toUpperCase().startsWith('CPU') && n.gpu_name !== '未知' && n.gpu_name !== '未知 GPU';
        const gpuHeaderDisplay = hasGpu
            ? ` 顯卡: <b>${escapeHtml(n.gpu_name)}</b>${isRealVram ? `(實測 ${vramTotal}GB)` : `(推估 ${vramTotal}GB)`}`
            : ` 顯卡: <span style="font-style:italic; color:var(--text-muted);">無獨立顯卡 (純 CPU 記憶體推論)</span>`;
        const cpuHeaderDisplay = n.cpu_name
            ? `<div style="font-size:0.72rem; color:#93c5fd; margin-top:1px;">處理器: <b>${escapeHtml(n.cpu_name)}</b></div>`
            : '';

        return `
            <div style="background:rgba(0,0,0,0.28); border:1px solid var(--border-color); border-radius:10px; padding:12px 14px; display:flex; flex-direction:column; gap:6px;">
                <div style="display:flex; justify-content:space-between; align-items:center; gap:6px;">
                    <div style="font-weight:700; font-size:0.88rem; color:var(--text-primary); display:flex; align-items:center; gap:6px;">
                        <span>${isLocal ? '' : ''} ${escapeHtml(n.name)}</span>
                    </div>
                    ${sourceTag}
                </div>
                <div style="font-size:0.75rem; color:var(--accent-purple); font-weight:600;">
                    ${gpuHeaderDisplay}
                </div>
                ${cpuHeaderDisplay}
                <div style="display:grid; grid-template-columns: 1fr 1fr 1fr; gap:6px; background:rgba(255,255,255,0.03); padding:6px 8px; border-radius:6px; font-size:0.75rem;">
                    <div>溫度<br>${tempBadge}</div>
                    <div>核心負載<br>${utilDisplay}</div>
                    <div>功耗<br>${pwrDisplay}</div>
                </div>
                <div style="font-size:0.74rem; margin-top:2px;">
                    <div style="display:flex; justify-content:space-between; margin-bottom:4px;">
                        <span>顯存水位：</span>
                        <span>${memLabelHtml}</span>
                    </div>
                    <div style="width:100%; height:7px; background:rgba(255,255,255,0.08); border-radius:999px; overflow:hidden;">
                        <div style="width:${memPercent}%; height:100%; background:linear-gradient(90deg, #3b82f6, #10b981); transition:width 0.3s ease;"></div>
                    </div>
                    ${activeModelsLine}
                </div>
                <div style="display:flex; justify-content:space-between; align-items:center; padding-top:6px; border-top:1px solid rgba(255,255,255,0.06); font-size:0.74rem; color:var(--text-muted);">
                    <span>LLM 槽: <b style="color:var(--text-primary);">${n.active_llm_tasks || 0}/${maxLlmSlots}</b>${cp.slots_small ? `<small style="color:#93c5fd;" title="${escapeHtml(cp.elastic_slots_desc || '')}">(彈性1~${cp.slots_small})</small>` : ''}</span>
                    <span>語音槽: <b style="color:var(--text-primary);">${n.active_audio_tasks || 0}/${maxAudioSlots}</b></span>
                    <span>延遲: <b>${isLocal ? '0ms' : (n.last_ping_ms || 0) + 'ms'}</b></span>
                </div>
            </div>
        `;
    }).join('');
}

// ==================== 🎨 模型分類色彩與標籤輔助函式 ====================
function getModelCategory(modelName) {
    const ml = String(modelName || '').toLowerCase();
    if (ml.includes('embed') || ml.includes('bge') || ml.includes('nomic') || ml.includes('minilm') || ml.includes('gte') || ml.includes('e5') || ml.includes('jina') || ml.includes('rerank')) {
        return {
            type: 'embed',
            label: '向量',
            icon: '🧬',
            badgeClass: 'node-model-tag-embed'
        };
    }
    if (ml.startsWith('whisper') || ml.startsWith('breeze') || ml.includes('bark') || ml.includes('vits') || ml.includes('sensevoice') || ml.includes('funasr') || ml.includes('asr')) {
        return {
            type: 'audio',
            label: '語音',
            icon: '🎙️',
            badgeClass: 'node-model-tag-audio'
        };
    }
    if (ml.includes('vl') || ml.includes('vision') || ml.includes('llava') || ml.includes('minicpm-v') || ml.includes('moondream') || ml.includes('internvl')) {
        return {
            type: 'vision',
            label: '視覺',
            icon: '👁️',
            badgeClass: 'node-model-tag-vision'
        };
    }
    return {
        type: 'llm',
        label: 'LLM',
        icon: '🤖',
        badgeClass: 'node-model-tag-llm'
    };
}

function formatModelTag(m) {
    const cat = getModelCategory(m);
    return `<span class="node-model-tag ${cat.badgeClass}" title="【${cat.label}模型】${escapeHtml(m)}">${cat.icon} ${escapeHtml(m)}</span>`;
}

function renderClusterNodesTable(nodes) {
    renderClusterTelemetryOverview(nodes);
    const tbody = document.getElementById('clusterNodesTableBody');
    if (!tbody) return;

    if (!nodes || nodes.length === 0) {
        tbody.innerHTML = '<tr><td colspan="7" class="empty-cell">尚未加入任何算力節點</td></tr>';
        return;
    }

    tbody.innerHTML = nodes.map(n =>{
        const isLocal = n.is_local || n.id === 'local';
        const roleBadge = isLocal ? 
            '<span class="badge badge-primary" style="background:rgba(139,92,246,0.2); color:#c4b5fd; border:1px solid rgba(139,92,246,0.3);">👑 主體本機</span>' :
            '<span class="badge badge-secondary" style="background:rgba(59,130,246,0.2); color:#93c5fd; border:1px solid rgba(59,130,246,0.3);">🤖 客體 Worker</span>';

        // 版本徽章 (Version Badge)
        let versionStr = n.worker_version || (isLocal ? 'v5.2' : '');
        let versionBadge = '';
        if (versionStr) {
            const isLegacy = versionStr.includes('legacy') || versionStr.startsWith('v3');
            const vBg = isLegacy ? 'rgba(234,179,8,0.15)' : 'rgba(16,185,129,0.15)';
            const vColor = isLegacy ? '#fde047' : '#34d399';
            const vBorder = isLegacy ? 'rgba(234,179,8,0.3)' : 'rgba(16,185,129,0.3)';
            versionBadge = `<span class="badge" style="background:${vBg}; color:${vColor}; border:1px solid ${vBorder}; font-size:0.7rem; padding:1px 6px;">${escapeHtml(versionStr)}</span>`;
        } else if (!isLocal) {
            versionBadge = `<span class="badge" style="background:rgba(148,163,184,0.15); color:#cbd5e1; border:1px solid rgba(148,163,184,0.3); font-size:0.7rem; padding:1px 6px;">未知版本</span>`;
        }

        let statusBadge = '<span class="badge badge-secondary">離線</span>';
        if (n.status === 'online') {
            statusBadge = `<span class="badge badge-success">🟢 在線 (${n.last_ping_ms || 0}ms)</span>`;
        } else if (n.status === 'busy') {
            statusBadge = `<span class="badge badge-warning">🟡 忙碌 (${n.last_ping_ms || 0}ms)</span>`;
        } else if (n.status === 'disabled') {
            statusBadge = '<span class="badge badge-secondary">⏸️ 維護中</span>';
        } else {
            statusBadge = '<span class="badge badge-danger">🔴 離線</span>';
        }
        const errHint = n.error_detail ? `<div style="font-size:0.7rem; color:#f87171; margin-top:3px;" title="${escapeHtml(n.error_detail)}">⚠️ ${escapeHtml(n.error_detail.slice(0, 24))}...</div>` : '';

        let models = [];
        if (Array.isArray(n.discovered_models)) {
            models = n.discovered_models;
        } else if (typeof n.discovered_models === 'string') {
            try {
                models = JSON.parse(n.discovered_models);
            } catch(e) {
                models = [];
            }
        }

        let modelsDisplay = '<span style="color:var(--text-muted); font-size:0.8rem; font-style:italic;">未探測到模型</span>';
        if (models.length > 0) {
            const safeNodeId = String(n.id || '').replace(/[^a-zA-Z0-9_-]/g, '_');
            const previewLimit = 3;
            const preview = models.slice(0, previewLimit).map(formatModelTag).join('');

            if (models.length <= previewLimit) {
                modelsDisplay = `
                    <div style="display:flex; flex-wrap:wrap; gap:5px; align-items:center;">
                        ${preview}
                        <button type="button" class="node-more-btn" onclick="window.openNodeModelsModal('${safeNodeId}', '${escapeHtml(n.name)}')" title="點擊檢視模型詳情與快速測試" style="padding:1px 8px; font-size:0.68rem; opacity:0.85;">
                            <span>🔍 詳情</span>
                        </button>
                    </div>
                `;
            } else {
                const moreCount = models.length - previewLimit;
                modelsDisplay = `
                    <div style="display:flex; flex-wrap:wrap; gap:5px; align-items:center;">
                        ${preview}
                        <button type="button" class="node-more-btn" onclick="window.openNodeModelsModal('${safeNodeId}', '${escapeHtml(n.name)}')" title="點擊檢視全部 ${models.length} 個已探測模型">
                            <span>+${moreCount} 更多</span>
                            <span style="opacity:0.75; font-size:0.68rem;">(共${models.length}) ▾</span>
                        </button>
                    </div>
                `;
            }
        }

        const actionsHtml = isLocal ? `
            <button class="btn btn-secondary btn-sm" onclick="syncClusterNode('local')" title="重新探測本機模型">
                🔄 探測本機
            </button>
        ` : `
            <div style="display:flex; gap:6px;">
                <button class="btn btn-secondary btn-sm" onclick="syncClusterNode('${n.id}')" title="立即 Ping 測速與探測模型">
                    🔄 探測
                </button>
                <button class="btn btn-secondary btn-sm" onclick="openEditClusterNodeModal('${n.id}')" title="編輯節點設定">
                    ✏️ 編輯
                </button>
                <button class="btn btn-danger btn-sm" onclick="deleteClusterNode('${n.id}')" title="刪除此節點">
                    🗑️
                </button>
            </div>
        `;

        const cp = n.capacity_plan || {};
        const maxLlmSlots = n.max_concurrency || (String(n.name || '').toUpperCase().includes('GB10') ? 2 : 1);
        const maxAudioSlots = n.max_audio_concurrency || (String(n.name || '').toUpperCase().includes('GB10') ? 4 : 2);
        const recLlm = cp.recommended_llm_slots || maxLlmSlots;
        const recAud = cp.recommended_audio_slots || maxAudioSlots;
        const vramTotal = cp.vram_total_gb || 16;
        const estPeak = cp.est_peak_vram_gb || 10.5;
        const utilPct = cp.vram_utilization_pct || Math.min(100, Math.round((estPeak / vramTotal) * 100));
        const rationaleText = cp.rationale || '依據顯存與頻寬自動推算之最佳雙軌槽位';

        const isOptimal = (maxLlmSlots === recLlm && maxAudioSlots === recAud);
        const recBadgeHtml = isOptimal
            ? `<span style="display:inline-block; margin-top:4px; padding:1px 7px; border-radius:999px; font-size:0.7rem; background:rgba(16,185,129,0.14); color:#34d399; border:1px solid rgba(16,185,129,0.3);" title="${escapeHtml(rationaleText)}">✓ 已符合最佳容量規劃 (峰值 ~${estPeak}G/${vramTotal}G)</span>`
            : `<span style="display:inline-block; margin-top:4px; padding:1px 7px; border-radius:999px; font-size:0.7rem; background:rgba(59,130,246,0.14); color:#93c5fd; border:1px solid rgba(59,130,246,0.3);" title="${escapeHtml(rationaleText)}">💡 建議最佳配置: LLM ${recLlm}槽 + 語音 ${recAud}槽 (目前峰值 ~${estPeak}G/${vramTotal}G)</span>`;

        const tel = n.hardware_telemetry || {};
        const isRealVram = Boolean(tel.vram_total_gb || cp.is_real_vram);
        const vramTagText = isRealVram ? `🟢 實測顯存: <b>${vramTotal}GB</b>` : `📐 型號推估: <b>${vramTotal}GB</b>`;
        const liveVramSub = (tel.vram_used_gb !== null && tel.vram_used_gb !== undefined)
            ? `｜ 即時已用: <b style="color:#34d399;">${tel.vram_used_gb}GB</b>`
            : ((tel.ollama_vram_gb !== null && tel.ollama_vram_gb !== undefined && tel.ollama_vram_gb > 0)
                ? `｜ Ollama 駐留: <b style="color:#60a5fa;">${tel.ollama_vram_gb}GB</b>`
                : '');
        const tempSub = (tel.gpu_temp_c !== null && tel.gpu_temp_c !== undefined)
            ? ` <span style="font-size:0.74rem; color:#34d399;">(🌡️ ${tel.gpu_temp_c}°C)</span>`
            : '';

        // 支援能力標籤 (Capabilities Badges)
        let caps = [];
        if (Array.isArray(n.capabilities)) {
            caps = [...n.capabilities];
        } else if (typeof n.capabilities === 'string') {
            try { caps = JSON.parse(n.capabilities); } catch(e) { caps = []; }
        }
        if (caps.length === 0) {
            if (models.some(m => !String(m).startsWith('whisper') && !String(m).startsWith('breeze') && !/embed|bge-|minilm|nomic|gte-|e5-/i.test(m))) caps.push('llm');
            if (models.some(m => /embed|bge-|minilm|nomic|gte-|e5-/i.test(m))) caps.push('embedding');
            if (models.some(m => String(m).startsWith('whisper') || String(m).startsWith('breeze')) || isLocal) caps.push('audio');
            if (n.hardware_telemetry && Object.keys(n.hardware_telemetry).length > 0) caps.push('telemetry');
        } else {
            // 自動補齊向量能力標籤
            if (models.some(m => /embed|bge-|minilm|nomic|gte-|e5-/i.test(m)) && !caps.includes('embedding')) {
                caps.push('embedding');
            }
        }
        let capBadgesHtml = caps.map(c => {
            if (c === 'llm') return '<span style="font-size:0.68rem; padding:2px 6px; border-radius:4px; background:rgba(59,130,246,0.18); color:#93c5fd; border:1px solid rgba(59,130,246,0.3); margin-right:3px;">🤖 LLM</span>';
            if (c === 'embedding') return '<span style="font-size:0.68rem; padding:2px 6px; border-radius:4px; background:rgba(236,72,153,0.18); color:#f472b6; border:1px solid rgba(236,72,153,0.35); margin-right:3px;" title="支援向量嵌入模型 (如 nomic-embed-text, bge 等)">🧬 向量</span>';
            if (c === 'audio') return '<span style="font-size:0.68rem; padding:2px 6px; border-radius:4px; background:rgba(168,85,247,0.18); color:#d8b4fe; border:1px solid rgba(168,85,247,0.3); margin-right:3px;">🎙️ 語音</span>';
            if (c === 'telemetry') return '<span style="font-size:0.68rem; padding:2px 6px; border-radius:4px; background:rgba(16,185,129,0.18); color:#6ee7b7; border:1px solid rgba(16,185,129,0.3); margin-right:3px;">📊 遙測</span>';
            return `<span style="font-size:0.68rem; padding:2px 6px; border-radius:4px; background:rgba(255,255,255,0.08); color:var(--text-muted); margin-right:3px;">${escapeHtml(c)}</span>`;
        }).join('');

        const hasGpu = n.gpu_name && !n.gpu_name.toUpperCase().startsWith('CPU') && n.gpu_name !== '未知' && n.gpu_name !== '未知 GPU';
        const gpuRowHtml = hasGpu
            ? `<div style="color:var(--accent-purple); font-weight:700; font-size:0.85rem; display:flex; align-items:center; gap:5px;">
                 <span>🎮 顯卡:</span> <span>${escapeHtml(n.gpu_name)}</span>${tempSub}
               </div>`
            : `<div style="color:var(--text-muted); font-size:0.78rem; display:flex; align-items:center; gap:5px;">
                 <span>🎮 顯卡:</span> <span style="font-style:italic;">無獨立顯卡 (純 CPU 模式)</span>
               </div>`;

        const cpuRowHtml = n.cpu_name
            ? `<div style="color:#93c5fd; font-size:0.76rem; margin-top:2px; display:flex; align-items:center; gap:5px;">
                 <span>🧠 處理器:</span> <span>${escapeHtml(n.cpu_name)}</span>
               </div>`
            : (isLocal ? `<div style="color:#93c5fd; font-size:0.76rem; margin-top:2px;">🧠 處理器: 主體處理器</div>` : '');

        return `
            <tr>
                <td>
                    <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
                        <b>${escapeHtml(n.name)}</b>
                        ${roleBadge}
                        ${versionBadge}
                    </div>
                    <div style="margin-top:4px; display:flex; align-items:center; gap:2px; flex-wrap:wrap;">
                        ${capBadgesHtml}
                    </div>
                </td>
                <td>
                    ${statusBadge}
                    ${errHint}
                </td>
                <td>
                    ${gpuRowHtml}
                    ${cpuRowHtml}
                    <div style="font-size:0.72rem; color:var(--text-muted); margin-top:3px;" title="${escapeHtml(rationaleText)}">
                         顯存/記憶體: ${vramTagText}${liveVramSub} ｜ 滿載峰值: <b>~${estPeak}GB (${utilPct}%)</b>
                    </div>
                </td>
                <td>
                    <code style="font-family:monospace; font-size:0.8rem;">${escapeHtml(n.base_url || '-')}</code>
                </td>
                <td style="max-width:280px;">${modelsDisplay}</td>
                <td>
                    <div style="font-size:0.84rem; font-weight:600; color:${n.active_tasks >0 ? 'var(--accent-orange)' : 'var(--text-muted)'};">
                        總計 ${n.active_tasks || 0} 個執行中
                    </div>
                    <div style="font-size:0.75rem; color:var(--text-primary); margin-top:2px;">
                         LLM: <b>${n.active_llm_tasks || 0}/${maxLlmSlots}</b>槽 ｜  語音: <b>${n.active_audio_tasks || 0}/${maxAudioSlots}</b>槽
                    </div>
                    ${cp.elastic_slots_desc ? `<div style="font-size:0.69rem; color:#93c5fd; margin-top:2px;" title="自適應模型量級彈性槽位 (小模型自動增槽，大模型防爆減槽)">彈性槽位: <b>${escapeHtml(cp.elastic_slots_desc)}</b></div>` : ''}
                    ${recBadgeHtml}
                </td>
                <td class="action-cell">${actionsHtml}</td>
            </tr>
        `;
    }).join('');
}

function renderNodeCheckboxes(containerId, selectedNodeIds, inputNamePrefix) {
    const container = document.getElementById(containerId);
    if (!container) return;

    if (!currentClusterNodes || currentClusterNodes.length === 0) {
        container.innerHTML = '<span style="font-size:0.8rem; color:var(--text-muted);">尚未有註冊節點</span>';
        return;
    }

    container.innerHTML = currentClusterNodes.map(node =>{
        const checked = selectedNodeIds.includes(node.id) ? 'checked' : '';
        const isLocal = node.is_local || node.id === 'local';
        const roleLabel = isLocal ? '本機' : '客體';
        const gpu = node.gpu_name ? `(${node.gpu_name})` : '';
        return `
            <div style="margin-bottom:4px;">
                <label style="font-size:0.85rem; cursor:pointer; display:flex; align-items:center; gap:6px;">
                    <input type="checkbox" name="${inputNamePrefix}" value="${node.id}" ${checked}>
                    <span>[${roleLabel}] <b>${escapeHtml(node.name)}</b> <span style="font-size:0.75rem; color:var(--text-muted);">${escapeHtml(gpu)}</span></span>
                </label>
            </div>
        `;
    }).join('');
}

let currentModalRecommendedSlots = { llm: 1, audio: 2 };

function computeClientCapacityPlanPreview(nameStr, gpuStr, modelsList) {
    const combined = `${gpuStr || ''} ${nameStr || ''}`.toUpperCase();
    let vramTotal = 16;
    let hwTier = 'Standard GPU (預估 16GB)';
    let bwMaxLlm = 1;
    let smMaxAudio = 2;

    if (combined.includes('GB10') || combined.includes('GRACE BLACKWELL') || combined.includes('DGX')) {
        vramTotal = 128; hwTier = 'Flagship Unified (128GB)'; bwMaxLlm = 4; smMaxAudio = 4;
    } else if (combined.includes('H100') || combined.includes('A100') || combined.includes('H200')) {
        vramTotal = 80; hwTier = 'DataCenter GPU (80GB)'; bwMaxLlm = 4; smMaxAudio = 4;
    } else if (combined.includes('A6000') || combined.includes('L40')) {
        vramTotal = 48; hwTier = 'Pro Workstation (48GB)'; bwMaxLlm = 3; smMaxAudio = 4;
    } else if (combined.includes('5090')) {
        vramTotal = 32; hwTier = 'Enthusiast GPU (32GB)'; bwMaxLlm = 2; smMaxAudio = 3;
    } else if (combined.includes('3090') || combined.includes('4090') || combined.includes('TITAN')) {
        vramTotal = 24; hwTier = 'High-End GPU (24GB)'; bwMaxLlm = 2; smMaxAudio = 3;
    } else if (combined.includes('4080') || combined.includes('4070 TI SUPER') || combined.includes('4060 TI') || combined.includes('5080')) {
        vramTotal = 16; hwTier = 'Mid-High GPU (16GB)'; bwMaxLlm = 1; smMaxAudio = 2;
    } else if (combined.includes('3060') || combined.includes('4070') || combined.includes('3080')) {
        vramTotal = 12; hwTier = 'Mainstream GPU (12GB)'; bwMaxLlm = 1; smMaxAudio = 2;
    }

    let wLlm = 5.5;
    let largestLlm = '7B/8B 標準模型 (~5.5GB)';
    (modelsList || []).forEach(m =>{
        const ml = String(m).toLowerCase();
        if (ml.includes('whisper') || ml.includes('breeze-asr')) return;
        if (ml.includes('70b') || ml.includes('72b')) {
            if (42.0 >wLlm) { wLlm = 42.0; largestLlm = `${m} (~42GB)`; }
        } else if (ml.includes('32b') || ml.includes('27b') || ml.includes('30b')) {
            if (19.0 >wLlm) { wLlm = 19.0; largestLlm = `${m} (~19GB)`; }
        } else if (ml.includes('14b') || ml.includes('13b') || ml.includes('12b') || ml.includes('20b')) {
            if (11.5 >wLlm) { wLlm = 11.5; largestLlm = `${m} (~11.5GB)`; }
        }
    });

    const wAudio = 3.1;
    const vSys = Math.max(1.5, Math.round(vramTotal * 0.08 * 10) / 10);
    const avail = vramTotal - vSys - wLlm - wAudio;
    let recLlm = 1;
    let recAudio = 2;
    if (avail <= 2.5) {
        recLlm = 1;
        recAudio = vramTotal >= 12 ? 2 : 1;
    } else {
        recAudio = Math.min(smMaxAudio, Math.max(2, Math.floor((avail * 0.45) / 1.0)));
        const rem = avail - recAudio * 1.0;
        recLlm = Math.min(bwMaxLlm, Math.max(1, Math.floor(rem / 2.0)));
    }
    const recPeak = Math.round((vSys + wLlm + recLlm * 2.0 + wAudio + recAudio * 1.0) * 10) / 10;
    return {
        hw_tier: hwTier,
        vram_total_gb: vramTotal,
        largest_llm_name: largestLlm,
        recommended_llm_slots: recLlm,
        recommended_audio_slots: recAudio,
        rec_peak_vram_gb: recPeak,
        rationale: `硬體判定為 <b>${escapeHtml(hwTier)}</b>，常駐最大模型 <b>${escapeHtml(largestLlm)}</b>+ 語音權重 (3.1GB) + 系統保留 (${vSys}GB)。建議配置 <b>LLM ${recLlm} 槽 ＋  語音 ${recAudio} 槽</b>（預估滿載峰值 <b>${recPeak}GB / ${vramTotal}GB</b>，語音 ≥2 槽可確保長音檔切片與短音檔平行不塞車）。`
    };
}

function renderModalCapacityPlan(plan) {
    if (!plan) return;
    currentModalRecommendedSlots = {
        llm: plan.recommended_llm_slots || 1,
        audio: plan.recommended_audio_slots || 2
    };
    const textEl = document.getElementById('nodeCapacityPlanText');
    if (textEl) {
        textEl.innerHTML = `
            <div>• 硬體等級：<b>${escapeHtml(plan.hw_tier || 'Standard GPU')}</b>｜ 預估總顯存：<b>${plan.vram_total_gb || 16} GB</b></div>
            <div>• 最佳槽位建議：<span style="color:#34d399; font-weight:700;">LLM ${currentModalRecommendedSlots.llm} 槽 ＋  語音 ${currentModalRecommendedSlots.audio} 槽</span>（滿載峰值預估 <b>~${plan.rec_peak_vram_gb || 11.5} GB</b>）</div>
            <div style="font-size:0.74rem; margin-top:4px; color:var(--text-muted);">依據：LLM 每槽 +2GB KV Cache (受限於頻寬)；語音 FP16 批次每槽僅 +1GB，設 ≥2 槽可徹底消除長短音檔排隊阻塞。</div>
        `;
    }
}

function openAddClusterNodeModal() {
    document.getElementById('clusterNodeModalTitle').textContent = '新增客體算力節點';
    document.getElementById('nodeEditId').value = '';
    document.getElementById('nodeName').value = '';
    document.getElementById('nodeBaseUrl').value = '';
    const keyInput = document.getElementById('nodeApiKey');
    if (keyInput) {
        keyInput.value = 'sk-worker-default-secret';
        keyInput.placeholder = '預設: sk-worker-default-secret 或客體開立之金鑰';
        keyInput.required = true;
    }
    const keyHelp = document.getElementById('nodeApiKeyHelp');
    if (keyHelp) {
        keyHelp.style.display = 'block';
        keyHelp.textContent = '提示：極簡 Worker 預設金鑰為 sk-worker-default-secret';
    }
    document.getElementById('nodeIsActive').checked = true;
    document.getElementById('nodeActiveGroup').style.display = 'none';
    const concInput = document.getElementById('nodeMaxConcurrency');
    if (concInput) concInput.value = '1';
    const audioConcInput = document.getElementById('nodeMaxAudioConcurrency');
    if (audioConcInput) audioConcInput.value = '2';
    renderModalCapacityPlan(computeClientCapacityPlanPreview('', '', []));
    const testBox = document.getElementById('nodeTestResultBox');
    if (testBox) testBox.classList.add('hidden');
    document.getElementById('clusterNodeModal').classList.add('show');
}

function openEditClusterNodeModal(nodeId) {
    const node = currentClusterNodes.find(n =>n.id === nodeId);
    if (!node) return;
    document.getElementById('clusterNodeModalTitle').textContent = '編輯客體算力節點';
    document.getElementById('nodeEditId').value = node.id;
    document.getElementById('nodeName').value = node.name || '';
    document.getElementById('nodeBaseUrl').value = node.base_url || '';
    const keyInput = document.getElementById('nodeApiKey');
    if (keyInput) {
        keyInput.value = node.api_key || '';
        keyInput.placeholder = '若不變更金鑰，可保留原樣或留空 (Worker 預設: sk-worker-default-secret)';
        keyInput.required = false;
    }
    const keyHelp = document.getElementById('nodeApiKeyHelp');
    if (keyHelp) {
        keyHelp.style.display = 'block';
        keyHelp.textContent = '提示：編輯現有節點時，若改跑極簡 Worker 可填寫 sk-worker-default-secret；留空則保留原金鑰。';
    }
    const isGb10 = String(node.name || '').toUpperCase().includes('GB10') || String(node.gpu_name || '').toUpperCase().includes('GB10');
    const concInput = document.getElementById('nodeMaxConcurrency');
    if (concInput) {
        concInput.value = String(node.max_concurrency || (isGb10 ? 2 : 1));
    }
    const audioConcInput = document.getElementById('nodeMaxAudioConcurrency');
    if (audioConcInput) {
        audioConcInput.value = String(node.max_audio_concurrency || (isGb10 ? 4 : 2));
    }
    const plan = node.capacity_plan || computeClientCapacityPlanPreview(node.name, node.gpu_name, node.discovered_models);
    renderModalCapacityPlan(plan);
    document.getElementById('nodeIsActive').checked = node.is_active === 1;
    document.getElementById('nodeActiveGroup').style.display = 'block';
    const testBox = document.getElementById('nodeTestResultBox');
    if (testBox) testBox.classList.add('hidden');
    document.getElementById('clusterNodeModal').classList.add('show');
}

async function testClusterNodeConnection() {
    const editId = document.getElementById('nodeEditId').value;
    const baseUrl = document.getElementById('nodeBaseUrl').value.trim();
    let apiKey = document.getElementById('nodeApiKey').value.trim();
    if (!apiKey && editId) {
        const existing = currentClusterNodes.find(n =>n.id === editId);
        if (existing && existing.api_key) apiKey = existing.api_key;
    }
    const testBtn = document.getElementById('testNodeBtn');
    const resultBox = document.getElementById('nodeTestResultBox');
    const resultText = document.getElementById('nodeTestResultText');

    if (!baseUrl || !apiKey) {
        showToast('請先填寫「客體內網網址」與「API 金鑰」', 'error');
        return;
    }

    testBtn.disabled = true;
    testBtn.textContent = '探測中...';
    resultBox.classList.remove('hidden');
    resultText.innerHTML = '<span style="color:var(--accent-blue);">正在向客體發送 Ping 與模型探測請求...</span>';

    try {
        const res = await fetch('/api/admin/cluster/nodes/test', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ base_url: baseUrl, api_key: apiKey })
        });
        const data = await res.json();
        if (data.status === 'online') {
            const modelsCount = (data.discovered_models || []).length;
            const nodeNameVal = document.getElementById('nodeName')?.value || '';
            const livePlan = computeClientCapacityPlanPreview(nodeNameVal, data.gpu_name, data.discovered_models);
            renderModalCapacityPlan(livePlan);
            resultText.innerHTML = `
                <span style="color:var(--accent-green); font-weight:600;">連線成功！</span><br>
                • 網路延遲：<b>${data.last_ping_ms} ms</b><br>
                • 顯卡型號：<b>${escapeHtml(data.gpu_name || '未知')}</b><br>
                • 自動發現模型數：<b>${modelsCount} 個</b>(含語音與 LLM)<br>
                • 智慧槽位建議：<b>LLM ${livePlan.recommended_llm_slots} 槽 ＋  語音 ${livePlan.recommended_audio_slots} 槽</b>
            `;
            showToast(' 客體連線測試成功！已自動更新最佳槽位建議', 'success');
        } else {
            const errReason = data.error_detail ? `<br>• 診斷原因：<b>${escapeHtml(data.error_detail)}</b>` : '';
            resultText.innerHTML = `<span style="color:var(--accent-red); font-weight:600;">連線失敗或客體離線</span>${errReason}<br>請確認客體 Worker 是否已啟動 (Port 8090)、防火牆是否放行，以及 Worker API Key 是否一致。`;
            showToast(' 客體連線失敗', 'error');
        }
    } catch(err) {
        resultText.innerHTML = `<span style="color:var(--accent-red); font-weight:600;">連線測試發生例外：${err.message}</span>`;
        showToast('連線測試例外: ' + err.message, 'error');
    } finally {
        testBtn.disabled = false;
        testBtn.textContent = '測試連線與探測模型';
    }
}

async function saveClusterNode(e) {
    e.preventDefault();
    const editId = document.getElementById('nodeEditId').value;
    const name = document.getElementById('nodeName').value.trim();
    const baseUrl = document.getElementById('nodeBaseUrl').value.trim();
    const apiKey = document.getElementById('nodeApiKey').value.trim();
    const isActive = document.getElementById('nodeIsActive').checked;
    const maxConcurrency = parseInt(document.getElementById('nodeMaxConcurrency')?.value || '1', 10) || 1;
    const maxAudioConcurrency = parseInt(document.getElementById('nodeMaxAudioConcurrency')?.value || '2', 10) || 2;
    const saveBtn = document.getElementById('saveNodeBtn');

    if (!name || !baseUrl) {
        showToast('請完整填寫節點名稱與客體網址', 'error');
        return;
    }

    if (!editId && !apiKey) {
        showToast('新增客體節點必須填寫 API 金鑰', 'error');
        return;
    }

    saveBtn.disabled = true;
    saveBtn.textContent = '儲存中...';

    try {
        let res;
        if (editId) {
            res = await fetch(`/api/admin/cluster/nodes/${editId}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ 
                    name, 
                    base_url: baseUrl, 
                    api_key: apiKey || undefined, 
                    is_active: isActive,
                    max_concurrency: maxConcurrency,
                    max_audio_concurrency: maxAudioConcurrency
                })
            });
        } else {
            res = await fetch('/api/admin/cluster/nodes', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    name,
                    base_url: baseUrl,
                    api_key: apiKey,
                    max_concurrency: maxConcurrency,
                    max_audio_concurrency: maxAudioConcurrency
                })
            });
        }

        if (res.ok) {
            document.getElementById('clusterNodeModal').classList.remove('show');
            await fetchClusterNodes();
            showToast(editId ? '客體節點設定已更新' : '客體節點新增成功', 'success');
        } else {
            const err = await res.json();
            showToast(err.detail || '儲存節點失敗', 'error');
        }
    } catch(err) {
        showToast('網路請求失敗: ' + err.message, 'error');
    } finally {
        saveBtn.disabled = false;
        saveBtn.textContent = '確認儲存節點';
    }
}

async function syncClusterNode(nodeId) {
    try {
        const res = await fetch(`/api/admin/cluster/nodes/${nodeId}/sync`, { method: 'POST' });
        if (res.ok) {
            await fetchClusterNodes();
        } else {
            alert('探測失敗');
        }
    } catch(err) {
        alert('探測網路請求失敗: ' + err.message);
    }
}

async function deleteClusterNode(nodeId) {
    if (!confirm('確定要刪除此客體算力節點嗎？刪除後主體將不再派工至此機器。')) return;
    try {
        const res = await fetch(`/api/admin/cluster/nodes/${nodeId}`, { method: 'DELETE' });
        if (res.ok) {
            await fetchClusterNodes();
        } else {
            alert('刪除節點失敗');
        }
    } catch(err) {
        alert('網路請求失敗: ' + err.message);
    }
}

function openEditKeyNodesModal(keyId, keyName, allowedNodeIds) {
    document.getElementById('editKeyNodesKeyId').value = keyId;
    document.getElementById('editKeyNodesKeyName').textContent = keyName;

    let selectedList = [];
    if (allowedNodeIds && allowedNodeIds !== '*') {
        try {
            selectedList = JSON.parse(allowedNodeIds);
        } catch(e) {
            selectedList = [allowedNodeIds];
        }
        document.getElementById('editNodeScopeCustom').checked = true;
        document.getElementById('editCustomNodesCheckboxList').classList.remove('hidden');
    } else {
        document.getElementById('editNodeScopeAll').checked = true;
        document.getElementById('editCustomNodesCheckboxList').classList.add('hidden');
    }

    renderNodeCheckboxes('editCustomNodesCheckboxList', selectedList, 'editKeyNode_');
    document.getElementById('editKeyNodesModal').classList.add('show');
}

async function saveKeyNodesPermission() {
    const keyId = document.getElementById('editKeyNodesKeyId').value;
    const isCustom = document.getElementById('editNodeScopeCustom').checked;

    let allowedStr = '*';
    if (isCustom) {
        const checkedBoxes = document.querySelectorAll('input[name="editKeyNode_"]:checked');
        const ids = Array.from(checkedBoxes).map(b =>b.value);
        if (ids.length === 0) {
            alert('請至少勾選一個授權運算節點，或選擇「全域自動調度」');
            return;
        }
        allowedStr = JSON.stringify(ids);
    }

    try {
        const res = await fetch(`/api/admin/keys/${keyId}/nodes`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ allowed_node_ids: allowedStr })
        });
        if (res.ok) {
            document.getElementById('editKeyNodesModal').classList.remove('show');
            await fetchKeys();
        } else {
            alert('更新金鑰節點權限失敗');
        }
    } catch(err) {
        alert('網路請求失敗: ' + err.message);
    }
}

// ----------------- 事件監聽器設定 -----------------
function setupEventListeners() {
    const createModal = document.getElementById('createModal');
    const openBtn = document.getElementById('openCreateModalBtn') || document.getElementById('createKeyBtn');
    const createForm = document.getElementById('createKeyForm');
    const successModal = document.getElementById('successModal');
    const closeSuccessBtn = document.getElementById('closeSuccessModalBtn');
    const apiDocsModal = document.getElementById('apiDocsModal');
    const openApiDocsBtn = document.getElementById('openApiDocsBtn');
    const closeApiDocsModalBtn = document.getElementById('closeApiDocsModalBtn');
    const logoutBtn = document.getElementById('logoutBtn');
    
    // 點擊彈窗外部背景關閉彈窗 (加入 mousedown 比對與保護，防止選字或填寫到一半誤觸關閉)
    let modalMouseDownTarget = null;
    window.addEventListener('mousedown', (event) =>{
        modalMouseDownTarget = event.target;
    });

    window.addEventListener('click', (event) =>{
        if (event.target.classList.contains('modal') && modalMouseDownTarget === event.target) {
            const modalId = event.target.id;
            const protectedModals = ['clusterNodeModal', 'keySecurityPolicyModal', 'editKeyNodesModal', 'createModal'];
            if (protectedModals.includes(modalId)) {
                return;
            }
            event.target.classList.remove('show');
        }
    });

    const copyKeyBtn = document.getElementById('copyKeyBtn');
    if (copyKeyBtn) {
        copyKeyBtn.addEventListener('click', () =>{
            const keyText = document.getElementById('newKeyString')?.textContent;
            if (keyText && !keyText.includes('xxxxxx')) {
                copyToClipboard(keyText, copyKeyBtn, '已複製');
            }
        });
    }

    const closeClusterNodeModalBtn = document.getElementById('closeClusterNodeModalBtn');
    if (closeClusterNodeModalBtn) {
        closeClusterNodeModalBtn.addEventListener('click', () =>{
            document.getElementById('clusterNodeModal').classList.remove('show');
        });
    }

    const nodeNameInput = document.getElementById('nodeName');
    if (nodeNameInput) {
        nodeNameInput.addEventListener('input', () =>{
            const editId = document.getElementById('nodeEditId')?.value || '';
            const existing = editId ? currentClusterNodes.find(n =>n.id === editId) : null;
            const plan = computeClientCapacityPlanPreview(
                nodeNameInput.value,
                existing ? existing.gpu_name : '',
                existing ? existing.discovered_models : []
            );
            renderModalCapacityPlan(plan);
        });
    }

    const applyRecSlotsBtn = document.getElementById('applyRecommendedSlotsBtn');
    if (applyRecSlotsBtn) {
        applyRecSlotsBtn.addEventListener('click', () =>{
            const llmInput = document.getElementById('nodeMaxConcurrency');
            const audInput = document.getElementById('nodeMaxAudioConcurrency');
            if (llmInput) llmInput.value = String(currentModalRecommendedSlots.llm || 1);
            if (audInput) audInput.value = String(currentModalRecommendedSlots.audio || 2);
            showToast(` 已套用最佳建議槽位：LLM ${currentModalRecommendedSlots.llm} 槽 ＋ 語音 ${currentModalRecommendedSlots.audio} 槽`, 'success');
        });
    }

    const deepSyncClusterBtn = document.getElementById('deepSyncClusterBtn');
    if (deepSyncClusterBtn) {
        deepSyncClusterBtn.addEventListener('click', async () =>{
            deepSyncClusterBtn.disabled = true;
            deepSyncClusterBtn.textContent = '健檢探測中...';
            try {
                const res = await fetch('/api/admin/cluster/sync-all', { method: 'POST' });
                if (res.ok) {
                    const data = await res.json();
                    currentClusterNodes = data.nodes || [];
                    renderClusterNodesTable(currentClusterNodes);
                    showToast(' 全機台硬體效能、溫度與顯存檢測更新完成！', 'success');
                } else {
                    await fetchClusterNodes();
                }
            } catch (e) {
                showToast('全機台健檢連線異常: ' + e.message, 'error');
            } finally {
                deepSyncClusterBtn.disabled = false;
                deepSyncClusterBtn.textContent = '立即全機台健檢';
            }
        });
    }

    const refreshQueueBtn = document.getElementById('refreshQueueBtn');
    if (refreshQueueBtn) {
        refreshQueueBtn.addEventListener('click', fetchQueueTasks);
    }
    
    const savePriorityBtn = document.getElementById('savePriorityBtn');
    if (savePriorityBtn) {
        savePriorityBtn.addEventListener('click', async () =>{
            if (!editingTaskId) return;
            const newPri = parseInt(document.getElementById('newPriorityInput').value, 10);
            if (isNaN(newPri) || newPri < 1) {
                alert('請輸入大於等於 1 的有效優先序整數');
                return;
            }
            await updateTaskPriority(editingTaskId, newPri);
            document.getElementById('editPriorityModal').classList.remove('show');
        });
    }

    const closePriorityModalBtn = document.getElementById('closePriorityModalBtn');
    const closePriorityCross = document.querySelector('.close-priority-modal');
    if (closePriorityModalBtn) {
        closePriorityModalBtn.addEventListener('click', () =>{
            document.getElementById('editPriorityModal').classList.remove('show');
        });
    }
    if (closePriorityCross) {
        closePriorityCross.addEventListener('click', () =>{
            document.getElementById('editPriorityModal').classList.remove('show');
        });
    }

    const flushVramBtn = document.getElementById('flushVramBtn');
    if (flushVramBtn) {
        flushVramBtn.addEventListener('click', async () =>{
            flushVramBtn.disabled = true;
            flushVramBtn.textContent = '清理中...';
            try {
                const res = await fetch('/api/admin/vram/flush', { method: 'POST' });
                const data = await res.json();
                alert(data.message || '顯存清理完成！');
                fetchStats();
            } catch (e) {
                alert('顯存清理失敗：' + e.message);
            } finally {
                flushVramBtn.disabled = false;
                flushVramBtn.innerHTML = '<span>清理顯存</span>';
            }
        });
    }

    let detectedAudioDurationSec = null;
    const testApiKeySel = document.getElementById('testApiKeySelect');
    const testAudioSecSel = document.getElementById('testAudioSecurityLevel');
    if (testApiKeySel) {
        testApiKeySel.addEventListener('change', () =>{
            const selectedKeyObj = currentKeys.find(k =>k.key === testApiKeySel.value);
            if (selectedKeyObj && selectedKeyObj.security_policy && testAudioSecSel) {
                try {
                    const p = typeof selectedKeyObj.security_policy === 'string'
                        ? JSON.parse(selectedKeyObj.security_policy)
                        : selectedKeyObj.security_policy;
                    if (p && p.default_level) {
                        testAudioSecSel.value = String(p.default_level);
                    }
                } catch(e) {}
            }
            updateWhisperNodeOptionsByKey();
        });
    }
    if (testAudioSecSel) {
        testAudioSecSel.addEventListener('change', updateWhisperNodeOptionsByKey);
    }

    const testAudioFileInput = document.getElementById('testAudioFileInput');
    if (testAudioFileInput) {
        testAudioFileInput.addEventListener('change', () =>{
            const infoBox = document.getElementById('testAudioFileInfoBox');
            detectedAudioDurationSec = null;
            if (!testAudioFileInput.files || testAudioFileInput.files.length === 0) {
                if (infoBox) infoBox.classList.add('hidden');
                return;
            }
            const file = testAudioFileInput.files[0];
            const sizeMb = (file.size / (1024 * 1024)).toFixed(2);
            if (infoBox) {
                infoBox.classList.remove('hidden');
                infoBox.innerHTML = ` 檔案大小：<b>${sizeMb} MB</b>｜  正在解析音檔時長與預估切片...`;
            }

            try {
                const objectUrl = URL.createObjectURL(file);
                const tempAudio = new Audio();
                tempAudio.preload = 'metadata';
                tempAudio.onloadedmetadata = () =>{
                    URL.revokeObjectURL(objectUrl);
                    if (tempAudio.duration && isFinite(tempAudio.duration)) {
                        detectedAudioDurationSec = Math.round(tempAudio.duration * 10) / 10;
                        const slices = detectedAudioDurationSec >210 ? Math.ceil(detectedAudioDurationSec / 180) : 1;
                        const estMinSec = Math.max(2, Math.round(detectedAudioDurationSec / 16));
                        const estMaxSec = Math.max(4, Math.round(detectedAudioDurationSec / 8));
                        const sliceDesc = slices >1
                            ? ` 母機將自動切分為 <b>${slices} 個 3分鐘微切片</b>(支援高優先權任務插隊讓位)`
                            : ` 單片極速批次推論`;
                        if (infoBox) {
                            infoBox.innerHTML = `
                                 音檔總長度：<b>${formatDurationMmSs(detectedAudioDurationSec)}</b>(${sizeMb} MB)<br>
                                ${sliceDesc}<br>
                                 預估 GPU 轉譯耗時：約 <b>${formatDurationMmSs(estMinSec)} ~ ${formatDurationMmSs(estMaxSec)}</b>(視模型與算力節點而定)
                            `;
                        }
                    }
                };
                tempAudio.onerror = () =>{
                    URL.revokeObjectURL(objectUrl);
                };
                tempAudio.src = objectUrl;
            } catch (e) {}
        });
    }

    const whisperTestForm = document.getElementById('whisperTestForm');
    if (whisperTestForm) {
        whisperTestForm.addEventListener('submit', async (e) =>{
            e.preventDefault();
            const apiKey = document.getElementById('testApiKeySelect').value;
            const model = document.getElementById('testAudioModelSelect').value;
            const targetNodeId = document.getElementById('testAudioNodeSelect')?.value || 'auto';
            const secLevel = document.getElementById('testAudioSecurityLevel')?.value || '5';
            const priorityVal = document.getElementById('testAudioPriorityInput')?.value || '1';
            const fileInput = document.getElementById('testAudioFileInput');
            const btn = document.getElementById('startTranscribeBtn');
            const resultBox = document.getElementById('testResultBox');
            const resultText = document.getElementById('testResultText');
            const resultDuration = document.getElementById('testResultDuration');
            const resultNode = document.getElementById('testResultNode');

            const progressBox = document.getElementById('testAudioProgressBox');
            const progressBar = document.getElementById('testAudioProgressBar');
            const progressPct = document.getElementById('testAudioProgressPct');
            const progressStatus = document.getElementById('testAudioProgressStatus');
            const progressNode = document.getElementById('testAudioProgressNode');
            const progressEta = document.getElementById('testAudioProgressEta');

            if (!apiKey || !fileInput.files || fileInput.files.length === 0) {
                alert('請選擇 API Key 並選擇音檔');
                return;
            }
            if (targetNodeId === 'none') {
                alert('此 API Key 在所選機密等級下無可用授權節點');
                return;
            }

            const clientTaskId = 'task-audio-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 6);
            const formData = new FormData();
            formData.append('file', fileInput.files[0]);
            formData.append('model', model);
            formData.append('priority', String(priorityVal));
            formData.append('target_node_id', targetNodeId);
            formData.append('security_level', String(secLevel));
            formData.append('client_task_id', clientTaskId);
            if (detectedAudioDurationSec) {
                formData.append('audio_duration', String(detectedAudioDurationSec));
            }
            formData.append('response_format', 'verbose_json');

            btn.disabled = true;
            btn.textContent = '語音轉譯進行中 (可於下方與排隊調度區查看即時進度)...';
            resultBox.classList.add('hidden');

            if (progressBox) {
                progressBox.classList.remove('hidden');
                if (progressBar) progressBar.style.width = '5%';
                if (progressPct) progressPct.textContent = '5%';
                if (progressStatus) progressStatus.textContent = '正在上傳音檔並排入母機優先權佇列...';
                if (progressNode) progressNode.textContent = '目標算力：由母機指派中...';
                if (progressEta) progressEta.textContent = '已耗時: 0.0s | 預估剩餘: 計算中...';
            }

            const t0 = Date.now();
            let lastKnownNodeName = '-';
            const pollTimer = setInterval(async () =>{
                const elapsedSec = ((Date.now() - t0) / 1000).toFixed(1);
                try {
                    const tres = await fetch(`/v2/tasks/${clientTaskId}`);
                    if (tres.ok) {
                        const tinfo = await tres.json();
                        const pct = typeof tinfo.progress_pct === 'number' ? tinfo.progress_pct : 8;
                        if (progressBar) progressBar.style.width = `${pct}%`;
                        if (progressPct) progressPct.textContent = `${pct}%`;
                        if (progressStatus) {
                            progressStatus.textContent = tinfo.progress_msg || (tinfo.status === 'queued' ? '排隊等待算力槽位中...' : 'GPU 語音推論中...');
                        }
                        if (tinfo.node_name) {
                            lastKnownNodeName = tinfo.node_name;
                        }
                        if (progressNode) {
                            const nodeTxt = tinfo.node_name ? ` 執行子機: ${tinfo.node_name}` : (tinfo.target_desc || '等待分配');
                            progressNode.textContent = ` ${nodeTxt} (優先級 P=${tinfo.priority})`;
                        }
                        if (progressEta) {
                            const etaTxt = (tinfo.eta_sec !== null && tinfo.eta_sec !== undefined && tinfo.eta_sec >0)
                                ? formatDurationMmSs(tinfo.eta_sec)
                                : (detectedAudioDurationSec ? `約 ${formatDurationMmSs(Math.max(1, Math.round(detectedAudioDurationSec / 12 - elapsedSec)))}` : '計算中...');
                            progressEta.textContent = ` 已耗時: ${elapsedSec}s | 預估剩餘: ${etaTxt}`;
                        }
                    }
                } catch (e) {}
            }, 600);

            try {
                const endpoint = '/v2/audio/transcriptions';
                const res = await fetch(endpoint, {
                    method: 'POST',
                    headers: {
                        'Authorization': `Bearer ${apiKey}`,
                        'X-Target-Node-Id': targetNodeId,
                        'X-Security-Level': String(secLevel),
                        'X-Priority': String(priorityVal),
                        'X-Client-Task-Id': clientTaskId
                    },
                    body: formData
                });

                const durationSec = ((Date.now() - t0) / 1000).toFixed(2);
                resultDuration.textContent = durationSec;
                if (resultNode) resultNode.textContent = lastKnownNodeName;

                if (res.ok) {
                    if (progressBar) progressBar.style.width = '100%';
                    if (progressPct) progressPct.textContent = '100%';
                    if (progressStatus) progressStatus.textContent = ` 轉譯完成！(總耗時 ${durationSec}s)`;
                    const data = await res.json();
                    let text = data.text || '';
                    if (data.segments && Array.isArray(data.segments)) {
                        text = data.segments.map(s =>`[${s.start.toFixed(1)}s - ${s.end.toFixed(1)}s] ${s.text}`).join('\n');
                    }
                    resultText.textContent = text || JSON.stringify(data, null, 2);
                    resultBox.classList.remove('hidden');
                    fetchLogs('whisper');
                    fetchQueueTasks();
                } else {
                    let errMsg = '聽寫失敗';
                    try {
                        const err = await res.json();
                        errMsg = err.detail || JSON.stringify(err);
                    } catch (parseErr) {
                        try {
                            const rawTxt = await res.text();
                            errMsg = rawTxt || `伺服器回應錯誤 (HTTP ${res.status})`;
                        } catch (e) {
                            errMsg = `伺服器回應錯誤 (HTTP ${res.status})`;
                        }
                    }
                    if (progressStatus) progressStatus.textContent = ` 轉譯失敗: ${errMsg}`;
                    alert(errMsg);
                }
            } catch (err) {
                alert('網路請求失敗: ' + err.message);
            } finally {
                clearInterval(pollTimer);
                btn.disabled = false;
                btn.textContent = '開始轉譯測試';
            }
        });
    }

    if (openApiDocsBtn) {
        openApiDocsBtn.addEventListener('click', () =>{
            apiDocsModal.classList.add('show');
        });
    }

    const copyLogDetailBtn = document.getElementById('copyLogDetailBtn');
    if (copyLogDetailBtn) {
        copyLogDetailBtn.addEventListener('click', () =>{
            if (!currentActiveLogData) return;
            const textToCopy = `=== 時間: ${currentActiveLogData.time} | 模型: ${currentActiveLogData.model} ===\n\n===  請求內容 (Request) ===\n${currentActiveLogData.request}\n\n===  回應內容 (Response) ===\n${currentActiveLogData.response}`;
            copyToClipboard(textToCopy, copyLogDetailBtn, '明細已複製');
        });
    }

    const downloadLogTxtBtn = document.getElementById('downloadLogTxtBtn');
    if (downloadLogTxtBtn) {
        downloadLogTxtBtn.addEventListener('click', () =>{
            if (!currentActiveLogData) return;
            const fullContent = `[API LOG AUDIT DETAIL]\nTime: ${currentActiveLogData.time}\nModel: ${currentActiveLogData.model}\nLog ID: ${currentActiveLogData.id}\n\n====================  REQUEST (請求內容) ====================\n${currentActiveLogData.request}\n\n====================  RESPONSE (回應結果) ====================\n${currentActiveLogData.response}`;
            const blob = new Blob([fullContent], { type: 'text/plain;charset=utf-8' });
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = `log_audit_${currentActiveLogData.id}.txt`;
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            URL.revokeObjectURL(url);
        });
    }

    if (closeApiDocsModalBtn) {
        closeApiDocsModalBtn.addEventListener('click', () =>{
            apiDocsModal.classList.remove('show');
        });
    }

    if (logoutBtn) {
        // 導去 /logout：連中央帳號的登入狀態一併清除，再回到「已登出」確認頁。
        logoutBtn.addEventListener('click', () =>{
            window.location.href = '/logout';
        });
    }

    if (openBtn) {
        openBtn.addEventListener('click', () =>{
            document.getElementById('keyName').value = '';
            document.getElementById('keyExpiry').value = '';
            document.getElementById('keyStorePayloads').checked = false;
            document.getElementById('nodeScopeAll').checked = true;
            document.getElementById('customNodesCheckboxList').classList.add('hidden');
            renderNodeCheckboxes('customNodesCheckboxList', [], 'createKeyNode_');
            createModal.classList.add('show');
        });
    }

    // 建立金鑰中的節點範圍單選鈕切換
    document.querySelectorAll('input[name="nodeScope"]').forEach(radio =>{
        radio.addEventListener('change', (e) =>{
            const list = document.getElementById('customNodesCheckboxList');
            if (e.target.value === 'custom') {
                list.classList.remove('hidden');
            } else {
                list.classList.add('hidden');
            }
        });
    });

    // 編輯金鑰中的節點範圍單選鈕切換
    document.querySelectorAll('input[name="editNodeScope"]').forEach(radio =>{
        radio.addEventListener('change', (e) =>{
            const list = document.getElementById('editCustomNodesCheckboxList');
            if (e.target.value === 'custom') {
                list.classList.remove('hidden');
            } else {
                list.classList.add('hidden');
            }
        });
    });

    // 叢集節點操作按鈕
    const openAddClusterNodeBtn = document.getElementById('openAddClusterNodeBtn');
    if (openAddClusterNodeBtn) {
        openAddClusterNodeBtn.addEventListener('click', openAddClusterNodeModal);
    }

    const refreshClusterBtn = document.getElementById('refreshClusterBtn');
    if (refreshClusterBtn) {
        refreshClusterBtn.addEventListener('click', fetchClusterNodes);
    }

    const testNodeBtn = document.getElementById('testNodeBtn');
    if (testNodeBtn) {
        testNodeBtn.addEventListener('click', testClusterNodeConnection);
    }

    const clusterNodeForm = document.getElementById('clusterNodeForm');
    if (clusterNodeForm) {
        clusterNodeForm.addEventListener('submit', saveClusterNode);
    }

    const closeClusterCross = document.querySelector('.close-cluster-node-modal');
    if (closeClusterCross) {
        closeClusterCross.addEventListener('click', () =>{
            document.getElementById('clusterNodeModal').classList.remove('show');
        });
    }

    const saveKeyNodesBtn = document.getElementById('saveKeyNodesBtn');
    if (saveKeyNodesBtn) {
        saveKeyNodesBtn.addEventListener('click', saveKeyNodesPermission);
    }

    const closeKeyNodesModalBtn = document.getElementById('closeKeyNodesModalBtn');
    const closeKeyNodesCross = document.querySelector('.close-key-nodes-modal');
    if (closeKeyNodesModalBtn) {
        closeKeyNodesModalBtn.addEventListener('click', () =>{
            document.getElementById('editKeyNodesModal').classList.remove('show');
        });
    }
    if (closeKeyNodesCross) {
        closeKeyNodesCross.addEventListener('click', () =>{
            document.getElementById('editKeyNodesModal').classList.remove('show');
        });
    }

    // 機密等級矩陣 Modal 事件
    const saveSecPolicyBtn = document.getElementById('saveSecurityPolicyBtn');
    if (saveSecPolicyBtn) {
        saveSecPolicyBtn.addEventListener('click', saveSecurityPolicy);
    }
    const closeSecPolicyBtn = document.getElementById('closeSecurityPolicyModalBtn');
    const closeSecPolicyCross = document.querySelector('.close-security-policy-modal');
    if (closeSecPolicyBtn) {
        closeSecPolicyBtn.addEventListener('click', () =>{
            document.getElementById('keySecurityPolicyModal').classList.remove('show');
        });
    }
    if (closeSecPolicyCross) {
        closeSecPolicyCross.addEventListener('click', () =>{
            document.getElementById('keySecurityPolicyModal').classList.remove('show');
        });
    }

    const closeBtns = document.querySelectorAll('.close-modal');
    closeBtns.forEach(btn =>{
        btn.addEventListener('click', () =>{
            createModal.classList.remove('show');
            document.getElementById('logDetailModal').classList.remove('show');
            apiDocsModal.classList.remove('show');
            document.getElementById('clusterNodeModal').classList.remove('show');
            document.getElementById('editKeyNodesModal').classList.remove('show');
            document.getElementById('keySecurityPolicyModal').classList.remove('show');
        });
    });

    const closeDetailModalBtn = document.getElementById('closeDetailModalBtn');
    if (closeDetailModalBtn) {
        closeDetailModalBtn.addEventListener('click', () =>{
            document.getElementById('logDetailModal').classList.remove('show');
        });
    }

    if (createForm) {
        createForm.addEventListener('submit', async (e) =>{
            e.preventDefault();
            const name = document.getElementById('keyName').value.trim();
            const expiry = document.getElementById('keyExpiry').value;
            const storePayloads = document.getElementById('keyStorePayloads').checked;
            
            let allowedNodes = '*';
            if (document.getElementById('nodeScopeCustom').checked) {
                const checkedBoxes = document.querySelectorAll('input[name="createKeyNode_"]:checked');
                const ids = Array.from(checkedBoxes).map(b =>b.value);
                if (ids.length === 0) {
                    alert('請至少勾選一個授權運算節點，或選擇「全域自動調度」');
                    return;
                }
                allowedNodes = JSON.stringify(ids);
            }

            try {
                const response = await fetch('/api/admin/keys', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        name: name,
                        expires_in_days: expiry ? parseInt(expiry, 10) : null,
                        allowed_node_ids: allowedNodes,
                        store_payloads: storePayloads
                    })
                });
                
                if (response.ok) {
                    const data = await response.json();
                    createModal.classList.remove('show');
                    document.getElementById('newKeyString').textContent = data.key;
                    successModal.classList.add('show');
                    fetchDashboardData();
                } else {
                    const err = await response.json();
                    alert(err.detail || '建立失敗');
                }
            } catch (err) {
                alert('網路請求失敗');
            }
        });
    }

    if (closeSuccessBtn) {
        closeSuccessBtn.addEventListener('click', () =>{
            successModal.classList.remove('show');
        });
    }
}

// ----------------- 工具函數 -----------------
function formatDate(isoString) {
    if (!isoString) return '-';
    try {
        const str = String(isoString);
        const dateStr = str.endsWith('Z') || str.includes('+') ? str : str + '+08:00';
        const date = new Date(dateStr);
        if (isNaN(date.getTime())) return str;
        return date.toLocaleDateString('zh-TW', { timeZone: 'Asia/Taipei', year: 'numeric', month: '2-digit', day: '2-digit' });
    } catch(e) {
        return String(isoString);
    }
}

function formatTime(isoString) {
    if (!isoString) return '-';
    try {
        const str = String(isoString);
        const dateStr = str.endsWith('Z') || str.includes('+') ? str : str + '+08:00';
        const date = new Date(dateStr);
        if (isNaN(date.getTime())) return str;
        return date.toLocaleString('zh-TW', { timeZone: 'Asia/Taipei', hour12: false, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' });
    } catch(e) {
        return String(isoString);
    }
}

function formatTokens(num) {
    if (!num) return '0';
    if (num >= 1000000) return (num / 1000000).toFixed(2) + 'M';
    if (num >= 1000) return (num / 1000).toFixed(1) + 'k';
    return num.toString();
}

function escapeHtml(str) {
    if (!str) return '';
    return String(str).replace(/&/g, '&amp;')
                      .replace(/</g, '&lt;')
                      .replace(/>/g, '&gt;')
                      .replace(/"/g, '&quot;')
                      .replace(/'/g, '&#039;');
}

// =========================================================================
//  LLM 對話測試台 (Interactive Playground)
// =========================================================================
let llmChatAbortController = null;
let llmChatHistoryMessages = [];

function initLlmPlayground() {
    const sendBtn = document.getElementById('llmChatSendBtn');
    const stopBtn = document.getElementById('llmChatStopBtn');
    const input = document.getElementById('llmChatInput');
    const clearBtn = document.getElementById('llmTestClearChatBtn');
    const nodeSelect = document.getElementById('llmTestNodeSelect');
    const keySelect = document.getElementById('llmTestApiKeySelect');
    const secSelect = document.getElementById('llmTestSecurityLevel');

    if (sendBtn) sendBtn.addEventListener('click', sendChatMessage);
    if (stopBtn) stopBtn.addEventListener('click', stopChatMessage);
    if (clearBtn) clearBtn.addEventListener('click', clearChatHistory);
    if (nodeSelect) nodeSelect.addEventListener('change', onLlmTargetNodeChange);
    if (keySelect) keySelect.addEventListener('change', updateLlmNodeOptionsByKey);
    if (secSelect) secSelect.addEventListener('change', updateLlmNodeOptionsByKey);

    if (input) {
        input.addEventListener('keydown', (e) =>{
            if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                sendChatMessage();
            }
        });
        input.addEventListener('input', () =>{
            const counter = document.getElementById('chatTokensCounter');
            if (counter) counter.textContent = `${input.value.length} 字元`;
            input.style.height = 'auto';
            input.style.height = Math.min(input.scrollHeight, 180) + 'px';
        });
    }
}

/**
 * 計算當前所選 API Key 與機密等級下，真正允許調度的節點 ID 集合
 * 回傳 null 代表不限制 (*)，回傳 Set 則代表僅允許 Set 內的節點 ID
 */
function getAllowedNodeSetForKeyAndSec(apiKeyVal, secLevelVal) {
    if (!apiKeyVal) return null;
    const selectedKeyObj = currentKeys.find(k =>k.key === apiKeyVal);
    if (!selectedKeyObj) return null;

    let masterAcl = null;
    const rawAllowed = selectedKeyObj.allowed_node_ids;
    if (rawAllowed && rawAllowed !== '*') {
        try {
            const parsed = JSON.parse(rawAllowed);
            if (Array.isArray(parsed)) {
                masterAcl = new Set(parsed);
            }
        } catch (e) {
            masterAcl = new Set(String(rawAllowed).split(',').map(s =>s.trim()).filter(Boolean));
        }
    }

    let matrixAcl = null;
    if (selectedKeyObj.security_policy) {
        try {
            const policy = typeof selectedKeyObj.security_policy === 'string'
                ? JSON.parse(selectedKeyObj.security_policy)
                : selectedKeyObj.security_policy;
            const matrix = policy?.matrix || {};
            const secLevel = secLevelVal ? String(secLevelVal) : String(policy?.default_level || 5);
            const levelRule = matrix[secLevel];
            if (levelRule && Array.isArray(levelRule.allowed_nodes) && !levelRule.allowed_nodes.includes('*')) {
                matrixAcl = new Set(levelRule.allowed_nodes);
            }
        } catch (e) {}
    }

    if (masterAcl !== null && matrixAcl !== null) {
        return new Set([...masterAcl].filter(id =>matrixAcl.has(id)));
    } else if (masterAcl !== null) {
        return masterAcl;
    } else if (matrixAcl !== null) {
        return matrixAcl;
    }
    return null;
}

function getAllowedNodeSetForSelectedKey() {
    const keySelect = document.getElementById('llmTestApiKeySelect');
    const secSelect = document.getElementById('llmTestSecurityLevel');
    if (!keySelect || !keySelect.value) return null;
    return getAllowedNodeSetForKeyAndSec(keySelect.value, secSelect ? secSelect.value : '5');
}

function updateLlmPlaygroundControls() {
    // 1. API Key 選單
    const keySelect = document.getElementById('llmTestApiKeySelect');
    if (keySelect && currentKeys.length >0) {
        const curVal = keySelect.value;
        const activeKeys = currentKeys.filter(k =>k.is_active);
        keySelect.innerHTML = activeKeys.map(k => 
            `<option value="${escapeHtml(k.key)}">${escapeHtml(k.name)} (${k.key.substring(0, 12)}...)</option>`
        ).join('');
        if (curVal && activeKeys.some(k =>k.key === curVal)) {
            keySelect.value = curVal;
        }
    }

    // 2. 依所選 API Key 與機密等級過濾算力節點選單
    updateLlmNodeOptionsByKey();
}

function updateLlmNodeOptionsByKey() {
    const nodeSelect = document.getElementById('llmTestNodeSelect');
    if (!nodeSelect) return;

    const curVal = nodeSelect.value;
    const allowedSet = getAllowedNodeSetForSelectedKey();

    // 構建所有候選節點 (含母機 local 與遠端客體)
    const allNodesList = [];
    const localNodeInCluster = currentClusterNodes.find(n =>n.id === 'local');
    allNodesList.push({
        id: 'local',
        label: 'Local Master (母機)',
        status: localNodeInCluster ? localNodeInCluster.status : 'online'
    });

    currentClusterNodes.forEach(n =>{
        if (n.id !== 'local') {
            const isOnline = n.status === 'online';
            const statusLabel = isOnline ? '在線' : '離線';
            allNodesList.push({
                id: n.id,
                label: `${n.name} [${statusLabel}] (${n.gpu_name || '客體'})`,
                status: n.status
            });
        }
    });

    const permittedNodes = allNodesList.filter(n =>allowedSet === null || allowedSet.has(n.id));

    if (permittedNodes.length === 0) {
        nodeSelect.innerHTML = '<option value="none" disabled selected>此金鑰於當前機密等級無可用授權節點</option>';
    } else {
        let options = '<option value="auto">自動智慧調度 (僅限授權節點)</option>';
        permittedNodes.forEach(n =>{
            options += `<option value="${escapeHtml(n.id)}">${escapeHtml(n.label)}</option>`;
        });
        nodeSelect.innerHTML = options;

        if (curVal && (curVal === 'auto' || permittedNodes.some(n =>n.id === curVal))) {
            nodeSelect.value = curVal;
        } else {
            nodeSelect.value = 'auto';
        }
    }

    // 3. 模型選單 (依所選節點與金鑰授權範圍動態聯動)
    onLlmTargetNodeChange();
}

// ==================== 🔍 節點已探測模型彈窗 (Node Models Explorer) ====================
let currentNodeModelsState = {
    nodeId: '',
    nodeName: '',
    allModels: [],
    currentFilter: 'all',
    searchKeyword: ''
};

window.openNodeModelsModal = function(nodeId, nodeName) {
    const modal = document.getElementById('nodeModelsModal');
    if (!modal) return;

    let targetNode = null;
    if (typeof currentClusterNodes !== 'undefined') {
        targetNode = currentClusterNodes.find(n => String(n.id).replace(/[^a-zA-Z0-9_-]/g, '_') === nodeId || n.id === nodeId);
    }
    if (!targetNode && nodeId === 'local') {
        targetNode = { name: '主體本機', discovered_models: [] };
    }

    let models = [];
    if (targetNode) {
        if (Array.isArray(targetNode.discovered_models)) {
            models = targetNode.discovered_models;
        } else if (typeof targetNode.discovered_models === 'string') {
            try { models = JSON.parse(targetNode.discovered_models); } catch(e) { models = []; }
        }
    }

    currentNodeModelsState = {
        nodeId: nodeId,
        nodeName: nodeName || (targetNode ? targetNode.name : '算力節點'),
        allModels: models,
        currentFilter: 'all',
        searchKeyword: ''
    };

    const titleEl = document.getElementById('nodeModelsModalTitle');
    if (titleEl) titleEl.innerHTML = `<span>🖥️ 節點 [${escapeHtml(currentNodeModelsState.nodeName)}] - 已探測模型庫</span>`;
    
    const subEl = document.getElementById('nodeModelsModalSubtitle');
    if (subEl) subEl.textContent = `共探測到 ${models.length} 款已就緒之模型，依模型類型提供彩色標籤、即時過濾與一鍵測試`;

    const searchInput = document.getElementById('nodeModelSearchInput');
    if (searchInput) searchInput.value = '';

    // 計算各分類數量
    let counts = { all: models.length, llm: 0, embed: 0, audio: 0, vision: 0 };
    models.forEach(m => {
        const cat = getModelCategory(m);
        if (counts[cat.type] !== undefined) counts[cat.type]++;
        else counts.llm++;
    });

    const setEl = (id, val) => { const el = document.getElementById(id); if (el) el.textContent = val; };
    setEl('nodeModelCountAll', counts.all);
    setEl('nodeModelCountLlm', counts.llm);
    setEl('nodeModelCountEmbed', counts.embed);
    setEl('nodeModelCountAudio', counts.audio);
    setEl('nodeModelCountVision', counts.vision);

    filterNodeModelsList('all');
    modal.classList.add('show');
};

window.closeNodeModelsModal = function() {
    const modal = document.getElementById('nodeModelsModal');
    if (modal) modal.classList.remove('show');
};

window.filterNodeModelsList = function(filterType) {
    currentNodeModelsState.currentFilter = filterType;
    
    // 更新分類標籤按鈕高亮
    const filterBtns = document.querySelectorAll('#nodeModelFilterButtons button');
    filterBtns.forEach(btn => {
        if (btn.getAttribute('data-filter') === filterType || btn.id === `btnFilter${filterType.charAt(0).toUpperCase() + filterType.slice(1)}`) {
            btn.className = 'btn btn-sm btn-primary';
        } else {
            btn.className = 'btn btn-sm btn-secondary';
        }
    });

    renderNodeModelsGrid();
};

window.onNodeModelSearchInput = function(kw) {
    currentNodeModelsState.searchKeyword = String(kw || '').trim().toLowerCase();
    renderNodeModelsGrid();
};

function renderNodeModelsGrid() {
    const container = document.getElementById('nodeModelsGridContainer');
    const footerStats = document.getElementById('nodeModelsFooterStats');
    if (!container) return;

    const { allModels, currentFilter, searchKeyword } = currentNodeModelsState;

    let filtered = allModels.filter(m => {
        const cat = getModelCategory(m);
        if (currentFilter !== 'all' && cat.type !== currentFilter) return false;
        if (searchKeyword && !String(m).toLowerCase().includes(searchKeyword)) return false;
        return true;
    });

    if (footerStats) {
        footerStats.textContent = `顯示中：${filtered.length} / ${allModels.length} 款模型`;
    }

    if (filtered.length === 0) {
        container.innerHTML = `
            <div style="text-align: center; padding: 40px 20px; color: var(--text-muted);">
                <div style="font-size: 2.2rem; margin-bottom: 8px;">🔍</div>
                <div style="font-size: 0.95rem; font-weight: 600;">未找到符合條件的模型</div>
                <div style="font-size: 0.8rem; margin-top: 4px;">請嘗試切換上方分類標籤或清除搜尋關鍵字</div>
            </div>
        `;
        return;
    }

    container.innerHTML = filtered.map(m => {
        const cat = getModelCategory(m);
        let quickActionBtn = '';
        if (cat.type === 'llm') {
            quickActionBtn = `<button type="button" class="btn btn-secondary btn-xs" onclick="quickJumpToTest('llm', '${escapeHtml(m)}')" style="color:#93c5fd; border-color:rgba(59,130,246,0.35); font-size:0.72rem; padding:3px 9px;">💬 去對話</button>`;
        } else if (cat.type === 'embed') {
            quickActionBtn = `<button type="button" class="btn btn-secondary btn-xs" onclick="quickJumpToTest('embed', '${escapeHtml(m)}')" style="color:#f472b6; border-color:rgba(236,72,153,0.35); font-size:0.72rem; padding:3px 9px;">🧬 去向量</button>`;
        } else if (cat.type === 'audio') {
            quickActionBtn = `<button type="button" class="btn btn-secondary btn-xs" onclick="quickJumpToTest('audio', '${escapeHtml(m)}')" style="color:#d8b4fe; border-color:rgba(168,85,247,0.35); font-size:0.72rem; padding:3px 9px;">🎙️ 去轉譯</button>`;
        }

        return `
            <div class="node-model-card">
                <div class="node-model-card-name">
                    <span class="node-model-tag ${cat.badgeClass}" style="margin: 0; padding: 2px 7px; font-size: 0.72rem;">${cat.icon} ${cat.label}</span>
                    <span style="color: #f1f5f9; font-weight: 600;">${escapeHtml(m)}</span>
                </div>
                <div class="node-model-card-actions">
                    <button type="button" class="btn btn-secondary btn-xs" onclick="copyModelNameToClipboard('${escapeHtml(m)}')" title="複製完整模型名稱" style="font-size:0.72rem; padding:3px 9px;">
                        📋 複製
                    </button>
                    ${quickActionBtn}
                </div>
            </div>
        `;
    }).join('');
}

window.copyModelNameToClipboard = function(name) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(name).then(() => {
            showToast(`已複製模型名稱：${name}`, 'success');
        }).catch(() => {
            prompt('請手動複製模型名稱：', name);
        });
    } else {
        prompt('請手動複製模型名稱：', name);
    }
};

window.quickJumpToTest = function(type, modelName) {
    closeNodeModelsModal();
    if (type === 'llm') {
        const tabBtn = document.querySelector('[data-tab="tabContentLlmTest"]');
        if (tabBtn) tabBtn.click();
        const modelSelect = document.getElementById('llmTestModelSelect');
        if (modelSelect) {
            let found = false;
            for (let opt of modelSelect.options) {
                if (opt.value === modelName) { modelSelect.value = modelName; found = true; break; }
            }
            if (!found) {
                const newOpt = new Option(modelName, modelName, true, true);
                modelSelect.add(newOpt);
            }
        }
        const chatInput = document.getElementById('llmChatInput');
        if (chatInput) chatInput.focus();
        showToast(`已為您載入對話模型：${modelName}`, 'info');
    } else if (type === 'embed') {
        const tabBtn = document.querySelector('[data-tab="tabContentLlmTest"]');
        if (tabBtn) tabBtn.click();
        const embModelSelect = document.getElementById('embTestModelSelect');
        if (embModelSelect) {
            let found = false;
            for (let opt of embModelSelect.options) {
                if (opt.value === modelName) { embModelSelect.value = modelName; found = true; break; }
            }
            if (!found) {
                const newOpt = new Option(`🧬 ${modelName}`, modelName, true, true);
                embModelSelect.add(newOpt);
            }
        }
        const embInput = document.getElementById('embTestInput');
        if (embInput) {
            embInput.scrollIntoView({ behavior: 'smooth', block: 'center' });
            embInput.focus();
        }
        showToast(`已為您載入向量模型：${modelName}`, 'info');
    } else if (type === 'audio') {
        const tabBtn = document.querySelector('[data-tab="tabContentAudio"]');
        if (tabBtn) tabBtn.click();
        showToast(`已切換至語音辨識測試台`, 'info');
    }
};

// 保持向下相容性
window.toggleExpandNodeModels = function(safeNodeId) {
    window.openNodeModelsModal(safeNodeId);
};

function onLlmTargetNodeChange() {
    const nodeSelect = document.getElementById('llmTestNodeSelect');
    const modelSelect = document.getElementById('llmTestModelSelect');
    if (!nodeSelect || !modelSelect) return;

    const selectedNodeId = nodeSelect.value;
    const allowedSet = getAllowedNodeSetForSelectedKey();
    let availableModels = new Set();

    const isChatModel = (m) => {
        const ml = String(m).toLowerCase();
        if (ml.startsWith('whisper') || ml.startsWith('breeze')) return false;
        if (ml.includes('embed') || ml.includes('bge') || ml.includes('nomic')) return false;
        return true;
    };

    if (selectedNodeId === 'auto') {
        currentClusterNodes.forEach(n => {
            const isPermitted = (allowedSet === null || allowedSet.has(n.id));
            if (isPermitted && n.status === 'online' && n.discovered_models) {
                const models = Array.isArray(n.discovered_models) ? n.discovered_models : [];
                models.forEach(m => {
                    if (isChatModel(m)) availableModels.add(m);
                });
            }
        });
    } else if (selectedNodeId && selectedNodeId !== 'none') {
        const node = currentClusterNodes.find(n => n.id === selectedNodeId);
        if (node && node.discovered_models) {
            const models = Array.isArray(node.discovered_models) ? node.discovered_models : [];
            models.forEach(m => {
                if (isChatModel(m)) availableModels.add(m);
            });
        }
    }

    const curModel = modelSelect.value;
    const modelList = Array.from(availableModels);
    if (modelList.length > 0) {
        modelSelect.innerHTML = modelList.map(m => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`).join('');
        if (curModel && availableModels.has(curModel)) {
            modelSelect.value = curModel;
        }
    } else {
        modelSelect.innerHTML = '<option value="gemma4:latest">gemma4:latest (預設)</option><option value="llama3.1:latest">llama3.1:latest</option><option value="qwen2.5:latest">qwen2.5:latest</option>';
    }
}

function sendQuickPrompt(promptText) {
    const input = document.getElementById('llmChatInput');
    if (input) {
        input.value = promptText;
        input.dispatchEvent(new Event('input'));
        sendChatMessage();
    }
}

function clearChatHistory() {
    llmChatHistoryMessages = [];
    const container = document.getElementById('llmChatHistory');
    if (container) {
        container.innerHTML = `
            <div class="chat-welcome-box">
                <div class="welcome-icon" aria-hidden="true">AI</div>
                <h3>歡迎使用 Ollama 叢集對話測試台</h3>
                <p>請選擇左上方 API Key 與欲測試的模型，輸入問題後點選發送，即可體驗超低延遲智慧分流與即時打字機輸出效果。</p>
                <div class="quick-prompts">
                    <button class="btn-prompt-pill" onclick="sendQuickPrompt('你好！請簡單自我介紹，並告訴我你目前運行在哪一台伺服器上。')">自我介紹</button>
                    <button class="btn-prompt-pill" onclick="sendQuickPrompt('請用繁體中文寫一首關於高並發 GPU 算力叢集的現代短詩。')">現代詩創作</button>
                    <button class="btn-prompt-pill" onclick="sendQuickPrompt('請以繁體中文分析 2026 年邊緣 AI 伺服器與開源 LLM 的最新發展趨勢。')">最新趨勢解析</button>
                </div>
            </div>
        `;
    }
}

async function sendChatMessage() {
    const keySelect = document.getElementById('llmTestApiKeySelect');
    const nodeSelect = document.getElementById('llmTestNodeSelect');
    const modelSelect = document.getElementById('llmTestModelSelect');
    const secSelect = document.getElementById('llmTestSecurityLevel');
    const streamCheck = document.getElementById('llmTestStreamCheck');
    const priorityInput = document.getElementById('llmTestPriorityInput');
    const input = document.getElementById('llmChatInput');
    const sendBtn = document.getElementById('llmChatSendBtn');
    const stopBtn = document.getElementById('llmChatStopBtn');
    const chatHistory = document.getElementById('llmChatHistory');

    if (!input || !input.value.trim()) return;
    const userPrompt = input.value.trim();
    const apiKey = keySelect ? keySelect.value : '';
    if (!apiKey) {
        alert('請先選擇或建立 API Key');
        return;
    }

    const modelName = modelSelect ? modelSelect.value : 'gemma4:latest';
    const targetNodeId = nodeSelect ? nodeSelect.value : 'auto';
    if (targetNodeId === 'none') {
        showToast(' 所選 API Key 在目前機密等級下無任何授權可用之算力節點，請調整機密等級或金鑰節點授權。', 'error');
        return;
    }
    const securityLevel = secSelect ? parseInt(secSelect.value, 10) : 5;
    const isStream = streamCheck ? streamCheck.checked : true;
    const priority = priorityInput ? parseInt(priorityInput.value, 10) : 1;

    // 清空並重設輸入框高度
    input.value = '';
    input.style.height = 'auto';
    const counter = document.getElementById('chatTokensCounter');
    if (counter) counter.textContent = '0 字元';

    // 移除歡迎文字區塊 (若存在)
    const welcomeBox = chatHistory.querySelector('.chat-welcome-box');
    if (welcomeBox) welcomeBox.remove();

    // 1. 新增 User 對話框
    const userRow = document.createElement('div');
    userRow.className = 'chat-message-row user';
    userRow.innerHTML = `
        <div class="chat-bubble-header"><span>您</span>• <span>${formatTime(new Date())}</span></div>
        <div class="chat-bubble">${escapeHtml(userPrompt)}</div>
    `;
    chatHistory.appendChild(userRow);
    chatHistory.scrollTop = chatHistory.scrollHeight;

    // 更新歷史對話
    llmChatHistoryMessages.push({ role: 'user', content: userPrompt });

    // 2. 建立 Assistant 對話框
    const assistantRow = document.createElement('div');
    assistantRow.className = 'chat-message-row assistant';
    const bubbleId = 'ai_bubble_' + Date.now();
    const metricsId = 'ai_metrics_' + Date.now();
    assistantRow.innerHTML = `
        <div class="chat-bubble-header"><span>${escapeHtml(modelName)}</span>• <span class="header-node-name">調度中...</span></div>
        <div class="chat-bubble" id="${bubbleId}"><span class="chat-loading-dots">AI 正在思考中...</span></div>
        <div class="chat-metrics-pill hidden" id="${metricsId}"></div>
    `;
    chatHistory.appendChild(assistantRow);
    chatHistory.scrollTop = chatHistory.scrollHeight;

    const bubbleEl = document.getElementById(bubbleId);
    const metricsEl = document.getElementById(metricsId);
    const nodeHeaderEl = assistantRow.querySelector('.header-node-name');

    // UI 切換為發送中
    sendBtn.classList.add('hidden');
    stopBtn.classList.remove('hidden');

    llmChatAbortController = new AbortController();
    const startTime = performance.now();
    let firstTokenTime = null;
    let fullOutputText = '';
    let dispatchedNodeName = '調度分派中';

    const reqBody = {
        model: modelName,
        messages: llmChatHistoryMessages,
        stream: isStream,
        priority: priority,
        security_level: securityLevel
    };
    if (targetNodeId && targetNodeId !== 'auto') {
        reqBody.target_node_id = targetNodeId;
    }

    try {
        const response = await fetch('/v2/chat/completions', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'Authorization': `Bearer ${apiKey}`,
                'X-Target-Node-Id': targetNodeId !== 'auto' ? targetNodeId : '',
                'X-Security-Level': String(securityLevel),
                'X-Priority': String(priority)
            },
            body: JSON.stringify(reqBody),
            signal: llmChatAbortController.signal
        });

        const rawNodeName = response.headers.get('X-Dispatched-Node');
        if (rawNodeName) {
            try {
                dispatchedNodeName = decodeURIComponent(rawNodeName);
            } catch(e) {
                dispatchedNodeName = rawNodeName;
            }
        } else {
            dispatchedNodeName = (targetNodeId !== 'auto' ? targetNodeId : '智能調度節點');
        }
        if (nodeHeaderEl) nodeHeaderEl.textContent = dispatchedNodeName;

        if (!response.ok) {
            const errText = await response.text();
            bubbleEl.innerHTML = `<span style="color:var(--accent-red);">請求失敗 (${response.status}): ${escapeHtml(errText)}</span>`;
            return;
        }

        if (isStream) {
            bubbleEl.textContent = '';
            const reader = response.body.getReader();
            const decoder = new TextDecoder('utf-8');
            let buffer = '';

            while (true) {
                const { done, value } = await reader.read();
                if (done) break;

                if (!firstTokenTime) {
                    firstTokenTime = performance.now();
                }

                buffer += decoder.decode(value, { stream: true });
                const lines = buffer.split('\n');
                buffer = lines.pop();

                for (const line of lines) {
                    const trimmed = line.trim();
                    if (!trimmed || trimmed.startsWith(':')) continue;

                    if (trimmed.startsWith('data:')) {
                        const jsonStr = trimmed.replace(/^data:\s*/, '');
                        if (jsonStr === '[DONE]') continue;
                        try {
                            const parsed = JSON.parse(jsonStr);
                            const delta = parsed.choices?.[0]?.delta?.content || parsed.message?.content || parsed.response || '';
                            if (delta) {
                                fullOutputText += delta;
                                bubbleEl.textContent = fullOutputText;
                                chatHistory.scrollTop = chatHistory.scrollHeight;
                            }
                        } catch(e) {}
                    } else if (trimmed.startsWith('{') && trimmed.endsWith('}')) {
                        try {
                            const parsed = JSON.parse(trimmed);
                            const delta = parsed.response || parsed.message?.content || '';
                            if (delta) {
                                fullOutputText += delta;
                                bubbleEl.textContent = fullOutputText;
                                chatHistory.scrollTop = chatHistory.scrollHeight;
                            }
                        } catch(e) {}
                    }
                }
            }
        } else {
            const data = await response.json();
            firstTokenTime = performance.now();
            if (data.choices && data.choices[0] && data.choices[0].message) {
                fullOutputText = data.choices[0].message.content || '';
            } else if (data.message) {
                fullOutputText = data.message.content || '';
            } else if (data.response) {
                fullOutputText = data.response;
            } else {
                fullOutputText = JSON.stringify(data, null, 2);
            }
            bubbleEl.textContent = fullOutputText;
        }

        const endTime = performance.now();
        const totalDurationSec = ((endTime - startTime) / 1000).toFixed(2);
        const ttftMs = firstTokenTime ? Math.round(firstTokenTime - startTime) : '-';
        const charCount = fullOutputText.length;
        const speed = totalDurationSec >0 ? (charCount / parseFloat(totalDurationSec)).toFixed(1) : '-';

        if (metricsEl) {
            metricsEl.innerHTML = `
                <span>節點: <b class="metric-node">${escapeHtml(dispatchedNodeName)}</b></span>
                <span>TTFT: <b>${ttftMs}ms</b></span>
                <span>耗時: <b>${totalDurationSec}s</b></span>
                <span>速度: <b class="metric-speed">${speed} 字/s</b></span>
                <span>機密等級: <b>${securityLevel}</b></span>
            `;
            metricsEl.classList.remove('hidden');
        }

        llmChatHistoryMessages.push({ role: 'assistant', content: fullOutputText });
        fetchLogs('ollama');

    } catch (err) {
        if (err.name === 'AbortError') {
            bubbleEl.innerHTML += '<br><span style="color:var(--text-muted); font-size:0.8rem;">[已手動中止生成]</span>';
        } else {
            bubbleEl.innerHTML = `<span style="color:var(--accent-red);">傳輸錯誤: ${escapeHtml(err.message)}</span>`;
        }
    } finally {
        sendBtn.classList.remove('hidden');
        stopBtn.classList.add('hidden');
        llmChatAbortController = null;
        chatHistory.scrollTop = chatHistory.scrollHeight;
    }
}

function stopChatMessage() {
    if (llmChatAbortController) {
        llmChatAbortController.abort();
    }
}

// =========================================================================
//  即時 API 流量資料流監控 (Live Stream SSE)
// =========================================================================
let liveStreamEventSource = null;
let isLiveStreamPaused = false;
let liveStreamCount = 0;
let liveStreamLatencies = [];

function initLiveStream() {
    const toggleBtn = document.getElementById('toggleLiveStreamBtn');
    const clearBtn = document.getElementById('clearLiveLogsTableBtn');
    const filterCat = document.getElementById('liveFilterCategory');
    const filterStat = document.getElementById('liveFilterStatus');

    if (toggleBtn) toggleBtn.addEventListener('click', toggleLiveStream);
    if (clearBtn) clearBtn.addEventListener('click', clearLiveLogsTable);
    if (filterCat) filterCat.addEventListener('change', filterLiveLogs);
    if (filterStat) filterStat.addEventListener('change', filterLiveLogs);
}

function startLiveStream() {
    if (liveStreamEventSource) return;

    const statusIndicator = document.getElementById('liveStreamStatusIndicator');
    const statusText = document.getElementById('liveStreamStatusText');
    const toggleBtn = document.getElementById('toggleLiveStreamBtn');

    try {
        liveStreamEventSource = new EventSource('/api/admin/logs/stream');
        
        liveStreamEventSource.onopen = () =>{
            if (statusIndicator) {
                statusIndicator.classList.remove('offline');
                statusIndicator.classList.add('online');
            }
            if (statusText) statusText.textContent = '連線中 (Live)';
            if (toggleBtn) toggleBtn.textContent = '暫停監看';
            isLiveStreamPaused = false;
        };

        liveStreamEventSource.onmessage = (event) =>{
            if (!event.data || event.data.startsWith(':')) return;
            try {
                const logItem = JSON.parse(event.data);
                if (logItem && logItem.id) {
                    appendLiveLogRow(logItem);
                }
            } catch(e) {}
        };

        liveStreamEventSource.onerror = () =>{
            if (statusIndicator) {
                statusIndicator.classList.remove('online');
                statusIndicator.classList.add('offline');
            }
            if (statusText) statusText.textContent = '重連中...';
        };
    } catch(err) {
        console.error('SSE connection failed:', err);
    }
}

function stopLiveStream() {
    if (liveStreamEventSource) {
        liveStreamEventSource.close();
        liveStreamEventSource = null;
    }
    const statusIndicator = document.getElementById('liveStreamStatusIndicator');
    const statusText = document.getElementById('liveStreamStatusText');
    const toggleBtn = document.getElementById('toggleLiveStreamBtn');

    if (statusIndicator) {
        statusIndicator.classList.remove('online');
        statusIndicator.classList.add('offline');
    }
    if (statusText) statusText.textContent = '已暫停 (零資源消耗)';
    if (toggleBtn) toggleBtn.textContent = '恢復連線';
    isLiveStreamPaused = true;
}

function toggleLiveStream() {
    if (isLiveStreamPaused || !liveStreamEventSource) {
        startLiveStream();
    } else {
        stopLiveStream();
    }
}

function clearLiveLogsTable() {
    const tbody = document.getElementById('liveLogsTableBody');
    if (tbody) {
        tbody.innerHTML = `
            <tr id="liveLogEmptyRow">
                <td colspan="9" class="empty-cell" style="padding: 40px 0; text-align: center;">
                    <div class="empty-state-mark" aria-hidden="true">LIVE</div>
                    <div>即時監控畫面已清空，等待新請求抵達...</div>
                </td>
            </tr>
        `;
    }
    liveStreamCount = 0;
    liveStreamLatencies = [];
    const totalEl = document.getElementById('liveMetricTotal');
    const avgEl = document.getElementById('liveMetricAvgLatency');
    if (totalEl) totalEl.textContent = '0';
    if (avgEl) avgEl.textContent = '-';
}

function appendLiveLogRow(log) {
    const tbody = document.getElementById('liveLogsTableBody');
    if (!tbody) return;

    const emptyRow = document.getElementById('liveLogEmptyRow');
    if (emptyRow) emptyRow.remove();

    const existIdx = currentLogs.findIndex(l =>l.id === log.id);
    if (existIdx >= 0) {
        currentLogs[existIdx] = log;
    } else {
        currentLogs.unshift(log);
    }

    liveStreamCount++;
    if (log.duration_ms) {
        liveStreamLatencies.push(log.duration_ms);
        if (liveStreamLatencies.length >50) liveStreamLatencies.shift();
    }

    const totalEl = document.getElementById('liveMetricTotal');
    const avgEl = document.getElementById('liveMetricAvgLatency');
    if (totalEl) totalEl.textContent = liveStreamCount;
    if (avgEl && liveStreamLatencies.length >0) {
        const sum = liveStreamLatencies.reduce((a, b) =>a + b, 0);
        avgEl.textContent = Math.round(sum / liveStreamLatencies.length);
    }

    const time = formatTime(log.timestamp);
    const resolvedKeyName = log.key_name || (currentKeys.find(k =>k.id === log.key_id)?.name);
    const keyName = resolvedKeyName ? escapeHtml(resolvedKeyName) : '<span class="text-muted">已刪除金鑰</span>';
    const model = log.model || '-';
    const endpoint = log.endpoint || '-';
    const tokens = `${log.prompt_tokens || 0} / ${log.completion_tokens || 0}`;
    const duration = log.duration_ms ? `${(log.duration_ms / 1000).toFixed(2)}s` : '-';
    
    const isError = log.status_code >= 400;
    const statusBadge = isError ? 
        `<span class="badge badge-danger">${log.status_code}</span>` : 
        `<span class="badge badge-success">${log.status_code}</span>`;

    const isWhisper = endpoint.includes('/audio');
    const reqPreview = log.request_content
        ? escapeHtml(log.request_content.substring(0, 48)) + (log.request_content.length >48 ? '...' : '')
        : (isPayloadHidden(log) ? '<span class="text-muted">已隱藏（金鑰不保存內容）</span>' : '-');

    const tr = document.createElement('tr');
    tr.className = 'new-live-row';
    tr.dataset.category = isWhisper ? 'whisper' : 'llm';
    tr.dataset.statusCode = log.status_code;
    tr.innerHTML = `
        <td style="font-family: monospace; font-size: 0.8rem;">${time}</td>
        <td><b>${keyName}</b></td>
        <td><span class="node-model-tag" style="color:#c4b5fd;">${escapeHtml(model)}</span></td>
        <td><code style="font-size:0.75rem; color:var(--text-muted);">${escapeHtml(endpoint)}</code></td>
        <td>${tokens}</td>
        <td>${duration}</td>
        <td>${statusBadge}</td>
        <td style="max-width: 220px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 0.82rem; color: var(--text-secondary);" title="${escapeHtml(log.request_content || '')}">${reqPreview}</td>
        <td>
            <button class="btn btn-secondary btn-sm" onclick="openLogDetailModal('${log.id}')" style="padding: 2px 6px; font-size: 0.75rem;">
                 明細
            </button>
        </td>
    `;

    tbody.insertBefore(tr, tbody.firstChild);

    if (tbody.children.length >100) {
        tbody.removeChild(tbody.lastChild);
    }

    applyRowFilters(tr);

    const autoScroll = document.getElementById('liveLogAutoScroll');
    if (autoScroll && autoScroll.checked) {
        const tableContainer = tbody.closest('.logs-table-container');
        if (tableContainer) tableContainer.scrollTop = 0;
    }
}

function filterLiveLogs() {
    const tbody = document.getElementById('liveLogsTableBody');
    if (!tbody) return;
    Array.from(tbody.children).forEach(row =>{
        applyRowFilters(row);
    });
}

function applyRowFilters(row) {
    if (!row.dataset) return;
    const catFilter = document.getElementById('liveFilterCategory')?.value || 'all';
    const statFilter = document.getElementById('liveFilterStatus')?.value || 'all';

    const rowCat = row.dataset.category;
    const rowCode = parseInt(row.dataset.statusCode, 10);

    let matchCat = (catFilter === 'all') || (catFilter === rowCat);
    let matchStat = true;
    if (statFilter === '200') matchStat = (rowCode >= 200 && rowCode < 300);
    else if (statFilter === 'error') matchStat = (rowCode >= 400);

    if (matchCat && matchStat) {
        row.style.display = '';
    } else {
        row.style.display = 'none';
    }
}

// =========================================================================
//  API 金鑰節點授權 (Master ACL) 與機密等級分流矩陣 (Security Matrix) 整合管理
// =========================================================================
let currentEditingPolicyKeyId = null;

function openKeyUnifiedSettingsModal(keyId, keyName) {
    currentEditingPolicyKeyId = keyId;
    document.getElementById('policyKeyId').value = keyId;
    document.getElementById('policyKeyNameDisplay').textContent = keyName;

    const key = currentKeys.find(k =>k.id === keyId);
    if (!key) return;

    // 1. 初始化 Master ACL 區塊
    const scopeAll = document.getElementById('unifiedNodeScopeAll');
    const scopeCustom = document.getElementById('unifiedNodeScopeCustom');
    const customList = document.getElementById('unifiedCustomNodesList');

    let isMasterAll = true;
    let masterAllowedIds = [];

    if (key.allowed_node_ids && key.allowed_node_ids !== '*') {
        try {
            masterAllowedIds = JSON.parse(key.allowed_node_ids);
            if (Array.isArray(masterAllowedIds)) {
                isMasterAll = false;
            }
        } catch(e) {
            masterAllowedIds = [key.allowed_node_ids];
            isMasterAll = false;
        }
    }

    if (isMasterAll) {
        if (scopeAll) scopeAll.checked = true;
        if (customList) customList.classList.add('hidden');
    } else {
        if (scopeCustom) scopeCustom.checked = true;
        if (customList) customList.classList.remove('hidden');
    }

    // 渲染 Master ACL 核取方塊
    renderUnifiedMasterNodeCheckboxes(masterAllowedIds);

    // 2. 初始化機密矩陣區塊
    let policyObj = null;
    if (key.security_policy) {
        try {
            policyObj = typeof key.security_policy === 'string' ? JSON.parse(key.security_policy) : key.security_policy;
        } catch(e) {}
    }

    renderSecurityMatrixRows(policyObj);
    syncMatrixWithMasterAcl();

    const modalBody = document.querySelector('#keySecurityPolicyModal .modal-body');
    if (modalBody) modalBody.scrollTop = 0;

    document.getElementById('keySecurityPolicyModal').classList.add('show');
}

// 相容舊呼叫
function openKeySecurityPolicyModal(keyId, keyName) {
    openKeyUnifiedSettingsModal(keyId, keyName);
}
function openEditKeyNodesModal(keyId, keyName, allowedNodeIds) {
    openKeyUnifiedSettingsModal(keyId, keyName);
}

function renderUnifiedMasterNodeCheckboxes(selectedIds) {
    const container = document.getElementById('unifiedCustomNodesList');
    if (!container) return;

    const allNodes = [{ id: 'local', name: 'Local Master (母機)', gpu: '' }];
    currentClusterNodes.forEach(n =>{
        if (n.id !== 'local') allNodes.push({ id: n.id, name: n.name, gpu: n.gpu_name ? `(${n.gpu_name})` : '' });
    });

    container.innerHTML = allNodes.map(node =>{
        const checked = selectedIds.includes(node.id) ? 'checked' : '';
        return `
            <label style="font-size:0.85rem; cursor:pointer; display:inline-flex; align-items:center; gap:6px; margin-right:16px; margin-bottom:6px;">
                <input type="checkbox" name="unified_master_node" value="${escapeHtml(node.id)}" ${checked} onchange="onUnifiedMasterNodeCheckChange()">
                <span><b>${escapeHtml(node.name)}</b> <span style="font-size:0.75rem; color:var(--text-muted);">${escapeHtml(node.gpu)}</span></span>
            </label>
        `;
    }).join('');
}

function onUnifiedNodeScopeChange() {
    const scopeCustom = document.getElementById('unifiedNodeScopeCustom');
    const customList = document.getElementById('unifiedCustomNodesList');
    if (scopeCustom && scopeCustom.checked) {
        customList.classList.remove('hidden');
    } else {
        customList.classList.add('hidden');
    }
    syncMatrixWithMasterAcl();
}

function onUnifiedMasterNodeCheckChange() {
    syncMatrixWithMasterAcl();
}

function getMasterAuthorizedNodeIds() {
    const scopeAll = document.getElementById('unifiedNodeScopeAll');
    if (scopeAll && scopeAll.checked) {
        return '*';
    }
    const checked = document.querySelectorAll('input[name="unified_master_node"]:checked');
    return Array.from(checked).map(c =>c.value);
}

function syncMatrixWithMasterAcl() {
    const authorized = getMasterAuthorizedNodeIds();
    const isAll = (authorized === '*');

    for (let lvl = 1; lvl <= 5; lvl++) {
        const allCheck = document.querySelector(`input[name="matrix_allow_all_${lvl}"]`);
        const allowChecks = document.querySelectorAll(`input[name="matrix_allow_node_${lvl}"]`);
        const prefChecks = document.querySelectorAll(`input[name="matrix_pref_node_${lvl}"]`);

        allowChecks.forEach(cb =>{
            const nodeId = cb.value;
            const chip = cb.closest('.matrix-node-chip');
            const labelSpan = chip ? chip.querySelector('.node-label-text') : null;
            const originalName = chip ? (chip.dataset.nodeName || cb.value) : cb.value;

            const isAuth = isAll || (Array.isArray(authorized) && authorized.includes(nodeId));

            if (!isAuth) {
                cb.disabled = true;
                cb.checked = false;
                if (chip) chip.classList.add('disabled');
                if (labelSpan) labelSpan.innerHTML = `${escapeHtml(originalName)} <span style="font-size:0.7rem; color:var(--accent-red);">(未授權)</span>`;
            } else {
                if (chip) chip.classList.remove('disabled');
                if (labelSpan) labelSpan.innerHTML = escapeHtml(originalName);
                if (allCheck && allCheck.checked) {
                    cb.checked = true;
                    cb.disabled = true;
                } else {
                    cb.disabled = false;
                }
            }
        });

        prefChecks.forEach(cb =>{
            const nodeId = cb.value;
            const chip = cb.closest('.matrix-node-chip');
            const labelSpan = chip ? chip.querySelector('.node-label-text') : null;
            const originalName = chip ? (chip.dataset.nodeName || cb.value) : cb.value;

            const isAuth = isAll || (Array.isArray(authorized) && authorized.includes(nodeId));

            if (!isAuth) {
                cb.disabled = true;
                cb.checked = false;
                if (chip) chip.classList.add('disabled');
                if (labelSpan) labelSpan.innerHTML = `${escapeHtml(originalName)} <span style="font-size:0.7rem; color:var(--accent-red);">(未授權)</span>`;
            } else {
                cb.disabled = false;
                if (chip) chip.classList.remove('disabled');
                if (labelSpan) labelSpan.innerHTML = escapeHtml(originalName);
            }
        });
    }
}

function renderSecurityMatrixRows(policyObj) {
    const tbody = document.getElementById('securityMatrixTableBody');
    if (!tbody) return;

    const defaultLevel = policyObj?.default_level || 5;
    const defaultSelect = document.getElementById('policyDefaultLevelSelect');
    if (defaultSelect) defaultSelect.value = String(defaultLevel);

    const matrix = policyObj?.matrix || {};

    const allAvailableNodes = [{ id: 'local', name: 'Local Master (母機)' }];
    currentClusterNodes.forEach(n =>{
        if (n.id !== 'local') allAvailableNodes.push({ id: n.id, name: n.name });
    });

    const levelDescriptions = {
        1: { label: '等級 1 (最高機密)', cls: 'matrix-level-1', desc: '極機密資料，限核心安全機台' },
        2: { label: '等級 2 (高度機密)', cls: 'matrix-level-2', desc: '重要商務，限私有機台' },
        3: { label: '等級 3 (中度機密)', cls: 'matrix-level-3', desc: '允許內網客體，可設偏好優先' },
        4: { label: '等級 4 (低度機密)', cls: 'matrix-level-4', desc: '一般商務，多節點智慧分流' },
        5: { label: '等級 5 (一般公開)', cls: 'matrix-level-5', desc: '公開數據，全叢集自由負載平衡' }
    };

    let rowsHtml = '';
    for (let lvl = 1; lvl <= 5; lvl++) {
        const rule = matrix[String(lvl)] || {};
        const allowed = rule.allowed_nodes || (lvl === 5 ? ['*'] : ['local']);
        const preferred = rule.preferred_nodes || [];

        const isAllAllowed = allowed.includes('*');

        let allowedHtml = `
            <div class="matrix-node-checkgroup">
                <label class="matrix-node-chip" style="font-weight:600; color:var(--accent-purple);">
                    <input type="checkbox" name="matrix_allow_all_${lvl}" ${isAllAllowed ? 'checked' : ''} onchange="onMatrixAllowAllChange(${lvl})">
                    <span>全部 (*)</span>
                </label>
        `;
        allAvailableNodes.forEach(node =>{
            const isChecked = isAllAllowed || allowed.includes(node.id);
            allowedHtml += `
                <label class="matrix-node-chip" data-node-name="${escapeHtml(node.name)}">
                    <input type="checkbox" name="matrix_allow_node_${lvl}" value="${escapeHtml(node.id)}" ${isChecked ? 'checked' : ''} ${isAllAllowed ? 'disabled' : ''}>
                    <span class="node-label-text">${escapeHtml(node.name)}</span>
                </label>
            `;
        });
        allowedHtml += '</div>';

        let preferredHtml = `<div class="matrix-node-checkgroup">`;
        allAvailableNodes.forEach(node =>{
            const isChecked = preferred.includes(node.id);
            preferredHtml += `
                <label class="matrix-node-chip" data-node-name="${escapeHtml(node.name)}">
                    <input type="checkbox" name="matrix_pref_node_${lvl}" value="${escapeHtml(node.id)}" ${isChecked ? 'checked' : ''}>
                    <span class="node-label-text">${escapeHtml(node.name)}</span>
                </label>
            `;
        });
        preferredHtml += '</div>';

        const info = levelDescriptions[lvl];
        rowsHtml += `
            <tr>
                <td>
                    <span class="matrix-level-badge ${info.cls}">${info.label}</span>
                    <div style="font-size:0.75rem; color:var(--text-muted); margin-top:4px;">${info.desc}</div>
                </td>
                <td>${allowedHtml}</td>
                <td>${preferredHtml}</td>
            </tr>
        `;
    }

    tbody.innerHTML = rowsHtml;
}

function onMatrixAllowAllChange(level) {
    const allCheck = document.querySelector(`input[name="matrix_allow_all_${level}"]`);
    const nodeChecks = document.querySelectorAll(`input[name="matrix_allow_node_${level}"]`);
    if (!allCheck || !nodeChecks) return;

    nodeChecks.forEach(cb =>{
        if (allCheck.checked) {
            cb.checked = true;
            cb.disabled = true;
        } else {
            cb.disabled = false;
        }
    });

    syncMatrixWithMasterAcl();
}

function applyPolicyPreset(preset) {
    let presetMatrix = {};
    if (preset === 'standard') {
        presetMatrix = {
            "default_level": 5,
            "matrix": {
                "1": { "allowed_nodes": ["local"], "preferred_nodes": ["local"] },
                "2": { "allowed_nodes": ["local"], "preferred_nodes": ["local"] },
                "3": { "allowed_nodes": ["*"], "preferred_nodes": ["local"] },
                "4": { "allowed_nodes": ["*"], "preferred_nodes": [] },
                "5": { "allowed_nodes": ["*"], "preferred_nodes": [] }
            }
        };
    } else if (preset === 'strict') {
        presetMatrix = {
            "default_level": 3,
            "matrix": {
                "1": { "allowed_nodes": ["local"], "preferred_nodes": ["local"] },
                "2": { "allowed_nodes": ["local"], "preferred_nodes": ["local"] },
                "3": { "allowed_nodes": ["local"], "preferred_nodes": ["local"] },
                "4": { "allowed_nodes": ["*"], "preferred_nodes": [] },
                "5": { "allowed_nodes": ["*"], "preferred_nodes": [] }
            }
        };
    } else if (preset === 'all_open') {
        presetMatrix = {
            "default_level": 5,
            "matrix": {
                "1": { "allowed_nodes": ["*"], "preferred_nodes": [] },
                "2": { "allowed_nodes": ["*"], "preferred_nodes": [] },
                "3": { "allowed_nodes": ["*"], "preferred_nodes": [] },
                "4": { "allowed_nodes": ["*"], "preferred_nodes": [] },
                "5": { "allowed_nodes": ["*"], "preferred_nodes": [] }
            }
        };
    }

    renderSecurityMatrixRows(presetMatrix);
    syncMatrixWithMasterAcl();
}

async function saveSecurityPolicy() {
    if (!currentEditingPolicyKeyId) return;

    // 1. 取得 Master ACL 邊界
    const authorized = getMasterAuthorizedNodeIds();
    let allowedNodeIdsParam = '*';
    if (Array.isArray(authorized)) {
        if (authorized.length === 0) {
            showToast('基礎節點授權至少需勾選 1 個節點，或選擇「全域自動調度」', 'error');
            return;
        }
        allowedNodeIdsParam = JSON.stringify(authorized);
    }

    // 2. 取得 Matrix 分級規範
    const defaultLevel = parseInt(document.getElementById('policyDefaultLevelSelect').value, 10) || 5;
    const saveBtn = document.getElementById('saveSecurityPolicyBtn');

    const matrix = {};
    for (let lvl = 1; lvl <= 5; lvl++) {
        const allCheck = document.querySelector(`input[name="matrix_allow_all_${lvl}"]`);
        let allowedList = [];
        if (allCheck && allCheck.checked) {
            allowedList = ["*"];
        } else {
            const checkedBoxes = document.querySelectorAll(`input[name="matrix_allow_node_${lvl}"]:checked`);
            allowedList = Array.from(checkedBoxes).map(cb =>cb.value);
            if (allowedList.length === 0) {
                showToast(`等級 ${lvl} 必須至少勾選一個允許節點，或勾選「全部」！`, 'error');
                return;
            }
        }

        const prefBoxes = document.querySelectorAll(`input[name="matrix_pref_node_${lvl}"]:checked`);
        const prefList = Array.from(prefBoxes).map(cb =>cb.value);

        matrix[String(lvl)] = {
            allowed_nodes: allowedList,
            preferred_nodes: prefList
        };
    }

    saveBtn.disabled = true;
    saveBtn.textContent = '儲存中...';

    try {
        const res = await fetch(`/api/admin/keys/${currentEditingPolicyKeyId}/security-policy`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                security_policy: {
                    default_level: defaultLevel,
                    matrix: matrix
                },
                allowed_node_ids: allowedNodeIdsParam
            })
        });

        if (res.ok) {
            document.getElementById('keySecurityPolicyModal').classList.remove('show');
            await fetchKeys();
            showToast(' 金鑰節點權限與機密分流矩陣已成功儲存！', 'success');
        } else {
            const err = await res.json();
            showToast(err.detail || '儲存失敗', 'error');
        }
    } catch(err) {
        showToast('網路請求失敗: ' + err.message, 'error');
    } finally {
        saveBtn.disabled = false;
        saveBtn.textContent = '儲存所有權限與矩陣規範';
    }
}

// ==================== 🧬 向量嵌入模型 (Text Embedding) 線上測試功能 ====================
function updateEmbeddingTestOptions() {
    const keySelect = document.getElementById('embTestApiKeySelect');
    const nodeSelect = document.getElementById('embTestNodeSelect');
    const modelSelect = document.getElementById('embTestModelSelect');
    if (!modelSelect) return;

    // 1. 同步 API Key 下拉選單
    if (keySelect && typeof currentKeys !== 'undefined' && currentKeys.length > 0) {
        const curK = keySelect.value;
        keySelect.innerHTML = currentKeys.map(k => `<option value="${escapeHtml(k.key)}">${escapeHtml(k.name)} (${k.key.slice(0, 10)}...)</option>`).join('');
        if (curK) keySelect.value = curK;
    }

    // 2. 同步可用節點
    if (nodeSelect && typeof currentClusterNodes !== 'undefined') {
        const curN = nodeSelect.value;
        let nodeOpts = '<option value="auto">⚡ 自動智慧調度 (含向量能力優先)</option>';
        currentClusterNodes.forEach(n => {
            if (n.status === 'online') {
                const label = n.is_local ? '👑 本機' : `🤖 ${n.name}`;
                nodeOpts += `<option value="${escapeHtml(n.id)}">${escapeHtml(label)}</option>`;
            }
        });
        nodeSelect.innerHTML = nodeOpts;
        if (curN) nodeSelect.value = curN;
    }

    // 3. 搜尋叢集中所有包含向量能力的模型
    let embModels = new Set();
    if (typeof currentClusterNodes !== 'undefined') {
        currentClusterNodes.forEach(n => {
            if (n.discovered_models) {
                const models = Array.isArray(n.discovered_models) ? n.discovered_models : [];
                models.forEach(m => {
                    const ml = String(m).toLowerCase();
                    if (ml.includes('embed') || ml.includes('bge') || ml.includes('nomic') || ml.includes('minilm') || ml.includes('gte') || ml.includes('e5')) {
                        embModels.add(m);
                    }
                });
            }
        });
    }
    if (embModels.size === 0) {
        embModels.add('nomic-embed-text-v2-moe:latest');
        embModels.add('nomic-embed-text:latest');
        embModels.add('bge-m3:latest');
    }
    const curM = modelSelect.value;
    modelSelect.innerHTML = Array.from(embModels).map(m => `<option value="${escapeHtml(m)}">🧬 ${escapeHtml(m)}</option>`).join('');
    if (curM && embModels.has(curM)) {
        modelSelect.value = curM;
    }
}

async function runEmbeddingTest() {
    const keySelect = document.getElementById('embTestApiKeySelect');
    const nodeSelect = document.getElementById('embTestNodeSelect');
    const modelSelect = document.getElementById('embTestModelSelect');
    const epSelect = document.getElementById('embTestEndpointSelect');
    const inputArea = document.getElementById('embTestInput');
    const sendBtn = document.getElementById('embTestSendBtn');
    const resBox = document.getElementById('embTestResultBox');
    const sumEl = document.getElementById('embTestSummary');
    const prevEl = document.getElementById('embTestPreview');

    const apiKey = keySelect ? keySelect.value : '';
    const targetNode = nodeSelect ? nodeSelect.value : 'auto';
    const model = modelSelect ? modelSelect.value : 'nomic-embed-text-v2-moe:latest';
    const ep = epSelect ? epSelect.value : '/v1/embeddings';
    const text = inputArea ? inputArea.value.trim() : '';

    if (!apiKey) {
        showToast('請先選擇一個有效的 API Key', 'error');
        return;
    }
    if (!text) {
        showToast('請輸入要轉換為向量的文本', 'warning');
        return;
    }

    sendBtn.disabled = true;
    sendBtn.textContent = '⏳ 向量計算中...';
    resBox.style.display = 'block';
    sumEl.innerHTML = '<span style="color:#93c5fd;">⚡ 正在請求算力節點生成高維語意向量...</span>';
    prevEl.textContent = '計算中...';

    const t0 = performance.now();
    try {
        const headers = {
            'Content-Type': 'application/json',
            'Authorization': `Bearer ${apiKey}`
        };
        if (targetNode && targetNode !== 'auto') {
            headers['X-Target-Node-Id'] = targetNode;
        }

        let bodyPayload = {};
        if (ep === '/v1/embeddings') {
            bodyPayload = { model: model, input: text };
        } else if (ep === '/api/embed') {
            bodyPayload = { model: model, input: [text] };
        } else {
            bodyPayload = { model: model, prompt: text, stream: false };
        }

        const resp = await fetch(ep, {
            method: 'POST',
            headers: headers,
            body: JSON.stringify(bodyPayload)
        });

        const elapsed = Math.round(performance.now() - t0);
        const dispatchedNode = decodeURIComponent(resp.headers.get('x-dispatched-node') || 'Local/Auto');

        if (!resp.ok) {
            const errTxt = await resp.text();
            sumEl.innerHTML = `<span style="color:#ef4444;">❌ 請求失敗 (HTTP ${resp.status}) - ${escapeHtml(dispatchedNode)}</span>`;
            prevEl.textContent = errTxt;
            showToast(`向量生成失敗 (HTTP ${resp.status})`, 'error');
            return;
        }

        const data = await resp.json();
        let vector = [];
        if (data.data && data.data[0] && Array.isArray(data.data[0].embedding)) {
            vector = data.data[0].embedding;
        } else if (Array.isArray(data.embedding)) {
            vector = data.embedding;
        } else if (Array.isArray(data.embeddings) && Array.isArray(data.embeddings[0])) {
            vector = data.embeddings[0];
        }

        const dim = vector.length;
        const preview5 = vector.slice(0, 8).map(v => Number(v).toFixed(6)).join(', ');
        sumEl.innerHTML = `
            <span style="color:#10b981;">🟢 向量計算成功！</span>
            <span style="color:#c4b5fd; margin-left:10px;">• 派工節點: <b>${escapeHtml(dispatchedNode)}</b></span>
            <span style="color:#93c5fd; margin-left:10px;">• 耗時: <b>${elapsed} ms</b></span>
            <span style="color:#f472b6; margin-left:10px;">• 向量維度: <b>${dim} 維</b></span>
        `;
        prevEl.innerHTML = `<b>前 8 個浮點特徵值預覽:</b>\n[${preview5}, ...]\n\n<b>完整回應 JSON:</b>\n` + escapeHtml(JSON.stringify(data, null, 2).slice(0, 2000)) + (JSON.stringify(data).length > 2000 ? '\n... (其餘省略)' : '');
        showToast(`🎉 向量生成成功！維度: ${dim} 維 (${elapsed}ms)`, 'success');
    } catch (err) {
        sumEl.innerHTML = `<span style="color:#ef4444;">❌ 網路或系統異常: ${escapeHtml(err.message)}</span>`;
        prevEl.textContent = err.stack || err.message;
        showToast('請求異常: ' + err.message, 'error');
    } finally {
        sendBtn.disabled = false;
        sendBtn.textContent = '🚀 產生向量';
    }
}

document.addEventListener('DOMContentLoaded', () => {
    const embBtn = document.getElementById('embTestSendBtn');
    if (embBtn) {
        embBtn.addEventListener('click', runEmbeddingTest);
    }
    setTimeout(updateEmbeddingTestOptions, 1500);
    setInterval(updateEmbeddingTestOptions, 20000);
});
