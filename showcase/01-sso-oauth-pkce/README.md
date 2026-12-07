# 01　單一登入：OAuth 2.0 ＋ PKCE

## 問題

公司有十多個內部系統，原本各自有帳號密碼。員工要記很多組密碼，離職時要到每個系統各刪一次，管理者也無法一眼看出誰能進哪個系統。

## 設計

自己實作一個精簡的身分提供者（Identity Provider），所有子系統以 OAuth 2.0 Authorization Code ＋ PKCE 登入：

- **子系統不碰密碼**：只拿到短時效、只能用一次的授權碼，再用 `code_verifier` 換 ID Token。
- **PKCE 只接受 S256**：即使授權碼在轉址途中被攔截，沒有原始的 verifier 也換不到 token。
- **角色集中管理**：ID Token 的 claims 帶角色與部門路徑，子系統每次登入都用它覆寫本地角色。
- **Session 可撤銷**：Session token 只存雜湊；支援閒置逾時、單一裝置登入、強制登出所有裝置。
- **防暴力破解**：一段時間內失敗次數過多會暫時鎖定，登入事件寫入稽核紀錄。

流程圖見 [docs/architecture.md](../../docs/architecture.md#2-單一登入流程oauth-20-authorization-code--pkce)。

## 檔案

| 檔案 | 內容 |
| --- | --- |
| [`central-iam/routes/oauth.py`](../../central-iam/routes/oauth.py) | `/authorize`、`/login`、`/token`、`/userinfo`、`/logout` 與 OIDC discovery |
| [`central-iam/iam/oauth_clients.py`](../../central-iam/iam/oauth_clients.py) | 授權參數驗證、Redirect URI 比對（含 localhost／127.0.0.1 視為同一主機）、授權碼發放 |
| [`central-iam/iam/security.py`](../../central-iam/iam/security.py) | scrypt 密碼雜湊、HS256 JWT 簽章與驗證、表單 CSRF token |
| [`central-iam/iam/session.py`](../../central-iam/iam/session.py) | 從 Cookie 找出使用者（只比對 token 雜湊）、閒置逾時、系統存取權檢查 |

## 值得看的地方

- `oauth.py` 的 `token()`：client secret 與 `SHA256(code_verifier)` 都用常數時間比較；授權碼的「標記為已使用」寫成帶 `used_at IS NULL` 條件的 UPDATE，兩個並發請求重放同一個授權碼時只有一個會成功（註解裡記錄了這個競爭條件的分析）。
- `security.py` 的 `verify_password()`：雜湊字串自帶演算法與參數，日後調整 scrypt 成本不會讓舊密碼失效。
- `oauth.py` 的 `valid_post_logout_redirect()`：登出後的轉址只接受站內路徑或已登記系統的主機（拒絕 `//evil.com` 這類寫法），避免開放轉址（open redirect）。

> 這部分的測試是 `tests/run_tests.py` 與 `central-iam/tests/`，需要 PostgreSQL，不在單元測試範圍內。
