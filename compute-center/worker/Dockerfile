# 使用 NVIDIA 官方支援 x86_64 (如 3090) 與 ARM64 (如 Grace Blackwell / GB10) 之多架構通用 CUDA 映像檔
FROM nvidia/cuda:12.4.1-runtime-ubuntu22.04

WORKDIR /app

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONUNBUFFERED=1

# 安裝 Python 3.10、pip、ffmpeg 與音訊處理必備工具 (同時支援 x86_64 與 aarch64)
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 \
    python3-pip \
    python3-dev \
    ffmpeg \
    git \
    curl \
    && rm -rf /var/lib/apt/lists/*

# 連結 python3 為系統預設 python
RUN ln -sf /usr/bin/python3 /usr/bin/python

# 升級 pip 與構建基礎工具
RUN pip install --no-cache-dir --upgrade pip setuptools wheel

# 根據當前架構 (x86_64 或 aarch64 / GB10) 自動安裝相應 CUDA 12.4 之 PyTorch
RUN pip install --no-cache-dir torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu124

# 安裝客體轉發與語音依賴 (faster-whisper, transformers, soundfile 等)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 複製客體代理程式與語音推論服務
COPY worker_agent.py .
COPY whisper_service.py .

ENV WORKER_PORT=8090
ENV WORKER_API_KEY="sk-worker-default-secret"
ENV OLLAMA_BASE_URL="http://127.0.0.1:11434"
# 母機位址（例如 http://<母機>:8451）不內建預設值，啟動時用環境變數帶入；空白＝不自動報到。
ENV MASTER_URL=""
ENV WORKER_NODE_NAME=""
ENV HF_HOME="/root/.cache/huggingface"

EXPOSE 8090

ENTRYPOINT ["python", "worker_agent.py"]
