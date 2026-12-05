# 系統架構

## 1. 部署形態

整個平台由一個 Docker Compose 檔案描述，部署在公司內網主機：

- **一個 PostgreSQL**，每個子系統一個 schema，各用自己的最小權限帳號。Compose 會等資料庫健康、套用尚未執行的 migration，再依健康檢查啟動各應用。
- **每個子系統一個容器**，加上各自的 migration 容器；備份與還原也是獨立的一次性服務。
- **Nginx** 是對外入口，負責各子系統的反向代理與路由。
- **運算中心 Gateway** 是所有 AI 請求的唯一出口，後面接公司自己的 GPU 節點。

容器之間用 Compose 私有網路與服務名稱互連，不依賴主機上的絕對路徑；換一台主機只要 `git pull && docker compose up -d --build`。

## 2. 單一登入流程（OAuth 2.0 Authorization Code ＋ PKCE）

```mermaid
sequenceDiagram
    autonumber
    participant B as 瀏覽器
    participant S as 子系統
    participant I as 中央 IAM

    B->>S: 開啟子系統
    S->>S: 產生 code_verifier，計算 code_challenge = SHA256(verifier)
    S-->>B: 302 轉到 IAM /authorize（帶 code_challenge、state）
    B->>I: /authorize
    I->>I: 檢查 client、Redirect URI、使用者是否有這個系統的權限
    I-->>B: 302 回子系統（帶一次性 authorization code）
    B->>S: /callback?code=…&state=…
    S->>I: POST /token（code ＋ code_verifier ＋ client secret）
    I->>I: 驗證 SHA256(verifier) == challenge、code 未過期未使用
    I-->>S: ID Token（JWT，含角色與部門路徑）
    S->>S: 依 claims 覆寫本地角色，建立 Session
```

重點：

- 子系統不保存密碼，也不管理帳號與角色；角色每次登入都由 IAM 的 claims 覆寫。
- 授權碼只能用一次、時效很短，並綁定 Redirect URI 與 PKCE challenge。
- 授權碼的「標記為已使用」是一個帶 `used_at IS NULL` 條件的 UPDATE，兩個並發請求拿同一個授權碼時只有一個會成功。
- 中央可以撤銷 Session、強制登出、設定單一裝置登入；登入失敗次數過多會暫時鎖定。
- 子系統可以被設為「維護中」，入口首頁會把卡片灰化並顯示說明頁。

## 3. 知識庫的資料流

```mermaid
flowchart LR
    subgraph SRC["來源"]
        DOC["上傳的文件<br/>PDF・Word・Markdown"]
        MEET["會議系統的<br/>知識詞條"]
        TODO["工作看板的<br/>定稿月報"]
    end
    DOC --> SNAP
    MEET -- "快照推送" --> SNAP
    TODO -- "快照推送" --> SNAP
    SNAP["快照服務<br/>驗證 manifest 雜湊・依章節切塊"] --> EMB["向量計算<br/>（相同內容命中快取）"]
    EMB --> GEN["新的索引世代<br/>完成後才切換成 active"]
    GEN --> Q["查詢服務<br/>向量分數 ＋ 詞彙分數"]
    Q --> A["AI 助理"]
    Q --> M["會議紀錄生成"]
```

- **快照是冪等的**：同一個世代、同一個雜湊再送一次不會重算；內容沒變的段落直接用向量快取。
- **世代切換是原子的**：新的索引完全算好才切換，查詢不會看到半套資料；中途失敗可以從斷點繼續。
- **權限跟著使用者走**：其他系統查知識庫時帶的是使用者本人的身分聲明，知識庫依使用者的部門與授權過濾。

## 4. AI 請求的排程

所有子系統用各自的 API Key 呼叫運算中心 Gateway。Gateway 依請求的優先權、機密分級與所需的模型能力，把請求派給合適的 GPU 節點，並提供佇列與節點狀態的即時管理介面。各子系統也有自己的使用者層級排隊（同一個人同時只能跑有限數量的工作），避免單一使用者佔滿資源。

## 5. 資料治理

- 每個系統的資料庫帳號只拿得到自己的 schema。
- 跨系統的資料只透過 API 交換，不直接讀別人的資料表（唯一的例外是下面的資料庫總覽，而且只用唯讀帳號）。
- 資料庫總覽使用專用唯讀帳號，敏感欄位在資料庫層就拒絕讀取（見 [showcase/05](../showcase/05-data-governance/)），每次查看資料內容都留紀錄。
- 會寄信、會寫回外部系統的功能，預設全部關閉。
