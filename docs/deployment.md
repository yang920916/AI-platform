> 本文件取自實際運作的系統並已匿名化。文中提到的企劃書、交接文件、內部整合說明與公司範本屬內部文件，未收錄在這個作品集 repo 裡。

# enterprise-ai-platform 多系統平台

## 專案在做什麼？

`enterprise-ai-platform` 是公司內部系統的共同根目錄。中央 IAM 與各業務系統彼此平行且獨立，不把任何業務系統放進 IAM 專案。使用者只需在中央平台登入一次，即可依角色與權限進入不同系統；各應用不保存使用者密碼。

目前整合的應用系統包括：

- **AI 會議智慧整理系統**：提供音檔上傳、語音辨識、會議摘要、知識候選審核與管理功能。
- **PII 去識別化系統**：提供個人資料辨識、遮罩、取代與管理功能。
- **CRM**：以獨立專案部署，透過中央 IAM 登入並保留 CRM 既有職務權限。
- **EduTrack 教育訓練時數管理系統**：員工逐筆申報網大／自訓／運動時數並依類別上傳佐證，HR 可逐筆或部分認可、查審核軌跡、匯入 MIS、產出報表及建立公司郵件寄送佇列。
- **需求提報系統**：員工提出內部系統需求、補件並追蹤評估與排程狀態。
- **運算中心**（原 APIOFF）：公司 LLM／語音辨識請求的統一入口（Gateway）與算力叢集管理介面；管理者經中央 IAM 登入，只有被授予 `compute:admin` 的人進得去，各系統仍以 API Key 呼叫。
- **管理部 TODO**（TODO 子系統，原首頁的「施工進度」）：管理部的看板式工作紀錄（維護／開發／研究／需求提報系統四個列表，可再新增），卡片有標籤、日期、待辦清單、成員、描述、附件、留言與活動紀錄；`TODO:user`（全公司）只能看，`TODO:admin`（管理部）可以新增與修改。需求提報系統裡被標成「待排程」或「已列入排程」的需求，會自動在「需求提報系統」列表長出卡片，並整理進需求內容、往來回覆（含時間）與附件；卡片可以核取完成、右鍵快速編輯，留言可以回覆、回應表情、@同事，並有站內通知中心與中央 IAM 頭像。資料在共用 PostgreSQL 的 `todo` schema，資料庫總覽看得到。見 [todo-system/README.md](../todo-system/README.md)。
- **行銷課專案管理平台**：行銷及設計部門的專案時間軸、任務進度、人力／職掌配置與提前完成星星；全部門共用同一份資料，經中央 IAM 登入，角色 `MK_Dashboard:user`（成員）與 `MK_Dashboard:admin`（主管），主管可指定專案負責人。資料在共用 PostgreSQL 的 `mk_dashboard` schema，資料庫總覽看得到。見 [mk-dashboard-system/README.md](../mk-dashboard-system/README.md)。

平台支援一般使用者與管理者角色區分、單一登入、登出與切換帳號、帳號註冊、個人資料與大頭照設定、修改密碼、登出所有裝置及最近登入紀錄。未來新增系統時，可使用獨立的 `client_id`、Redirect URI 與角色設定接入同一套 IAM，不需要把應用程式放進 IAM 資料夾，也不需要在各系統重複建立帳密機制。

## 系統架構

```text
使用者瀏覽器
     │
     ▼
中央 IAM（FastAPI，Port 8000）
     │
     ├── 帳號驗證、Session、OAuth 2.0／PKCE
     ├── 使用者、角色與應用系統授權
     └── 中央系統入口與個人設定
             │ OAuth 2.0 / PKCE
             ├── AI 會議智慧整理（8001）
             ├── PII 去識別化（8002）
             ├── EduTrack（8003）
             ├── 需求提報系統（8004）
             ├── 運算中心（8090，Gateway 管理介面）
             ├── 行銷課專案管理平台（8008）
             ├── 管理部 TODO（8009）
             └── CRM（獨立 Compose，5173）
```

專案目錄：

```text
enterprise-ai-platform/
├── central-iam/       中央帳號驗證、授權、入口網站與個人設定
├── meeting-system/    AI 會議智慧整理及 IAM Gateway
├── pii-system/  去識別化系統及 IAM 串接
├── edutrack-system/   教育訓練時數管理系統
├── internal-request-portal/  需求提報與管理系統
├── compute-center/    運算中心（AI 算力 Gateway 與管理介面，原 APIOFF）
├── mk-dashboard-system/  行銷課專案管理平台（專案、任務、人力配置）
├── todo-system/       管理部 TODO（看板式工作紀錄，與需求提報系統協作）
├── database/          共用 PostgreSQL Schema、migration 與備份工具
├── postgres/          本機資料庫資料與備份（不納入 Git）
├── scripts/           開發環境建立及服務啟動腳本
├── tests/             IAM 與多系統整合測試
└── compose.yaml       整個平台唯一的 Docker Compose 入口
```

中央 IAM、PII 與 EduTrack 共用同一個 PostgreSQL 容器，但各自使用最小權限 service role 與獨立 schema；需求提報系統則使用自己的 SQLite 與附件目錄。Compose 會等待資料庫健康、套用尚未執行的 migration，再依健康狀態啟動各應用。容器間使用 Compose 私有網路與服務名稱互連，不依賴專案在主機上的絕對路徑。

## 第一次部署

```bash
cd enterprise-ai-platform
cp .env.example .env
cp central-iam/.env.example central-iam/.env
cp meeting-system/.env.example meeting-system/.env
cp pii-system/.env.example pii-system/.env
cp edutrack-system/.env.example edutrack-system/.env
cp internal-request-portal/.env.example internal-request-portal/.env
cp meeting-system/config.example.yaml meeting-system/config.yaml
touch meeting-system/admin_audit.log
```

請先將根目錄 `.env` 的資料庫密碼換成不同的長隨機值，並設定各系統 `.env` 的簽章密鑰、OAuth Client Secret 與 Ollama API Key。這些 `.env` 都已被 Git 排除。需求提報系統的 `REQUEST_PORTAL_IAM_CLIENT_SECRET` 與 `internal-request-portal/.env` 內的 `REQUEST_PORTAL_CLIENT_SECRET` 必須相同，`REQUEST_PORTAL_GATEWAY_SECRET` 則必須使用另一組獨立密鑰。

第一次啟用需求提報系統時，先註冊 OAuth client，再由中央平台「帳號管理」指派
`request:user` 或 `request:admin`：

```bash
sudo docker compose up -d central-iam
sudo docker compose exec central-iam python admin_cli.py register-request-portal
```

第一次啟用管理部 TODO 時，先在根目錄 `.env` 設定 `TODO_DB_PASSWORD`、`TODO_IAM_CLIENT_SECRET`、`TODO_GATEWAY_SECRET`、`TODO_REQUEST_SYNC_KEY`（都是長隨機值，彼此不同；最後一個同時給需求提報系統用，留空＝不同步需求），註冊 OAuth client，再由「帳號管理」把 `TODO:admin` 授權給管理部同仁、`TODO:user` 用批次指派授權給全公司。細節與驗證步驟見 [todo-system/README.md](../todo-system/README.md)：

```bash
sudo docker compose up -d --build
sudo docker compose exec central-iam python admin_cli.py register-todo
```

第一次啟用運算中心時，先在根目錄 `.env` 設定 `COMPUTE_CENTER_IAM_CLIENT_SECRET`、`COMPUTE_CENTER_GATEWAY_SECRET`（兩個都是長隨機值，彼此不同）與 `GATEWAY_QUEUE_READ_API_KEY`，註冊 OAuth client，再由「帳號管理」只對需要的管理者指派 `compute:admin`（沒有 `compute:user`）。運算中心沒有自己的 `.env`，設定全部來自根目錄；細節與從舊 Gateway 切換的步驟見 [compute-center/README.md](../compute-center/README.md)：

```bash
sudo docker compose up -d central-iam
sudo docker compose exec central-iam python admin_cli.py register-compute-center
```

第一次建置或程式更新後，在 `enterprise-ai-platform` 根目錄執行一次：

```bash
sudo docker compose up -d --build
```

之後一般啟動只需要：

```bash
cd enterprise-ai-platform
sudo docker compose up -d
```

不要在各子系統資料夾裡另外執行 Compose。根目錄指令會一次啟動各應用與必要的 PostgreSQL、migration、備份服務；`migrate` 完成後正常退出，所以 Docker 清單可能顯示它為 `Exited (0)`。資料庫管理介面是選用工具，需要時才執行 `sudo docker compose --profile tools up -d adminer`。

服務入口：

- 中央 IAM：`http://127.0.0.1:8000`
- AI 會議智慧整理：`http://127.0.0.1:8001`
- PII 去識別化：`http://127.0.0.1:8002`
- EduTrack：`http://127.0.0.1:8003`
- 需求提報系統：`http://127.0.0.1:8004`
- 運算中心：`http://127.0.0.1:8090`
- 行銷課專案管理平台：`http://127.0.0.1:8008`
- 管理部 TODO：`http://127.0.0.1:8009`

常用管理指令：

```bash
sudo docker compose ps
sudo docker compose logs -f
sudo docker compose down
```

Compose 會把根目錄 `.env` 的資料庫密碼分別交給 IAM 與 PII；Migration runner 會建立非管理者 service role、套用 migration 並授予各自 schema 的最小權限。

### 在本機測試與公司桌機之間切換

各系統的瀏覽器公開網址（OAuth issuer、cross-app 連結、redirect_uri）統一由根目錄 `.env` 管理，避免換機器時漏改。`compose.yaml` 會以根目錄設定覆蓋子系統 `.env` 的同名 key：

- `PLATFORM_BIND_ADDRESS`——Docker 實際綁定 port 用的網路介面，**一定要是 IP**（或 `0.0.0.0`），不能填主機名稱。
- `PLATFORM_PUBLIC_HOST`——瀏覽器實際輸入、看到的網址，可以是 IP，也可以是主機名稱（例如公司內網 DNS／hosts 設定好的 `app-server`）。

切換環境只需要：

1. 改根目錄 `.env` 的這兩個變數：本機測試都用 `127.0.0.1`（預設值）；公司內網其他電腦也要存取時，`PLATFORM_BIND_ADDRESS` 改成公司桌機的內網 IP（例如 `192.0.2.10`）或 `0.0.0.0`，`PLATFORM_PUBLIC_HOST` 改成使用者實際會輸入的網址（IP 或主機名稱，例如 `app-server`）。
2. `sudo docker compose up -d` 重新套用即可，不用再進各系統資料夾分別修改 `.env`。

`meeting-system`、`pii-system` 這兩個 OAuth client 已經同時註冊了 `127.0.0.1`、`192.0.2.10`、`app-server` 三組合法的 redirect_uri（見 `central-iam/app.py` 的 `/authorize` 檢查邏輯，一個 client 本來就可以同時擁有多組合法的 redirect_uri），所以來回切換這幾個環境都不需要再重新註冊。如果之後又要加入新的部署環境，先在 `central-iam/.env` 設定 `IAM_KNOWN_ORIGINS`（逗號分隔，例如 `http://127.0.0.1,http://192.0.2.10,http://app-server,http://10.0.0.5`），再執行一次：

```bash
sudo docker compose exec central-iam python admin_cli.py sync-redirect-uris
```

（或在本機直接跑 `central-iam/.venv/bin/python admin_cli.py sync-redirect-uris`）把新的網址一併加進去。

### 接上 Nginx，換成正式網域／主機名稱

公司伺服器要換成固定的網域或主機名稱（例如公司內網 DNS 設定好別名 `ai.corp.example`）給大家連線時，用 `deploy/nginx/` 提供的反向代理設定：各系統本身仍講明文 HTTP（只在 Docker 對外綁 `127.0.0.1`，只有同一台機器上的 Nginx 連得到），Nginx 負責用固定的 8443～8448 port 對外提供服務、並依需求決定要不要加密。

1. 依 `deploy/nginx/ai-platform.conf` 檔案開頭的說明，把 `server_name` 換成實際的網域／主機名稱，並把三個檔案放進 `/etc/nginx/`（`sudo nginx -t` 測試通過後 `sudo systemctl reload nginx`）。這份設定預設是明文 HTTP，不需要準備憑證；只有公司政策要求加密、或流量會經過非公司內網環境時，才需要額外準備憑證並改成監聽 `ssl`（可以參考 git 歷史紀錄裡舊版的 HTTPS 設定）。若 VM 已有舊版 `app-server1`、`crm-internal.conf` 等站台設定，不要再啟用整份 `ai-platform.conf`；新增需求提報系統時只啟用 `deploy/nginx/internal-request-portal.conf`，避免與既有的 8443～8447 listener 衝突。
2. 改根目錄 `.env`：
   ```env
   PLATFORM_BIND_ADDRESS=127.0.0.1
   PLATFORM_PUBLIC_HOST=ai.corp.example
   PLATFORM_PUBLIC_SCHEME=http
   PLATFORM_IAM_PUBLIC_PORT=8443
   PLATFORM_MEETING_PUBLIC_PORT=8444
   PLATFORM_PII_PUBLIC_PORT=8445
   PLATFORM_CRM_PUBLIC_PORT=8446
   PLATFORM_EDUTRACK_PUBLIC_PORT=8447
   PLATFORM_REQUEST_PORTAL_PUBLIC_PORT=8448
   PLATFORM_COMPUTE_CENTER_PUBLIC_PORT=8451
   PLATFORM_MK_DASHBOARD_PUBLIC_PORT=8452
   PLATFORM_TODO_PUBLIC_PORT=8453
   PLATFORM_TOKEN_TRACKER_PUBLIC_PORT=8454
   PLATFORM_COOKIE_SECURE=false
   ```
   `PLATFORM_BIND_ADDRESS` 改回 `127.0.0.1` 是關鍵一步：Docker 的應用 ports 從此只留給同一台機器上的 Nginx 用，不再直接對公司內網開放，逼所有連線都經過 Nginx。（如果公司政策要求加密，把 `PLATFORM_PUBLIC_SCHEME` 改成 `https`、`PLATFORM_COOKIE_SECURE` 改成 `true`，並準備好憑證。）
3. 在 `central-iam/.env` 的 `IAM_KNOWN_ORIGINS` 加入新網址（跟原本的項目並存即可，不用刪掉舊的）：
   ```env
   IAM_KNOWN_ORIGINS=http://127.0.0.1,http://192.0.2.10,http://app-server1,http://ai.corp.example
   ```
4. 套用設定：
   ```bash
   sudo docker compose up -d
   sudo docker compose exec central-iam python admin_cli.py sync-redirect-uris
   ```
5. 改用 `http://<PLATFORM_PUBLIC_HOST>:8443`（IAM）、`:8444`（會議系統）、`:8445`（PII）、`:8446`（CRM）、`:8447`（EduTrack）、`:8448`（需求提報系統）、`:8451`（運算中心）、`:8452`（MK_Dashboard）、`:8453`（管理部 TODO）、`:8454`（額度監控）連線；原本的 8000/8001/8002/5173/8003/8004/8090/8008/8009/8010 只留給伺服器本機測試用。

## 新增系統

### CRM 串接

CRM 不需要搬進本 repository；兩個專案可在同一台 VM 以各自的
Docker Compose 部署。首次啟用時，先產生一組長隨機 client secret，將同一
個值分別放入 CRM 部署環境的 `IAM_CLIENT_SECRET`，並用中央 IAM CLI 註冊：

先在 enterprise-ai-platform 根目錄 `.env` 設定 `CRM_IAM_CLIENT_SECRET`（並將相同值放進
CRM VM `.env` 的 `IAM_CLIENT_SECRET`），再執行：

```bash
sudo docker compose up -d central-iam
sudo docker compose exec central-iam python admin_cli.py register-crm
```

正式 VM 若使用本專案 Nginx 設定，將 `PLATFORM_CRM_PUBLIC_PORT` 設為
`8446`，並把 CRM 的 `IAM_CALLBACK_URL` 設為
`http://<公司主機>:8446/api/v1/auth/sso/callback`。CRM 使用者的
`employee_code` 必須與中央 IAM `username` 相同；中央平台另需指派
`crm:user` 或 `crm:admin`，CRM 內部細部權限仍沿用 CRM 自己的職務角色。

新系統直接以新的同層資料夾放進 `enterprise-ai-platform/`，例如 `inventory-system/`，再於根目錄 `compose.yaml` 新增一個 service。系統間呼叫使用 Compose service name；瀏覽器入口才使用公司的公開網址。每個新系統保有自己的 Dockerfile、`.env.example`、資料目錄與 IAM Client／角色，不要把程式碼放進 `central-iam/`。

開發新子系統前，先看 [NEW_SUBSYSTEM_GUIDE.md](new-subsystem-guide.md)——裡面整理了新子系統的定位、Mac 開發／公司 VM 部署的分工、登入驗證要怎麼跟 central-iam 保持鬆耦合、程式碼檔案怎麼拆分等細節。所有企劃書階段與小事項都要依 6.6.1 使用 `V#-S#`／`V#-S#-##`；同一系統或功能新增需求時，先升版並更新到既有 TODO 卡片，再實作。

## 必要模組與版本

### 基礎執行環境

| 項目 | 版本／需求 | 用途 |
|---|---|---|
| Python | 3.10～3.11；Docker 映像使用 3.11 | 執行各 Python 服務 |
| Docker + Docker Compose | 支援 Compose V2 | 容器化部署所有服務 |
| PostgreSQL | 16 | 正式資料庫架構與 migration 目標 |
| Ollama | 可連線的地端服務 | 會議摘要與去識別化 AI 功能 |
| FFmpeg | Ubuntu 22.04 套件版本 | 音訊轉換與語音辨識 |
| NVIDIA CUDA | 12.4.1 + cuDNN（選用） | GPU 加速 Faster-Whisper；沒有 GPU 時可使用 CPU |

### 中央 IAM

| Python 模組 | 版本 |
|---|---|
| FastAPI | `>=0.115,<1.0` |
| Uvicorn | `>=0.30,<1.0` |
| httpx2 | `>=2.9,<3.0` |

### AI 會議智慧整理系統

| Python 模組 | 版本 |
|---|---|
| Gradio | `>=6.0.0,<7.0.0` |
| Faster-Whisper | `>=1.2.1,<2.0` |
| Requests | `>=2.31.0` |
| FastAPI | `>=0.115,<1.0` |
| Uvicorn | `>=0.30,<1.0` |
| HTTPX | `>=0.27,<1.0` |
| httpx2 | `>=2.9,<3.0` |

Breeze ASR 為選用模型，使用獨立虛擬環境以避免套件衝突：

| Python 模組 | 版本 |
|---|---|
| PyTorch | `>=2.2,<3.0` |
| Transformers | `>=4.45,<5.0` |
| Accelerate | `>=1.0,<2.0` |
| Safetensors | `>=0.4,<1.0` |

### PII 去識別化系統

| Python 模組 | 版本 |
|---|---|
| FastAPI | `>=0.100.0` |
| Uvicorn | `>=0.22.0` |
| Requests | `>=2.31.0` |
| Pandas | `>=2.0.0` |
| OpenPyXL | `>=3.1.0` |
| PyJWT | `>=2.7.0` |
| Pydantic | `>=2.0.0` |
| python-multipart | `>=0.0.6` |
| Pytest | `>=7.4.0` |
| HTTPX | `>=0.27.0` |
| httpx2 | `>=2.9,<3.0` |
