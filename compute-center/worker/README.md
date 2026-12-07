# ⚡ AI Gateway 4.0 - 全功能算力客體 (Full-Stack Worker Agent: LLM + Whisper)

本資料夾為專為 **GPU / CPU 算力節點（RTX 3090、GB10、Threadripper 伺服器等）** 設計的獨立運算代理。

* **全功能資安獨立閉環**：同時具備 **LLM (Ollama)** 與 **Whisper / Breeze-ASR-26 語音聽寫** 雙軌推論能力，符合各級資安隔離要求，確保限定節點具備 100% 獨立完成各項任務的能力。
* **雙重加速與動態備援**：支援 **NVIDIA CUDA 12 硬體加速**；當顯存被大模型佔用時，自動無縫切換至 **CPU 多執行緒平行推論** (支援 Threadripper 2950X 等高核心處理器)，永不 OOM。
* **自動向母機報到與心跳同步**：啟動後自動與 Master 母機完成能力交握 (`capabilities: ["llm", "audio", "telemetry"]`)。

---

## 📁 資料夾內容物清單

| 檔案 | 說明 |
| :--- | :--- |
| **`worker_agent.py`** | 客體核心代理程式（FastAPI + Uvicorn 雙軌轉發與微切片讓位排程） |
| **`whisper_service.py`** | 語音推論核心模組（支援 Faster-Whisper、Breeze-ASR-26、幻覺清理與自動顯存回收） |
| **`requirements.txt`** | Python 依賴包（含 FastAPI、Faster-Whisper、Transformers、SoundFile） |
| **`Dockerfile`** | 搭載 CUDA 12 PyTorch、ffmpeg 與音訊處理環境之 Docker 映像建置檔 |
| **`docker-compose.yml`** | Docker Compose 一鍵啟動配置檔（具備 GPU 穿透與模型持久化快取） |
| **`start_worker.sh`** | Linux (Ubuntu / PVE / GB10) 一鍵啟動腳本 |
| **`start_worker.bat`** | Windows 一鍵啟動腳本 |

---

## 🚀 升級與部署方式（推薦：Docker Compose）

在 3090 機台的 `worker/` 目錄下執行：

```bash
# 1. 停止舊版極簡容器
docker compose down

# 2. 重新建置全功能映像檔 (安裝 CUDA 12 PyTorch, ffmpeg, Faster-Whisper, Breeze-ASR)
docker compose build --no-cache

# 3. 背景常駐啟動
docker compose up -d
```

啟動後，容器會：
1. 自動調用 3090 的 GPU 與 2950X CPU 資源。
2. 自動向母機 (Master) 報到並同步能力。
3. 母機前台儀表板將自動解鎖該機台的 `🎙️ 支援語音` 標籤與 Whisper 調度權限！

---

## 🚀 部署方式二：使用 Python 腳本部署

### Linux / Ubuntu / GB10:
```bash
# 1. 安裝極簡依賴
pip install -r requirements.txt

# 2. 一鍵啟動
bash start_worker.sh
```

### Windows:
直接雙擊執行 **`start_worker.bat`** 即可。

---

## ⚙️ 環境變數與參數配置

可透過環境變數或 CLI 參數調整：

| 參數 / 環境變數 | 預設值 | 說明 |
| :--- | :--- | :--- |
| `--port` / `WORKER_PORT` | `8090` | 客體監聽通訊埠 |
| `--api-key` / `WORKER_API_KEY` | `sk-worker-default-secret` | 母體連線此客體所需的 Bearer API Key |
| `--ollama-url` / `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | 本機 Ollama 服務網址 |
| `--master-url` / `MASTER_URL` | `空` | 若設定母體網址（如 `http://192.0.2.13:8090`），開機自動向母體報到註冊！ |
| `--name` / `WORKER_NODE_NAME` | `Worker-<GPU>` | 節點自訂識別名稱（如 `GB10-Flagship`） |
| `--workers` | `1` | Uvicorn 行程數（高併發推薦設為 2~4） |
