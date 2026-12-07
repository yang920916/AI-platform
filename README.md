# 企業內部 AI 整合平台 — 作品集

> **English summary.** A self-hosted AI platform I designed and built for a mid-sized company (Jul–Dec 2026). It unifies 12 internal web systems behind a central OAuth 2.0 / PKCE identity provider, and adds on-premise AI services: meeting transcription with phonetic ASR-error correction, a retrieval-augmented knowledge base with hybrid (vector + BM25-style) search, and an employee assistant that answers only from cited sources and self-checks each claim. ~120k lines of Python/JS/SQL, 2,100+ automated tests, deployed with Docker Compose on the company's own servers. This repository contains the complete source code, anonymized (company name, domains, internal addresses, people, branding and data removed or replaced), plus a guided tour of five representative modules.

這是我在某公司任職期間，規劃、開發並部署上線的內部 AI 平台。

本 repo 包含**匿名化後的完整程式碼**（公司名稱、網域、內部位址、人員資料、商標與實際資料都已移除或換成虛構內容）。建議先看下面的〈精選程式碼〉導覽。

---

## 數字一覽

| 項目 | 規模 |
| --- | --- |
| 開發期間 | 2026-07 ～ 2026-12（約 4 個月），持續迭代中 |
| 子系統 | 12 個（中央登入＋ 11 個業務／AI 系統），外加 1 個以單一登入整合的既有系統 |
| 程式碼 | 約 12 萬行 Python／JavaScript／SQL（不含測試） |
| 自動化測試 | 2,100 個以上的測試案例，含連真實 PostgreSQL 的整合測試 |
| 版本紀錄 | 原始私有 repo 有 557 個 commit，其中 550 個由我提交（本 repo 為匿名化後的單一快照，不含歷史） |
| 部署 | Docker Compose（約 27 個服務，含各系統的 migration 與備份）＋ Nginx，部署在公司內網主機 |

**技術**：Python 3.11、FastAPI、PostgreSQL 16、React／TypeScript（EduTrack 前端）、原生 JavaScript（其餘前端）、Docker Compose、Nginx、OAuth 2.0／OIDC＋PKCE、JWT、Server-Sent Events；地端 AI 使用 Ollama 相容 API 呼叫本地大型語言模型（Qwen3 系列）、Faster-Whisper／Breeze ASR 語音辨識與文字向量模型。

---

## 系統架構

```mermaid
flowchart TB
    U["員工瀏覽器"] --> N["Nginx 反向代理"]
    N --> IAM["中央 IAM<br/>單一登入・角色授權・入口首頁"]

    IAM -- "OAuth 2.0 + PKCE" --> APPS
    subgraph APPS["業務子系統（各自獨立部署、獨立資料庫 schema）"]
        direction LR
        MEET["AI 會議紀錄"]
        RAG["RAG 知識庫"]
        ASSIST["員工 AI 助理"]
        TODO["管理部工作看板<br/>＋ AI 月報草稿"]
        OTHER["需求提報・教育訓練時數・<br/>行銷專案・去識別化・<br/>資料庫總覽・額度監控"]
    end

    MEET -- "查詢（代表使用者身分）" --> RAG
    ASSIST -- "查詢（代表使用者身分）" --> RAG
    TODO -- "推送知識" --> RAG

    APPS -- "API Key" --> GW["運算中心 Gateway<br/>依優先權與機密等級排程"]
    GW --> GPU["GPU 節點<br/>LLM・語音辨識・向量模型"]

    APPS --- PG[("PostgreSQL<br/>每個系統一個 schema<br/>＋ 最小權限帳號")]
```

設計上的幾個決定：

- **登入只有一個地方**。所有子系統都透過中央 IAM 以 OAuth 2.0 Authorization Code ＋ PKCE 登入，子系統不保存密碼、也不自己管帳號與角色；角色在每次登入時由 IAM 的 claims 覆寫，停權或強制登出在中央做一次就全部生效。
- **子系統彼此平行、互不依賴**。每個系統有自己的容器、資料庫 schema、最小權限的資料庫帳號與 migration 流程；一個系統維護中不影響其他系統。
- **AI 全部在地端**。所有 LLM、語音辨識、向量請求都經過自建的運算中心 Gateway，依優先權與資料機密等級排程到公司自己的 GPU 節點，資料不出公司。
- **系統之間查資料時，用「使用者本人的身分」**。例如 AI 助理查知識庫時，是代表提問的那位員工去查，所以員工只會看到自己有權限看的內容，不會因為經過助理就被繞過權限。

更詳細的資料流與登入流程圖在 [docs/architecture.md](docs/architecture.md)。

---

## 子系統一覽

| 子系統 | 解決的問題 | 技術重點 |
| --- | --- | --- |
| **中央 IAM** | 十多個系統各自登入、各自管帳號 | OAuth 2.0／OIDC ＋ PKCE、scrypt 密碼雜湊、Session 撤銷、登入失敗鎖定、稽核紀錄、部門組織樹 |
| **AI 會議紀錄** | 會議錄音整理耗時，語音辨識常把專有名詞聽錯 | 語音辨識 → 逐字稿清洗 → 分段抽取 → 議題聚類 → 正式紀錄；用**發音比對**找出被聽錯的專有名詞 |
| **RAG 知識庫** | 公司文件散落，AI 回答需要可靠來源 | 依章節結構切塊、向量＋關鍵字混合檢索、版本化索引與向量快取、依部門控管權限 |
| **員工 AI 助理** | 員工問內部規定找不到人問 | 只依知識庫回答並附出處；回答後逐句自我查核，找不到依據的句子會標註提醒 |
| **管理部工作看板** | 管理部工作紀錄與每月報告 | 看板式卡片、通知與 @提及；依卡片歷史以 LLM 產生**月報草稿**，定稿再推送進知識庫 |
| **運算中心** | 多個系統搶同一批 GPU | API Gateway、依優先權／機密分級／模型能力派送、節點管理、即時日誌 |
| **資料庫總覽** | 管理者看不到各系統資料長什麼樣 | 結構與關聯圖、成長趨勢；**敏感欄位在資料庫層與程式層雙重遮罩** |
| 需求提報 | 內部系統需求沒有正式管道 | 提報、補件、審核、排程，並同步到工作看板 |
| 教育訓練時數 | 紙本申報與人工統計 | 逐筆申報與佐證上傳、部分認可、審核軌跡、報表匯出 |
| 行銷專案管理 | 專案時程與人力配置 | 時間軸、任務進度、人力與職掌 |
| 去識別化 | 個資要先處理才能給 AI | 個資辨識、遮罩與替換 |
| 額度監控 | 付費 AI 工具額度不透明 | 個人與全公司額度總覽、快用完提醒 |

---

## 精選程式碼

[`showcase/`](showcase/) 挑了五個我認為最能代表設計思考的模組，每個都有導覽說明：解決什麼問題、為什麼這樣設計、可以從哪個函式開始看，並連結到完整程式碼裡的實際檔案。其中純邏輯的部分附有不需要資料庫的單元測試，可以直接執行。

| | 模組 | 看點 |
| --- | --- | --- |
| 1 | [單一登入：OAuth 2.0 ＋ PKCE](showcase/01-sso-oauth-pkce/) | 授權碼流程、PKCE 驗證、JWT 簽章、Session 撤銷、Redirect URI 檢查 |
| 2 | [RAG 混合檢索](showcase/02-rag-hybrid-retrieval/) | 依中文章節結構切塊、BM25 變體處理型號／料號、版本化索引 |
| 3 | [有依據的 AI 助理](showcase/03-grounded-assistant/) | 四種回答狀態、提示注入防護、逐句自我查核、品質回放評估 |
| 4 | [會議語音辨識錯字校正](showcase/04-meeting-asr-correction/) | 中文拼音＋英文子音骨架的發音比對、「完全確定才自動改」 |
| 5 | [資料治理：敏感欄位遮罩](showcase/05-data-governance/) | 欄位層級權限、雙層防護、migration checksum |

執行單元測試（不需要 Docker 或資料庫）：

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest showcase
```

---

## 目錄結構

```text
├── central-iam/               中央 IAM：OAuth 2.0／PKCE、角色授權、入口首頁、行事曆與通知
├── meeting-system/            AI 會議紀錄：語音辨識、逐字稿清洗、發音比對校正、會議紀錄生成
├── rag-system/                RAG 知識庫：切塊、混合檢索、版本化索引、權限
├── assistant-system/          員工 AI 助理：有依據的問答、逐句自我查核、品質回放
├── todo-system/               管理部工作看板：卡片、通知、月報草稿、知識庫學習
├── compute-center/            運算中心：AI Gateway、排程、GPU 節點管理
├── db-overview-system/        資料庫總覽：結構與關聯圖、敏感欄位遮罩
├── internal-request-portal/   需求提報系統
├── edutrack-system/           教育訓練時數管理（FastAPI ＋ React／TypeScript）
├── mk-dashboard-system/       行銷專案管理平台
├── pii-system/                個資去識別化
├── token-tracker/             付費 AI 工具額度監控
├── database/                  共用 PostgreSQL 的 schema、migration 與備份
├── deploy/nginx/              Nginx 反向代理設定
├── tests/                     跨系統整合測試（連真實 PostgreSQL）
├── scripts/                   開發環境與啟動腳本
├── compose.yaml               整個平台唯一的 Docker Compose 入口
├── docs/                      架構說明、部署手冊、新增子系統指南
└── showcase/                  精選程式碼導覽與單元測試
```

---

## 技術上比較有挑戰的地方

**1. 語音辨識把專有名詞聽錯，但不能讓 AI 亂改。**
會議錄音裡「SQL」常被辨識成「SEQUEL」、人名被聽成同音字。直接交給 LLM 修正，它會「順手」改掉原本正確的內容。我的做法是把修正拆成兩層：先用發音比對（中文比無聲調拼音並容許台灣華語常見的 zh/z、in/ing 混淆；英文比去掉母音的子音骨架）找出「唸起來像知識庫詞彙」的片段；只有使用者事先登錄過的誤聽別名才自動修正，其他一律只當提示，並在結果頁列出改了什麼。→ [showcase/04](showcase/04-meeting-asr-correction/)

**2. 向量檢索抓不到型號與料號。**
問「PX200 保固幾年」時，語意相近的可能是別款產品的保固條款。我在向量分數之外加上一個可解釋的詞彙分數（BM25 變體，中文用雙字組切詞，並把「請問」「是什麼」這類發問字眼當分隔），完整命中型號時再加分。另外長文件依「一、」「（一）」這類中文章節結構切塊，每段前面帶上「文件標題 › 章節」，讓單看內文語意不完整的段落也能被找到。→ [showcase/02](showcase/02-rag-hybrid-retrieval/)

**3. 讓 AI 助理「不知道就說不知道」。**
助理的回答分成四種狀態（有依據、知識庫沒有而用常識補充並標明、管理者關閉常識補充時只回報查不到、知識庫暫時無法使用）。深入模式下，回答完成後由程式把回答切成句子、編號，再請模型逐句判斷資料裡有沒有依據，找不到的句子後面加上提醒。任何一步失敗都只是略過檢查，不會亂標。另外做了「品質回放」工具，用同一批問題比較快答與深入模式的狀態、出處與回應時間。→ [showcase/03](showcase/03-grounded-assistant/)

**4. 管理者也不該看得到密碼雜湊和員工的私人對話。**
資料庫總覽讓管理者瀏覽各系統資料表，但敏感欄位必須遮罩。我把遮罩政策寫成單一來源，同時套用在兩層：資料庫層只授予唯讀帳號「非敏感欄位」的欄位層級 SELECT；程式層即使權限被設錯也不查詢這些欄位。欄位名稱看起來敏感的新欄位預設遮罩，要放行必須登錄理由。→ [showcase/05](showcase/05-data-governance/)

**5. 十多個系統要能安全地一起演進。**
每個系統有自己的 migration 管線，已套用的 migration 以 SHA-256 checksum 鎖住，被修改就拒絕部署；新功能（寄信、跨系統同步、外部整合）一律預設關閉，分階段打開；整合測試一律呼叫真正的函式、連真正的資料庫，因為我發現在測試裡「重寫一份邏輯」會漏掉只在實際 SQL 才出現的錯誤。

---

## 工作方法

- **先寫企劃書，再寫程式。** 每個新功能先寫產品層級的企劃書（背景、目標、使用流程、風險、分期、驗證方式、待確認問題），以 `V#-S#-##` 編號拆成可勾選的小事項，放在工作看板上追蹤；做完、測過、推送才算完成。
- **使用者能看到 AI 做了什麼。** 這是我在整個專案裡最堅持的原則：AI 只在完全確定時自動修改，不確定的只提醒；每一個自動修改都列給使用者看。
- **預設關閉、分階段上線。** 會影響外部或其他系統的功能先關著，驗證後才打開。
- **開發工具。** 開發過程大量使用 AI 程式助理（Claude Code、OpenAI Codex）協助撰寫與修改程式碼；系統拆分與架構、權限與資料設計、企劃書、需求確認、驗收測試與部署維運由我負責。這段經驗也讓我開始思考「人和 AI 協作開發時，怎麼讓 AI 的修改可驗證、可追蹤」。

---

## 從這個專案延伸的研究興趣

1. **檢索增強生成（RAG）的可信度**：怎麼量測並降低回答中沒有依據的句子；逐句自我查核本身也會看走眼，要怎麼評估它的準確率。
2. **台灣華語與中英夾雜的語音辨識後處理**：發音比對目前是規則式的，能否結合領域知識庫與語言模型，做出可解釋、低誤改率的錯字校正。
3. **企業資料治理與 AI 的權限邊界**：AI 代理代表使用者存取多個系統時，怎麼保證權限不被放大。

---

## 關於這個 repo

- **匿名化**：公司名稱、網域與電子郵件、內部主機與位址、員工姓名與聯絡資料、商標與圖片都已移除或換成虛構內容（例如把原本的公司名稱換成「示範」、網域換成 `corp.example`）。沒有任何金鑰、`.env` 或實際資料；設定檔只保留 `.env.example` 範本。這是單一快照，不含原始的 commit 歷史。
- **已移除、所以相關功能無法直接執行的部分**：公司的報表與會議紀錄 Word／Excel 範本（EduTrack 報表匯出、會議紀錄 Word 匯出會因缺少範本而無法使用）、與公司內部 ERP／MIS 資料庫的整合說明、內部交接文件與企劃書。
- **怎麼跑**：單元測試如上，不需要任何服務。完整平台需要 Docker Compose、PostgreSQL 與一台提供 Ollama 相容 API 的 AI 服務，步驟見 [docs/deployment.md](docs/deployment.md)；跨系統整合測試（`tests/run_tests.py`、各系統的 `tests/`）需要連 PostgreSQL。這份匿名化快照我只在沒有資料庫的環境下驗證過程式可編譯、設定檔可解析、不需資料庫的單元測試與匿名化之前的結果一致，**沒有重新跑過完整的整合測試**。
- 程式碼僅供審閱，著作權屬原所屬單位，未授權重製或商業使用（見 [NOTICE](NOTICE)）。
