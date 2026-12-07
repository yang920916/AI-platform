@echo off
chcp 65001 > nul
cd /d "%~dp0"
title AI算力管理中心 3.0 - 極簡算力客體 (Worker Agent)
echo ====================================================================
echo   🚀 AI算力管理中心 3.0 - 極簡算力客體 (Lightweight Worker Agent)
echo ====================================================================
echo.

:: 預設設定 (可自行依機器調整)
set WORKER_PORT=8090
set WORKER_API_KEY=sk-worker-default-secret
set OLLAMA_BASE_URL=http://127.0.0.1:11434
:: 母機位址不內建預設值，請先設定環境變數 MASTER_URL（例如 http://母機位址:8451）
if not defined MASTER_URL (
    echo [錯誤] 尚未設定 MASTER_URL（母機位址），請先設定環境變數後再啟動。
    pause
    exit /b 1
)

:: 檢查 Conda 或 Python 環境
if exist "%USERPROFILE%\anaconda3\envs\apioff\python.exe" (
    echo [環境] 正在使用 Conda 'apioff' 專用環境...
    set PYTHON_CMD="%USERPROFILE%\anaconda3\envs\apioff\python.exe"
) else if exist "%USERPROFILE%\anaconda3\python.exe" (
    echo [環境] 正在使用 Anaconda Base Python 環境...
    set PYTHON_CMD="%USERPROFILE%\anaconda3\python.exe"
) else (
    echo [環境] 正在使用系統預設 Python...
    set PYTHON_CMD=python
)

:: 自動檢查並補齊極簡依賴 (fastapi, uvicorn, httpx)
%PYTHON_CMD% -c "import fastapi, uvicorn, httpx" 2>nul
if errorlevel 1 (
    echo [安裝] 初次執行，正在自動安裝極簡轉發套件 (fastapi, uvicorn, httpx)...
    %PYTHON_CMD% -m pip install -r requirements.txt
)

echo [啟動] 正在啟動客體節點 (監聽 Port: %WORKER_PORT%)...
echo [報到] 將自動向母體註冊: %MASTER_URL%
echo [金鑰] %WORKER_API_KEY%
echo --------------------------------------------------------------------

%PYTHON_CMD% worker_agent.py --port %WORKER_PORT% --api-key %WORKER_API_KEY% --ollama-url %OLLAMA_BASE_URL% --master-url %MASTER_URL%

pause
