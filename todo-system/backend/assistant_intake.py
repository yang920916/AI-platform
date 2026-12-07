"""工具間助理代送（工具間助理 V2）：員工在助理預覽、按「確認送出」的問題，在「開發紀錄」看板的「助理代送」列表建一張卡片。

列表是 migration 0015 建的、0016 搬進「開發紀錄」看板（系統列表 system_key = 'assistant-intake'，用 system_key 找，所以管理部把看板或列表改名也不受影響；
員工的問題看得到的人就是那個看板現有的可見性設定）。
這裡只做三件事：檢查送來的內容、同一筆代送只建一張卡片（submission_id 重複就回報原本那張）、把建立卡片的動作記進歷史
（行為人顯示為「工具間助理（代送）」）。助理那邊的問題與補充說明只會從這個入口進來，而且是員工自己確認過的那一則。
"""

import re
from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from .config import config
from .database import cursor, transaction
from .tx import log_activity, write_tx

SYSTEM_KEY = "assistant-intake"
# username 用 "system"，歷史才會標成系統自動；顯示名稱是「工具間助理（代送）」。
ACTOR = {"username": "system", "name": "工具間助理（代送）"}
SUBMISSION_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
MAX_QUESTION = 2000
MAX_NOTE = 1000
MAX_NAME = 100
MAX_RESULT = 200
MAX_DEPARTMENT_PATH = 2000
MAX_STATUS_BATCH = 200
TITLE_PREFIX = "【助理代送】"
TITLE_SNIPPET = 40
DEFAULT_RESULT = "知識庫查不到"


class IntakeError(Exception):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def _text(value, name: str, limit: int, *, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise IntakeError(f"{name} 必須是文字")
    value = value.replace("\r\n", "\n").replace("\x00", "").strip()
    if required and not value:
        raise IntakeError(f"{name} 不能是空的")
    if len(value) > limit:
        raise IntakeError(f"{name} 太長（最多 {limit} 字）")
    return value


def _suggested_department(raw) -> dict | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise IntakeError("建議部門格式不正確")
    try:
        department_id = str(UUID(raw.get("id", "")))
    except (ValueError, AttributeError, TypeError):
        raise IntakeError("建議部門編號不正確") from None
    name = _text(raw.get("name"), "建議部門名稱", MAX_DEPARTMENT_PATH, required=True)
    path = _text(raw.get("path"), "建議部門路徑", MAX_DEPARTMENT_PATH, required=True)
    return {"id": department_id, "name": " ".join(name.split()), "path": " ".join(path.split())}


def clean(raw) -> dict:
    """檢查並整理送來的內容；任何不合格都丟 IntakeError（不寫任何東西）。"""
    if not isinstance(raw, dict):
        raise IntakeError("內容格式不正確", 400)
    submission_id = raw.get("submission_id")
    if not isinstance(submission_id, str) or not SUBMISSION_ID.fullmatch(submission_id):
        raise IntakeError("submission_id 必須是 8～64 個英數字、底線或連字號")
    user = raw.get("user")
    if not isinstance(user, dict):
        raise IntakeError("缺少提交人")
    username = _text(user.get("username"), "提交人帳號", MAX_NAME, required=True)
    return {
        "submission_id": submission_id,
        "username": username,
        "name": _text(user.get("name"), "提交人姓名", MAX_NAME) or username,
        "department": _text(user.get("department"), "提交人部門", MAX_NAME),
        "suggested_department": _suggested_department(raw.get("suggested_department")),
        "question": _text(raw.get("question"), "問題", MAX_QUESTION, required=True),
        "note": _text(raw.get("note"), "補充說明", MAX_NOTE),
        "result": _text(raw.get("result"), "助理查詢結果", MAX_RESULT) or DEFAULT_RESULT,
    }


def _title(question: str) -> str:
    one_line = " ".join(question.split())
    snippet = one_line[:TITLE_SNIPPET] + ("…" if len(one_line) > TITLE_SNIPPET else "")
    return TITLE_PREFIX + snippet


def _description(data: dict, when: str) -> str:
    lines = [f"**提交人**：{data['name']}（{data['username']}）"]
    if data["department"]:
        lines.append(f"**部門**：{data['department']}")
    if data["suggested_department"]:
        lines.append(f"**建議詢問的部門**：{data['suggested_department']['path']}")
    lines += [f"**送出時間**：{when}", f"**助理查詢結果**：{data['result']}", "", "**問題**", "", data["question"], "", "**補充說明**", "",
              data["note"] or "（沒有補充）"]
    return "\n".join(lines)


def target(cur) -> dict | None:
    cur.execute(
        "SELECT l.id AS list_id, l.title AS list_title, b.id AS board_id, b.title AS board_title "
        "FROM lists l JOIN boards b ON b.id = l.board_id WHERE l.system_key = %s",
        (SYSTEM_KEY,),
    )
    return cur.fetchone()


def board_status() -> dict:
    """助理上線前檢查用：「助理代送」列表在不在、在哪個看板（不寫任何東西）。"""
    with transaction() as conn:
        found = target(cursor(conn))
    if not found:
        return {"ok": False, "reason": "找不到系統用的「助理代送」列表（migration 0015、0016 還沒套用？）"}
    return {"ok": True, "boardId": found["board_id"], "boardTitle": found["board_title"], "listTitle": found["list_title"]}


def submission_statuses(raw) -> dict:
    """只回報 TODO 接過的代送。去重資料仍在而卡片外鍵已清空，才確定卡片被刪除。"""
    ids = raw.get("submission_ids") if isinstance(raw, dict) else None
    if not isinstance(ids, list) or len(ids) > MAX_STATUS_BATCH:
        raise IntakeError(f"一次最多查詢 {MAX_STATUS_BATCH} 筆代送編號")
    if any(not isinstance(item, str) or not SUBMISSION_ID.fullmatch(item) for item in ids):
        raise IntakeError("代送編號格式不正確")
    if not ids:
        return {"statuses": {}}
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT submission_id, card_id FROM assistant_intake WHERE submission_id = ANY(%s)", (ids,))
        return {"statuses": {row["submission_id"]: "deleted" if row["card_id"] is None else "present" for row in cur.fetchall()}}


def submit(raw) -> dict:
    """建一張卡片。同一個 submission_id 再送一次，回報原本那張（created=False），不會建第二張。"""
    data = clean(raw)
    department = data["suggested_department"]
    department_path = department["path"] if department else ""
    when = datetime.now(ZoneInfo(config.history_timezone)).strftime("%Y-%m-%d %H:%M")
    with write_tx() as cur:
        found = target(cur)
        if not found:
            raise IntakeError("找不到系統用的「助理代送」列表，無法建立卡片", 503)
        cur.execute(
            "INSERT INTO assistant_intake (submission_id) VALUES (%s) ON CONFLICT (submission_id) DO NOTHING RETURNING submission_id",
            (data["submission_id"],),
        )
        if cur.fetchone() is None:
            cur.execute("SELECT card_id, suggested_department FROM assistant_intake WHERE submission_id = %s", (data["submission_id"],))
            existing = cur.fetchone()
            return {"created": False, "cardId": existing["card_id"], "boardId": found["board_id"], "boardTitle": found["board_title"],
                    "suggestedDepartment": existing["suggested_department"]}
        cur.execute("SELECT COALESCE(max(position) + 1, 0) AS next FROM cards WHERE list_id = %s", (found["list_id"],))
        position = cur.fetchone()["next"]
        title = _title(data["question"])
        cur.execute(
            "INSERT INTO cards (list_id, position, title, description, created_by) VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (found["list_id"], position, title, _description(data, when), ACTOR["username"]),
        )
        card_id = cur.fetchone()["id"]
        cur.execute("UPDATE assistant_intake SET card_id = %s, suggested_department = %s WHERE submission_id = %s",
                    (card_id, department_path, data["submission_id"]))
        log_activity(
            cur, card_id, ACTOR, "card_created", f"工具間助理代送：{data['name']} 把一個知識庫查不到的問題交給管理部",
            entity_id=card_id, entity_label=title,
        )
        # 建議的部門只寫在卡片內文（「建議詢問的部門」）：不替看板建立標籤、不替卡片貼標籤，標籤完全由管理部自己管理。
    return {"created": True, "cardId": card_id, "boardId": found["board_id"], "boardTitle": found["board_title"],
            "suggestedDepartment": department_path}
