# 資料庫總覽（db-overview-system）

給中央 IAM 管理員看的「資料地圖」：AI 工具間各子系統放在哪個資料庫區塊（schema）、有哪些資料表與欄位、表與表的關聯（ER 圖）、約略筆數與占用空間，也能瀏覽資料表的內容（敏感欄位遮罩、每次查看留紀錄）。

產品範圍見根目錄《資料庫總覽子系統企劃書.md》（V0.4）。**第一、二期已完成，並已接進 compose／Nginx／中央 IAM（2026-10-27）；第三期（每日統計、成長趨勢、結構異動）與第四期（檔案型資料與備份狀態）都在 2026-11-17 寫完、測試過，要重建 `db-overview-system` 才會生效，見下方〈第三期上線〉〈第四期上線〉；部署步驟見〈部署到公司 VM〉。**

## 現在有什麼

**第一期：結構**

- 全貌首頁：各子系統卡片（資料表數、約略筆數、占用空間、結構版本）與空間占比。
- 子系統頁：資料表清單（搜尋、排序）、欄位與關聯、被哪些表參照。
- 關聯圖：純 SVG（不依賴外部函式庫），可平移、縮放、拖曳資料表、點選看欄位。

**第二期：內容、遮罩、檢視紀錄**

- 資料表內容：分頁（每頁最多 100 筆）、依欄位排序、依欄位或全部開放欄位搜尋（不分大小寫，`%`、`_` 當一般字元）。每個儲存格最多顯示 200 字，二進位只顯示大小。
- 敏感欄位遮罩：密碼雜湊、Session、token、金鑰這類欄位，**資料庫層就不開放讀取**（欄位層級權限），畫面顯示「已遮罩」。遮罩清單頁列出所有規則與被遮罩的欄位。
- RAG 的文件與分段內容（`rag_system.documents.content`、`rag_system.chunks.content`）也遮罩：這些內容在 RAG 裡有自己的部門權限，開放給所有中央 IAM 管理員會繞過它。要放行，把 `backend/masking.py` 的 `MASKED_COLUMNS` 對應那兩行拿掉再重新同步權限（要先和 RAG 的負責人確認）。
- 檢視紀錄：每次查看資料表內容就新增一筆（誰、何時、哪張表、頁碼、排序、搜尋）。紀錄寫不進去就不提供資料內容；紀錄在資料庫層不能修改或刪除。

**第三期：每日統計、成長趨勢、結構異動**

- 每個資料來源（工具間平台、有啟用的 CRM）**每天記錄一次**各資料表的約略筆數、占用空間與欄位數（只讀資料庫目錄，不讀任何資料表的內容）。同一天不會記兩次（資料庫的唯一限制擋住，多開幾份總覽也一樣）。
- **成長趨勢**頁（`#/trends`）：近 30 天／90 天／一年的曲線（全部合計、每個子系統、單張資料表；占用空間或筆數），以及「成長最快的資料表」前 10 名；首頁每張子系統卡片多一個「近 30 天 ＋x MB」。曲線是純 SVG，縱軸不從 0 開始（看的是方向）。
- **結構異動**頁（`#/changes`）：每次發現結構跟上一次不同，就留一筆「發現」——新增或移除子系統、資料表、欄位，欄位型別變更；新增的資料表沒有說明會標「尚無說明」；**名稱疑似敏感的新欄位**（依遮罩政策判斷，包含新資料表裡的欄位）特別標出，並顯示現在是不是已遮罩。第一份結構只是比對的基準，不產生異動；資料表說明後來才補上不算異動。
- 讀不到就不記：某個來源連不上、或沒讀到任何資料表時，那個來源這次整個略過（不會把「讀不到」誤記成「所有資料表都被移除」），原因顯示在趨勢頁與異動頁最上面；其他來源照常。

**第四期：檔案型資料與備份狀態**

- **檔案與備份**頁（`#/files`）：需求提報系統（`requests.db`、補件附件）、會議系統（逐字稿與正式紀錄、知識庫、音檔、暫存）與兩種備份檔，共 9 個資料夾（`backend/file_sources.py` 的明確對照），每天量一次檔案數與總大小（只量大小，**不讀任何檔案的內容**），記在 `file_runs`／`file_stats`（只能新增，同樣一天一次、同一個背景工作）。頁面有近 30／90 天、一年的曲線（合計與單一資料夾，可看占用空間或檔案數）、每個資料夾近期的變化與最新檔案時間。
- **備份狀態**（現看備份資料夾，不存歷史）：共用資料庫（`platform_*.sql.gz`）、會議系統檔案（`meeting_data_*.tar.gz`）與需求提報系統（`request_data_*.tar.gz`）各一張卡——最新一份的時間與大小、保留幾份與合計大小、最近 14 份清單。標出：太久沒有新備份（預設超過 36 小時）、最新一份是空的、最新一份比前幾份中位數小一半以上（常見的「備份壞了但檔案還在」）、備份資料夾沒掛進來（無法檢查）。`.tmp` 暫存檔不算備份。
- **「沒有備份」會被標出來**：每個資料夾有保護方式（每天備份／沒有備份／依保留政策清理／暫存／備份檔本身）。需求提報系統的 SQLite 與附件原本**沒有任何備份**，2026-11-17 補上了 `request-backup` 服務（見 `internal-request-portal/README.md`〈資料與備份〉），現在三份備份（共用資料庫、會議系統檔案、需求提報系統）都有卡片。沒有備份卻放著資料的資料夾，頁面與首頁最上方仍會提醒——這個機制留給之後新增的資料夾。
- **磁碟剩餘空間**：量資料夾所在的磁碟（同一顆磁碟合成一列），剩餘低於 `DB_OVERVIEW_DISK_WARN_PERCENT`（預設 15%）提醒，低於一半標紅。
- 資料夾沒掛進來和「是空的」是兩回事：沒掛進來就不記、顯示「沒有掛進來」，不會記成 0；量太大（超過 `DB_OVERVIEW_FILES_MAX_ENTRIES` 項或 `DB_OVERVIEW_FILES_BUDGET_SECONDS` 秒）或有讀不到的子資料夾時標「沒量完整」，數字會偏小。

## 設計重點

- **兩組資料庫帳號，各管一件事**：
  - 唯讀帳號（`db_overview_svc`，`sql/bootstrap_roles.sql`）：查目錄、讀「非敏感欄位」。連線層另設唯讀交易與查詢逾時。永遠不寫入。
  - 紀錄帳號（`db_overview_log_svc`，`sql/bootstrap_roles.sql` 建立、`migrations/0001`～`0003` 授權）：只能對總覽自己的紀錄表（`view_log`、`snapshot_runs`、`table_stats`、`structure_snapshots`、`schema_changes`、`file_runs`、`file_stats`）新增與讀取，不能讀任何其他資料表。每日統計、結構異動與檔案型資料統計也走這組帳號寫入。
- **紀錄表都只能新增**：除了紀錄帳號只有 INSERT／SELECT，另外用觸發器擋掉任何 UPDATE／DELETE／TRUNCATE（連資料表擁有者也一樣）。所以目前沒有「過期清除」：每天約一百多列、一年約幾萬列，量很小；要不要設保留期限是企劃書的待確認問題，決定之後再做。
- **每日統計的背景工作**（`backend/snapshots.py`，第四期的檔案型資料統計也在同一個工作裡）：總覽啟動後 5 秒做第一次檢查，之後每 `DB_OVERVIEW_SNAPSHOT_CHECK_MINUTES` 分鐘（預設 60）一次。每次檢查：①今天還沒有統計、而且過了 `DB_OVERVIEW_SNAPSHOT_HOUR` 點（預設 3，時區 `DB_OVERVIEW_SNAPSHOT_TIMEZONE` 預設 `Asia/Taipei`）才記統計——但這個來源從來沒有任何統計時（第一次啟動）立刻記一次當起點；②結構跟上一份快照不同才新增快照與異動紀錄（所以部署新的 migration 之後，下一次檢查就會看到，不用等到隔天）。寫入前先拿資料庫的 advisory lock，同一個來源同時只有一個在寫；整個寫入是一個交易。`DB_OVERVIEW_SNAPSHOT_ENABLED=false` 可整個關掉。
- **遮罩兩層，缺一不可**（`backend/masking.py`）：
  1. 資料庫層：`scripts/sync_masking_grants.py` 依政策，只對唯讀帳號授予非敏感欄位的 `SELECT`。被遮罩的欄位連 `SELECT *`、`WHERE`、`ORDER BY` 都被資料庫拒絕。
  2. 程式層：就算資料庫權限被人手動多授權，總覽也不會去查被遮罩的欄位，並在遮罩清單頁標出「資料庫仍開放讀取」。
- **預設拒絕**：新增的欄位在跑權限同步之前讀不到（顯示「尚未開放」）；名稱像敏感資料的新欄位同步後仍然遮罩。所以**每次有新的 migration 之後都要跑一次權限同步**，忘了只會讀不到，不會多露出資料。
- 遮罩判斷順序：明確遮罩 > 明確放行 > 欄位名稱規則 > 預設開放。政策放在 `backend/masking.py`，經 Git 修改；規則與清單完整公開在「遮罩清單」頁。修改政策後要重新啟動總覽，並重新同步一次遮罩權限（資料庫層才會跟著變）。
- 所有識別字（schema、資料表、欄位）都先對照目錄的實際清單，再用 `psycopg2.sql.Identifier` 組 SQL；使用者輸入的值一律走參數。
- 新子系統自動出現：資料庫裡有自己的 schema 就會列出；沒登記在 `backend/subsystems.py` 的用 schema 名稱與資料庫上的 `COMMENT` 當名稱與說明，沒有就顯示「尚無說明」。`pg_*`、`information_schema`、`*_test` 預設隱藏。
- 筆數是統計估計值（`n_live_tup`，退回 `reltuples`），一律標示「約」。趨勢看的是方向；「成長最快」只列有明顯成長的（占用空間至少增加 8 KB、筆數至少增加 10 筆），區間內才新增的資料表從它第一次被統計起算並標「新」。
- 登入只依賴中央 IAM 的「登入當下」，之後每個請求只驗自己簽的 cookie（`NEW_SUBSYSTEM_GUIDE.md` §3）。
- 前端不使用內嵌 `<style>`／`<script>`，CSP 是 `default-src 'self'`。

## 本機開發與測試

需要 Docker。下面的指令會在 55432 埠起一個臨時 Postgres（不碰 compose 的 5432），套上專案真正的 migration，建好兩組帳號與檢視紀錄資料表，並跑一次遮罩權限同步（需要有裝 `requirements.txt` 的 python，可用 `DBO_PYTHON` 指定）：

```bash
DBO_PROTO_DEMO=1 db-overview-system/scripts/start_proto_db.sh
```

腳本結束時會印出這次隨機產生的暫時密碼，以及下面幾個指令的完整版本。

跑整合測試（連真正的 Postgres，驗證目錄查詢、遮罩、唯讀與紀錄帳號的權限、資料表瀏覽、檢視紀錄、每日統計與結構異動〔真的改資料庫結構再檢查〕、檔案型資料〔真的建檔案、連結、權限與備份檔〕、登入流程）：

```bash
cd db-overview-system && pip install -r requirements.txt
DB_OVERVIEW_TEST_PORT=55432 DB_OVERVIEW_TEST_PASSWORD=<admin 密碼> python -m pytest tests
```

啟動總覽（唯讀帳號讀資料，紀錄帳號寫檢視紀錄）：

```bash
cd db-overview-system
DB_PORT=55432 DB_USER=db_overview_svc DB_PASSWORD=<viewer 密碼> LOG_DB_PASSWORD=<log 密碼> \
    python -m uvicorn backend.main:app --port 8007
```

有新的 migration 之後，重新同步遮罩權限（`--check` 只檢查不改權限，有被遮罩的欄位仍讀得到時以代碼 2 結束）：

```bash
PGPORT=55432 PGUSER=app_admin PGPASSWORD=<admin 密碼> python db-overview-system/scripts/sync_masking_grants.py
```

登入要走中央 IAM，本機沒接上時，可以用同一個 `DB_OVERVIEW_GATEWAY_SECRET` 簽一個測試 session cookie（`backend/session_auth.py` 的 `sign_data()`，內容含 `iam_roles: ["iam:admin"]`）放進瀏覽器的 `db_overview_session`。程式裡刻意沒有任何「略過登入」的開關。

收掉臨時資料庫：`docker rm -f dbo-proto-pg`。

## 接入方式（已完成）

- **中央 IAM**：`db-overview` 在 `iam/config.py` 的 `IAM_ADMIN_ONLY_CLIENTS` 裡，**沒有自己的角色**——能不能進，只看使用者在中央 IAM 自己的角色是不是 `iam:admin`／`iam:super_admin`（`iam/session.py` 的 `user_has_client_access()`，/portal 卡片與 `/authorize` 共用同一個判斷）。登入時 token 與 `/userinfo` 另外帶 `iam_roles`，只有這個名單裡的系統拿得到。`admin_cli.py register-db-overview` 註冊 OAuth client。
- **資料庫**：自己獨立的 migration 管線（比照 rag-system）：`scripts/migrate.sh`，追蹤表 `db_overview.schema_migrations`，不碰共用的 `public.schema_migrations`。每次執行都會重跑 `sql/bootstrap_roles.sql`（密碼輪替不需要新 migration）。
- **compose**：`db-overview-migrate`（migration）→ `db-overview-grants`（等所有子系統的 migration 都跑完，再同步遮罩權限）→ `db-overview-system`（本體，埠 8007）。設定全部來自根目錄 `.env`，沒有自己的 `.env` 檔。
- **Nginx**：`deploy/nginx/ai-platform.conf` 的 8450 → 127.0.0.1:8007。
- **埠 8007**：刻意避開 knowledge-game 的 8006。

## 部署到公司 VM

只能由能登入 VM 的人手動做（repo 不放 VM 位址與密碼）。以下假設 VM 上的專案在 `/srv/enterprise-ai-platform`、分支 `main`。

**1. 先備好根目錄 `.env`（不要貼在聊天或放進 Git）**——新增這幾個變數（範本在 `.env.example`）：

| 變數 | 說明 |
| --- | --- |
| `DB_OVERVIEW_DB_PASSWORD` | 唯讀資料庫帳號密碼（長隨機值） |
| `DB_OVERVIEW_LOG_DB_PASSWORD` | 檢視紀錄帳號密碼（長隨機值，要跟上一個不同） |
| `DB_OVERVIEW_IAM_CLIENT_SECRET` | OAuth client secret（長隨機值） |
| `DB_OVERVIEW_GATEWAY_SECRET` | 簽 session cookie 用（至少 32 隨機位元組） |
| `PLATFORM_DB_OVERVIEW_PUBLIC_PORT` | 有裝 Nginx 時用 `8450`；沒有就維持 `8007` |

產生隨機值：`openssl rand -base64 36`。**資料庫總覽是選用工具，不會擋住其他系統的部署**：兩個資料庫密碼沒設時，它的 migration 與權限同步會印出訊息並略過，`db-overview-system` 則顯示 unhealthy；設好 `.env` 再 `up -d` 一次就會建立。

**2. 拉程式、重建、啟動**

```bash
cd /srv/enterprise-ai-platform
git pull
docker compose config --quiet          # 先確認設定沒問題
sudo docker compose up -d --build      # central-iam 會重建重啟，登入會中斷幾秒
```

**3. 向中央 IAM 註冊 client（只需一次）**

```bash
sudo docker compose exec central-iam python admin_cli.py register-db-overview
```

redirect_uri 用 `IAM_KNOWN_ORIGINS` 與 `PLATFORM_DB_OVERVIEW_PUBLIC_PORT` 組出來；之後改 `.env` 的網址或埠，執行 `sync-redirect-uris` 即可。

**4. Nginx（有裝才需要）**：把新的 `deploy/nginx/ai-platform.conf` 套用到 `/etc/nginx/`，`sudo nginx -t` 通過再 `sudo systemctl reload nginx`；並確認 VM 防火牆有放行 8450。

**5. 驗證**

```bash
sudo docker compose ps                  # db-overview-system 要是 healthy
sudo docker compose logs db-overview-migrate db-overview-grants | tail -20
```

- `db-overview-grants` 的輸出會有「已同步 db_overview_svc 的權限：共 N 個欄位，開放 …，遮罩 …」。
- 用中央 IAM 管理員登入 `/portal`，應該看得到「資料庫總覽」卡片；一般使用者看不到，直接輸入網址也進不去。
- 打開 **遮罩清單** 頁：不應有「應該遮罩卻仍讀得到」的警示。
- 在某張資料表打開內容，再到 **檢視紀錄** 頁確認多了一筆。

**之後每次部署**：`git pull && docker compose up -d --build` 就會自動重跑 migration 與遮罩權限同步。**新增 migration、新增欄位之後一定要走這個流程**，否則新欄位會顯示「尚未開放」。

**回復**：`docker compose stop db-overview-system` 即可停用（其他系統完全不受影響）；central-iam 的改動只是新增，不影響既有系統。若要連資料庫物件一起移除：`DROP SCHEMA db_overview CASCADE; DROP ROLE db_overview_svc; DROP ROLE db_overview_log_svc;`（檢視紀錄會一併消失，先確認要不要保留）。

## 其他資料來源：CRM（結構模式）

資料庫總覽除了工具間共用的 `platform` 資料庫，也能加入其他獨立的資料庫。目前加入的是 CRM 自己的 Postgres（109 張表，全在 `public` schema）。

**結構模式**：只看資料表、欄位、關聯、約略筆數與容量，**不提供任何資料內容**。
- CRM 用的唯讀帳號 `db_overview_ro`（`sql/source_structure_role.sql`）只有「連線」權限，沒有任何資料表的 `SELECT`；唯一的例外是 `schema_migrations` 的 `filename` 一欄，用來顯示結構版本（例如 068）。資料庫層另外測過：讀不到任何資料表，也寫不進去。
- 資料列的 API 對其他來源一律回 403，畫面也不提供「查看資料內容」。

**功能群組**：CRM 的 109 張表分成 15 組（帳號與權限、客戶與聯絡人、診所與醫師、報價、訂單與合約、出貨與退換貨調撥、庫存與產品、定價、收款與財務、佣金、海外訂單、手術協助與服務、日常工作、審核流程、其他），設定在 `backend/source_groups.py`（經 Git 修改，支援 `quote_*` 這類前綴萬用字元，新表會自動跟著前綴歸組）。
- 首頁顯示群組卡片；每個群組有自己的資料表清單與**按群組的關聯圖**（只畫群組內的關聯，指向其他群組的外鍵標在方塊底下）。
- **群組關聯圖**：15 個群組當節點，連線粗細是群組之間的外鍵數；`users` 這類幾乎每張表都參照的資料表不計入。預設只畫較強的關聯，滑過某個群組會顯示它的全部關聯。
- 還沒歸組的資料表（例如 CRM 新增的表）自動放進「未分類」，畫面上會提示。分組只影響顯示，不改任何資料庫，也不影響權限。

**連不上時**：CRM 停機或連不上，只有首頁的 CRM 區塊顯示「無法連線」，工具間平台完全不受影響；失敗後 10 秒內不重試，不會每個請求都卡在連線逾時。

### 部署到 VM（CRM 在 `/srv/enterprise-ai-platform/CRM`，compose 專案 `crm`）

以下由能登入 VM 的人手動做。**不需要 CRM 的資料庫管理密碼**：建立帳號的腳本是用 `docker exec` 在資料庫容器裡以 unix socket 連線。

**1. 讓 CRM 的資料庫容器接到 `ai-platform_default` 網路**（資料庫總覽才連得到它）

先用一個不用重啟的指令確認可行（容器重建後會失效）：

```bash
sudo docker network connect ai-platform_default crm-crm-postgres-1
```

要長久生效：VM 上的 CRM 是用 `compose.vm.yaml` 啟動的（不是開發用的 `docker-compose.yml`，也不是 `docker-compose.platform-network.yml`）。它已經宣告了外部網路 `platform-iam`（指向 `ai-platform_default`），目前只有 `backend-py` 接上。在 `/srv/enterprise-ai-platform/CRM/compose.vm.yaml` 的 `crm-postgres` 服務下面加上 `networks`：

```yaml
  crm-postgres:
    # …原本的設定不變…
    networks:
      - default
      - platform-iam
```

下次 CRM 重新部署（`docker compose -f compose.vm.yaml up -d`）時，資料庫容器會被重建並維持接在這個網路上。不想為了這件事重啟 CRM 的話，先用上面的 `docker network connect` 就夠用，等下次 CRM 部署時再一起帶上設定檔的修改。

接上之後，`ai-platform_default` 網路上的其他容器也連得到 CRM 的資料庫埠，但沒有任何帳密（密碼仍然必要）。

**2. 建立唯讀帳號**（用密碼檔傳入：不依賴 sudo 怎麼處理環境變數，也不會出現在命令列）

```bash
cd /srv/enterprise-ai-platform && ( umask 077; openssl rand -hex 24 > /tmp/dbo_ro_pw )
```

```bash
sudo sh db-overview-system/scripts/provision_source.sh crm-crm-postgres-1 "$(grep -E '^POSTGRES_DB=' CRM/.env | cut -d= -f2)" crm_user /tmp/dbo_ro_pw
```

腳本最後會印出「已建立／更新唯讀帳號 db_overview_ro（結構模式）」。可重複執行，也用來輪替密碼；重跑會把帳號權限收回到結構模式。

**3. 設定根目錄 `.env` 並啟用**（密碼從同一個密碼檔讀，不會印出來；用完刪掉密碼檔）

```bash
[ -n "$(tail -c1 .env)" ] && echo >> .env; sed -i '/^DB_OVERVIEW_CRM_PASSWORD=/d;/^DB_OVERVIEW_SOURCES=/d' .env && printf 'DB_OVERVIEW_CRM_PASSWORD=%s\nDB_OVERVIEW_SOURCES=crm\n' "$(cat /tmp/dbo_ro_pw)" >> .env && rm -f /tmp/dbo_ro_pw
```

CRM 的資料庫名稱或容器名稱和預設不同時，另外加 `DB_OVERVIEW_CRM_DB`、`DB_OVERVIEW_CRM_HOST`（預設是 `crm_db`、`crm-crm-postgres-1`）。

```bash
sudo docker compose up -d
```

**4. 驗證**
- 用管理員登入資料庫總覽，首頁應該多一個「CRM」區塊（只看結構），點進去看到 109 張資料表、15 個功能群組、結構版本 068（或當下最新的編號）。
- 資料庫層確認讀不到內容（預期 `permission denied`）：

```bash
sudo docker exec crm-crm-postgres-1 psql -U db_overview_ro -d "$(grep -E '^POSTGRES_DB=' CRM/.env | cut -d= -f2)" -Atc 'select count(*) from customers'
```

**首頁的 CRM 區塊顯示「無法連線」時**：畫面只說無法連線，真正的原因在 db-overview-system 的 log，每次失敗會寫一行（含主機、資料庫、帳號與資料庫回報的原因，不含密碼）：

```bash
sudo docker compose logs --tail 20 db-overview-system | grep "無法連線到資料來源"
```

常見原因：
- `could not translate host name`：資料庫容器沒有接到 `ai-platform_default` 網路（做第 1 步），或 `DB_OVERVIEW_CRM_HOST` 寫錯。
- `password authentication failed`：`.env` 的 `DB_OVERVIEW_CRM_PASSWORD` 和建立帳號時用的密碼不是同一個。重新做第 2、3 步，並再 `docker compose up -d`。
- `role "db_overview_ro" does not exist`：第 2 步沒有成功執行。
- 連線逾時：網路不通，確認第 1 步，並用 `docker network inspect ai-platform_default` 看兩個容器是否都在。

也可以在容器裡直接試連（會印出真正的錯誤，不會印出密碼）：

```bash
sudo docker compose exec db-overview-system python -c "import os,psycopg2; psycopg2.connect(host=os.environ['SOURCE_CRM_HOST'], port=os.environ['SOURCE_CRM_PORT'], dbname=os.environ['SOURCE_CRM_DB'], user=os.environ['SOURCE_CRM_USER'], password=os.environ['SOURCE_CRM_PASSWORD'], connect_timeout=3).close(); print('連線成功')"
```

**CRM 之後新增 migration**：不需要做任何事。新資料表會出現在「未分類」並提示；要歸進群組，改 `backend/source_groups.py`。

**停用／回復**：把 `.env` 的 `DB_OVERVIEW_SOURCES` 清空後 `docker compose up -d`。要連 CRM 資料庫裡的帳號一起移除：在 CRM 資料庫執行 `DROP OWNED BY db_overview_ro; DROP ROLE db_overview_ro;`。

## 第三期上線

不用改 `.env` 或 Nginx（compose 多了兩個選用變數 `DB_OVERVIEW_SNAPSHOT_ENABLED`、`DB_OVERVIEW_SNAPSHOT_HOUR`，預設就是開啟、3 點）：`git pull && sudo docker compose up -d --build` 就夠。

1. `db-overview-migrate` 會自動套用 `0002_daily_stats_and_changes.sql`（建四張只能新增的表，授權給紀錄帳號）；`db-overview-grants` 接著把新表的非敏感欄位同步給唯讀帳號。
2. `db-overview-system` 重建後約 5 秒做第一次檢查：記下**起點統計**與**基準結構**。這時候趨勢頁只有「共 1 天」，累積到第二天才畫得出曲線（每天 `DB_OVERVIEW_SNAPSHOT_HOUR` 點之後記一次）；結構異動頁在有變動之前是空的，顯示「從 … 開始記錄」。
3. 驗證：打開 **成長趨勢**，應該看到「從今天開始記錄 · 共 1 天」且沒有黃色的「最近一次檢查沒有成功」提示；SQL 檢查：`SELECT source, run_date, taken_at FROM db_overview.snapshot_runs;` 每個來源每天最多一筆。之後在任一子系統新增 migration 部署，下一次檢查（最多 `DB_OVERVIEW_SNAPSHOT_CHECK_MINUTES` 分鐘）就會在 **結構異動** 看到它。
4. 如果提示「統計與異動紀錄暫時寫不進去」：多半是 `0002` 沒套用到（看 `docker compose logs db-overview-migrate`）或紀錄帳號密碼不對；趨勢頁與異動頁會顯示原因，結構頁、資料內容不受影響。
5. 回復：根目錄 `.env` 設 `DB_OVERVIEW_SNAPSHOT_ENABLED=false` 後 `up -d` 就停止記錄（已記的保留）；程式回到舊版時，多出來的四張表不影響舊程式。

## 第四期上線

`git pull && sudo docker compose up -d --build` 就夠，不用改 `.env` 或 Nginx：

1. `db-overview-migrate` 自動套用 `0003_file_data_stats.sql`；`db-overview-system` 重建後，compose 會把 9 個資料夾**唯讀**掛進容器的 `/mnt/files/`（`internal-request-portal/data`、`uploads`、`backups`，`meeting-system/run_history`、`knowledge_base`、`uploads`、`outputs`、`backups`，`postgres/backups`）；同一次部署也會新增 `request-backup` 服務（需求提報系統的每日備份）。**這是總覽第一次碰到這些檔案：全部 `:ro`，程式只量大小與時間、沒有任何讀取檔案內容的功能**（tests 會比對 compose 的掛載與 `file_sources.py` 一一對應、而且都是 `:ro`）。
2. 重建後約 5 秒做第一次檢查：量一次所有資料夾當起點（資料夾很大時最多幾十秒，在背景執行，不影響頁面）。打開 **檔案與備份**：備份狀態馬上就有；曲線要到第二天才畫得出來。
3. 驗證：①三張備份卡（共用資料庫、會議系統檔案、需求提報系統）都是「正常」——需求提報系統的備份服務剛啟動時就會先備份一次，所以第一次檢查看到的就是今天的備份（VM 上 `ls -la postgres/backups meeting-system/backups internal-request-portal/backups` 對照）；②首頁最上方沒有「沒有備份」的提醒；③磁碟剩餘空間跟 `df -h` 相近；④SQL：`SELECT * FROM db_overview.file_runs;` 一天最多一筆。
4. 資料夾顯示「沒有掛進來」：compose 沒更新或資料夾不存在（`docker compose config` 看 db-overview-system 的 volumes）；備份卡顯示「無法檢查」也是同樣原因。
5. 要多看一個資料夾：在 `compose.yaml` 的 `db-overview-system` 多一行唯讀 volume、在 `backend/file_sources.py` 補一筆（說明與保護方式），tests 會檢查兩邊一致。**不要掛放金鑰或憑證的資料夾**（例如 PII 的 `data/jwt_secret`）——總覽用不到，也不該多一條路徑碰到它。
6. 回復：`DB_OVERVIEW_SNAPSHOT_ENABLED=false` 會連檔案統計一起停；程式回到舊版時，多出來的兩張表與唯讀掛載不影響舊程式。

## 後續期別（尚未實作）

- CRM 的資料內容：欄位遮罩清單（成本、毛利、佣金、收款、客戶個資等）要先由 CRM 負責人逐組確認，再開放；檢視紀錄也要加上「來源」欄位。
- 視需要：資料盤點標示（哪些資料表含個人資料）。
- 需求提報系統的備份（總覽只能提醒、不能替它備份）：要補一個備份服務，見企劃書待確認問題 9。

## 程式結構

```text
backend/
  main.py             入口、安全標頭、頁面路由
  config.py           設定（環境變數）
  database.py         唯讀連線池、紀錄帳號連線池（含一個交易寫入的 log_transaction）
  catalog.py          目錄查詢（schema／資料表／欄位／關聯／筆數／容量／結構版本／欄位開放狀態）
  masking.py          遮罩政策（規則與判斷，不依賴第三方套件）
  grants.py           把遮罩政策落實成欄位層級權限（權限同步腳本用）
  visibility.py       哪些 schema 不顯示
  rows.py             資料表內容瀏覽（分頁／排序／篩選）
  view_log.py         檢視紀錄（只有新增與讀取）
  snapshots.py        每日統計與結構異動：差異怎麼算、寫入（一個交易、advisory lock）、背景排程、統計現況
  trends.py           成長趨勢：曲線、成長最快的資料表、首頁卡片的近 30 天
  changes.py          結構異動清單（一次發現一筆，含疑似敏感欄位現在的遮罩狀態）
  file_sources.py     檔案型資料：要量哪些資料夾、各自有沒有備份、備份檔的檔名樣式（明確對照）
  files.py            量資料夾（大小、數量、時間）、每日統計寫入、備份狀態判斷、磁碟剩餘空間、整頁資料與提醒
  sources.py          資料來源（platform 與其他獨立資料庫，例如 CRM）
  source_groups.py    功能群組設定（資料表 → 群組）與群組之間的關聯統計
  subsystems.py       schema 與子系統名稱、說明、結構版本紀錄表的對應（每個來源各一份）
  routes_overview.py  /api/overview、/api/subsystems/{schema}、/api/me
  routes_data.py      /api/subsystems/{schema}/tables/{table}/rows、/api/view-log、/api/masking
  routes_trends.py    /api/trends、/api/trends/table、/api/growth、/api/schema-changes
  routes_files.py     /api/files
  routes_health.py    /livez、/health
  auth_routes.py      /login、/auth/callback、/logout（OAuth2 + PKCE）
  session_auth.py     session 簽章／驗證、管理員檢查、提示頁
  static/             前端（ui.js 工具、er.js 關聯圖、groups.js 群組卡片與群組關聯圖、app.js 結構畫面、views-data.js 內容／遮罩／紀錄、views-trends.js 成長趨勢與結構異動、views-files.js 檔案與備份）
sql/
  bootstrap_roles.sql   兩組專用資料庫帳號（每次 migrate 都重跑，輪替密碼用）
  source_structure_role.sql  其他資料來源（CRM）的唯讀帳號，結構模式（只能連線）
migrations/
  0001_view_log.sql     檢視紀錄資料表（只能新增）與紀錄帳號的權限
  0002_daily_stats_and_changes.sql  每日統計、結構快照與異動紀錄（四張表，都只能新增）
  0003_file_data_stats.sql          檔案型資料的每日統計（file_runs、file_stats，只能新增）
scripts/
  migrate.sh               獨立的 migration 管線（compose 的 db-overview-migrate 跑它）
  sync_masking_grants.py   同步遮罩權限（compose 的 db-overview-grants 跑它）
  provision_source.sh      在其他資料來源的資料庫容器裡建立唯讀帳號（用 docker exec，不需要管理密碼）
  start_proto_db.sh        本機臨時資料庫（開發與測試用）
tests/                整合測試（真實 Postgres，不重寫邏輯）
```
