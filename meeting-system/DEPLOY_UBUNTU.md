# enterprise-ai-platform Ubuntu 整合部署指南

Meeting System 不再使用獨立 Compose。中央 IAM、Meeting System、PII 與 PostgreSQL 統一由 `enterprise-ai-platform/compose.yaml` 管理；以下 Docker 指令都必須在 `enterprise-ai-platform` 根目錄執行。

## 方式一：Docker Compose（推薦）

1. 安裝 Docker 與 Compose plugin。

2. Clone 專案並進入資料夾：

```bash
git clone <your-repo-url> enterprise-ai-platform
cd enterprise-ai-platform
```

3. 第一次部署時建立各系統的本機設定：

```bash
cp .env.example .env
cp central-iam/.env.example central-iam/.env
cp meeting-system/.env.example meeting-system/.env
cp pii-system/.env.example pii-system/.env
cp meeting-system/config.example.yaml meeting-system/config.yaml
```

確認 `meeting-system/.env` 內的 Ollama 模型與 API Key；容器連到宿主機的位址由根目錄 `.env` 的 `OLLAMA_DOCKER_URL` 控制：

```env
OLLAMA_MODEL=qwen3:14b
OLLAMA_API_KEY=<your-api-key>
# 直接連 Ollama、沒有經過 Gateway 時要加這行（預設 v2 只有 Gateway 才有）
OLLAMA_API_MODE=native
```

根目錄預設為 `OLLAMA_DOCKER_URL=http://host.docker.internal:11434`，Compose 會在 Linux 自動加入 host gateway。

4. 測試 Ubuntu 主機能連到 Ollama：

```bash
curl http://127.0.0.1:11434/api/tags
```

5. 啟動服務：

```bash
sudo docker compose up -d --build
```

6. 開啟三套系統：

```text
http://<ubuntu-host-ip>:8000  # 中央 IAM
http://<ubuntu-host-ip>:8001  # Meeting System
http://<ubuntu-host-ip>:8002  # PII
```

7. 查看 log：

```bash
sudo docker compose logs -f
```

8. 停止服務：

```bash
sudo docker compose down
```

## 方式二：Ubuntu 原生 Python venv

1. 安裝系統套件：

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip ffmpeg git curl
```

2. Clone 專案並進入資料夾：

```bash
git clone <your-repo-url> enterprise-ai-platform
cd enterprise-ai-platform
```

3. 進入 Meeting System 並安裝 Python 套件：

```bash
cd meeting-system
bash scripts/ubuntu_setup.sh
```

4. 確認 `.env`：

```bash
nano .env
```

5. 啟動：

```bash
bash scripts/run_ubuntu.sh
```

## Ollama 連線注意事項

若 App 與 Ollama 都在同一台 Ubuntu 主機，建議使用預設的 `http://127.0.0.1:11434`，不需要把 Ollama 開放到整個內網。

若 Ollama 在另一台機器，該機器才需要允許內網連線。Linux systemd 部署時常見作法是設定：

```bash
sudo systemctl edit ollama
```

加入：

```ini
[Service]
Environment="OLLAMA_HOST=0.0.0.0:11434"
```

然後重啟：

```bash
sudo systemctl daemon-reload
sudo systemctl restart ollama
```

若有防火牆：

```bash
sudo ufw allow 11434/tcp
```

## GPU 補充

目前 Dockerfile 以 CPU 可用為優先。若要在 Docker 中使用 NVIDIA GPU，需要 Ubuntu 主機已安裝 NVIDIA Driver 與 NVIDIA Container Toolkit，並在 Compose 中加入 GPU 設定。原生 venv 模式則請確認：

```bash
nvidia-smi
python -c "import ctranslate2; print(ctranslate2.get_cuda_device_count())"
```

App 內勾選 GPU 後，若 CUDA 不可用會自動退回 CPU。

## 新版 Pipeline 測試流程

Gradio UI 已改為分頁：

1. 「會議整理」只保留一般使用者需要的 workspace、會議資訊、音檔上傳與開始整理。
2. 「系統設定」保存 Whisper、Ollama、chunk、overlap、debug 等進階設定到本機 `config.yaml`。此檔案不納入 Git 追蹤，避免 Ubuntu 主機設定與 GitHub 範本互相覆蓋。
3. 「Debug / Logs」可查看 traceback、輸出檔案路徑、最近一次執行摘要與各階段耗時。

依序測試：

1. 30 秒音檔：驗證上傳音檔路徑、Faster-Whisper 基本轉錄、逐字稿清洗、事實抽取、議題聚類與正式會議紀錄。
2. 3 分鐘音檔：驗證 chunk overlap 與多段事實抽取正常。
3. 15 分鐘音檔：驗證長逐字稿不會被切太碎，正式紀錄不把雜訊列為核心議題。
4. 長音檔：觀察 Ollama 耗時、chunk 數量與輸出品質。

每次測試完成後，確認：

```bash
ls -lh outputs/transcript.txt \
  outputs/session_glossary.md \
  outputs/uncertain_terms.md \
  outputs/cleaned_transcript.txt \
  outputs/correction_notes.md \
  outputs/cleaning_report.md \
  outputs/cleaned_chunks/chunk_*.txt \
  outputs/correction_notes/chunk_*.md \
  outputs/facts/chunk_*.json \
  outputs/topic_clusters.md \
  outputs/meeting_minutes.md \
  outputs/knowledge_candidates.json \
  outputs/run_status.json \
  outputs/run_events.log \
  outputs/run_summary.md \
  outputs/run_timings.json \
  outputs/run_timings.md
```

正式會議紀錄不應把「DC 開播」、「缺魂麻將」等單次出現且語意不明的語音辨識雜訊列為核心議題。
