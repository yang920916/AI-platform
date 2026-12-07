/* ==========================================================================
   山音資安系統 Shan Yin Cyber Theme - PII De-identification UI JavaScript
   ========================================================================== */

let currentUser = null;
let authToken = null;
let currentFileData = null;
let selectedFile = null;

// 初始化頁面
document.addEventListener("DOMContentLoaded", () => {
    if (window.location.protocol === "file:") {
        document.getElementById("file-mode-warning")?.classList.remove("hidden");
        showView("login-view");
        return;
    }
    initApp();
});

// 先確認系統是否在維護模式，再決定要走登入流程還是直接顯示維護畫面
// ——維護模式開啟時，只有 admin 能照常使用工作區，一般「已登入」使用者
// 會看到「系統維護中」，不會誤以為是功能本身壞掉。
//
// 但「尚未登入」（含剛登出、cookie 已被清除）的訪客一律先看到登入畫面，
// 不受維護模式影響——比照會議系統把 /login、/logout 排除在維護閘門外
// 的做法：登入頁本身不觸及任何受保護功能，沒有理由連登入按鈕都擋掉。
// 之前這裡沒有分尚未登入／已登入兩種情況，導致維護模式開啟時登出會直接
// 卡在維護畫面、連登入入口都看不到。
async function initApp() {
    const maintenanceMode = await checkMaintenanceMode();
    if (!maintenanceMode) {
        fetchCurrentUser();
        return;
    }
    const user = await tryFetchCurrentUserQuiet();
    if (!user) {
        showView("login-view");
        return;
    }
    if (user.role === "admin") {
        currentUser = user;
        updateUserUI();
        switchTab("user");
        startSessionWatch();
        return;
    }
    showView("maintenance-view");
}

// 定期問一次 /api/auth/session-check：這個裝置在去識別化系統的本地登入，
// 是不是還跟中央 IAM 那邊「目前唯一有效的登入」對得起來（見 main.py 的
// session_check()）。對不起來代表帳號在別的裝置重新登入過，後端那邊已經
// 順手把本地 session 收回了，這裡只需要把畫面切回登入畫面並顯示原因。
let sessionWatchTimer = null;

function startSessionWatch() {
    if (sessionWatchTimer) return;
    sessionWatchTimer = setInterval(checkSessionKicked, 20000);
}

function stopSessionWatch() {
    if (sessionWatchTimer) {
        clearInterval(sessionWatchTimer);
        sessionWatchTimer = null;
    }
}

async function checkSessionKicked() {
    try {
        const resp = await fetch("/api/auth/session-check");
        if (!resp.ok) return;
        const data = await resp.json();
        if (data && data.kicked) {
            stopSessionWatch();
            handleLogout(false);
            document.getElementById("kicked-notice")?.classList.remove("hidden");
        }
    } catch (err) {
        // 暫時性網路問題，下一輪再試，不要誤判成被踢出
    }
}

async function checkMaintenanceMode() {
    try {
        const resp = await fetch("/api/maintenance-status");
        if (!resp.ok) return false;
        const data = await resp.json();
        return !!data.maintenance_mode;
    } catch (err) {
        return false;
    }
}

// 跟 fetchCurrentUser() 不同，這個版本不會在失敗時觸發 handleLogout()
// 的畫面切換副作用——維護模式下要先確認是不是 admin，再決定顯示登入
// 畫面還是維護畫面，不能讓 apiRequest() 搶先切去登入畫面。
async function tryFetchCurrentUserQuiet() {
    try {
        const resp = await fetch("/api/auth/me");
        if (!resp.ok) return null;
        return await resp.json();
    } catch (err) {
        return null;
    }
}

// 視圖切換管理
function showView(viewId) {
    document.querySelectorAll(".view-section").forEach(sec => {
        sec.classList.remove("active");
        sec.classList.add("hidden");
    });

    const target = document.getElementById(viewId);
    if (target) {
        target.classList.remove("hidden");
        target.classList.add("active");
    }

    const navbar = document.getElementById("main-navbar");
    if (viewId === "login-view" || viewId === "maintenance-view") {
        navbar.classList.add("hidden");
    } else {
        navbar.classList.remove("hidden");
    }
}

function switchTab(roleTab) {
    document.querySelectorAll(".nav-tab").forEach(btn => btn.classList.remove("active"));
    
    if (roleTab === "user") {
        document.getElementById("tab-user-btn").classList.add("active");
        showView("user-view");
    } else if (roleTab === "admin") {
        if (currentUser && currentUser.role !== "admin") {
            alert("⚠️ 存取拒絕：管理者主控台僅限 Admin 權限存取。");
            return;
        }
        document.getElementById("tab-admin-btn").classList.add("active");
        showView("admin-view");
        loadAdminData();
    }
}

// API Fetch Helper
async function apiRequest(endpoint, options = {}) {
    options.headers = options.headers || {};
    if (authToken) {
        options.headers["Authorization"] = `Bearer ${authToken}`;
    }

    try {
        const resp = await fetch(endpoint, options);
        if (resp.status === 401) {
            handleLogout(false);
            throw new Error("憑證已過期，請重新登入");
        }

        const contentType = resp.headers.get("content-type");
        let data;
        if (contentType && contentType.includes("application/json")) {
            data = await resp.json();
        } else {
            const text = await resp.text();
            data = { detail: text || "伺服器內部回應錯誤" };
        }

        if (!resp.ok) {
            throw new Error(data.detail || "請求執行失敗");
        }
        return data;
    } catch (err) {
        console.error(`API Error [${endpoint}]:`, err);
        throw err;
    }
}

// ----------------- Auth 登入 / 登出 -----------------

async function handleLogin(event) {
    event.preventDefault();
    window.location.assign("/api/auth/sso/start");
}

async function fetchCurrentUser() {
    try {
        const user = await apiRequest("/api/auth/me");
        currentUser = user;
        updateUserUI();
        switchTab("user");
        startSessionWatch();
    } catch (err) {
        handleLogout(false);
    }
}

function updateUserUI() {
    if (!currentUser) return;
    document.getElementById("user-display-name").innerText = currentUser.display_name;
    document.getElementById("user-role-tag").innerText = currentUser.role.toUpperCase();
    
    if (currentUser.role === "admin") {
        document.getElementById("tab-admin-btn").classList.remove("hidden");
    } else {
        document.getElementById("tab-admin-btn").classList.add("hidden");
    }
}

async function handleLogout(globalLogout = true) {
    stopSessionWatch();
    authToken = null;
    currentUser = null;
    localStorage.removeItem("pii_token");
    document.getElementById("kicked-notice")?.classList.add("hidden");
    if (globalLogout) {
        window.location.assign("/api/auth/sso/logout");
    } else {
        showView("login-view");
    }
}

// ----------------- User Workspace 邏輯 -----------------

function handleFileSelected(event) {
    const file = event.target.files[0];
    if (file) {
        selectedFile = file;
        document.getElementById("selected-filename").innerText = file.name;
        document.getElementById("selected-filesize").innerText = `${(file.size / 1024).toFixed(1)} KB`;
        document.getElementById("selected-file-info").classList.remove("hidden");
        document.getElementById("start-process-btn").disabled = false;
    }
}

// 拖曳上傳支援
const dropzone = document.getElementById("dropzone");
if (dropzone) {
    dropzone.addEventListener("dragover", (e) => { e.preventDefault(); dropzone.style.borderColor = "var(--accent-glow)"; });
    dropzone.addEventListener("dragleave", () => { dropzone.style.borderColor = "var(--border-color)"; });
    dropzone.addEventListener("drop", (e) => {
        e.preventDefault();
        dropzone.style.borderColor = "var(--border-color)";
        if (e.dataTransfer.files.length > 0) {
            document.getElementById("file-input").files = e.dataTransfer.files;
            handleFileSelected({ target: { files: e.dataTransfer.files } });
        }
    });
}

async function startDeidentification() {
    if (!selectedFile) return;

    const btn = document.getElementById("start-process-btn");
    btn.disabled = true;
    btn.innerText = "⏳ 地端 LLM 數據處理中...";

    // 「開始 PII 去識別化」與右側「LLM 假資料微調」原本是兩個功能重複的輸入框
    // （一個在上傳前寫調整指令、一個在上傳後對話微調），現在合併成同一個
    // 對話輸入框：上傳前先在這裡打字，按下處理時一併當作初始調整指令送出；
    // 上傳後則照舊用同一個框做後續微調。
    const chatInput = document.getElementById("chat-input");
    const customInstruction = chatInput?.value.trim() || "";

    const formData = new FormData();
    formData.append("file", selectedFile);
    if (customInstruction) {
        formData.append("custom_instruction", customInstruction);
        appendChatMessage("user", customInstruction);
        chatInput.value = "";
    }

    try {
        const resp = await fetch("/api/deidentify/process", {
            method: "POST",
            body: formData
        });

        const contentType = resp.headers.get("content-type");
        let data;
        if (contentType && contentType.includes("application/json")) {
            data = await resp.json();
        } else {
            const text = await resp.text();
            data = { detail: text || "檔案去識別化處理失敗 (伺服器錯誤)" };
        }

        if (!resp.ok) throw new Error(data.detail || "處理失敗");

        currentFileData = data;
        renderResults(data);
        document.getElementById("results-container").classList.remove("hidden");

        appendChatMessage("system", `✅ 成功完成 [${data.filename}] 數據去識別化，共處理 ${data.total_rows} 筆紀錄，自動辨識替換 ${data.detected_pii_count} 筆敏感個資。`);
        if (data.tune_message) {
            appendChatMessage("system", data.tune_message);
        }
    } catch (err) {
        alert(`❌ 處理失敗: ${err.message}`);
    } finally {
        btn.disabled = false;
        btn.innerText = "⚡ 開始 PII 去識別化與對應假資料生成";
    }
}

// 儲存格顯示用：null/undefined 顯示空白，其餘一律轉字串，不要把整列
// 塞成一串 JSON 文字——那樣使用者看到的是程式碼格式，不是資料表格。
function formatCellValue(value) {
    if (value === null || value === undefined) return "";
    return String(value);
}

function renderPreviewTable(headEl, bodyEl, rows, tagClass) {
    const columns = rows.length > 0 ? Object.keys(rows[0]) : [];

    headEl.innerHTML = `<tr><th>序號</th>${columns.map(col => `<th>${escapeHtml(col)}</th>`).join("")}</tr>`;

    bodyEl.innerHTML = "";
    rows.forEach((row, idx) => {
        const tr = document.createElement("tr");
        const cells = columns
            .map(col => `<td><span class="${tagClass}">${escapeHtml(formatCellValue(row[col]))}</span></td>`)
            .join("");
        tr.innerHTML = `<td>#${idx + 1}</td>${cells}`;
        bodyEl.appendChild(tr);
    });
}

function renderResults(data) {
    document.getElementById("detected-count-badge").innerText = `偵測 ${data.detected_pii_count} 筆 PII`;

    // 渲染資料預覽表格：原始資料、去識別化資料各自一張表，欄位對應實際
    // 資料欄位（跟匯出的 CSV/Excel 欄位一致），不是把整列塞成一串 JSON 文字。
    const rawRows = data.preview_raw || [];
    const mockRows = data.preview_mock || [];

    renderPreviewTable(
        document.getElementById("raw-table-head"),
        document.getElementById("raw-table-body"),
        rawRows,
        "pii-tag-orig"
    );
    renderPreviewTable(
        document.getElementById("mock-table-head"),
        document.getElementById("mock-table-body"),
        mockRows,
        "pii-tag-mock"
    );

    // 渲染 Mapping 字典表格
    const mapTbody = document.getElementById("mapping-table-body");
    mapTbody.innerHTML = "";

    const mapDict = data.mapping_dict || {};
    Object.entries(mapDict).forEach(([orig, mock]) => {
        const tr = document.createElement("tr");
        tr.innerHTML = `
            <td><code class="pii-tag-orig">${escapeHtml(orig)}</code></td>
            <td><code class="pii-tag-mock">${escapeHtml(mock)}</code></td>
            <td><span class="badge badge-info">Format-Preserved</span></td>
        `;
        mapTbody.appendChild(tr);
    });
}

function switchSubTab(type) {
    document.getElementById("sub-tab-data").classList.toggle("active", type === 'data');
    document.getElementById("sub-tab-mapping").classList.toggle("active", type === 'mapping');

    document.getElementById("data-preview-table-container").classList.toggle("hidden", type !== 'data');
    document.getElementById("mapping-table-container").classList.toggle("hidden", type !== 'mapping');
}

// LLM 對話微調假資料

// 中文/日文/韓文輸入法用 Enter 確認選字（組字過程中），不是要送出訊息。
// 光靠 keydown 當下的 event.isComposing／keyCode===229 並不夠可靠：部分
// 瀏覽器（尤其行動裝置的輸入法）在「確認選字」那個 Enter 觸發 keydown 時，
// compositionend 已經先跑完、isComposing 已經變回 false，keydown 判斷會
// 誤以為組字已結束、其實是同一個按鍵動作。改用 compositionstart/
// compositionend 自己維護組字狀態，並在 compositionend 之後留一小段
// 寬限期（下面設 50ms）吃掉緊接在後面的 Enter，避免「選字用的 Enter」
// 被當成「送出用的 Enter」。
let chatInputComposing = false;
let chatInputCompositionEndedAt = 0;

function setupChatInputCompositionGuard() {
    const chatInput = document.getElementById("chat-input");
    if (!chatInput) return;
    chatInput.addEventListener("compositionstart", () => {
        chatInputComposing = true;
    });
    chatInput.addEventListener("compositionend", () => {
        chatInputComposing = false;
        chatInputCompositionEndedAt = Date.now();
    });
}
document.addEventListener("DOMContentLoaded", setupChatInputCompositionGuard);

function handleChatKeyDown(event) {
    if (event.key !== "Enter" || event.shiftKey) return;
    const composing = event.isComposing || event.keyCode === 229 || chatInputComposing;
    const justFinishedComposing = Date.now() - chatInputCompositionEndedAt < 50;
    if (composing || justFinishedComposing) {
        return;
    }
    event.preventDefault();
    sendChatTune();
}

// LLM 微調要等地端模型跑完才有回應，使用者在等待期間看不到任何進度、
// 也可能以為沒送出而重複按 Enter 或連點「送出」，導致同一個指令被
// 併發送去給 LLM 好幾次。這個旗標記錄「目前是否有一個微調請求還在
// 等待 LLM 回應」，在請求進行中擋掉新的送出動作，並在按鈕/輸入框上
// 顯示處理中狀態，讓使用者知道系統正在跑，而不是卡住了。
let chatTuneInProgress = false;

async function sendChatTune() {
    if (chatTuneInProgress) return;

    const input = document.getElementById("chat-input");
    const prompt = input.value.trim();
    if (!prompt) return;

    // 檔案還沒上傳處理過時，這個輸入框是「去識別化前」要套用的指令
    // （見 startDeidentification()），不是真的要跟已經產生好的假資料
    // 對話微調——呼叫 chat-tune API 一定會因為找不到資料而失敗。這裡
    // 直接留著使用者打好的內容、不清空，按下「開始 PII 去識別化」時
    // 就會撈到，不會因為提早按 Enter 就把打好的指令弄丟。這個分支不會
    // 呼叫 LLM，會立刻結束，不需要進入處理中狀態。
    if (!currentFileData) {
        appendChatMessage("system", "📌 已記錄您的指令，按下「開始 PII 去識別化與假資料生成」即會套用。");
        return;
    }

    appendChatMessage("user", prompt);
    input.value = "";

    const sendBtn = document.getElementById("chat-send-btn");
    chatTuneInProgress = true;
    input.disabled = true;
    if (sendBtn) {
        sendBtn.disabled = true;
        sendBtn.innerText = "⏳ 處理中...";
    }
    const waitStartedAt = Date.now();
    const loadingBubble = appendChatMessage("system", "");
    const formatWaitTime = (totalSeconds) => {
        const minutes = String(Math.floor(totalSeconds / 60)).padStart(2, "0");
        const seconds = String(totalSeconds % 60).padStart(2, "0");
        return `${minutes}:${seconds}`;
    };
    const updateWaitingNotice = () => {
        const elapsedSeconds = Math.floor((Date.now() - waitStartedAt) / 1000);
        const elapsedText = formatWaitTime(elapsedSeconds);
        loadingBubble.textContent = `🕒 指令已送出，正在等待 AI 服務處理；若目前有其他工作，系統會自動排隊。已等待 ${elapsedText}`;
        if (sendBtn) sendBtn.innerText = `等待 AI 回應 ${elapsedText}`;
    };
    updateWaitingNotice();
    const waitingTimer = window.setInterval(updateWaitingNotice, 1000);

    try {
        const res = await apiRequest("/api/deidentify/chat-tune", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ prompt })
        });

        loadingBubble.remove();
        appendChatMessage("system", res.message);
        if (currentFileData) {
            currentFileData.preview_mock = res.preview_mock;
            renderResults(currentFileData);
        }
    } catch (err) {
        loadingBubble.remove();
        appendChatMessage("system", `❌ 微調失敗: ${err.message}`);
    } finally {
        window.clearInterval(waitingTimer);
        chatTuneInProgress = false;
        input.disabled = false;
        if (sendBtn) {
            sendBtn.disabled = false;
            sendBtn.innerText = "送出";
        }
        input.focus();
    }
}

function appendChatMessage(sender, text) {
    const history = document.getElementById("chat-history");
    const div = document.createElement("div");
    div.className = `chat-bubble ${sender}`;
    div.innerHTML = text.replace(/\n/g, '<br>');
    history.appendChild(div);
    history.scrollTop = history.scrollHeight;
    return div;
}

// 檔案導出
function exportData(format) {
    window.open(`/api/deidentify/export?export_target=data&format=${format}`, '_blank');
}

function exportMapping(format) {
    window.open(`/api/deidentify/export?export_target=mapping&format=${format}`, '_blank');
}

// ----------------- Admin Management 邏輯 -----------------

async function loadAdminData() {
    try {
        const config = await apiRequest("/api/admin/ollama/config");
        document.getElementById("admin-ollama-url").value = config.ollama_url;
        // 後端已經不會回傳原始金鑰了（只有 api_key_set / api_key_preview），
        // 這個欄位一律保持空白——填了值的話瀏覽器會跳「要不要儲存密碼」，
        // 而且每次載入這頁都會把金鑰塞進 DOM，等於再洩漏一次。用
        // placeholder 顯示遮罩過的提示，讓管理者知道目前有沒有設定、
        // 設定的是不是他以為的那把，留白送出代表「不變更」。
        const apiKeyInput = document.getElementById("admin-api-key");
        apiKeyInput.value = "";
        apiKeyInput.placeholder = config.api_key_set
            ? `已設定（${config.api_key_preview}），留空表示不變更`
            : "尚未設定";
        document.getElementById("admin-system-prompt").value = config.system_prompt;
        
        // 載入模型清單
        loadAdminModels();
        // 載入審計日誌
        loadAuditLogs();
    } catch (err) {
        console.error("載入 Admin 設定失敗:", err);
    }
}

async function loadAdminModels() {
    try {
        const res = await apiRequest("/api/admin/ollama/models");
        const select = document.getElementById("admin-model-select");
        select.innerHTML = "";
        (res.models || ["llama3.1"]).forEach(m => {
            const opt = document.createElement("option");
            opt.value = m;
            opt.innerText = m;
            select.appendChild(opt);
        });
    } catch (err) {
        console.warn("模型列表擷取失敗:", err);
    }
}

async function testAdminOllamaConnection() {
    const url = document.getElementById("admin-ollama-url").value.trim();
    const key = document.getElementById("admin-api-key").value.trim();

    try {
        const res = await apiRequest("/api/admin/ollama/test", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ ollama_url: url, api_key: key })
        });

        if (res.success) {
            alert(`✅ 連線成功！\n訊息: ${res.message}\n模型: ${res.models.join(", ")}`);
        } else {
            alert(`❌ 連線失敗: ${res.message}`);
        }
    } catch (err) {
        alert(`❌ 連線異常: ${err.message}`);
    }
}

async function saveAdminOllamaConfig() {
    const url = document.getElementById("admin-ollama-url").value.trim();
    const key = document.getElementById("admin-api-key").value.trim();
    const model = document.getElementById("admin-model-select").value;
    const prompt = document.getElementById("admin-system-prompt").value;

    // 欄位預設一律空白（見 loadAdminData），空白代表「不變更金鑰」——
    // 不把 api_key 放進 body，後端就不會去動已經存好的值；只有管理者
    // 真的有在欄位裡輸入新金鑰時才送出去覆蓋。
    const payload = {
        ollama_url: url,
        selected_model: model,
        system_prompt: prompt
    };
    if (key) {
        payload.api_key = key;
    }

    try {
        const res = await apiRequest("/api/admin/ollama/config", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload)
        });

        alert("✅ 地端 Ollama 設定已成功儲存！");
        document.getElementById("current-model-badge").innerText = `Model: ${model}`;
        loadAdminData();
    } catch (err) {
        alert(`❌ 儲存失敗: ${err.message}`);
    }
}

async function loadAuditLogs() {
    try {
        const res = await apiRequest("/api/admin/audit-logs");
        renderAuditLogs(res.logs || []);
    } catch (err) {
        console.error("載入審計日誌失敗:", err);
    }
}

function renderAuditLogs(logs) {
    const tbody = document.getElementById("audit-table-body");
    tbody.innerHTML = "";

    logs.forEach(log => {
        const tr = document.createElement("tr");
        tr.innerHTML = `
            <td>${log.timestamp}</td>
            <td><strong>${escapeHtml(log.username)}</strong></td>
            <td><span class="user-role-tag">${log.role}</span></td>
            <td>${escapeHtml(log.action)}</td>
            <td><code>${escapeHtml(log.filename)}</code></td>
            <td>${log.row_count}</td>
            <td>${escapeHtml(log.model_used)}</td>
            <td><small>${escapeHtml(log.details)}</small></td>
        `;
        tbody.appendChild(tr);
    });
}

function filterAuditLogs() {
    const q = document.getElementById("audit-search-input").value;
    apiRequest(`/api/admin/audit-logs?q=${encodeURIComponent(q)}`)
        .then(res => renderAuditLogs(res.logs || []))
        .catch(err => console.error(err));
}

function escapeHtml(str) {
    if (typeof str !== 'string') return str;
    return str.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
