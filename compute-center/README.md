# 運算中心（compute-center）

原 APIOFF「AI 算力管理中心」，現在是AI 工具間的子系統，和 `meeting-system` 同層。它是公司 LLM／語音辨識請求的統一入口（Gateway）：各系統用 API Key 呼叫，它依優先權、機密分級、模型能力把請求派給叢集裡的算力節點（Worker）；管理者用網頁介面管理節點、金鑰與任務佇列。

## 兩種流量，兩種認證

| 流量 | 路徑 | 誰在用 | 認證 |
| --- | --- | --- | --- |
| 管理介面 | `/`、`/static/*`、`/api/admin/*`、SSE 即時日誌 | 管理者的瀏覽器 | 中央 IAM 登入，且角色必須是 `compute:admin` |
| 資料面（Gateway） | `/v1/*`、`/v2/*`、`/api/*`（Ollama 相容） | meeting-system、pii-system、其他程式 | `Authorization: Bearer <API Key>`（不變） |
| 機器對機器 | `/v2/tasks/summary`、`/api/admin/cluster/nodes/auto-register` | central-iam、算力客體 | 專用憑證（見下） |

API Key 是「機器的憑證」，不是使用者帳號，所以仍由運算中心自己管（管理介面的「API 金鑰」分頁）；**人的身分一律交給 central-iam**，運算中心沒有密碼登入、沒有註冊、沒有本地管理者清單。管理介面建立金鑰時，「保存請求與回答內容」預設關閉：關閉後只留下模型、狀態、耗時與 token 統計，SQLite、超長內容檔案與即時日誌都不會收到內容；對使用者承諾內容隱私的系統（例如工具間助理）必須維持關閉。

## 登入契約

| 路徑 | 說明 |
| --- | --- |
| `GET /health` | 不需登入，只回 `{"status":"ok"}`，不夾帶任何運算數據（Docker healthcheck 用） |
| `GET /login` | 產生 `state` 與 PKCE `verifier`，存進 5 分鐘有效的簽章 cookie，導去 central-iam `/authorize` |
| `GET /auth/callback` | 驗 `state` → 容器內部網址向 central-iam 換 token → 查 `/userinfo` → 要有 `compute:admin` → 發出自己的 session cookie |
| `GET /logout` | 清掉自己的 cookie，導去 central-iam `/logout`，再回 `/logged-out` |
| `GET /portal` | 「返回AI 工具間」 |
| 其他所有路徑 | 管理介面要有效 session：頁面導去 `/login`、API 回 401；有 session 但不是 `compute:admin` 回 403 |

- 瀏覽器導向用的 IAM 網址與 `redirect_uri` 都由請求的 `Host` 標頭動態組出（IAM 的 port 取自 `PLATFORM_IAM_PUBLIC_PORT`），不寫死主機。Nginx 保留原始 Host 並送 `X-Forwarded-Proto`，uvicorn 以 `--proxy-headers` 信任它。
- 之後每個請求**只在本機驗** HMAC-SHA256 簽章的 cookie，不再問 central-iam；central-iam 當機時，已登入的人不受影響，只有新登入會看到明確的錯誤頁。
- **cookie 名稱：`compute_center_session`、`compute_center_oauth_state`**。各系統共用同一個主機名稱、只差 port，瀏覽器 cookie 不分 port，所以名稱必須獨一無二；central-iam 的登出會一併清掉它們（`central-iam/routes/oauth.py`）。
- 每次登入都用這次回來的 roles 覆寫，本地不存角色。
- **收回權限不會立刻踢人**：已簽出的 cookie 要等過期。`SESSION_HOURS` 預設 4。
- 額外防護：用 cookie 驗身分的寫入類請求會比對 `Origin` 與 `Host`（同主機不同 port 的其他系統頁面不能代為操作）；CORS 不允許帶 cookie 的跨來源請求；管理頁面 `Cache-Control: no-store`，登出後按「上一頁」還原不出畫面。

## 程式結構

```text
compute-center/
├── app/
│   ├── main.py                 Gateway 路由與管理 API（沿用原 APIOFF）
│   ├── config.py               環境變數
│   ├── session_auth.py         session 簽章／驗證、require_admin、受保護的靜態檔、權限不足頁
│   ├── auth_routes.py          /login、/auth/callback、/logout、/portal
│   ├── routes_health.py        /health
│   ├── routes_queue_summary.py /v2/tasks/summary（queue:read）
│   ├── cluster_manager.py      節點管理、心跳、負載平衡
│   ├── priority_scheduler.py   雙軌優先權排程
│   ├── database.py             SQLite（API Key、用量紀錄、節點）
│   ├── whisper_service.py      母機本機語音推論（預設不啟用）
│   ├── log_broadcaster.py      即時日誌 SSE
│   └── static/                 管理介面前端
├── worker/                     算力客體（部署在 GPU 機器上，與母機分開；見 worker/README.md）
├── docs/API_USAGE_GUIDE.md     給呼叫端的 API 說明
├── tests/                      登入契約與權限邊界測試
├── Dockerfile  requirements.txt  requirements-local-inference.txt  .env.example
```

`app/main.py` 仍有約 1,900 行（原 APIOFF 的所有路由）。新程式都已拆成獨立模組；把 `main.py` 依「管理 API／Gateway 轉發／叢集」拆成多個 router 是下一步，這次刻意不動，避免在不能實跑的情況下大範圍重排原有邏輯。

## 環境變數

在 Compose 部署時全部由**根目錄 `.env`** 注入，運算中心沒有自己的 `.env`（`.env.example` 是給在這個資料夾直接 `uvicorn` 本機跑時參考）。

| 變數 | 說明 |
| --- | --- |
| `COMPUTE_CENTER_IAM_CLIENT_SECRET`（根） | 在 central-iam 註冊用的密鑰；compose 同時交給 central-iam 與運算中心（運算中心內部叫 `COMPUTE_CENTER_CLIENT_SECRET`），只存一份 |
| `COMPUTE_CENTER_GATEWAY_SECRET`（根） | 簽 session cookie 用，至少 32 字元，**另一組獨立密鑰**；留空＝每次啟動隨機產生（重啟需重新登入） |
| `COMPUTE_CENTER_SESSION_HOURS`（根） | 登入有效時數，預設 4 |
| `PLATFORM_COMPUTE_CENTER_PUBLIC_PORT`（根） | 對外 port：無 Nginx 為 `8090`，有 Nginx 為 `8451` |
| `GATEWAY_QUEUE_READ_API_KEY`（根） | `queue:read` 服務金鑰：central-iam 讀 `/v2/tasks/summary` 用，只能看排隊／執行中的數字 |
| `CLUSTER_REGISTER_TOKEN`（根，選填） | 客體自動報到的共用憑證；設定後客體必須在 `X-Register-Token` 帶同一個值 |
| `COMPUTE_CENTER_ENABLE_LOCAL_INFERENCE`（根） | 母機自己是否也跑推論，預設 `false`（純調度） |
| `COMPUTE_CENTER_MEM_LIMIT` / `COMPUTE_CENTER_CPUS`（根） | 容器資源上限，預設 2g／2.0 |
| `IAM_INTERNAL_URL`、`PLATFORM_IAM_PUBLIC_PORT`、`SECURE_COOKIE` | 與其他子系統相同，compose 自動帶入 |

真實密鑰只存在 `.env`（已被 Git 排除）；範本只放變數名稱與假值。

## 本機執行與測試

在 `compute-center/` 資料夾（需要 Python 3.11、`pip install -r requirements.txt`；**不要放 `.env`**，測試會自己備妥環境變數）：

```bash
python -m unittest discover -s tests -t .
```

`tests/test_auth.py` 涵蓋登入契約、權限邊界、`/v2/tasks/summary` 與客體報到憑證，連 central-iam 的兩次呼叫用假的取代；`test_gateway.py`、`test_cluster_architecture.py` 是原 APIOFF 的閘道與叢集測試（登入改成簽 session cookie）。平台側的整合測試在 `enterprise-ai-platform/tests/run_tests.py` 的 `test_compute_center_client`。

## 部署到公司 VM

> 運算中心原本是獨立部署的（`network_mode: host`、密碼登入）。下面是「新增這個子系統」的步驟；要把**正在運作的 Gateway 搬過來**，另看〈切換既有 Gateway〉。

1. 程式進 `main`（只做 fast-forward）。
2. 根目錄 `.env` 補上（變數說明見 `.env.example`）：`COMPUTE_CENTER_IAM_CLIENT_SECRET`、`COMPUTE_CENTER_GATEWAY_SECRET`（兩個都是長隨機值且彼此不同）、`GATEWAY_QUEUE_READ_API_KEY`、`PLATFORM_COMPUTE_CENTER_PUBLIC_PORT=8451`。
3. 部署：
   ```bash
   git pull
   sudo docker compose up -d --build
   ```
4. 註冊 OAuth client（secret 從環境變數讀，不會留在 shell history）：
   ```bash
   sudo docker compose exec central-iam python admin_cli.py register-compute-center
   ```
5. 到中央平台「帳號管理 → 指派權限」，**只對需要的管理者**授權「運算中心」的 `compute:admin`。帳號存在不代表自動有權限。
6. Nginx：已有舊站台的 VM 只啟用 `deploy/nginx/compute-center.conf`（8451），防火牆放行 8451。
7. **不要**在 VM 上跑 `bootstrap-demo`，也不要把本機的測試資料庫帶上去。

### 切換既有 Gateway（把正在運作的 APIOFF 搬進來）

這會改變所有呼叫端的連線位置，請排在低峰時段並先在測試環境演練：

1. 停掉舊 Gateway 前，備份舊的 `data/apikeys.db` 與 `data/payloads/`，複製到 VM 的 `compute-center/data/`（**API Key 與節點清單都在裡面**，不複製的話所有現有金鑰會失效）。
2. 啟動新運算中心，確認管理介面能登入、金鑰與節點都在。
3. 算力客體：設定新的 `MASTER_URL`（`http://<公司主機>:8451`；客體的啟動腳本不再內建任何預設母機位址），有設 `CLUSTER_REGISTER_TOKEN` 時客體也要設同一個值，重新報到。
4. 呼叫端改指向新位置：容器內的系統用 `http://compute-center:8090`，外部程式用 `http://<公司主機>:8451`。目前各系統的 Gateway 位址來自根目錄 `OLLAMA_DOCKER_URL`（compose 帶給 meeting-system 的 `OLLAMA_HOST`、pii-system 與 rag-system 的 `OLLAMA_URL`），以及各系統自己的 `OLLAMA_API_KEY`／`ollama_api_mode`（meeting-system 另可在 `config.yaml` 或「系統設定」頁覆寫）。**哪些系統現在真的走 Gateway 要依 VM 現行設定確認後再逐一改**；rag-system 的向量（embedding）路徑：客體 Worker 現在會轉發 `/api/embeddings`、`/api/embed`、`/v1/embeddings` 給本機 Ollama（要**重新部署有 `nomic-embed-text` 的客體**才有這幾條路由），母機依請求裡的 `model` 挑有這個模型的節點；RAG 要用 `RAG_OLLAMA_URL=http://compute-center:8090` 指過來（`rag-system/.env` 的 `OLLAMA_API_KEY` 要是這個 Gateway 發的金鑰、且允許該節點），不要連 `OLLAMA_DOCKER_URL` 一起改。運算中心自己的本機 Ollama 設定是獨立的 `COMPUTE_CENTER_OLLAMA_URL`，不受 `OLLAMA_DOCKER_URL` 影響。
5. 確認 central-iam 的 `/admin/queue` 出現「Gateway 即時佇列」數字（代表 `/v2/tasks/summary` 與金鑰接通）。
6. 舊 Gateway 保留幾天再停，便於回退。

### 本機推論（母機自己也跑語音）

預設母機只做調度：映像不含 torch，`ENABLE_LOCAL_INFERENCE=false`，本機節點停用，推論都在客體。想讓**這台 VM 的 Ollama** 也當一個節點，最簡單的做法是在 VM 主機上跑一個 `worker/`（指向本機 Ollama）註冊進來，和其他算力機一視同仁。

若真的要讓母機容器自己跑 Whisper／Breeze：需要 VM 有 NVIDIA Driver 與 NVIDIA Container Toolkit，並（1）以 `docker compose build --build-arg INSTALL_LOCAL_INFERENCE=true compute-center` 建置、（2）根目錄 `.env` 設 `COMPUTE_CENTER_ENABLE_LOCAL_INFERENCE=true`、（3）打開 `compose.yaml` 中 compute-center 區塊裡被註解的 GPU 與模型快取區塊、（4）調高 `COMPUTE_CENTER_MEM_LIMIT`。沒有 GPU 工具組的主機打開 GPU 區塊會讓整個 `docker compose up` 失敗，所以預設不開。排程器目前假設「本機節點一定能跑語音」，因此不建議只開 LLM 而不裝推論套件。

## 與原 APIOFF 的差異

- 管理介面：密碼登入（`ADMIN_PASSWORD`、`/api/admin/login`、JWT cookie `admin_session`）→ 中央 IAM + `compute:admin`；`login.html` 移除。
- 新增 `/health`、`/v2/tasks/summary`、`/portal`、`/logout`、`/logged-out`。
- 靜態檔也要 session。CORS 不再允許帶 cookie 的跨來源請求。
- 客體自動報到可選用共用憑證（`CLUSTER_REGISTER_TOKEN`）。
- 映像預設不含 torch 等推論套件（原本一律安裝）；`Dockerfile` 不再內建任何內網位址。
- worker 的啟動腳本、Dockerfile、compose 不再內建母機的內網 IP（`MASTER_URL` 預設空白，必須明確設定）。
- 管理介面的 API 範例網址改為使用者目前連進來的網址。
- 其餘 Gateway 行為（排程、節點調度、轉發、用量紀錄）原封不動。

## 已知風險與待決定（未處理，需要有人決定）

1. **既有金鑰預設仍會把完整提示詞與回應存在 SQLite／`data/payloads/`，且無保留期限。** 管理者可在「日誌」分頁讀到全文，磁碟也會一路長大（VM 資料磁碟曾用到 97%）。新金鑰可關閉內容保存，但既有內容不會自動刪除；仍建議逐一決定哪些系統需要內容日誌、保留幾天、誰能看全文。
2. **API Key 以明文存在資料庫**，管理介面的金鑰列表會顯示完整金鑰；所有 `compute:admin` 都看得到全部金鑰。
3. **客體預設金鑰 `sk-worker-default-secret`** 寫在客體程式、啟動腳本與管理介面的提示裡，母機用它呼叫客體。沒改的客體等於沒有認證。
4. **客體報到沒設 `CLUSTER_REGISTER_TOKEN` 時完全不驗證**：任何人可以登記一個節點，之後被派發的請求內容會送到那個節點。建議上線時就設定。
5. `/v2/tasks`（任務清單，含金鑰名稱、模型）任何有效 API Key 都能讀，不只管理者。
6. 管理介面載入 Google Fonts；公司內網若不能連外，字型會退回預設，不影響功能。

## 交付前自我檢查

- [ ] 沒有 `compute:admin` 的帳號登入：看到「權限不足」，進不了；`/portal` 上沒有運算中心卡片
- [ ] 沒登入直接打任何 `/api/admin/*`、SSE、`/static/*`：401 或導去登入，不會洩漏數據
- [ ] 有 `compute:admin` 的帳號：能登入、看到資料；登出後按「上一頁」看不到資料
- [ ] 關掉 central-iam 容器：已登入的人仍可繼續使用；新登入顯示「目前無法連線到中央帳號系統」
- [ ] `/health` 不含任何運算數據
- [ ] 現有呼叫端用 API Key 打 `/v2/chat/completions`、`/v2/audio/transcriptions` 仍正常
- [ ] 沒有把 `.env`、密鑰、內網位址、示範帳號寫進 Git
- [ ] 容器有 `healthcheck`、`restart: unless-stopped`、`mem_limit`／`cpus`
