import importlib.util
import os
import sys
from pathlib import Path


def check_runtime():
    missing = [name for name in ("uvicorn", "fastapi") if importlib.util.find_spec(name) is None]
    if sys.version_info < (3, 10) or missing:
        local_python = Path(__file__).resolve().parent / ".venv" / "bin" / "python"
        if local_python.exists() and Path(sys.executable).resolve() != local_python.resolve():
            print(f"自動切換至專案虛擬環境：{local_python}")
            os.execv(str(local_python), [str(local_python), str(Path(__file__).resolve()), *sys.argv[1:]])
    if sys.version_info < (3, 10):
        print("錯誤：中央 IAM 請使用 Python 3.10 或 3.11。")
        print("請在工作區根目錄執行：bash scripts/setup_dev.sh")
        raise SystemExit(1)
    if missing:
        print(f"錯誤：中央 IAM 缺少套件：{', '.join(missing)}")
        print("請在工作區根目錄執行：bash scripts/setup_dev.sh")
        raise SystemExit(1)


if __name__ == "__main__":
    check_runtime()
    import uvicorn

    # 綁 0.0.0.0 而不是 127.0.0.1，這樣其他機器（同網段的使用者、或透過 VPN）
    # 才連得到，只在同一台機器上用瀏覽器測試不受影響。
    host = os.getenv("IAM_BIND_HOST", "0.0.0.0")
    port = int(os.getenv("IAM_BIND_PORT", "8000"))
    uvicorn.run("app:app", host=host, port=port, reload=False)
