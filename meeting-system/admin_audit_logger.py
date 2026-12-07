import json
import os
import time

# meeting-system 沒有資料庫，管理者操作（例如變更模型設定）的稽核紀錄
# 用一個純文字、一行一筆 JSON 的檔案儲存，比照 config.yaml、run_history
# 這些既有的檔案狀態慣例，不用另外接資料庫。

AUDIT_LOG_PATH = os.getenv("MEETING_AUDIT_LOG_PATH", "admin_audit.log")


def log(username: str, action: str, detail: str = "") -> None:
    entry = {"timestamp": int(time.time()), "username": username, "action": action, "detail": detail}
    with open(AUDIT_LOG_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def list_recent(limit: int = 100) -> list[dict]:
    if not os.path.exists(AUDIT_LOG_PATH):
        return []
    with open(AUDIT_LOG_PATH, "r", encoding="utf-8") as f:
        lines = f.readlines()
    entries = []
    for line in lines[-limit:]:
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    entries.reverse()
    return entries
