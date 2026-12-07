"""本地磁碟附件儲存，取代原本 apps-script/Files.gs 的 Google Drive 資料夾邏輯。

目錄慣例維持跟原本一模一樣（只是根從 Google Drive 換成本地磁碟）：

    {EDUTRACK_DATA_DIR}/attachments/{employeeId}/{employeeId}-{name}-{yyyymm}-{title}-{hours}h/

資料夾路徑完全是「紀錄建立當下就固定不變」的欄位（employeeId／employeeName／
trainingMonth／title／totalHours 建立後沒有任何端點會修改）算出來的，所以
不用像 GAS 版本那樣把 folderId 存進資料庫再回頭查——每次都能直接重新算出
同一個路徑。真正需要存進資料庫的只有「這個檔案实際存在哪個檔名」
（attachments.file_path／training_records.merged_pdf_path），因為檔名可能因
為撞名而加上去重後綴。
"""

import re
import time
from pathlib import Path

from fastapi import HTTPException

from backend.config import config


def _data_root() -> Path:
    root = Path(config.data_dir)
    root.mkdir(parents=True, exist_ok=True)
    return root


def sanitize_name(value: str) -> str:
    """對應 apps-script/Files.gs 的 sanitizeName_()：檔案系統不安全字元換成
    空白、壓縮連續空白、trim、最長 30 字。"""
    s = str(value or "")
    s = re.sub(r'[\\/:*?"<>|#%\r\n]', " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:30]


def format_hours(hours: float) -> str:
    """對應 GAS 版本資料夾名稱裡直接內插 JS number 的效果：整數不帶小數點
    （3 → "3"），有小數則最多 2 位且去掉多餘的尾端 0（1.5 → "1.5"）。"""
    h = float(hours or 0)
    if h == int(h):
        return str(int(h))
    return f"{h:.2f}".rstrip("0").rstrip(".")


def record_dir_name(employee_id: str, employee_name: str, month: str, title: str, total_hours: float) -> str:
    mm = str(month or "").replace("-", "")
    return f"{employee_id}-{employee_name}-{mm}-{sanitize_name(title)}-{format_hours(total_hours)}h"


def employee_dir(employee_id: str) -> Path:
    return _data_root() / "attachments" / employee_id


def submission_dir(employee_id: str, submission_id: str, category: str, create: bool = True) -> Path:
    """P1：附件先掛在「申報單 × 類別」，送出後多筆同類明細共用。"""
    safe_submission = sanitize_name(submission_id)
    safe_category = sanitize_name(category)
    directory = employee_dir(employee_id) / "submissions" / safe_submission / safe_category
    if create:
        directory.mkdir(parents=True, exist_ok=True)
    return directory


def record_dir(
    employee_id: str, employee_name: str, month: str, title: str, total_hours: float,
    create: bool = True,
) -> Path:
    directory = employee_dir(employee_id) / record_dir_name(
        employee_id, employee_name, month, title, total_hours
    )
    if create:
        directory.mkdir(parents=True, exist_ok=True)
    return directory


def ensure_record_folder(record: dict) -> tuple[Path, str]:
    """回傳這筆紀錄的附件資料夾 (絕對路徑, 相對路徑)，資料夾一定存在（視需要
    自動建立）。

    優先使用資料庫裡已經存的 training_records.folder_path（database.py 的
    `_row_to_record` 把它掛在 record["_folderPath"] 底下）。HR 批次匯入的
    紀錄一開始沒有這個欄位（NULL，因為匯入當下不會有附件），只有這種情況
    才會走到下面臨時算一個新路徑的分支——呼叫端（routes_employee.py）拿到
    回傳的相對路徑後，如果原本是 None，記得呼叫
    edutrack_db.set_folder_path() 把它回寫進資料庫，下次才能直接沿用同一個
    資料夾，不會每次上傳附件都各自建立一個新資料夾。"""
    existing = record.get("_folderPath")
    if existing:
        directory = to_absolute(existing)
        directory.mkdir(parents=True, exist_ok=True)
        return directory, existing

    directory = record_dir(
        record["employeeId"], record["employeeName"], record["trainingMonth"],
        record["title"], record["totalHours"], create=True,
    )
    return directory, to_relative(directory)


def ext_of(filename: str) -> str:
    i = filename.rfind(".")
    return filename[i + 1 :].lower() if i >= 0 else ""


def is_pdf(filename_or_mime: str) -> bool:
    return "pdf" in filename_or_mime.lower()


def is_image(filename_or_mime: str) -> bool:
    s = filename_or_mime.lower()
    return s.startswith("image/") or bool(re.search(r"\.(png|jpe?g)$", s))


def is_docx(filename_or_mime: str) -> bool:
    s = filename_or_mime.lower()
    return (
        s.endswith(".doc")
        or s.endswith(".docx")
        or "word" in s
        or "officedocument.wordprocessing" in s
    )


def validate_upload(filename: str, size_bytes: int) -> None:
    """對應 apps-script/Files.gs 的副檔名／檔案大小檢查。"""
    if ext_of(filename) not in config.allowed_extensions:
        raise HTTPException(
            status_code=415,
            detail=f"不支援的檔案格式（僅接受 {', '.join(config.allowed_extensions)}）",
        )
    max_bytes = config.max_file_mb * 1024 * 1024
    if size_bytes > max_bytes:
        raise HTTPException(status_code=413, detail=f"檔案超過 {config.max_file_mb}MB 上限")


def safe_upload_filename(filename: str) -> str:
    """只保留檔名本身，避免瀏覽器提供的路徑片段離開附件目錄。"""
    name = Path(str(filename or "attachment").replace("\\", "/")).name
    return name or "attachment"


def save_bytes(directory: Path, filename: str, content: bytes) -> Path:
    """寫入檔案；同名已存在時（同一份紀錄重複上傳同檔名）加時間戳避免覆蓋。"""
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / filename
    if target.exists():
        target = directory / f"{target.stem}-{int(time.time() * 1000)}{target.suffix}"
    target.write_bytes(content)
    return target


def to_relative(path: Path) -> str:
    """轉成相對 EDUTRACK_DATA_DIR 的路徑字串，存進資料庫（部署路徑變動時
    不用重新改寫每一筆紀錄）。"""
    return str(path.resolve().relative_to(_data_root().resolve()))


def to_absolute(relative_path: str) -> Path:
    return _data_root() / relative_path
