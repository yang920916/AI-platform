# 🎙️ 地端 AI 會議紀錄精靈 (Local AI Meeting Summarizer)

本專案是一個 100% 執行於地端或內網環境的 AI 會議紀錄轉錄與整理系統。可切換高吞吐、省顯存的 **Faster-Whisper**，或針對台灣華語與中英混用優化的 **Breeze ASR 25**，在本機對會議錄音進行帶有時間戳的轉錄；再透過 **Ollama API** 呼叫本地或內網大型語言模型（預設 `qwen3:14b`，亦支援其他模型）完成逐字稿清洗、分段事實抽取、議題聚類與正式會議紀錄。

文字包整合、提示詞與格式均針對**台灣商務環境**習慣之繁體中文用字進行調校。

目前 Demo 版本為 `V0.8.2`，版本會標示於 Gradio 大標題；正式執行版建議升為 `V1.0.0`。版本可透過本機 `config.yaml` 的 `app_version` 或環境變數 `APP_VERSION` 調整。

---

## 📂 專案目錄結構

```text
repo-root/
├── gateway.py              # FastAPI IAM/OAuth2 閘道與角色授權
├── user_portal.py          # 原始會議流程的完整一般使用者介面
├── app.py                  # 轉錄/AI 核心與管理者完整 Gradio 介面
├── config.example.yaml     # Gradio UI 系統設定範本
├── requirements.txt         # 執行所需要的 Python 依賴套件包
├── README.md               # 本開發說明指南檔
├── prompts/                # 集中管理台灣繁體中文提示詞 (Prompt Templates)
│   ├── preclean_scan.txt   # 清洗前掃描本次詞彙、疑似詞、人名組織與數字日期
│   ├── clean_chunk_with_context.txt # 分段清洗提示詞
│   ├── cleaning_report.txt # 清洗一致性檢查提示詞
│   ├── extract_facts.txt   # 分段事實抽取提示詞
│   ├── cluster_topics.txt  # 議題聚類提示詞
│   ├── final_minutes_from_clusters.txt # 正式會議紀錄提示詞
│   ├── reference_terms.txt # 從使用者附上的現場筆記／簡報整理本次會議名詞
│   └── knowledge_candidates.txt # 知識庫候選項目提示詞
├── context_pack/           # 會議背景包，啟動時會自動補範本
├── knowledge_base/         # 長期知識庫
│   ├── global/             # 所有 workspace 共用
│   └── workspaces/default/ # UI 可選 workspace 知識庫
│       ├── structured_knowledge.json # 圖形化知識管理資料來源
│       ├── reviewed_knowledge.md     # 人類可讀知識輸出
│       ├── glossary.md
│       ├── people.md
│       ├── organizations.md
│       ├── projects.md
│       ├── rules.md
│       └── meeting_memory.md
├── uploads/                # 存放上傳的暫存原始音檔
└── outputs/                # 存放運作後的結構化記錄檔
    ├── transcript.txt       # 精準帶時間戳之逐字稿檔
    ├── session_glossary.md
    ├── uncertain_terms.md
    ├── people_org_candidates.md
    ├── number_date_candidates.md
    ├── cleaned_chunks/chunk_*.txt
    ├── correction_notes/chunk_*.md
    ├── cleaned_transcript.txt
    ├── correction_notes.md
    ├── cleaning_report.md
    ├── facts/chunk_*.json
    ├── topic_clusters.md
    ├── meeting_minutes.md  # 精煉排版之大會正式會議紀錄
    ├── knowledge_candidates.json # 人工審核後才可寫入 knowledge_base
    ├── run_status.json
    ├── run_status.md
    ├── run_events.log
    ├── run_summary.md
    ├── run_timings.json
    └── run_timings.md
```

---

## 🛠️ 安裝準備與地端建置步驟

### 步驟 1: 配置基礎環境 (Python 及 FFmpeg)

1. **安裝 Python**: 
   - 建議使用 **Python 3.9 - 3.11**。
   - 建立虛擬環境避開相容衝突：
     ```bash
     python -m venv venv
     ```
   - 若使用 Conda，建議建立獨立 Python 3.11 環境：
     ```bash
     conda create -n meeting-demo python=3.11 -y
     conda activate meeting-demo
     ```
   - 進入虛擬環境：
     - **Windows (PowerShell)**: `.\venv\Scripts\Activate.ps1`
     - **macOS/Linux**: `source venv/bin/activate`

2. **安裝 FFmpeg (語音轉文字必備的核心解碼庫)**:
   - **Windows**: 
     - 至 [FFmpeg 官網](https://ffmpeg.org/download.html) 或使用包管理器下載：`choco install ffmpeg-keep`。
     - 安裝後需將其 `bin/` 目錄路徑加入系統的「環境變數 (PATH)」內，確保可以在 CMD 或 PowerShell 中輸入 `ffmpeg -version` 機制順暢。
   - **macOS**: 使用 Homebrew 安裝：
     ```bash
     brew install ffmpeg
     ```
   - **Linux (Ubuntu/Debian)**:
     ```bash
     sudo apt update && sudo apt install -y ffmpeg
     ```

### 步驟 2: 下載與啟動 Ollama 服務

1. 至 [Ollama 官方網站 (ollama.com)](https://ollama.com/) 安裝適合您作業系統的 Ollama 客戶端。
2. 開啟終端機 (Terminal) 或命令提示字元，下載拉取預設的模型 `qwen3:14b` (或您希望執行的本地 LLM 模型，如 `qwen2.5:7b`、`llama3` 等)：
   ```bash
   ollama pull qwen3:14b
   ```
3. 確認 Ollama 服務正在背景執行。此專案預設連線到同一台主機上的 Ollama：`http://127.0.0.1:11434`。

若 App 與 Ollama 都在同一台 Ubuntu 主機，請先在該主機測試：

```bash
curl http://127.0.0.1:11434/api/tags
```

若 Ollama 安裝在另一台電腦，請在該電腦確認 Ollama 允許內網連線，並放行防火牆 TCP `11434`。此時可修改 `.env` 的 `OLLAMA_HOST`，或在 App 畫面的「Ollama 服務網址 API HOST」欄位輸入新的位址。程式支援輸入 `192.0.2.11:11434` 或 `http://192.0.2.11:11434`。

### 步驟 3: 安裝 Python 依賴包

確保已經啟動虛擬環境後，於專案目錄下執行：
```bash
pip install --upgrade pip
pip install -r requirements.txt
```

---

## 🚀 啟動與使用說明

### 使用中央 IAM 啟動（建議）

本工作區已將帳號驗證獨立放在相鄰的 `central-iam/`，會議系統本身不保存使用者密碼。

中央 IAM 啟動後，請使用：

```bash
python run_gateway.py
```

並開啟 `http://127.0.0.1:8001`。Gateway 提供：

- `/meeting/user/`：一般使用者端，只提供會議上傳、分析、查看及下載成果。
- `/meeting/admin/`：管理者端，包含知識庫、模型、系統設定與除錯功能。

一般使用者只有 `meeting:user`，管理者同時具有 `meeting:user` 與 `meeting:admin`。Gateway 會在伺服器端檢查角色，並非只隱藏前端頁籤。

> `python app.py` 是原始單機啟動方式，沒有中央 IAM 的角色閘道。正式或內網多人環境請勿直接對外開放該連接埠。

### 新版 Pipeline

目前主流程為：

```text
音檔
→ transcript.txt
→ Pre-clean Scan：session_glossary.md / uncertain_terms.md / people_org_candidates.md / number_date_candidates.md
→ Chunk Cleaning：cleaned_chunks/chunk_*.txt / correction_notes/chunk_*.md
→ Merge & Consistency Check：cleaned_transcript.txt / correction_notes.md / cleaning_report.md
→ outputs/facts/chunk_*.json
→ topic_clusters.md / topic_clusters.json
→ meeting_minutes.md
→ knowledge_candidates.json
```

UI 提供：

* 「會議整理」：workspace、會議資訊、音檔上傳、開始整理、狀態與 pipeline progress。
* 「整理結果」：transcript、cleaned transcript、topic clusters、meeting minutes、action items 與下載檔。
* 「知識候選審核」：保留 raw JSON debug，同時提供候選表格、單筆編輯、接受/拒絕、全部拒絕與寫入知識庫。
* 「知識庫管理」：以 `structured_knowledge.json` 作為圖形化資料來源，選擇 workspace/知識類型後可檢視、編輯、停用或刪除單筆知識，並同步輸出 `reviewed_knowledge.md`。
* 「系統設定」：Whisper、GPU/CUDA、Ollama、chunk size、overlap、context/knowledge base、debug files，並保存到本機 `config.yaml`。
* 「Debug / Logs」：目前階段、traceback、輸出路徑與最近一次執行摘要。
* 長音檔執行時會持續寫入 `outputs/run_status.json`、`outputs/run_status.md`、`outputs/run_events.log`、`outputs/run_timings.json` 與 `outputs/run_timings.md`，Docker logs 也會同步看到階段訊息與各階段耗時。
* 若執行途中或完成後刷新頁面，可在「會議整理」或「Debug / Logs」按「載入最近一次結果 / 重新整理狀態」，從 outputs 讀回最近一次結果。

chunk size 預設 6000，可調整 3000～12000；overlap 預設 800，可調整 0～1500。若舊設定檔留下低於 3000 的 chunk size，UI 會回到 6000，避免 slider 預設值與範圍不一致。

`config.yaml` 是每台機器自己的本機設定檔，已不納入 Git 追蹤。第一次部署或重新建立環境時可先複製範本：

```bash
cp config.example.yaml config.yaml
```

`context_pack/` 會提供詞彙、人員、專案背景、學校單位與規則，避免模型把單次出現且語意不明的語音辨識雜訊提升成核心議題。

`knowledge_base/` 用於長期可重複使用的背景知識。單次會議才出現、且仍不確定的詞彙，請讓系統寫入本次 `session_glossary.md` 或 `uncertain_terms.md`，不要直接放進全域知識庫硬修。

`knowledge_candidates.json` 不會自動寫入知識庫。使用者需在 UI 的「知識候選審核」分頁按「載入候選項目」，用逐條審核介面確認、修改、接受或拒絕；只有 `accepted: true`、`review_status` 為 `accepted` 或 `modified`，且 confidence 不是低信心的項目才會寫入正式知識庫。`noise_terms` 只會記錄到 meeting memory，不會寫入 glossary/people/organizations/projects/rules 等正式知識檔。每筆寫入都會保留來源會議、日期、source chunks、source evidence 與 reviewer note。

### enterprise-ai-platform 整合部署（建議）

此系統由 `enterprise-ai-platform` 根目錄的唯一 Compose 與中央 IAM、PII 一起管理。不要在 `meeting-system/` 內另開 Compose：

```bash
cd ..
sudo docker compose up -d --build
```

詳細步驟請看 [enterprise-ai-platform 根目錄說明](../README.md) 與 [Ubuntu 部署指南](DEPLOY_UBUNTU.md)。

於專案目錄下執行啟動腳本：
```bash
python app.py
```

終端機將輸出：
```text
Running on local URL:  http://0.0.0.0:7860
```
隨後在瀏覽器中開啟 `http://localhost:7860` 即可見到管理主控台。

### 備份與還原

`docker compose up -d` 會啟動一個 `meeting-backup` service，每天（預設 24 小時，`BACKUP_INTERVAL_SECONDS`）把 `run_history/`、`knowledge_base/` 打包成 gzip tar，存到 `./meeting-system/backups/`，檔名格式 `meeting_data_<UTC 時間戳>.tar.gz`。超過保留天數（預設 14 天，`BACKUP_RETENTION_DAYS`）的舊備份會自動刪除。這兩個目錄是會議系統唯一「正本」等級的資料——每次會議的逐字稿與正式紀錄、管理者人工審核累積的知識庫；`outputs/` 是處理中的暫存工作區、`uploads/` 已經有 `retention.py` 的音檔保留政策在管理，兩者都不在備份範圍內。`./meeting-system/backups/` 已加進 `.gitignore`，備份檔本身含有真實會議內容，不會進版本控制。

備份檔只留在同一台機器上，只能防「檔案壞掉、誤刪」，防不了「整台機器壞掉/遺失」。正式上線後建議額外把這個目錄定期同步到別的地方（外接硬碟、公司內部的備份伺服器都可以）。

還原（會覆蓋 `run_history/`、`knowledge_base/` 裡同名的檔案，不影響備份當下不存在的其他檔案，執行前務必確認）：

```bash
docker compose run --rm meeting-backup sh /scripts/restore.sh /backups/meeting_data_<時間戳>.tar.gz
```

還原前建議先把 `meeting-system` 停掉（`docker compose stop meeting-system`），避免還原過程中應用程式還在寫入資料。

### 📋 系統使用流程：
1. **地端狀態檢查**：點選左下角的「🔍 測試地端 Ollama 連線」，確認與您本機 API 的連線正常。
2. **音檔上傳**：將錄音檔案拖曳至上傳區域（目前支援 `mp3`、`wav`、`m4a` 檔案格式）。
3. **客製化參數**：可彈性調整 Whisper 語音識別大小與本機大模型設定。若您的電腦包含 NVIDIA 顯示卡，請勾選「啟用 GPU/CUDA 加速轉錄」功能大幅加快效率。
4. **一鍵完成開發**：點擊「⚡ 開始轉錄與 AI 會議總結 (開始執行)」主按鈕，系統會依序完成轉譯、寫入 outputs/、並流式產出摘要及最後整合會議公文。

---

## 🛠️ 常見錯誤排除 (FAQ)

### 1. 出現錯誤 "FileNotFoundError: [Errno 2] No such file or directory: 'ffmpeg'"
* **原因**：系統未安裝 FFmpeg，或是安裝了但未在系統「PATH 環境變數」中登錄。
* **解決辦法**：請回顧安裝步驟中的「FFmpeg」安裝指南，打開終端機確認能直接跑通 `ffmpeg -version` 指令重新安裝或加入環境變數，並重啟電腦後再試。

### 2. Ollama 呼叫回報網址連不上 `"ConnectionError"` 或 `"Failed to connect"`
* **原因**：
  - Ollama 客戶端服務並未開啟。
  - Ollama 開放連接埠不為 `11434` 或運作於遠端不符合主機設定狀態。
  - 遠端 Ollama 主機防火牆未放行 `11434`。
* **解決辦法**：若 App 與 Ollama 在同一台主機，請測試 `curl http://127.0.0.1:11434/api/tags`。若 Ollama 在另一台主機，請於 App 所在電腦測試 `curl http://<ollama-host-ip>:11434/api/tags`。

### 3. 出現錯誤 `"找不到模型 qwen3:14b"` 或者是 404
* **原因**：Ollama 中尚未下載該模型。
* **解決辦法**：請在終端機運作 `ollama pull qwen3:14b`。亦可直接在 UI 將模型名稱欄位替換為其他您本地端已經存在的模型（例如 `llama3` 或 `qwen2.5:7b` 等），然後重新執行。

### 4. GPU/CUDA 加速勾選啟用後轉譯報錯
* **原因**：
  - 您的系統不具有 NVIDIA 獨立顯卡。
  - CUDA 環境不健全或 PyTorch 偵測不到 CUDA。
* **解決辦法**：程式碼中已經配有自動退回 CPU 運作的安全防護網；您也可以取消勾選該選項手動以 CPU 執行（CPU 模式同樣穩健，唯大檔案稍微需要更多時間）。

## ✅ 新版 Pipeline 測試

請依序使用下列音檔測試：

1. 30 秒音檔：確認上傳、轉錄、清洗、事實抽取、聚類與正式紀錄都正常。
2. 3 分鐘音檔：確認 chunk overlap 與多段事實抽取正常。
3. 15 分鐘音檔：確認長逐字稿不會被切太碎，正式紀錄不把雜訊列為核心議題。
4. 長音檔：觀察 Ollama 耗時、chunk 數量與輸出品質。

每次測試完成後確認：

```bash
ls -lh outputs/transcript.txt \
  outputs/cleaned_transcript.txt \
  outputs/correction_notes.md \
  outputs/session_glossary.md \
  outputs/uncertain_terms.md \
  outputs/cleaning_report.md \
  outputs/cleaned_chunks/chunk_*.txt \
  outputs/correction_notes/chunk_*.md \
  outputs/facts/chunk_*.json \
  outputs/topic_clusters.md \
  outputs/meeting_minutes.md \
  outputs/knowledge_candidates.json
```

正式會議紀錄不應把「DC 開播」、「缺魂麻將」等單次出現且語意不明的語音辨識雜訊列為核心議題，應放入「疑似語音辨識錯誤或雜訊」。
