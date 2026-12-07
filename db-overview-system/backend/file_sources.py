"""檔案型資料：哪些資料夾要量、每個資料夾有沒有備份、備份檔長什麼樣子（企劃書第四期）。

這是一份明確、看得見的對照，不靠猜。每個資料夾在 compose.yaml 裡唯讀掛進 files_root（預設 /mnt/files）
底下一個固定的名稱（dir）；總覽只量檔案數與大小，不讀任何檔案的內容。要多看一個資料夾：
在 compose.yaml 的 db-overview-system 多掛一行唯讀的 volume，並在 LOCATIONS 補一筆（tests 會檢查
每筆都有說明、保護方式與備份對象都合法）。

protection 是「這個資料夾的資料有沒有第二份」：
  backup:<id>  每天有備份服務在備份（BACKUP_TARGETS 的 id）
  none         沒有任何備份——資料只有這一份（有資料時會被特別標出來；目前每個有資料的資料夾都有備份，這一項留給之後新增的資料夾）
  retention    有保留政策自動清理舊檔（例如音檔），本來就不備份
  temp         處理中的暫存，不需要備份
  self         備份檔本身
"""

PROTECTION_LABELS = {
    "backup": "每天備份",
    "none": "沒有備份",
    "retention": "依保留政策自動清理，不備份",
    "temp": "處理中的暫存，不備份",
    "self": "備份檔本身",
}

LOCATIONS: list[dict] = [
    {"id": "request-data", "dir": "request-data", "system": "需求提報系統", "label": "資料庫檔（SQLite）",
     "note": "requests.db：所有需求與付費 AI 工具申請都在這一個檔案裡", "protection": "backup:request"},
    {"id": "request-uploads", "dir": "request-uploads", "system": "需求提報系統", "label": "補件附件",
     "note": "提出人上傳的補件附件", "protection": "backup:request"},
    {"id": "meeting-run-history", "dir": "meeting-run-history", "system": "AI 會議整理系統", "label": "逐字稿與正式會議紀錄",
     "note": "每次會議的逐字稿與正式紀錄，是會議系統唯一的正本", "protection": "backup:meeting"},
    {"id": "meeting-knowledge-base", "dir": "meeting-knowledge-base", "system": "AI 會議整理系統", "label": "知識庫",
     "note": "管理者人工審核累積的知識庫", "protection": "backup:meeting"},
    {"id": "meeting-uploads", "dir": "meeting-uploads", "system": "AI 會議整理系統", "label": "上傳的音檔",
     "note": "會議錄音；有音檔保留政策，過期自動清理", "protection": "retention"},
    {"id": "meeting-outputs", "dir": "meeting-outputs", "system": "AI 會議整理系統", "label": "處理中的暫存",
     "note": "分析進行中的暫存工作區", "protection": "temp"},
    {"id": "backups-postgres", "dir": "backups-postgres", "system": "備份", "label": "共用資料庫的備份檔",
     "note": "每天 pg_dump 整個共用資料庫（gzip），預設保留 14 天", "protection": "self"},
    {"id": "backups-meeting", "dir": "backups-meeting", "system": "備份", "label": "會議系統檔案的備份檔",
     "note": "每天把逐字稿與知識庫打包（tar.gz），預設保留 14 天", "protection": "self"},
    {"id": "backups-request", "dir": "backups-request", "system": "備份", "label": "需求提報系統的備份檔",
     "note": "每天把資料庫檔與附件打包（tar.gz），預設保留 14 天", "protection": "self"},
]

# 備份對象：備份檔放在哪個資料夾（location）、檔名長什麼樣子（pattern，不含 .tmp 暫存檔）、備份了什麼。
BACKUP_TARGETS: list[dict] = [
    {"id": "postgres", "label": "共用資料庫（platform）", "location": "backups-postgres", "pattern": "platform_*.sql.gz",
     "covers": "所有放在共用資料庫的子系統：中央 IAM、RAG、TODO、行銷課、EduTrack、PII…"},
    {"id": "meeting", "label": "AI 會議整理系統的檔案", "location": "backups-meeting", "pattern": "meeting_data_*.tar.gz",
     "covers": "逐字稿與正式會議紀錄、知識庫"},
    {"id": "request", "label": "需求提報系統（資料庫檔與附件）", "location": "backups-request", "pattern": "request_data_*.tar.gz",
     "covers": "所有需求與付費 AI 工具申請（requests.db）與補件附件"},
]


def protection_kind(protection: str) -> str:
    return protection.split(":", 1)[0]


def protection_label(protection: str) -> str:
    return PROTECTION_LABELS[protection_kind(protection)]


def location(location_id: str) -> dict | None:
    return next((item for item in LOCATIONS if item["id"] == location_id), None)


def backup_target(target_id: str) -> dict | None:
    return next((item for item in BACKUP_TARGETS if item["id"] == target_id), None)
