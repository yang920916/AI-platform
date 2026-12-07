"""一次儲存（一批變更）共用的狀態：誰在改、是不是主管、要不要記操作紀錄、有哪些衝突。"""

import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from .. import audit_log
from .. import validators as v
from ..config import config
from ..errors import ApiError
from ..session_auth import is_admin


def today():
    return datetime.now(ZoneInfo(config.timezone)).date()


class Context:
    def __init__(self, cur, user: dict, *, trusted: bool = False, audit: bool = True, force: bool = False):
        self.cur = cur
        self.username = str(user.get("username", "")).lower()
        self.admin = is_admin(user)
        # trusted：匯入資料時沿用檔案裡的星星數；只有主管能開。
        self.trusted = trusted and self.admin
        # audit=False：匯入時不逐筆記錄（匯入本身另外記一筆摘要）。
        self.audit = audit
        # force：使用者看過衝突提示後，明確選擇用自己的版本覆蓋；權限檢查照舊。
        self.force = force
        self.today = today()
        self.batch_id = str(uuid.uuid4())
        self.changed = False
        self.conflicts: list[dict] = []
        cur.execute("SELECT display_name FROM people WHERE username = %s", (self.username,))
        row = cur.fetchone()
        self.actor_name = row["display_name"] if row else (user.get("displayName") or self.username)

    def require_admin(self, action: str) -> None:
        if not self.admin:
            raise ApiError(f"只有主管可以{action}", 403)

    def record(self, entity: str, action: str, entity_id: str, label: str, changes: list[dict], *,
               version: int | None = None, project_name: str = "") -> None:
        """記一筆操作紀錄（有開紀錄時），並標記這一批確實改了資料。"""
        self.changed = True
        if self.audit:
            audit_log.write_entry(
                self.cur, batch_id=self.batch_id, actor_username=self.username, actor_name=self.actor_name,
                action=action, entity=entity, entity_id=entity_id, label=label, version=version,
                project_name=project_name, changes=changes,
            )

    def stale(self, op: dict, entity: str, entity_id: str, existing: dict | None, label: str) -> bool:
        """資料在使用者開始編輯之後被別人改過（或刪掉）嗎？

        畫面送出變更時會附上它當初載入的版本號（baseVersion）。版本號對不上，或資料已經不存在，
        就記成衝突並回傳 True（呼叫端不要寫入）。沒有 baseVersion（新增的資料）或使用者選了覆蓋，
        就不檢查。整批處理完才一起回報所有衝突，讓畫面一次列出來。"""
        base = op.get("baseVersion")
        if self.force or base is None:
            return False
        base = v.integer(base, "版本號", low=0, high=2_000_000_000)
        if existing is not None and existing["version"] == base:
            return False
        self.conflicts.append(
            {
                "entity": entity,
                "id": entity_id,
                "label": label,
                "kind": "deleted" if existing is None else "modified",
                "currentVersion": existing["version"] if existing else None,
                "updatedBy": (existing.get("updated_by_name") or existing.get("updated_by") or "") if existing else "",
                "recent": audit_log.recent_for_entity(self.cur, entity, entity_id, base),
            }
        )
        return True
