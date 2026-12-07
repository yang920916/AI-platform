<div align="center">

<img src="docs/assets/hero.svg" alt="企業內部 AI 整合平台：一個登入，十二個子系統，AI 跑在自己的機器上" width="100%">

<br>

![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![Docker](https://img.shields.io/badge/Docker_Compose-2496ED?logo=docker&logoColor=white)
![OAuth](https://img.shields.io/badge/OAuth_2.0-PKCE-EB5424)

[簡介](#簡介) · [系統全貌](#系統全貌) · [子系統](#子系統) · [技術問題](#幾個值得說的技術問題) · [程式碼導覽](#從哪裡開始看) · [開發方式](#開發方式) · [研究方向](#想繼續研究的方向)

</div>

> **In English:** Twelve internal web systems that I planned, built and deployed at a company in 2026. They share one single sign-on (OAuth 2.0 with PKCE) and run AI features on the company's own servers: a meeting-minutes pipeline with speech-recognition error correction, a knowledge base with hybrid search, and an assistant that cites its sources. This repository has the full source code, anonymized.

## 簡介

這是我在某公司任職期間規劃、開發並部署上線的內部平台。

公司原本有好幾套系統，各自要登入、各自管帳號，資料也散在不同地方。內部文件和會議錄音又不適合丟到外部的 AI 服務。所以我把它們整理成同一個平台：員工登入一次就能進到所有系統，會議紀錄、知識庫問答、月報草稿這些 AI 功能，則全部跑在公司自己的機器上。

平台從 2026 年 7 月開始做，目前有 12 個子系統，在公司內網用 Docker Compose 運作。原始的 repo 有 557 個 commit，其中 550 個是我提交的。

<table align="center">
  <tr>
    <td align="center" width="25%"><h2>12</h2>個子系統</td>
    <td align="center" width="25%"><h2>約 12 萬</h2>行程式碼（不含測試）</td>
    <td align="center" width="25%"><h2>2,100+</h2>個自動化測試案例</td>
    <td align="center" width="25%"><h2>約 4 個月</h2>2026 年 7 月到 12 月</td>
  </tr>
</table>

後端是 Python 3.11 和 FastAPI，資料庫是 PostgreSQL 16。前端大部分用原生 JavaScript，教育訓練時數系統用 React 和 TypeScript。登入採 OAuth 2.0／OIDC 加 PKCE。AI 的部分透過 Ollama 相容的 API 呼叫本地的大型語言模型（Qwen3 系列），語音辨識用 Faster-Whisper 和 Breeze ASR，知識庫另外用文字向量模型。

## 系統全貌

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

整個架構是照下面四個想法設計的。

1. 登入只做一次。所有子系統都向中央 IAM 登入，自己不存密碼，也不管帳號和角色。角色在每次登入時由 IAM 回傳的資料覆寫，所以停權或強制登出，在中央做一次全部系統就生效。
2. 子系統彼此獨立。每個系統有自己的容器、資料庫 schema、只有最小權限的資料庫帳號和 migration，一個系統維護中不會拖累其他系統。
3. AI 全部在公司內部。所有語言模型、語音辨識和向量的請求，都先到自己做的運算中心 Gateway，再依優先權和資料機密程度分到公司的 GPU 節點，資料不會離開公司。
4. 系統之間查資料，用使用者本人的身分。例如員工問 AI 助理問題時，助理是代表這位員工去查知識庫，所以他只會看到自己本來就有權限看的內容，不會因為經過助理而多看到什麼。

登入流程和知識庫的資料流有比較詳細的圖，放在 [docs/architecture.md](docs/architecture.md)。

## 子系統

| 系統 | 要解決的問題 | 做了什麼 |
| --- | --- | --- |
| 中央 IAM | 十幾個系統各自登入、各自管帳號 | OAuth 2.0／OIDC 加 PKCE、scrypt 密碼雜湊、可撤銷的 Session、登入失敗鎖定、稽核紀錄、部門組織樹 |
| AI 會議紀錄 | 會議錄音整理很花時間，專有名詞又常被聽錯 | 語音辨識、逐字稿清洗、分段抽取、議題聚類、產出正式紀錄；用發音比對找出聽錯的專有名詞 |
| RAG 知識庫 | 公司文件散落各處，AI 回答需要有出處 | 依章節切塊、向量加關鍵字的混合檢索、版本化索引與向量快取、依部門控管權限 |
| 員工 AI 助理 | 員工想問內部規定，不知道要找誰 | 只依知識庫回答並附出處；回答完逐句自我查核，找不到依據的句子會加上提醒 |
| 管理部工作看板 | 管理部的工作紀錄與每月報告 | 看板式卡片、通知、@提及；依卡片紀錄用 LLM 產生月報草稿，定稿後推送進知識庫 |
| 運算中心 | 多個系統搶同一批 GPU | API Gateway，依優先權、機密分級和模型能力派送請求，附節點管理與即時日誌 |
| 資料庫總覽 | 管理者看不到各系統的資料長什麼樣 | 資料表結構與關聯圖、成長趨勢；敏感欄位在資料庫與程式兩層遮罩 |
| 需求提報 | 內部系統需求沒有正式的提出管道 | 提報、補件、審核、排程，並同步到工作看板 |
| 教育訓練時數 | 紙本申報、人工統計 | 逐筆申報與佐證上傳、部分認可、審核軌跡、報表匯出 |
| 行銷專案管理 | 專案時程與人力配置 | 時間軸、任務進度、人力與職掌 |
| 去識別化 | 個資要先處理才能交給 AI | 個資辨識、遮罩與替換 |
| 額度監控 | 付費 AI 工具的額度看不到 | 個人與全公司的額度總覽，快用完時提醒 |

## 幾個值得說的技術問題

### 1. 語音辨識聽錯的字，不能讓 AI 亂改

會議錄音轉成逐字稿後，專有名詞常被聽錯，像 SQL 變成 SEQUEL，人名變成同音字。一開始我把修正整個交給 LLM，結果它會順手改掉原本正確的字，使用者也看不出改了哪裡。

後來我把工作拆成兩步。第一步只負責找，用發音比對找出「唸起來像知識庫詞彙」的片段：中文比無聲調拼音，並容許台灣華語常見的混淆（zh 和 z、in 和 ing 等），英文比去掉母音後的子音。第二步決定改不改，只有使用者事先登錄過的誤聽別名才直接替換，其他的只當提示，並且要求 LLM 不能改寫。每一處自動修改都會列在結果頁，使用者看得到。

程式碼：[showcase/04-meeting-asr-correction](showcase/04-meeting-asr-correction/)

### 2. 向量檢索找不到型號

問「PX200 保固幾年」，向量檢索可能回另一款產品的保固條款，因為語意比較接近。我在向量分數旁邊加了一個詞彙分數（BM25 的變體），完整命中型號或料號時再加分。中文沒有空白，所以用雙字組切詞，並把「請問」「是什麼」這類發問用語當成分隔，避免黏在名稱上。

長文件的問題是另一個：「第 3 條 例外情形」這種段落，單看內文意思是不完整的。我讓切塊程式依「一、」「（一）」這類章節結構切，並在每一段前面帶上文件標題和章節名，這樣才找得到。

程式碼：[showcase/02-rag-hybrid-retrieval](showcase/02-rag-hybrid-retrieval/)

### 3. 助理要會說「不知道」

LLM 很容易編出一個看起來合理的答案，但對公司內部規定來說，錯的答案比沒有答案更糟。助理的回答分成四種狀態：知識庫有依據、知識庫沒有而改用常識補充（並明確標示）、管理者關掉常識補充時只回報查不到、知識庫暫時無法使用。

在深入模式下，回答完成後由程式把答案切成句子並編號，再請模型逐句判斷資料裡有沒有明確依據，找不到的句子後面會加上「請自行確認」的提醒。切句由程式做而不是模型，位置才準；任何一步失敗都只是略過檢查，不會亂標。我另外做了品質回放的工具，用同一批問題比較快答和深入模式的狀態、出處與回應時間。

程式碼：[showcase/03-grounded-assistant](showcase/03-grounded-assistant/)

### 4. 管理者也不該看到密碼雜湊和員工的私人對話

資料庫總覽讓管理者瀏覽各系統的資料表，但有些欄位連管理者都不該看。我把遮罩政策寫在同一個地方，套用在兩層：資料庫層只授權唯讀帳號讀取非敏感欄位，程式層就算資料庫權限被設錯，也不會去查被遮罩的欄位。名稱看起來敏感的新欄位預設遮罩，要放行必須寫下理由。

程式碼：[showcase/05-data-governance](showcase/05-data-governance/)

### 5. 十幾個系統要能一起改版

每個系統有自己的 migration 流程，已經套用過的 migration 以 SHA-256 記錄，檔案被改過就拒絕部署。會寄信、會寫回其他系統的功能一律預設關閉，確認沒問題再分階段打開。

程式碼：[showcase/05-data-governance](showcase/05-data-governance/) 的 `migrate.sh`

### 還有一個：登入

OAuth 2.0 加 PKCE 的完整流程，包含授權碼只能用一次（兩個同時送出的請求，只有一個會成功）、Redirect URI 檢查、可撤銷的 Session。

程式碼：[showcase/01-sso-oauth-pkce](showcase/01-sso-oauth-pkce/)

## 從哪裡開始看

如果只有幾分鐘，我建議這樣看：

- 3 分鐘：看完這頁，再看 [docs/architecture.md](docs/architecture.md) 的兩張流程圖。
- 10 分鐘：挑一個上面的技術問題，打開對應的 showcase 導覽，再看它指到的程式碼。其中 02、04、05 附有不需要資料庫的測試，可以直接跑起來。
- 想看整個專案：從下面的目錄開始，每個子系統資料夾都有自己的 README。

| 導覽 | 對應的完整程式碼 | 看點 |
| --- | --- | --- |
| [01 單一登入](showcase/01-sso-oauth-pkce/) | `central-iam/` | 授權碼流程、PKCE、JWT、Session 撤銷 |
| [02 RAG 混合檢索](showcase/02-rag-hybrid-retrieval/) | `rag-system/backend/` | 章節切塊、詞彙分數、版本化索引 |
| [03 有依據的助理](showcase/03-grounded-assistant/) | `assistant-system/backend/` | 四種回答狀態、逐句查核、品質回放 |
| [04 辨識錯字校正](showcase/04-meeting-asr-correction/) | `meeting-system/app/` | 發音比對、確定才自動修改 |
| [05 資料治理](showcase/05-data-governance/) | `db-overview-system/`、`database/` | 欄位遮罩、雙層防護、migration |

執行單元測試（不需要 Docker 或資料庫）：

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest showcase
```

<details>
<summary>完整目錄結構</summary>

```text
├── central-iam/               中央 IAM：OAuth 2.0／PKCE、角色授權、入口首頁、行事曆與通知
├── meeting-system/            AI 會議紀錄：語音辨識、逐字稿清洗、發音比對校正、會議紀錄生成
├── rag-system/                RAG 知識庫：切塊、混合檢索、版本化索引、權限
├── assistant-system/          員工 AI 助理：有依據的問答、逐句自我查核、品質回放
├── todo-system/               管理部工作看板：卡片、通知、月報草稿、知識庫學習
├── compute-center/            運算中心：AI Gateway、排程、GPU 節點管理
├── db-overview-system/        資料庫總覽：結構與關聯圖、敏感欄位遮罩
├── internal-request-portal/   需求提報系統
├── edutrack-system/           教育訓練時數管理（FastAPI 加 React／TypeScript）
├── mk-dashboard-system/       行銷專案管理平台
├── pii-system/                個資去識別化
├── token-tracker/             付費 AI 工具額度監控
├── database/                  共用 PostgreSQL 的 schema、migration 與備份
├── deploy/nginx/              Nginx 反向代理設定
├── tests/                     跨系統整合測試（需要 PostgreSQL）
├── scripts/                   開發環境與啟動腳本
├── compose.yaml               整個平台唯一的 Docker Compose 入口
├── docs/                      架構說明、部署手冊、新增子系統指南
└── showcase/                  程式碼導覽與單元測試
```

</details>

## 開發方式

需求整理、系統怎麼拆、資料和權限的設計、驗收與部署，是我做的。寫程式的過程大量使用 AI 程式助理（Claude Code 和 OpenAI Codex），我的工作比較像是決定要做什麼，再檢查它做得對不對。

也因為這樣，我很在意測試。專案有 2,100 多個測試案例，整合測試一律呼叫真正的函式、連真正的資料庫。我曾經在測試裡重寫一份邏輯來驗證，結果漏掉了只會在實際 SQL 裡出現的錯誤，後來就不這樣做了。

每個新功能我會先寫一份產品層面的企劃書，把工作拆成編號的小事項（例如 `V2-S1-03`）放在看板上追蹤，做完、測過、推送才算完成。另外有一條我自己訂的規則：AI 只在完全確定的時候自動修改內容，不確定的只提醒，每一處自動修改都要讓使用者看得到。

## 想繼續研究的方向

這個專案做完之後，我留下幾個還沒解決的問題。

RAG 的可信度。逐句自我查核能擋掉一部分沒有依據的句子，但查核本身也會看走眼。我想知道怎麼量測它的準確率，以及怎麼系統性地降低回答中沒有依據的句子。

台灣華語和中英夾雜的語音辨識後處理。我的發音比對是規則式的，優點是可以解釋、誤改率低，但規則要人一條一條補。能不能結合領域知識庫和語言模型，在維持這兩個優點的前提下涵蓋更多情況，是我想試的。

AI 代理的權限邊界。當 AI 代表使用者去存取好幾個系統，怎麼確保它的權限不會比使用者本人更大，我在這個專案裡用「帶使用者身分查詢」處理，但還沒有嚴謹的方式證明它在所有路徑上都成立。

## 關於這個 repo

- 這是匿名化後的完整程式碼。公司名稱、網域、電子郵件、內部位址、員工資料、商標和圖片都已移除或換成虛構內容（例如網域換成 `corp.example`），沒有任何金鑰、`.env` 或實際資料。這是單一快照，不含原始的 commit 歷史。
- 公司的 Word／Excel 範本、企劃書、交接文件和內部資料庫的整合說明沒有放進來，所以教育訓練報表匯出和會議紀錄 Word 匯出這兩個功能在這個版本無法使用。
- 完整平台需要 Docker Compose、PostgreSQL 和一台提供 Ollama 相容 API 的 AI 服務，步驟在 [docs/deployment.md](docs/deployment.md)。匿名化之後，我驗證過程式可以編譯、設定檔可以解析，不需要資料庫的單元測試結果和匿名化之前一致，但沒有重新跑完整的整合測試。
- 程式碼僅供審閱，著作權屬原所屬單位，未經授權不得重製或商業使用，見 [NOTICE](NOTICE)。
