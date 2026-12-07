"""套用前端送來的變更，並在伺服器端逐筆檢查權限、偵測衝突、記操作紀錄。

前端（畫面）只負責顯示與收集操作；誰能改什麼，一律在這裡判斷，不信任畫面上的按鈕有沒有被隱藏。

權限規則（見《MK_Dashboard 子系統企劃書》§3.4）：
  * 主管（MK_Dashboard:admin）：全部可以。
  * 專案負責人（該專案的 owner，一般成員身分）：管理自己專案內的任務與行程；
    不能改專案本身的資料，也不能動別的專案。
  * 任務負責人（一般成員）：只能更新自己任務的狀態、進度與目前重點。
  * 其他人：只能看。

一次請求裡的所有變更在同一個交易裡：任何一筆被拒絕、不合規則或發現衝突，整批都不會寫入。

多人同步（企劃書 §3.5）：畫面送出變更時附上它載入時的版本號（baseVersion）。版本號對不上
（別人改過）或資料已被刪除，這批變更不會寫入，改回報所有衝突，由使用者決定要「放棄自己的修改」
還是「用自己的版本覆蓋」（force）。覆蓋時權限檢查照舊。
"""

from ..database import cursor
from ..errors import ApiError, ConflictError
from ..revision import bump
from . import members, profiles, projects, roles, tasks
from .context import Context, today

__all__ = ["MAX_OPS", "apply_ops", "today"]

MAX_OPS = 3000

_ENTITY_OPS = {
    "role": {"create", "rename", "delete"},
    "member": {"upsert", "delete"},
    "project": {"upsert", "delete"},
    "task": {"upsert", "delete"},
    "responsibility": {"upsert", "delete"},
}

# 先建立／修改，再刪除；被參照的先處理（角色 → 成員 → 專案 → 任務），刪除角色放最後。
_ORDER = (
    ("role", "create", roles.create),
    ("role", "rename", roles.rename),
    ("member", "upsert", members.upsert),
    ("project", "upsert", projects.upsert),
    ("task", "upsert", tasks.upsert),
    ("responsibility", "upsert", profiles.upsert),
    ("task", "delete", tasks.delete),
    ("project", "delete", projects.delete),
    ("member", "delete", members.delete),
    ("responsibility", "delete", profiles.delete),
    ("role", "delete", roles.delete),  # 最後才刪角色：同一批裡改掉任務角色、移除成員技能都已處理完
)


def apply_ops(
    conn, user: dict, ops, *, trusted: bool = False, audit: bool = True, force: bool = False, bump_revision: bool = True,
) -> bool:
    """回傳這一批是否真的改了資料。有衝突或被拒絕時丟例外（呼叫端的交易會 rollback）。"""
    if not isinstance(ops, list):
        raise ApiError("變更清單格式不正確")
    if len(ops) > MAX_OPS:
        raise ApiError(f"一次最多處理 {MAX_OPS} 筆變更")
    grouped: dict[tuple[str, str], list[dict]] = {}
    for op in ops:
        if not isinstance(op, dict) or op.get("entity") not in _ENTITY_OPS or op.get("op") not in _ENTITY_OPS[op["entity"]]:
            raise ApiError("變更內容格式不正確")
        grouped.setdefault((op["entity"], op["op"]), []).append(op)

    ctx = Context(cursor(conn), user, trusted=trusted, audit=audit, force=force)
    try:
        for entity, kind, handler in _ORDER:
            for op in grouped.get((entity, kind), []):
                handler(ctx, op)
    except ApiError:
        # 已經發現衝突時，後面的錯誤多半是衝突的連帶影響；優先讓使用者看到衝突。
        if ctx.conflicts:
            raise ConflictError(ctx.conflicts) from None
        raise
    if ctx.conflicts:
        raise ConflictError(ctx.conflicts)
    if ctx.changed and bump_revision:
        bump(ctx.cur)
    return ctx.changed
