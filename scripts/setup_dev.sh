#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

if command -v python3.11 >/dev/null 2>&1; then
  PYTHON_BIN="$(command -v python3.11)"
elif command -v python3.10 >/dev/null 2>&1; then
  PYTHON_BIN="$(command -v python3.10)"
else
  echo "找不到 Python 3.10 或 3.11。請先安裝其中一個版本。"
  exit 1
fi

echo "使用 Python：${PYTHON_BIN}"

"${PYTHON_BIN}" -m venv "${PROJECT_ROOT}/central-iam/.venv"
"${PROJECT_ROOT}/central-iam/.venv/bin/python" -m pip install --upgrade pip
"${PROJECT_ROOT}/central-iam/.venv/bin/python" -m pip install -r "${PROJECT_ROOT}/central-iam/requirements.txt"

"${PYTHON_BIN}" -m venv "${PROJECT_ROOT}/meeting-system/.venv"
"${PROJECT_ROOT}/meeting-system/.venv/bin/python" -m pip install --upgrade pip
"${PROJECT_ROOT}/meeting-system/.venv/bin/python" -m pip install -r "${PROJECT_ROOT}/meeting-system/requirements.txt"

"${PYTHON_BIN}" -m venv "${PROJECT_ROOT}/pii-system/.venv"
"${PROJECT_ROOT}/pii-system/.venv/bin/python" -m pip install --upgrade pip
"${PROJECT_ROOT}/pii-system/.venv/bin/python" -m pip install -r "${PROJECT_ROOT}/pii-system/requirements.txt"

echo
echo "環境建立完成。"
echo "首次建立測試帳號："
echo "  cd \"${PROJECT_ROOT}/central-iam\""
echo "  .venv/bin/python admin_cli.py bootstrap-demo"
echo
echo "啟動方式請參考：${PROJECT_ROOT}/README.md"
