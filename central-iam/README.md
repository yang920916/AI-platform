# Central IAM MVP

此資料夾是獨立的中央帳號驗證服務。會議系統與未來其他系統都只透過 OAuth 2.0 Authorization Code Flow、PKCE 與 OIDC 風格端點登入，不在應用系統保存使用者密碼。

## 本機啟動

資料庫已改為 PostgreSQL（見 `database/migrations/0001_init.sql`），不再使用 SQLite。啟動前先確認：

1. `enterprise-ai-platform` 根目錄 `.env` 已設定三組不同的資料庫密碼；只從根目錄執行 `sudo docker compose up -d`，會一次啟動所有系統、等待 PostgreSQL 並套用 migration。
2. `.env`（複製自 `.env.example`）裡的 `DATABASE_URL` 指向正確的帳號密碼，例如：
   ```
   DATABASE_URL=postgresql://central_iam_svc:<密碼>@127.0.0.1:5432/platform
   ```

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python admin_cli.py bootstrap-demo
uvicorn app:app --host 127.0.0.1 --port 8000
```

## 建立帳號

自行註冊已停用，所有帳號統一由最高級管理者在「系統管理 → 帳號管理」
建立，或由伺服器管理員使用 `admin_cli.py create-user` 建立。直接存取
`/register` 只會顯示請聯絡管理員，POST 請求也會被拒絕。

中央 IAM 登出且未指定已註冊的回跳網址時，會回到中央登入頁。

登入中央平台後會先進入系統總覽。使用者可在「個人設定」修改顯示名稱，並上傳最大 2 MB 的 JPG、PNG 或 WebP 照片作為圓形大頭照。照片預設存放於 `central-iam/data/avatars/`，不納入 Git；正式環境可用 `IAM_AVATAR_DIR` 指向持久化儲存空間。

「密碼與登入安全」提供修改密碼、登出所有裝置及最近 20 筆登入紀錄。修改密碼與登出所有裝置都會撤銷該帳號目前所有中央 IAM Session；登入紀錄包含時間、應用系統、成功或失敗及來源位址。

## 行事曆／備忘第一階段

事件建立者是唯一主要負責人，可加入協助者與關注者。事件狀態固定為
「進行中、已完成、取消」，並可設定到期日及提前 0～365 天提醒；到期日
當天與提前提醒都會出現在系統總覽的中央通知中心。協助者與關注者即使在
私人事件中也能查看內容並收到提醒，但只有主要負責人或 IAM 管理者能修改
及刪除。「其他可查看對象」只決定是否再開放給部門或全公司瀏覽；這些額外
瀏覽者不會收到通知，因此不會和協助者／關注者的角色混淆。

「相關資訊」可混合輸入說明、備註與網址，系統會自動抽出最多 10 個
http/https 網址並在檢視時轉成可點擊連結。每筆事件另可保存最多 5 個常用辦公格式附件；
附件單檔上限 10 MB，下載時一律以附件形式回傳。檔案預設放在
`central-iam/data/calendar_attachments/`（已排除於 Git），正式環境可用
`IAM_CALENDAR_ATTACHMENT_DIR` 指向持久化儲存空間。

通知中心的「清除」採軟清除：使用者清除後不再看到該通知，但需要回覆的
通知紀錄仍會保留供來源系統查詢，行事曆輪詢也不會立刻重建同一則提醒。

帳號建立後的系統權限由管理者個別授予：

```bash
python admin_cli.py grant <帳號> meeting-system meeting:user
```

## 員工電子郵件與忘記密碼

最高級管理者可在「帳號管理 → 更新員工檔案」匯入 IT 提供的工號－公司信箱
對照表（同一份名單也可一併更新姓名、部門、身份，或改用「逐筆補齊」直接在
畫面上補空白欄位）；員工只能在個人設定檢視，不能自行修改。登入資訊與
`/userinfo`、ID token 與 `/api/client-users` 人員同步都固定提供 `email`
欄位給已授權的子系統；尚未登記信箱的帳號則回傳 `null`。

使用者在 `/forgot-password` 提出申請後，仍須由最高級管理者核對身分並在
帳號管理頁核准。寄信功能啟用、員工與核准者皆有信箱時，30 分鐘的一次性
重設連結會透過 SMTP 直接寄給員工，管理者畫面不顯示連結；前置條件不符或
寄送失敗時，會退回由管理者親自交付連結。重設完成後所有既有 Session 都會
撤銷，並寄出密碼已變更通知。

寄信預設關閉。IT 確認 Domino／SMTP 的主機、連接埠、加密、驗證與寄件者
政策後，在 `.env` 設定 `IAM_SMTP_*`、`IAM_MAIL_SENDER_MODE`，最後才將
`IAM_MAIL_ENABLED=true`。完整變數與安全預設值見 `.env.example`。

工程師仍可在緊急情況使用 CLI：

```bash
python admin_cli.py set-user-email <帳號> <電子郵件>
python admin_cli.py create-reset-link <帳號>
```

開發測試帳號：

| 用途 | 帳號 | 密碼 | 角色 |
|---|---|---|---|
| 一般使用者 | `meeting_user` | `UserDemo!2026` | `meeting:user` |
| 管理者 | `meeting_admin` | `AdminDemo!2026` | `meeting:user`, `meeting:admin` |

測試帳號及 Client Secret 只能用於本機開發，正式環境必須更換。

## 新增其他系統

```bash
python admin_cli.py create-client inventory-system "面試人才庫" <client-secret> https://inventory.example.com/auth/callback
python admin_cli.py grant <username> inventory-system inventory:user
```

中央 IAM 的帳號只保存一次；各系統透過 `client_id` 與角色區分權限。

## 網頁版帳號管理（給非技術人員用）

中央平台自己也被視為一個 client（`central-iam`），有三種對應到管理入口的角色：

| 角色 | 說明 | 可以做的事 |
|---|---|---|
| `iam:super_admin` | 最高級管理者 | 檢視所有帳號、建立新帳號、停用帳號、指派/移除任何系統的權限 |
| `iam:admin` | 管理者 | 只能查看稽核紀錄（登入、註冊、帳號管理、權限異動） |
| （無此角色） | 一般使用者 | 只看得到自己有權限的應用系統，看不到「系統管理」入口 |

`iam:super_admin` 自動涵蓋 `iam:admin` 的權限（可以看稽核紀錄），兩者是分開授予、不互相包含的角色。

第一次要開通某人的最高級管理者權限時，因為網頁本身還沒有人能用，需要用 CLI 授予：

```bash
python admin_cli.py grant <帳號> central-iam iam:super_admin
```

之後這位使用者登入中央平台，`/portal` 會多出「系統管理」卡片，可以直接在網頁上：

- `/admin/users`：帳號清單、建立新帳號、停用／啟用
- `/admin/users/<id>/roles`：指派或移除任一系統的角色
- `/admin/audit`：最近 200 筆稽核紀錄

安全限制（後端強制，不只是介面隱藏）：

- 沒有 `iam:super_admin` 或 `iam:admin` 的使用者，直接打網址也會被擋（未登入導向 `/login`，登入但沒權限回 403）。
- 最高級管理者不能停用自己的帳號，也不能移除自己的 `iam:super_admin` 角色，避免不小心讓所有人都失去管理入口。
- 停用帳號或移除權限時，會立即撤銷該帳號目前所有中央 IAM Session，不用等 Session 自然過期。
- 每一次建立帳號、停用/啟用、指派/移除權限都會寫入稽核紀錄。

`bootstrap-demo` 已經把 `meeting_admin` 加上 `iam:super_admin`，本機測試可以直接用這組帳號登入查看管理介面。

## MVP 安全界線

- 密碼使用 `scrypt` 加鹽雜湊。
- 授權碼為一次性且 120 秒到期。
- 強制 PKCE S256。
- Token 預設 10 分鐘到期。
- Session Cookie 使用 HttpOnly 與 SameSite=Lax。
- 登入失敗次數限制：同一帳號在 `IAM_LOGIN_LOCKOUT_WINDOW_SECONDS`（預設 900 秒 = 15 分鐘）內累積 `IAM_LOGIN_LOCKOUT_MAX_ATTEMPTS`（預設 5 次）失敗登入，會直接擋下後續嘗試（回傳 429），不再驗證密碼，避免暴力破解；鎖定會在時間窗過去後自動解除，不需要管理者手動解鎖。判斷依據是 `iam.audit_logs` 裡既有的登入紀錄，被擋下的嘗試本身記成另一種事件（`login_blocked`），不會疊加進同一個計數，鎖定不會被攻擊者自己的重試延長。密碼錯誤時的訊息會附上「還剩 N 次嘗試機會」，N 隨每次失敗遞減，到 0 之後下一次嘗試（不論密碼是否正確）就會被擋下。
- 正式環境必須使用 HTTPS、強隨機密鑰、集中式秘密管理、高可用資料庫、MFA 與成熟 IdP（如 Keycloak）。
- 此 MVP 的 HS256 Token 只由 IAM 自行驗證；應用系統透過 `/userinfo` 取得身分，避免散發簽章密鑰。
