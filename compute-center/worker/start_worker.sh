#!/usr/bin/env bash
# ====================================================================
#   AI算力管理中心 5.0 - 極簡算力客體 (Lightweight Worker Agent) Linux 啟動腳本
#   相容架構: x86_64 (如 RTX 3090) 與 aarch64 / ARM64 (如 GB10 / Grace Blackwell)
#   支援環境: 自動相容 Python 3.12+ (PEP 668), Conda, Venv
# ====================================================================
cd "$(dirname "$0")"

export WORKER_PORT="${WORKER_PORT:-8090}"
export WORKER_API_KEY="${WORKER_API_KEY:-sk-worker-default-secret}"
export OLLAMA_BASE_URL="${OLLAMA_BASE_URL:-http://127.0.0.1:11434}"
# 母機位址不內建預設值：先 export MASTER_URL="http://<母機>:8451"；空白＝不自動報到。
export MASTER_URL="${MASTER_URL:-}"
export WORKER_NODE_NAME="${WORKER_NODE_NAME:-GPU-Node-GB10}"

echo "===================================================================="
echo "  🚀 AI算力管理中心 5.0 - 極簡算力客體 (Lightweight Worker Agent)"
echo "  💻 系統架構: $(uname -m) | 節點名稱: $WORKER_NODE_NAME"
echo "===================================================================="
echo "• 監聽埠號: $WORKER_PORT"
echo "• 認證金鑰: $WORKER_API_KEY"
echo "• Ollama 網址: $OLLAMA_BASE_URL"
echo "• 母體自動報到: $MASTER_URL"
echo "===================================================================="

# 系統工具檢查：語音轉譯 (Whisper / Breeze-ASR) 需要 ffmpeg 解碼音訊
if ! command -v ffmpeg &>/dev/null; then
    echo "⚠️ [警告] 系統未安裝 ffmpeg！語音轉譯 (ASR/Whisper) 需依賴 ffmpeg 載入音訊檔案。"
    echo "👉 請於終端機執行: sudo apt-get update && sudo apt-get install -y ffmpeg"
fi

# 智能環境探測：優先使用當前啟用的 Conda / Venv，否則自動建立或套用本地 .venv 避免 PEP 668 錯誤
if [ -n "$VIRTUAL_ENV" ]; then
    PYTHON_CMD="python"
    echo "🔍 [環境] 偵測到現有虛擬環境: $VIRTUAL_ENV"
elif [ -n "$CONDA_PREFIX" ]; then
    PYTHON_CMD="python"
    echo "🔍 [環境] 偵測到現有 Conda 環境: $CONDA_PREFIX"
elif [ -f "./.venv/bin/python" ]; then
    PYTHON_CMD="./.venv/bin/python"
    echo "🔍 [環境] 使用本地 .venv 虛擬環境"
else
    echo "📦 [環境] 正在為本機建立專屬虛擬環境 (.venv)..."
    python3 -m venv .venv 2>/dev/null
    if [ -f "./.venv/bin/python" ]; then
        PYTHON_CMD="./.venv/bin/python"
        echo "✅ 虛擬環境 (.venv) 建立成功！"
    else
        echo "ℹ️ 系統未安裝 python3-venv，使用系統 Python 並啟用相容模式"
        PYTHON_CMD="python3"
    fi
fi

# 依賴自動檢查與補齊 (自動相容 PEP 668 / Python 3.12)
if ! $PYTHON_CMD -c "import fastapi, uvicorn, httpx" 2>/dev/null; then
    echo "📦 正在安裝客體必要依賴 (fastapi, uvicorn, httpx 等)..."
    $PYTHON_CMD -m pip install -r requirements.txt 2>/dev/null || \
    $PYTHON_CMD -m pip install --break-system-packages -r requirements.txt 2>/dev/null || \
    $PYTHON_CMD -m pip install --user --break-system-packages -r requirements.txt
fi

echo "⚡ 正在啟動算力客體常駐服務..."
exec $PYTHON_CMD worker_agent.py --port "$WORKER_PORT" --api-key "$WORKER_API_KEY" --ollama-url "$OLLAMA_BASE_URL" --master-url "$MASTER_URL" --name "$WORKER_NODE_NAME"
