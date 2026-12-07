# 示範科技需求提報系統

公司內部需求提報與管理系統，以 Python 標準庫、SQLite 與原生 HTML/CSS/JavaScript 建置；只有「匯出 PDF」用到 reportlab 與中文字型（見下方）。
此版本由 原型專案
`83dda3c` 匯入 enterprise-ai-platform，並接上中央 IAM 的 OAuth 2.0 Authorization Code + PKCE 登入。

## 權限

- `request:user`：提出需求、查看自己的需求與通知、回覆自己的補件要求，以及在管理部回覆後繼續回覆（可附圖片與檔案）。
- `request:admin`：包含一般使用者能力，並可查看與處理全部需求。

前端不再提供角色切換；提出人、帳號與已知部門都由中央 IAM session 決定。API、附件下載與
通知均在後端依登入者篩選，不能只靠前端隱藏管理功能。

## 給管理部 TODO 讀取「待排程」與「已列入排程」的需求（內部 API）

管理部把需求標成「待排程」或「已列入排程」後，管理部 TODO（`todo-system`）會用容器網路讀取需求內容、往來回覆（含時間）與附件，
自動在它的看板建立卡片（規則見 [todo-system/README.md](../todo-system/README.md)）。這裡只提供**唯讀**的兩支內部 API
（程式在 `todo_export.py`），都要帶 `X-Internal-Api-Key`：

- `POST /internal/todo/requests`：body `{"include": ["REQ-…"]}`，回傳所有「待排程」與「已列入排程」的需求，加上 `include` 指定的需求
  （狀態後來改了也要讓看板知道）；每筆含提報欄位、往來訊息與時間、附件清單、列入排程的時間。不輸出提出人的帳號與任何檔案路徑。
- `GET /internal/todo/attachments/{id}`：下載附件（一律以下載方式回應）。

金鑰是根目錄 `.env` 的 `TODO_REQUEST_SYNC_KEY`（compose 同時傳給 `internal-request-portal` 與 `todo-system`）。**沒設定就不開放**
（兩支都回 404），需求提報系統其他功能完全不受影響；Nginx 也不對外轉送 `/internal/`。

## 付費 AI 工具申請（分頁）

頁首下方的分頁列切換「需求提報」與「付費 AI 工具申請」，兩個分頁各自記得最後停在哪個畫面。
`/?tab=ai` 直接開這個分頁，中央通知的連結 `/?ai=<id>` 直接打開該筆申請。規則在 `ai_tools.py`，
畫面在 `static/ai.js`。

此分頁由獨立的 Django 版「付費AI工具使用申請系統」移入，申請規則不變：

- 五步申請（基本資料、方案與期間、用途與環境、資訊安全、確認送出），可儲存草稿。
- 以曆月判斷：結束日在開始日起六個月內（含當日）為短期，否則長期。短期只能申請 ChatGPT Business
  標準席位、Claude Pro、Google AI Pro，由管理部安排公司現有帳號；長期可選完整方案與級距，並顯示官網
  參考價（`static/ai.js` 的 `AI_PRICING`，2026/10/27 查詢，Claude 方案 2026/11/25 更新，價格調整時改那裡）。
  Claude Max 20x 已由官方改名為 Claude Ultra（獨立方案、無級距）；啟動時 `ai_tools.init_schema` 會把舊申請單的
  「Claude Max · Max 20x」改成「Claude Ultra」（`RENAMED_PLAN_TIERS`，可重複執行，之後方案再改名也加在這裡）。
- VM 初步評估：需要安裝或不確定，或用途含程式開發、Computer Use、工作流程自動化、系統開發、其他，
  就標為「需要管理部進一步評估」。
- 審核完成前（草稿、待審核、待補件、審核中）申請人可修改（修改後重新送審）或永久刪除；到「已核准」、
  「待開通」為止都還能取消（保留處理紀錄）。
- 管理部審核（V1 起六種結果，見下方〈AI審核評估〉）：核准類需填實際核准方案、使用方式、VM 處理結果與核定席位；
  補件、暫緩、不核准要寫原因，可調整短期／長期。暫緩的案件可直接重新審核。
- 處理狀態（V3「請購開通」，`需求提報系統v3-請購開通.md`）：送出後「需求已送至管理部審核中」→ 核准後「管理部已核准」→
  買新的走「送審至請購需求單」→（請購需求單跑完）「帳號開通中」→「已結案」；配發既有帳號走「帳號分配中」→「已結案」。
  管理部已核准或請購中決定不開帳號，也可以直接結案。結案必填**結案內容**（申請人看得到，不可寫密碼）；
  從帳號開通中或帳號分配中結案時要填**實際啟用日**（帳號交付給同仁的日期）。改為請購、分配、開通中、結案時都通知申請人。
  結案＝申請流程完成：帳號已交付的結案案件照常評估、續訂提醒與指派人員，評估確認「終止使用」後才停止追蹤；
  沒有交付帳號就結案的不評估。舊案件的「管理部審核中」（原審核中）、「使用中」照舊可看可處理（使用中→已到期／已結案），
  不自動改成新狀態；舊的「待開通」顯示為「帳號開通中」。結案前申請人都可以取消。
- 補件對話：管理部留言後案件轉「待補件」，申請人回覆後回到「待審核」；每則可附一個檔案（PDF、Word、
  Excel、PowerPoint、PNG、JPG、TXT，10 MB 內）。
- 管理部列表：關鍵字、部門、方案、類型、VM、狀態、申請日期篩選，匯出目前結果 CSV
  （`/api/ai/export.csv`，開頭是 `=`、`+`、`-`、`@` 的內容會加上 `'`，避免試算表當成公式）。

和原系統不同的地方：

- 沒有自己的帳號、角色切換或 `REMOTE_USER`。身分與角色來自中央 IAM，審核的管理部就是 `request:admin`；
  姓名與部門取自 IAM，公司電子郵件預先帶入 IAM 的信箱，可修改。
- 不寄信。原本寄給申請人的通知改為站內通知（鈴鐺）與中央通知中心；送出、重新送審與申請人回覆補件時，
  通知所有 `request:admin`。管理部手動改狀態時，只有「待開通」「使用中」會通知申請人。
- 資料放在同一個 `data/requests.db` 的 `ai_*` 資料表（啟動時自動建立），補件附件放在
  `uploads/ai/<申請編號>/`，刪除申請時一起刪除。申請編號 `AI-年度-流水號` 不會重複使用。

## AI審核評估（企劃書 V1，`需求提報系統v1-AI審核評估.md`）

規則在 `ai_evaluations.py`（席位、日期、評估、排程）與 `ai_tools.py`（申請欄位、審核），提醒在 `evaluation_reminders.py`。

- **申請欄位**：新增必填「目前使用情形」（單選）、「付費方案申請原因」（複選，選「其他」要補充說明），「預期效益」改必填。
  以整體申請為單位，短期與長期共用。舊案件缺這些欄位照樣能看（明細顯示「舊案件未填」），重新編輯或送審時才要求補齊。
- **審核結果與處理狀態分開**：全數核准、部分核准、試行核准、補件、暫緩、不核准。全數核准的核定席位＝申請人數；
  部分／試行至少 1 席、不得高於申請人數，和申請人數不同時「核定說明」必填；試行要填試行起訖日與下次評估日期。
  補件、暫緩、不核准沒有有效席位。暫緩是獨立的處理狀態，申請人只能查看。歷次審核都保留，最新一次是目前結果。
  上線前已核准的舊案件，目前結果照實際紀錄顯示「核准」，**核定席位不推算**，由管理部在「席位與評估」補填一次。
- **實際授權人員**：管理部從中央 IAM 名單（`/api/client-users`，也就是在需求提報系統有角色的同仁）挑選，一席一人、
  不能超過核定席位、同一人不能占兩席；解除留下紀錄。IAM 名單取不到時明確提示稍後再試。申請人只看得到已指派人數。
- **評估排程**（日曆天，系統自動排定、改期或取消時都寫一筆「系統」紀錄，明細時間軸與操作後的提示框看得到）：
  試行核准用設定的評估日期；長期＝實際啟用日加 30 天首次評估、之後上一次評估完成日加 90 天（沒有實際啟用日就不排，
  清單標「待補資料」）；短期＝使用期間結束日評估一次；「延長觀察」用管理部重新設定的日期；「終止使用」要管理部確認
  已取消並解除全部授權人員後才停止追蹤（核定席位改為 0），決定繼續使用就照常排下一次。
  有訂閱到期日時另排續訂前評估：到期前 30 天，已知取消期限更早就用取消期限。異常評估由管理部手動建立。
  展延或轉長期用「調整使用期間／類型」，系統依新規則重排。
- **評估內容**：實際使用情形、額度或功能不足、未滿足需求、建議後續席位、評估結果、評估說明（申請人看得到）、
  內部備註（只有管理部）。增減席位先記成「待確認採購或取消」，管理部確認後才改目前核定席位；減少後的席位不能少於已指派人數。
- **提醒**：背景每 15 分鐘（`AI_EVALUATION_REMINDER_INTERVAL_SECONDS`）檢查一次，評估日前 7 天與逾期各提醒一次
  所有 `request:admin`：站內鈴鐺（`ai_admin_notices`）＋中央通知中心，不寄信。中央通知失敗會把原因記在那次評估上、
  下一輪再試（`external_ref` 固定，不會重複）。清單會持續標示「待評估」（評估日前 7 天內）與「逾期未評估」。
- **行程總覽**：評估日期、訂閱到期日、取消期限只同步給管理部（`calendar_sync.py`）；管理部名單取不到時那一輪整批不送，
  避免把管理部的行程誤刪。
- **管理清單**：申請／核定／指派人數、下次評估與「需要處理」標記（待評估、逾期未評估、即將續訂、需要席位調整、
  待補資料、建議終止使用），可依審核結果與需要處理篩選；CSV 也多了這些欄位。
- 資料表：`ai_applications` 新欄位（啟動時補上）、`ai_seat_assignments`、`ai_evaluations`、`ai_change_log`、
  `ai_admin_notices`／`ai_admin_notice_reads`。

## 匯出 PDF（企劃書 V2，`需求提報系統v2-PDF匯出.md`）

需求明細與 AI 申請明細上方都有「匯出 PDF」（`GET /api/requests/<id>/export.pdf`、`GET /api/ai/applications/<id>/export.pdf`）。
程式在 `pdf_export.py`。

- 權限和查看明細相同（PDF 內容直接用查看明細的資料組出來）：提報人只能匯出自己的，管理部全部；申請人的 AI 申請 PDF
  不含管理部內部備註、授權人員名單、訂閱日期。
- 內容：需求單＝基本資料、提報內容、附件清單、溝通紀錄、處理紀錄；AI 申請＝申請內容（含新欄位）、核定與席位、審核紀錄、
  評估結果、補件對話、處理歷程。附件本身不合併進 PDF。頁尾標示「示範科技內部資料」、編號、匯出人、匯出時間與頁碼；
  檔名 `<編號>-<匯出日期>.pdf`；長內容自動換頁。
- 用 reportlab（`requirements.txt`）產生並內嵌中文字型（只嵌入用到的字）。容器裝 `fonts-wqy-zenhei`；字型位置也可用
  `REQUEST_PDF_FONT` 指定。缺少 reportlab 或字型時回 503 並說明原因，畫面跳出提示，其他功能不受影響。

## 溝通紀錄

管理部在「管理部處理」填的說明、提報人的補件與回覆，都記在同一份溝通紀錄（`request_messages`），
明細頁依時間順序顯示；每則訊息的附件掛在該則訊息上（`attachments.message_id`），需求本身的附件
仍在「附件」區。

- 管理部填了新說明才會新增一則回覆；輸入框預設留空，留空儲存不會重複送出舊說明。
- 提報人要等管理部回覆過才能回覆（`POST /api/requests/<id>/replies`，文字與附件擇一或兩者皆有，
  文字上限 2000 字）；回覆不會改變需求狀態，並更新「最後更新」讓管理部在列表上看得到。
- 「待補資料」狀態維持原本的補件表單，補件說明與附件同樣進入溝通紀錄。
- 啟動時若資料庫還沒有溝通紀錄表，會把舊單裡管理部既有的說明轉成第一則訊息（只做一次）。

## 中央通知中心

需求提報系統會沿用 OAuth 的 `REQUEST_PORTAL_CLIENT_ID`／
`REQUEST_PORTAL_CLIENT_SECRET`，呼叫 central-iam 的 `POST /internal/notifications`：

- 同仁送出新需求時，通知所有 `request:admin`。
- 管理者退回補件、更新狀態或新增回覆時，通知原提報人。
- 提報人完成補件或回覆時，再通知所有 `request:admin`。

通知採背景重試，central-iam 暫時無法連線不會讓原本的提報或更新失敗。
`external_ref` 依需求、事件時間與收件人固定，避免網路逾時重送時出現重複通知。
中央通知的連結會帶 `/?request=<id>` 回到對應需求明細。

VM 更新時，確認根目錄 `.env` 的 `REQUEST_PORTAL_IAM_CLIENT_SECRET` 已設定，
且與 central-iam 已註冊的 `internal-request-portal` client secret 相同，再重建兩個服務：

```bash
sudo docker compose up -d --build central-iam internal-request-portal
sudo docker compose logs --tail=100 central-iam internal-request-portal
```

若尚未註冊 OAuth client，可先執行：

```bash
sudo docker compose exec central-iam python admin_cli.py register-request-portal
```

## 本機啟動與測試

先準備環境設定：

```bash
cp .env.example .env
set -a
. ./.env
set +a
python app.py
```

中央 IAM 與 OAuth client 可用後，開啟 `http://127.0.0.1:8004`。

```bash
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v
```

沒有安裝 reportlab（或找不到中文字型）時，實際產生 PDF 的 2 個測試會略過，其餘照跑；macOS 會用系統的 Arial Unicode。

## 附件開啟方式

後台點附件名稱時，PDF、圖片（PNG／JPG／GIF／WebP）與純文字（TXT／CSV／LOG／MD／JSON）會在新分頁
直接顯示，旁邊的「下載」可另存；Excel、Word、PowerPoint、ZIP 等瀏覽器無法直接顯示的檔案維持下載。

- 能否內嵌只看副檔名，Content-Type 由系統決定，不採用上傳者提供的值；HTML、SVG 等可執行腳本的
  格式一律下載，避免在系統網域內執行。
- 文字檔會統一轉成 UTF-8 顯示（支援 Excel 另存的 Big5 CSV）；超過 5 MB 或無法判斷編碼時改為下載。
- `GET /api/attachments/<id>?download=1` 可強制下載。

## 資料與備份

- SQLite：`data/requests.db`
- 附件：`uploads/<需求編號>/`

Compose 會把 `data/` 與 `uploads/` 掛載為主機目錄，更新映像不會清除資料。

### 每日備份（`request-backup` 服務）

`docker compose up -d` 會啟動 `request-backup` 服務，每天（預設 24 小時，`BACKUP_INTERVAL_SECONDS`；服務啟動時先做一次）
把 `requests.db` 與 `uploads/` 打包成 `request_data_<UTC 時間戳>.tar.gz`，存到 `./internal-request-portal/backups/`
（已加進 `.gitignore` 與 `.dockerignore`：備份檔含有真實需求與附件，不會進版本控制，也不會被打包進映像）。
超過保留天數（預設 14 天，`BACKUP_RETENTION_DAYS`）的舊備份自動刪除；**備份失敗就不會清舊備份**。

- **資料庫是一致的快照**：系統正在寫入時，直接複製 SQLite 檔可能是半寫入、打不開的；這裡用 SQLite 自己的備份 API 取快照，
  再跑 `PRAGMA integrity_check`，確認沒壞才放進壓縮包。資料庫與附件在同一個壓縮包裡，還原時 metadata 才不會跟實體檔案對不上。
- 壓縮包裡有 `requests.db`、`uploads/…` 與 `backup_info.json`（備份時間、資料庫大小、附件數量與大小、略過幾個）。
  備份當下剛好被刪掉或讀不到的個別附件會略過並記在 log（`docker compose logs request-backup`），不讓一個檔案擋住整份備份。
- 備份服務對 `data/` 與 `uploads/` 是**唯讀掛載**，程式只用標準庫，不連任何網路服務。
- 備份狀態（最新一份是什麼時候、多大、太久沒備份或比平常小很多）看資料庫總覽的「檔案與備份」頁。
- 手動備份一次：`docker compose run --rm request-backup python backup.py --once`。

備份檔只留在同一台機器上，只能防「資料壞掉、誤刪」，防不了「整台機器壞掉或遺失」。正式上線後建議額外把
`internal-request-portal/backups/` 定期同步到別的地方（外接硬碟、公司內部的備份伺服器都可以），這部分目前還沒做。

### 還原

還原會用備份覆蓋目前的資料庫與**同名**的附件（備份之後才新增的附件不會被刪）。目前的資料庫不會被直接刪掉，
而是改名成 `requests.db.before-restore-<時間>` 留下來，萬一還原錯了還救得回來；備份裡的資料庫沒通過完整性檢查、
或壓縮包裡有不認得的路徑時，什麼都不會動。步驟：

```bash
docker compose stop internal-request-portal      # 先停掉，避免還原時系統還在寫入
ls internal-request-portal/backups               # 選一份備份
docker compose run --rm request-restore python backup.py --restore /backups/request_data_<時間戳>.tar.gz
docker compose start internal-request-portal
```

`request-restore` 是只在還原時才用的服務（`profiles: ["restore"]`，`docker compose up` 不會啟動它）：資料與附件資料夾可寫，
備份資料夾唯讀。執行後會要你輸入 `yes` 才開始。

附件 request body 預設上限為 50 MB，可用 `REQUEST_SYSTEM_MAX_BODY_MB` 調整；Nginx 的
`client_max_body_size` 必須大於或等於此值。
