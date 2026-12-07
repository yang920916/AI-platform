"""系統板的進度來源之一：Git 提交紀錄（以及從同一個 repo 讀檔案，例如 docs/HANDOFF.md）。

只讀：用 git 指令讀「唯讀掛進來的 .git」（--git-dir），不需要工作目錄、不連網路、不寫任何東西（GIT_OPTIONAL_LOCKS=0）。
讀不到（沒有 git、沒有掛 .git、指令逾時）就回 None／空清單並說明原因，由呼叫端標示「Git 資料取不到」，不影響其他來源。
結果在記憶體快取一小段時間（config.progress_cache_seconds），「重新讀取」會清掉。
"""

import os
import subprocess
import threading
import time

from .config import config

_SEP = "\x1f"
_cache: dict = {}
_lock = threading.Lock()
last_error = ""


def _env() -> dict:
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/tmp", "LC_ALL": "C.UTF-8", "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1"}


def _run(*args: str) -> str | None:
    """執行唯讀的 git 指令；失敗回 None 並記下原因（last_error）。safe.directory 只從指令列給（唯讀掛進來的目錄擁有者跟容器帳號不同）。"""
    global last_error
    command = ["git", "-c", "safe.directory=*", "--git-dir", config.git_dir, *args]
    try:
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=config.git_timeout_seconds, env=_env())
    except FileNotFoundError:
        last_error = "這個環境沒有安裝 git"
        return None
    except subprocess.TimeoutExpired:
        last_error = "讀取 Git 逾時"
        return None
    except OSError as exc:
        last_error = f"無法執行 git（{exc.strerror or exc.__class__.__name__}）"
        return None
    if done.returncode != 0:
        last_error = "讀不到 Git 紀錄（沒有掛進 .git，或不是 git 目錄）"
        return None
    last_error = ""
    return done.stdout


def _cached(key, loader):
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < config.progress_cache_seconds:
            return hit[1]
    value = loader()
    with _lock:
        _cache[key] = (now, value)
    return value


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def head() -> dict | None:
    """目前這份 repo 的 HEAD（短 sha、日期、標題）；取不到回 None。"""
    def load():
        out = _run("log", "-n", "1", f"--format=%H{_SEP}%h{_SEP}%cI{_SEP}%s", "HEAD")
        if not out or not out.strip():
            return None
        full, short, date, subject = out.strip().split(_SEP, 3)
        return {"sha": full, "short": short, "date": date, "subject": subject}
    return _cached(("head",), load)


def commits(directory: str, limit: int = 30) -> list[dict]:
    """動到這個目錄的最近提交（由新到舊）。目錄空白（獨立專案）回空清單。"""
    if not directory:
        return []

    def load():
        out = _run("log", "-n", str(limit), f"--format=%H{_SEP}%h{_SEP}%cI{_SEP}%an{_SEP}%s", "HEAD", "--", directory)
        rows = []
        for line in (out or "").splitlines():
            parts = line.split(_SEP, 4)
            if len(parts) == 5:
                rows.append({"sha": parts[0], "short": parts[1], "date": parts[2], "author": parts[3], "subject": parts[4]})
        return rows
    return _cached(("commits", directory, limit), load)


def read_file(path: str) -> str | None:
    """讀 HEAD 版本的檔案內容（不需要工作目錄）；沒有這個檔案或 git 取不到回 None。"""
    return _cached(("file", path), lambda: _run("show", f"HEAD:{path}"))


def tree(path: str = "", recursive: bool = True) -> list[str]:
    """HEAD 裡這個目錄底下的檔案路徑（遞迴；用 -z 讀，中文檔名不會被加引號）。目錄空白或讀不到回空清單。"""
    def load():
        args = ["ls-tree", "--name-only", "-z"]
        if recursive:
            args.append("-r")
        args += ["HEAD", "--", (path.rstrip("/") + "/") if path else "."]
        out = _run(*args)
        return [name for name in (out or "").split("\0") if name]
    return _cached(("tree", path, recursive), load)


def branch() -> str | None:
    """目前這份 repo 的分支名稱；HEAD 沒指到分支（detached）或讀不到回 None。"""
    def load():
        out = _run("symbolic-ref", "--short", "HEAD")
        return out.strip() if out and out.strip() else None
    return _cached(("branch",), load)


def file_date(path: str) -> str | None:
    """這個檔案最後一次提交的時間（ISO 格式）；沒有這個檔案回 None。"""
    def load():
        out = _run("log", "-n", "1", "--format=%cI", "HEAD", "--", path)
        return out.strip() if out and out.strip() else None
    return _cached(("file-date", path), load)
