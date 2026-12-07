#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [[ -n "${BREEZE_PYTHON:-}" ]]; then
    PYTHON_BIN="${BREEZE_PYTHON}"
elif command -v python3.13 >/dev/null 2>&1; then
    PYTHON_BIN="python3.13"
elif command -v python3.12 >/dev/null 2>&1; then
    PYTHON_BIN="python3.12"
else
    echo "找不到 Python 3.12 或 3.13。請先安裝穩定版 Python，再重新執行。" >&2
    exit 1
fi

echo "使用 ${PYTHON_BIN} 建立 Breeze ASR 獨立環境"
"${PYTHON_BIN}" -m venv "${PROJECT_ROOT}/meeting-system/.breeze-venv"
"${PROJECT_ROOT}/meeting-system/.breeze-venv/bin/python" -m pip install --upgrade pip
"${PROJECT_ROOT}/meeting-system/.breeze-venv/bin/python" -m pip install \
    -r "${PROJECT_ROOT}/meeting-system/breeze_asr/requirements.txt"

echo
echo "Breeze ASR 環境完成。模型權重會在第一次選用時下載。"
